from types import SimpleNamespace
from datetime import date
import pytest
from fastapi import HTTPException
from app import models
from app.intake_account_rules import classify
from app.intake_perspective import document_perspective, group_perspective, same_party, trade_role
from app.intake_router import DocumentSelection, perspective_preview, _save_reconciled_draft, complete_upload, UploadSelection
from app.intake_draft_proposal import draft_proposal
from app.intake_guard import review_voucher, ensure_postable
from app.tenant import set_current_tenant
from tests.test_intake_reconcile import ledger
from tests.test_intake_bulk_router import api


def source(kind='invoice', **fields):
    return SimpleNamespace(id=1, document_type=kind, extracted_fields={k:{'value':v} for k,v in fields.items()})


@pytest.mark.parametrize('fields,role,cash', [
    ({'buyer_tax_id':'OUR','seller_tax_id':'OTHER'}, 'buyer','unknown'),
    ({'seller_tax_id':'OUR','buyer_tax_id':'OTHER'}, 'seller','unknown'),
    ({'payer_name':'本企业','payee_name':'对方'}, 'unknown','out'),
    ({'payee_tax_id':'OUR','payer_tax_id':'OTHER'}, 'unknown','in'),
    ({'payer_name':'本企业','payee_name':'本企业'}, 'unknown','internal'),
    ({'buyer_name':' 本 企 业 ','seller_name':'对方'}, 'buyer','unknown'),
    ({'buyer_name':'本企','seller_name':'对方'}, 'unknown','unknown'),
    ({'buyer_name':'对方','seller_name':'其他'}, 'unknown','unknown'),
])
def test_identity_and_cash_are_independent(fields,role,cash):
    result=document_perspective(source(**fields),'本企业','OUR')
    assert result['trade_role']==role and result['cash_direction']==cash
    assert result['category']!='sale' or role=='seller'


@pytest.mark.parametrize('fields', [
    {'buyer_name':'本企业','buyer_tax_id':'OTHER'},
    {'payer_name':'本企业','payer_tax_id':'OTHER'},
    {'payee_name':'本企业','payee_tax_id':'OTHER'},
    {'buyer_name':'本企业','seller_tax_id':'OUR'},
])
def test_name_never_overrides_conflicting_tax_number(fields):
    doc=source(**fields)
    assert document_perspective(doc,'本企业','OUR')['blocking']
    assert classify(doc,'本企业','OUR','银行回单业务已核实').blocked


def test_tax_identity_survives_name_spacing_and_changed_legal_name():
    doc=source(buyer_name='原公司名称',buyer_tax_id=' our ',seller_name='对方',seller_tax_id='other')
    assert trade_role(doc,'新公司名称','OUR')=='buyer'
    assert same_party(doc,'seller',source(payee_name='对方原名',payee_tax_id='OTHER'),'payee')
    assert not same_party(doc,'seller',source(payee_name='对方',payee_tax_id='BAD'),'payee')
    doc.extracted_fields['buyer_tax_id']['conflicts']=[{'value':'OTHER'}]
    assert document_perspective(doc,'新公司名称','OUR')['blocking']
    taxpayer=document_perspective(source('tax_payment',taxpayer_id='OUR'),'本企业','OUR')
    assert taxpayer['trade_label']=='本企业纳税人' and taxpayer['basis']


@pytest.mark.parametrize('text,category', [('支付可退押金','deposit'),('短期借款到账','loan'),
    ('股东出资','capital'),('支付预付款','advance'),('客户回款','settlement'),('工资发放','payroll'),
    ('缴纳税款','tax'),('原交易退款','refund'),('受托代收货款','agency')])
def test_cash_purpose_does_not_automatically_become_revenue(text,category):
    doc=source('payment',payer_name='客户',payee_name='本企业',description=text)
    result=document_perspective(doc,'本企业','OUR')
    assert result['category']==category and result['trade_role']=='unknown'
    if category=='agency': assert result['blocking']


def test_preview_uses_current_company_settings_and_tenant(ledger):
    db,doc,invoice=ledger
    result=perspective_preview(DocumentSelection(document_ids=[invoice.id]),db,None)
    assert result['documents'][0]['trade_role']=='buyer' and result['sources']
    company=db.query(models.CompanyInfo).one()
    company.name='供应商';company.tax_number='SELLER';db.commit()
    assert perspective_preview(DocumentSelection(document_ids=[invoice.id]),db,None)['documents'][0]['trade_role']=='seller'
    set_current_tenant(2)
    try:
        with pytest.raises(HTTPException) as error:
            perspective_preview(DocumentSelection(document_ids=[invoice.id]),db,None)
        assert error.value.status_code==404
    finally: set_current_tenant(1)


