from copy import deepcopy
from decimal import Decimal
from io import BytesIO
import pytest
from openpyxl import load_workbook
from pydantic import ValidationError
from app.consolidated_reports import ConsolidationIn,consolidate,consolidation_workbook


def sample():
    common=dict(year=2026,currency='CNY',standard='企业会计准则',policy_id='policy-2026',acquisition_reviewed=True,profit_movement_excludes_closing=True)
    def line(name,category,closing):return dict(account_name=name,category=category,closing=str(closing),source_ref='standalone-trial:'+name)
    return dict(parent_id='P',scope_complete=True,source_data_complete=True,scope_basis='董事会及控制权协议已核验',entities=[
        dict(**common,entity_id='P',name='合成母公司',ownership='1',balances=[line('银行存款','asset',1200),line('长期股权投资','asset',800),line('实收资本','equity',-2000)]),
        dict(**common,entity_id='S',name='合成子公司',ownership='.8',control=dict(power=True,variable_returns=True,ability_to_affect_returns=True,basis='持股与董事任免协议'),balances=[line('银行存款','asset',1000),line('实收资本','equity',-1000)])],
        eliminations=[dict(key='INV-S',kind='investment_equity',basis='购买日净资产和投资成本核验',evidence_refs=['investment-agreement','sub-trial'],lines=[
            dict(entity_id='S',account_name='实收资本',category='equity',debit=1000),dict(entity_id='P',account_name='长期股权投资',category='asset',credit=800),dict(entity_id='P',account_name='少数股东权益',category='equity',credit=200)])])


def test_one_level_consolidation_eliminates_investment_and_retains_nci_without_writing_books():
    payload=sample();before=deepcopy(payload);data=consolidate(ConsolidationIn(**payload))
    assert data['worksheet_ready'] and not data['filing_ready']
    assert all(Decimal(v)==0 for v in data['checks'].values())
    rows={r['account_name']:r for r in data['rows']}
    assert Decimal(rows['长期股权投资']['closing'])==0 and Decimal(rows['银行存款']['closing'])==2200
    assert Decimal(rows['实收资本']['closing'])==-2000 and Decimal(data['minority'][0]['minority_equity'])==200
    assert rows['长期股权投资']['sources'][-1]['elimination']=='INV-S' and payload==before
    assert load_workbook(BytesIO(consolidation_workbook(data))).sheetnames==['合并试算底稿','少数股东权益','适用范围与例外']


@pytest.mark.parametrize('change',[lambda p:p['entities'][1].update(control=None),lambda p:p['entities'][1].update(currency='USD'),lambda p:p['entities'][1].update(year=2025),lambda p:p['entities'][1].update(policy_id='different')])
def test_control_period_currency_and_policy_incompatibility_blocks_acceptance(change):
    data=sample();change(data);result=consolidate(ConsolidationIn(**data))
    assert result['errors'] and not result['worksheet_ready']


def test_unbalanced_or_unknown_elimination_is_not_applied():
    data=sample();data['eliminations'][0]['lines'][0]['debit']=999
    result=consolidate(ConsolidationIn(**data));assert not result['applied_eliminations'] and result['errors']
    data=sample();data['eliminations'][0]['lines'][0]['account_name']='伪造科目'
    result=consolidate(ConsolidationIn(**data));assert not result['applied_eliminations'] and result['errors']


def test_duplicate_scope_ids_and_source_accounts_rejected():
    data=sample();data['entities'][1]['entity_id']='P'
    with pytest.raises(ValidationError):ConsolidationIn(**data)
    data=sample();data['entities'][1]['balances']*=2
    with pytest.raises(ValidationError):ConsolidationIn(**data)


def test_scope_acquisition_nci_and_foreign_translation_remain_exceptions():
    data=sample();data.update(scope_complete=False,complex_acquisition=True,foreign_currency_translation=True)
    data['entities'][1]['acquisition_reviewed']=False;data['eliminations']=[]
    result=consolidate(ConsolidationIn(**data));assert len(result['pending'])>=6 and not result['worksheet_ready']


