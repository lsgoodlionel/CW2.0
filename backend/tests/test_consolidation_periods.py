from copy import deepcopy
from decimal import Decimal
import pytest
from app.complex_statements import ComplexStatementsIn,build_complex_statements
from app.consolidated_statements import EQ_COLUMNS

def line(name,cat,amount,movement='0'):return dict(account_name=name,category=cat,closing=str(amount),movement=str(movement),source_ref='仅合成：已调整试算明细')
def entity(ident,year,lines):return dict(entity_id=ident,name='仅合成'+ident,year=year,currency='CNY',policy_id='policy',source_ref='仅合成：完整单体',complete=True,control=dict(power=True,variable_returns=True,ability_to_affect_returns=True,basis='仅合成控制协议'),profit_excludes_closing_and_internal_returns=True,oci_excludes_internal_returns=True,balances=lines)
def link(share,cost):return dict(owner_id='P',child_id='S',share=str(share),investment_account='长期股权投资',investment_carrying=str(cost),recognized_goodwill='0',measurement_adjusted=True,complete=True,source_ref='仅合成持股和投资计量')
def group(year,entities,links=()):return dict(year=year,parent_id='P',scope_complete=True,entities=entities,ownership=list(links))
def cash(ident,opening,closing,lines=()):return dict(entity_id=ident,opening=str(opening),closing=str(closing),fx='0',source_ref='仅合成现金来源',complete=True,lines=[dict(item=k,amount=str(v),source_ref='仅合成现金回单') for k,v in lines])
def cashes(items):return dict(currency='CNY',complete=True,source_ref='仅合成现金范围',internal_flows_complete=True,excluded_money='0',non_money_equivalents='0',entities=items)
def equity(capital,reserve='0',retained='0',nci='0',movements=()):
    values={k:'0' for k in EQ_COLUMNS};values.update({'实收资本（或股本）':str(capital),'资本公积':str(reserve),'未分配利润':str(retained),'少数股东权益':str(nci)})
    return dict(opening=values,movements=list(movements),source_ref='仅合成权益桥接',complete=True)
def movement(kind,cells,source='仅合成权益发生'):return dict(kind=kind,cells={k:str(v) for k,v in cells.items()},source_ref=source,complete=True)
def profit():return dict(source_ref='仅合成持续经营/OCI/EPS',complete=True,discontinued_profit='0',oci=dict(source_ref='仅合成无OCI',complete=True,parent_nonreclassifiable={},parent_reclassifiable={},minority='0'),eps=dict(source_ref='仅合成非上市EPS不适用',complete=True,applicable=False))
def amount(result,sheet,item,key='current'):return Decimal(next(r[key] for r in result['sheets'][sheet]['rows'] if r['item']==item))
def build(raw):return build_complex_statements(ComplexStatementsIn(**raw))

def segmented():
    old=[entity('P',2025,[line('银行存款','asset',1000),line('长期股权投资','asset',800),line('实收资本','equity',-1800)]),entity('S',2025,[line('银行存款','asset',1000),line('实收资本','equity',-1000)])]
    new=[entity('P',2026,[line('银行存款','asset',1250),line('长期股权投资','asset',600),line('实收资本','equity',-1800),line('资本公积','equity',-40),line('利润分配','equity',-10)]),entity('S',2026,[line('银行存款','asset',1100),line('实收资本','equity',-1000),line('主营业务收入','profit',-100,-100)])]
    periods=[]
    for start,end,share in [('2026-01-01','2026-06-30','.8'),('2026-07-01','2026-12-31','.6')]:
        periods.append(dict(year=2026,period_from=start,period_to=end,ownership=[dict(owner_id='P',child_id='S',share=share,source_ref='仅合成分段直接持股',complete=True)],results=[dict(entity_id=i,net_profit=str(v),oci='0',source_ref='仅合成该期间实际损益',complete=True) for i,v in [('P',0),('S',50)]],profits_after_internal_eliminations=True,control_scope_reviewed=True,source_ref='仅合成分段已调整利润',complete=True))
    return dict(current=group(2026,new,[link('.6',600)]),comparative=group(2025,old,[link('.8',800)]),ownership_periods=periods,
        ownership_transactions=[dict(key='sale20',changed_on='2026-07-01',owner_id='P',child_id='S',share_before='.8',share_after='.6',consideration='250',net_assets_at_change='1050',capital_reserve_available='0',net_assets_trial=[line('银行存款','asset',1050),line('实收资本','equity',-1000),line('主营业务收入','profit',-50,-50)],control_retained=True,source_ref='仅合成出售但保控协议',complete=True,equity_movement_source_ref='仅合成保控出售入账')],
        cash_current=cashes([cash('P',1000,1250,[('收到其他与筹资活动有关的现金',250)]),cash('S',1000,1100,[('销售商品、提供劳务收到的现金',100)])]),cash_comparative=cashes([cash('P',1000,1000),cash('S',1000,1000)]),
        equity_current=equity(1800,nci=200,movements=[movement('综合收益总额',{'未分配利润':70,'少数股东权益':30}),movement('所有者投入和减少资本',{'资本公积':40,'少数股东权益':210},'仅合成保控出售入账')]),equity_comparative=equity(1800,nci=200),profit_current=profit(),profit_comparative=profit(),nonfinancial_group=True)


