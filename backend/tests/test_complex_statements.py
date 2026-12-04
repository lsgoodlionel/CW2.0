from copy import deepcopy
from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import ValidationError

from app.complex_statements import (ComplexStatementsIn,build_complex_statements,template,router,workspace_preview,workspace_validate)
from app.complex_consolidation import ComplexConsolidationIn,template as complex_template
from app.consolidated_statements import EQ_COLUMNS,statements_workbook


def sample():return deepcopy(template()['example'])
def amount(result,sheet,item,key='current'):return Decimal(next(row[key] for row in result['sheets'][sheet]['rows'] if row['item']==item))
def cash(entity_id,opening,closing,lines=(),fx='0'):
    return dict(entity_id=entity_id,source_ref='合成逐笔现金与范围',complete=True,opening=str(opening),closing=str(closing),fx=fx,
        lines=[dict(item=item,amount=str(value),source_ref='合成现金原件') for item,value in lines])
def cash_period(entities):return dict(currency='CNY',complete=True,source_ref='合成现金范围',internal_flows_complete=True,excluded_money='0',non_money_equivalents='0',entities=entities)
def equity(opening,movements=()):return dict(source_ref='合成权益事项',complete=True,opening=opening,movements=list(movements))
def movement(cells,kind='综合收益总额'):return dict(source_ref='合成权益发生',complete=True,kind=kind,cells=cells)
def opening(**changes):
    values={c:'0' for c in EQ_COLUMNS};values.update(changes);return values
def line(name,category,value,movement='0'):return dict(account_name=name,category=category,closing=value,movement=movement,source_ref='合成已调整试算')
def entity(ident,year,balances,source='合成已调整单体'):
    return dict(entity_id=ident,name='合成'+ident,year=year,currency='CNY',policy_id='policy',source_ref=source,complete=True,profit_excludes_closing_and_internal_returns=True,oci_excludes_internal_returns=True,
        control=dict(power=True,variable_returns=True,ability_to_affect_returns=True,basis='合成控制三要素协议'),balances=balances)
def link(owner,child,share,cost,goodwill='0'):
    return dict(owner_id=owner,child_id=child,share=share,investment_account='长期股权投资',investment_carrying=cost,recognized_goodwill=goodwill,measurement_adjusted=True,complete=True,source_ref='合成投资计量')


def test_actual_multilayer_rows_to_two_period_four_statements_not_fake_one_level_group():
    raw=sample();before=deepcopy(raw);result=build_complex_statements(ComplexStatementsIn(**raw))
    assert result['statements_ready'],result['pending']
    assert amount(result,0,'资产总计')==2625 and amount(result,0,'资产总计','previous')==2325
    assert amount(result,0,'少数股东权益')==425 and amount(result,0,'归属于母公司所有者权益合计')==2200
    assert amount(result,1,'净利润')==300 and amount(result,1,'少数股东损益')==100 and amount(result,1,'归属于母公司股东的净利润')==200
    assert amount(result,2,'经营活动产生的现金流量净额')==300
    assert all(Decimal(v)==0 for v in result['checks'].values()) and not result['filing_ready']
    assert raw==before and len(result['calculations']['current']['multi_layer']['effective_ownership'])==3
    assert workspace_preview(None,workspace_validate(raw))['year']==2026


def foreign_example():
    base=sample();current=deepcopy(complex_template()['examples']['foreign_operation']);prior=deepcopy(current);prior['year']=2025
    for e in prior['entities']:e['year']=2025
    prior['entities'][1]['balances']=[line('银行存款','asset','80'),line('实收资本','equity','-80')]
    prior['translations'][0]['closing_rate']='7';prior['translations'][0]['lines']=prior['translations'][0]['lines'][:2];prior['translations'][0]['lines'][0]['closing']='80'
    values=opening(**{'实收资本（或股本）':'560'})
    base.update(current=current,comparative=prior,cash_current=cash_period([cash('P',0,0),cash('F',560,720,[('销售商品、提供劳务收到的现金',142)],fx='18')]),
        cash_comparative=cash_period([cash('P',0,0),cash('F',560,560)]),equity_current=equity(values,[movement({'未分配利润':'142','其他综合收益':'18'})]),equity_comparative=equity(values))
    base['profit_current']['oci']['parent_reclassifiable']={'外币财务报表折算差额':'18'}
    return base


