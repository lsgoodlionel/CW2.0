"""支付宝企业商家授权、归属核验及唯一的代理资金账单通道。"""
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta
from types import SimpleNamespace

from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from . import models, payment_config, payment_crypto, payment_providers as gateway
from . import transaction_config as cfg, transaction_service as svc
from .alipay_merchant_models import MerchantApplication, MerchantAttempt, MerchantGrant
from .payment_models import PaymentConfig
from .tenant import get_current_tenant
from .transaction_models import TransactionConnection, TransactionDocument, TransactionRun, TransactionStatement

CALLBACK = '/api/alipay/merchant-authorization/callback'
TENANT_PATH = '/settings/transactions'
COOKIE = '__Host-cw-alipay-merchant'
MODE = 'alipay_merchant'
BILL = 'alipay.data.dataservice.bill.downloadurl.query'
EXCHANGE = 'alipay.open.auth.token.app'
INSPECT = 'alipay.open.auth.token.app.query'
MATERIALS = {'private_key', 'aes_key', 'app_cert', 'alipay_cert', 'root_cert', 'alipay_public_key'}
NOT_AUTHORIZED = {'isv.invalid-app-auth-token', 'aop.invalid-app-auth-token',
                  'isv.app-auth-token-expired', 'isv.app-auth-token-not-exist', 'aop.invalid-auth-token'}
PID = re.compile(r'2088[0-9]{12}')
APP_ID = re.compile(r'[0-9]{16,32}')
OPAQUE = re.compile(r'[A-Za-z0-9_.~-]{16,256}')
LONG_LIVED = datetime(9999, 12, 31)  # 官方 expires_in 已作废；每次代调用仍查询授权状态。


class GrantRejected(gateway.PaymentError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def managed(conn):
    return conn.settings_json.get('access_mode') == MODE


def scoped_secret(tenant_id, purpose, data=None, *, ciphertext=None):
    # 使用独立用途、租户和授权上下文；密文互换时无法解出相邻授权。
    vault = cfg.vault(f'{tenant_id}:{purpose}')
    if ciphertext is None:
        return vault.encrypt(json.dumps(data, separators=(',', ':')).encode()).decode()
    try:
        return json.loads(vault.decrypt(ciphertext.encode()))
    except (InvalidToken, ValueError, TypeError):
        raise GrantRejected('reauthorize', '授权材料无法校验，请重新扫码') from None


def application(db, *, locked=False):
    query = select(MerchantApplication).where(MerchantApplication.id == 1)
    if locked:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def app_credentials(db, app):
    fields = {key: value for key, value in app.settings_json.items() if key != 'reference'}
    identity = SimpleNamespace(provider='alipay', environment='production', **fields)
    reference = app.settings_json.get('reference')
    if reference:
        source = db.get(PaymentConfig, reference)
        if not source or source.provider != 'alipay' or source.environment != 'production' or source.app_id != identity.app_id:
            raise HTTPException(409, '引用的运营方支付宝配置版本与第三方应用不一致')
        identity.signing_mode = source.signing_mode
        identity.encryption_mode = source.encryption_mode
        material = payment_crypto.unseal(source.encrypted_material)
    else:
        material = payment_crypto.unseal(app.encrypted_material)
    identity.validation = payment_config.validate(identity, material)
    return identity, material


def application_issue(app):
    if not app or not app.enabled:
        return '平台服务商第三方应用尚未开放，请联系平台管理员'
    if app.settings_json.get('application_type') != 'third_party' or app.settings_json.get('funds_bill_delegation_confirmed') is not True:
        return ('平台尚未确认服务商第三方应用及资金账单代调用资格。支付宝提示“应用不能作为被授权方授权”时，'
                '请在开放平台创建并上线第三方应用，不能用自研收款应用代替；无需申请个人手机号权限。')
    return ''


def app_public(db, app):
    if not app:
        return None
    try:
        identity, material = app_credentials(db, app)
        validation = identity.validation
    except HTTPException:
        validation = {'ready': False, 'checks': [{'label': '配置材料', 'ok': False, 'message': '当前配置材料不可用'}]}
        material = {}
    return dict(revision=app.revision, enabled=app.enabled, authorization_issue=application_issue(app), **app.settings_json,
                callback_url=app.settings_json['public_origin'] + CALLBACK,
                message_gateway_url=app.settings_json['public_origin'] + '/api/alipay/merchant-authorization/messages',
                validation=validation, material_status={key: bool(value) for key, value in material.items()})


def save_application(db, values, updates):
    svc.lock(db)
    app = application(db, locked=True)
    if values.pop('expected_revision') != (app.revision if app else None):
        raise HTTPException(409, '平台应用配置已更新，请刷新后再保存')
    if not APP_ID.fullmatch(values['app_id']) or not PID.fullmatch(values['merchant_id']):
        raise HTTPException(422, '请填写服务商第三方应用 AppID 和平台运营方 PID')
    try:
        values['public_origin'] = payment_config.origin(values['public_origin'])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if values['reference'] and updates:
        raise HTTPException(422, '使用已保存的应用版本时，无需另传材料')
    if set(updates) - MATERIALS or any(len(value) > 64000 for value in updates.values()):
        raise HTTPException(422, '请使用支持的支付宝材料，单份最多64KB')
    same_app = app and app.settings_json['app_id'] == values['app_id'] and not app.settings_json.get('reference')
    previous = {}
    if same_app and not values['reference']:
        try:
            previous = payment_crypto.unseal(app.encrypted_material)
        except HTTPException:
            if not updates:
                raise
    material = {**previous, **{key: value.strip() for key, value in updates.items() if value.strip()}}
    enabled = values.pop('enabled')
    if app is None:
        app = MerchantApplication(id=1)
        db.add(app)
    app.revision = secrets.token_hex(16)
    app.enabled = enabled
    app.settings_json = values
    app.encrypted_material = '' if values['reference'] or not material else payment_crypto.seal(material)
    identity, _ = app_credentials(db, app)
    if enabled and application_issue(app):
        raise HTTPException(409, application_issue(app))
    if enabled and not identity.validation['ready']:
        raise HTTPException(409, '第三方应用材料校验未通过')
    result = app_public(db, app)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, '平台应用配置已由其他会话创建，请刷新后再试') from None
    return result


