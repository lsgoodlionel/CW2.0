"""合成网关覆盖实际 HTTP 授权、签名、备份及交易接入入口。"""
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import alipay_merchant as merchant, auth_svc, models, payment_crypto as crypto
from app import payment_providers as gateway, transaction_config as cfg, transaction_service as svc
from app import transaction_backup, transaction_provider as provider
from app.alipay_merchant_models import MerchantGrant
from app.alipay_merchant_router import PLATFORM, TENANT, router
from app.tenant import set_current_tenant
from app.transaction_models import ExternalTransaction, TransactionRun
from app.transaction_router import router as transactions_router
from tests.test_payments import APP, PID, http_app, keys, ledger, pem

ORIGIN = 'https://billing.example.test'
MERCHANT = '2088000000000077'
MERCHANT_APP = '2021000000000077'
CODE = 'synthetic-code-only-0123456789'
ACCESS = 'synthetic-access-original-0123456789'
REFRESH = 'synthetic-refresh-original-0123456789'


def authorization(user, tenant=None):
    return {'Authorization': 'Bearer ' + auth_svc.make_token(user.id, tenant.id if tenant else None)}


@pytest.fixture()
def system(ledger, keys, monkeypatch, tmp_path):
    from app.config import settings
    from app.seed_financial_rules import seed_financial_rule_presets
    db, tenant, platform, _ = ledger
    user = models.User(username='merchant-admin', password_hash='synthetic', is_super_admin=False, is_active=True)
    other = models.Tenant(name='别的账套', code='merchant-other', plan='trial', status='trial', expires_at='')
    db.add_all([user, other])
    db.flush()
    for t in (tenant, other):
        db.add_all([
            models.TenantMembership(user_id=user.id, tenant_id=t.id, is_tenant_admin=True),
            models.CompanyInfo(tenant_id=t.id, name=t.name, tax_number='SYN-' + t.code),
            models.Account(tenant_id=t.id, code='1012', name='其他货币资金', category='asset', direction='debit'),
            models.Account(tenant_id=t.id, code='6603', name='财务费用', category='profit', direction='debit'),
        ])
    db.commit()
    set_current_tenant(tenant.id)
    seed_financial_rule_presets(db)
    db.commit()
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))
    app = http_app(ledger, monkeypatch).app
    app.include_router(router)
    app.include_router(transactions_router)
    client = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    payload = dict(application_type='third_party', funds_bill_delegation_confirmed=True, app_id=APP, merchant_id=PID, public_origin=ORIGIN, enabled=True,
                   signing_mode='certificate', encryption_mode='none', secret_material=keys['material'])
    response = client.put(PLATFORM, headers=authorization(platform), json=payload)
    assert response.status_code == 200, response.text
    assert 'PRIVATE KEY' not in response.text
    switches = {'revoked': False, 'scope': True, 'merchant': MERCHANT}
    calls = []

    def transport(method, url, body, headers):
        assert method == 'POST' and url == gateway.ALIPAY['production']
        params = {k: v[0] for k, v in parse_qs(body.decode()).items()}
        signature = params.pop('sign')
        content = '&'.join(f'{k}={v}' for k, v in sorted(params.items()))
        assert crypto.verify(keys['app'].public_key(), signature, content)
        endpoint = params['method']
        biz = json.loads(params['biz_content'])
        calls.append(endpoint)
        identity = dict(user_id=switches['merchant'], auth_app_id=MERCHANT_APP)
        if endpoint == merchant.EXCHANGE:
            suffix = '-rotated' if biz['grant_type'] == 'refresh_token' else ''
            if suffix:
                assert biz['refresh_token'] == REFRESH
            assert 'app_auth_token' not in params
            result = dict(code='10000', **identity, app_auth_token=ACCESS+suffix,
                          app_refresh_token=REFRESH+suffix, expires_in=3600, re_expires_in=86400)
        elif endpoint == merchant.INSPECT:
            assert biz['app_auth_token'] in {ACCESS, ACCESS+'-rotated'}
            result = dict(code='10000', **identity, status='invalid' if switches['revoked'] else 'valid',
                          auth_methods=[merchant.BILL] if switches['scope'] else [])
        else:
            assert endpoint == merchant.BILL and params['app_auth_token'] in {ACCESS, ACCESS+'-rotated'}
            assert biz == {'bill_type': 'signcustomer', 'bill_date': '2026-12-08'}
            result = dict(code='10000', bill_download_url='https://dwbillcenter.alipay.com/synthetic')
        raw = json.dumps(result, separators=(',', ':'), ensure_ascii=False)
        signature = crypto.sign(pem(keys['provider']), raw)
        return json.dumps({endpoint.replace('.', '_')+'_response': result, 'sign': signature},
                          separators=(',', ':'), ensure_ascii=False), {}

    monkeypatch.setattr(gateway, 'transport', transport)
    monkeypatch.setattr(provider, 'safe_download', lambda url: (
        '# 支付宝账户编号：' + MERCHANT + '\n'
        '账务流水号,支付宝交易号,入账时间,收入金额（+元）,支出金额（-元）,账务类型,备注\n'
        'L1,T1,2026-12-08 12:00:00,0,-2.50,手续费,合成账单\n'
    ).encode())
    return db, tenant, other, user, platform, client, calls, switches


