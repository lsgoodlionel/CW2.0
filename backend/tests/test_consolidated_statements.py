from copy import deepcopy
from decimal import Decimal
from io import BytesIO
from openpyxl import load_workbook

from app.consolidated_reports import consolidation_template
from app.consolidated_statements import StatementsIn, build_statements, statements_workbook, EQ_COLUMNS


def example():
    current=consolidation_template()['example'];prior=deepcopy(current)
    for entity in prior['entities']:entity['year']=2025
    parent,sub=current['entities']
    parent['balances'][0]['closing']='1700'
    parent['balances'] += [dict(account_name='本年利润',category='equity',closing='-500',movement='0',source_ref='parent-profit'),dict(account_name='主营业务收入',category='profit',closing='0',movement='-500',source_ref='parent-sales')]
    sub['balances'][0]['closing']='1100'
    sub['balances'] += [dict(account_name='本年利润',category='equity',closing='-100',movement='0',source_ref='sub-profit'),dict(account_name='主营业务收入',category='profit',closing='0',movement='-200',source_ref='sub-sales'),dict(account_name='管理费用',category='profit',closing='0',movement='100',source_ref='sub-expense')]
    current['eliminations'].append(dict(key='NCI-PROFIT',kind='investment_equity',basis='合成例：已核实20%归属',evidence_refs=['sub-profit'],lines=[dict(entity_id='DEMO-S',account_name='本年利润',category='equity',debit=100),dict(entity_id='DEMO-P',account_name='本年利润',category='equity',credit=80),dict(entity_id='DEMO-P',account_name='少数股东权益',category='equity',credit=20)]))
    profit=dict(source_ref='profit-facts',complete=True,discontinued_profit='0',oci=dict(source_ref='oci-reviewed-none',complete=True,parent_nonreclassifiable={},parent_reclassifiable={},minority='0'),eps=dict(source_ref='non-public-no-eps',complete=True,applicable=False))
    def cash(entity_id,opening,closing,lines):return dict(entity_id=entity_id,source_ref='cash-scope-verified',complete=True,opening=opening,closing=closing,fx='0',lines=[dict(item=k,amount=v,source_ref='cash-source-'+str(i)) for i,(k,v) in enumerate(lines)])
    cash_prior=dict(source_ref='prior-cash',complete=True,internal_flows_complete=True,excluded_money='0',non_money_equivalents='0',entities=[cash('DEMO-P','1200','1200',[]),cash('DEMO-S','1000','1000',[])])
    cash_current=dict(source_ref='current-cash',complete=True,internal_flows_complete=True,excluded_money='0',non_money_equivalents='0',entities=[cash('DEMO-P','1200','1700',[('销售商品、提供劳务收到的现金','500')]),cash('DEMO-S','1000','1100',[('销售商品、提供劳务收到的现金','200'),('支付其他与经营活动有关的现金','100')])])
    opening={c:'0' for c in EQ_COLUMNS};opening['实收资本（或股本）']='2000';opening['少数股东权益']='200'
    eq_current=dict(source_ref='equity-current',complete=True,opening=opening,movements=[dict(source_ref='profit-reviewed',complete=True,kind='综合收益总额',cells={'未分配利润':'580','少数股东权益':'20'})])
    eq_prior=dict(source_ref='equity-prior',complete=True,opening=opening,movements=[])
    return dict(current=current,comparative=prior,cash_current=cash_current,cash_comparative=cash_prior,equity_current=eq_current,equity_comparative=eq_prior,profit_current=deepcopy(profit),profit_comparative=deepcopy(profit),nonfinancial_group=True)


def amount(data,sheet,item,key='current'):
    return Decimal(next(r[key] for r in data['sheets'][sheet]['rows'] if r['item']==item))


def test_input_json_to_computed_four_statements_and_excel_with_nci_and_comparative():
    payload=example();snapshot=deepcopy(payload);data=build_statements(StatementsIn(**payload))
    assert data['statements_ready'],data['pending']
    assert not data['filing_ready'] and payload==snapshot
    assert amount(data,0,'资产总计')==2800 and amount(data,0,'少数股东权益')==220
    assert amount(data,0,'归属于母公司所有者权益合计')==2580
    assert amount(data,0,'资产总计','previous')==2200
    assert amount(data,1,'营业收入')==700 and amount(data,1,'净利润')==600
    assert amount(data,1,'归属于母公司股东的净利润')==580 and amount(data,1,'少数股东损益')==20
    assert amount(data,2,'经营活动产生的现金流量净额')==600
    assert amount(data,2,'期初现金及现金等价物余额')==2200 and amount(data,2,'期末现金及现金等价物余额')==2800
    closing=next(r for r in data['sheets'][3]['rows'] if r['item']=='本年年末余额')
    assert Decimal(closing['cells']['所有者权益合计'])==2800 and Decimal(closing['previous_cells']['所有者权益合计'])==2200
    assert all(Decimal(v)==0 for v in data['checks'].values())
    workbook=load_workbook(BytesIO(statements_workbook(data)))
    assert workbook.sheetnames==['范围与勾稽','合并资产负债表','合并利润表','合并现金流量表','合并所有者权益变动表']


