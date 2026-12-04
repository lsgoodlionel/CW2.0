from copy import deepcopy
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import ValidationError

from app.complex_consolidation import (ComplexConsolidationIn,FXTranslation,Acquisition,Disposal,
    build_complex,translate_fx,measure_acquisition,measure_disposal,template,router,
    complex_workbook,workspace_preview,workspace_validate)


def sample():return deepcopy(template()['example'])


def fx_sample():
    return dict(entity_id='F',source_ref='FX-RATE-2026',complete=True,source_currency='USD',target_currency='CNY',closing_rate='7.2',
        average_rate_representative=True,cta_tax_effect='0',tax_treatment_reviewed=True,tax_effect_already_in_trial=True,
        lines=[dict(account_name='银行存款',category='asset',closing='100',movement='0',basis='closing',source_ref='USD-bank'),
               dict(account_name='实收资本',category='equity',closing='-80',basis='historical',rate='7',source_ref='capital-date-rate'),
               dict(account_name='主营业务收入',category='profit',closing='-20',movement='-20',basis='average',rate='7.1',source_ref='actual-income-date-average')])


def acquisition(kind='non_common',**changes):
    data=dict(key='ACQ',kind=kind,acquisition_on='2026-07-01',ownership_after='.8',consideration='900',source_ref='PPA-VALUATION',complete=True,
        identifiable_assets_fair_value='1600',liabilities_fair_value='400',deferred_tax_assets='0',deferred_tax_liabilities='100',tax_reviewed=True)
    data.update(changes);return data


def disposal(kind='loss_of_control',**changes):
    data=dict(key='SELL',kind=kind,disposal_on='2026-09-01',prior_interest='.8',disposed_interest='.7',proceeds='900',
        net_assets_excluding_goodwill='1000',goodwill='50',retained_interest_fair_value='120',retained_interest_carrying='100',
        reclassifiable_oci_to_profit='10',source_ref='DISPOSAL-AGREEMENT',complete=True,control_conclusion_reviewed=True,
        valuation_reviewed=True,oci_treatment_reviewed=True)
    data.update(changes);return data


def test_multilayer_true_control_and_nci_do_not_double_count_intermediate_investments():
    raw=sample();original=deepcopy(raw);result=build_complex(ComplexConsolidationIn(**raw))
    assert result['worksheet_ready'] and not result['filing_ready']
    group=result['multi_layer'];economic={r['entity_id']:Decimal(r['economic_interest']) for r in group['effective_ownership']}
    assert economic=={'P':1,'A':Decimal('.8'),'B':Decimal('.60')}
    assert Decimal(group['group_net_assets'])==2325 and Decimal(group['parent_equity'])==2000
    assert Decimal(group['minority_equity'])==325  # A外部200+B直接外部125，不能重复加200+200。
    assert all(Decimal(v)==0 for v in group['checks'].values())
    assert raw==original and workspace_validate(raw)['year']==2026
    assert workspace_preview(None,raw)['multi_layer']['minority_equity']==group['minority_equity']


def test_multilayer_nci_profit_uses_full_economic_paths_after_internal_return_exclusion():
    raw=sample()
    for entity,value in [(raw['entities'][1],100),(raw['entities'][2],200)]:
        entity['balances'][0]['closing']=str(Decimal(entity['balances'][0]['closing'])+value)
        entity['balances'].append(dict(account_name='主营业务收入',category='profit',closing=str(-value),movement=str(-value),source_ref='YEAR-PROFIT'))
    group=build_complex(ComplexConsolidationIn(**raw))['multi_layer']
    assert group['ready'] and Decimal(group['minority_profit'])==100 # 100*.2+200*.4
    assert Decimal(group['parent_profit'])==200 and Decimal(group['minority_equity'])==425