def redirect_flow(client, headers, *, state=True, code=CODE):
    response = client.post(TENANT+'/start', headers=headers)
    assert response.status_code == 200, response.text
    assert 'HttpOnly' in response.headers['set-cookie'] and 'Secure' in response.headers['set-cookie']
    params = parse_qs(urlsplit(response.json()['authorization_url']).query)
    form = dict(app_auth_code=code, app_id=APP)
    if state:
        form['state'] = params['state'][0]
    return form


def test_http_binding_replay_signed_sync_refresh_revoke_and_restore(system):
    db, tenant, other, user, platform, client, calls, switches = system
    auth = authorization(user, tenant)
    assert client.get(TENANT, headers=authorization(platform)).status_code == 403
    params = redirect_flow(client, auth)
    assert client.get(merchant.CALLBACK, params={**params, 'state': 'wrong'}).status_code == 303
    assert not calls
    callback = client.get(merchant.CALLBACK, params=params)
    assert CODE not in callback.headers['location'] and callback.headers['referrer-policy'] == 'no-referrer'
    assert client.get(merchant.CALLBACK, params=params).status_code == 303
    assert calls == [merchant.EXCHANGE, merchant.INSPECT]
    assert client.get(TENANT, headers=authorization(user, other)).json()['attempt'] == ''
    assert client.post(TENANT+'/confirm', headers=authorization(user, other), json={'merchant_pid': MERCHANT}).status_code == 409
    assert client.get(TENANT, headers=auth).json()['attempt_merchant_tail'] == MERCHANT[-4:]
    assert client.post(TENANT+'/confirm', headers=auth, json={'merchant_pid': PID}).status_code == 422
    confirmed = client.post(TENANT+'/confirm', headers=auth, json={'merchant_pid': MERCHANT})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['status'] == 'active' and ACCESS not in confirmed.text and REFRESH not in confirmed.text
    assert client.post(TENANT+'/confirm', headers=auth, json={'merchant_pid': MERCHANT}).status_code == 409
    set_current_tenant(tenant.id)
    db.expire_all()
    grant = db.get(MerchantGrant, tenant.id)
    conn = cfg.get(db, 'alipay')
    assert conn.enabled and conn.auto_draft and conn.auto_sync
    assert not conn.encrypted_material and ACCESS not in grant.encrypted_tokens
    assert db.scalar(select(TransactionRun).where(TransactionRun.status == 'queued'))
    first = svc.sync(db, conn, '2026-12-08')
    assert (first.status, first.imported) == ('completed', 1), first.message
    record = db.scalar(select(ExternalTransaction))
    assert db.get(models.Voucher, record.voucher_id).status == 'draft'
    assert svc.sync(db, conn, '2026-12-08').duplicate == 1
    grant.access_expires_at = svc.now() - timedelta(seconds=1)
    db.commit()
    assert svc.sync(db, conn, '2026-12-08').status == 'completed'
    assert calls.count(merchant.EXCHANGE) == 2 and grant.access_expires_at > svc.now()
    switches['revoked'] = True
    assert svc.sync(db, conn, '2026-12-08').status == 'failed'
    assert not conn.enabled and grant.status == 'revoked' and not grant.encrypted_tokens
    assert db.scalar(select(TransactionRun).where(TransactionRun.status == 'paused'))
    exported = transaction_backup.export(db)
    assert all(token not in json.dumps(exported) for token in (ACCESS, REFRESH))
    old_connection_id, voucher_id = conn.id, record.voucher_id
    saved = transaction_backup.prepare(db, {'tenant_id': tenant.id, 'tenant_transactions': exported}, tenant.id)
    accounts = {a.code: a for a in db.scalars(select(models.Account))}
    transaction_backup.restore(db, saved, tenant.id, {}, accounts, {voucher_id: db.get(models.Voucher, voucher_id)})
    db.commit()
    assert cfg.get(db,'alipay').id != old_connection_id and not cfg.get(db,'alipay').enabled
    assert db.get(MerchantGrant, tenant.id) is None
    assert db.scalar(select(ExternalTransaction)).voucher_id == voucher_id
    assert client.get(TENANT, headers=auth).json()['status'] == 'reauthorize'