def start(db, actor_id):
    company = cfg.company(db)
    app = application(db)
    if application_issue(app):
        raise HTTPException(409, application_issue(app))
    identity, _ = app_credentials(db, app)
    if not identity.validation['ready']:
        raise HTTPException(409, '平台第三方应用待重新校验，请联系平台管理员')
    opaque = secrets.token_urlsafe(32)
    now = svc.now()
    db.execute(update(MerchantAttempt).where(
        MerchantAttempt.tenant_id == company.tenant_id,
        MerchantAttempt.actor_id == actor_id,
        MerchantAttempt.status.in_(('waiting', 'processing', 'pending', 'failed')),
    ).values(status='cancelled', encrypted_result=''))
    conn = cfg.get(db, 'alipay')
    db.add(MerchantAttempt(
        id=hashlib.sha256(opaque.encode()).hexdigest(), actor_id=actor_id, tenant_id=company.tenant_id,
        app_revision=app.revision, company_fingerprint=cfg.company_stamp(company),
        connection_stamp=connection_stamp(conn), expires_at=now + timedelta(minutes=10),
    ))
    db.commit()
    return identity, opaque


def connection_stamp(conn):
    return svc.digest([conn.id, conn.revision, cfg.signature(conn)]) if conn else ''


def attempt_by_cookie(db, cookie, *, locked=False):
    if not cookie or not OPAQUE.fullmatch(cookie):
        return None
    query = select(MerchantAttempt).where(MerchantAttempt.id == hashlib.sha256(cookie.encode()).hexdigest())
    if locked:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def authorization_call(identity, material, method, payload):
    if method not in {EXCHANGE, INSPECT}:
        raise ValueError('Not an authorization endpoint')
    # 官方这两个 Request.needEncrypt=false；仅授权请求采用该接口默认，业务配置不变。
    request_identity = SimpleNamespace(**{**vars(identity), 'encryption_mode': 'none'})
    return gateway.alipay_call(request_identity, material, method, payload)


