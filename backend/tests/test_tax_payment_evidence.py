"""真实形态合成金标：直接费用化、跨期缴纳及滞纳金分离，不按同额猜配。"""
from datetime import date
from decimal import Decimal
import pytest
from sqlalchemy import select
from app import models,tax_reconcile
from app.tenant import set_current_tenant
from tests.test_payments import ledger,keys


def setup(ledger,tmp_path,*,kind='stamp',late='0',paid='3',tax='3',note='车辆租赁合同',period='202607',start=date(2026,7,15),end=date(2026,7,15),payment_date=date(2026,7,28)):
    db,t,u,e=ledger;set_current_tenant(t.id)
    bank=models.Account(code='1002',name='银行存款',category='asset',direction='debit')
    expense=models.Account(code='6403',name='营业税金及附加',category='profit',direction='debit')
    payable=models.Account(code='2221',name='应交税费',category='liability',direction='credit')
    penalty=models.Account(code='6711',name='营业外支出',category='profit',direction='debit')
    db.add_all([bank,expense,payable,penalty]);db.flush()
    label='印花税' if kind=='stamp' else '企业所得税';amount=Decimal(tax);fee=Decimal(late)
    voucher=models.Voucher(voucher_no='记-合成缴款-001',voucher_date=payment_date,status='posted',note=note+label,total_debit=amount+fee,total_credit=amount+fee)
    voucher.entries=[models.VoucherEntry(line_no=1,summary=note+label,account_id=expense.id if kind=='stamp' else payable.id,sub_account=label,debit=amount,credit=0),
        models.VoucherEntry(line_no=2,summary='支付'+note+label,account_id=bank.id,sub_account='银行',debit=0,credit=amount+fee)]
    if fee:voucher.entries.append(models.VoucherEntry(line_no=3,summary='税收滞纳金',account_id=penalty.id,sub_account='税收滞纳金',debit=fee,credit=0))
    db.add(voucher);db.flush()
    for item in ('receipt','tax_payment'):
        path=tmp_path/(item+'.bin');path.write_bytes(b'synthetic evidence')
        db.add(models.Attachment(voucher_id=voucher.id,kind=item,original_name=item,stored_path=str(path),mime_type='application/octet-stream',size_bytes=18))
    if kind=='cit':
        income_tax=models.Account(code='6801',name='所得税费用',category='profit',direction='debit');db.add(income_tax);db.flush()
        accrued=models.Voucher(voucher_no='记-合成计提-001',voucher_date=end,status='posted',note='计提'+note+label,total_debit=amount,total_credit=amount)
        accrued.entries=[models.VoucherEntry(line_no=1,summary=accrued.note,account_id=income_tax.id,debit=amount,credit=0),models.VoucherEntry(line_no=2,summary=accrued.note,account_id=payable.id,sub_account='应交企业所得税',debit=0,credit=amount)]
        db.add(accrued)
    filing=models.TaxFiling(tax_type=kind,taxpayer_type='enterprise',period=period,period_start=start,period_end=end,tax_amount=paid,paid_amount=paid,note=note,filed_date=payment_date,status='paid')
    db.add(filing);db.commit();return db,filing,voucher,payable


def row(db,filing):return next(r for r in tax_reconcile.audit(db,date(2026,12,17))['filings'] if r['filing_id']==filing.id)


def test_direct_expense_payment_matches_without_fictitious_2221_accrual(ledger,tmp_path):
    db,f,v,a=setup(ledger,tmp_path)
    result=row(db,f)
    assert result['comparison_status']=='payment_matched' and result['account_balance']==0
    assert result['payment_evidence'][0]['tax_amount']==3
    assert not any(i['code']=='stamp_paid_basis_unconfirmed' for i in result['issues'])


def test_tax_and_late_fee_are_not_merged_into_declared_tax(ledger,tmp_path):
    db,f,v,a=setup(ledger,tmp_path,late='.04',paid='6.04',tax='6',note='技术服务合同',period='202606',start=date(2026,6,30),end=date(2026,6,30))
    result=row(db,f);assert result['comparison_status']=='review'
    proof=result['payment_evidence'][0];assert proof['tax_amount']==6 and proof['late_fee_amount']==.04 and proof['bank_amount']==6.04
    assert any(i['code']=='filing_tax_late_fee_mixed' for i in result['issues'])
    assert any(i['code']=='filing_tax_item_unknown' for i in result['issues'])


def test_cit_next_quarter_payment_is_shown_but_does_not_overwrite_zero_paid_field(ledger,tmp_path):
    db,f,v,a=setup(ledger,tmp_path,kind='cit',paid='1691.38',tax='1691.38',note='2026年第3季度',period='2026Q3',start=date(2026,1,1),end=date(2026,9,18),payment_date=date(2026,10,8))
    f.paid_amount=0;db.commit()
    result=row(db,f)
    assert result['payment_evidence'][0]['date']=='2026-10-08'
    assert result['comparison_status']=='review' and f.paid_amount==0
    assert any(i['code']=='filing_paid_state_amount' and v.voucher_no in i['message'] for i in result['issues'])


def test_same_amount_for_other_contract_and_missing_receipt_do_not_match(ledger,tmp_path):
    db,f,v,a=setup(ledger,tmp_path)
    f.note='服务器租赁合同';db.commit();assert row(db,f)['payment_evidence']==[]
    f.note='车辆租赁合同';db.commit();(tmp_path/'tax_payment.bin').unlink()
    assert row(db,f)['comparison_status']=='unavailable' and not row(db,f)['payment_evidence']


def test_draft_or_foreign_voucher_cannot_be_payment_evidence(ledger,tmp_path):
    db,f,v,a=setup(ledger,tmp_path)
    v.status='draft';db.commit();assert not row(db,f)['payment_evidence']
    other=models.Tenant(name='另一合成税务企业',code='tax-payment-other');db.add(other);db.flush()
    v.status='posted';v.tenant_id=other.id;db.commit();assert not row(db,f)['payment_evidence']


def test_multiple_semantic_candidates_require_review(ledger,tmp_path):
    db,f,v,a=setup(ledger,tmp_path)
    other=models.Voucher(voucher_no='记-合成缴款-002',voucher_date=v.voucher_date,status='posted',note=v.note,total_debit=v.total_debit,total_credit=v.total_credit)
    other.entries=[models.VoucherEntry(line_no=x.line_no,summary=x.summary,account_id=x.account_id,sub_account=x.sub_account,debit=x.debit,credit=x.credit) for x in v.entries]
    db.add(other);db.flush()
    for x in v.attachments:db.add(models.Attachment(voucher_id=other.id,kind=x.kind,original_name=x.original_name,stored_path=x.stored_path,mime_type=x.mime_type,size_bytes=x.size_bytes))
    db.commit();result=row(db,f)
    assert result['comparison_status']=='review' and len(result['payment_evidence'])==2