def test_upstream_unrealized_profit_changes_minority_by_effective_interest_and_blocks_overdraw():
    raw=sample()
    def line(name,category,closing,movement='0'):return dict(account_name=name,category=category,closing=str(closing),movement=str(movement),source_ref='SALE-PAIR')
    raw['entities'][2]['balances'][0]['closing']='400'
    raw['entities'][2]['balances'] += [line('应收账款','asset',100),line('主营业务收入','profit',-100,-100),line('主营业务成本','profit',70,70),line('存货','asset',30)]
    raw['entities'][0]['balances'] += [line('存货','asset',100),line('应付账款','liability',-100)]
    raw['eliminations']=[dict(key='TRADE',kind='internal_sales',basis='B售P库存期末未向外售出',evidence_refs=['SALE-PAIR','COUNT'],tax_reviewed=True,lines=[
        dict(entity_id='B',account_name='主营业务收入',category='profit',debit=100),
        dict(entity_id='B',account_name='主营业务成本',category='profit',credit=70),
        dict(entity_id='P',account_name='存货',category='asset',credit=30)])]
    group=build_complex(ComplexConsolidationIn(**raw))['multi_layer']
    assert group['ready'] and Decimal(group['minority_profit'])==0
    assert Decimal(group['minority_equity'])==325 and Decimal(group['group_net_assets'])==2325
    bad=deepcopy(raw['eliminations'][0]);bad['key']='REPEAT';raw['eliminations'] += [bad,dict(bad,key='REPEAT-2'),dict(bad,key='REPEAT-3')]
    group=build_complex(ComplexConsolidationIn(**raw))['multi_layer']
    assert not group['ready'] and any('超出库存' in e for e in group['errors'])


@pytest.mark.parametrize('change', ['control','cycle','unknown','over_ownership','over_investment','policy','missing'])
def test_multilayer_errors_cannot_become_ready(change):
    raw=sample()
    if change=='control':raw['entities'][2]['control']['power']=False
    elif change=='cycle':raw['ownership'].append({**raw['ownership'][1],'owner_id':'B','child_id':'A'})
    elif change=='unknown':raw['ownership'][1]['child_id']='OUTSIDE'
    elif change=='over_ownership':raw['ownership'].append({**raw['ownership'][0],'child_id':'B','share':'.8'})
    elif change=='over_investment':raw['ownership'][0]['investment_carrying']='900'
    elif change=='policy':raw['entities'][2]['policy_id']='OTHER'
    else:raw['entities'][1]['complete']=False
    result=build_complex(ComplexConsolidationIn(**raw))
    assert not result['worksheet_ready'] and (result['pending'] or result['errors'])


def test_translation_uses_different_rates_balances_cta_and_does_not_create_operating_profit():
    result=translate_fx(FXTranslation(**fx_sample()));rows={r['account_name']:r for r in result['rows']}
    assert result['ready'] and Decimal(result['translation_difference'])==18
    assert Decimal(rows['银行存款']['closing'])==720 and Decimal(rows['实收资本']['closing'])==-560
    assert Decimal(rows['主营业务收入']['movement'])==-142 and Decimal(rows['其他综合收益']['closing'])==-18
    assert Decimal(result['checks']['translated_trial_difference'])==0


def test_translation_retained_earnings_rollforward_and_missing_tax_or_average_evidence():
    raw=fx_sample();raw['lines'][2]=dict(account_name='利润分配',category='equity',closing='-20',basis='retained',source_ref='RE-ROLL',
        retained_opening_local='-10',retained_opening_translated='-70',retained_changes=[dict(local_change='-10',transaction_rate='7.1',complete=True,source_ref='DIV-RE-PROFIT')])
    result=translate_fx(FXTranslation(**raw));assert result['ready']
    assert Decimal(next(r['closing'] for r in result['rows'] if r['account_name']=='利润分配'))==-141
    raw['lines'][2]['closing']='-21';assert not translate_fx(FXTranslation(**raw))['ready']
    raw=fx_sample();raw['average_rate_representative']=False;raw['tax_treatment_reviewed']=False
    result=translate_fx(FXTranslation(**raw));assert not result['ready'] and len(result['pending'])==2
    raw=fx_sample();raw['lines'][1]['basis']='closing';assert translate_fx(FXTranslation(**raw))['errors']


def test_foreign_group_requires_exact_original_trial_and_currency_matching():
    raw=sample();entity=raw['entities'][2];entity['currency']='USD';entity['oci_excludes_internal_returns']=True
    source=fx_sample();source['entity_id']='B'
    entity['balances']=[{k:v for k,v in row.items() if k in {'account_name','category','closing','movement','source_ref'}} for row in source['lines']]
    raw['translations']=[source]
    result=build_complex(ComplexConsolidationIn(**raw));assert result['worksheet_ready'],result
    assert Decimal(result['multi_layer']['parent_oci_balance'])==Decimal('10.80')
    raw['translations'][0]['lines'][2]['movement']='-19'
    assert not build_complex(ComplexConsolidationIn(**raw))['worksheet_ready']


