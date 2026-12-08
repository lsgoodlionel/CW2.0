"""个人支付分类及个税联审，全部为隔离合成数据。"""
from datetime import date
from decimal import Decimal
import pytest
from sqlalchemy import select
from app import models,tax_reconcile
from app.personal_income_tax import calculate,review
from app.tenant import install_tenant_isolation,set_current_tenant
from tests.test_tax_reconciliation import _new_db,_account,_entry,_voucher

@pytest.fixture
def db():
    install_tenant_isolation();set_current_tenant(1);s=_new_db()
    accounts={c:_account(c,n,cat,d) for c,n,cat,d in [('1002','银行存款','asset','debit'),('6602','管理费用','profit','debit'),('2221','应交税费','liability','credit'),('2211','应付职工薪酬','liability','credit'),('1221','其他应收款','asset','debit')]}
    parties=[models.Customer(name='合成个人甲',party_type='individual'),models.Customer(name='合成个人乙',party_type='individual')]
    s.add_all([*accounts.values(),*parties]);s.commit()
    yield s,accounts,parties
    s.close();set_current_tenant(None)

def pay(db,person,amount,text='车辆租赁费',day=date(2026,11,23),status='posted',withheld='0',code='6602',entry_text=None):
    s,a,parties=db
    gross=Decimal(amount)+Decimal(withheld)
    es=[_entry(1,a[code],'租赁费' if '租赁' in text else '',debit=str(gross)),_entry(2,a['1002'],'合成银行',credit=str(amount))]
    for e in es:e.summary=entry_text if entry_text is not None else text
    if Decimal(withheld):es.append(_entry(3,a['2221'],'应交个人所得税',credit=withheld))
    v=_voucher('SYN-'+str(s.query(models.Voucher).count()+1),day,text,es);v.customer_id=parties[person].id if person is not None else None;v.status=status
    s.add(v);s.commit();return v

def filing(db,basis='1300',tax='0',note='分类所得',start=date(2026,11,1),end=date(2026,11,30)):
    s,_,_=db;f=models.TaxFiling(tax_type='iit',taxpayer_type='individual',period='202611',period_start=start,period_end=end,tax_basis=Decimal(basis),tax_amount=Decimal(tax),paid_amount=0,status='filed',note=note)
    s.add(f);s.commit();return f

@pytest.mark.parametrize('amount,tax',[(500,0),(800,0),(1300,100),(4000,640),(5000,800)])
def test_rental_standard_rule(amount,tax):
    result=calculate('rental',Decimal(amount))
    assert result['estimated_tax']==tax
    assert result['formula'] and result['sources']