def common():
    snapshots=[]
    for point,year in [('comparative_opening',2024),('comparative_closing',2025),('current_closing',2026)]:
        parent=entity('P',year,[line('银行存款','asset',400 if year==2026 else 1000),line('长期股权投资','asset',500 if year==2026 else 0),line('实收资本','equity',-800),line('资本公积','equity',-100 if year==2026 else -200)])
        child=entity('S',year,[line('银行存款','asset',500),line('实收资本','equity',-500)])
        original=group(year,[deepcopy(parent)]);restated=group(year,[deepcopy(parent),deepcopy(child)],[link(1,500 if year==2026 else 0)])
        snapshots.append(dict(point=point,income_included_from=f'{year}-01-01',income_included_to=f'{year}-12-31',original=original,restated=restated,ultimate_controller_entities=[deepcopy(child)],capital_reserve_available='200',source_ref='仅合成最终控制方账面与重述三时点',complete=True))
    current=deepcopy(snapshots[-1]['restated']);current['acquisitions']=[dict(key='commonS',kind='common',acquisition_on='2026-07-01',ownership_after='1',consideration='600',identifiable_assets_fair_value='500',liabilities_fair_value='0',deferred_tax_assets='0',deferred_tax_liabilities='0',tax_reviewed=True,ultimate_controller_book_net_assets='500',common_control_not_temporary=True,available_capital_reserve='200',comparative_restatement_reviewed=True,source_ref='仅合成同控合并协议及账面净资产',complete=True)]
    return dict(current=current,comparative=deepcopy(snapshots[1]['restated']),common_restatements=[dict(event_key='commonS',entity_id='S',owner_id='P',ultimate_controller='仅合成最终控制方U',common_control_from='2020-01-01',common_control_not_temporary=True,owner_before_event=deepcopy(snapshots[1]['original']['entities'][0]['balances']),owner_after_event=deepcopy(snapshots[-1]['original']['entities'][0]['balances']),owner_posting_source_ref='仅合成同控入账分录',snapshots=snapshots,source_ref='仅合成完整同控追溯证据',complete=True)],
        cash_current=cashes([cash('P',1000,400,[('取得子公司及其他营业单位支付的现金净额',600)]),cash('S',500,500)]),cash_comparative=cashes([cash('P',1000,1000),cash('S',500,500)]),
        equity_current=equity(800,reserve=700,movements=[movement('所有者投入和减少资本',{'资本公积':-600})]),equity_comparative=equity(800,reserve=700),profit_current=profit(),profit_comparative=profit(),nonfinancial_group=True)


def test_segmented_actual_income_reaches_all_four_statements():
    raw=segmented();r=build(raw)
    assert r['statements_ready'],r['pending']
    assert amount(r,0,'资产总计')==2350 and amount(r,0,'少数股东权益')==440
    assert amount(r,1,'归属于母公司股东的净利润')==70 and amount(r,1,'少数股东损益')==30
    assert amount(r,1,'投资收益')==0 and amount(r,2,'筹资活动产生的现金流量净额')==250
    assert all(Decimal(v)==0 for v in r['checks'].values())
    assert r['calculations']['ownership_periods'][0]['segments'][1]['capital_reserve_change']=='40.00'


