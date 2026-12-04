from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import models
from app.database import Base, get_db
from app.report_disclosures import ReportFact, FactIn, FactsIn, validate_fact, disclosure_data, save_disclosures, router
from app.tenant import get_current_tenant, set_current_tenant


@pytest.fixture()
def ledger():
    engine=create_engine('sqlite://',poolclass=StaticPool,connect_args={'check_same_thread':False})
    Base.metadata.create_all(engine);previous=get_current_tenant();set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(models.CompanyInfo(tenant_id=1,name='合成非金融企业',industry='科技信息',accounting_standard='企业会计准则'))
            accounts={}
            for code,name,category in [('1002','银行存款','asset'),('4001','实收资本','equity'),('4102','资本公积','equity'),
                                       ('4103','盈余公积','equity'),('6001','主营业务收入','profit'),('6602','管理费用','profit'),
                                       ('4104','利润分配','equity'),('4101','本年利润','equity'),('4002','其他综合收益','equity')]:
                row=models.Account(tenant_id=1,code=code,name=name,category=category,direction='debit')
                db.add(row);db.flush();accounts[name]=row.id
            def post(year,left,right,value,tenant=1):
                v=models.Voucher(tenant_id=tenant,voucher_no=f'CASE-{year}-{left}',voucher_date=date(year,1,1),status='posted',total_debit=value,total_credit=value)
                db.add(v);db.flush()
                db.add_all([models.VoucherEntry(tenant_id=tenant,voucher_id=v.id,account_id=accounts[left],line_no=1,debit=value),
                            models.VoucherEntry(tenant_id=tenant,voucher_id=v.id,account_id=accounts[right],line_no=2,credit=value)])
                db.flush();return v
            post(2024,'银行存款','实收资本',1000)
            post(2025,'银行存款','主营业务收入',100)
            post(2025,'管理费用','银行存款',20)
            post(2025,'银行存款','实收资本',200)
            db.commit();yield db,post
    finally:set_current_tenant(previous);engine.dispose()


def test_numeric_notes_equity_sources_and_pending_are_read_only(ledger):
    db,_=ledger;result=disclosure_data(db,2025)
    assert not result['data_complete'] and not result['can_confirm'] and not result['filing_ready']
    bank=next(r for r in result['numeric_notes'] if r['name']=='银行存款')
    assert [Decimal(bank[k]) for k in ['opening','debit','credit','closing']]==[1000,300,20,1280]
    assert bank['source_entry_ids'] and '借方为正' in result['balance_convention']
    matrix=result['equity'];rows={r['key']:r for r in matrix['rows']}
    assert Decimal(rows['opening']['cells']['所有者权益合计'])==1000
    assert Decimal(rows['net_profit']['cells']['未分配利润'])==80
    assert Decimal(rows['contribution']['cells']['实收资本（或股本）'])==200
    assert Decimal(rows['closing']['cells']['所有者权益合计'])==1280
    assert rows['net_profit']['source_entry_ids']
    assert not matrix['unclassified'] and all(Decimal(v)==0 for v in matrix['checks'].values())
    assert matrix['complete'] and not db.query(ReportFact).count() and not db.new
    assert not next(f for f in result['facts'] if f['key']=='eps_weighted_shares')['required']


def test_tax_depreciation_stays_secondary_and_never_changes_ledger_notes(ledger):
    db,_=ledger;before=disclosure_data(db,2025)['numeric_notes']
    db.add(models.TaxAssetDepreciation(tenant_id=1,report_year=2025,line_no='6',orig_value=9000,book_dep=300,tax_basis=9000,tax_dep=9000));db.commit()
    result=disclosure_data(db,2025)
    assert result['numeric_notes']==before
    check=result['tax_depreciation_checks'][0]
    assert Decimal(check['difference'])==-8700 and check['source'].startswith('tax_asset_depreciations#')


def test_unclassified_equity_is_never_hidden_by_completeness_declarations(ledger):
    db,post=ledger
    post(2025,'利润分配','银行存款',30);db.commit()
    result=disclosure_data(db,2025)
    assert result['equity']['unclassified']
    assert not result['can_confirm']
    assert next(r for r in result['equity']['rows'] if r['key']=='unclassified')['source_entry_ids']


def test_confirmed_zero_and_not_applicable_are_distinct_from_missing(ledger):
    db,_=ledger
    payload=FactsIn(facts=[FactIn(key='related_parties',value=None,status='not_applicable',basis='已核对股权和实际控制关系'),
                           FactIn(key='data_complete',value=False,status='confirmed',basis='尚缺部分期初记录')])
    save_disclosures(payload,year=2025,db=db)
    result=disclosure_data(db,2025)
    related=next(f for f in result['facts'] if f['key']=='related_parties')
    assert related['status']=='not_applicable' and related['value'] is None
    assert not any(p['key']=='related_parties' for p in result['pending'])
    assert any(p['key']=='data_complete' for p in result['pending'])
    assert not result['can_confirm']