def test_foreign_translation_reaches_bs_profit_cash_and_equity_without_putting_cta_into_profit():
    data=build_complex_statements(ComplexStatementsIn(**foreign_example()))
    assert data['statements_ready'],data['pending']
    assert amount(data,0,'资产总计')==720 and amount(data,0,'其他综合收益')==18 and amount(data,0,'未分配利润')==142
    assert amount(data,1,'净利润')==142 and amount(data,1,'其他综合收益的税后净额')==18
    assert amount(data,2,'汇率变动对现金及现金等价物的影响')==18
    assert amount(data,2,'期末现金及现金等价物余额')==720 and amount(data,2,'期末现金及现金等价物余额','previous')==560
    assert all(Decimal(v)==0 for v in data['checks'].values())


def acquisition_example():
    raw=sample();acq=deepcopy(complex_template()['examples']['non_common_acquisition']['acquisitions'][0])
    current=dict(year=2026,parent_id='P',scope_complete=True,entities=[entity('P',2026,[line('长期股权投资','asset','900'),line('实收资本','equity','-900')]),
        entity('S',2026,[line('银行存款','asset','100'),line('固定资产','asset','1500'),line('长期借款','liability','-400'),line('递延所得税负债','liability','-100'),line('实收资本','equity','-1100')],source='ACQ-POST-CONTROL')],ownership=[link('P','S','.8','900','20')],acquisitions=[acq])
    prior=dict(year=2025,parent_id='P',scope_complete=True,entities=[entity('P',2025,[line('银行存款','asset','900'),line('实收资本','equity','-900')])])
    bridge=dict(event_key=acq['key'],kind='acquisition',entity_id='S',owner_id='P',period_from='2026-07-01',period_to='2026-12-31',adjusted_trial_source_ref='ACQ-POST-CONTROL',
        opening_net_assets='1100',change_to_event='0',event_net_assets='1100',change_after_event='0',ending_net_assets='1100',cash_at_change='100',source_ref='PPA-AND-PERIOD-BRIDGE',adjustments_source_ref='ACQ-CASH-NET',complete=True,
        asset_change_after_event='0',liability_change_after_event='0',deferred_tax_asset_change='0',deferred_tax_liability_change='0')
    values=opening(**{'实收资本（或股本）':'900'})
    raw.update(current=current,comparative=prior,bridges=[bridge],cash_current=cash_period([cash('P',900,0,[('取得子公司及其他营业单位支付的现金净额',900)]),cash('S',100,100)]),
        cash_comparative=cash_period([cash('P',900,900)]),equity_current=equity(values,[movement({'少数股东权益':'220'},'其他变动')]),equity_comparative=equity(values))
    return raw


def test_acquisition_needs_actual_post_control_source_and_cash_scope_bridge_to_become_ready():
    raw=acquisition_example();result=build_complex_statements(ComplexStatementsIn(**raw))
    assert result['statements_ready'],result['pending']
    assert amount(result,0,'商誉')==20 and amount(result,0,'少数股东权益')==220
    assert amount(result,2,'取得子公司及其他营业单位支付的现金净额')==800
    assert amount(result,2,'期初现金及现金等价物余额')==900 and amount(result,2,'期末现金及现金等价物余额')==100
    raw['bridges']=[];result=build_complex_statements(ComplexStatementsIn(**raw))
    assert not result['statements_ready'] and any('只有测算' in p for p in result['pending'])


