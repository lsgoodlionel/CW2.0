from copy import deepcopy
from decimal import Decimal
from io import BytesIO
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import ValidationError
from app.advanced_measurement import examples,template,workspace_validate,workspace_preview,measurement_workbook,router,_read,get_db

def case(kind,year=2026):return deepcopy(next(e['input'] for e in examples(year) if e['input']['kind']==kind))
def result(raw):return workspace_preview(None,raw)

@pytest.mark.parametrize('year',[2024,2026,2028])
@pytest.mark.parametrize('kind',['paa','vfa','poci','stage3'])
def test_independent_hand_examples(year,kind):
    ex=next(e for e in examples(year) if e['input']['kind']==kind);r=result(ex['input']);assert r['measurement_ready'],r['pending']
    for k,v in ex['expected'].items():assert Decimal(r['measures'][k])==Decimal(v),(k,r['measures'])
    assert all(Decimal(v)==0 for v in r['checks'].values()) and not r['filing_ready']
    assert result(workspace_validate(ex['input']))==r

@pytest.mark.parametrize('kind',['paa','vfa','poci','stage3'])
def test_blank_unknowns(kind):
    raw=template()['blank'];raw.pop('paa');raw.update(kind=kind,**{kind:{}})
    r=result(raw);assert not r['measurement_ready'] and r['pending']

def test_paa_loss_cannot_clear_boolean_or_double_amortization():
    raw=case('paa');p=raw['paa'];p.update(fulfilment_remaining='20',loss_indicator=True)
    r=result(raw);assert r['measurement_ready'] and r['measures']['lrc']=='20'
    p['loss_indicator']=False;assert not result(raw)['measurement_ready']
    raw=case('paa');p=raw['paa'];p['opening_loss_component']='30';assert not result(raw)['measurement_ready']
    p.update(fulfilment_remaining='10',loss_indicator=True);assert result(raw)['measures']['loss_change']=='-20'
    raw=case('paa');p=raw['paa'];p['acquisition_policy']='expense';assert not result(raw)['measurement_ready']
    p['acquisition_amortization']='0';assert result(raw)['measurement_ready'] and result(raw)['measures']['lrc']=='0'

def test_paa_long_coverage_and_acquisition_policy():
    raw=case('paa');p=raw['paa'];p['longest_contract_months']=24;assert not result(raw)['measurement_ready']
    p.update(approximation_basis='SYN-一般模型差额',cashflow_volatility_not_significant=True);assert result(raw)['measurement_ready']
    p.update(acquisition_policy='expense',acquisition_amortization='0');assert not result(raw)['measurement_ready']

def test_paa_nonuniform_risk_release():
    raw=case('paa');p=raw['paa'];p.update(period_start='2026-07-01',opening_lrc_excluding_loss='90',premiums_received='0',acquisition_cash='0',acquisition_amortization='0',revenue_method='expected_service')
    p['risk_periods']=[dict(starts_on='2026-01-01',ends_on='2026-06-30',weight='1',source_ref='SYN-费用',complete=True),dict(starts_on='2026-07-01',ends_on='2026-12-31',weight='3',source_ref='SYN-费用',complete=True)]
    r=result(raw);assert r['measurement_ready'] and r['measures']['revenue']=='90' and r['measures']['lrc']=='0'
    p['period_start']='2026-07-02';assert not result(raw)['measurement_ready']
    p['period_start']='2026-07-01';p['risk_periods'][1]['starts_on']='2026-06-30';assert not result(raw)['measurement_ready']

def test_paa_term_specific_claim_rate_and_no_false_exemption():
    raw=case('paa');p=raw['paa'];p['claims_annual_rate']=None;p['incurred_claims'][0]['annual_spot_rate']='.1'
    claim=deepcopy(p['incurred_claims'][0]);claim.update(key='second',paid_on='2028-12-30',amount='144',annual_spot_rate='.2');p['incurred_claims'].append(claim)
    assert result(raw)['measures']['incurred_claims_liability']=='205'
    p['claims_discount_exemption']=True;assert not result(raw)['measurement_ready']
    p['claims_discount_exemption']=False;p['incurred_claims'][1].pop('annual_spot_rate');assert not result(raw)['measurement_ready']

