from copy import deepcopy
from pathlib import Path
from datetime import date
from decimal import Decimal,localcontext
from io import BytesIO
import json,zipfile
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook,load_workbook
from pydantic import ValidationError
from app.regulatory_details import (DetailsIn,RiskLine,template,examples,workspace_preview,workspace_validate,details_workbook,TABLES,coordinates,formulas,blank_inputs,evaluate_formula,router,_read,get_db)
from app.report_workspace import ReportingWorkspace,_calculate
from tests.test_regulatory_workpapers import db


def raw(mode='official_grid'):
    out=template()['blank'];out.update(year=2026,as_of='2026-12-31',scope='company',scope_complete=True,scope_source_ref='SYN同法人同报告期完整明细',current_rules_source_ref='SYN已核2025过渡及个别要求')
    if mode!='official_grid':out.update(mode=mode,table_ids=[],cells=[])
    return out

def filled(tid):
    out=raw();out['table_ids']=[tid];out['scope']=TABLES[tid]['scope'];out['cells']=blank_inputs([tid])
    for c in out['cells']:
        c.update(complete=True,source_ref='SYN逐项核实无业务亦明确为零')
        if coordinates(tid)[c['cell']]['kind']=='text':c['text_value']='合成已核实描述'
        else:c['value']='0'
    return out

def set_cell(data,cell,value):next(c for c in data['cells'] if c['cell']==cell)['value']=None if value is None else str(value)

@pytest.mark.parametrize('e',examples(2026),ids=lambda e:e['title'])
def test_hand_examples(e):
    value=workspace_preview(None,e['input']);assert value['details_ready'],value
    assert not value['filing_ready'] and not value['whole_report_ready']
    assert workspace_preview(None,workspace_validate(e['input']))==value

def test_official_catalog_count_hash_and_unknown_blank():
    info=template();assert len(info['catalog'])==62
    assert sum(t['rows'] for t in info['catalog'])==1263
    assert all(t['source_sha256'] for t in info['catalog'])
    factors={r['key']:r for r in info['factor_catalog']};assert factors['deposit']['s05_line']=='1.4.2'
    assert len(factors['deposit']['source_sha256'])==64
    result=workspace_preview(None,info['blank']);assert not result['details_ready'] and result['pending']
    assert all(c['value'] is None and not c['complete'] for c in info['blank']['cells'])

def test_lt01_independent_lookthrough_and_missing_parent_check():
    tid=next(k for k,t in TABLES.items() if t['sheet'].startswith('LT01'));data=filled(tid)
    set_cell(data,'D7',2);set_cell(data,'F7',3);set_cell(data,'G7',5);set_cell(data,'F6',3)
    result=workspace_preview(None,data)
    assert result['details_ready'],result['errors']
    assert Decimal(result['values'][tid]['H7'])==10 and Decimal(result['values'][tid]['H54'])==10
    set_cell(data,'F6',0);result=workspace_preview(None,data)
    assert not result['details_ready'] and any('直接下级' in e for e in result['errors'])
    set_cell(data,'D7',None);result=workspace_preview(None,data)
    assert result['values'][tid]['H7'] is None


def test_subtotal_skips_nested_subtotal_and_propagates_missing():
    tid=next(k for k,t in TABLES.items() if t['sheet'].startswith('AC01'));data=filled(tid)
    set_cell(data,'D6',10);set_cell(data,'D12',20)
    result=workspace_preview(None,data);assert result['details_ready'],result['pending']
    assert Decimal(result['values'][tid]['D5'])==10
    assert Decimal(result['values'][tid]['D29'])==30 # 不能把分项及其汇总重复相加
    set_cell(data,'D6',None);result=workspace_preview(None,data);assert result['values'][tid]['D29'] is None


def risk_line(**updates):
    item=dict(ident='SYN',risk='credit',factor_mode='catalog',asset_category='deposit',bank_type='joint_stock',bank_capital_ratio='.12',exposure='1000',characteristic_sum='0',characteristic_source_ref='SYN全部当期特征已核实',default_rule_applicability_confirmed=True,source_ref='SYN存款对账单和银行类型',complete=True)
    item.update(updates);return item

