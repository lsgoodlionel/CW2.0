"""官方授权响应契约、回跳诊断和运营企业自身账套的合成HTTP回归。"""
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select

from app import alipay_merchant as m, payment_crypto as crypto, payment_providers as gw
from app import transaction_config as cfg, transaction_service as svc, transaction_provider as provider, models
from app.billing_models import PlatformBusinessConfig
from app.alipay_merchant_models import MerchantGrant
from app.tenant import set_current_tenant
from tests.test_alipay_merchant import (system, keys, ledger, authorization, redirect_flow,
                                       APP, MERCHANT, ACCESS, pem)
from tests.test_payments import PID


def signed_reply(keys, method, value):
    raw = json.dumps(value, separators=(',', ':'))
    return json.dumps({method.replace('.', '_')+'_response':value,
                       'sign':crypto.sign(pem(keys['provider']), raw)}, separators=(',', ':')), {}


@pytest.mark.parametrize('shape', ['missing-expiry','zero-expiry','invalid-obsolete-expiry','single-batch','matching-overlap','partial-overlap','no-refresh'])
def test_official_long_lived_response_is_verified_without_consuming_obsolete_expiry(system, keys, monkeypatch, shape):
    db, tenant, _, user, _, client, calls, _ = system
    app = m.application(db)
    app.settings_json = {**app.settings_json, 'encryption_mode':'AES'}
    db.commit()
    original = gw.transport
    def transport(method, url, body, headers):
        params = parse_qs(body.decode())
        endpoint = params['method'][0]
        assert 'encrypt_type' not in params  # 仅这两个授权端点按SDK默认明文请求，仍RSA2验签。
        raw, h = original(method, url, body, headers)
        value = json.loads(raw)[endpoint.replace('.', '_')+'_response']
        if endpoint == m.EXCHANGE:
            value.pop('expires_in')
            if shape=='zero-expiry':value['expires_in']=0
            if shape=='invalid-obsolete-expiry':value['expires_in']='obsolete'
            if shape=='no-refresh':value.pop('app_refresh_token');value.pop('re_expires_in')
            if shape=='single-batch':value={'code':'10000','tokens':[value], 'user_id':None}
            if shape=='matching-overlap':
                value={**value, 'tokens':[value], 're_expires_in':str(value['re_expires_in']),
                       'expires_in':'obsolete outer field'}
            if shape=='partial-overlap':value={'code':'10000','tokens':[value], 'user_id':value['user_id']}
            return signed_reply(keys, endpoint, value)
        return raw, h
    monkeypatch.setattr(gw, 'transport', transport)
    auth = authorization(user, tenant)
    response = client.get(m.CALLBACK, params=redirect_flow(client, auth))
    assert parse_qs(urlsplit(response.headers['location']).query)['alipay_result']==['pending']
    assert client.post('/api/company/transaction-connections/alipay/authorization/confirm',
                       headers=auth,json={'merchant_pid':MERCHANT}).status_code==200
    set_current_tenant(tenant.id)
    grant=db.get(MerchantGrant,tenant.id)
    assert grant.access_expires_at==m.LONG_LIVED
    if shape=='no-refresh':assert grant.refresh_expires_at<=svc.now()
    conn=cfg.get(db,'alipay')
    identity,material=m.verified_credentials(db,conn)
    assert identity.app_auth_token==ACCESS and calls.count(m.INSPECT)==2
    assert 'encrypt_type' in gw.alipay_params(identity,material,m.BILL,{'bill_type':'signcustomer'})


