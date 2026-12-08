"""同期间分项申报不能逐条与整个期间账务比较。全部为隔离合成数据。"""
from datetime import date
from decimal import Decimal
import pytest
from app import models,tax_reconcile
from app.tenant import install_tenant_isolation,set_current_tenant
from tests.test_tax_reconciliation import _new_db,_account,_entry,_voucher

@pytest.fixture
def db():
    install_tenant_isolation();set_current_tenant(1)
    session=_new_db()
    tax=_account('2221','应交税费','liability','credit')
    expense=_account('6403','税金及附加','profit','debit')
    bank=_account('1002','银行存款','asset','debit')
    session.add_all([tax,expense,bank]);session.flush()
    session.add(_voucher('SYN计提',date(2026,7,31),'合成计提',[
        _entry(1,expense,'印花税',debit='1.52'),_entry(2,tax,'应交印花税',credit='1.52')]))
    session.commit()
    yield session,tax,bank
    session.close();set_current_tenant(None)

def filing(db,amount,**changes):
    values=dict(tax_type='stamp',taxpayer_type='enterprise',period='2026Q3',
      period_start=date(2026,7,1),period_end=date(2026,9,30),tax_amount=Decimal(amount),
      tax_basis=0,paid_amount=0,status='filed',note='合成分项')
    values.update(changes);row=models.TaxFiling(**values);db.add(row);db.commit();return row

def test_two_stamp_items_compare_total_not_each_item(db):
    session,_,_=db;a=filing(session,'1.38');b=filing(session,'.14',period='第三季度')
    rows=tax_reconcile.audit(session)['filings']
    assert not any(i['code']=='filing_amount_mismatch' for r in rows for i in r['issues'])
    assert all(r['comparison_status']=='matched' and r['group_tax_amount']==1.52 for r in rows)
    assert all(set(r['group_filing_ids'])=={a.id,b.id} for r in rows)

def test_paid_item_stays_in_group_and_payment_does_not_erase_accrual(db):
    session,tax,bank=db
    filing(session,'1.38',status='paid',paid_amount=Decimal('1.38'));filing(session,'.14')
    session.add(_voucher('SYN缴税',date(2026,8,2),'合成缴税',[
        _entry(1,tax,'应交印花税',debit='1.38'),_entry(2,bank,'',credit='1.38')]))
    session.commit();rows=tax_reconcile.audit(session)['filings']
    assert all(r['account_balance']==1.52 and r['comparison_status']=='matched' for r in rows)

def test_real_group_difference_and_zero_filing_are_not_hidden(db):
    session,_,_=db;filing(session,'1.38');filing(session,'0')
    rows=tax_reconcile.audit(session)['filings']
    assert all(r['comparison_status']=='mismatch' for r in rows)
    issues=[i for i in tax_reconcile.audit(session)['issues'] if i['code']=='filing_amount_mismatch']
    assert len(issues)==1 and '1.38' in issues[0]['message'] and '1.52' in issues[0]['message']

def test_other_period_and_natural_person_do_not_enter_enterprise_group(db):
    session,_,_=db;filing(session,'1.52')
    other=filing(session,'20',period_start=date(2026,10,1),period_end=date(2026,12,31))
    person=filing(session,'30',taxpayer_type='individual')
    rows={r['filing_id']:r for r in tax_reconcile.audit(session)['filings']}
    assert rows[other.id]['comparison_status']=='mismatch'
    assert rows[person.id]['comparison_status']=='unavailable'
    assert next(r for i,r in rows.items() if i not in [other.id,person.id])['comparison_status']=='matched'

