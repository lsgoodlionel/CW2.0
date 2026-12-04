from copy import deepcopy
from decimal import Decimal
import pytest
from app.group_linear import solve
from app.complex_statements import ComplexStatementsIn,build_complex_statements
from tests.test_consolidation_periods import line,entity,link,group,cash,cashes,equity,movement,profit,common,amount

def build(raw):return build_complex_statements(ComplexStatementsIn(**raw))
def edge(owner,child,share,cost):return dict(link(share,cost),owner_id=owner,child_id=child)

def cycle():
    def entities(year,gains=False):
        return [entity('P',year,[line('银行存款','asset',1000),line('长期股权投资','asset',1400),line('实收资本','equity',-2400)]),
                entity('A',year,[line('银行存款','asset',1100 if gains else 1000),line('长期股权投资','asset',200),line('实收资本','equity',-1200),*([line('主营业务收入','profit',-100,-100)] if gains else [])]),
                entity('B',year,[line('银行存款','asset',1200 if gains else 1000),line('长期股权投资','asset',100),line('实收资本','equity',-1100),*([line('主营业务收入','profit',-200,-200)] if gains else [])])]
    links=[edge('P','A','.8',800),edge('P','B','.6',600),edge('A','B','.2',200),edge('B','A','.1',100)]
    raw=dict(current=group(2026,entities(2026,True),links),comparative=group(2025,entities(2025),deepcopy(links)),cash_current=cashes([cash('P',1000,1000),cash('A',1000,1100,[('销售商品、提供劳务收到的现金',100)]),cash('B',1000,1200,[('销售商品、提供劳务收到的现金',200)])]),cash_comparative=cashes([cash(i,1000,1000) for i in ['P','A','B']]),equity_current=equity(2400,retained='253.06',nci='346.94',movements=[movement('综合收益总额',{'未分配利润':'242.86','少数股东权益':'57.14'})]),equity_comparative=equity(2400,retained='253.06',nci='346.94'),profit_current=profit(),profit_comparative=profit(),nonfinancial_group=True)
    for period in ('current','comparative'):raw[period].update(reciprocal_ordinary_rights_confirmed=True,reciprocal_rights_source_ref='SYN-ordinary economic rights and no priority claims')
    return raw

def subgroup_common():
    raw=common()
    for snap in raw['common_restatements'][0]['snapshots']:
        year=snap['restated']['year'];s=snap['restated']['entities'][1]
        s['balances']=[line('银行存款','asset',300),line('长期股权投资','asset',200),line('实收资本','equity',-500)]
        t=entity('T',year,[line('银行存款','asset',400),line('实收资本','equity',-400)])
        inner=edge('S','T','.5',200);snap['restated']['entities'].append(t);snap['restated']['ownership'].append(inner)
        proof=group(year,[deepcopy(s),deepcopy(t)],[deepcopy(inner)]);proof['parent_id']='S'
        snap['ultimate_controller_entities']=[];snap['ultimate_controller_group']=proof
    raw['current']['entities']=deepcopy(raw['common_restatements'][0]['snapshots'][-1]['restated']['entities']);raw['current']['ownership']=deepcopy(raw['common_restatements'][0]['snapshots'][-1]['restated']['ownership']);raw['comparative']=deepcopy(raw['common_restatements'][0]['snapshots'][1]['restated'])
    raw['cash_current']['entities']=[cash('P',1000,400,[('取得子公司及其他营业单位支付的现金净额',600)]),cash('S',300,300),cash('T',400,400)];raw['cash_comparative']['entities']=[cash('P',1000,1000),cash('S',300,300),cash('T',400,400)]
    raw['equity_current']=equity(800,reserve=700,nci=200,movements=[movement('所有者投入和减少资本',{'资本公积':-600})]);raw['equity_comparative']=equity(800,reserve=700,nci=200)
    return raw

def test_reciprocal_subsidiaries_reach_four_statements_and_economic_residuals():
    result=build(cycle());assert result['statements_ready'],result['pending']
    assert amount(result,0,'资产总计')==3300 and amount(result,0,'少数股东权益')==Decimal('404.08')
    assert amount(result,1,'归属于母公司股东的净利润')==Decimal('242.86') and amount(result,1,'少数股东损益')==Decimal('57.14')
    shares={r['entity_id']:Decimal(r['economic_interest']) for r in result['calculations']['current']['multi_layer']['effective_ownership']}
    assert abs(shares['A']-(Decimal('.8')+Decimal('.1')*shares['B']))<Decimal('1e-26')
    assert abs(shares['B']-(Decimal('.6')+Decimal('.2')*shares['A']))<Decimal('1e-26')
    assert all(Decimal(v)==0 for v in result['checks'].values())