def exchange(identity, material, *, code=None, refresh=None):
    payload = {'grant_type': 'authorization_code', 'code': code} if code else {
        'grant_type': 'refresh_token', 'refresh_token': refresh,
    }
    result = authorization_call(identity, material, EXCHANGE, payload)
    if result.get('code') != '10000':
        raise GrantRejected('reauthorize', '支付宝未签发有效授权，请核对服务商应用权限后重新扫码')
    if 'tokens' in result:
        batch = result['tokens']
        if not isinstance(batch, list) or len(batch) != 1 or not isinstance(batch[0], dict):
            raise GrantRejected('reauthorize', '授权返回多个或无明确应用，请选择单个本企业应用重新授权')
        # 官方响应模型在两层定义了相同字段，但没有规定冲突时的优先级。
        # 仅接受与单条记录一致的外层副本，授权材料始终取自完整的内层记录。
        entry = batch[0]
        fields = ('app_auth_token', 'app_refresh_token', 'user_id', 'auth_app_id')
        conflict = any(result.get(field) not in (None, '') and result[field] != entry.get(field)
                       for field in fields)
        outer_lifetime = result.get('re_expires_in')
        if conflict or (outer_lifetime not in (None, '')
                        and str(outer_lifetime) != str(entry.get('re_expires_in'))):
            raise GrantRejected('reauthorize', '支付宝授权响应中的商户、令牌或刷新有效期字段不一致，已停止接入')
        result = entry
    tokens = {'app_auth_token': result.get('app_auth_token'),
              'app_refresh_token': '' if result.get('app_refresh_token') is None else result['app_refresh_token']}
    merchant = result.get('user_id', '')
    merchant_app = result.get('auth_app_id', '')
    try:
        if (not isinstance(tokens['app_auth_token'], str) or not OPAQUE.fullmatch(tokens['app_auth_token'])
                or not isinstance(tokens['app_refresh_token'], str)
                or (tokens['app_refresh_token'] and not OPAQUE.fullmatch(tokens['app_refresh_token']))):
            raise ValueError()
        if not PID.fullmatch(merchant) or not APP_ID.fullmatch(merchant_app):
            raise ValueError()
        refresh_lifetime = str(0 if result.get('re_expires_in') is None else result['re_expires_in'])
        if not re.fullmatch(r'[0-9]{1,10}', refresh_lifetime):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise GrantRejected('reauthorize', '支付宝授权响应缺少可核验的商户身份或令牌有效期') from None
    return dict(tokens=tokens, merchant_id=merchant, merchant_app_id=merchant_app,
                expires=None, refresh_expires=int(refresh_lifetime))


def inspect_grant(identity, material, result):
    response = authorization_call(identity, material, INSPECT, {'app_auth_token': result['tokens']['app_auth_token']})
    if response.get('sub_code') in NOT_AUTHORIZED or response.get('status') == 'invalid':
        raise GrantRejected('revoked', '支付宝授权已撤销或失效，请在商家平台核对后重新扫码')
    if response.get('code') != '10000' or response.get('status') != 'valid':
        raise GrantRejected('reauthorize', '支付宝未确认应用授权状态，已暂停账务查询')
    if (response.get('user_id'), response.get('auth_app_id')) != (result['merchant_id'], result['merchant_app_id']):
        raise GrantRejected('reauthorize', '支付宝商户身份与授权记录不一致，已暂停账务查询')
    methods = response.get('auth_methods')
    if isinstance(methods, str):
        methods = methods.split(',')
    if not isinstance(methods, list) or BILL not in {m.strip(' "\t\n') for m in methods if isinstance(m, str)}:
        raise GrantRejected('reauthorize', '该授权未覆盖支付宝资金账单下载，请核对第三方应用产品签约与商家授权范围')