def test_internal_inventory_profit_elimination_has_source_attribution_and_tax_guard():
    data=sample();parent=data['entities'][0];sub=data['entities'][1]
    def line(name,category,closing,movement=0):return dict(account_name=name,category=category,closing=closing,movement=movement,source_ref='internal-sale')
    parent['balances'] += [line('应收账款','asset',100),line('主营业务收入','profit',-100,-100),line('主营业务成本','profit',70,70),line('存货','asset',-70)]
    sub['balances'] += [line('存货','asset',100),line('应付账款','liability',-100)]
    data['eliminations'] += [dict(key='BAL',kind='internal_balance',basis='同一内部对账单',evidence_refs=['pair-1'],lines=[dict(entity_id='S',account_name='应付账款',category='liability',debit=100),dict(entity_id='P',account_name='应收账款',category='asset',credit=100)]),
        dict(key='SALE',kind='internal_sales',basis='内部销售未向集团外售出，售价100成本70',evidence_refs=['pair-1','inventory-count'],lines=[dict(entity_id='P',account_name='主营业务收入',category='profit',debit=100),dict(entity_id='P',account_name='主营业务成本',category='profit',credit=70),dict(entity_id='S',account_name='存货',category='asset',credit=30)])]
    result=consolidate(ConsolidationIn(**data))
    assert not result['errors'] and any('递延所得税' in x for x in result['pending'])
    assert Decimal(result['checks']['合并试算借贷差额'])==0
    assert Decimal(next(x for x in result['rows'] if x['account_name']=='主营业务收入')['closing'])==0


def test_template_is_explicitly_synthetic_and_valid_and_balanced():
    from app.consolidated_reports import consolidation_template
    template=consolidation_template()
    assert template['synthetic'] and template['fields']['closing'] and template['response_fields']['worksheet_ready']
    assert consolidate(ConsolidationIn(**template['example']))['worksheet_ready']


def test_internal_receivable_cannot_be_eliminated_beyond_source_balance():
    data=sample()
    for entity in data['entities']:
        if entity['entity_id']=='P':
            entity['balances'] += [dict(account_name='应收账款',category='asset',closing=100,source_ref='same-pair'),dict(account_name='其他应付款',category='liability',closing=-100,source_ref='funding')]
        else:
            entity['balances'] += [dict(account_name='应付账款',category='liability',closing=-100,source_ref='same-pair'),dict(account_name='存货',category='asset',closing=100,source_ref='sale')]
    data['eliminations'].append(dict(key='TOO-MUCH',kind='internal_balance',basis='错误超额抵销',evidence_refs=['same-pair'],lines=[dict(entity_id='S',account_name='应付账款',category='liability',debit=150),dict(entity_id='P',account_name='应收账款',category='asset',credit=150)]))
    result=consolidate(ConsolidationIn(**data))
    assert 'TOO-MUCH' not in result['applied_eliminations'] and any('超出来源余额' in e for e in result['errors'])


def test_consolidation_excel_treats_user_sources_as_text():
    data=consolidate(ConsolidationIn(**sample()));data['pending']=['=HYPERLINK("https://example.invalid")']
    book=load_workbook(BytesIO(consolidation_workbook(data)))
    cell=next(c for row in book['适用范围与例外'] for c in row if c.value==data['pending'][0])
    assert cell.data_type=='s'


def test_multiple_lines_in_same_elimination_cannot_cumulatively_exceed_balance():
    data=sample()
    data['entities'][0]['balances'] += [dict(account_name='应收账款',category='asset',closing=100,source_ref='pair'),dict(account_name='其他应付款',category='liability',closing=-100,source_ref='fund')]
    data['entities'][1]['balances'] += [dict(account_name='存货',category='asset',closing=100,source_ref='pair'),dict(account_name='应付账款',category='liability',closing=-100,source_ref='pair')]
    lines=[dict(entity_id='P',account_name='应收账款',category='asset',credit=60),dict(entity_id='S',account_name='应付账款',category='liability',debit=60)]
    data['eliminations'].append(dict(key='REPEATED',kind='internal_balance',basis='故意重复明细',evidence_refs=['pair'],lines=lines+lines))
    result=consolidate(ConsolidationIn(**data))
    assert 'REPEATED' not in result['applied_eliminations'] and result['errors']


def test_post_closing_zero_profit_is_unknown_without_independent_profit_source():
    data=sample();sub=data['entities'][1];sub['profit_movement_excludes_closing']=False
    result=consolidate(ConsolidationIn(**data))
    assert result['minority'][0]['minority_profit'] is None and not result['worksheet_ready']
    sub['current_net_profit']='100';sub['net_profit_source']='利润表已剔除结转并核验'
    result=consolidate(ConsolidationIn(**data))
    assert Decimal(result['minority'][0]['minority_profit'])==20
    sub['profit_movement_excludes_closing']=True
    assert any('净利润来源' in item for item in consolidate(ConsolidationIn(**data))['errors'])
