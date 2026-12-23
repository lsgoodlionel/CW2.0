"""平台身份与租户账务分离，含旧令牌、匿名SaaS及private兼容。"""
import pytest
from app.main import app as registered_models
from app import models,auth_svc
from app.config import settings
from app.tenant import set_current_tenant
from app.routers import platform,company,about
from app import data_lifecycle,platform_ops
from tests.test_payments import ledger,keys,http_app

def client_for(ledger,monkeypatch):
    client=http_app(ledger,monkeypatch)
    for router in (platform.router,company.router,about.router,platform_ops.router):client.app.include_router(router)
    return client

def add_company(ledger):
    db,t,_,_=ledger
    db.add(models.CompanyInfo(tenant_id=t.id,name='private-business-sentinel',tax_number='private-tax-sentinel',bank_account='private-bank-sentinel'));db.commit()

def test_platform_login_old_token_and_no_tenant_business_access(ledger,monkeypatch):
    db,t,u,_=ledger;add_company(ledger);client=client_for(ledger,monkeypatch)
    result=client.post('/api/auth/login',json={'username':u.username,'password':'synthetic-test-password','tenant_id':t.id})
    assert result.status_code==200,result.text
    data=result.json();assert data['user']['tenant_id'] is None and not data['user']['is_tenant_admin']
    assert data['user']['permissions']==['platform:*'] and not data['user']['employee_id']
    assert 'tid' not in auth_svc.parse_token_payload(data['token'])
    for token in (data['token'],auth_svc.make_token(u.id,t.id)):
        headers={'Authorization':'Bearer '+token}
        for path in ['/api/company','/api/vouchers','/api/intake','/api/reports/overview','/api/transaction-feed','/api/data/export','/api/attachments/1/download','/api/logs','/api/llm-settings','/api/diag/recent']:
            denied=client.get(path,headers=headers)
            assert denied.status_code==403,(path,denied.text)
            assert 'private-' not in denied.text
        assert client.get('/api/auth/me',headers=headers).json()['tenant_id'] is None
        assert client.get('/api/auth/tenants',headers=headers).json()==[]
        assert client.post('/api/auth/switch-tenant',headers=headers,json={'tenant_id':t.id}).status_code==403
        overview=client.get('/api/platform/overview',headers=headers)
        assert overview.status_code==200,overview.text
        assert 'private-' not in overview.text and overview.json()['summary']['tenants']==1

def test_tenant_admin_keeps_own_company_but_no_platform(ledger,monkeypatch):
    db,t,u,_=ledger;add_company(ledger)
    u.is_super_admin=False;db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True));db.commit()
    client=client_for(ledger,monkeypatch);headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    assert client.get('/api/company',headers=headers).status_code==200
    assert client.get('/api/platform/overview',headers=headers).status_code==403

def test_tenant_can_read_periods_without_changing_platform_rules(ledger,monkeypatch):
    db,t,u,_=ledger
    u.is_super_admin=False
    db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True))
    db.commit()
    client=client_for(ledger,monkeypatch)
    client.app.include_router(data_lifecycle.router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    public_path='/api/privacy/retention-periods'
    admin_path='/api/platform/data-lifecycle'
    assert client.get(public_path).status_code==401
    result=client.get(public_path,headers=headers)
    assert result.status_code==200
    assert result.json()=={key:data_lifecycle.POLICY[key] for key in data_lifecycle.PERIOD_LABELS}
    assert client.get(admin_path,headers=headers).status_code==403
    assert client.put(admin_path,headers=headers,json={'enabled':False,'confirmed':True}).status_code==403

def test_private_super_admin_retains_local_business(ledger,monkeypatch):
    _,t,u,_=ledger;add_company(ledger);monkeypatch.setattr(settings,'deploy_mode','private')
    client=client_for(ledger,monkeypatch);headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    assert client.get('/api/company',headers=headers).status_code==200
    assert auth_svc.user_has(u,'voucher','view')

def test_saas_auth_cannot_be_disabled_by_legacy_config(ledger,monkeypatch):
    monkeypatch.setattr(settings,'require_auth',False);client=client_for(ledger,monkeypatch)
    assert client.get('/api/company').status_code==401

def test_platform_cannot_set_tenant_password_or_directly_grant_business(ledger,monkeypatch):
    db,t,u,_=ledger
    business=models.User(username='enterprise-owned',password_hash=auth_svc.hash_password('owner-only-secret'),is_active=True,is_super_admin=False);db.add(business);db.commit()
    client=client_for(ledger,monkeypatch);headers={'Authorization':'Bearer '+auth_svc.make_token(u.id)}
    assert client.put('/api/platform/users/'+str(business.id),headers=headers,json={'password':'operator-known-password'}).status_code==403
    assert client.post('/api/platform/tenants/'+str(t.id)+'/members',headers=headers,json={'username':u.username,'is_tenant_admin':True}).status_code==403
    assert client.post('/api/platform/users',headers=headers,json={'username':'known-enterprise','password':'operator-known-password','is_super_admin':False}).status_code==409

def test_legacy_owner_migration_requires_verified_existing_normal_member(ledger):
    from app.owner_migration import assign
    from app.mail_service import now
    from fastapi import HTTPException
    db,t,u,_=ledger
    with pytest.raises(HTTPException):assign(db,t.id,u.id,999,apply=True)
    user=models.User(username='legacy-owner',password_hash=auth_svc.hash_password('owner-only'),is_active=True,is_super_admin=False)
    db.add(user);db.flush();m=models.TenantMembership(user_id=user.id,tenant_id=t.id,is_tenant_admin=False);db.add(m);db.commit()
    with pytest.raises(HTTPException):assign(db,t.id,user.id,m.id,apply=True)
    user.email='owner@example.test';user.email_verified_at=now();db.commit()
    assert not assign(db,t.id,user.id,m.id)['applied'] and not m.is_tenant_admin
    assert assign(db,t.id,user.id,m.id,apply=True)['applied'] and m.is_tenant_admin and user.auth_version==1
    assert not assign(db,t.id,user.id,m.id,apply=True)['applied']
