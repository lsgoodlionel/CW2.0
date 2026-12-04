from copy import deepcopy
from decimal import Decimal
from io import BytesIO
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import ValidationError
from app.valuation_workpapers import (ValuationIn,examples,template,workspace_validate,workspace_preview,
    valuation_workbook,router,_read,get_db)


def case(kind):return deepcopy(next(e['input'] for e in examples(2026) if e['input']['kind']==kind))


def result(raw):return workspace_preview(None,raw)


@pytest.mark.parametrize('example',examples(2026),ids=lambda x:x['title'])
def test_independent_hand_calculation_examples(example):
    output=result(example['input'])
    assert output['valuation_ready'],output['pending']
    for key,value in example['expected'].items():assert Decimal(output['measures'][key])==Decimal(value)
    assert not output['filing_ready'] and output['metrics'] and output['proposed_values']
    assert result(workspace_validate(example['input']))==output
    assert all(p['requires_explicit_adoption'] for p in output['proposed_values'])


@pytest.mark.parametrize('kind',['insurance_initial','insurance_csm','ecl','dcf'])
def test_blank_drafts_keep_unknowns_and_do_not_make_ready(kind):
    raw=template(2026)['blank'];raw['kind']=kind;raw.pop('dcf');raw[kind]={}
    output=result(raw)
    assert not output['valuation_ready'] and output['pending'] and not output['measures']
    assert output['proposed_values']==[]


def test_exact_nonflat_curve_not_wrong_forward_or_interpolated():
    raw=case('dcf');output=result(raw)
    assert output['measures']['discounted_value']=='200'
    raw['dcf']['curve']['points'][1]['years']='3'
    output=result(raw)
    assert not output['valuation_ready'] and not output['measures']
    assert any('未擅自插值' in p for p in output['pending'])


@pytest.mark.parametrize('change',[
    lambda x:x['dcf']['curve'].update(as_of='2026-12-30'),
    lambda x:x['dcf']['curve'].update(currency='USD'),
    lambda x:x['dcf']['curve'].update(complete=False),
    lambda x:x['dcf'].update(source_ref=''),
    lambda x:x['dcf'].update(market_participant_assumptions_confirmed=False),
])
def test_parameter_source_and_basis_blocks_ready(change):
    raw=case('dcf');change(raw);output=result(raw)
    assert not output['valuation_ready'] and output['pending'] and not output['proposed_values']


def test_unit_conversion_uses_exact_decimals_and_input_untouched():
    raw=case('dcf');raw['unit']='ten_thousand_yuan';before=deepcopy(raw)
    assert result(raw)['measures']['discounted_value']=='2000000'
    assert raw==before
    raw=case('ecl');raw['unit']='ten_thousand_yuan'
    assert result(raw)['measures']['expected_credit_loss']=='100000'


def test_weighted_insurance_scenarios_and_loss_first_measurement():
    raw=case('insurance_initial');a=raw['insurance_initial']['scenarios'][0]
    a['probability']='.75';b=deepcopy(a);b.update(key='stress',probability='.25');b['flows'][1]['amount']='154'
    raw['insurance_initial']['scenarios'].append(b)
    output=result(raw)
    # -120 +(.75*110+.25*154)/1.1 +10 =0
    assert output['valuation_ready'] and output['measures']['fulfilment_cashflows']=='0'
    raw['insurance_initial']['scenarios'][1]['flows'][1]['amount']='198'
    output=result(raw)
    assert output['measures']['initial_loss']=='10' and output['measures']['initial_csm']=='0'


def test_bad_scenario_probability_and_duplicate_prevent_calculation():
    raw=case('insurance_initial');raw['insurance_initial']['scenarios'][0]['probability']='.7'
    output=result(raw);assert not output['valuation_ready'] and not output['measures']
    raw=case('ecl');raw['ecl']['scenarios'].append(deepcopy(raw['ecl']['scenarios'][0]))
    output=result(raw);assert not output['valuation_ready'] and not output['measures']


def test_csm_adverse_loss_and_favorable_change_reverse_old_loss_before_csm():
    raw=case('insurance_csm');data=raw['insurance_csm'];data.update(future_service_adverse_change='130')
    output=result(raw)
    assert output['measures']['loss_added']=='20' and output['measures']['csm_closing']=='0'
    data.update(opening='0',locked_in_annual_rate='0',future_service_adverse_change='-40',opening_loss_component='30')
    output=result(raw)
    assert output['measures']['loss_reversed']=='30'
    assert output['measures']['csm_before_service']=='10' and output['measures']['csm_release']=='2.5'