def capture_result(db, cookie, code, app_id, state):
    if not cookie or not OPAQUE.fullmatch(cookie):
        return 'browser_missing'
    if state is not None and not secrets.compare_digest(cookie, state):
        return 'state_mismatch'
    if not code or not OPAQUE.fullmatch(code):
        return 'code_invalid'
    svc.lock(db)
    attempt = attempt_by_cookie(db, cookie, locked=True)
    app = application(db)
    if not attempt:
        return 'attempt_missing'
    if attempt.expires_at <= svc.now():
        return 'attempt_expired'
    if attempt.status != 'waiting':
        return 'attempt_used'
    if not app or not app.enabled or app.revision != attempt.app_revision:
        return 'application_changed'
    if app_id != app.settings_json['app_id']:
        return 'application_mismatch'
    attempt.code_digest = hashlib.sha256(code.encode()).hexdigest()
    attempt.status = 'processing'
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return 'code_replayed'
    try:
        identity, material = app_credentials(db, app)
        if not identity.validation['ready']:
            raise GrantRejected('reauthorize', '平台第三方应用待校验')
        result = exchange(identity, material, code=code)
        inspect_grant(identity, material, result)
        result['issued_at'] = svc.now().isoformat()
        encrypted_result = scoped_secret(attempt.tenant_id, attempt.id, result)
        changes = dict(status='pending', encrypted_result=encrypted_result)
    except GrantRejected as exc:
        changes = dict(status='failed', message=str(exc))
    except (gateway.PaymentError, HTTPException):
        changes = dict(status='failed', message='授权验证未完成，请核对平台应用配置并重新扫码')
    db.execute(update(MerchantAttempt).where(MerchantAttempt.id == attempt.id, MerchantAttempt.status == 'processing',
                                            MerchantAttempt.expires_at > svc.now()).values(**changes))
    db.commit()
    return 'pending' if changes['status'] == 'pending' else 'verification_failed'


def capture(db, cookie, code, app_id, state):
    return capture_result(db, cookie, code, app_id, state) in {'pending', 'verification_failed'}


def grant_for(db, tenant_id):
    return db.scalar(select(MerchantGrant).where(MerchantGrant.tenant_id == tenant_id))


def pause(db, grant, conn, status, message):
    grant.status = status
    grant.message = message
    grant.encrypted_tokens = ''
    conn.enabled = False
    conn.validation = {'ok': False, 'message': message}
    for run in db.scalars(select(TransactionRun).where(
        TransactionRun.connection_id == conn.id, TransactionRun.status == 'queued',
    )):
        run.status = 'paused'
        run.message = message
        run.finished_at = svc.now()
    for doc in db.scalars(select(TransactionDocument).where(
        TransactionDocument.connection_id == conn.id, TransactionDocument.state.in_(('queued', 'awaiting')),
    )):
        doc.state = 'paused'
        doc.next_attempt_at = None
        doc.message = message
    from . import billing_notifications, mail_service
    app = application(db)
    link = app.settings_json['public_origin'] + TENANT_PATH if app else ''
    event = f'alipay-merchant:{grant.confirmed_at.isoformat()}:{grant.tenant_id}:{status}'
    billing_notifications.emit(db, event, '企业支付宝授权需处理', message, grant.tenant_id,
                               send_email=False, link=TENANT_PATH)
    with db.begin_nested():
        try:
            mail_service.notify(db, 'merchant_authorization', event,
                                grant.tenant_id, {'result': message, 'link': link})
        except HTTPException:
            pass