def risk_case(item,total='30'):
    data=raw('risk_rollup');data.update(risks=[item],expected_risk_totals={item['risk']:total},risk_totals_source_ref='SYN同主体同期独立主表资本',risk_totals_as_of='2026-12-31',risk_totals_scope='company');return data

@pytest.mark.parametrize('cap,expected',[('.12','30'),('.1199','50')])
def test_deposit_default_factor_boundary_from_rendered_rule_page9(cap,expected):
    data=risk_case(risk_line(bank_capital_ratio=cap),expected);result=workspace_preview(None,data)
    assert result['details_ready'],result['pending'];assert Decimal(result['values']['credit'])==Decimal(expected)
    assert result['sheets'][0]['rows'][0]['factor_match']['base_factor'] in {'.03','0.03','.05','0.05'}

@pytest.mark.parametrize('category,expected',[('premium_motor','103'),('reserve_motor','123'),('premium_short_accident','122'),('reserve_nonfin_credit','605')])
def test_nonlife_default_premium_reserve_factors(category,expected):
    data=risk_case(risk_line(asset_category=category,risk='insurance'),expected)
    result=workspace_preview(None,data);assert result['details_ready'],result['pending']
    assert Decimal(result['values']['insurance'])==Decimal(expected)


def test_duration_credit_spread_and_explicit_characteristics():
    data=risk_case(risk_line(asset_category='credit_spread',rating='AAA',modified_duration='5'),'75')
    result=workspace_preview(None,data);assert result['details_ready'];assert Decimal(result['values']['credit'])==75
    data['risks'][0]['characteristic_sum']=None;result=workspace_preview(None,data)
    assert not result['details_ready'] and result['values']['credit'] is None
    data['risks'][0]['characteristic_sum']='0';data['risks'][0]['factor']='.2'
    assert workspace_preview(None,data)['errors']


def test_wrong_risk_factor_unknown_calibration_date_and_total_fail():
    data=risk_case(risk_line());data['risks'][0]['factor_effective_from']='2027-01-01'
    assert not workspace_preview(None,data)['details_ready']
    data=risk_case(risk_line(),'31');assert workspace_preview(None,data)['errors']
    data=risk_case(risk_line(risk='market'));assert workspace_preview(None,data)['errors']


def test_stress_independent_capital_deltas_and_linear_reverse():
    data=deepcopy(examples(2026)[1]['input']);result=workspace_preview(None,data)
    with localcontext() as context:
        context.prec=60
        assert Decimal(result['sheets'][0]['rows'][1]['current'])==Decimal(130)/Decimal(110)
    metrics={m['label']:Decimal(m['value']) for m in result['metrics']}
    assert metrics['核心比率触及底线的线性压力幅度']==30
    data['scenarios'][1]['actual_capital']='1';assert workspace_preview(None,data)['errors']
    data['reverse']['linear_valid_to']='20';assert not workspace_preview(None,data)['details_ready']


def test_group_raw_formula_ambiguity_and_no_guessing():
    data=filled('G01');result=workspace_preview(None,data)
    assert not result['details_ready'] and any('不存在行次10' in p for p in result['pending'])
    data=filled('G02');assert any('排号歧义' in p for p in workspace_preview(None,data)['pending'])


def test_group_mixed_explicit_formula_and_prudential_bridge():
    data=filled('G03');data.update(group_net_assets='100',group_prudential_adjustment='0',group_statement_source_ref='SYN集团同日合并财报及调整')
    for cell,value in [('D6',100),('D10',80),('D11',10),('D12',10),('D16',100),('E6',100),('E10',80),('E11',10),('E12',10),('E16',100)]:set_cell(data,cell,value)
    result=workspace_preview(None,data);assert result['details_ready'],result['pending']+result['errors']
    assert Decimal(result['values']['G03']['D5'])==100
    assert Decimal(result['values']['G03']['D30'])==90 # 核心90/最低100×100%
    data['group_net_assets']='99';assert workspace_preview(None,data)['errors']