def test_csm_current_and_future_units_must_be_explicit_and_nonnegative():
    raw=case('insurance_csm');raw['insurance_csm']['units']=[raw['insurance_csm']['units'][1]]
    assert not result(raw)['valuation_ready']
    raw=case('insurance_csm')
    for unit in raw['insurance_csm']['units']:unit['units']='0'
    assert not result(raw)['valuation_ready'] and not result(raw)['measures']
    raw['insurance_csm']['units'][0]['units']='-1'
    with pytest.raises(ValidationError):workspace_validate(raw)


def test_stage_one_keeps_post_default_lifetime_loss_but_excludes_later_default():
    raw=case('ecl');data=raw['ecl'];a=data['scenarios'][0]['buckets'][0]
    b=deepcopy(a);b.update(key='later-default',default_years='2',marginal_pd='.2')
    data['scenarios'][0]['buckets'].append(b)
    output=result(raw)
    assert output['valuation_ready'] and output['measures']['expected_credit_loss']=='10'
    assert output['rows'][1]['included'] is False and output['rows'][1]['weighted_value']=='0'
    data['stage']=2
    assert result(raw)['measures']['expected_credit_loss']=='30'


def test_ecl_weights_and_probability_conventions_are_not_silently_normalized():
    raw=case('ecl');first=raw['ecl']['scenarios'][0];first['probability']='.8'
    second=deepcopy(first);second.update(key='stress',probability='.2');second['buckets'][0]['marginal_pd']='.2'
    raw['ecl']['scenarios'].append(second)
    assert result(raw)['measures']['expected_credit_loss']=='12'
    first['buckets'][0]['marginal_pd']='.9';another=deepcopy(first['buckets'][0]);another['key']='double';first['buckets'].append(another)
    output=result(raw)
    assert not output['valuation_ready'] and not output['measures'] and any('边际PD' in p for p in output['pending'])
    raw=case('ecl');raw['ecl']['pd_basis']='cumulative'
    with pytest.raises(ValidationError):workspace_validate(raw)


def test_stage_three_and_poci_are_explicitly_guarded():
    raw=case('ecl');data=raw['ecl'];data['stage']=3
    assert not result(raw)['valuation_ready']
    data['scenarios'][0]['buckets'][0].update(default_years='0',marginal_pd='1')
    assert result(raw)['valuation_ready'] and result(raw)['measures']['expected_credit_loss']=='100'
    data['purchased_credit_impaired']=True
    assert not result(raw)['valuation_ready'] and not result(raw)['measures']


def test_loss_timing_and_no_double_discounting_guard():
    raw=case('ecl');raw['ecl']['lgd_is_undiscounted']=False
    assert not result(raw)['valuation_ready']
    raw=case('ecl');raw['ecl']['scenarios'][0]['buckets'][0]['loss_years']='.5'
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('ecl');raw['ecl']['expected_life_years']='1'
    assert not result(raw)['valuation_ready'] and not result(raw)['measures']


def test_terminal_value_discounted_once_and_overlap_guard():
    raw=case('dcf');data=raw['dcf'];data.update(terminal_value='144',terminal_years='2',terminal_source_ref='已核对终值独立来源',terminal_excludes_explicit_flows=True)
    assert result(raw)['measures']['discounted_value']=='300'
    data['terminal_excludes_explicit_flows']=False
    assert not result(raw)['valuation_ready']
    data['terminal_excludes_explicit_flows']=True;data['terminal_years']='1'
    assert not result(raw)['valuation_ready'] and any('晚于终值' in p for p in result(raw)['pending'])


@pytest.mark.parametrize('bad',['NaN','Infinity','-Infinity'])
def test_nonfinite_values_rejected(bad):
    raw=case('dcf');raw['dcf']['flows'][0]['amount']=bad
    with pytest.raises(ValidationError):workspace_validate(raw)


def test_duplicate_keys_curve_boundaries_dates_and_extra_fields_rejected():
    raw=case('dcf');raw['dcf']['flows'].append(deepcopy(raw['dcf']['flows'][0]))
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('dcf');raw['dcf']['curve']['points'].append(deepcopy(raw['dcf']['curve']['points'][0]))
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('dcf');raw['dcf']['curve']['points'][0]['annual_rate']='-1'
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('dcf');raw['measurement_date']='2025-12-31'
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('dcf');raw['ecl']={}
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('dcf');raw['dcf']['surprise']='not allowed'
    with pytest.raises(ValidationError):workspace_validate(raw)