def test_mixed_purchase_sale_cannot_form_one_automatic_voucher(ledger):
    db,doc,invoice=ledger
    sales=doc('invoice',seller_name='本企业',seller_tax_id='BUYER',buyer_name='客户',buyer_tax_id='CUSTOMER')
    plan=group_perspective(db,[invoice,sales])
    assert plan['blocking'] and '购销角色相反' in '；'.join(plan['issues'])
    proposal=draft_proposal(db,[invoice.id,sales.id],allow_model=False)
    assert not proposal['ready_to_save'] and not proposal['entries']


def test_forged_payment_identity_cannot_bypass_last_save_guard(ledger):
    db,doc,invoice=ledger
    pay=doc('payment',payer_name='本企业',payer_tax_id='OTHER',payee_name='供应商')
    assert group_perspective(db,[invoice,pay])['blocking']
    with pytest.raises(HTTPException) as error:
        _save_reconciled_draft(db,[invoice.id,pay.id],{'ready_to_save':True,'missing':[]})
    assert error.value.status_code==409 and db.query(models.Voucher).count()==0


def test_sales_outgoing_payment_is_not_customer_receipt(ledger):
    db,doc,invoice=ledger
    invoice.extracted_fields={**invoice.extracted_fields,'seller_name':{'value':'本企业'},
        'seller_tax_id':{'value':'BUYER'},'buyer_name':{'value':'供应商'},'buyer_tax_id':{'value':'SELLER'}}
    pay=doc('payment',order_no='ORDER123',payer_name='本企业',payee_name='供应商',transaction_on='2026-11-20',transaction_amount='200')
    plan=draft_proposal(db,[invoice.id,pay.id],'服务已经完成',allow_model=False)
    assert not plan['ready_to_save']
    assert '销方收入所附回单' in '；'.join(plan['missing'])


def test_company_identity_change_invalidates_existing_intake_review(ledger):
    db,doc,invoice=ledger
    from tests.test_intake_manual_groups import paid
    pay=paid(doc)
    # 使用同订单整单验收创建本期采购草稿。
    accepted=doc('acceptance',order_no='ORDER123',buyer_name='本企业',seller_name='供应商',
        acceptance_no='AC123456',acceptance_on='2026-11-20',total_amount='200',acceptance_status='合格')
    result=complete_upload(UploadSelection(document_ids=[invoice.id,pay.id,accepted.id]),db,None)
    voucher=db.get(models.Voucher,result['voucher_id'])
    review_voucher(db,voucher.id,None);ensure_postable(db,voucher)
    company=db.query(models.CompanyInfo).one();company.accounting_standard='enterprise';db.commit()
    with pytest.raises(HTTPException) as error: ensure_postable(db,voucher)
    assert error.value.status_code==409


def test_http_upload_to_perspective_reads_raw_party_fields_and_isolates_tenant(api):
    from sqlalchemy.orm import Session
    client,engine=api
    with Session(engine) as db:
        db.add(models.CompanyInfo(tenant_id=1,name='本企业',tax_number='OUR'));db.commit()
    raw='<?xml version="1.0"?><Invoice><SellerName>本企业</SellerName><SellerTaxId>OUR</SellerTaxId><BuyerName>客户</BuyerName><BuyerTaxId>OTHER</BuyerTaxId></Invoice>'
    response=client.post('/api/intake/documents/bulk',headers={'x-test-tenant':'1'},
        files=[('files',('sale.xml',raw.encode(),'application/xml'))])
    assert response.json()['results'][0]['status']=='created',response.json()
    ident=response.json()['results'][0]['document']['id']
    route='/api/intake/groups/perspective'
    result=client.post(route,headers={'x-test-tenant':'1'},json={'document_ids':[ident]})
    assert result.status_code==200
    row=result.json()['documents'][0]
    assert row['trade_role']=='seller' and row['cash_direction']=='unknown' and row['counterparty_name']=='客户'
    assert client.post(route,headers={'x-test-tenant':'2'},json={'document_ids':[ident]}).status_code==404
