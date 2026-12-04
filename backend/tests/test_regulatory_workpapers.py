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
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import models
from app.database import Base,get_db
from app.tenant import set_current_tenant,get_current_tenant
from app.regulatory_workpapers import (RegulatoryIn,RegulatoryPeriod,RankedGroup,Fact,build_regulatory,
    template,catalog,regulatory_workbook,workspace_validate,workspace_preview,router,BANK_KEYS,SECURITIES_KEYS,RANKS)


SCALE=Decimal(1000000)

@pytest.fixture()
def db():
    e=create_engine('sqlite://',poolclass=StaticPool,connect_args={'check_same_thread':False});Base.metadata.create_all(e)
    old=get_current_tenant();set_current_tenant(1)
    with Session(e) as s:
        company=models.CompanyInfo(tenant_id=1,name='合成证券',accounting_standard='企业会计准则',industry='证券')
        s.add(company);a=models.Account(tenant_id=1,code='A',name='银行存款',category='asset',direction='debit')
        l=models.Account(tenant_id=1,code='L',name='借款',category='liability',direction='credit')
        eq=models.Account(tenant_id=1,code='E',name='股本',category='equity',direction='credit')
        s.add_all([a,l,eq]);s.flush()
        v=models.Voucher(tenant_id=1,voucher_no='SYN-OPEN',voucher_date=date(2025,1,1),status='posted',total_debit=2500*SCALE,total_credit=2500*SCALE)
        s.add(v);s.flush()
        s.add_all([models.VoucherEntry(tenant_id=1,voucher_id=v.id,line_no=1,account_id=a.id,debit=2500*SCALE),models.VoucherEntry(tenant_id=1,voucher_id=v.id,line_no=2,account_id=l.id,credit=1500*SCALE),models.VoucherEntry(tenant_id=1,voucher_id=v.id,line_no=3,account_id=eq.id,credit=1000*SCALE)])
        s.commit();yield s,company
    set_current_tenant(old);e.dispose()


def facts(values):return [dict(key=k,value=str(Decimal(v) if k.endswith('_pct') else Decimal(v)*SCALE),complete=True,source_ref='SYN-独立计算底稿-'+k) for k,v in values.items()]


def example(sector='securities'):
    raw=template(2026,sector=sector)['blank']
    raw.update(scope='parent' if sector=='securities' else 'solo',scope_source_ref='SYN-法人及监管主体核对',special_rules_reviewed=True,special_rules_source_ref='SYN-个别要求及适用年度核对')
    values={}
    if sector=='securities':
        raw.update(securities_businesses=['brokerage'],securities_businesses_source_ref='SYN-经纪业务许可证')
        values={k:0 for k in SECURITIES_KEYS};values.update(asset_risk_deduction=100,contingent_deduction=50,subordinated_eligible=200,client_assets=500,client_liabilities=500,off_balance_assets=100,risk_capital=500,hqla=1200,outflow30=1000,available_stable=1300,required_stable=1000,equity_position=500,nonequity_position=2000,margin_financing=500)
        raw['ranked_groups']=[dict(key=k,items=[],complete=True,source_ref='SYN-全量清单核实未发生及排除条件') for k in RANKS]
    elif sector=='bank':
        values={k:0 for k in BANK_KEYS};values.update(cet1=900,tier1=1000,total_capital=1200,cet1_adjustment=-100,additional_tier1=100,tier2=200,rwa=10000,leverage_exposure=20000)
        raw.update(bank_class='first',bank_class_source_ref='SYN-银行分档及计量方法')
    else:values=dict(asset_adjustment=-100,liability_adjustment=100,core_capital=600,minimum_capital=500)
    for name,day in [('current','2026-12-31'),('previous','2025-12-31')]:
        raw[name].update(as_of=day,facts=facts(values),source_ref='SYN-完整账簿与监管范围核验',ledger_scope_confirmed=True)
        if sector=='insurance':raw[name].update(risk_rating='B',rating_as_of=day,rating_source_ref='SYN-本期监管评级通知')
    return raw


def row(result,n):return next(r for r in result['rows'] if r['row']==n)


