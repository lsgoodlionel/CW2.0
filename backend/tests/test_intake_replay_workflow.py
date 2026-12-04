"""回放定位的缺税额与持久关联继续处理回归，不从历史分录补造原件事实。"""
import pytest
from app import models
from app.intake_service import extract_text_fields, extract_xml_fields, _complete_amounts, validation_warnings
from app.intake_manual_groups import ManualSelection, ManualConfirmation, manual_preview, manual_confirm
from app.intake_router import UploadSelection, complete_upload
from app.intake_draft_proposal import draft_proposal
from tests.test_intake_reconcile import ledger
from tests.test_intake_manual_groups import paid


def test_explicit_exemption_and_equal_net_gross_can_complete_zero_tax():
    raw=b'<?xml version="1.0"?><Invoice><NetAmount>200.00</NetAmount><TotalAmount>200.00</TotalAmount><TaxDisplay>\xe5\x85\x8d\xe7\xa8\x8e</TaxDisplay></Invoice>'
    fields=extract_xml_fields(raw)
    assert fields['tax_amount']['value']=='0.00'
    assert fields['tax_amount']['source']=='derived:explicit-exempt-equal-net-gross'
    assert not validation_warnings(fields)
    text=extract_text_fields('价税合计：200.00\n不含税金额：200.00\n税率：免税','test')
    assert text['tax_display']['original_text']=='税率：免税'


@pytest.mark.parametrize('display,original,net,rate,conflict', [
    ('星号','***','200.00','',False), ('免税','***','200.00','',False),
    ('免税','免税','199.00','',False), ('免税','免税','200.00','0.06',False),
    ('免税','免税','200.00','',True), ('免税','免税','200.00','nan',False),
])
def test_missing_or_ambiguous_tax_never_defaults_to_zero(display,original,net,rate,conflict):
    fields={k:{'value':v,'original_text':v} for k,v in [('total_amount','200.00'),('net_amount',net)]}
    fields['tax_display']={'value':display,'original_text':original}
    if rate:fields['tax_rate']={'value':rate}
    if conflict:fields['net_amount']['conflicts']=[{'value':'190.00'}]
    _complete_amounts(fields)
    assert 'tax_amount' not in fields


def test_pending_human_relation_resumes_after_new_extraction_without_reconfirming(ledger):
    db,doc,invoice=ledger
    fields={**invoice.extracted_fields,'description':{'value':'通信服务费'},'order_no':{'value':''}}
    fields.pop('tax_amount');invoice.extracted_fields=fields
    pay=paid(doc,False)
    request=ManualSelection(document_ids=[invoice.id,pay.id],reason='经原件核实属于同一笔通信业务')
    plan=manual_preview(request,db,None)
    pending=manual_confirm(ManualConfirmation(**request.model_dump(),token=plan['token']),db,None)
    assert pending['status']=='related' and db.query(models.Voucher).count()==0
    # 模拟重新识别补得明确免税及未税合计，仍保留此前人工核对的业务关系。
    fields={**invoice.extracted_fields,'tax_display':{'value':'免税','original_text':'税额：免税'},
            'net_amount':{'value':'200.00','original_text':'200.00'}}
    _complete_amounts(fields);invoice.extracted_fields=fields;db.commit()
    saved=complete_upload(UploadSelection(document_ids=[invoice.id]),db,None)
    assert saved['status']=='draft',saved
    assert db.query(models.Voucher).count()==1
    assert db.get(models.Voucher,saved['voucher_id']).total_debit==200
    assert complete_upload(UploadSelection(document_ids=[invoice.id]),db,None)['existing']


def test_verified_counterparty_reuses_existing_payable_detail_and_ambiguity_stays_exception(ledger):
    from datetime import date
    db,doc,invoice=ledger
    expense=db.query(models.Account).filter_by(code='6602').one()
    payable=db.query(models.Account).filter_by(code='2202').one()
    db.add_all([models.SubAccount(tenant_id=1,account_id=expense.id,code='660201',name='邮电通讯费'),
                models.SubAccount(tenant_id=1,account_id=payable.id,code='220201',name='供应商')])
    invoice.extracted_fields={**invoice.extracted_fields,'description':{'value':'通信服务费'}}
    db.commit()
    result=draft_proposal(db,[invoice.id],'尚未付款',confirmed_date=date(2026,11,20),allow_model=False)
    assert result['ready_to_save'],result
    assert next(e for e in result['entries'] if e['account_id']==payable.id)['sub_account']=='供应商'
    db.add(models.SubAccount(tenant_id=1,account_id=payable.id,code='220202',name='供应商'));db.commit()
    blocked=draft_proposal(db,[invoice.id],'尚未付款',confirmed_date=date(2026,11,20),allow_model=False)
    assert not blocked['ready_to_save'] and any('明细未唯一匹配' in i for i in blocked['missing'])


@pytest.mark.parametrize('tax',['0.00','0','1.00','nan','bad'])
def test_explicit_exempt_rental_accepts_only_numeric_zero_and_keeps_specialist_rules(ledger,tax):
    from tests.test_intake_settlement import setup,bill,bank
    from app.intake_settlement import settlement_proposal
    from app.financial_rules import FinancialRule
    db,doc,_=ledger;setup(db)
    inv=bill(doc,'41009999','有形动产经营租赁','300.00',tax_display='免税',net_amount='300.00',
             service_period='2026-10',billing_type='车辆租赁',tax_amount=tax)
    pay=bank(doc,'车辆租赁费','供应商')
    db.add(FinancialRule(tenant_id=1,name='本期已核验车租',version=1,company_tax_id='BUYER',status='approved',
        signal='车辆租赁',event='payment_confirmed',role='buyer',rationale='已核对合同费用化',lines=[
            dict(side='debit',account_code='6602',amount_basis='gross',sub_account_name='车辆费用'),
            dict(side='credit',account_code='1002',amount_basis='gross')]))
    db.flush()
    proposal=settlement_proposal(db,[inv,pay])
    assert bool(proposal and proposal['ready_to_save'])==(tax in {'0','0.00'})