def test_cycle_does_not_replace_control_or_treasury_share_review():
    raw=cycle();raw['current']['entities'][1]['control']['power']=False;assert not build(raw)['statements_ready']
    raw=cycle();raw['current']['ownership'][3]['child_id']='P';assert not build(raw)['statements_ready']
    with pytest.raises(ValueError,match='奇异'):solve(['A','B'],[('A','B',Decimal(1)),('B','A',Decimal(1))],{'A':Decimal(1)})

def test_common_subgroup_carries_lower_nci_once_and_preserves_original_scope():
    result=build(subgroup_common());assert result['statements_ready'],result['pending']
    assert amount(result,0,'资产总计')==1100 and amount(result,0,'资产总计','previous')==1700
    assert amount(result,0,'少数股东权益')==200 and amount(result,0,'资本公积')==100 and amount(result,0,'资本公积','previous')==700
    assert all(Decimal(v)==0 for v in result['checks'].values())

@pytest.mark.parametrize('defect',['no_proof','wrong_lower_trial','wrong_inner_link','double_nci'])
def test_common_subgroup_missing_or_inconsistent_lower_proof_never_ready(defect):
    raw=subgroup_common();snap=raw['common_restatements'][0]['snapshots'][1]
    if defect=='no_proof':snap['ultimate_controller_group']=None
    elif defect=='wrong_lower_trial':snap['ultimate_controller_group']['entities'][1]['balances'][0]['closing']='401'
    elif defect=='wrong_inner_link':snap['ultimate_controller_group']['ownership'][0]['investment_carrying']='201'
    else:snap['ultimate_controller_group']['entities'][0]['balances'].append(line('少数股东权益','equity',-200))
    assert not build(raw)['statements_ready']

def intraday():
    from app.complex_statements import template
    raw=deepcopy(template()['example'])
    raw['current']['entities'][0]['balances']=[line('银行存款','asset',1450),line('长期股权投资','asset',600),line('实收资本','equity',-2000),line('资本公积','equity',-25),line('利润分配','equity',-25)]
    raw['current']['entities'][1]['balances']=[line('银行存款','asset',925),line('长期股权投资','asset',250),line('实收资本','equity',-1000),line('资本公积','equity',-50),line('利润分配','equity',-25),line('主营业务收入','profit',-100,-100)]
    raw['current']['ownership'][0].update(share='.6',investment_carrying='600');raw['current']['ownership'][1].update(share='.5',investment_carrying='250')
    raw['ownership_periods']=[]
    for start,end,a,b in [('2026-01-01','2026-06-30','.8','.75'),('2026-07-01','2026-12-31','.6','.5')]:
        raw['ownership_periods'].append(dict(year=2026,period_from=start,period_to=end,ownership=[dict(owner_id=o,child_id=c,share=v,source_ref='合成分段实际控制图',complete=True) for o,c,v in [('P','A',a),('A','B',b)]],results=[dict(entity_id=i,net_profit=str(v),oci='0',source_ref='合成实际半年利润',complete=True) for i,v in [('P',0),('A',50),('B',100)]],profits_after_internal_eliminations=True,control_scope_reviewed=True,source_ref='合成连续分段',complete=True))
    raw['ownership_transactions']=[dict(key='upper',changed_on='2026-07-01',owner_id='P',child_id='A',share_before='.8',share_after='.6',consideration='250',net_assets_at_change='1125',capital_reserve_available='0',net_assets_trial=[line('银行存款','asset',1275),line('实收资本','equity',-1000),line('少数股东权益','equity',-150),line('利润分配','equity',-125)],control_retained=True,complete=True,source_ref='合成上午交割',equity_movement_source_ref='上层交割权益',intraday_order=1,intraday_order_source_ref='合成上午10点交割通知'),dict(key='lower',changed_on='2026-07-01',owner_id='A',child_id='B',share_before='.75',share_after='.5',consideration='200',net_assets_at_change='600',capital_reserve_available='0',net_assets_trial=[line('银行存款','asset',600),line('实收资本','equity',-500),line('利润分配','equity',-100)],control_retained=True,complete=True,source_ref='合成下午交割',equity_movement_source_ref='下层交割权益',intraday_order=2,intraday_order_source_ref='合成下午15点交割通知')]
    raw['equity_current']['movements']=[movement('综合收益总额',{'未分配利润':160,'少数股东权益':140}),movement('所有者投入和减少资本',{'资本公积':25,'少数股东权益':225},'上层交割权益'),movement('所有者投入和减少资本',{'资本公积':30,'少数股东权益':170},'下层交割权益')]
    raw['cash_current']['entities'][0]=cash('P',1200,1450,[('收到其他与筹资活动有关的现金',250)]);raw['cash_current']['entities'][1]=cash('A',625,925,[('销售商品、提供劳务收到的现金',100),('收到其他与筹资活动有关的现金',200)])
    return raw