def test_securities_full52_rows_hand_answers_and_actual_ledger(db):
    s,c=db;before=s.query(models.Voucher).count();result=build_regulatory(s,RegulatoryIn(**example()))
    assert result['regulatory_ready'],result['pending']
    assert len(result['rows'])==52 and {r['row'] for r in result['rows']}==set(range(1,53))
    assert Decimal(row(result,1)['current'])==850*SCALE # 1000-100-50
    assert Decimal(row(result,2)['current'])==200*SCALE and Decimal(row(result,3)['current'])==1050*SCALE
    assert Decimal(row(result,6)['current'])==2100*SCALE # 2500-500+100
    assert Decimal(row(result,7)['current'])==210
    assert abs(Decimal(row(result,8)['current'])-Decimal('42.8571428571428571428571428571'))<Decimal('1e-24') # 加回50或有负债扣减
    assert Decimal(row(result,11)['current'])==105
    assert Decimal(row(result,12)['current'])==105 # 负债剔除客户资金
    assert not result['filing_ready'] and s.query(models.Voucher).count()==before
    assert result['ledger_sources']['current'][0]['voucher_no']=='SYN-OPEN'


def test_rank_selects_current_top_five_keeps_same_opening_identity(db):
    s,c=db;raw=example();group=raw['ranked_groups'][1]
    # 期末A前五，期初A不是前五；不能用期初独立排名替换标识。
    group['items']=[dict(ident=f'SYN-{i}',amount=str(10-i),denominator='1000',opening_amount=str(i+1),opening_denominator='1000',source_ref='SYN-持仓全量穿透清单') for i in range(7)]
    result=build_regulatory(s,RegulatoryIn(**raw));assert result['regulatory_ready'],result['pending']
    assert row(result,23)['item']=='SYN-0'
    assert Decimal(row(result,23)['current'])==1 and Decimal(row(result,23)['previous'])==Decimal('.1')
    assert row(result,27)['item']=='SYN-4'
    assert row(result,22)['current'] is None # 原文分类标题不伪造合计


def test_rank_invalid_or_incomplete_cannot_claim_ready(db):
    s,c=db;raw=example();g=raw['ranked_groups'][0]
    g.update(complete=True,items=[dict(ident='SYN-A',amount=str(400*SCALE),opening_amount=str(200*SCALE),source_ref='SYN-客户/证券全量证据')])
    result=build_regulatory(s,RegulatoryIn(**raw));assert not result['regulatory_ready'] and result['failures']
    assert any('超监管比例' in x for x in result['failures'])
    raw['ranked_groups'][1]['items']=[dict(ident='SYN-缺分母',amount='2',source_ref='SYN-未完明细')]
    result=build_regulatory(s,RegulatoryIn(**raw));assert any('缺完整期初期末' in x for x in result['pending'])
    with pytest.raises(ValidationError):RankedGroup(key='equity_cost',items=[dict(ident='A'),dict(ident='A')])


def test_securities_supplementary_cap_and_warning_not_silent_fail(db):
    s,c=db;raw=example()
    for period in ('current','previous'):
        fs={f['key']:f for f in raw[period]['facts']};fs['subordinated_eligible']['value']=str(5000*SCALE);fs['hqla']['value']=str(1100*SCALE)
    result=build_regulatory(s,RegulatoryIn(**raw));assert Decimal(row(result,2)['current'])==850*SCALE
    assert result['regulatory_ready'] and result['warnings']
    assert row(result,9)['status']['current']=='warning'


def test_bank_buffers_capital_layer_bridge_and_individual_requirements(db):
    s,c=db;c.industry='银行';s.commit();raw=example('bank');r=build_regulatory(s,RegulatoryIn(**raw))
    assert r['regulatory_ready'],r['pending']
    assert Decimal(row(r,'cet1')['current'])==9 and Decimal(row(r,'total_capital')['current'])==12
    assert Decimal(row(r,'leverage')['current'])==5
    fs={f['key']:f for f in raw['current']['facts']};fs['systemic_pct']['value']='3'
    r=build_regulatory(s,RegulatoryIn(**raw));assert r['failures'] and not r['regulatory_ready']
    fs['systemic_pct']['value']='0';fs['cet1']['value']=str(950*SCALE)
    r=build_regulatory(s,RegulatoryIn(**raw));assert any('桥接' in p for p in r['pending'])