def status(db, actor_id, cookie):
    tid = get_current_tenant()
    app = application(db)
    grant = grant_for(db, tid)
    try:
        owner = cfg.company(db)
    except HTTPException:
        return dict(available=False, status='unlinked', company='', merchant_tail='', products=[], enabled=False,
                    attempt='', last_sync_at=None, message='请先在企业信息中完善本企业名称和税号')
    conn = cfg.get(db, 'alipay')
    attempt = attempt_by_cookie(db, cookie)
    result = dict(available=not bool(application_issue(app)), status='unlinked', company=owner.name,
                  merchant_tail='', products=[], message=application_issue(app), attempt='', last_sync_at=conn.last_sync_at if conn else None,
                  enabled=bool(conn and conn.enabled and managed(conn)))
    if grant:
        result.update(status=grant.status, merchant_tail=grant.merchant_id[-4:], message=grant.message,
                      products=['支付宝资金账单'] if grant.status == 'active' else [])
        if grant.status == 'active' and (not app or not app.enabled or app.revision != grant.app_revision
                                        or cfg.company_stamp(owner) != grant.company_fingerprint
                                        or (grant.access_expires_at <= svc.now() and grant.refresh_expires_at <= svc.now())):
            result.update(status='reauthorize', enabled=False, products=[],
                          message='应用版本、企业身份或授权有效期已变化，请重新扫码')
    elif conn and managed(conn):
        result.update(status='reauthorize', message='恢复后的连接须由本企业重新扫码授权')
    if attempt and attempt.tenant_id == tid and attempt.actor_id == actor_id and attempt.expires_at > svc.now():
        result['attempt'] = attempt.status
        if attempt.status == 'pending':
            try:
                pid = scoped_secret(tid, attempt.id, ciphertext=attempt.encrypted_result)['merchant_id']
                result['attempt_merchant_tail'] = pid[-4:]
                result['ownership_required'] = not legacy_owner_matches(conn, owner, pid)
            except GrantRejected as exc:
                result.update(attempt='failed', message=str(exc))
        if attempt.status == 'failed':
            result['message'] = attempt.message
    return result


def lock_connection(db, conn):
    if not conn:
        return None
    conn = db.scalar(select(TransactionConnection).where(TransactionConnection.id == conn.id)
                     .with_for_update().execution_options(populate_existing=True))
    if conn.lease_until and conn.lease_until > svc.now():
        raise HTTPException(409, '账单同步正在处理，请结束后再维护授权')
    if db.scalar(select(TransactionDocument.id).where(
        TransactionDocument.connection_id == conn.id, TransactionDocument.lease_until > svc.now(),
    ).limit(1)):
        raise HTTPException(409, '正在取得官方凭据，请结束后再维护授权')
    return conn


def legacy_owner_matches(conn, owner, pid):
    return bool(conn and conn.settings_json.get('ownership_confirmed')
                and conn.settings_json.get('owner_name') == owner.name
                and conn.company_fingerprint == cfg.company_stamp(owner)
                and conn.verified_fingerprint == cfg.signature(conn)
                and conn.settings_json.get('merchant_id') == pid)


def verified_operator_ledger(db, conn, owner, pid):
    # 仅运营企业自己的已核验历史连接可迁移；不能把运营方钱包引入其他企业。
    from .billing_aftercare import config
    operator = config(db, 'operator')
    return bool(legacy_owner_matches(conn, owner, pid)
                and owner.name.strip() == str(operator.get('company_name', '')).strip()
                and owner.tax_number.strip().upper()
                and owner.tax_number.strip().upper() == str(operator.get('credit_code', '')).strip().upper())