def test_intraday_lower_owner_nci_includes_outside_share_of_cash_and_four_tables_balance():
    result=build(intraday());assert result['statements_ready'],result['pending']
    assert amount(result,0,'资产总计')==3075 and amount(result,0,'少数股东权益')==860
    assert amount(result,0,'资本公积')==55 and amount(result,1,'归属于母公司股东的净利润')==160
    assert amount(result,1,'少数股东损益')==140
    transactions=[r for r in result['calculations']['ownership_periods'][0]['segments'] if 'transaction' in r]
    assert transactions[1]['owner_economic_interest']=='0.6' and Decimal(transactions[1]['minority_equity_change'])==170
    assert all(Decimal(v)==0 for v in result['checks'].values())

@pytest.mark.parametrize('defect',['missing_order','duplicate_order','reverse_order','missing_source','omitted_step'])
def test_intraday_missing_or_reordered_evidence_is_not_ready(defect):
    raw=intraday();events=raw['ownership_transactions']
    if defect=='missing_order':events[1]['intraday_order']=None
    elif defect=='duplicate_order':events[1]['intraday_order']=1
    elif defect=='reverse_order':events[0]['intraday_order']=2;events[1]['intraday_order']=1
    elif defect=='missing_source':events[0]['intraday_order_source_ref']=''
    else:events.pop()
    assert not build(raw)['statements_ready']

def bundled():
    old=group(2025,[entity('P',2025,[line('银行存款','asset',1000),line('长期股权投资','asset',800),line('实收资本','equity',-1800)]),entity('S',2025,[line('银行存款','asset',1000),line('实收资本','equity',-1000)])],[edge('P','S','.8',800)])
    now=group(2026,[entity('P',2026,[line('银行存款','asset',2460),line('其他权益工具投资','asset',300),line('实收资本','equity',-1800),line('利润分配','equity',-70),line('投资收益','profit',-890,-890)])])
    now['disposals']=[dict(key='bundle-final',disposal_on='2026-12-31',kind='loss_of_control',prior_interest='.6',disposed_interest='.4',proceeds='1200',net_assets_excluding_goodwill='1100',goodwill='0',retained_interest_fair_value='300',retained_interest_carrying='200',reclassifiable_oci_to_profit='50',control_conclusion_reviewed=True,valuation_reviewed=True,oci_treatment_reviewed=True,is_bundled_transaction=True,bundle_accounting_reviewed=True,complete=True,source_ref='合成两笔相互依赖处置协议')]
    bundle=dict(disposal_key='bundle-final',owner_id='P',entity_id='S',bundle_judgement_source_ref='合成合同全部相互依赖的一揽子判断',complete=True,source_ref='合成一揽子完整底稿',other_reclassifiable_oci='0',reclassification_source_ref='累计OCI转出行',original_common_control=False,origin_source_ref='合成原非同控购买档案',historical_common_control_capital='0',common_capital_to_profit='0',common_capital_to_retained='0',stages=[dict(changed_on='2026-07-01',share_before='.8',share_after='.6',proceeds='260',net_assets_at_change='1050',trial=[line('银行存款','asset',1050),line('实收资本','equity',-1000),line('主营业务收入','profit',-50,-50)],oci_movement_source_ref='第一步OCI行',minority_movement_source_ref='第一步少数权益行',control_retained=True,complete=True,source_ref='合成首笔交割')],profits=[dict(period_from=a,period_to=b,net_profit='50',other_net_asset_change='0',lines=[line('主营业务收入','profit',0,-50)],complete=True,source_ref='合成该段实际损益') for a,b in [('2026-01-01','2026-06-30'),('2026-07-01','2026-12-31')]])
    return dict(current=now,comparative=old,bundled_disposals=[bundle],bridges=[dict(event_key='bundle-final',kind='disposal',entity_id='S',owner_id='P',period_from='2026-01-01',period_to='2026-12-31',adjusted_trial_source_ref='退出前实际利润',opening_net_assets='1000',change_to_event='100',event_net_assets='1100',cash_at_change='1100',adjustments_source_ref='合成退出现金和净资产来源',complete=True,source_ref='合成处置桥接')],departed_results=[dict(entity_id='S',period_from='2026-01-01',period_to='2026-12-31',net_profit='100',internal_returns_eliminated=True,lines=[line('主营业务收入','profit',0,-100)],source_ref='退出前实际利润',complete=True)],cash_current=cashes([cash('P',1000,2460,[('收到其他与筹资活动有关的现金',260),('处置子公司及其他营业单位收到的现金净额',1200)]),cash('S',1000,1100,[('销售商品、提供劳务收到的现金',100)])]),cash_comparative=cashes([cash('P',1000,1000),cash('S',1000,1000)]),equity_current=equity(1800,nci=200,movements=[movement('综合收益总额',{'未分配利润':960,'少数股东权益':30}),movement('综合收益总额',{'其他综合收益':50},'第一步OCI行'),movement('所有者投入和减少资本',{'少数股东权益':210},'第一步少数权益行'),movement('所有者投入和减少资本',{'少数股东权益':-440},'失控去除少数权益'),movement('综合收益总额',{'其他综合收益':-50},'累计OCI转出行')]),equity_comparative=equity(1800,nci=200),profit_current=dict(profit(),line_details={'对联营企业和合营企业投资收益':'0','以摊余成本计量的金融资产终止确认收益':'0'}),profit_comparative=profit(),nonfinancial_group=True)