def test_vfa_loss_reversal_before_csm():
    raw=case('vfa');v=raw['vfa'];v.update(loss_service_allocation='0',loss_risk_release='0',loss_finance_allocation='0',loss_allocation_source_ref='SYN-期末变动后尚无后续发生',opening_csm='0',opening_loss='30',underlying_closing='1200',future_service_adverse_change='0')
    r=result(raw);assert r['measurement_ready'] and r['measures']['loss_reversed']=='30' and r['measures']['csm_closing']=='7.5'
    v['opening_csm']='10';assert not result(raw)['measurement_ready']
    raw=case('vfa');raw['vfa'].update(loss_service_allocation='0',loss_risk_release='0',loss_finance_allocation='0',loss_allocation_source_ref='SYN-期末新亏损',underlying_closing='500',future_service_adverse_change='10');r=result(raw)
    assert r['measurement_ready'] and r['measures']['loss_added']=='10' and r['measures']['csm_closing']=='0'

def test_vfa_external_investment_and_qualifying_mitigation():
    raw=case('vfa');v=raw['vfa'];v['entity_injections']='20';assert result(raw)['measures']['entity_underlying_return']=='0'
    v.update(entity_injections='0',eligible_financial_change='20',mitigation_to_profit='10');assert not result(raw)['measurement_ready']
    v.update(risk_mitigation_elected=True,written_risk_strategy=True,economic_offset=True,credit_risk_not_dominant=True,mitigation_source_ref='SYN-第43条')
    r=result(raw);assert r['measurement_ready'] and r['measures']['csm_release']=='25'
    v['mitigation_to_profit']='21';assert not result(raw)['measurement_ready']
    v['mitigation_to_profit']='-1';assert not result(raw)['measurement_ready']

@pytest.mark.parametrize('patch',[{'is_reinsurance':True},{'underlying_identified':False},{'scope_source_ref':''},{'units':[]}])
def test_vfa_scope(patch):
    raw=case('vfa');raw['vfa'].update(patch);assert not result(raw)['measurement_ready']

def test_poci_negative_cumulative_provision_permitted():
    raw=case('poci');raw['poci']['expected_paths'][0]['payments'][0]['amount']='132';r=result(raw)
    assert r['measurement_ready'] and r['measures']['cumulative_allowance']=='-10' and r['measures']['impairment_loss_or_gain']=='-10' and r['measures']['net_book']=='120'
    raw=case('stage3');raw['stage3']['expected_paths'][0]['payments'][0]['amount']='440';r=result(raw)
    assert not r['measurement_ready'] and r['measures']['loss_allowance']=='0'

def test_poci_calibration_and_actual_receipts():
    raw=case('poci');raw['poci']['initial_expected'][0]['amount']='242';assert not result(raw)['measurement_ready']
    raw=case('poci');raw['poci']['opening_cumulative_allowance']='20';assert not result(raw)['measurement_ready']
    raw=case('poci');raw['poci']['actual_receipts_complete']=False;assert not result(raw)['measurement_ready']

def test_poci_second_period_net_interest_and_actual_recovery():
    raw=case('poci');c=raw['poci'];raw.update(year=2027,measurement_date='2027-12-31');c.update(opening_on='2026-12-31',opening_net_book='100',opening_cumulative_allowance='10',final_recovery_on='2028-12-30')
    c['actual_receipts']=[dict(key='cash',paid_on='2027-12-31',amount='20',source_ref='SYN-实收',complete=True)]
    c['expected_paths'][0]['payments'][0].update(paid_on='2028-12-30',amount='88');r=result(raw)
    assert r['measurement_ready'],r['pending']
    assert r['measures']['reference_value']=='101' and r['measures']['cumulative_allowance']=='21'
    assert r['measures']['net_interest_income']=='10' and r['measures']['impairment_loss_or_gain']=='10' and r['measures']['allowance_interest_unwind']=='1'

@pytest.mark.parametrize('change',[
 lambda c:c['expected_paths'][0].update(probability='.6'),lambda c:c['expected_paths'][0]['payments'][0].update(paid_on='2026-12-31'),lambda c:c.update(final_recovery_on='2026-01-01'),lambda c:c.update(credit_status_source_ref=''),lambda c:c.update(cashflow_modification=True)])
def test_credit_guards(change):
    raw=case('stage3');change(raw['stage3']);assert not result(raw)['measurement_ready']

@pytest.mark.parametrize('change',[lambda r:r.update(year=2025),lambda r:r.update(unit='USD_million'),lambda r:r['vfa'].update(underlying_closing='NaN'),lambda r:r['vfa'].update(entity_share_closing='1.1'),lambda r:r['vfa'].update(unknown=1)])
def test_strict_finite(change):
    raw=case('vfa');change(raw)
    with pytest.raises(ValidationError):workspace_validate(raw)