def test_insurance_not_just_ratios_rating_and_prudential_bridge(db):
    s,c=db;c.industry='保险';s.commit();raw=example('insurance');r=build_regulatory(s,RegulatoryIn(**raw))
    assert r['regulatory_ready'],r['pending']
    assert Decimal(row(r,3)['current'])==800*SCALE # (2500-100)-(1500+100)
    assert Decimal(row(r,6)['current'])==120 and Decimal(row(r,7)['current'])==160
    raw['current']['risk_rating']='C'
    r=build_regulatory(s,RegulatoryIn(**raw));assert r['failures'] and not r['regulatory_ready']
    raw['current']['risk_rating']='B';raw['current']['rating_as_of']='2025-12-31'
    r=build_regulatory(s,RegulatoryIn(**raw));assert any('本报告期风险' in p for p in r['pending'])


def test_missing_zero_denominator_scope_and_version_do_not_pass(db):
    s,c=db;raw=example();fs={f['key']:f for f in raw['current']['facts']};fs['outflow30']['value']='0'
    raw['previous']['as_of']='2024-12-31';raw['scope']='approved_consolidated'
    r=build_regulatory(s,RegulatoryIn(**raw));assert not r['regulatory_ready']
    assert any('0/0' in p for p in r['pending']) and any('生效日' in p for p in r['pending']) and any('监管并表' in p for p in r['pending'])
    blank=template(2026,sector='securities')['blank'];r=workspace_preview(s,blank)
    assert not r['regulatory_ready'] and row(r,7)['current'] is None
    assert workspace_validate(blank)['sector']=='securities'


def test_bad_fields_nan_unknown_keys_and_cross_industry_rejected(db):
    raw=example()
    raw['current']['facts'].append(dict(key='rwa',value='1',complete=True,source_ref='SYN-行业不符'))
    with pytest.raises(ValidationError):workspace_validate(raw)
    with pytest.raises(ValidationError):Fact(key='hqla',value='NaN')
    with pytest.raises(ValidationError):workspace_validate(dict(example(),unit='万元'))
    with pytest.raises(ValidationError):RegulatoryPeriod(facts=[dict(key='a'),dict(key='a')])
    s,c=db;c.industry='银行';s.commit()
    with pytest.raises(HTTPException) as e:build_regulatory(s,RegulatoryIn(**example()))
    assert e.value.status_code==409


def test_draft_and_other_tenant_entries_excluded(db):
    s,c=db
    base=s.query(models.Voucher).first();entries=s.query(models.VoucherEntry).all()
    for tenant,status in [(2,'posted'),(1,'draft')]:
        v=models.Voucher(tenant_id=tenant,voucher_no=f'EXCLUDE-{tenant}',voucher_date=base.voucher_date,status=status,total_debit=999,total_credit=999);s.add(v);s.flush()
        for i,x in enumerate(entries[:2]):s.add(models.VoucherEntry(tenant_id=tenant,voucher_id=v.id,line_no=i+1,account_id=x.account_id,debit=999 if i==0 else 0,credit=999 if i else 0))
    s.commit();r=build_regulatory(s,RegulatoryIn(**example()));assert Decimal(row(r,4)['current'])==1000*SCALE
    assert len(r['ledger_sources']['current'])==3


def test_workbook_source_scope_and_formula_injection_safe(db):
    s,c=db;raw=example();raw['ranked_groups'][0]['items']=[dict(ident='=HYPERLINK("x")',amount='1',opening_amount='1',source_ref='SYN-安全测试')]
    r=workspace_preview(s,raw);wb=load_workbook(BytesIO(regulatory_workbook(r)))
    assert len(wb.sheetnames)==4
    found=[cell for ws in wb for cells in ws for cell in cells if isinstance(cell.value,str) and cell.value.startswith('=')]
    assert found and all(c.data_type=='s' for c in found)
    cats=catalog();assert next(x for x in cats if x['key']=='bank_g01')['supported'] is False
    assert next(x for x in cats if x['key']=='securities_annex6')['pages']=='20—22'


def test_real_http_preview_export_and_schema(db):
    s,c=db;app=FastAPI()
    @app.middleware('http')
    async def auth(request,call_next):request.state.user=SimpleNamespace(is_super_admin=True,_is_tenant_admin=True);return await call_next(request)
    app.include_router(router);app.dependency_overrides[get_db]=lambda:s
    client=TestClient(app)
    assert client.get('/api/reports/regulatory/template?year=2026').status_code==200
    r=client.post('/api/reports/regulatory/preview',json=example());assert r.status_code==200 and r.json()['regulatory_ready']
    r=client.post('/api/reports/regulatory/export-excel',json=example());assert r.status_code==200 and r.content.startswith(b'PK')