def test_purchase_price_allocation_goodwill_tax_and_bargain_reassessment():
    data=measure_acquisition(Acquisition(**acquisition()))
    assert data['ready'] and Decimal(data['fair_net_assets'])==1100 and Decimal(data['goodwill'])==20
    raw=acquisition(consideration='800');result=measure_acquisition(Acquisition(**raw))
    assert not result['ready'] and result['bargain_gain'] is None
    raw['bargain_reassessment_complete']=True;result=measure_acquisition(Acquisition(**raw))
    assert result['ready'] and Decimal(result['bargain_gain'])==80
    result=measure_acquisition(Acquisition(**acquisition(previous_interest_fair_value='100',previous_interest_carrying='70',previous_reclassifiable_oci='5',previous_interest_measurement_reviewed=True)))
    assert Decimal(result['previous_interest_remeasurement_gain'])==35 and Decimal(result['goodwill'])==120


def test_common_control_difference_reduces_capital_reserve_then_retained_and_requires_restatement():
    raw=acquisition('common',ultimate_controller_book_net_assets='1000',available_capital_reserve='50',common_control_not_temporary=True,comparative_restatement_reviewed=True)
    result=measure_acquisition(Acquisition(**raw))
    assert result['ready'] and Decimal(result['goodwill'])==0
    assert Decimal(result['capital_reserve_change'])==-50 and Decimal(result['retained_earnings_reduction'])==50
    raw['comparative_restatement_reviewed']=False;assert not measure_acquisition(Acquisition(**raw))['ready']


def test_loss_of_control_counts_remeasurement_once_and_retained_control_does_not_create_gain():
    result=measure_disposal(Disposal(**disposal()))
    assert result['ready'] and Decimal(result['disposal_gain'])==180 and Decimal(result['retained_remeasurement'])==20
    result=measure_disposal(Disposal(**disposal('retained_control',disposed_interest='.1',proceeds='120',retained_interest_fair_value='0',reclassifiable_oci_to_profit='0')))
    assert result['ready'] and Decimal(result['disposal_gain'])==0 and Decimal(result['capital_reserve_change'])==20
    raw=disposal(is_bundled_transaction=True);assert not measure_disposal(Disposal(**raw))['ready']


def test_mixed_scope_date_and_duplicate_nonfinite_data_are_rejected():
    result=build_complex(ComplexConsolidationIn(year=2025,acquisitions=[acquisition()]))
    assert not result['worksheet_ready'] and result['errors']
    raw=sample();raw['entities']*=2
    with pytest.raises(ValidationError):ComplexConsolidationIn(**raw)
    with pytest.raises(ValidationError):FXTranslation(**dict(fx_sample(),closing_rate='NaN'))
    with pytest.raises(ValidationError):Disposal(**disposal(disposed_interest='.9'))


def test_all_default_scenario_templates_calculate_and_keep_fx_oci_out_of_retained_profit():
    for key,raw in template()['examples'].items():
        result=build_complex(ComplexConsolidationIn(**raw))
        assert result['worksheet_ready'],(key,result)
    fx=build_complex(ComplexConsolidationIn(**template()['examples']['foreign_operation']))
    rows={r['account_name']:r for r in fx['multi_layer']['rows']}
    assert Decimal(rows['其他综合收益']['closing'])==-18
    assert Decimal(rows['利润分配']['closing'])==-142
    assert Decimal(fx['multi_layer']['minority_equity'])==0


def test_http_auth_workspace_schema_and_excel_are_real_not_precomputed_responses():
    app=FastAPI();app.include_router(router)
    @app.middleware('http')
    async def actor(request,call_next):
        if request.headers.get('X-Test-Actor')=='admin':request.state.user=SimpleNamespace(is_super_admin=True)
        return await call_next(request)
    with TestClient(app) as http:
        assert http.get('/api/reports/consolidation/complex/template').status_code==401
        headers={'X-Test-Actor':'admin'}
        response=http.post('/api/reports/consolidation/complex/preview',json=sample(),headers=headers)
        assert response.status_code==200 and response.json()['worksheet_ready']
        exported=http.post('/api/reports/consolidation/complex/export-excel',json=sample(),headers=headers)
        assert exported.status_code==200 and '多层归属及试算' in load_workbook(BytesIO(exported.content)).sheetnames
    data=build_complex(ComplexConsolidationIn(**sample()));data['pending']=['=HYPERLINK("https://example.invalid")']
    book=load_workbook(BytesIO(complex_workbook(data)))
    assert any(cell.value==data['pending'][0] and cell.data_type=='s' for row in book['范围与例外'] for cell in row)
