from copy import deepcopy
from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app import models
from app.database import Base,get_db
from app.tenant import get_current_tenant,set_current_tenant
from app.bank_disclosures import (BankIn,template,build_bank,workspace_validate,workspace_preview,bank_workbook,router,_read,CATALOG,_prev)

@pytest.fixture()
def db():
    e=create_engine('sqlite://',poolclass=StaticPool,connect_args={'check_same_thread':False});Base.metadata.create_all(e);old=get_current_tenant();set_current_tenant(1)
    with Session(e) as s:
        c=models.CompanyInfo(tenant_id=1,name='合成银行',accounting_standard='企业会计准则',industry='银行',currency='人民币');s.add(c)
        a=models.Account(tenant_id=1,code='A',name='银行存款',category='asset',direction='debit');l=models.Account(tenant_id=1,code='L',name='借款',category='liability',direction='credit');q=models.Account(tenant_id=1,code='Q',name='股本',category='equity',direction='credit');s.add_all([a,l,q]);s.flush()
        v=models.Voucher(tenant_id=1,voucher_no='SYN-OPEN',voucher_date=date(2024,1,1),status='posted',total_debit=2500000000,total_credit=2500000000);s.add(v);s.flush()
        s.add_all([models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=a.id,line_no=1,debit=2500000000),models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=l.id,line_no=2,credit=1500000000),models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=q.id,line_no=3,credit=1000000000)]);s.commit();yield s,c
    set_current_tenant(old);e.dispose()

def example(tier='second',systemic=False):
    from app.bank_disclosures import _synthetic_input
    return _synthetic_input(tier,systemic)

def get(r,code,line,column=0):
    sheet=next(s for s in r['sheets'] if s['code']==code);row=next(x for x in sheet['rows'] if x['line']==line)
    return row['cells'][sheet['columns'][column]]

@pytest.mark.parametrize('tier,systemic',[('first',True),('first',False),('second',False),('third',False)])
def test_official_variants_exact_rows_and_hand_capital_ratios(db,tier,systemic):
    s,_=db;r=build_bank(s,BankIn(**example(tier,systemic)));assert r['bank_ready'],r['pending']+r['errors']
    assert not r['filing_ready'] and len(r['periods_required'])==(2 if tier=='third' else 5)
    if tier=='third':assert Decimal(get(r,'T3','6'))==9 and Decimal(get(r,'T3','7'))==10 and Decimal(get(r,'T3','9'))==Decimal('18')
    else:
        assert Decimal(get(r,'KM1','5'))==9 and Decimal(get(r,'KM1','6'))==10 and Decimal(get(r,'KM1','7'))==12
        assert Decimal(get(r,'KM1','12'))==4
        assert len(next(x for x in r['sheets'] if x['code']=='CC1')['rows'])==(77 if systemic else 72)
        assert Decimal(get(r,'OV1','29' if systemic else '5',2))==Decimal(800)*Decimal(1000000000 if tier=='first' else 1000000)

def test_default_blank_unknowns_and_classification(db):
    s,_=db;t=template();assert len(CATALOG['tables'])==8 and sum(len(x['rows']) for x in CATALOG['tables'].values())==270
    assert t['blank']['domestic_systemic'] is None and all(x['value'] is None for x in t['blank']['periods'][0]['cells'])
    r=workspace_preview(s,t['blank']);assert not r['bank_ready'] and r['pending']
    raw=example('second');raw['periods'][0]['cells']=[c for c in raw['periods'][0]['cells'] if not(c['table']=='AUX' and c['line']=='foreign_claims')]
    assert not workspace_preview(s,raw)['bank_ready']

def test_known_low_asset_bank_not_falsely_first_or_second(db):
    s,_=db;raw=example('second')
    for p in raw['periods']:
        for c in p['cells']:
            if c['table']=='AUX' and c['line']=='foreign_claims':c['value']='0'
    r=workspace_preview(s,raw);assert not r['bank_ready'] and any('分档' in p for p in r['pending'])

def test_missing_or_extra_period_and_repeated_first_disclosure_not_exempt(db):
    s,_=db;raw=example();raw['periods'].pop();assert not workspace_preview(s,raw)['bank_ready']
    raw=example();raw['first_new_rules_report_on']='2026-12-31';raw['periods']=raw['periods'][:1]
    assert any('首次' in p for p in workspace_preview(s,raw)['pending'])
    raw['first_report_exemption_source_ref']='SYN-监管豁免到本期';assert workspace_preview(s,raw)['bank_ready']