def test_missing_product_and_legacy_migration(system, keys, monkeypatch):
    db, tenant, _, user, _, client, calls, switches = system
    auth = authorization(user, tenant)
    params = redirect_flow(client, auth, state=False)
    switches['scope'] = False
    assert client.get(merchant.CALLBACK, params=params).status_code == 303
    assert client.get(TENANT, headers=auth).json()['attempt'] == 'failed'
    set_current_tenant(tenant.id)
    assert cfg.get(db, 'alipay') is None
    cfg.save(db, 'alipay', {'settings': {'merchant_id': MERCHANT, 'app_id': APP, 'public_origin': ORIGIN,
                                        'owner_name': tenant.name, 'ownership_confirmed': True}}, keys['material'])
    conn = cfg.get(db, 'alipay')
    monkeypatch.setattr(provider, 'call', lambda *args: ({'code': '10000'}, '{}'))
    assert svc.test(db, conn, '2026-12-08')['ok']
    cfg.save(db, 'alipay', dict(expected_revision=conn.revision, enabled=True))
    original = conn.encrypted_material
    switches.update(scope=True, merchant='2088000000000088')
    params = redirect_flow(client, auth, code=CODE+'-wrong')
    assert client.get(merchant.CALLBACK, params=params).status_code == 303
    assert client.post(TENANT+'/confirm', headers=auth, json={'merchant_pid': switches['merchant']}).status_code == 409
    db.refresh(conn)
    assert not merchant.managed(conn) and conn.enabled and conn.encrypted_material == original
    switches['merchant'] = MERCHANT
    params = redirect_flow(client, auth, code=CODE+'-right')
    assert client.get(merchant.CALLBACK, params=params).status_code == 303
    assert not client.get(TENANT, headers=auth).json()['ownership_required']
    assert client.post(TENANT+'/confirm', headers=auth, json={}).status_code == 200
    db.refresh(conn)
    assert merchant.managed(conn) and not conn.encrypted_material and conn.secret_scope is None
    count = calls.count(merchant.EXCHANGE)
    params = redirect_flow(client, auth, code=CODE+'-right')
    assert client.get(merchant.CALLBACK, params=params).status_code == 303
    assert calls.count(merchant.EXCHANGE) == count


def test_self_developed_or_unconfirmed_application_cannot_start(system):
    db,tenant,other,user,platform,client,calls,switches=system
    app=merchant.application(db)
    app.settings_json={k:v for k,v in app.settings_json.items() if k not in {'application_type','funds_bill_delegation_confirmed'}}
    db.commit()
    h=authorization(user,tenant)
    result=client.get(TENANT,headers=h)
    assert result.status_code==200 and not result.json()['available']
    rejected=client.post(TENANT+'/start',headers=h)
    assert rejected.status_code==409 and '第三方应用' in rejected.json()['detail'] and not calls
    payload=dict(app_id=APP,merchant_id=PID,public_origin=ORIGIN,enabled=True,expected_revision=app.revision,reference=None)
    assert client.put(PLATFORM,headers=authorization(platform),json=payload).status_code==409


def test_retire_legacy_preserves_ledger_and_platform_material(system,keys):
    from app.payment_models import PaymentConfig
    db,tenant,other,user,platform,client,calls,switches=system
    before={r.id:r.encrypted_material for r in db.scalars(select(PaymentConfig))}
    set_current_tenant(tenant.id)
    cfg.save(db,'alipay',{'settings':{'merchant_id':MERCHANT,'app_id':APP,'public_origin':ORIGIN,'owner_name':tenant.name,'ownership_confirmed':True}},keys['material'])
    conn=cfg.get(db,'alipay');ident=conn.id;revision=conn.revision
    db.add(TransactionRun(tenant_id=tenant.id,connection_id=ident,status='queued',source='request',period='2026-12-08'))
    db.commit()
    h=authorization(user,tenant)
    endpoint='/api/company/transaction-connections/alipay/retire-legacy'
    assert client.post(endpoint,headers=h,json={'expected_revision':revision+1}).status_code==409
    assert conn.encrypted_material
    assert client.post(endpoint,headers=authorization(platform),json={'expected_revision':revision}).status_code==403
    result=client.post(endpoint,headers=h,json={'expected_revision':revision})
    assert result.status_code==200,result.text
    db.refresh(conn)
    assert conn.id==ident and not conn.encrypted_material and not conn.enabled and not conn.auto_sync
    assert conn.settings_json['access_mode']=='retired_legacy'
    assert db.scalar(select(TransactionRun)).status=='paused'
    assert before=={r.id:r.encrypted_material for r in db.scalars(select(PaymentConfig))}
    assert client.put('/api/company/transaction-connections/alipay',headers=h,json={'expected_revision':conn.revision,'enabled':True}).status_code==409
    assert not calls