def confirm(db, actor_id, cookie, entered_pid):
    from . import subscription
    svc.lock(db)
    owner = cfg.company(db)
    tid = owner.tenant_id
    app = application(db, locked=True)
    attempt = attempt_by_cookie(db, cookie, locked=True)
    if not attempt or attempt.tenant_id != tid or attempt.actor_id != actor_id or attempt.status != 'pending' or attempt.expires_at <= svc.now():
        raise HTTPException(409, '本浏览器没有当前管理员可确认的新授权，请重新扫码')
    if not app or not app.enabled or app.revision != attempt.app_revision or cfg.company_stamp(owner) != attempt.company_fingerprint:
        raise HTTPException(409, '企业信息或平台应用已变化，请重新扫码')
    conn = lock_connection(db, cfg.get(db, 'alipay'))
    if connection_stamp(conn) != attempt.connection_stamp:
        raise HTTPException(409, '交易连接在扫码期间已变化，请重新扫码')
    result = scoped_secret(tid, attempt.id, ciphertext=attempt.encrypted_result)
    pid = result['merchant_id']
    if (pid in {app.settings_json['merchant_id'], getattr(payment_config.get_current(db, 'alipay'), 'merchant_id', None)}
            and not verified_operator_ledger(db, conn, owner, pid)):
        raise HTTPException(409, '平台运营方支付账户不能作为租户商家授权')
    if conn and conn.settings_json.get('merchant_id') and conn.settings_json['merchant_id'] != pid:
        raise HTTPException(409, '授权商户与历史连接不同，请核对后重新扫码，原连接和原件已保留')
    if not legacy_owner_matches(conn, owner, pid) and entered_pid != pid:
        raise HTTPException(422, '请从本企业支付宝商家平台核对企业认证和完整商户 PID，再确认归属')
    if conn and not conn.settings_json.get('merchant_id') and db.scalar(select(TransactionStatement.id).where(
        TransactionStatement.connection_id == conn.id,
    ).limit(1)):
        raise HTTPException(409, '历史账单所属账户未明确，请先处理存量归属')
    if subscription.usable_reason(db.get(models.Tenant, tid)):
        raise HTTPException(409, '当前企业订阅不可用，授权接入已暂停')
    settings, rules = cfg.defaults(db, 'alipay')
    if conn:
        settings.update(conn.settings_json)
    funds = svc.account(db, settings.get('funds_account_id'))
    if not funds or funds.category != 'asset':
        raise HTTPException(409, '请在高级设置中绑定启用的支付宝余额资产科目，保存后重新扫码')
    if conn is None:
        conn = TransactionConnection(tenant_id=tid, provider='alipay', rules=rules)
        db.add(conn)
    conn.settings_json = {**settings, 'access_mode': MODE, 'merchant_id': pid, 'owner_name': owner.name,
                          'ownership_confirmed': True, 'sync_mode': 'bill', 'app_id': app.settings_json['app_id']}
    # 新授权已核验同一商户后才替换认证方式；不删除历史账单/流水/凭证。
    conn.encrypted_material = ''
    conn.secret_scope = None
    conn.company_fingerprint = attempt.company_fingerprint
    conn.revision = (conn.revision or 0) + 1
    conn.enabled = conn.auto_sync = conn.auto_draft = True
    conn.validation = {'ok': True, 'message': '已验签核对商户授权及资金账单权限', 'at': svc.now().isoformat()}
    grant = grant_for(db, tid)
    if grant and grant.merchant_id != pid:
        raise HTTPException(409, '无法更换已绑定的商户身份，请保留原连接并联系平台核对')
    issued_at = datetime.fromisoformat(result['issued_at'])
    if result['expires'] is not None and issued_at + timedelta(seconds=result['expires']) <= svc.now():
        raise HTTPException(409, '授权窗口已过期，请重新扫码')
    try:
        db.flush()
        conn.verified_fingerprint = cfg.signature(conn)
        if grant is None:
            grant = MerchantGrant(tenant_id=tid, merchant_id=pid)
            db.add(grant)
        grant.connection_id = conn.id
        grant.app_revision = app.revision
        grant.merchant_app_id = result['merchant_app_id']
        grant.company_fingerprint = conn.company_fingerprint
        grant.confirmed_by = actor_id
        grant.confirmed_at = svc.now()
        grant.status = 'active'
        grant.message = '已授权资金日账单（T+1）；已安排昨日账单，生成后按规则建立待复核草稿，当日付款/退款需等次日账单'
        write_tokens(grant, result, issued_at)
        attempt.encrypted_result = ''
        attempt.status = 'confirmed'
        initial = (svc.today() - timedelta(days=1)).isoformat()
        queued = db.scalar(select(TransactionRun).where(
            TransactionRun.connection_id == conn.id, TransactionRun.period == initial,
            TransactionRun.status == 'queued', TransactionRun.source == 'request',
        ).limit(1))
        if not queued:
            db.add(TransactionRun(tenant_id=tid, connection_id=conn.id, period=initial, source='request',
                                  status='queued', message='商家授权已核验，等待同步昨日资金账单'))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, '该商户已绑定，或连接已由其他会话建立，请核对企业归属') from None
    return status(db, actor_id, cookie)


def write_tokens(grant, result, issued_at):
    purpose = f'{grant.connection_id}:{grant.app_revision}:{grant.merchant_id}:{grant.merchant_app_id}'
    grant.encrypted_tokens = scoped_secret(grant.tenant_id, purpose, result['tokens'])
    grant.access_expires_at = LONG_LIVED if result['expires'] is None else issued_at + timedelta(seconds=result['expires'])
    grant.refresh_expires_at = issued_at + timedelta(seconds=result['refresh_expires'])