def test_unknown_dates_are_unverified_not_consistent(db):
    session,_,_=db;f=filing(session,'1.52',period_start=None,period_end=None)
    row=next(r for r in tax_reconcile.audit(session)['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='unavailable'
    assert any(i['code']=='filing_comparison_unavailable' for i in row['issues'])

def test_tenant_and_unposted_records_cannot_change_group(db):
    session,tax,_=db
    own=filing(session,'1.52')
    set_current_tenant(2);filing(session,'50');set_current_tenant(1)
    voucher=_voucher('SYN草稿',date(2026,7,31),'未过账',[_entry(1,tax,'应交印花税',credit='100')])
    voucher.status='draft';session.add(voucher);session.commit()
    rows=tax_reconcile.audit(session)['filings']
    assert len(rows)==1 and rows[0]['group_filing_ids']==[own.id]
    assert rows[0]['comparison_status']=='matched'

def test_http_contract_retains_group_evidence(db):
    from app.schemas_read import TaxAuditOut
    session,_,_=db;filing(session,'1.38');filing(session,'.14')
    body=TaxAuditOut.model_validate(tax_reconcile.audit(session)).model_dump()
    assert all(r['comparison_status']=='matched' and len(r['group_filing_ids'])==2 for r in body['filings'])
    assert all('缴税借方不冲减计提' in r['comparison_basis'] for r in body['filings'])

def test_real_shape_annual_and_december_overlap_is_not_auto_added_or_bound_by_amount(db):
    session,tax,_=db
    # Reproduce the anonymized real shape: July 6 paid, July .14, December 1.38.
    for v in list(session.query(models.Voucher).all()):session.delete(v)
    session.flush()
    expense=_account('6602','合成管理费用','profit','debit');session.add(expense);session.flush()
    for number,day,credit,debit in [('A',date(2026,7,10),'6','0'),('B',date(2026,7,28),'0','6'),('C',date(2026,7,31),'.14','0'),('D',date(2026,12,1),'1.38','0')]:
        session.add(_voucher('SYN-'+number,day,'合成印花税',[_entry(1,tax,'应交印花税',credit=credit,debit=debit),_entry(2,expense,'',debit=credit,credit=debit)]))
    annual=filing(session,'.14',period_start=date(2026,1,1),period_end=date(2026,12,31))
    monthly=filing(session,'1.38',period_start=date(2026,12,1),period_end=date(2026,12,31))
    rows={r['filing_id']:r for r in tax_reconcile.audit(session)['filings']}
    assert rows[annual.id]['group_filing_ids']==[annual.id]
    assert rows[annual.id]['account_balance']==7.52
    assert rows[annual.id]['current_balance']==1.52
    assert rows[monthly.id]['account_balance']==1.38
    for row in rows.values():
        assert row['comparison_status']=='unavailable'
        assert any(i['code']=='filing_period_overlap' for i in row['issues'])
        assert not any(i['code']=='filing_amount_mismatch' for i in row['issues'])

def test_confirmed_annual_books_scope_excludes_explicit_contract_tax(db):
    session,tax,_=db
    # Existing .1.52 tax entry is explicitly marked as books in this synthetic case.
    entry=session.query(models.VoucherEntry).filter_by(account_id=tax.id).one()
    entry.summary='营业账簿印花税'
    other=_voucher('SYN合同',date(2026,7,1),'购销合同印花税',[_entry(1,tax,'应交印花税',credit='6')])
    session.add(other)
    a=filing(session,'.14',tax_item='营业账簿',period_start=date(2026,1,1),period_end=date(2026,12,31))
    b=filing(session,'1.38',tax_item='营业账簿',period_start=date(2026,1,1),period_end=date(2026,12,31))
    contract=filing(session,'6',tax_item='买卖合同',period_start=date(2026,7,1),period_end=date(2026,7,1))
    rows={r['filing_id']:r for r in tax_reconcile.audit(session)['filings']}
    for ident in [a.id,b.id]:
        assert rows[ident]['tax_item']=='营业账簿'
        assert rows[ident]['account_balance']==1.52
        assert rows[ident]['comparison_status']=='matched'
        assert set(rows[ident]['group_filing_ids'])=={a.id,b.id}
    assert rows[contract.id]['account_balance']==6

def test_unknown_ledger_scope_cannot_silently_disappear_from_books_check(db):
    session,tax,_=db
    filing(session,'1.52',tax_item='营业账簿')
    row=tax_reconcile.audit(session)['filings'][0]
    assert row['comparison_status']=='unavailable'
    assert any(i['code']=='filing_tax_item_unknown' for i in row['issues'])


def test_legacy_note_scope_is_explained_without_changing_record(db):
    session,tax,_=db
    session.query(models.VoucherEntry).filter_by(account_id=tax.id).one().summary='资金账簿印花税'
    f=filing(session,'1.52',note='营业账簿印花税')
    row=tax_reconcile.audit(session)['filings'][0]
    assert row['comparison_status']=='matched' and row['tax_item']=='营业账簿'
    assert f.tax_item==''

def test_legacy_service_label_is_not_invented_as_statutory_tax_item(db):
    session,tax,_=db
    session.query(models.VoucherEntry).filter_by(account_id=tax.id).one().summary='营业账簿印花税'
    session.add(_voucher('SYN历史服务',date(2026,7,1),'服务合同印花税',[_entry(1,tax,'应交印花税',credit='6')]))
    a=filing(session,'1.52',tax_item='营业账簿')
    old=filing(session,'6',note='服务合同',period_start=date(2026,7,1),period_end=date(2026,7,1))
    rows={r['filing_id']:r for r in tax_reconcile.audit(session)['filings']}
    assert rows[a.id]['comparison_status']=='matched' and rows[a.id]['account_balance']==1.52
    assert rows[a.id]['other_tax_item_credits']=={'历史服务合同（税目待核）':6.0}
    assert rows[old.id]['comparison_status']=='unavailable'

def test_paid_stamp_on_contract_date_without_period_accrual_is_evidence_review_not_false_zero_mismatch(db):
    session,_,_=db
    f=filing(session,'3',status='paid',paid_amount=Decimal('3'),note='车辆租赁合同',period_start=date(2026,7,15),period_end=date(2026,7,15))
    row=next(r for r in tax_reconcile.audit(session)['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='unavailable'
    assert any(i['code']=='stamp_paid_basis_unconfirmed' for i in row['issues'])
    assert not any(i['code']=='filing_amount_mismatch' for i in row['issues'])


def test_paid_status_and_zero_recorded_payment_is_not_silently_consistent(db):
    session,_,_=db;f=filing(session,'1.52',status='paid',paid_amount=Decimal('0'))
    row=next(r for r in tax_reconcile.audit(session)['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='review'
    assert any(i['code']=='filing_paid_state_amount' for i in row['issues'])
