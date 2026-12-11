"""企业自己的交易接入配置；不读取或复用平台套餐支付密文。"""
import base64
import hashlib
import json
from types import SimpleNamespace
from datetime import datetime,timezone
import re
from urllib.parse import urlsplit
from fastapi import HTTPException
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from . import models, payment_config, payment_crypto
from .config import settings
from .transaction_models import TransactionConnection,TransactionRun
from .tenant import get_current_tenant, tenant_get

PROVIDERS={'alipay':'支付宝','wechat':'微信支付（预设）','bank':'银行直连（预设）','other':'其他支付方式（预设）'}

def vault(tid):
    payment_crypto.vault()  # 同一强度要求，不使用平台支付的加密用途密钥。
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('cw-tenant-transactions-v1:'+str(tid)+':'+settings.auth_secret).encode()).digest()))

def seal(tid,material):return vault(tid).encrypt(json.dumps(material,ensure_ascii=False).encode()).decode()
def unseal(conn):
    if conn.secret_scope is not None and conn.secret_scope!=conn.tenant_id:
        raise HTTPException(409,'交易材料属于另一租户的加密范围，请在当前企业重新上传；禁止跨企业解密复用')
    try:return json.loads(vault(conn.secret_scope or conn.tenant_id).decrypt(conn.encrypted_material.encode())) if conn.encrypted_material else {}
    except (InvalidToken,ValueError,TypeError):raise HTTPException(409,'交易接入材料无法解密，请恢复原AUTH_SECRET或重新上传；连接保持停用') from None

def company(db):
    row=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==get_current_tenant()).order_by(models.CompanyInfo.id))
    if not row or not row.name or not row.tax_number:raise HTTPException(409,'请先完善本企业名称和税号，再绑定企业交易账户')
    return row

def company_stamp(row):return hashlib.sha256(json.dumps([row.name,row.tax_number],ensure_ascii=False).encode()).hexdigest()
def identity(conn,material):return SimpleNamespace(provider=conn.provider,**{k:conn.settings_json.get(k,'') for k in ('environment','app_id','merchant_id','signing_mode','encryption_mode','public_origin')},validation=payment_config.validate(SimpleNamespace(provider=conn.provider,**{k:conn.settings_json.get(k,'') for k in ('environment','app_id','merchant_id','signing_mode','encryption_mode','public_origin')}),material))

def signature(conn):
    return hashlib.sha256(json.dumps([conn.tenant_id,conn.settings_json,conn.encrypted_material,conn.company_fingerprint],sort_keys=True).encode()).hexdigest()

def defaults(db,provider):
    def account(name):
        rows=list(db.scalars(select(models.Account).where(models.Account.name==name,models.Account.is_active.is_(True))))
        return rows[0].id if len(rows)==1 else None
    funds=account('其他货币资金');finance=account('财务费用');bank=account('银行存款')
    return dict(environment='production',app_id='',merchant_id='',signing_mode='certificate',encryption_mode='AES',public_origin='',
        owner_name=company(db).name,ownership_confirmed=False,funds_account_id=funds,funds_sub_account='支付宝账户' if provider=='alipay' else '支付账户',bank_account_id=bank,bank_sub_account='',
        sync_mode='accountlog'),[]  # 常规政策直接引用统一财务模板，不复制到每个连接。

def get(db,provider):return db.scalar(select(TransactionConnection).where(TransactionConnection.provider==provider,TransactionConnection.tenant_id==get_current_tenant()))
def checked(db,number):
    conn=tenant_get(db,TransactionConnection,number)
    if not conn:raise HTTPException(404,'交易连接不存在')
    return conn

def public(db,conn):
    if conn is None:return None
    if conn.settings_json.get('access_mode')=='alipay_merchant':
        return dict(id=conn.id,provider=conn.provider,revision=conn.revision,settings=conn.settings_json,enabled=conn.enabled,
            auto_sync=conn.auto_sync,auto_draft=conn.auto_draft,rules=conn.rules,
            validation=dict(ready=conn.enabled,checks=[]),material_status={},connection_test=conn.validation,
            last_sync_at=conn.last_sync_at,company_matches=conn.company_fingerprint==company_stamp(company(db)),notify_path='')
    try:
        material=unseal(conn);validation=identity(conn,material).validation if conn.provider=='alipay' else dict(ready=False,checks=[dict(label='通道状态',ok=False,message='仅预设配置，取得官方资料并实现银行/微信协议后才能启用')])
        material_status={k:bool(v) for k,v in material.items()}
    except HTTPException:validation={'ready':False,'checks':[dict(label='材料解密',ok=False,message='需要原AUTH_SECRET或重新上传材料')]};material_status={}
    online = bool(conn.validation.get('ok') and conn.verified_fingerprint == signature(conn)
                  and conn.company_fingerprint == company_stamp(company(db)))
    for check in validation.get('checks', []):
        if check['label'] == '应用证书与AppID平台登记关系' and online:
            check.update(ok=True, message='当前配置已通过官方只读接口响应验签，登记关系已在线确认；证书CN不必是AppID')
    return dict(id=conn.id,provider=conn.provider,revision=conn.revision,settings=conn.settings_json,enabled=conn.enabled,auto_sync=conn.auto_sync,auto_draft=conn.auto_draft,
        rules=conn.rules,validation=validation,material_status=material_status,connection_test=conn.validation,last_sync_at=conn.last_sync_at,
        company_matches=conn.company_fingerprint==company_stamp(company(db)),notify_path='/api/transaction-feed/alipay/notify/'+conn.id)

