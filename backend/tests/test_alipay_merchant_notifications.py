"""独立应用签名的真实 HTTP 通知；只用合成材料，不调用网关。"""
import json
from urllib.parse import urlencode

import pytest
from sqlalchemy import select

from app import alipay_merchant as merchant, payment_crypto as crypto, transaction_config as cfg
from app.alipay_merchant_models import MerchantGrant
from app.alipay_merchant_notifications import METHOD, PATH
from app.billing_models import ProviderMessage, UserNotice
from app.tenant import set_current_tenant
from app.transaction_models import TransactionRun
from tests.test_alipay_merchant import (system, keys, ledger, authorization, redirect_flow,
                                       APP, MERCHANT, MERCHANT_APP, ACCESS, pem)


def bound(system):
    db, tenant, _, user, _, client, _, _ = system
    auth = authorization(user, tenant)
    params = redirect_flow(client, auth)
    client.get(merchant.CALLBACK, params=params)
    assert client.post('/api/company/transaction-connections/alipay/authorization/confirm',
                       headers=auth, json={'merchant_pid': MERCHANT}).status_code == 200
    set_current_tenant(tenant.id)
    db.expire_all()
    return db, tenant, client


def notification(keys, *, ident='synthetic-cancel-1', changes=None, envelope=None, aes=False):
    biz = dict(app_id=APP, auth_app_id=MERCHANT_APP, user_id=MERCHANT, app_auth_token=ACCESS)
    biz.update(changes or {})
    content = json.dumps(biz, separators=(',', ':'))
    if aes:
        content = crypto.encrypt_aes(content, keys['material']['aes_key'])
    data = dict(app_id=APP, notify_id=ident, msg_method=METHOD, biz_content=content,
                sign_type='RSA2', charset='UTF-8', version='1.1', utc_timestamp='1900000000000')
    data.update(envelope or {})
    signed = '&'.join(f'{k}={v}' for k, v in sorted(data.items()) if k != 'sign_type')
    data['sign'] = crypto.sign(pem(keys['provider']), signed)
    return urlencode(data)


def send(client, body):
    return client.post(PATH, content=body, headers={'Content-Type': 'application/x-www-form-urlencoded'})


def test_signed_cancel_pauses_only_bound_connection_and_redacts_token(system, keys):
    db, tenant, client = bound(system)
    before = len(system[6])
    body = notification(keys)
    result = send(client, body)
    assert result.status_code == 200 and result.text == 'success'
    assert 'no-store' in result.headers['cache-control']
    set_current_tenant(tenant.id)
    db.expire_all()
    grant = db.get(MerchantGrant, tenant.id)
    assert grant.status == 'revoked' and not grant.encrypted_tokens
    assert not cfg.get(db, 'alipay').enabled
    assert all(r.status == 'paused' for r in db.scalars(select(TransactionRun)))
    notices = list(db.scalars(select(UserNotice)))
    count = len(notices)
    assert count > 0
    row = db.scalar(select(ProviderMessage))
    assert row.state == 'routed' and row.tenant_id == tenant.id
    assert ACCESS not in json.dumps(crypto.unseal(row.encrypted_payload))
    assert send(client, body).text == 'success'
    set_current_tenant(tenant.id)
    assert len(list(db.scalars(select(ProviderMessage)))) == 1
    assert len(list(db.scalars(select(UserNotice)))) == count
    assert len(system[6]) == before  # 通知处理绝不触发网关请求


@pytest.mark.parametrize('changes', [
    {'user_id': '2088000000000088'}, {'auth_app_id': '2021000000000088'},
    {'app_auth_token': 'synthetic-access-newer-0123456789'},
])
def test_foreign_or_old_cancel_never_revokes_current_grant(system, keys, changes):
    db, tenant, client = bound(system)
    assert send(client, notification(keys, changes=changes)).status_code == 200
    set_current_tenant(tenant.id)
    db.expire_all()
    assert db.get(MerchantGrant, tenant.id).status == 'active'
    assert cfg.get(db, 'alipay').enabled
    assert db.scalar(select(ProviderMessage)).state == 'ignored'


@pytest.mark.parametrize('mode', ['bad-signature', 'wrong-app', 'wrong-biz-app', 'duplicate', 'oversize', 'unknown', 'mixed-service', 'mixed-unicode'])
def test_untrusted_or_invalid_notifications_fail_without_changes(system, keys, mode):
    db, tenant, client = bound(system)
    body = notification(keys)
    if mode == 'bad-signature': body += '&sign=bad'
    elif mode == 'wrong-app': body = notification(keys, envelope={'app_id': '2021000000000099'})
    elif mode == 'wrong-biz-app': body = notification(keys, changes={'app_id': '2021000000000099'})
    elif mode == 'duplicate': body += '&app_id=' + APP
    elif mode == 'oversize': body = 'x' * 65537
    elif mode == 'unknown': body = notification(keys, envelope={'msg_method': 'alipay.fund.trans.order.changed'})
    elif mode == 'mixed-service': body = notification(keys, envelope={'service': 'alipay.service.check'})
    elif mode == 'mixed-unicode': body = notification(keys, changes={'note': '混合报文'}, envelope={'service': 'alipay.service.check'})
    assert send(client, body).status_code == 400
    set_current_tenant(tenant.id)
    db.expire_all()
    assert db.get(MerchantGrant, tenant.id).status == 'active'
    assert cfg.get(db, 'alipay').enabled
    assert not db.scalar(select(ProviderMessage))


def test_conflicting_replay_rejected_and_aes_cancel_supported(system, keys):
    db, tenant, client = bound(system)
    app = merchant.application(db)
    app.settings_json = {**app.settings_json, 'encryption_mode': 'AES'}
    db.commit()
    assert send(client, notification(keys, aes=True)).status_code == 200
    assert send(client, notification(keys, changes={'user_id': '2088000000000088'}, aes=True)).status_code == 400


def test_busy_connection_returns_retry_then_processes_same_notice(system, keys):
    from datetime import timedelta
    db, tenant, client = bound(system)
    conn = cfg.get(db, 'alipay')
    conn.lease_until = merchant.svc.now() + timedelta(minutes=1)
    db.commit()
    body = notification(keys)
    assert send(client, body).status_code == 400
    set_current_tenant(tenant.id)
    db.expire_all()
    assert db.get(MerchantGrant, tenant.id).status == 'active'
    conn = cfg.get(db, 'alipay')
    conn.lease_until = None
    db.commit()
    assert send(client, body).status_code == 200
