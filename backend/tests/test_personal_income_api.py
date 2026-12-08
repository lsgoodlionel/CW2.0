"""真实路由契约与只读性；仅合成数据。"""
from datetime import date
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine,select,func
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
import pytest
from app import models,auth_svc
from app.database import Base,get_db
from app.routers import tax,tax_personal_income
from app.tenant import set_current_tenant,install_tenant_isolation
from tests.test_tax_reconciliation import _account
from tests.test_personal_income_tax import pay,filing

@pytest.fixture
def api():
    install_tenant_isolation();set_current_tenant(1)
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool);Base.metadata.create_all(engine);s=Session(engine)
    accounts={c:_account(c,n,cat,d) for c,n,cat,d in [('1002','银行存款','asset','debit'),('6602','管理费用','profit','debit'),('2221','应交税费','liability','credit'),('2211','应付职工薪酬','liability','credit'),('1221','其他应收款','asset','debit')]}
    ps=[models.Customer(name='合成个人甲',party_type='individual'),models.Customer(name='合成个人乙',party_type='individual')];s.add_all([*accounts.values(),*ps]);s.commit()
    db=(s,accounts,ps);pay(db,0,'500');pay(db,1,'800','实体服务器租赁费');filing(db)
    app=FastAPI();app.include_router(tax.router);app.include_router(tax_personal_income.router);app.dependency_overrides[get_db]=lambda:s
    @app.middleware('http')
    async def actor(request,call_next):
        set_current_tenant(1);request.state.user=SimpleNamespace(is_super_admin=True,username='synthetic-reviewer',display_name='合成测试');return await call_next(request)
    with TestClient(app) as http:yield http,s
    s.close();engine.dispose();set_current_tenant(None)


def test_routes_preserve_typed_pit_evidence_without_writing(api):
    http,s=api;before=s.scalar(select(func.count(models.TaxFiling.id)))
    out=http.get('/api/tax/personal-income',params={'year':2026,'as_of':'2026-12-08'})
    assert out.status_code==200,out.text
    groups=[g for g in out.json()['groups'] if g['period']=='2026-11']
    assert len(groups)==2 and sum(g['estimated_tax'] for g in groups)==0
    audit=http.get('/api/tax/audit?as_of=2026-12-08');assert audit.status_code==200,audit.text
    row=audit.json()['filings'][0];assert row['comparison_status']=='matched'
    assert row['income_comparison']['expected_income']==1300 and row['income_comparison']['expected_tax']==0
    assert s.scalar(select(func.count(models.TaxFiling.id)))==before
    assert '财产租赁所得' in http.get('/api/tax/meta').json()['iit_items']


def test_preview_requires_real_facts_and_rejects_invalid_numbers(api):
    http,_=api
    r=http.post('/api/tax/personal-income/preview',json={'income_type':'salary','gross_income':10000})
    assert r.status_code==200 and r.json()['estimated_tax'] is None
    r=http.post('/api/tax/personal-income/preview',json={'income_type':'rental','gross_income':1300})
    assert r.status_code==200 and r.json()['estimated_tax']==100 and not r.json()['ready']
    assert http.post('/api/tax/personal-income/preview',json={'income_type':'rental','gross_income':'NaN'}).status_code==422
    assert http.get('/api/tax/personal-income?year=1900').status_code==422


def test_preview_is_a_tax_read_permission_not_an_automatic_creation():
    assert auth_svc.classify_perm('GET','/api/tax/personal-income')==('tax','view')
    assert auth_svc.classify_perm('POST','/api/tax/personal-income/preview')==('tax','view')

def test_manual_zero_preview_does_not_claim_unconfirmed_input_is_complete(api):
    http,_=api
    row=http.post('/api/tax/personal-income/preview',json={'income_type':'rental','gross_income':500}).json()
    assert row['estimated_tax']==0 and not row['ready']
