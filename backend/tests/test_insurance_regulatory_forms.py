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
from app.database import get_db
from app.insurance_regulatory_forms import (InsuranceRegulatoryIn,InsuranceCell,build_insurance,template,workspace_validate,workspace_preview,insurance_workbook,CATALOG,_safe_formula,router)
from tests.test_regulatory_workpapers import db


def example():
    raw=template()['blank'];raw.update(organization_type='company',organization_source_ref='SYN-保险法人',insurance_type='property',company_type_source_ref='SYN-财产险法人许可',scope='company',scope_source_ref='SYN-保险法人监管报告',latest_rules_reviewed=True,latest_rules_source_ref='SYN-2023优化及2026适用安排已核验')
    for name in ('current','previous'):
        p=raw[name];p.update(ledger_scope_confirmed=True,source_ref='SYN-完整合成总账与监管范围',risk_rating='A',rating_as_of=p['as_of'],rating_source_ref='SYN-本季度监管评级')
        for c in p['cells']:c.update(value='0',source_ref='SYN-逐项合成明细，无业务金额已核实',complete=True)
        cells={(c['table'],c['line'],c['column']):c for c in p['cells']}
        for key,value in [(('S03','1.2','book'),'2500000000'),(('S04','2.4','value'),'1500000000'),(('S05','1.3.1','value'),'200000000'),(('S05','2','value'),'10000000'),(('S05','3.4','value'),'5000000')]:cells[key]['value']=value
    return raw


def cell(result,table,line):return next(r for s in result['sheets'] if s['code']==table for r in s['rows'] if r['line']==line)


def test_five_official_main_tables_161_rows_cross_formula_and_2023_scope(db):
    s,c=db;c.industry='保险';s.commit();before=s.query(type(c)).count()
    result=workspace_preview(s,example());assert result['insurance_ready'],result['pending']+result['errors']
    assert sum(len(t['rows']) for t in result['sheets'])==161
    assert len(CATALOG['tables'])==67 and sum(t['supported'] for t in CATALOG['tables'])==5
    assert Decimal(cell(result,'S03','10')['current'])==Decimal('2500000000')
    assert Decimal(cell(result,'S04','8')['current'])==Decimal('1500000000')
    assert Decimal(cell(result,'S02','5')['current'])==Decimal('1000000000')
    assert Decimal(result['raw_quantified_capital']['current'])==Decimal('200000000')
    assert Decimal(cell(result,'S05','1')['current'])==Decimal('180000000')
    assert Decimal(cell(result,'S05','4')['current'])==Decimal('195000000') # 量化200m*.9+控制10m+附加5m，不是215m*.9
    assert abs(Decimal(cell(result,'S01','8')['current'])-Decimal('1000')/195)<Decimal('1e-24')
    assert Decimal(cell(result,'S01','5')['current'])==Decimal('805000000') # 官方原式保留
    assert not result['filing_ready'] and result['source_hash'] and s.query(type(c)).count()==before


def test_unknown_leaf_cannot_be_swallowed_as_sum_zero(db):
    s,c=db;c.industry='保险';s.commit();raw=example();raw['current']['cells'][0]['value']=None
    result=workspace_preview(s,raw);assert not result['insurance_ready'] and result['pending']
    assert cell(result,'S02','1')['current'] is None
    blank=template()['blank'];assert workspace_validate(blank)['current']['cells'][0]['value'] is None
    result=workspace_preview(s,blank);assert not result['insurance_ready'] and cell(result,'S01','8')['current'] is None


def test_ledger_and_formula_cells_cannot_be_overridden(db):
    s,c=db;c.industry='保险';s.commit();raw=example()
    raw['current']['cells'].append(dict(table='S02',line='1.1',value='99',source_ref='SYN-故意错误账内覆盖',complete=True))
    result=workspace_preview(s,raw);assert any('未覆盖计算值' in x for x in result['errors'])
    assert Decimal(cell(result,'S02','1.1')['current'])==1000000000
    raw=example();raw['current']['cells'].append(dict(table='S05',line='4',value='0',source_ref='SYN-错误汇总',complete=True))
    result=workspace_preview(s,raw);assert not result['insurance_ready'] and result['errors']


def test_signed_deductions_and_asset_capital_crosscheck(db):
    s,c=db;c.industry='保险';s.commit();raw=example()
    cs={(x['table'],x['line'],x['column']):x for x in raw['current']['cells']};cs['S02','1.2.1','value']['value']='100'
    result=workspace_preview(s,raw);assert any('扣减项' in x for x in result['errors'])
    cs['S02','1.2.1','value']['value']='-100';cs['S03','1.2','adjustment']['value']='100'
    result=workspace_preview(s,raw);assert any('不能正数增加' in x for x in result['errors'])


def test_company_group_quarter_and_regulatory_rating_guards(db):
    s,c=db;c.industry='保险';s.commit();raw=example();raw['scope']='group';raw['previous']['as_of']='2025-12-31';raw['current']['risk_rating']='C'
    r=workspace_preview(s,raw);assert not r['insurance_ready']
    assert any('集团附件10' in x for x in r['pending']) and any('相邻季度' in x for x in r['pending'])
    assert any('评级低于B' in x for x in r['errors'])


def test_source_catalog_hash_and_excel_as_text(db):
    s,c=db;c.industry='保险';s.commit();r=workspace_preview(s,example());r['pending'].append('=HYPERLINK("invalid")')
    wb=load_workbook(BytesIO(insurance_workbook(r)));assert len(wb.sheetnames)==8
    ws=wb['S01-偿付能力状况表'];assert ws['A2'].value=='1'
    assert any(x.value=='=HYPERLINK("invalid")' and x.data_type=='s' for row in wb['缺证及差异'] for x in row)
    assert CATALOG['company_sha256']=='0' or len(CATALOG['company_sha256'])==64