def test_scope_and_equity_bridge_cannot_be_checkbox_only(db):
    s,_=db;raw=example('first',True);p=raw['periods'][0];p['equity_scope_adjustment']='0';assert not workspace_preview(s,raw)['bank_ready']
    raw=example();p=raw['periods'][0];next(c for c in p['cells'] if c['table']=='CC1' and c['line']=='1')['value']='900000000'
    assert any('桥接' in x for x in workspace_preview(s,raw)['pending'])

def test_nil_divisors_and_individual_capital_minima(db):
    s,_=db;raw=example('third');p=raw['periods'][0]
    for c in p['cells']:
        if c['table']=='AUX' and c['line']=='short_outflow':c['value']='0'
    assert not workspace_preview(s,raw)['bank_ready']
    raw=example('third');next(c for c in raw['periods'][0]['cells'] if c['table']=='AUX' and c['line']=='cet1_addon_pct')['value']='2'
    assert workspace_preview(s,raw)['errors']

def test_no_manual_formula_overrides_bad_columns_or_nan():
    raw=example();raw['periods'][0]['cells'].append(dict(table='CC1',line='26',value='1',source_ref='假覆盖',complete=True))
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=example();raw['periods'][0]['cells'][0]['value']='NaN'
    with pytest.raises(ValidationError):workspace_validate(raw)

def test_regulatory_scope_different_period_averaging_and_temp_exemption(db):
    s,_=db;raw=example('first',True);raw['advanced_method']=True
    assert not workspace_preview(s,raw)['bank_ready']
    raw=example();next(c for c in raw['periods'][0]['cells'] if c['table']=='AUX' and c['line']=='leverage_no_exemption')['value']='1'
    assert not workspace_preview(s,raw)['bank_ready']

def test_transition_end_and_source_hash_unchanged(db):
    s,_=db;r=workspace_preview(s,example());assert r['transition']['end_on']=='2029-01-01'
    raw=example('first',True);r=workspace_preview(s,raw);assert not r['transition']['active']
    assert CATALOG['sources']['22']['sha256']=='119e4d24da0fd5d6eaebdc32e2a8363619d7d87ac55f404a9192d930860ee953'
    r=workspace_preview(s,example('third'));assert len(r['sheets'][1]['rows'])==25

@pytest.mark.parametrize('tier,systemic',[('first',True),('second',False),('third',False)])
def test_http_excel_and_nonbank_refusal(db,tier,systemic):
    s,c=db;app=FastAPI();app.include_router(router);app.dependency_overrides[_read]=lambda:None;app.dependency_overrides[get_db]=lambda:s
    with TestClient(app) as http:
        t=http.get('/api/reports/bank-disclosures/template?year=2026');assert t.status_code==200 and t.json()['input_schema']
        r=http.post('/api/reports/bank-disclosures/preview',json=example(tier,systemic));assert r.status_code==200 and r.json()['bank_ready'],r.text
        r=http.post('/api/reports/bank-disclosures/export-excel',json=example(tier,systemic));assert r.status_code==200 and r.content.startswith(b'PK')
        book=load_workbook(BytesIO(r.content));assert ({'T3','T4'} if tier=='third' else {'KM1','CC1','OV1'}).issubset(book.sheetnames)
        assert all(cell.data_type!='f' for sheet in book for row in sheet for cell in row)
        c.industry='科技';s.commit();assert http.post('/api/reports/bank-disclosures/preview',json=example()).status_code==409


def test_known_nonaligned_minimum_and_conditional_nonzero_not_ignored(db):
    session,_=db;raw=example();raw['periods'][0]['cells'].append(dict(table='OV1',line='1',column='minimum',value='1',source_ref='SYN-矛盾已给数',complete=True))
    assert not workspace_preview(session,raw)['bank_ready']
    raw=example('first',True);next(c for c in raw['periods'][0]['cells'] if c['table']=='OV1' and c['line']=='28')['value']='1'
    assert not workspace_preview(session,raw)['bank_ready']

def test_reserve_and_systemic_requirements_cannot_be_set_to_zero(db):
    session,_=db;raw=example();next(c for c in raw['periods'][0]['cells'] if c['table']=='CC1' and c['line']=='58')['value']='0'
    assert not workspace_preview(session,raw)['bank_ready']
    raw=example('first',True);next(c for c in raw['periods'][0]['cells'] if c['table']=='CC1' and c['line']=='60')['value']='0'
    assert not workspace_preview(session,raw)['bank_ready']