def test_securities_license_absolute_minimum_and_missing_buffer_status(db):
    s,c=db;raw=example();raw['securities_businesses']=[]
    r=workspace_preview(s,raw);assert any('第16条最低净资本' in x for x in r['pending'])
    raw=example();raw['securities_businesses']=['brokerage','underwriting','proprietary']
    for name in ('current','previous'):
        fs={f['key']:f for f in raw[name]['facts']};fs['asset_risk_deduction']['value']=str(Decimal('999')*SCALE);fs['contingent_deduction']['value']='0'
    r=workspace_preview(s,raw);assert any('最低金额200000000' in x for x in r['failures'])
    c.industry='银行';s.commit();raw=example('bank');raw['current']['facts']=[f for f in raw['current']['facts'] if f['key']!='pillar2_cet1_pct']
    r=workspace_preview(s,raw);assert row(r,'cet1_buffers')['status']['current']=='pending'


def test_template_synthetic_examples_are_separate_and_reproduce_answers(db):
    s,c=db
    for sector in ('securities','bank','insurance'):
        c.industry={'securities':'证券','bank':'银行','insurance':'保险'}[sector];s.commit()
        t=template(2026,db=s);assert t['blank']['current']['facts'][0]['value'] is None
        ex=t['examples'][0];assert ex['synthetic'] and ex['expected']['required_ledger']['assets']=='2500000000'
        result=workspace_preview(s,ex['input']);assert result['regulatory_ready'],result['pending']
        assert result['sources'] and t['input_schema'] and t['field_labels']


def test_nonfinancial_can_read_catalog_but_cannot_apply_financial_rules(db):
    session,company=db;company.industry='科技';session.commit()
    data=template(2026,session)
    assert data['catalog'] and '不适用' in data['notice']
    with pytest.raises(HTTPException) as error:build_regulatory(session,RegulatoryIn(**data['blank']))
    assert error.value.status_code==409


def third_example():
    from app.regulatory_workpapers import BANK_THIRD_KEYS
    raw=example('bank');raw['bank_class']='third'
    values=dict(cet1='900000000',total_capital='1000000000',cet1_adjustment='-100000000',third_other_capital='100000000',rwa='10000000000',leverage_exposure='20000000000',third_cet1_addon_pct='0',third_total_addon_pct='0')
    for period in ['current','previous']:raw[period]['facts']=[dict(key=k,value=v,complete=True,source_ref='SYN-附件23净资本/个别要求') for k,v in values.items()]
    return raw

def test_third_bank_uses_annex23_capital_and_leverage_not_general_tier1(db):
    session,company=db;company.industry='银行';session.commit();raw=third_example();r=build_regulatory(session,RegulatoryIn(**raw))
    assert r['regulatory_ready'],r['pending']
    assert not any(item['row']=='tier1' for item in r['rows'])
    assert row(r,'cet1')['minimum']=='7.5' and row(r,'total_capital')['minimum']=='8.5'
    assert Decimal(row(r,'leverage')['current'])==Decimal('4.5')
    values={f['key']:f for f in raw['current']['facts']};values['third_cet1_addon_pct']['value']='2'
    assert build_regulatory(session,RegulatoryIn(**raw))['failures']

def test_third_bank_missing_other_capital_or_low_ratio_is_not_pass(db):
    session,company=db;company.industry='银行';session.commit();raw=third_example();raw['current']['facts']=[f for f in raw['current']['facts'] if f['key']!='third_other_capital']
    assert not build_regulatory(session,RegulatoryIn(**raw))['regulatory_ready']
    raw=third_example();fs={f['key']:f for f in raw['current']['facts']};fs['rwa']['value']='12500000000'
    r=build_regulatory(session,RegulatoryIn(**raw));assert r['failures'] and not r['regulatory_ready']
    t=template(2026,sector='bank',bank_class='third');assert t['blank']['bank_class']=='third'
    assert not any(f['key']=='tier1' for f in t['blank']['current']['facts'])