def test_bundle_oci_not_double_recognized_and_actual_segmented_disposal_reaches_four_tables():
    result=build(bundled());assert result['statements_ready'],result['pending']
    assert amount(result,0,'资产总计')==2760 and amount(result,0,'少数股东权益')==0
    assert amount(result,1,'投资收益')==890 and amount(result,1,'归属于母公司股东的净利润')==960
    assert amount(result,1,'少数股东损益')==30
    assert result['calculations']['bundled_disposals'][0]['cumulative_bundle_oci']=='50.00'
    assert all(Decimal(v)==0 for v in result['checks'].values())

@pytest.mark.parametrize('defect',['no_bundle','wrong_oci','capital_instead','missing_reclass','wrong_profits','wrong_stage_net','common_capital_profit','common_capital_retained'])
def test_bundle_incomplete_or_wrong_classification_never_becomes_ready(defect):
    raw=bundled();bundle=raw['bundled_disposals'][0]
    if defect=='no_bundle':raw['bundled_disposals']=[]
    elif defect=='wrong_oci':raw['current']['disposals'][0]['reclassifiable_oci_to_profit']='49'
    elif defect=='capital_instead':raw['equity_current']['movements'][1]['cells']={'资本公积':'50','少数股东权益':'210'}
    elif defect=='missing_reclass':bundle['reclassification_source_ref']='no-source'
    elif defect=='wrong_profits':bundle['profits'][0]['net_profit']='49'
    elif defect=='wrong_stage_net':bundle['stages'][0]['net_assets_at_change']='1049'
    elif defect=='common_capital_profit':bundle.update(original_common_control=True,historical_common_control_capital='50',common_capital_to_profit='50')
    else:bundle.update(original_common_control=True,historical_common_control_capital='50',common_capital_to_retained='50')
    assert not build(raw)['statements_ready']

def test_near_singular_valid_cycle_remains_bounded_and_structure_changes_need_real_periods():
    q=Decimal('.99999999');tiny=Decimal('.00000001')
    result=solve(['P','A','B'],[('P','A',tiny),('P','B',tiny),('A','B',q),('B','A',q)],{'P':Decimal(1)},True)
    assert result['A']==result['B']==Decimal(1)
    raw=cycle();raw['comparative']['ownership'].pop()
    result=build(raw);assert not result['statements_ready']
    assert any('持股比例变化' in p for p in result['pending'])