@pytest.mark.parametrize('mutation',[
 lambda r:r.update(mode='risk_rollup'),
 lambda r:r.update(risks=[risk_line()]),
 lambda r:r.update(scenarios=examples(2026)[1]['input']['scenarios']),
 lambda r:r['cells'][0].update(value='NaN'),
 lambda r:r['cells'].append(deepcopy(r['cells'][0])),
])
def test_strict_modes_duplicate_nan(mutation):
    data=raw();mutation(data)
    with pytest.raises(ValidationError):workspace_validate(data)


def test_safe_formula_rejects_calls_external_and_zero():
    for expression in ["__import__('os').system('true')",'A1/0','[evil.xlsx]A1','A1**2']:
        assert evaluate_formula(expression,lambda ref:Decimal(1)) is None


def workbook_bytes(tid,changes=None):
    book=Workbook();ws=book.active;table=TABLES[tid];ws.title=table['sheet']
    for row in table['rows']:
        ws.cell(row['row'],1,row['line']);ws.cell(row['row'],2,row['item'])
        for cell in row['cells']:
            if cell['formula']:ws[cell['cell']]='='+cell['formula']
    for name,value in (changes or {}).items():ws[name]=value
    output=BytesIO();book.save(output);return output.getvalue()

@pytest.fixture()
def http():
    app=FastAPI();app.include_router(router);app.dependency_overrides[_read]=lambda:None
    with TestClient(app) as client:yield client


def test_import_official_leaf_date_is_not_assumed_from_year(http):
    tid=next(k for k,t in TABLES.items() if t['sheet'].startswith('LT01'))
    response=http.post('/api/reports/regulatory-details/import-excel',data=dict(year='2026',table_ids=json.dumps([tid])),files={'file':('actual.xlsx',workbook_bytes(tid,{'D7':12,'J3':'2025年12月31日'}),'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')})
    assert response.status_code==200,response.text
    result=response.json();assert result['payload']['as_of'] is None and not result['payload']['scope_complete']
    cell=next(c for c in result['payload']['cells'] if c['cell']=='D7')
    assert Decimal(cell['value'])==12 and not cell['complete'] and result['source_sha256'] in cell['source_ref']
    assert not workspace_preview(None,result['payload'])['details_ready']


def test_import_rejects_overwritten_formula_macro_and_unknown_shape(http):
    tid=next(k for k,t in TABLES.items() if t['sheet'].startswith('LT01'))
    for data in [workbook_bytes(tid,{'H7':'=SUM(D7,F7)'}),workbook_bytes(tid,{'D7':'=1+1'}),b'not xlsx']:
        response=http.post('/api/reports/regulatory-details/import-excel',data=dict(year=2026,table_ids=json.dumps([tid])),files={'file':('input.xlsx',data)})
        assert response.status_code==422,response.text
    raw_data=workbook_bytes(tid);output=BytesIO()
    with zipfile.ZipFile(BytesIO(raw_data)) as original,zipfile.ZipFile(output,'w') as new:
        for info in original.infolist():new.writestr(info.filename,original.read(info.filename))
        new.writestr('xl/vbaProject.bin',b'not run')
    assert http.post('/api/reports/regulatory-details/import-excel',data=dict(year=2026,table_ids=json.dumps([tid])),files={'file':('input.xlsx',output.getvalue())}).status_code==422


def test_real_http_export_and_no_nonfinancial_application(db):
    session,company=db;company.industry='保险';session.commit()
    app=FastAPI();app.include_router(router);app.dependency_overrides[_read]=lambda:None;app.dependency_overrides[get_db]=lambda:session
    with TestClient(app) as client:
        data=deepcopy(examples(2026)[0]['input']);data['risks'][0]['source_ref']='=UNTRUSTED(1)'
        response=client.post('/api/reports/regulatory-details/preview',json=data);assert response.status_code==200,response.text
        assert response.json()['details_ready']
        exported=client.post('/api/reports/regulatory-details/export-excel',json=data)
        assert exported.status_code==200
        book=load_workbook(BytesIO(exported.content));assert all(c.data_type!='f' for s in book for row in s for c in row)
        company.industry='科技';session.commit()
        assert client.post('/api/reports/regulatory-details/preview',json=data).status_code==409