@pytest.mark.parametrize('shape', [
    'multiple','access-conflict','refresh-conflict','pid-conflict','app-conflict','lifetime-conflict',
    'outer-only-token','bad-refresh','bad-identity','bad-sign','inspect-identity','inspect-scope',
])
def test_invalid_signed_contract_never_creates_grant(system, keys, monkeypatch, shape):
    _, tenant, _, user, _, client, calls, switches = system
    if shape == 'inspect-scope':
        switches['scope'] = False
    original=gw.transport
    def transport(method,url,body,headers):
        endpoint=parse_qs(body.decode())['method'][0]
        raw,h=original(method,url,body,headers)
        value=json.loads(raw)[endpoint.replace('.', '_')+'_response']
        if endpoint==m.EXCHANGE:
            if shape=='multiple':value={'code':'10000','tokens':[value,value]}
            elif shape.endswith('-conflict'):
                field, wrong = {
                    'access-conflict':('app_auth_token','synthetic-different-access'),
                    'refresh-conflict':('app_refresh_token','synthetic-different-refresh'),
                    'pid-conflict':('user_id','2088000000000088'),
                    'app-conflict':('auth_app_id','2021000000000088'),
                    'lifetime-conflict':('re_expires_in',43200),
                }[shape]
                value={**value, 'tokens':[value], field:wrong}
            elif shape=='outer-only-token':
                value={**value, 'tokens':[{k:v for k,v in value.items() if k!='app_auth_token'}]}
            elif shape=='bad-refresh':value['app_refresh_token']=False
            elif shape=='bad-identity':value['user_id']='wrong'
            elif shape.startswith('inspect-'):value={**value,'tokens':[value]}
            raw,h=signed_reply(keys,endpoint,value)
            if shape=='bad-sign':raw=raw.replace(json.loads(raw)['sign'],'invalid')
        elif endpoint==m.INSPECT and shape=='inspect-identity':
            raw,h=signed_reply(keys,endpoint,{**value,'auth_app_id':'2021000000000088'})
        return raw,h
    monkeypatch.setattr(gw,'transport',transport)
    auth=authorization(user,tenant)
    response=client.get(m.CALLBACK,params=redirect_flow(client,auth))
    assert 'alipay_result=verification_failed' in response.headers['location']
    status=client.get('/api/company/transaction-connections/alipay/authorization',headers=auth).json()
    assert status['attempt']=='failed' and status['status']=='unlinked'
    assert calls == ([m.EXCHANGE, m.INSPECT] if shape.startswith('inspect-') else [m.EXCHANGE])


@pytest.mark.parametrize('case,outcome',[
    ('missing-browser','browser_missing'),('wrong-state','state_mismatch'),('missing-code','code_invalid'),
    ('wrong-app','application_mismatch'),('duplicate','invalid_parameters'),('expired','attempt_expired'),
])
def test_callback_safe_stage_is_visible_without_secrets_or_gateway_calls(system, caplog, case, outcome):
    db,tenant,_,user,_,client,calls,_=system
    params=redirect_flow(client,authorization(user,tenant))
    cookie=client.cookies.get(m.COOKIE)
    if case=='missing-browser':client.cookies.clear()
    elif case=='wrong-state':params['state']='synthetic-wrong-state'
    elif case=='missing-code':params.pop('app_auth_code')
    elif case=='wrong-app':params['app_id']='2021000000000099'
    elif case=='duplicate':params={**params,'state':[params['state'],params['state']]}
    elif case=='expired':
        from datetime import timedelta
        m.attempt_by_cookie(db,cookie).expires_at=svc.now()-timedelta(seconds=1);db.commit()
    with caplog.at_level('INFO',logger='uvicorn.error'):
        response=client.get(m.CALLBACK,params=params)
    location=response.headers['location']
    assert parse_qs(urlsplit(location).query)['alipay_result']==[outcome]
    assert response.headers['referrer-policy']=='no-referrer'
    assert not calls and 'synthetic-code-only' not in caplog.text and cookie not in caplog.text
    assert cookie not in location and 'app_auth_code=' not in location


@pytest.mark.parametrize('case', ['same-operator','wrong-tax','wrong-name','unverified-connection'])
def test_operator_wallet_only_migrates_independently_verified_own_ledger(system, keys, monkeypatch, case):
    db,tenant,_,user,_,client,_,switches=system
    set_current_tenant(tenant.id)
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant.id))
    company.tax_number='91310000SYNTHETIC01'
    db.add(PlatformBusinessConfig(key='operator',value={
        'company_name':company.name if case!='wrong-name' else 'Another operator',
        'credit_code':company.tax_number if case!='wrong-tax' else '91310000OTHER000001'}))
    db.commit()
    cfg.save(db,'alipay',{'settings':{'merchant_id':PID,'app_id':APP,'public_origin':'https://billing.example.test',
             'owner_name':company.name,'ownership_confirmed':True}},keys['material'])
    conn=cfg.get(db,'alipay');old_id=conn.id;old_material=conn.encrypted_material
    monkeypatch.setattr(provider,'call',lambda *a:({'code':'10000'},'{}'))
    if case!='unverified-connection':assert svc.test(db,conn,'2026-12-08')['ok']
    switches['merchant']=PID
    auth=authorization(user,tenant)
    assert client.get(m.CALLBACK,params=redirect_flow(client,auth)).status_code==303
    response=client.post('/api/company/transaction-connections/alipay/authorization/confirm',headers=auth,json={'merchant_pid':PID})
    assert response.status_code==(200 if case=='same-operator' else 409)
    set_current_tenant(tenant.id);db.expire_all()
    assert cfg.get(db,'alipay').id==old_id
    if case=='same-operator':assert not cfg.get(db,'alipay').encrypted_material
    else:assert cfg.get(db,'alipay').encrypted_material==old_material and not db.get(MerchantGrant,tenant.id)