def test_fractional_annual_effective_rate_and_extreme_finite_result_no_crash():
    raw=case('dcf');data=raw['dcf'];data['flows']=[dict(key='half',years='.5',amount='121',complete=True,source_ref='半年度合成现金流')]
    data['curve']['points']=[dict(years='.5',annual_rate='.21')]
    assert result(raw)['measures']['discounted_value']=='110'
    data['flows'][0].update(years='100',amount='1');data['curve']['points']=[dict(years='100',annual_rate='-.9999999999')]
    assert result(raw)['valuation_ready']
    assert Decimal(result(raw)['measures']['discounted_value'])==Decimal('1e1000')


def test_excel_external_strings_are_not_formula_and_apis_are_read_only():
    raw=case('dcf');raw['dcf']['source_ref']='=HYPERLINK("bad")'
    output=result(raw);book=load_workbook(BytesIO(valuation_workbook(output)))
    for sheet in book:
        assert all(cell.data_type!='f' for row in sheet for cell in row)
    app=FastAPI();app.include_router(router);app.dependency_overrides[_read]=lambda:None;app.dependency_overrides[get_db]=lambda:None
    with TestClient(app) as client:
        assert client.get('/api/reports/valuation/template?year=2026').status_code==200
        response=client.post('/api/reports/valuation/preview',json=raw)
        assert response.status_code==200 and response.json()['valuation_ready']
        response=client.post('/api/reports/valuation/export-excel',json=raw)
        assert response.status_code==200 and response.content[:2]==b'PK'
        raw['dcf']['flows'][0]['amount']='NaN'
        assert client.post('/api/reports/valuation/preview',json=raw).status_code==422


def test_initial_candidate_does_not_map_initial_day_cash_net_to_future_balance():
    output=result(case('insurance_initial'))
    assert {p['target_field'] for p in output['proposed_values']}=={'risk_adjustment','csm_new'}
    assert all(p['measurement_date']=='2026-12-31' and p['unit']=='yuan' for p in output['proposed_values'])


def test_applicability_keeps_small_enterprise_ecl_as_learning_only():
    from types import SimpleNamespace
    class FakeDB:
        def scalar(self,_):return SimpleNamespace(name='合成小企业',accounting_standard='小企业会计准则',industry='商贸')
    output=workspace_preview(FakeDB(),case('ecl'))
    assert output['measures']['expected_credit_loss']=='10'
    assert not output['valuation_ready'] and output['applicability']['usage']=='learning_only' and not output['proposed_values']
    output=workspace_preview(FakeDB(),case('dcf'))
    assert output['valuation_ready'] and not output['filing_ready']


def test_insurance_scope_evidence_and_parameter_dates_required():
    raw=case('insurance_initial');raw['insurance_initial']['contract_scope_source_ref']=''
    assert not result(raw)['valuation_ready']
    raw=case('dcf');raw['assumptions_as_of']=None
    assert not result(raw)['valuation_ready']
    raw['assumptions_as_of']='2027-01-01'
    with pytest.raises(ValidationError):workspace_validate(raw)


def test_csm_loss_and_profit_group_conflict_and_negative_rate_interest():
    raw=case('insurance_csm');raw['insurance_csm']['opening_loss_component']='1'
    assert not result(raw)['valuation_ready']
    raw=case('insurance_csm');raw['insurance_csm'].update(locked_in_annual_rate='-.1',additions='10',additions_interest='-1',future_service_adverse_change='0')
    output=result(raw)
    assert output['valuation_ready'] and output['measures']['interest']=='-11'


def test_blank_template_is_not_synthetic_business_data_and_examples_are_marked():
    data=template(2026)
    assert data['synthetic'] is False and all(e['synthetic'] for e in data['examples'])
    assert not result(data['blank'])['valuation_ready']


def risk_distribution_raw():
    raw=case('insurance_initial');data=raw['insurance_initial']
    data.update(risk_adjustment_method='confidence_level',nonfinancial_risk_adjustment=None,confidence_level='.75',nonfinancial_only_confirmed=True,
                risk_distribution=[dict(key='low',probability='.5',loss_present_value='80',complete=True,source_ref='合成非金融风险校准分布'),dict(key='high',probability='.5',loss_present_value='120',complete=True,source_ref='合成非金融风险校准分布')])
    return raw