def test_common_control_restatement_preserves_original_and_updates_three_points_and_four_tables():
    raw=common();before=deepcopy(raw);r=build(raw)
    assert r['statements_ready'],r['pending']
    assert raw==before
    assert amount(r,0,'资产总计')==900 and amount(r,0,'资产总计','previous')==1500
    assert amount(r,0,'资本公积')==100 and amount(r,0,'资本公积','previous')==700
    assert amount(r,2,'期初现金及现金等价物余额')==1500 and amount(r,2,'期末现金及现金等价物余额')==900
    assert all(Decimal(v)==0 for v in r['checks'].values()) and not r['filing_ready']
    assert len(r['calculations']['common_restatements'][0]['snapshots'])==3

@pytest.mark.parametrize('defect',['gap','overlap','wrong_profit','wrong_equity','missing_transaction','wrong_date','unknown_year','oci','uncontrolled'])
def test_segmented_incomplete_or_fabricated_evidence_blocks(defect):
    raw=segmented()
    if defect=='gap':raw['ownership_periods'][1]['period_from']='2026-07-02'
    elif defect=='overlap':raw['ownership_periods'][1]['period_from']='2026-06-30'
    elif defect=='wrong_profit':raw['ownership_periods'][1]['results'][1]['net_profit']='49'
    elif defect=='wrong_equity':raw['equity_current']['movements'][1]['cells']['资本公积']='41'
    elif defect=='missing_transaction':raw['ownership_transactions']=[]
    elif defect=='wrong_date':raw['ownership_transactions'][0]['changed_on']='2026-07-02'
    elif defect=='unknown_year':raw['ownership_periods'][0].update(year=2024,period_from='2024-01-01',period_to='2024-06-30')
    elif defect=='oci':raw['ownership_periods'][0]['results'][1]['oci']='10'
    else:raw['ownership_transactions'][0]['control_retained']=False
    r=build(raw);assert not r['statements_ready'] and r['pending']

@pytest.mark.parametrize('defect',['missing_snapshot','wrong_start','ultimate_book','changed_parent','fake_journal','wrong_opening','fair_value','missing_final_control'])
def test_common_control_cannot_replace_independent_book_values_or_original_comparatives(defect):
    raw=common();f=raw['common_restatements'][0]
    if defect=='missing_snapshot':f['snapshots']=f['snapshots'][1:]
    elif defect=='wrong_start':f['common_control_from']='2025-07-01'
    elif defect=='ultimate_book':f['snapshots'][1]['ultimate_controller_entities'][0]['balances'][0]['closing']='501'
    elif defect=='changed_parent':f['snapshots'][1]['original']['entities'][0]['balances'][0]['closing']='999'
    elif defect=='fake_journal':f['owner_after_event'][3]['closing']='-101'
    elif defect=='wrong_opening':raw['equity_comparative']['opening']['资本公积']='200'
    elif defect=='fair_value':raw['current']['ownership'][0]['recognized_goodwill']='10'
    else:f['common_control_not_temporary']=False
    r=build(raw);assert not r['statements_ready'] and r['pending']