def test_missing_period_cash_oci_and_equity_are_pending_not_zero_filled():
    data=example()
    for field in ('comparative','cash_current','equity_current','profit_current'):data.pop(field)
    result=build_statements(StatementsIn(**data))
    assert not result['statements_ready'] and len(result['pending'])>=5
    assert next(r for r in result['sheets'][0]['rows'] if r['item']=='资产总计')['previous'] is None
    assert next(r for r in result['sheets'][2]['rows'] if r['item']=='销售商品、提供劳务收到的现金')['current'] is None
    assert next(r for r in result['sheets'][1]['rows'] if r['item']=='其他综合收益的税后净额')['current'] is None
    assert next(r for r in result['sheets'][3]['rows'] if r['item']=='本年年初余额')['cells']['未分配利润'] is None


def test_bad_cash_counterparty_scope_reconciliation_and_equity_rollforward_block():
    data=example();data['cash_current']['entities'][1]['closing']='1099'
    data['equity_current']['movements'][0]['cells']['未分配利润']='579'
    result=build_statements(StatementsIn(**data))
    assert not result['statements_ready']
    assert any('现金流与现金首尾不符' in p for p in result['pending'])
    assert any('现金范围与货币资金调节差额' in p for p in result['pending'])
    assert any('未分配利润期初加变动' in p for p in result['pending'])


def test_closed_profit_without_source_movements_does_not_silently_report_zero_income():
    data=example();data['current']['entities'][0]['profit_movement_excludes_closing']=False
    result=build_statements(StatementsIn(**data));assert not result['statements_ready']
    assert any('完整利润表须提供剔除结转' in p for p in result['pending'])


def test_basic_and_diluted_eps_from_attributable_profit_and_verified_share_counts():
    data=example();data['profit_current']['eps'].update(applicable=True,ordinary_weighted_shares='100',preferred_dividends='80',potential_dilution=True,diluted_weighted_shares='125',dilution_profit_adjustment='0')
    result=build_statements(StatementsIn(**data));assert result['statements_ready'],result['pending']
    assert amount(result,1,'基本每股收益')==5 and amount(result,1,'稀释每股收益')==4


def test_statement_workbook_does_not_execute_external_formula_text():
    data=build_statements(StatementsIn(**example()));data['company']='=HYPERLINK("https://example.invalid")'
    book=load_workbook(BytesIO(statements_workbook(data)))
    assert book['范围与勾稽']['B1'].data_type=='s'


def test_cash_elimination_cannot_inflate_internal_gross_receipts_or_payments():
    from app.consolidated_statements import CashEliminationLine
    from pydantic import ValidationError
    import pytest
    for amount in ('0','50'):
        with pytest.raises(ValidationError):
            CashEliminationLine(entity_id='P',item='销售商品、提供劳务收到的现金',adjustment=amount)


def test_internal_cash_transfer_is_eliminated_from_both_sides_with_source_and_no_change_to_group_cash():
    data=example();parent,sub=data['current']['entities']
    parent['balances'][0]['closing']='1650';sub['balances'][0]['closing']='1150'
    parent['balances'].append(dict(account_name='其他应收款',category='asset',closing='50',movement='50',source_ref='internal-loan'))
    sub['balances'].append(dict(account_name='其他应付款',category='liability',closing='-50',movement='-50',source_ref='internal-loan'))
    data['current']['eliminations'].append(dict(key='INTERNAL-FUNDS',kind='internal_balance',basis='合成内部往来对账一致',evidence_refs=['internal-loan'],lines=[dict(entity_id='DEMO-S',account_name='其他应付款',category='liability',debit='50'),dict(entity_id='DEMO-P',account_name='其他应收款',category='asset',credit='50')]))
    cash=data['cash_current'];cash['entities'][0]['closing']='1650';cash['entities'][1]['closing']='1150'
    cash['entities'][0]['lines'].append(dict(item='支付其他与经营活动有关的现金',amount='50',source_ref='internal-payment'))
    cash['entities'][1]['lines'].append(dict(item='收到其他与经营活动有关的现金',amount='50',source_ref='internal-receipt'))
    cash['eliminations']=[dict(key='CASH-PAIR',source_ref='internal-loan-reconciled',complete=True,lines=[dict(entity_id='DEMO-P',item='支付其他与经营活动有关的现金',adjustment='-50'),dict(entity_id='DEMO-S',item='收到其他与经营活动有关的现金',adjustment='-50')])]
    result=build_statements(StatementsIn(**data));assert result['statements_ready'],result['pending']
    assert amount(result,2,'收到其他与经营活动有关的现金')==0 and amount(result,2,'支付其他与经营活动有关的现金')==100
    assert amount(result,2,'经营活动产生的现金流量净额')==600 and amount(result,2,'期末现金及现金等价物余额')==2800
    row=next(r for r in result['sheets'][2]['rows'] if r['item']=='收到其他与经营活动有关的现金')
    assert row['sources'][-1]['elimination']=='CASH-PAIR'