def test_distinct_people_500_800_keep_income1300_tax0(db):
    pay(db,0,'500');pay(db,1,'800','实体服务器租赁费')
    result=review(db[0],2026,date(2026,12,8))
    groups=[g for g in result['groups'] if g['period']=='2026-11']
    assert len(groups)==2 and sum(g['gross_income'] for g in groups)==1300
    assert sum(g['estimated_tax'] for g in groups)==0 and all(g['ready'] for g in groups)
    f=filing(db);row=next(r for r in tax_reconcile.audit(db[0],date(2026,12,8))['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='matched'
    assert row['income_comparison']['expected_income']==1300 and row['income_comparison']['estimated_tax']==0
    assert not any(i['code']=='filing_comparison_unavailable' for i in row['issues'])


def test_same_person_split_receipts_cannot_deduct800_twice(db):
    pay(db,0,'500');pay(db,0,'800')
    groups=review(db[0],2026,date(2026,12,8))['groups']
    assert len(groups)==1 and groups[0]['gross_income']==1300 and groups[0]['estimated_tax']==100


def test_zero_tax_is_not_zero_declared_income(db):
    pay(db,0,'500');pay(db,1,'800','服务器租赁费');f=filing(db,basis='0')
    row=next(r for r in tax_reconcile.audit(db[0],date(2026,12,8))['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='mismatch'
    assert any(i['code']=='iit_income_mismatch' for i in row['issues'])


def test_payment_month_not_expense_month_and_conflict_is_visible(db):
    pay(db,1,'800','支付2026年12月服务器租赁费',date(2026,12,2),entry_text='支付2026年10月服务器租赁费')
    result=review(db[0],2026,date(2026,12,8));g=result['groups'][0]
    assert g['period']=='2026-12' and g['estimated_tax']==0
    assert any(i['code']=='iit_period_conflict' for i in g['issues']) and not g['ready']


def test_drafts_and_other_tenants_do_not_enter_personal_income(db):
    pay(db,0,'500',status='draft')
    set_current_tenant(2);foreign=models.Customer(name='另一合成个人',party_type='individual');db[0].add(foreign);db[0].commit()
    set_current_tenant(1)
    assert review(db[0],2026,date(2026,12,8))['groups']==[]


def test_pure_accrual_does_not_generate_cash_income(db):
    s,a,p=db;v=_voucher('SYN计提',date(2026,11,30),'应付个人租金',[_entry(1,a['6602'],'租赁费',debit='500'),_entry(2,a['2211'],'',credit='500')]);v.customer_id=p[0].id;s.add(v);s.commit()
    assert review(s,2026,date(2026,12,8))['groups']==[]


def test_employee_rent_does_not_become_wages(db):
    s,_,p=db;s.add(models.Employee(name=p[0].name,status='active'));s.commit();pay(db,0,'500')
    assert review(s,2026,date(2026,12,8))['groups'][0]['income_type']=='rental'


def test_gross_includes_withheld_tax_not_only_bank_payment(db):
    pay(db,0,'800',withheld='200')
    g=review(db[0],2026,date(2026,12,8))['groups'][0]
    assert g['gross_income']==1000 and g['cash_paid']==800 and g['withheld_book']==200
    assert g['estimated_tax']==40


def test_loan_principal_is_not_personal_income(db):
    pay(db,0,'1000','员工备用金借款',code='1221')
    result=review(db[0],2026,date(2026,12,8))
    assert result['summary']['gross_income']==0
    assert any(p['income_type']=='advance' for p in result['payments'])


def test_salary_needs_cumulative_facts_and_no_pay_is_only_wage_zero(db):
    assert calculate('salary',Decimal('10000'))['estimated_tax'] is None
    r=calculate('salary',Decimal('10000'),dict(cumulative_income='20000',cumulative_deduction='10000',cumulative_withheld='150',facts_source='合成已核工资清单',confirmed=True,resident_confirmed=True))
    assert r['estimated_tax']==150
    pay(db,0,'500')
    month=next(m for m in review(db[0],2026,date(2026,12,8))['months'] if m['period']=='2026-11')
    assert month['zero_wage_candidate'] and month['income']==500


def test_invoice_attachment_does_not_automatically_waive_tax(db):
    v=pay(db,0,'1300');s,_,_=db;s.add(models.Attachment(voucher_id=v.id,kind='invoice',original_name='合成代开发票.pdf',stored_path='not-read',mime_type='application/pdf',size_bytes=10));s.commit()
    assert review(s,2026,date(2026,12,8))['groups'][0]['estimated_tax']==100


def test_negative_cash_entry_does_not_auto_refund_tax(db):
    pay(db,0,'-500','车辆租赁费红字冲回')
    result=review(db[0],2026,date(2026,12,8))
    assert result['summary']['estimated_tax'] in (0,None)
    assert any(i['code']=='iit_reversal_review' for p in result['payments'] for i in p['issues'])


def test_half_year_zero_record_does_not_prove_six_monthly_returns(db):
    f=filing(db,basis='0',note='上半年个人综合所得',start=date(2026,1,1),end=date(2026,6,30))
    row=next(r for r in tax_reconcile.audit(db[0],date(2026,12,8))['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='review'
    assert any(i['code']=='iit_period_not_monthly' for i in row['issues'])

def test_unknown_other_income_cannot_hide_behind_salary_zero_return(db):
    pay(db,0,'1000','支付个人款项');filing(db,basis='0',note='工资薪金所得')
    audit=tax_reconcile.audit(db[0],date(2026,12,8))
    assert any(i['code']=='iit_nature_unknown' for i in audit['issues'])


def test_incoming_refund_is_reviewed_but_capital_receipt_is_not_income(db):
    s,a,p=db
    for no,text in [('R','退还个人车辆租赁费'),('I','股东投入资本')]:
        v=_voucher('SYN-'+no,date(2026,11,23),text,[_entry(1,a['1002'],'',debit='500'),_entry(2,a['6602'],'',credit='500')]);v.customer_id=p[0].id;s.add(v)
    s.commit();events=review(s,2026,date(2026,12,8))['payments']
    assert len(events)==1 and events[0]['cash_paid']==-500
    assert any(i['code']=='iit_reversal_review' for i in events[0]['issues'])


def test_mixed_loan_and_rent_cannot_all_be_taxable_rent(db):
    s,a,p=db
    v=_voucher('SYN混合',date(2026,11,23),'支付车辆租赁费及员工借款',[_entry(1,a['6602'],'租赁费',debit='500'),_entry(2,a['1221'],'员工借款',debit='1000'),_entry(3,a['1002'],'',credit='1500')]);v.customer_id=p[0].id;s.add(v);s.commit()
    g=review(s,2026,date(2026,12,8))['groups'][0]
    assert g['income_type']=='unknown' and g['estimated_tax'] is None
    assert any(i['code']=='iit_mixed_business' for i in g['issues'])


def test_wage_residency_cannot_be_assumed():
    f=dict(cumulative_income=20000,cumulative_deduction=10000,cumulative_withheld=150,facts_source='SYN',confirmed=True)
    assert calculate('salary',Decimal(10000),f)['estimated_tax'] is None


def test_housing_is_not_automatically_taxed_as_movable_rental(db):
    pay(db,0,'5000','个人住房租赁费')
    g=review(db[0],2026,date(2026,12,8))['groups'][0]
    assert g['estimated_tax'] is None and not g['ready']


def test_cross_year_filing_requires_split_not_empty_year_mismatch(db):
    f=filing(db,basis='500',start=date(2025,12,1),end=date(2026,1,31))
    row=next(r for r in tax_reconcile.audit(db[0],date(2026,12,8))['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='review'
    assert not any(i['code']=='iit_income_mismatch' for i in row['issues'])

def test_salary_only_return_does_not_cover_rental_and_can_prefill_missing_scope(db):
    pay(db,0,'500');filing(db,basis='0',note='工资薪金所得')
    audit=tax_reconcile.audit(db[0],date(2026,12,8))
    assert any(i['code']=='iit_filing_candidate' for i in audit['issues'])
    month=next(m for m in audit['personal_income']['months'] if m['period']=='2026-11')
    assert month['filing_ids'] and month['draft']['tax_item']=='财产租赁所得'
    assert month['draft']['tax_basis']==500


def test_advance_label_cannot_swallow_unclassified_expense(db):
    s,a,p=db;v=_voucher('SYN备用混合',date(2026,11,23),'支付员工备用金及其他费用',[_entry(1,a['1221'],'备用金',debit='500'),_entry(2,a['6602'],'其他费用',debit='500'),_entry(3,a['1002'],'',credit='1000')]);v.customer_id=p[0].id;s.add(v);s.commit()
    r=review(s,2026,date(2026,12,8))
    assert r['payments'][0]['income_type']=='unknown' and not r['payments'][0]['excluded']
    month=next(m for m in r['months'] if m['period']=='2026-11')
    assert month['draft'] is None and month['estimated_tax'] is None


def test_partial_month_cannot_create_false_income_zero_mismatch(db):
    pay(db,0,'500');f=filing(db,basis='500',start=date(2026,11,15))
    row=next(r for r in tax_reconcile.audit(db[0],date(2026,12,8))['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='review'
    assert not any(i['code']=='iit_income_mismatch' for i in row['issues'])


def test_reimbursement_word_is_not_auto_rental_income(db):
    pay(db,0,'500','报销员工车辆租赁费用')
    r=review(db[0],2026,date(2026,12,8))
    assert r['payments'][0]['income_type']=='reimbursement'
    assert next(m for m in r['months'] if m['period']=='2026-11')['draft'] is None


def test_positive_generic_rental_preview_needs_movable_asset_fact():
    result=calculate('rental',Decimal(5000),dict(confirmed=True,facts_source='合成租约'))
    assert not result['ready']
    result=calculate('rental',Decimal(5000),dict(confirmed=True,facts_source='合成实体设备租约',asset_type='movable'))
    assert result['ready'] and result['estimated_tax']==800


def test_placeholder_tax_ids_do_not_merge_different_people(db):
    s,_,p=db;p[0].tax_number=' ';p[1].tax_number=' ';s.commit();pay(db,0,'500');pay(db,1,'800','服务器租赁费')
    gs=review(s,2026,date(2026,12,8))['groups']
    assert len(gs)==2 and all(g['estimated_tax']==0 for g in gs)


def test_unresolved_other_payment_to_same_person_blocks_zero_rental_claim(db):
    pay(db,0,'500');pay(db,0,'1000','个人款项待核')
    f=filing(db,basis='500',note='财产租赁所得')
    row=next(r for r in tax_reconcile.audit(db[0],date(2026,12,8))['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='review'


def test_zero_rental_but_nonzero_book_withholding_needs_review(db):
    pay(db,0,'495',withheld='5')
    g=review(db[0],2026,date(2026,12,8))['groups'][0]
    assert g['estimated_tax']==0 and not g['ready']
    assert any(i['code']=='iit_withheld_difference' for i in g['issues'])

def test_active_staff_zero_wage_candidate_does_not_replace_rental_income(db):
    s,_,_=db;s.add(models.Employee(name='合成在职员工',status='active',hire_date='2026-01-01'));s.commit()
    pay(db,0,'500');filing(db,basis='500',note='财产租赁所得')
    m=next(m for m in review(s,2026,date(2026,12,8))['months'] if m['period']=='2026-11')
    assert m['income']==500 and m['zero_wage_draft']['tax_item']=='工资薪金所得'
    assert m['zero_wage_draft']['tax_basis']==0 and m['zero_wage_draft']['status']=='pending'


def test_unknown_payment_blocks_wage_zero_candidate(db):
    s,_,_=db;s.add(models.Employee(name='合成在职员工',status='active'));s.commit();pay(db,0,'1000','个人款项待核')
    m=next(m for m in review(s,2026,date(2026,12,8))['months'] if m['period']=='2026-11')
    assert m['zero_wage_draft'] is None


def test_partial_range_income_uses_actual_payment_dates(db):
    pay(db,0,'500',day=date(2026,11,10));pay(db,0,'800',day=date(2026,11,23));f=filing(db,basis='800',start=date(2026,11,15))
    row=next(r for r in tax_reconcile.audit(db[0],date(2026,12,8))['filings'] if r['filing_id']==f.id)
    assert row['income_comparison']['expected_income']==800 and row['comparison_status']=='review'


def test_unsupported_old_period_does_not_crash_tax_audit(db):
    f=filing(db,basis='0',start=date(1999,11,1),end=date(1999,11,30))
    row=next(r for r in tax_reconcile.audit(db[0],date(2026,12,8))['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='unavailable'

def test_dashboard_summary_does_not_expand_personal_payment_details(db):
    import json
    pay(db,0,'1000','个人款项待核')
    result=tax_reconcile.audit(db[0],date(2026,12,8),include_personal_details=False)
    assert result['personal_income']=={}
    assert '合成个人甲' not in json.dumps(result,ensure_ascii=False)


def test_historical_calculation_rules_are_not_applied_before2019(db):
    pay(db,0,'500',day=date(2018,11,23))
    g=review(db[0],2018,date(2026,12,8))['groups'][0]
    assert not g['ready'] and g['estimated_tax'] is None

def test_company_stamp_payment_is_not_added_to_personal_rent_when_separate_lines_prove_scope(db):
    s,a,p=db;stamp=_account('6403','税金及附加','profit','debit');s.add(stamp);s.flush()
    es=[_entry(1,a['6602'],'租赁费',debit='500'),_entry(2,stamp,'印花税',debit='3'),_entry(3,a['1002'],'',credit='500'),_entry(4,a['1002'],'',credit='3')]
    for e,text in zip(es,['个人车辆租赁费','支付车辆租赁合同印花税','支付个人车辆租赁费','缴纳车辆租赁合同印花税']):e.summary=text
    v=_voucher('SYN租金企业税',date(2026,11,23),'支付车辆租金及本企业印花税',es);v.customer_id=p[0].id;s.add(v);s.commit()
    g=review(s,2026,date(2026,12,8))['groups'][0]
    assert g['gross_income']==500 and g['cash_paid']==500 and g['estimated_tax']==0 and g['ready']
    event=review(s,2026,date(2026,12,8))['payments'][0]
    assert event['company_tax_cash']==3


def test_tax_expense_without_separable_bank_lines_needs_review(db):
    s,a,p=db;stamp=_account('6403','税金及附加','profit','debit');s.add(stamp);s.flush()
    v=_voucher('SYN租金混税',date(2026,11,23),'支付车辆租赁费含税费',[_entry(1,a['6602'],'租赁费',debit='500'),_entry(2,stamp,'印花税',debit='3'),_entry(3,a['1002'],'',credit='503')]);v.customer_id=p[0].id;s.add(v);s.commit()
    assert not review(s,2026,date(2026,12,8))['groups'][0]['ready']

def test_information_only_payment_split_does_not_become_amount_exception(db):
    s,a,p=db;stamp=_account('6403','税金及附加','profit','debit');s.add(stamp);s.flush()
    es=[_entry(1,a['6602'],'租赁费',debit='500'),_entry(2,stamp,'印花税',debit='3'),_entry(3,a['1002'],'',credit='500'),_entry(4,a['1002'],'',credit='3')]
    for e,text in zip(es,['个人车辆租赁费','租赁合同印花税','个人车辆租赁费','租赁合同印花税']):e.summary=text
    v=_voucher('SYN信息分离',date(2026,11,23),'支付租金与企业税费',es);v.customer_id=p[0].id;s.add(v);s.commit();f=filing(db,basis='500')
    row=next(r for r in tax_reconcile.audit(s,date(2026,12,8))['filings'] if r['filing_id']==f.id)
    assert row['comparison_status']=='matched' and all(i['level']=='info' for i in row['issues'])

def test_housing_preview_never_returns_movable_tax_as_its_own_estimate():
    r=calculate('rental',Decimal(5000),dict(asset_type='housing',confirmed=True,facts_source='合成住房合同'))
    assert not r['ready'] and r['estimated_tax'] is None