def test_not_applicable_liquidity_and_actual_disclosure_examples(db):
    session,_=db;r=workspace_preview(session,example());assert '不适用' in get(r,'KM1','17')
    t=template();assert len(t['blank']['periods'])==5 and len(t['examples'])==3
    assert t['examples'][0]['synthetic']
    assert workspace_preview(session,t['examples'][1]['input'])['bank_ready']


def test_first_effective_year_uses_real_available_comparatives(db):
    from app.bank_disclosures import _synthetic_input
    session,_=db
    for tier in ['second','third']:
        result=workspace_preview(session,_synthetic_input(tier,False,2024))
        assert result['bank_ready'],result['pending']
        assert len(result['periods_required'])==(2 if tier=='third' else 4)


def test_small_bank_liquidity_floor_cannot_be_checkbox_pass(db):
    session,_=db;raw=example()
    next(c for c in raw['periods'][0]['cells'] if c['table']=='AUX' and c['line']=='liquid_assets')['value']='1'
    result=workspace_preview(session,raw)
    assert not result['bank_ready'] and any('25%' in x for x in result['errors'])

@pytest.mark.parametrize('assets,claims,debts,expected',[
    ('500000000000','0','0','first'),
    ('499999999999','0','0','second'),
    ('300000000000','15000000000','15000000000','first'),
    ('300000000001','15000000000','15000000000','second'),
    ('200000000000','14999999999','15000000000','second'),
    ('10000000000','0','0','second'),
    ('9999999999','0','0','third'),
    ('9999999999','1','0','second'),
])
def test_article6_independent_boundary_overseas_sum_and_ten_percent(assets,claims,debts,expected):
    from app.bank_disclosures import quantitative_class
    # 手算：150亿+150亿=300亿；除3000亿=10%，多一元分母即不足10%。
    assert quantitative_class(Decimal(assets),Decimal(claims),Decimal(debts))==expected


def test_missing_basis_and_wrong_2022_date_cannot_be_complete_pass(db):
    session,_=db;raw=example('third');raw.pop('classification')
    result=workspace_preview(session,raw);assert not result['bank_ready'] and any('基准' in x for x in result['pending'])
    raw=example('third');raw['classification']['baseline']['as_of']='2023-12-31'
    assert any('2022' in x for x in workspace_preview(session,raw)['pending'])


def test_third_current_exposure_20bn_not_book_assets_classification(db):
    session,_=db;raw=example('third')
    for p in raw['periods']:
        for c in p['cells']:
            if c['table']=='AUX' and c['line'] in ['leverage_exposure','leverage_no_exemption']:c['value']='20000000000'
    # 账面资产仍25亿，附19余额200亿；不得以账面资产直接判第三档。
    for point in raw['classification']['monitoring']:point['adjusted_exposure']='20000000000'
    result=workspace_preview(session,raw)
    assert not result['bank_ready'] and any('连续四季度' in x for x in result['pending'])


def test_three_quarter_change_does_not_reclassify_historical_comparatives(db):
    session,_=db;raw=example('third')
    for p in raw['periods']:
        for c in p['cells']:
            if c['table']=='AUX' and c['line'] in ['leverage_exposure','leverage_no_exemption']:c['value']='20000000000'
    for point in raw['classification']['monitoring'][:3]:point['adjusted_exposure']='20000000000'
    result=workspace_preview(session,raw)
    assert result['bank_ready'],result['pending']+result['errors']
    assert result['classification']['baseline_class']=='third'
    assert result['classification']['observed_classes']['2026-12-31']=='second'


def test_four_quarter_switch_requires_timely_report_and_effective_evidence(db):
    session,_=db;raw=example('second')
    # 原基准第三档；2025Q4—2026Q3持续第二档，10月报告，11月生效。
    c=raw['classification'];c['baseline'].update(adjusted_exposure='5000000000',foreign_claims='0')
    prior=dict(c['monitoring'][0],as_of='2025-12-31');c['monitoring'].append(prior)
    result=workspace_preview(session,raw);assert not result['bank_ready']
    c.update(approved_class='second',reported_on='2026-10-15',effective_on='2026-11-01',transition_source_ref='SYN-监管收件与档次适用确认及衔接方案')
    result=workspace_preview(session,raw);assert result['bank_ready'],result['pending']
    c['reported_on']='2026-11-02';assert not workspace_preview(session,raw)['bank_ready']


def test_current_classification_measurement_must_match_actual_annex19(db):
    session,_=db;raw=example('third');raw['classification']['monitoring'][0]['adjusted_exposure']='9000000000'
    result=workspace_preview(session,raw);assert not result['bank_ready'] and any('实际杠杆' in x for x in result['pending'])