def disposal_example():
    raw=sample();event=deepcopy(complex_template()['examples']['loss_of_control']['disposals'][0])
    prior=dict(year=2025,parent_id='P',scope_complete=True,entities=[entity('P',2025,[line('长期股权投资','asset','850'),line('实收资本','equity','-840'),line('其他综合收益','equity','-10')]),
        entity('S',2025,[line('银行存款','asset','100'),line('固定资产','asset','900'),line('实收资本','equity','-1000')])],ownership=[link('P','S','.8','850','50')])
    current=dict(year=2026,parent_id='P',scope_complete=True,entities=[entity('P',2026,[line('银行存款','asset','900'),line('其他权益工具投资','asset','120'),line('实收资本','equity','-840'),line('投资收益','profit','-180','-180')])],disposals=[event])
    bridge=dict(event_key=event['key'],kind='disposal',entity_id='S',owner_id='P',period_from='2026-01-01',period_to='2026-09-01',adjusted_trial_source_ref='DISP-PRE',
        opening_net_assets='1000',change_to_event='0',event_net_assets='1000',cash_at_change='100',source_ref='DISPOSAL-BRIDGE',adjustments_source_ref='DISPOSAL-CASH-NET',complete=True)
    values=opening(**{'实收资本（或股本）':'840','其他综合收益':'10','少数股东权益':'200'})
    raw.update(current=current,comparative=prior,bridges=[bridge],departed_results=[dict(entity_id='S',period_from='2026-01-01',period_to='2026-09-01',net_profit='0',source_ref='DISP-PRE',complete=True,internal_returns_eliminated=True,lines=[])],
        cash_current=cash_period([cash('P',0,900,[('处置子公司及其他营业单位收到的现金净额',900)]),cash('S',100,100)]),cash_comparative=cash_period([cash('P',0,0),cash('S',100,100)]),
        equity_current=equity(values,[movement({'未分配利润':'180','其他综合收益':'-10'}),movement({'少数股东权益':'-200'},'其他变动')]),equity_comparative=equity(values))
    raw['profit_current']['oci']['parent_reclassifiable']={'其他可重分类项目':'-10'}
    raw['profit_current']['line_details']={'对联营企业和合营企业投资收益':'0','以摊余成本计量的金融资产终止确认收益':'0'}
    return raw


def test_loss_of_control_includes_pre_exit_period_and_net_cash_not_computed_gain_twice():
    raw=disposal_example();result=build_complex_statements(ComplexStatementsIn(**raw))
    assert result['statements_ready'],result['pending']
    assert amount(result,0,'资产总计')==1020 and amount(result,0,'少数股东权益')==0
    assert amount(result,1,'净利润')==180 and amount(result,1,'投资收益')==180
    assert amount(result,2,'处置子公司及其他营业单位收到的现金净额')==800
    assert amount(result,2,'期初现金及现金等价物余额')==100 and amount(result,2,'期末现金及现金等价物余额')==900
    raw['departed_results']=[];result=build_complex_statements(ComplexStatementsIn(**raw))
    assert not result['statements_ready'] and any('退出前期间损益来源' in x for x in result['pending'])


def test_nonzero_departed_period_income_and_minority_are_not_lost_when_entity_leaves_closing_scope():
    raw=disposal_example();raw['current']['disposals'][0]['net_assets_excluding_goodwill']='1050'
    raw['current']['entities'][0]['balances'][-1].update(closing='-140',movement='-140')
    raw['current']['entities'][0]['balances'].append(line('利润分配','equity','-40'))
    raw['bridges'][0].update(change_to_event='50',event_net_assets='1050',cash_at_change='150')
    raw['departed_results'][0].update(net_profit='50',lines=[line('主营业务收入','profit','0','-50')])
    raw['cash_current']['entities'][1]=cash('S',100,150,[('销售商品、提供劳务收到的现金',50)])
    raw['equity_current']['movements']=[movement({'未分配利润':'180','其他综合收益':'-10','少数股东权益':'10'}),movement({'少数股东权益':'-210'},'其他变动')]
    result=build_complex_statements(ComplexStatementsIn(**raw))
    assert result['statements_ready'],result['pending']
    assert amount(result,1,'净利润')==190 and amount(result,1,'少数股东损益')==10 and amount(result,1,'归属于母公司股东的净利润')==180
    assert amount(result,2,'处置子公司及其他营业单位收到的现金净额')==750


