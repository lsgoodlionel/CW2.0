from datetime import date
from decimal import Decimal
import pytest
from fastapi import HTTPException
from app import models
from app.intake_guard import review_voucher, ensure_postable
from app.intake_installment import build
from app.intake_router import _save_reconciled_draft, complete_upload, UploadSelection
from app.settlement_operations_router import SettlementRequest, SettlementConfirmation, settlement_plan, settlement_confirm
from app.settlement_operations import used
from tests.test_intake_reconcile import ledger


def prepare(ledger,source_code='2202',side='credit'):
    db,doc,_=ledger
    accounts={a.code:a for a in db.query(models.Account)}
    party=db.query(models.Customer).one()
    db.add(models.SubAccount(tenant_id=1,code='100201',name='示例银行',account_id=accounts['1002'].id))
    db.add(models.SubAccount(tenant_id=1,code='660201',name='办公费',account_id=accounts['6602'].id))
    original=models.Voucher(tenant_id=1,voucher_no='记-202610-100',voucher_date=date(2026,10,31),status='posted',
                            customer_id=party.id,total_credit=100,total_debit=100,note='原往来')
    opposite=accounts['6602'] if side=='credit' else accounts['1002']
    original.entries=[models.VoucherEntry(tenant_id=1,line_no=1,account_id=accounts[source_code].id,
        debit=100 if side=='debit' else 0,credit=100 if side=='credit' else 0),
        models.VoucherEntry(tenant_id=1,line_no=2,account_id=opposite.id,
        debit=100 if side=='credit' else 0,credit=100 if side=='debit' else 0)]
    db.add(original);db.flush()
    def pay(n,value,incoming=False):
        return doc('payment',payer_name='供应商' if incoming else '本企业',payee_name='本企业' if incoming else '供应商',
            payer_tax_id='SELLER' if incoming else 'BUYER',payee_tax_id='BUYER' if incoming else 'SELLER',
            payer_bank='示例银行',payee_bank='示例银行',transaction_no=f'TXN0000{n}',receipt_no=f'RCPT000{n}',
            transaction_status='成功',transaction_on='2026-12-03',transaction_amount=value,description='往来结算')
    return db,doc,original,pay


def test_partial_payments_reserve_release_and_prevent_overrun(ledger):
    db,doc,origin,pay=prepare(ledger)
    first=pay(1,'40')
    proposal,bal=build(db,[first],origin.voucher_no,'分次付款')
    assert bal[0]['remaining']=='60.00'
    saved=_save_reconciled_draft(db,[first.id],proposal)
    voucher=db.get(models.Voucher,saved['voucher_id'])
    review_voucher(db,voucher.id,None);ensure_postable(db,voucher)
    second=pay(2,'70')
    with pytest.raises(HTTPException):build(db,[second],origin.voucher_no,'分次付款')
    second.extracted_fields={**second.extracted_fields,'transaction_amount':{'value':'60'}}
    proposal,balances=build(db,[second],origin.voucher_no,'分次付款')
    assert Decimal(balances[0]['reserved'])==40
    result=_save_reconciled_draft(db,[second.id],proposal)
    review_voucher(db,result['voucher_id'],None)
    ensure_postable(db,db.get(models.Voucher,result['voucher_id']))
    third=pay(3,'0.01')
    with pytest.raises(HTTPException):build(db,[third],origin.voucher_no,'分次付款')
    assert db.query(models.VoucherLink).count()==2
    # 删除草稿释放占用，原件解绑后能够继续结算。
    from app.intake_models import IntakeDocument
    db.query(IntakeDocument).filter_by(voucher_id=result['voucher_id']).update({'voucher_id':None})
    db.query(models.VoucherLink).filter_by(source_id=result['voucher_id']).delete()
    db.delete(db.get(models.Voucher,result['voucher_id']));db.flush()
    proposal,balances=build(db,[third],origin.voucher_no,'分次付款')
    assert Decimal(balances[0]['remaining'])==Decimal('59.99')


@pytest.mark.parametrize('code,side,kind,incoming',[
    ('1122','debit','分次收款',True),('1123','debit','预付退款',True),('2203','credit','预收退款',False)])
def test_receipts_and_refunds_use_source_direction(ledger,code,side,kind,incoming):
    db,doc,origin,pay=prepare(ledger,code,side)
    receipt=pay(1,'25',incoming)
    proposal,bal=build(db,[receipt],origin.voucher_no,kind)
    source=proposal['entries'][0]
    assert Decimal(source['credit' if side=='debit' else 'debit'])==25
    result=_save_reconciled_draft(db,[receipt.id],proposal)
    review_voucher(db,result['voucher_id'],None)
    ensure_postable(db,db.get(models.Voucher,result['voucher_id']))
    # 原来源改动不允许继续使用已核销关系。
    origin.note='变化'
    db.flush()
    with pytest.raises(HTTPException):ensure_postable(db,db.get(models.Voucher,result['voucher_id']))