def test_safe_formula_never_executes_untrusted_calls_and_propagates_none():
    assert _safe_formula('__import__("os").system("true")','S02',lambda *x:Decimal(3)) is None
    assert _safe_formula('SUM(C1:C3)','S02',lambda t,r:None if r=='C2' else Decimal(3)) is None
    assert _safe_formula('MIN(C1:C2)','S02',lambda t,r:Decimal(3) if r=='C1' else Decimal(4))==3
    assert _safe_formula('IF(C12=0,"",C7/C12)','S01',lambda t,r:ZERO if r=='C12' else Decimal(5)) is None


def test_bad_inputs_or_duplicate_cell_and_units_rejected():
    with pytest.raises(ValidationError):InsuranceCell(table='S03',line='1.2',column='value')
    with pytest.raises(ValidationError):InsuranceCell(table='S01',line='999')
    raw=example();raw['current']['cells'].append(raw['current']['cells'][0])
    with pytest.raises(ValidationError):workspace_validate(raw)
    with pytest.raises(ValidationError):workspace_validate(dict(example(),unit='万元'))
    with pytest.raises(ValidationError):InsuranceCell(table='S02',line='1.2.1',value='NaN')


def test_real_http_main_forms_and_no_cross_sector(db):
    s,c=db;c.industry='保险';s.commit();app=FastAPI()
    @app.middleware('http')
    async def auth(request,call_next):request.state.user=SimpleNamespace(is_super_admin=True,_is_tenant_admin=True);return await call_next(request)
    app.include_router(router);app.dependency_overrides[get_db]=lambda:s;client=TestClient(app)
    t=client.get('/api/reports/insurance-regulatory/template?year=2026');assert t.status_code==200
    r=client.post('/api/reports/insurance-regulatory/preview',json=example());assert r.status_code==200 and r.json()['insurance_ready']
    r=client.post('/api/reports/insurance-regulatory/export-excel',json=example());assert r.status_code==200 and r.content.startswith(b'PK')
    c.industry='银行';s.commit();assert client.post('/api/reports/insurance-regulatory/preview',json=example()).status_code==409


ZERO=Decimal(0)


def test_official_matrix_auto_diversification_and_2023_factor_only_quantified(db):
    s,c=db;c.industry='保险';s.commit();raw=example()
    for p in [raw['current'],raw['previous']]:
        cells={(x['table'],x['line'],x['column']):x for x in p['cells']}
        cells['S05','1.2.1','value']['value']='100000000'
        cells['S05','1.3.1','value']['value']='200000000'
        cells['S05','1.4.2','value']['value']='300000000'
    r=workspace_preview(s,raw);assert r['insurance_ready'],r['pending']+r['errors']
    # 第16条矩阵独立手算：100²+200²+300²+2*.1*100*200+2*.15*100*300+2*.27*200*300=185400（百万平方）
    expected=Decimal('185400').sqrt()*Decimal(1000000)
    assert abs(Decimal(r['raw_quantified_capital']['current'])-expected)<Decimal('.000001')
    assert abs(Decimal(cell(r,'S05','4')['current'])-(expected*Decimal('.9')+15000000))<Decimal('.000001')
    raw['current']['cells'].append(dict(table='S05',line='1.5',value='599000000',complete=True,source_ref='SYN-错误多填分散抵扣'))
    r=workspace_preview(s,raw);assert any('未覆盖计算值' in e for e in r['errors'])


def test_capital_limits_and_isolated_example(db):
    s,c=db;c.industry='保险';s.commit();t=template();ex=t['examples'][0]
    assert ex['synthetic'] and t['blank']['current']['cells'] and all(x['value'] is None and not x['complete'] for x in t['blank']['current']['cells'])
    assert workspace_preview(s,ex['input'])['insurance_ready']
    raw=example();cells={(x['table'],x['line'],x['column']):x for x in raw['current']['cells']}
    cells['S02','1.2.6','value']['value']='900000000'
    r=workspace_preview(s,raw);assert any('保单未来盈余超过40' in e for e in r['errors'])


@pytest.mark.parametrize('assets,allowed,forbidden',[
    ('10000000000',('0.90','0.95'),'1.00'),
    ('200000000000',('0.95','1.00'),'0.90'),
])
def test_size_boundary_only_allows_adjacent_verified_factors(db,monkeypatch,assets,allowed,forbidden):
    from app import insurance_regulatory_forms as module
    s,c=db;c.industry='保险';s.commit()
    monkeypatch.setattr(module,'_ledger',lambda db,day:dict(assets=Decimal(assets),liabilities=Decimal(0),net_assets=Decimal(assets),sources=[],difference=Decimal(0)))
    p=InsuranceRegulatoryIn.model_validate(example()).current
    pending=[];errors=[]
    engine=module._Engine(s,p,'property','本期',pending,errors)
    assert engine.factor is None and any('规模分界' in v for v in pending)
    p.size_factor_source_ref='SYN-规模边界监管口径核定'
    for chosen in allowed:
        p.size_factor_override=chosen;pending=[];errors=[]
        engine=module._Engine(s,p,'property','本期',pending,errors)
        assert engine.factor==Decimal(chosen) and not errors
    p.size_factor_override=forbidden;pending=[];errors=[]
    engine=module._Engine(s,p,'property','本期',pending,errors)
    assert engine.factor is None and any('相邻区间' in v for v in errors)