def test_duplicate_and_mixed_poci():
    raw=case('stage3');raw['stage3']['expected_paths'][0]['payments']*=2
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('stage3');raw['stage3']['initial_purchase_price']='100';assert not result(raw)['measurement_ready']

def test_excel_text_not_formula():
    raw=case('poci');raw['poci']['source_ref']='=HYPERLINK("unsafe")';book=load_workbook(BytesIO(measurement_workbook(result(raw))))
    assert len(book.sheetnames)==4 and all(c.data_type!='f' for s in book for row in s for c in row)

def test_actual_http():
    app=FastAPI();app.include_router(router);app.dependency_overrides[_read]=lambda:None;app.dependency_overrides[get_db]=lambda:None
    with TestClient(app) as http:
        t=http.get('/api/reports/advanced-measurement/template?year=2026');assert t.status_code==200
        assert t.json()['input_schema'] and not t.json()['synthetic']
        for ex in t.json()['examples']:
            r=http.post('/api/reports/advanced-measurement/preview',json=ex['input']);assert r.status_code==200 and r.json()['measurement_ready'],r.text
            r=http.post('/api/reports/advanced-measurement/export-excel',json=ex['input']);assert r.status_code==200 and r.content.startswith(b'PK')
        assert not http.post('/api/reports/advanced-measurement/preview',json=t.json()['blank']).json()['measurement_ready']


def test_paa_acquisition_asset_limit_cannot_inflate_liability():
    raw=case('paa');raw['paa']['acquisition_amortization']='13';assert not result(raw)['measurement_ready']
    raw=case('paa');raw['paa']['opening_acquisition_asset']=None;assert not result(raw)['measurement_ready']

def test_vfa_loss_allocations_require_actual_evidence_and_cannot_make_loss_negative():
    raw=case('vfa');v=raw['vfa'];v.update(opening_csm='0',opening_loss='30',underlying_closing='1000',future_service_adverse_change='0')
    assert not result(raw)['measurement_ready']
    v.update(loss_service_allocation='5',loss_risk_release='2',loss_finance_allocation='1',loss_allocation_source_ref='SYN-系统分摊依据')
    r=result(raw);assert r['measurement_ready'] and r['measures']['closing_loss']=='24'
    v['loss_service_allocation']='50';assert not result(raw)['measurement_ready']

def test_poci_initial_day_zero_price_and_basis_guard():
    raw=case('poci');raw['poci']['initial_purchase_price']='0';assert not result(raw)['measurement_ready']
    raw=case('poci');raw['poci']['initial_expected'][0]['paid_on']=raw['poci']['original_on'];assert not result(raw)['measurement_ready']
    raw=case('poci');raw['poci']['rate_basis_confirmed']=False;assert not result(raw)['measurement_ready']


def test_paa_old_claim_discount_exemption_starts_at_incurrence_not_measurement():
    raw=case('paa');p=raw['paa'];p['claims_discount_exemption']=True
    claim=p['incurred_claims'][0];claim.update(incurred_on='2024-01-01',paid_on='2027-01-01')
    r=result(raw);assert not r['measurement_ready'] and any('实际发生后一年' in x for x in r['pending'])
    assert 'incurred_claims_liability' not in r['measures']
    p['claims_discount_exemption']=False
    r=result(raw);assert r['measurement_ready'] and Decimal(r['measures']['incurred_claims_liability'])<115


def test_paa_claim_occurrence_is_required_even_with_complete_or_no_discount_exemption():
    raw=case('paa');p=raw['paa'];p['incurred_claims'][0].pop('incurred_on')
    assert not result(raw)['measurement_ready']
    p['incurred_claims'][0]['incurred_on']='2027-01-01';assert not result(raw)['measurement_ready']


def test_paa_calendar_anniversary_discount_exemption_boundary():
    raw=case('paa');p=raw['paa'];p['claims_discount_exemption']=True
    claim=p['incurred_claims'][0];claim.update(incurred_on='2026-01-01',paid_on='2027-01-01')
    assert result(raw)['measurement_ready'] and result(raw)['measures']['incurred_claims_liability']=='115'
    claim['paid_on']='2027-01-02';assert not result(raw)['measurement_ready']


def test_paa_february29_anniversary_is_february28_next_year():
    raw=case('paa',2024);p=raw['paa'];p['claims_discount_exemption']=True
    claim=p['incurred_claims'][0];claim.update(incurred_on='2024-02-29',paid_on='2025-02-28')
    assert result(raw)['measurement_ready']
    claim['paid_on']='2025-03-01';assert not result(raw)['measurement_ready']