@pytest.mark.parametrize('fact',[
    dict(key='unknown',value=0,status='confirmed',basis='依据'),
    dict(key='data_complete',value=None,status='not_applicable',basis='依据'),
    dict(key='cash_scope_complete',value='true',status='confirmed',basis='依据'),
    dict(key='eps_weighted_shares',value='0',status='confirmed',basis='依据'),
    dict(key='oci_tax_effect',value='NaN',status='confirmed',basis='依据'),
    dict(key='approval_date',value='2025-99-99',status='confirmed',basis='依据'),
    dict(key='related_parties',value='无',status='confirmed',basis='   '),
])
def test_strict_whitelist_and_types_shared_with_backup_restore(fact):
    with pytest.raises(ValidationError):validate_fact(fact)


def test_tenant_rows_and_facts_do_not_leak(ledger):
    db,post=ledger
    post(2025,'银行存款','实收资本',9999,tenant=2)
    db.add(ReportFact(tenant_id=2,year=2025,key='accounting_policies',value='OTHER',status='confirmed',basis='OTHER'));db.commit()
    result=disclosure_data(db,2025)
    assert Decimal(next(r for r in result['numeric_notes'] if r['name']=='银行存款')['closing'])==1280
    assert next(f for f in result['facts'] if f['key']=='accounting_policies')['status']=='pending'


def test_http_ordinary_reader_cannot_write_admin_can_write(ledger,monkeypatch):
    db,_=ledger
    from app import auth_svc
    monkeypatch.setattr(auth_svc,'user_has',lambda u,m,a:m=='report' and a=='view')
    app=FastAPI();app.include_router(router)
    state={'mode':'reader'}
    @app.middleware('http')
    async def auth(request,call_next):
        set_current_tenant(1)
        request.state.user=None if state['mode']=='anonymous' else SimpleNamespace(is_super_admin=state['mode']=='admin',_is_tenant_admin=False)
        return await call_next(request)
    app.dependency_overrides[get_db]=lambda:db
    with TestClient(app) as client:
        response=client.get('/api/reports/disclosures',params={'year':2025})
        assert response.status_code==200 and not response.json()['can_edit']
        body={'facts':[dict(key='eps_applicable',value=False,status='confirmed',basis='普通股未公开交易，未申请公开发行') ]}
        assert client.put('/api/reports/disclosures?year=2025',json=body).status_code==403
        state['mode']='admin'
        assert client.put('/api/reports/disclosures?year=2025',json=body).status_code==200
        body['facts'][0]['key']='arbitrary_config'
        assert client.put('/api/reports/disclosures?year=2025',json=body).status_code==422
        state['mode']='anonymous'
        assert client.get('/api/reports/disclosures?year=2025').status_code==401


def test_eps_requirements_and_calculation_follow_confirmed_applicability(ledger):
    db,_=ledger
    values={'eps_applicable':True,'eps_dilution_applicable':False,'eps_weighted_shares':'40','eps_ordinary_profit':'80'}
    save_disclosures(FactsIn(facts=[FactIn(key=k,value=v,status='confirmed',basis='已核对本期股权及归属普通股利润') for k,v in values.items()]),year=2025,db=db)
    result=disclosure_data(db,2025)
    assert result['eps']['basic']=='2.000000' and result['eps']['diluted']=='2.000000'
    assert not next(f for f in result['facts'] if f['key']=='eps_diluted_shares')['required']


def test_only_complete_facts_and_reconciled_amounts_allow_workpaper_confirmation(ledger):
    db,_=ledger
    values={'data_complete':True,'comparative_complete':True,'going_concern':True,'cash_scope_complete':True,
            'opening_adjustments_applicable':False,'accounting_policies':'已执行新金融、收入与租赁准则，按历史成本编制',
            'approval_authority':'董事会','approval_date':'2026-03-31','eps_applicable':False,
            'industry_technology':'本期服务已履约，没有研发资本化及尚未完成履约的项目'}
    for key in ['compliance_statement','reporting_basis','material_judgements','policy_estimate_changes',
                'material_item_explanations','expenses_by_nature','cashflow_supplement']:
        values[key]='合成案例已核对相应业务明细和准则披露要求'
    facts=[FactIn(key=k,value=v,status='confirmed',basis='已核对全年账簿及完整业务资料') for k,v in values.items()]
    facts += [FactIn(key=k,status='not_applicable',basis='已核对全年记录及期后调查，未发生相关事项')
              for k in ['related_parties','contingencies','subsequent_events']]
    result=save_disclosures(FactsIn(facts=facts),year=2025,db=db)
    assert result['data_complete'] and result['can_confirm'] and not result['pending']
    assert not result['filing_ready']
    assert next(f for f in result['facts'] if f['key']=='data_complete')['updated_at']