def test_confidence_level_nonfinancial_risk_calculates_from_confirmed_distribution():
    raw=risk_distribution_raw();output=result(raw)
    assert output['valuation_ready'] and output['measures']['risk_adjustment']=='20'
    assert output['measures']['risk_expected_loss_pv']=='100' and output['measures']['risk_quantile_loss_pv']=='120'
    assert output['measures']['fulfilment_cashflows']=='0'
    raw['unit']='ten_thousand_yuan'
    assert result(raw)['measures']['risk_adjustment']=='200000'


def test_risk_adjustment_sources_distribution_and_reported_override_are_checked():
    raw=risk_distribution_raw();raw['insurance_initial']['nonfinancial_risk_adjustment']='1'
    assert not result(raw)['valuation_ready'] and any('不符' in p for p in result(raw)['pending'])
    raw=risk_distribution_raw();raw['insurance_initial']['risk_distribution'][0]['probability']='.1'
    assert not result(raw)['valuation_ready'] and not result(raw)['measures']
    raw=risk_distribution_raw();raw['insurance_initial']['nonfinancial_only_confirmed']=False
    assert not result(raw)['valuation_ready'] and not result(raw)['proposed_values']
    raw=risk_distribution_raw();raw['insurance_initial']['risk_distribution'][0]['complete']=False
    assert not result(raw)['valuation_ready']


def test_life_cohort_counts_probabilities_and_payment_timing_match_hand_answers():
    output=result(case('life_cohort'));first,second=output['rows']
    assert first['opening_policies']=='1000' and first['expected_deaths']=='100' and first['expected_lapses']=='200'
    assert first['survivors_before_maturity']=='700' and first['expected_maturities']=='0' and first['ending_policies']=='700'
    assert second['opening_policies']=='700' and second['expected_deaths']=='70' and second['expected_lapses']=='70'
    assert second['expected_maturities']=='560' and second['maturity_benefits']=='11200' and second['ending_policies']=='0'
    assert all(Decimal(x)==0 for x in output['checks'].values())
    flows=output['generated_insurance_input']['insurance_initial']['scenarios'][0]['flows']
    at_time={}
    for flow in flows:at_time[flow['years']]=at_time.get(flow['years'],Decimal(0))+Decimal(flow['amount'])
    assert at_time=={'0':Decimal(-9000),'1':Decimal(4700),'2':Decimal(18550)}
    assert sum('maturity' in f['key'] for f in flows)==1
    assert Decimal(output['measures']['projected_cashflow_pv'])==Decimal('10603.305785123967')


@pytest.mark.parametrize('count',[1.5,'1000',True,0,-1])
def test_life_initial_count_requires_actual_integer_policies(count):
    raw=case('life_cohort');raw['life_cohort']['initial_policies']=count
    with pytest.raises(ValidationError):workspace_validate(raw)


def test_life_cohort_expected_counts_can_be_fractional_and_do_not_round_early():
    raw=case('life_cohort');raw['life_cohort']['initial_policies']=1
    output=result(raw)
    assert output['valuation_ready'] and output['measures']['expected_maturities']=='0.56'
    assert output['rows'][0]['expected_deaths']=='0.1' and output['rows'][1]['expected_deaths']=='0.07'
    assert output['measures']['projected_cashflow_pv']=='10.603305785124'


def test_life_mutually_exclusive_probabilities_reject_impossible_totals():
    raw=case('life_cohort');raw['life_cohort']['periods'][0].update(death_probability='.8',lapse_probability='.3')
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('life_cohort');raw['life_cohort']['periods'][0]['death_probability']='-0.1'
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('life_cohort');raw['life_cohort']['periods'][0].update(death_probability='.8',lapse_probability='.2')
    output=result(raw)
    assert output['valuation_ready'] and output['rows'][0]['ending_policies']=='0'
    assert output['rows'][1]['premiums']=='0' and output['measures']['expected_maturities']=='0'