def test_multiple_transactions_use_actual_uneven_profit_periods_not_time_or_year_end_shares():
    raw=segmented();p,s=raw['current']['entities']
    p['balances']=[line('银行存款','asset',1320),line('长期股权投资','asset',600),line('实收资本','equity',-1800),line('资本公积','equity',-106),line('利润分配','equity',-14)]
    s['balances']=[line('银行存款','asset',1200),line('实收资本','equity',-1000),line('主营业务收入','profit',-200,-200)]
    periods=[]
    for start,end,share,profitvalue in [('2026-01-01','2026-03-31','.8',30),('2026-04-01','2026-09-30','.7',80),('2026-10-01','2026-12-31','.6',90)]:
        segment=deepcopy(raw['ownership_periods'][0]);segment.update(period_from=start,period_to=end);segment['ownership'][0]['share']=share;segment['results'][1]['net_profit']=str(profitvalue);periods.append(segment)
    transactions=[]
    for key,day,before,after,paid,net in [('sale10a','2026-04-01','.8','.7',150,1030),('sale10b','2026-10-01','.7','.6',170,1110)]:
        tx=deepcopy(raw['ownership_transactions'][0]);tx.update(key=key,changed_on=day,share_before=before,share_after=after,consideration=str(paid),net_assets_at_change=str(net),equity_movement_source_ref=key,net_assets_trial=[line('银行存款','asset',net),line('实收资本','equity',-1000),line('主营业务收入','profit',1000-net,1000-net)]);transactions.append(tx)
    raw['ownership_periods']=periods;raw['ownership_transactions']=transactions
    raw['equity_current']['movements']=[movement('综合收益总额',{'未分配利润':134,'少数股东权益':66}),movement('所有者投入和减少资本',{'资本公积':47,'少数股东权益':103},'sale10a'),movement('所有者投入和减少资本',{'资本公积':59,'少数股东权益':111},'sale10b')]
    raw['cash_current']=cashes([cash('P',1000,1320,[('收到其他与筹资活动有关的现金',320)]),cash('S',1000,1200,[('销售商品、提供劳务收到的现金',200)])])
    r=build(raw);assert r['statements_ready'],r['pending']
    assert amount(r,1,'归属于母公司股东的净利润')==134 and amount(r,1,'少数股东损益')==66
    assert amount(r,0,'少数股东权益')==480 and all(Decimal(v)==0 for v in r['checks'].values())


def test_upstream_share_change_recalculates_economic_paths_and_subgroup_net_assets_without_double_counting():
    from app.complex_statements import template
    raw=deepcopy(template()['example']);p=raw['current']['entities'][0]
    p['balances']=[line('银行存款','asset',1450),line('长期股权投资','asset',600),line('实收资本','equity',-2000),line('资本公积','equity',-25),line('利润分配','equity',-25)]
    raw['current']['ownership'][0].update(share='.6',investment_carrying='600')
    periods=[]
    for start,end,share in [('2026-01-01','2026-06-30','.8'),('2026-07-01','2026-12-31','.6')]:
        periods.append(dict(year=2026,period_from=start,period_to=end,ownership=[dict(owner_id=o,child_id=c,share=f,source_ref='合成多层实际持股',complete=True) for o,c,f in [('P','A',share),('A','B','.75')]],results=[dict(entity_id=i,net_profit=str(v),oci='0',source_ref='合成多层分段损益',complete=True) for i,v in [('P',0),('A',50),('B',100)]],profits_after_internal_eliminations=True,control_scope_reviewed=True,source_ref='合成多层期间',complete=True))
    raw['ownership_periods']=periods
    raw['ownership_transactions']=[dict(key='reduceA',changed_on='2026-07-01',owner_id='P',child_id='A',share_before='.8',share_after='.6',consideration='250',net_assets_at_change='1125',capital_reserve_available='0',control_retained=True,source_ref='合成多层保控交易',complete=True,equity_movement_source_ref='多层权益变动',net_assets_trial=[line('银行存款','asset',1275),line('实收资本','equity',-1000),line('少数股东权益','equity',-150),line('主营业务收入','profit',-125,-125)])]
    raw['equity_current']['movements']=[movement('综合收益总额',{'未分配利润':175,'少数股东权益':125}),movement('所有者投入和减少资本',{'资本公积':25,'少数股东权益':225},'多层权益变动')]
    raw['cash_current']['entities'][0]=cash('P',1200,1450,[('收到其他与筹资活动有关的现金',250)])
    r=build(raw);assert r['statements_ready'],r['pending']
    assert amount(r,0,'少数股东权益')==675 and amount(r,1,'归属于母公司股东的净利润')==175
    assert amount(r,1,'少数股东损益')==125 and all(Decimal(v)==0 for v in r['checks'].values())
    assert Decimal(r['calculations']['ownership_periods'][0]['segments'][-1]['effective_ownership']['B'])==Decimal('.450')


def test_wrong_or_missing_transaction_day_trial_cannot_become_ready_from_matching_equity_totals():
    raw=segmented();raw['ownership_transactions'][0]['net_assets_trial'][0]['closing']='1049'
    r=build(raw);assert not r['statements_ready'] and any('交易日持续计算净资产' in p for p in r['pending'])