def annual():
    data=deepcopy(examples(2026)[1]['input']);original=data['scenarios'];data.update(stress_frequency='annual',required_stress_keys=['risk1','risk2'],scenarios=[])
    for y in (2027,2028,2029):
        for name,case in zip(['base','risk1','risk2'],original):
            item=deepcopy(case);item.update(key=name+'/'+str(y),forecast_date=str(y)+'-12-31');data['scenarios'].append(item)
    return data


def test_annual_three_years_and_reverse_requirement():
    data=annual();result=workspace_preview(None,data)
    assert result['details_ready'],result['pending']
    assert len(result['sheets'][0]['rows'])==9 and result['warnings']
    data['reverse']=None
    assert any('100%—150%' in p for p in workspace_preview(None,data)['pending'])
    data=annual();data['scenarios']=data['scenarios'][:-1]
    assert not workspace_preview(None,data)['details_ready']


def test_quarter_date_and_cross_period_main_bridge():
    data=deepcopy(examples(2026)[1]['input']);data['as_of']='2026-12-30'
    assert not workspace_preview(None,data)['details_ready']
    data=risk_case(risk_line());data['risk_totals_as_of']='2025-12-31'
    assert not workspace_preview(None,data)['details_ready']
    data=risk_case(risk_line());data['risk_totals_scope']='group'
    assert not workspace_preview(None,data)['details_ready']


def test_safe_input_template_real_import_has_no_external_links_and_no_zero(http):
    tid=next(k for k,t in TABLES.items() if t['sheet'].startswith('LT01'))
    exported=http.get('/api/reports/regulatory-details/template-excel',params={'table_ids':json.dumps([tid])})
    assert exported.status_code==200
    with zipfile.ZipFile(BytesIO(exported.content)) as archive:assert not any('externalLinks' in n for n in archive.namelist())
    response=http.post('/api/reports/regulatory-details/import-excel',data=dict(year=2026,table_ids=json.dumps([tid])),files={'file':('safe.xlsx',exported.content)})
    assert response.status_code==200,response.text
    assert response.json()['payload']['as_of'] is None
    assert all(c['value'] is None for c in response.json()['payload']['cells'])


def test_import_rejects_external_link_and_multi_company_names(http):
    ids=[next(k for k,t in TABLES.items() if t['sheet'].startswith('AC01')),next(k for k,t in TABLES.items() if t['sheet'].startswith('LT01'))]
    from app.regulatory_details import template_workbook
    data=template_workbook(ids);book=load_workbook(BytesIO(data));book.worksheets[0]['J3']='公司名称：合成甲';book.worksheets[1]['J3']='公司名称：合成乙'
    output=BytesIO();book.save(output)
    result=http.post('/api/reports/regulatory-details/import-excel',data=dict(year=2026,table_ids=json.dumps(ids)),files={'file':('conflict.xlsx',output.getvalue())})
    assert result.status_code==422 and '不同公司' in result.text
    out=BytesIO()
    with zipfile.ZipFile(BytesIO(data)) as source,zipfile.ZipFile(out,'w') as target:
        for item in source.infolist():target.writestr(item.filename,source.read(item.filename))
        target.writestr('xl/externalLinks/externalLink1.xml','untrusted')
    passive=http.post('/api/reports/regulatory-details/import-excel',data=dict(year=2026,table_ids=json.dumps(ids)),files={'file':('linked.xlsx',out.getvalue())})
    assert passive.status_code==200 and passive.json()['ignored_external_links']==1


