"""第三方应用专用 FROM 入口；不复用运营方收款证书或修改支付权益。"""
import hashlib
import json
import re
import secrets
from urllib.parse import parse_qsl

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import alipay_merchant as merchant, payment_crypto as crypto
from .billing_models import ProviderMessage
from .tenant import get_current_tenant, set_current_tenant
from .transaction_models import TransactionConnection

PATH = '/api/alipay/merchant-authorization/messages'
METHOD = 'alipay.open.auth.appauth.cancelled'


def receive(db, raw):
    previous_tenant = get_current_tenant()
    set_current_tenant(None)
    try:
        pairs = parse_qsl(raw.decode('utf-8'), keep_blank_values=True, max_num_fields=100)
        data = dict(pairs)
        if len(data) != len(pairs) or 'service' in data or data.get('msg_method') != METHOD:
            raise ValueError()
        ident = data.get('notify_id', '')
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', ident):
            raise ValueError()
        app = merchant.application(db)
        if not app or data.get('app_id') != app.settings_json['app_id']:
            raise ValueError()
        identity, material = merchant.app_credentials(db, app)
        if not identity.validation['ready']:
            raise ValueError()
        merchant.gateway.alipay_notify(identity, material, data)
        content = data.get('biz_content', '')
        if not content.lstrip().startswith('{'):
            if identity.encryption_mode != 'AES':
                raise ValueError()
            content = crypto.decrypt_aes(content, material['aes_key'])
        biz = crypto.json_unique(content)
        if (not isinstance(biz, dict) or not all(isinstance(biz.get(k), str) for k in
                ('app_id', 'user_id', 'auth_app_id', 'app_auth_token')) or biz.get('app_id') != identity.app_id
                or not merchant.PID.fullmatch(str(biz.get('user_id', '')))
                or not merchant.APP_ID.fullmatch(str(biz.get('auth_app_id', '')))
                or not merchant.OPAQUE.fullmatch(str(biz.get('app_auth_token', '')))):
            raise ValueError()
        digest = hashlib.sha256(json.dumps(biz, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        old = db.scalar(select(ProviderMessage).where(
            ProviderMessage.app_id == identity.app_id, ProviderMessage.notify_id == ident))
        if old:
            if old.digest != digest:
                raise ValueError()
            return True
        merchant.svc.lock(db)
        candidate = db.scalar(select(merchant.MerchantGrant).where(
            merchant.MerchantGrant.merchant_id == biz['user_id'],
            merchant.MerchantGrant.merchant_app_id == biz['auth_app_id']))
        grant = conn = None
        if candidate:
            # 与同步/重新授权保持连接先行的锁顺序，随后重载当前令牌。
            conn = merchant.lock_connection(db, db.get(TransactionConnection, candidate.connection_id))
            grant = db.scalar(select(merchant.MerchantGrant).where(
                merchant.MerchantGrant.tenant_id == candidate.tenant_id).with_for_update()
                .execution_options(populate_existing=True))
        matched = False
        if (grant and conn and conn.tenant_id == grant.tenant_id
                and grant.connection_id == conn.id and merchant.managed(conn)
                and grant.app_revision == app.revision and grant.status == 'active'
                and grant.merchant_id == biz['user_id'] and grant.merchant_app_id == biz['auth_app_id']):
            purpose = f'{conn.id}:{grant.app_revision}:{grant.merchant_id}:{grant.merchant_app_id}'
            tokens = merchant.scoped_secret(grant.tenant_id, purpose, ciphertext=grant.encrypted_tokens)
            matched = secrets.compare_digest(tokens['app_auth_token'], biz['app_auth_token'])
        # 审计不保留原始 token。旧授权的延迟通知不能影响重新授权后的连接。
        row = ProviderMessage(app_id=identity.app_id, notify_id=ident, method=METHOD, digest=digest,
                              encrypted_payload=crypto.seal({k: biz[k] for k in ('app_id', 'auth_app_id', 'user_id')}),
                              state='routed' if matched else 'ignored',
                              tenant_id=grant.tenant_id if matched else None,
                              result='当前商家授权已取消，查询与排队任务已暂停' if matched else '未匹配当前有效授权；未改变连接或账务')
        db.add(row)
        db.flush()
        if matched:
            merchant.pause(db, grant, conn, 'revoked', '支付宝通知当前商家授权已取消，请重新扫码授权')
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        old = db.scalar(select(ProviderMessage).where(
            ProviderMessage.app_id == data.get('app_id'), ProviderMessage.notify_id == data.get('notify_id')))
        return bool(old and old.digest == digest)
    except (ValueError, KeyError, TypeError, HTTPException, merchant.gateway.PaymentError):
        db.rollback()
        return False
    finally:
        set_current_tenant(previous_tenant)