def test_common_restates_actual_comparative_and_current_profit_not_only_zero_balance_examples():
    raw=common();fact=raw['common_restatements'][0]
    for snap in fact['snapshots']:
        year=snap['restated']['year']
        if year==2024:continue
        child=snap['restated']['entities'][1];rows=[line('银行存款','asset',550 if year==2025 else 600),line('实收资本','equity',-500)]
        if year==2026:rows.append(line('利润分配','equity',-50))
        rows.append(line('主营业务收入','profit',-50,-50));child['balances']=rows;snap['ultimate_controller_entities'][0]['balances']=deepcopy(rows)
        if year==2026:
            for g in (snap['original'],snap['restated']):
                g['entities'][0]['balances'][1]['closing']='575';g['entities'][0]['balances'][3]['closing']='-175'
            snap['restated']['ownership'][0]['investment_carrying']='575'
    raw['current']=deepcopy(fact['snapshots'][2]['restated']);raw['current']['acquisitions']=common()['current']['acquisitions'];raw['current']['acquisitions'][0]['ultimate_controller_book_net_assets']='575'
    raw['comparative']=deepcopy(fact['snapshots'][1]['restated']);fact['owner_after_event']=deepcopy(fact['snapshots'][2]['original']['entities'][0]['balances'])
    raw['equity_comparative']=equity(800,reserve=700,movements=[movement('综合收益总额',{'未分配利润':50})])
    raw['equity_current']=equity(800,reserve=700,retained=50,movements=[movement('综合收益总额',{'未分配利润':50}),movement('所有者投入和减少资本',{'资本公积':-600})])
    raw['cash_comparative']=cashes([cash('P',1000,1000),cash('S',500,550,[('销售商品、提供劳务收到的现金',50)])])
    raw['cash_current']=cashes([cash('P',1000,400,[('取得子公司及其他营业单位支付的现金净额',600)]),cash('S',550,600,[('销售商品、提供劳务收到的现金',50)])])
    r=build(raw);assert r['statements_ready'],r['pending']
    assert amount(r,1,'净利润')==50 and amount(r,1,'净利润','previous')==50
    assert amount(r,0,'未分配利润')==100 and amount(r,0,'未分配利润','previous')==50
    assert amount(r,0,'资本公积')==100 and amount(r,2,'经营活动产生的现金流量净额')==50
    assert all(Decimal(v)==0 for v in r['checks'].values())


def test_source_schema_and_export_include_actual_restatement_originals_and_period_economic_paths():
    from io import BytesIO
    from openpyxl import load_workbook
    from app.complex_statements import template,statements_workbook
    schema=template()['input_schema']
    assert schema['properties']['ownership_periods']['title']=='持股期间与实际损益分段'
    assert schema['$defs']['PeriodShare']['properties']['share']['title']=='直接持股比例（0—1）'
    book=load_workbook(BytesIO(statements_workbook(build(common()))))
    assert '同控追溯对照' in book.sheetnames
    assert any(row[6].value=='资本公积' and Decimal(row[8].value)==-700 for row in list(book['同控追溯对照'])[1:])
    book=load_workbook(BytesIO(statements_workbook(build(segmented()))))
    assert '持股期间归属' in book.sheetnames
    assert any(str(cell.value)=='70.00' for row in book['持股期间归属'] for cell in row)


@pytest.mark.parametrize('target',['period','transaction','trial','common_trial','ultimate'])
def test_new_sources_cannot_be_whitespace_even_if_marked_complete(target):
    from pydantic import ValidationError
    raw=common() if target in {'common_trial','ultimate'} else segmented()
    if target=='period':raw['ownership_periods'][0]['source_ref']='  '
    elif target=='transaction':raw['ownership_transactions'][0]['source_ref']='  '
    elif target=='trial':raw['ownership_transactions'][0]['net_assets_trial'][0]['account_name']='  '
    elif target=='common_trial':raw['common_restatements'][0]['owner_before_event'][0]['source_ref']='  '
    else:raw['common_restatements'][0]['snapshots'][0]['ultimate_controller_entities'][0]['source_ref']='  '
    with pytest.raises(ValidationError):ComplexStatementsIn(**raw)