def test_plan_confirm_and_tampered_counterparty(ledger):
    db,doc,origin,pay=prepare(ledger)
    receipt=pay(1,'30')
    request=SettlementRequest(origin_no=origin.voucher_no,kind='分次付款',document_ids=[receipt.id])
    plan=settlement_plan(receipt.id,request,db,None)
    assert plan['proposal']['ready_to_save'] and plan['proposal']['entries'][0]['account_name']
    confirmation=SettlementConfirmation(**request.model_dump(),token=plan['token'])
    saved=settlement_confirm(receipt.id,confirmation,db,None)
    assert settlement_confirm(receipt.id,confirmation,db,None)['existing']
    voucher=db.get(models.Voucher,saved['voucher_id'])
    voucher.entries[-1].account_id=db.query(models.Account).filter_by(code='6602').one().id
    db.flush()
    with pytest.raises(HTTPException):review_voucher(db,voucher.id,None)


def test_prepaid_transfer_and_current_settlement_difference(ledger):
    db,doc,origin,pay=prepare(ledger,'1123','debit')
    inv=doc('invoice',buyer_name='本企业',buyer_tax_id='BUYER',seller_name='供应商',seller_tax_id='SELLER',
        invoice_no='12345001',description='办公服务费',total_amount='30',net_amount='30',tax_amount='0',
        issued_on='2026-12-03',occurred_on='2026-12-03',service_period='2026-12')
    proposal,balances=build(db,[inv],origin.voucher_no,'预付结转')
    assert Decimal(balances[0]['remaining'])==70
    saved=_save_reconciled_draft(db,[inv.id],proposal)
    review_voucher(db,saved['voucher_id'],None)
    ensure_postable(db,db.get(models.Voucher,saved['voucher_id']))


@pytest.mark.parametrize('value',['90','110'])
def test_difference_requires_current_invoice_not_prior_error(ledger,value):
    db,doc,origin,pay=prepare(ledger)
    receipt=pay(1,value)
    inv=doc('invoice',buyer_name='本企业',buyer_tax_id='BUYER',seller_name='供应商',seller_tax_id='SELLER',
        invoice_no='12345002',description='办公服务费',total_amount=value,net_amount=value,tax_amount='0',
        issued_on='2026-12-03',service_period='2026-12',difference_type='前期差错')
    with pytest.raises(HTTPException):build(db,[receipt,inv],origin.voucher_no,'差额结算')
    inv.extracted_fields={**inv.extracted_fields,'difference_type':{'value':'本期结算差价'}}
    proposal,_=build(db,[receipt,inv],origin.voucher_no,'差额结算')
    saved=_save_reconciled_draft(db,[receipt.id,inv.id],proposal)
    review_voucher(db,saved['voucher_id'],None)
    ensure_postable(db,db.get(models.Voucher,saved['voucher_id']))
    assert sum(e.debit for e in db.get(models.Voucher,saved['voucher_id']).entries)==max(100,Decimal(value))


def test_stale_balance_and_system_link_cannot_be_detached(ledger):
    from app.routers.vouchers import delete_link, delete_voucher
    db,doc,origin,pay=prepare(ledger)
    first,second=pay(1,'70'),pay(2,'70')
    request=SettlementRequest(origin_no=origin.voucher_no,kind='分次付款',document_ids=[first.id])
    old=settlement_plan(first.id,request,db,None)
    other,_=build(db,[second],origin.voucher_no,'分次付款')
    result=_save_reconciled_draft(db,[second.id],other)
    with pytest.raises(HTTPException):settlement_confirm(first.id,SettlementConfirmation(**request.model_dump(),token=old['token']),db,None)
    with pytest.raises(HTTPException):delete_link(db.query(models.VoucherLink).one().id,db)
    with pytest.raises(HTTPException):delete_voucher(origin.id,db)
    delete_voucher(result['voucher_id'],db)
    # 普通删除接口释放原件和系统占用。
    proposal,bal=build(db,[first],origin.voucher_no,'分次付款')
    assert Decimal(bal[0]['remaining'])==30


def test_explicit_reference_auto_upload_saves_partial_once(ledger):
    db,doc,origin,pay=prepare(ledger)
    receipt=pay(1,'35')
    receipt.extracted_fields={**receipt.extracted_fields,
        'settlement_origin':{'value':origin.voucher_no},'settlement_kind':{'value':'分次付款'}}
    db.flush()
    request=UploadSelection(document_ids=[receipt.id])
    result=complete_upload(request,db,None)
    assert result['status']=='draft'
    assert Decimal(result['settlements'][0]['remaining'])==65
    assert complete_upload(request,db,None)['existing']
    assert db.query(models.VoucherLink).count()==1


def test_unlinked_legacy_manual_settlement_requires_reconciliation(ledger):
    db,doc,origin,pay=prepare(ledger)
    old=models.Voucher(tenant_id=1,voucher_no='旧人工付款',voucher_date=date(2026,11,5),status='posted',
        customer_id=origin.customer_id,total_debit=20,total_credit=20)
    old.entries=[models.VoucherEntry(tenant_id=1,line_no=1,account_id=origin.entries[0].account_id,debit=20),
        models.VoucherEntry(tenant_id=1,line_no=2,account_id=db.query(models.Account).filter_by(code='1002').one().id,credit=20)]
    db.add(old);db.flush()
    with pytest.raises(HTTPException) as exc:build(db,[pay(1,'90')],origin.voucher_no,'分次付款')
    assert '未明确来源' in exc.value.detail
