from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models, stamp_contract_review as service, tax_reconcile
from app.database import Base
from app.tenant import install_tenant_isolation, set_current_tenant


@pytest.fixture
def db():
    engine = create_engine('sqlite:///:memory:')
    Base.metadata.create_all(engine)
    install_tenant_isolation()
    set_current_tenant(1)
    with Session(engine) as session:
        session.add(models.CompanyInfo(name='SYNTHETIC', taxpayer_kind='small'))
        session.commit()
        yield session
    set_current_tenant(None)
    engine.dispose()


def contract(db, number='SYN-001', **kwargs):
    values = dict(contract_no=number, name='设备租赁合同', category='lease', status='active',
                  amount=Decimal('10600'), tax_amount=Decimal('600'), tax_rate=6,
                  sign_date=date(2026, 3, 1), note='增值税税额单独列明')
    values.update(kwargs)
    row = models.Contract(**values)
    db.add(row); db.flush()
    return row


def book(db, contracts, amount='5', note='合同税费'):
    account = models.Account(code='9999', name='应交税费', category='liability', direction='credit')
    db.add(account); db.flush()
    v = models.Voucher(voucher_no='SYN-V', voucher_date=date(2026, 3, 5), status='posted',
                       total_debit=Decimal(amount), total_credit=Decimal(amount), note=note)
    db.add(v); db.flush()
    db.add(models.VoucherEntry(voucher_id=v.id, account_id=account.id, line_no=1,
                              summary='计提租赁合同印花税', sub_account='应交印花税', credit=Decimal(amount), debit=0))
    for c in contracts:
        db.add(models.ContractVoucherLink(contract_id=c.id, voucher_id=v.id, note='SYN'))
    db.flush()
    return v


def filing(db, amount='5', **kwargs):
    values = dict(tax_type='stamp', tax_item='租赁合同', taxpayer_type='enterprise', period='SYN-Q1',
                  period_start=date(2026, 1, 1), period_end=date(2026, 3, 31), tax_basis=10000,
                  tax_amount=Decimal(amount), paid_amount=0, status='filed', note='SYN')
    values.update(kwargs)
    f = models.TaxFiling(**values); db.add(f); db.flush()
    return f


def test_three_way_lease_review_uses_stamp_entries_not_contract_cash_or_tax_account_code(db):
    c = contract(db); v = book(db, [c]); f = filing(db)
    result = service.review(db, date(2026, 12, 31))
    row = result['contracts'][0]
    assert row['estimated_tax'] == row['book_tax'] == 5
    assert row['calculation_ready'] and not row['issues']
    assert row['vouchers'][0]['voucher_id'] == v.id and row['filing_ids'] == [f.id]
    assert result['filing_comparisons'][0]['status'] == '候选合计一致'


def test_auto_calculated_vat_does_not_prove_original_contract_separately_states_vat(db):
    c = contract(db, note='系统按税率自动计算')
    book(db, [c]); filing(db)
    row = service.review(db, date(2026, 12, 31))['contracts'][0]
    assert not row['calculation_ready']
    assert row['tax_basis_candidate'] == 10600
    assert 'stamp_contract_vat' in {i['code'] for i in row['issues']}
    assert 'stamp_contract_book_difference' not in {i['code'] for i in row['issues']}


def test_one_voucher_for_two_contracts_never_duplicates_whole_tax_to_each(db):
    a = contract(db); b = contract(db, number='SYN-002')
    book(db, [a, b], '10'); filing(db, '10')
    result = service.review(db, date(2026, 12, 31))
    assert all(r['book_tax'] is None and not r['vouchers'] for r in result['contracts'])
    assert all(any(i['code'] == 'stamp_contract_shared_voucher' for i in r['issues']) for r in result['contracts'])


def test_service_or_private_loan_is_not_automatically_technical_or_bank_loan(db):
    contract(db, name='咨询服务合同', category='service')
    contract(db, number='SYN-002', name='个人借款合同', category='loan')
    rows = service.review(db, date(2026, 12, 31))['contracts']
    assert rows[0]['estimated_tax'] is None and not rows[0]['calculation_ready']
    assert any(i['code'] == 'stamp_contract_lender' for i in rows[1]['issues'])


def test_signed_terminated_contract_still_reviewed_draft_future_and_missing_date_separate(db):
    contract(db, status='terminated')
    contract(db, number='SYN-002', status='draft')
    contract(db, number='SYN-003', sign_date=date(2027, 1, 1))
    contract(db, number='SYN-004', sign_date=None)
    rows = service.review(db, date(2026, 12, 31))['contracts']
    assert {r['contract_no'] for r in rows} == {'SYN-001', 'SYN-004'}
    assert any(i['code'] == 'stamp_contract_date' for i in rows[1]['issues'])


def test_full_contract_number_does_not_match_longer_number(db):
    c = contract(db)
    book(db, [], note='SYN-0010 支付租赁合同印花税')
    row = service.review(db, date(2026, 12, 31))['contracts'][0]
    assert row['book_tax'] is None and row['link_method'] == '无关联证据'


def test_overlapping_returns_not_reported_as_agreement_and_expired_relief_not_used(db):
    contract(db); filing(db)
    filing(db, period_end=date(2026, 12, 31))
    result = service.review(db, date(2026, 12, 31))
    assert all(r['status'] == '待补税源事实' for r in result['filing_comparisons'])
    contract(db, number='SYN-2028', sign_date=date(2028, 1, 1))
    row = service.review(db, date(2028, 12, 31))['contracts'][-1]
    assert row['estimated_tax'] == 10


def test_contract_tax_evidence_tenant_filtered_and_dashboard_redacted(db):
    contract(db)
    set_current_tenant(2)
    contract(db, number='SYN-T2')
    set_current_tenant(1)
    result = tax_reconcile.audit(db, date(2026, 12, 31), include_personal_details=False)
    assert result['contract_stamp'] == {}
    assert all('SYN-' not in i['title'] for i in result['issues'])
    assert [r['contract_no'] for r in service.review(db, date(2026, 12, 31))['contracts']] == ['SYN-001']


def test_mixed_tax_items_negative_vat_statement_and_mixed_link_types_are_exceptions(db):
    a = contract(db, name='买卖合同及租赁合同', note='未按约定将增值税税额单独列明')
    contract(db, number='SYN-002')
    book(db,[a],note='SYN-002 租赁合同印花税')
    rows = service.review(db,date(2026,12,31))['contracts']
    assert not rows[0]['calculation_ready']
    assert rows[0]['tax_basis_candidate']==10600
    assert any(i['code']=='stamp_contract_mixed_items' for i in rows[0]['issues'])
    assert all(r['book_tax'] is None for r in rows)