def test_ppa_net_total_cannot_hide_misclassified_deferred_tax_in_adjusted_trial():
    raw=acquisition_example();rows=raw['current']['entities'][1]['balances']
    next(r for r in rows if r['account_name']=='长期借款')['closing']='-500'
    next(r for r in rows if r['account_name']=='递延所得税负债')['closing']='0'
    result=build_complex_statements(ComplexStatementsIn(**raw))
    assert not result['statements_ready'] and any('递延税分项' in p for p in result['pending'])


@pytest.mark.parametrize('case',['missing_prior','missing_cash','fx_currency','bad_bridge','fake_gain','ownership_change'])
def test_incomplete_or_contradictory_complex_facts_block_readiness(case):
    raw=sample()
    if case=='missing_prior':raw['comparative']=None
    elif case=='missing_cash':raw['cash_current']=None
    elif case=='fx_currency':raw=foreign_example();raw['cash_current']['currency']='USD'
    elif case=='bad_bridge':raw=acquisition_example();raw['bridges'][0]['period_from']='2026-01-01'
    elif case=='fake_gain':raw=disposal_example();raw['current']['entities'][0]['balances'][-1]['movement']='-179'
    else:raw['current']['ownership'][1]['share']='.7'
    result=build_complex_statements(ComplexStatementsIn(**raw))
    assert not result['statements_ready'] and result['pending']


def test_blank_inherited_sources_rejected_and_measurement_without_group_cannot_fake_four_statements():
    for key in ('source_ref','account_name'):
        raw=sample();raw['current']['entities'][0]['balances'][0][key]='   '
        with pytest.raises(ValidationError):ComplexStatementsIn(**raw)
    raw=sample();raw['current']['entities'][1]['control']['basis']='  '
    with pytest.raises(ValidationError):ComplexStatementsIn(**raw)
    raw=sample();raw['current']=complex_template()['examples']['non_common_acquisition']
    with pytest.raises(ValidationError):ComplexStatementsIn(**raw)


def test_real_http_and_excel_use_computed_multilayer_results_and_preserve_empty_comparatives():
    app=FastAPI();app.include_router(router)
    @app.middleware('http')
    async def actor(request,call_next):
        if request.headers.get('X-Test')=='admin':request.state.user=SimpleNamespace(is_super_admin=True)
        return await call_next(request)
    with TestClient(app) as http:
        assert http.get('/api/reports/consolidation/complex/statements/template').status_code==401
        headers={'X-Test':'admin'}
        response=http.post('/api/reports/consolidation/complex/statements/preview',json=sample(),headers=headers)
        assert response.status_code==200 and response.json()['statements_ready']
        data=http.post('/api/reports/consolidation/complex/statements/export-excel',json=sample(),headers=headers)
        assert data.status_code==200 and len(load_workbook(BytesIO(data.content)).sheetnames)==5
        raw=sample();raw['comparative']=None
        data=http.post('/api/reports/consolidation/complex/statements/preview',json=raw,headers=headers).json()
        assert all(row['previous'] is None for row in data['sheets'][0]['rows'])


def test_all_four_downloadable_scenarios_are_explicitly_synthetic_valid_and_computed():
    data=template();assert data['synthetic'] and len(data['examples'])==4
    for key,raw in data['examples'].items():
        result=build_complex_statements(ComplexStatementsIn(**raw))
        assert result['statements_ready'],(key,result['pending'])
        assert all(Decimal(v)==0 for v in result['checks'].values())


def test_unlinked_departed_results_and_functional_currency_change_are_not_silently_ignored():
    raw=sample();raw['departed_results']=[dict(entity_id='OUTSIDE',period_from='2026-01-01',period_to='2026-07-01',net_profit='0',internal_returns_eliminated=True,source_ref='unrelated',complete=True,lines=[])]
    assert not build_complex_statements(ComplexStatementsIn(**raw))['statements_ready']
    raw=foreign_example();raw['comparative']['entities'][1]['currency']='CNY';raw['comparative']['translations']=[]
    result=build_complex_statements(ComplexStatementsIn(**raw))
    assert any('本位币变更' in p for p in result['pending'])