def test_download_template_is_synthetic_valid_and_computes_ready_four_statement_amounts():
    from app.consolidated_statements import statements_template
    template=statements_template();assert template['synthetic']
    result=build_statements(StatementsIn(**template['example']))
    assert result['statements_ready'],result['pending']
    assert amount(result,0,'资产总计')==2200


def test_internal_sales_unrealized_inventory_profit_removed_and_nci_attribution_retained():
    data=example();parent,sub=data['current']['entities'];prior_parent=data['comparative']['entities'][0]
    # 合成集团原持有存货70，内部售价100，期末仍由子公司持有；母公司为销售方。
    parent['balances'][0]['closing']='1630';prior_parent['balances'][0]['closing']='1130'
    prior_parent['balances'].append(dict(account_name='存货',category='asset',closing='70',movement='0',source_ref='prior-stock-count'))
    parent['balances'] += [dict(account_name='存货',category='asset',closing='0',movement='-70',source_ref='stock-cost'),dict(account_name='应收账款',category='asset',closing='100',movement='100',source_ref='sale-pair'),dict(account_name='其他业务收入',category='profit',closing='-100',movement='-100',source_ref='sale-pair'),dict(account_name='主营业务成本',category='profit',closing='70',movement='70',source_ref='stock-cost')]
    sub['balances'] += [dict(account_name='存货',category='asset',closing='100',movement='100',source_ref='stock-count'),dict(account_name='应付账款',category='liability',closing='-100',movement='-100',source_ref='sale-pair')]
    data['current']['eliminations'] += [dict(key='SALE-BALANCE',kind='internal_balance',basis='已核实内部往来一致',evidence_refs=['sale-pair'],lines=[dict(entity_id='DEMO-S',account_name='应付账款',category='liability',debit='100'),dict(entity_id='DEMO-P',account_name='应收账款',category='asset',credit='100')]),dict(key='UNREALIZED',kind='internal_sales',basis='期末未向外出售，原成本70，内部售价100；税务差异已核验',tax_reviewed=True,evidence_refs=['sale-pair','stock-count','tax-check'],lines=[dict(entity_id='DEMO-P',account_name='其他业务收入',category='profit',debit='100'),dict(entity_id='DEMO-P',account_name='主营业务成本',category='profit',credit='70'),dict(entity_id='DEMO-S',account_name='存货',category='asset',credit='30')])]
    for field in ('cash_current','cash_comparative'):
        data[field]['entities'][0]['opening']='1130';data[field]['entities'][0]['closing']='1630' if field=='cash_current' else '1130'
    result=build_statements(StatementsIn(**data));assert result['statements_ready'],result['pending']
    assert amount(result,0,'存货')==70 and amount(result,0,'资产总计')==2800
    assert amount(result,1,'营业收入')==700 and amount(result,1,'营业成本')==0 and amount(result,1,'净利润')==600
    assert amount(result,1,'归属于母公司股东的净利润')==580 and amount(result,1,'少数股东损益')==20
    assert amount(result,2,'期末现金及现金等价物余额')==2730


def test_real_json_http_preview_and_excel_routes_validate_and_serialize():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.consolidated_statements import router
    from app.report_disclosures import _read
    app=FastAPI();app.include_router(router)
    with TestClient(app) as client:
        assert client.get('/api/reports/consolidation/statements/template').status_code==401
        app.dependency_overrides[_read]=lambda:None
        template=client.get('/api/reports/consolidation/statements/template').json()
        result=client.post('/api/reports/consolidation/statements/preview',json=example())
        assert result.status_code==200 and result.json()['statements_ready']
        export=client.post('/api/reports/consolidation/statements/export-excel',json=example())
        assert export.status_code==200 and len(load_workbook(BytesIO(export.content)).sheetnames)==5
        assert template['synthetic'] and client.post('/api/reports/consolidation/statements/preview',json=template['example']).json()['statements_ready']
        broken=example();broken['cash_current']['entities'][0]['lines'][0]['amount']='-1'
        assert client.post('/api/reports/consolidation/statements/preview',json=broken).status_code==422