def disconnect(db):
    svc.lock(db)
    conn = lock_connection(db, cfg.get(db, 'alipay'))
    grant = grant_for(db, get_current_tenant())
    if not grant or not conn or grant.connection_id != conn.id:
        raise HTTPException(404, '未找到本企业的支付宝商家授权')
    if grant.status != 'revoked':
        pause(db, grant, conn, 'revoked', '本系统已停用商家授权。若需解除支付宝侧权限，请打开商家平台的服务商授权管理。')
    db.execute(update(MerchantAttempt).where(MerchantAttempt.tenant_id == conn.tenant_id)
               .values(status='cancelled', encrypted_result=''))
    db.commit()


def bound_grant(db, conn):
    grant = grant_for(db, conn.tenant_id)
    app = application(db)
    if (not grant or grant.connection_id != conn.id or grant.status != 'active' or not app or not app.enabled
            or grant.app_revision != app.revision or grant.company_fingerprint != conn.company_fingerprint
            or grant.merchant_id != conn.settings_json['merchant_id'] or app.settings_json['app_id'] != conn.settings_json['app_id']):
        raise HTTPException(409, '企业商家授权或平台应用版本已失效，请重新扫码')
    return grant, app


def enforce_current_binding(db, conn):
    if not managed(conn):
        return True
    try:
        bound_grant(db, conn)
        if cfg.company_stamp(cfg.company(db)) == conn.company_fingerprint:
            return True
    except HTTPException:
        pass
    svc.lock(db)
    try:
        conn = lock_connection(db, conn)
    except HTTPException:
        return False
    grant = grant_for(db, conn.tenant_id)
    if grant and grant.status == 'active':
        try:
            bound_grant(db, conn)
            if cfg.company_stamp(cfg.company(db)) == conn.company_fingerprint:
                return True
        except HTTPException:
            pass
        pause(db,grant,conn,'reauthorize','企业资料或平台应用版本已变化，自动同步已暂停，请重新扫码')
    else:
        conn.enabled = False
    db.commit()
    return False


def verified_credentials(db, conn):
    # 调用方已持有连接行锁和 PostgreSQL/SQLite 写事务；刷新与新密文同时提交。
    grant, app = bound_grant(db, conn)
    try:
        identity, material = app_credentials(db, app)
        if not identity.validation['ready']:
            raise GrantRejected('reauthorize', '平台第三方应用配置不可用，请重新核验')
        purpose = f'{grant.connection_id}:{grant.app_revision}:{grant.merchant_id}:{grant.merchant_app_id}'
        tokens = scoped_secret(grant.tenant_id, purpose, ciphertext=grant.encrypted_tokens)
        result = dict(tokens=tokens, merchant_id=grant.merchant_id, merchant_app_id=grant.merchant_app_id)
        if grant.access_expires_at <= svc.now() + timedelta(minutes=5):
            if grant.refresh_expires_at <= svc.now():
                raise GrantRejected('reauthorize', '支付宝授权续期已过期，请重新扫码')
            refreshed = exchange(identity, material, refresh=tokens['app_refresh_token'])
            if (refreshed['merchant_id'], refreshed['merchant_app_id']) != (grant.merchant_id, grant.merchant_app_id):
                raise GrantRejected('reauthorize', '支付宝续期返回不同商户身份，已停止查询')
            inspect_grant(identity, material, refreshed)
            write_tokens(grant, refreshed, svc.now())
            result = refreshed
        else:
            inspect_grant(identity, material, result)
    except GrantRejected as exc:
        pause(db, grant, conn, exc.status, str(exc))
        db.commit()
        raise HTTPException(409, str(exc)) from None
    except HTTPException:
        raise
    except gateway.PaymentError:
        raise HTTPException(503, '支付宝授权状态查询暂未完成，请稍后核对连接状态') from None
    identity.merchant_id = grant.merchant_id
    identity.app_auth_token = result['tokens']['app_auth_token']
    return identity, material