def test_real_source_workspace_bridge_staleness_revision_and_tenant(db):
    from tests.test_insurance_regulatory_forms import example as main_example
    session,company=db;company.industry='保险';session.commit()
    payload=main_example();normalized,result,version,fingerprint,ready=_calculate(session,'insurance_regulatory',payload,2026)
    assert ready,result['pending']+result['errors']
    source=ReportingWorkspace(tenant_id=1,title='SYN原始保险主表',kind='insurance_regulatory',year=2026,payload=normalized,fingerprint=fingerprint,engine_version=version,created_by='SYN',synthetic=False)
    session.add(source);session.commit()
    from app.regulatory_details import source_options
    available=source_options(session,2026);assert available[0]['line_labels']['1.3.1'] and available[0]['ready']
    data=raw('risk_rollup');data['insurance_source']=dict(workspace_id=source.id,revision=1,fingerprint=fingerprint,lines={'market':['1.3.1']})
    data['risks']=[dict(ident='SYN全部利率风险资本',s05_line='1.3.1',factor_mode='verified_custom',risk='market',exposure='2000000000',factor='.1',factor_effective_from='2026-01-01',factor_source_ref='SYN经核定资本模型因子',source_ref='SYN明确同法人同报告期完整明细',complete=True)]
    outcome=workspace_preview(session,data);assert outcome['details_ready'],outcome['pending']
    assert Decimal(outcome['values']['market'])==200000000
    data['risks'][0]['s05_line']='1.3.2';assert not workspace_preview(session,data)['details_ready'];data['risks'][0]['s05_line']='1.3.1'
    assert outcome['source_summary']['status']=='draft' # 可准备底稿，不伪装主管签收
    source.synthetic=True;session.commit();assert not workspace_preview(session,data)['details_ready']
    source.synthetic=False;source.revision=2;session.commit();assert not workspace_preview(session,data)['details_ready']
    source.revision=1;source.tenant_id=2;session.commit();assert not workspace_preview(session,data)['details_ready']
    source.tenant_id=1;source.needs_revalidation=True;session.commit();assert not workspace_preview(session,data)['details_ready']
    source.needs_revalidation=False;session.commit();data['as_of']='2026-09-30';assert not workspace_preview(session,data)['details_ready']


def test_manual_gross_totals_cannot_override_linked_source():
    data=risk_case(risk_line());data['insurance_source']=dict(workspace_id=1,revision=1,fingerprint='a'*64,lines={'credit':['1.4.2']})
    with pytest.raises(ValidationError):workspace_validate(data)
    data=raw('risk_rollup');data['insurance_source']=dict(workspace_id=1,revision=1,fingerprint='a'*64,lines={'insurance':['1.2']})
    with pytest.raises(ValidationError):workspace_validate(data)


def test_passive_external_link_metadata_is_not_fetched(http,monkeypatch):
    import socket
    def forbidden(*args,**kwargs):raise AssertionError('导入不得访问网络')
    monkeypatch.setattr(socket,'create_connection',forbidden)
    tid=next(k for k,t in TABLES.items() if t['sheet'].startswith('LT01'))
    original=workbook_bytes(tid);out=BytesIO()
    with zipfile.ZipFile(BytesIO(original)) as source,zipfile.ZipFile(out,'w') as target:
        for item in source.infolist():target.writestr(item.filename,source.read(item.filename))
        target.writestr('xl/externalLinks/externalLink1.xml','<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><externalBook/></externalLink>')
    response=http.post('/api/reports/regulatory-details/import-excel',data=dict(year=2026,table_ids=json.dumps([tid])),files={'file':('passive.xlsx',out.getvalue())})
    assert response.status_code==200 and response.json()['ignored_external_links']==1
    assert all(not c['complete'] for c in response.json()['payload']['cells'])


def test_import_empty_named_sheet_is_not_official_shape(http):
    tid=next(k for k,t in TABLES.items() if t['sheet'].startswith('LT01'))
    book=Workbook();book.active.title=TABLES[tid]['sheet'];book.active['D7']=999
    output=BytesIO();book.save(output)
    response=http.post('/api/reports/regulatory-details/import-excel',data=dict(year=2026,table_ids=json.dumps([tid])),files={'file':('blank.xlsx',output.getvalue())})
    assert response.status_code==422 and ('行次' in response.text or '项目名称' in response.text)
