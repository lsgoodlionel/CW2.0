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
    renewed=login(client,'syn-t2',2)
    assert renewed.status_code==200 and renewed.json()['user']['billing_only']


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


def headers_for(client, name='syn-platform', tid=1):
    return {'Authorization': 'Bearer '+login(client,name,tid).json()['token']}


def test_switch_reloads_identity_and_never_grants_membership(site):
    client, sessions = site
    with sessions() as db:
        member = db.scalar(select(models.TenantMembership).where(models.TenantMembership.tenant_id==2, models.TenantMembership.user_id==1))
        member.is_tenant_admin=False;db.commit()
    h=headers_for(client,'syn-multi')
    targets=client.get('/api/auth/tenants',headers=h).json()
    assert [(t['id'],t['is_tenant_admin']) for t in targets]==[(1,True),(2,False)]
    switched=client.post('/api/auth/switch-tenant',headers=h,json={'tenant_id':2})
    assert switched.status_code==200
    data=switched.json();assert data['user']['tenant_id']==2 and not data['user']['is_tenant_admin']
    assert data['user']['permissions']==[]
    h2={'Authorization':'Bearer '+data['token']}
    assert client.get('/api/platform/tenants',headers=h2).status_code==403
    assert client.post('/api/auth/switch-tenant',headers=headers_for(client,'syn-t2',2),json={'tenant_id':1}).status_code==403
    # An expired current workspace must not trap a user who can switch elsewhere.
    with sessions() as db:db.get(models.Tenant,1).status='expired';db.commit()
    assert client.get('/api/auth/tenants',headers=h).status_code==200
    assert client.post('/api/auth/switch-tenant',headers=h,json={'tenant_id':2}).status_code==200
    assert client.get('/api/tax/filings',headers=h).status_code==403


def test_superadmin_can_switch_all_tenants_even_with_memberships(site):
    client,sessions=site
    with sessions() as db:
        root=db.scalar(select(models.User).where(models.User.username=='syn-platform'))
        db.add(models.TenantMembership(user_id=root.id,tenant_id=1,is_tenant_admin=False));db.commit()
    h=headers_for(client)
    assert len(client.get('/api/auth/tenants',headers=h).json())==2
    r=client.post('/api/auth/switch-tenant',headers=h,json={'tenant_id':2})
    assert r.status_code==200 and r.json()['user']['is_super_admin']
    h2={'Authorization':'Bearer '+r.json()['token']}
    assert [r['period'] for r in client.get('/api/tax/filings',headers=h2).json()]==['SYN-2']
    # Platform login is consistent regardless of membership presence.
    assert login(client,'syn-platform',2).status_code==200


def test_catalog_snapshot_validation_and_platform_only_control(site):
    client,sessions=site;h=headers_for(client)
    plan=dict(name='合成五人套餐',max_users=5,price='199.00',billing_cycle='year',is_active=True,note='SYN')
    assert client.put('/api/platform/plans/synthetic',headers=headers_for(client,'syn-multi'),json=plan).status_code==403
    assert client.put('/api/platform/plans/synthetic',headers=h,json=plan).status_code==200
    r=client.put('/api/platform/tenants/2',headers=h,json={'plan':'synthetic'})
    assert r.status_code==200 and r.json()['max_users']==5
    plan['max_users']=9
    client.put('/api/platform/plans/synthetic',headers=h,json=plan)
    assert client.get('/api/platform/tenants',headers=h).json()[1]['max_users']==5
    for payload in ({'status':'invalid'},{'expires_at':'2026-99-99'},{'plan':'missing'}):
        assert client.put('/api/platform/tenants/2',headers=h,json=payload).status_code==400
    assert client.put('/api/platform/tenants/2',headers=h,json={'max_users':-1}).status_code==422
    assert client.put('/api/platform/tenants/2',headers=h,json={'max_users':1}).status_code==409
    plan['is_active']=False;client.put('/api/platform/plans/synthetic',headers=h,json=plan)
    assert client.put('/api/platform/tenants/1',headers=h,json={'plan':'synthetic'}).status_code==400


def test_global_user_creation_root_protection_and_tenant_association(site):
    client,sessions=site;h=headers_for(client)
    created=client.post('/api/platform/users',headers=h,json={'username':'syn-new-root','password':'synthetic-test-password','is_super_admin':True})
    assert created.status_code==201 and created.json()['tenants']==[]
    uid=created.json()['id']
    assert client.post('/api/platform/users',headers=headers_for(client,'syn-multi'),json={'username':'forbidden','password':'synthetic-test-password'}).status_code==403
    # A disabled root must not count as a surviving active root.
    assert client.put(f'/api/platform/users/{uid}',headers=h,json={'is_active':False}).status_code==200
    root_id=login(client,'syn-platform',1).json()['user']['id']
    assert client.put(f'/api/platform/users/{root_id}/super-admin',headers=h,json={'is_super_admin':False}).status_code==400
    assert client.put(f'/api/platform/users/{root_id}',headers=h,json={'is_active':False}).status_code==409
    assert client.put(f'/api/platform/users/{uid}/super-admin',headers=h,json={'is_super_admin':True}).status_code==409
    assert client.post('/api/platform/tenants/2/members',headers=h,json={'username':'syn-new-root','is_tenant_admin':True}).status_code==201
    assert client.get('/api/platform/users',headers=h).json()[-1]['tenants']==['SYN-T2']


def test_platform_plan_backup_is_global_and_tenant_restore_cannot_write_it(site, monkeypatch):
    from app.routers.data_io import build_backup_zip, _restore
    import io,json,zipfile
    client,sessions=site;h=headers_for(client)
    client.put('/api/platform/plans/synthetic',headers=h,json={'name':'合成目录','max_users':5,'price':'100.20'})
    with sessions() as db:
        # Full-site restore uses the private maintenance path; SaaS HTTP restore is tenant-scoped.
        monkeypatch.setattr(settings, "deploy_mode", "private")
        set_current_tenant(None)
        archive=build_backup_zip(db)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            payload=json.loads(z.read('data.json'));assert payload['version']==37
            assert payload['platform_plans'][0]['code']=='synthetic'
            db.get(models.PlatformPlan,'synthetic').name='changed';db.commit()
            _restore(db,z,payload)
        assert db.get(models.PlatformPlan,'synthetic').name=='合成目录'
        monkeypatch.setattr(settings, "deploy_mode", "saas")
        set_current_tenant(1)
        with zipfile.ZipFile(io.BytesIO(build_backup_zip(db))) as z:
            scoped=json.loads(z.read('data.json'));assert scoped['platform_plans']==[]
            scoped['platform_plans']=[{'code':'evil','name':'forged'}]
            _restore(db,z,scoped)
        assert db.get(models.PlatformPlan,'evil') is None
        assert db.get(models.PlatformPlan,'synthetic').name=='合成目录'
    set_current_tenant(None)