def save(db,provider,payload,material_updates=None):
    if provider not in PROVIDERS:raise HTTPException(404,'不支持的交易来源')
    owner=company(db);conn=get(db,provider)
    if conn:
        conn=db.scalar(select(TransactionConnection).where(TransactionConnection.id==conn.id).with_for_update().execution_options(populate_existing=True))
        if conn.lease_until and conn.lease_until>datetime.now(timezone.utc).replace(tzinfo=None):raise HTTPException(409,'连接正在同步，请完成后再改设置或材料')
    expected=payload.pop('expected_revision',None)
    if conn and expected!=conn.revision:raise HTTPException(409,'连接已更新，请刷新后修改')
    managed=bool(conn and conn.settings_json.get('access_mode') in {'alipay_merchant','retired_legacy'})
    if managed:
        financial_fields={'funds_account_id','funds_sub_account','bank_account_id','bank_sub_account'}
        values=payload.get('settings') or {}
        if material_updates or 'enabled' in payload or not isinstance(values,dict) or set(values)-financial_fields:
            raise HTTPException(409,'扫码连接的商户身份和授权须在企业支付宝授权入口维护')
    if not conn:
        config,rules=defaults(db,provider);conn=TransactionConnection(tenant_id=get_current_tenant(),provider=provider,settings_json=config,rules=rules,auto_draft=True);db.add(conn)
        material={}
    elif not managed:
        try:material=unseal(conn)
        except HTTPException:material={};conn.verified_fingerprint=''
    before=signature(conn)
    allowed={'environment','app_id','merchant_id','signing_mode','encryption_mode','public_origin','owner_name','ownership_confirmed','funds_account_id','funds_sub_account','bank_account_id','bank_sub_account','sync_mode','endpoint_hint','institution','account_alias'}
    values=payload.get('settings') or {}
    if not isinstance(values,dict) or set(values)-allowed:raise HTTPException(422,'交易配置字段不支持')
    config={**conn.settings_json,**values}
    if config['environment']!='production':raise HTTPException(422,'企业账务接入仅允许真实生产账单；沙箱不可混入真实账套')
    if config['sync_mode'] not in ('accountlog','bill'):raise HTTPException(422,'仅支持账务明细查询或资金账单下载')
    if config['signing_mode'] not in ('certificate','public_key') or config['encryption_mode'] not in ('AES','none'):raise HTTPException(422,'接口加签/内容加密方式无效')
    if config['public_origin']:config['public_origin']=payment_config.origin(config['public_origin'])
    if any(not isinstance(v,str) or len(v)>300 for k,v in config.items() if k not in ('ownership_confirmed','funds_account_id','bank_account_id')):raise HTTPException(422,'交易配置文本格式无效')
    if type(config.get('ownership_confirmed')) is not bool:raise HTTPException(422,'账户归属确认必须为布尔值')
    if config.get('endpoint_hint'):
        endpoint=urlsplit(config['endpoint_hint'])
        if endpoint.scheme!='https' or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:raise HTTPException(422,'预设接口地址须HTTPS，不得包含账号或令牌查询参数')
    for key in ('funds_account_id','bank_account_id'):
        if config.get(key):
            if type(config[key]) is not int:raise HTTPException(422,'资金科目ID须为整数')
            a=tenant_get(db,models.Account,config[key])
            if not a or not a.is_active or a.category!='asset':raise HTTPException(422,'资金账户须绑定本账套启用的资产类科目')
    rules=payload.get('rules',conn.rules)
    if not isinstance(rules,list) or len(rules)>100:raise HTTPException(422,'规则最多100条')
    keys=set()
    for r in rules:
        if not isinstance(r,dict) or set(r)-{'key','name','kind','direction','account_id','sub_account','enabled','template_source','template_key'} or not isinstance(r.get('key'),str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',r['key']) or r['key'] in keys:raise HTTPException(422,'规则字段或唯一标识无效')
        keys.add(r['key'])
        if r.get('direction') not in ('in','out') or type(r.get('enabled')) is not bool or not str(r.get('kind','')).strip():raise HTTPException(422,'规则必须有明确的账务类型、方向及启用状态')
        if any(not isinstance(r.get(k,''),str) or len(r.get(k,''))>limit for k,limit in [('name',100),('sub_account',100),('kind',80)]):raise HTTPException(422,'规则文本格式或长度无效')
        if r.get('template_source') or r.get('template_key'):
            if r.get('account_id') or r.get('sub_account') or r.get('template_source') not in {'tenant','system'} or not isinstance(r.get('template_key'),str) or not 1<=len(r['template_key'])<=100:
                raise HTTPException(422,'模板引用须有明确来源与稳定标识，不同时复制科目分录')
            from .transaction_rules import validate_binding
            try:
                if r['enabled']:validate_binding(db,r)
            except ValueError as exc:raise HTTPException(422,str(exc)) from None
        if r.get('account_id'):
            if type(r['account_id']) is not int:raise HTTPException(422,'规则科目ID须为整数')
            a=tenant_get(db,models.Account,r['account_id'])
            if not a or not a.is_active:raise HTTPException(422,'规则科目不属于本账套或已停用')
    updates=material_updates or {}
    if set(updates)-payment_config.MATERIALS:raise HTTPException(422,'未知支付材料')
    if any(not isinstance(v,str) or len(v)>64000 for v in updates.values()):raise HTTPException(422,'单份接入材料限64KB文本')
    conn.settings_json=config;conn.rules=rules
    if not managed:
        material.update({k:v.strip() for k,v in updates.items() if v.strip()})
        conn.company_fingerprint=company_stamp(owner)
        if updates or not conn.encrypted_material:conn.encrypted_material=seal(conn.tenant_id,material);conn.secret_scope=conn.tenant_id
    elif conn.enabled and not config.get('funds_account_id'):
        raise HTTPException(409,'请保留支付宝余额科目，停用同步可在商家授权入口操作')
    after=signature(conn)
    if before!=after:
        if managed and conn.verified_fingerprint==before:
            conn.verified_fingerprint=after
        elif not managed:
            conn.enabled=False;conn.verified_fingerprint='';conn.validation={}
    for key in ('auto_sync','auto_draft'):
        if key in payload:
            if type(payload[key]) is not bool:raise HTTPException(422,'自动处理选项须为布尔值')
            setattr(conn,key,payload[key])
    if payload.get('enabled'):
        if provider!='alipay':raise HTTPException(409,'当前通道仅预设，不能启用未实现的接口')
        if config['owner_name']!=owner.name or config.get('ownership_confirmed') is not True:raise HTTPException(409,'请确认该支付宝企业账户归当前企业所有，不得接入个人/其他企业账户')
        if not config.get('funds_account_id'):raise HTTPException(409,'请先绑定支付宝余额会计科目')
        if conn.verified_fingerprint!=after or not identity(conn,material).validation['ready']:raise HTTPException(409,'请先保存停用配置并验证真实账务接口，再启用')
        conn.enabled=True
    elif 'enabled' in payload:conn.enabled=False
    if not conn.enabled:
        for job in db.scalars(select(TransactionRun).where(TransactionRun.connection_id==conn.id,TransactionRun.status=='queued')):
            job.status='paused';job.message='连接停用或材料变化，原任务暂停；重新验证后可显式续办'
    conn.revision=(conn.revision or 0)+1;db.commit();return public(db,conn)


def retire_legacy(db, expected_revision):
    """只退役当前租户认证材料；保留账单/凭证，不触及平台支付材料。"""
    from . import alipay_merchant as merchant
    from .alipay_merchant_models import MerchantAttempt
    from sqlalchemy import update
    from .transaction_service import lock, now
    lock(db)
    conn=merchant.lock_connection(db,get(db,'alipay'))
    if not conn:raise HTTPException(404,'当前企业没有历史支付宝连接')
    if merchant.managed(conn):raise HTTPException(409,'当前是商家扫码授权，请使用停止同步操作')
    if conn.revision!=expected_revision:raise HTTPException(409,'连接已变化，请刷新后再操作')
    conn.enabled=conn.auto_sync=False
    conn.encrypted_material=''
    conn.secret_scope=None
    conn.verified_fingerprint=''
    conn.settings_json={**conn.settings_json,'access_mode':'retired_legacy'}
    conn.validation={'ok':False,'message':'历史接入已停用并清除认证材料，请重新扫码；原账单、流水与凭证保留','at':now().isoformat()}
    conn.revision+=1
    for run in db.scalars(select(TransactionRun).where(TransactionRun.connection_id==conn.id,TransactionRun.status=='queued')):
        run.status='paused';run.message='历史接入已退役，待完成新授权后按原账单唯一键核对续办'
    db.execute(update(MerchantAttempt).where(MerchantAttempt.tenant_id==conn.tenant_id).values(status='cancelled',encrypted_result=''))
    db.commit()
    return public(db,conn)