def test_life_duplicate_or_missing_periods_and_unknown_parameters_are_not_inferred():
    raw=case('life_cohort');raw['life_cohort']['periods'].append(deepcopy(raw['life_cohort']['periods'][0]))
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('life_cohort');raw['life_cohort']['periods'][1]['year_index']=3
    output=result(raw);assert not output['valuation_ready'] and not output['measures']
    raw=case('life_cohort');raw['life_cohort']['periods'][1]['premium_per_opening_policy']=None
    output=result(raw);assert not output['valuation_ready'] and not output['measures']
    raw=case('life_cohort');raw['life_cohort']['maturity_benefit_per_survivor']=None
    assert not result(raw)['valuation_ready']


def test_life_missing_sources_or_scope_keep_projection_but_forbid_adoption():
    raw=case('life_cohort');raw['life_cohort']['mortality_source_ref']=''
    output=result(raw)
    assert not output['valuation_ready'] and output['measures']['expected_deaths']=='170' and output['generated_insurance_input'] is None
    raw=case('life_cohort');raw['life_cohort']['periods'][0]['source_ref']=''
    assert not result(raw)['valuation_ready']
    raw=case('life_cohort');raw['life_cohort']['annual_exclusive_probabilities_confirmed']=False
    assert not result(raw)['valuation_ready']
    raw=case('life_cohort');raw['life_cohort']['final_maturity_exits_all_survivors']=False
    assert not result(raw)['valuation_ready']


def test_life_currency_amount_units_and_policy_units_remain_separate():
    raw=case('life_cohort');raw['unit']='ten_thousand_yuan'
    output=result(raw);original=result(case('life_cohort'))
    assert output['valuation_ready'] and output['measures']['initial_policies']=='1000'
    assert output['measures']['expected_maturities']=='560'
    assert Decimal(output['measures']['projected_net_outflow'])==Decimal(original['measures']['projected_net_outflow'])*10000
    # 明细实际现金流均按元导出，候选输入亦明确为元，不重复乘万元。
    generated=output['generated_insurance_input'];assert generated['unit']=='yuan'
    assert generated['insurance_initial']['scenarios'][0]['flows'][0]['amount']=='-100000000'
    raw['life_cohort']['population_unit']='ten_thousand_policies'
    with pytest.raises(ValidationError):workspace_validate(raw)


def test_life_without_curve_keeps_cash_projection_but_no_false_discount_or_ready():
    raw=case('life_cohort');raw['life_cohort']['curve']=None
    output=result(raw)
    assert output['measures']['projected_net_outflow']=='14250' and 'projected_cashflow_pv' not in output['measures']
    assert not output['valuation_ready'] and output['generated_insurance_input'] is None
    raw=case('life_cohort');raw['life_cohort']['curve']['points'][1]['currency']='USD'
    with pytest.raises(ValidationError):workspace_validate(raw)
    raw=case('life_cohort');raw['life_cohort']['curve']['currency']='USD'
    assert not result(raw)['valuation_ready']


def test_generated_life_cashflows_require_explicit_gmm_review_and_do_not_double_count():
    output=result(case('life_cohort'));candidate=output['generated_insurance_input']
    assert candidate['kind']=='insurance_initial'
    assert not candidate['insurance_initial']['complete'] and candidate['insurance_initial']['nonfinancial_risk_adjustment'] is None
    generated_output=result(candidate)
    assert not generated_output['valuation_ready']
    candidate['insurance_initial']['nonfinancial_risk_adjustment']='0'
    generated_output=result(candidate)
    assert generated_output['measures']['expected_cashflow_pv']==output['measures']['projected_cashflow_pv']
    raw=case('life_cohort');raw['insurance_initial']={}
    with pytest.raises(ValidationError):workspace_validate(raw)


def test_life_small_enterprise_is_learning_only_and_never_insurance_default():
    from types import SimpleNamespace
    class FakeDB:
        def scalar(self,_):return SimpleNamespace(name='合成贸易企业',accounting_standard='小企业会计准则',industry='商贸')
    output=workspace_preview(FakeDB(),case('life_cohort'))
    assert not output['valuation_ready'] and output['applicability']['usage']=='learning_only'
    assert output['generated_insurance_input'] is None and output['proposed_values']==[]


def test_life_blank_and_excel_detail_are_usable():
    raw=template(2026)['blank'];raw.update(kind='life_cohort',life_cohort={});raw.pop('dcf')
    assert not result(raw)['valuation_ready']
    book=load_workbook(BytesIO(valuation_workbook(result(case('life_cohort')))))
    assert '投影现金流贴现明细' in book.sheetnames
    assert all(cell.data_type!='f' for sheet in book for row in sheet for cell in row)
