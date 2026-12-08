"""隔离内存库、真实认证中间件与HTTP；不连接测试站、不使用真实用户。"""
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import models, auth_svc, auth_mw
from app.config import settings
from app.database import Base, get_db
from app.routers import auth, platform, tax
from app.tenant import install_tenant_isolation, set_current_tenant
from app import init_db


@pytest.fixture
def site(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    install_tenant_isolation(); set_current_tenant(None)
    monkeypatch.setattr(settings, 'deploy_mode', 'saas')
    monkeypatch.setattr(settings, 'require_auth', True)
    monkeypatch.setattr(settings, 'auth_secret', 'synthetic-saas-http-test-only')
    monkeypatch.setattr(auth_mw, 'SessionLocal', sessions)
    with sessions() as db:
        db.add_all([models.Tenant(id=1,name='SYN-T1',code='syn1',status='active'),
                    models.Tenant(id=2,name='SYN-T2',code='syn2',status='active')])
        password = auth_svc.hash_password('synthetic-only-password')
        users = [models.User(username=name, display_name=name,password_hash=password,is_active=True,is_super_admin=name=='syn-platform')
                 for name in ('syn-multi','syn-t2','syn-platform')]
        db.add_all(users); db.flush()
        db.add_all([models.TenantMembership(user_id=users[0].id,tenant_id=1,is_tenant_admin=True),
                    models.TenantMembership(user_id=users[0].id,tenant_id=2,is_tenant_admin=True),
                    models.TenantMembership(user_id=users[1].id,tenant_id=2,is_tenant_admin=True)])
        db.commit()
        for tid in (1,2):
            set_current_tenant(tid)
            db.add(models.CompanyInfo(name=f'SYN-{tid}'))
            db.add(models.TaxFiling(tax_type='stamp',tax_item='营业账簿',period=f'SYN-{tid}',tax_amount=tid,paid_amount=0))
            db.commit()
    set_current_tenant(None)
    app = FastAPI()
    for router in (auth.router, platform.router, tax.router):app.include_router(router)
    app.add_middleware(auth_mw.AuthMiddleware)
    def database():
        with sessions() as db:yield db
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:yield client,sessions
    set_current_tenant(None); engine.dispose()


def login(client, name, tid=None):
    data = dict(username=name,password='synthetic-only-password')
    if tid is not None:data['tenant_id']=tid
    return client.post('/api/auth/login',json=data)


def test_real_saas_login_selection_membership_and_tax_isolation(site):
    client, sessions = site
    choice=login(client,'syn-multi').json()
    assert choice['need_tenant'] and {t['id'] for t in choice['tenants']}=={1,2}
    response=login(client,'syn-multi',1)
    assert response.status_code==200 and response.json()['user']['is_saas']
    token=response.json()['token']; headers={'Authorization':'Bearer '+token}
    data=client.get('/api/tax/filings?tenant_id=2',headers=headers).json()
    assert [r['period'] for r in data]==['SYN-1']
    assert client.get('/api/platform/tenants',headers=headers).status_code==403
    assert login(client,'syn-t2',1).status_code==403
    assert client.get('/api/tax/filings').status_code==401
    with sessions() as db:
        foreign=db.scalar(select(models.TaxFiling).execution_options(skip_tenant=True).where(models.TaxFiling.tenant_id==2))
        foreign_id=foreign.id
    assert client.delete(f'/api/tax/filings/{foreign_id}',headers=headers).status_code==404
    t2=login(client,'syn-t2',2).json()['token']
    assert [r['period'] for r in client.get('/api/tax/filings',headers={'Authorization':'Bearer '+t2}).json()]==['SYN-2']


def test_platform_and_expiry_checked_through_actual_http(site):
    client,sessions=site
    token=login(client,'syn-platform',1).json()['token']
    response=client.get('/api/platform/tenants',headers={'Authorization':'Bearer '+token})
    assert response.status_code==200 and len(response.json())==2
    t2=login(client,'syn-t2',2).json()['token']
    with sessions() as db:
        db.get(models.Tenant,2).status='expired';db.commit()
    assert client.get('/api/tax/filings',headers={'Authorization':'Bearer '+t2}).status_code==403
    assert login(client,'syn-t2',2).status_code==403


def test_restart_preserves_membership_scope_and_default_tenant_subscription(site):
    _, sessions = site
    with sessions() as db:
        before = {(m.user_id,m.tenant_id,m.is_tenant_admin) for m in db.scalars(select(models.TenantMembership))}
        default = db.get(models.Tenant,1)
        default.status='suspended';default.plan='SYN-PLAN';default.expires_at='2000-01-01';default.max_users=2
        db.commit()
        init_db._seed_tenant(db);init_db._seed_membership(db);db.commit()
        after = {(m.user_id,m.tenant_id,m.is_tenant_admin) for m in db.scalars(select(models.TenantMembership))}
        assert after == before
        assert (default.status,default.plan,default.expires_at,default.max_users)==('suspended','SYN-PLAN','2000-01-01',2)


def test_initial_legacy_single_tenant_membership_migration_still_works(monkeypatch):
    monkeypatch.setattr(settings,'deploy_mode','saas')
    engine=create_engine('sqlite:///:memory:');Base.metadata.create_all(engine)
    set_current_tenant(None)
    with sessionmaker(bind=engine)() as db:
        db.add(models.Tenant(id=1,name='SYN-LEGACY',status='active'))
        db.add(models.User(username='syn-legacy',password_hash='not-a-real-password',display_name='SYN',is_super_admin=False))
        db.commit();init_db._seed_membership(db);db.commit()
        members=list(db.scalars(select(models.TenantMembership)))
        assert len(members)==1 and members[0].tenant_id==1 and not members[0].is_tenant_admin
    engine.dispose()