def test_bundle_balanced_sources_and_explicit_prior_profit_split_remain_required():
    raw=bundled();raw['bundled_disposals'][0]['profits'][0]['other_net_asset_change']=None
    assert not build(raw)['statements_ready']
    raw=bundled();raw['bundled_disposals'][0]['stages'][0]['trial'][0]['closing']='1051'
    assert not build(raw)['statements_ready']

def test_new_cases_actual_http_excel_and_historical_source_formulas():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from io import BytesIO
    from openpyxl import load_workbook
    from app.complex_statements import router
    app=FastAPI();app.include_router(router)
    @app.middleware('http')
    async def actor(request,call_next):
        request.state.user=SimpleNamespace(is_super_admin=True)
        return await call_next(request)
    with TestClient(app) as http:
        for maker in (cycle,subgroup_common,intraday,bundled):
            raw=maker();response=http.post('/api/reports/consolidation/complex/statements/preview',json=raw)
            assert response.status_code==200 and response.json()['statements_ready'],response.text
            response=http.post('/api/reports/consolidation/complex/statements/export-excel',json=raw)
            assert response.status_code==200
            book=load_workbook(BytesIO(response.content))
            assert len(book.sheetnames)>=5
            if maker is bundled:assert '一揽子处置OCI' in book.sheetnames


def test_cycle_trade_cannot_be_misrepresented_as_simple_external_nci_sale():
    from app.consolidation_periods import _cyclic
    assert _cyclic({('P','A'):Decimal('.8'),('A','B'):Decimal('.2'),('B','A'):Decimal('.1')})
    assert not _cyclic({('P','A'):Decimal('.8'),('A','B'):Decimal('.2')})
    raw=intraday();raw['ownership_transactions'][1].update(consideration='100',capital_reserve_available='100')
    result=build(raw);assert not result['statements_ready']
    assert any('真实权益试算' in p for p in result['pending'])

def test_recognized_common_control_origin_cannot_recycle_capital_in_standalone_disposal():
    from app.complex_consolidation import Disposal,measure_disposal
    source=bundled()['current']['disposals'][0]
    source.update(is_bundled_transaction=False,original_common_control=True)
    result=measure_disposal(Disposal(**source));assert not result['ready']
    source.update(original_common_origin_source_ref='合成原同控取得与资本公积档案',original_common_capital_to_profit='0',original_common_capital_to_retained='0')
    assert measure_disposal(Disposal(**source))['ready']
    source['original_common_capital_to_profit']='1';assert not measure_disposal(Disposal(**source))['ready']

@pytest.mark.parametrize('wrong_kind',['所有者投入和减少资本','利润分配','其他变动','资本公积变动'])
def test_bundle_reclassification_oci_cannot_be_hidden_in_unrelated_equity_row(wrong_kind):
    raw=bundled();raw['equity_current']['movements'][-1]['kind']=wrong_kind
    result=build(raw);assert not result['statements_ready']
    assert any('重分类转出' in item for item in result['pending'])

@pytest.mark.parametrize('stage',['recognition','reclassification','minority'])
def test_bundle_atomic_oci_and_nci_rows_cannot_share_unrelated_cells(stage):
    raw=bundled();index={'recognition':1,'minority':2,'reclassification':4}[stage]
    raw['equity_current']['movements'][index]['cells'].update({'资本公积':'1','未分配利润':'-1'})
    result=build(raw);assert not result['statements_ready']
    assert any('单独列示' in item or '混用其他列' in item or '不能与OCI' in item for item in result['pending'])


def test_bundle_comprehensive_income_explicitly_contains_both_gross_oci_and_reclassification():
    raw=bundled();result=build(raw);assert result['statements_ready'],result['pending']
    presentation=result['calculations']['bundled_disposals'][0]['presentation']
    assert presentation['bundle_oci_recognized']=='50.00' and presentation['reclassification_oci']=='-50.00'
    assert presentation['reclassification_in_net_profit']=='50.00' and presentation['net_current_oci']=='0.00'
    ci=next(row for row in result['sheets'][3]['rows'] if row['item']=='综合收益总额')
    assert Decimal(ci['cells']['其他综合收益'])==0
    assert Decimal(ci['cells']['未分配利润'])==960 and Decimal(ci['cells']['少数股东权益'])==30
    assert amount(result,1,'投资收益')==890
    assert all(Decimal(value)==0 for value in result['checks'].values())
