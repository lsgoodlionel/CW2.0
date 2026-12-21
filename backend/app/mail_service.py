"""运营事务邮件：独立密文、TLS、模板、幂等发件箱。无企业凭证内容。"""
import base64,hashlib,hmac,json,re,secrets,smtplib,ssl,string
from datetime import date,datetime,timedelta,timezone
from email.message import EmailMessage
from email.utils import formataddr
from cryptography.fernet import Fernet,InvalidToken
from fastapi import HTTPException
from sqlalchemy import select,func
from sqlalchemy.exc import IntegrityError
from .config import settings
from . import models,payment_crypto,payment_config
from .identity_models import PlatformMailConfig,MailOutbox,EmailChallenge

PROVIDERS={
 '163':dict(label='网易163',host='smtp.163.com',port=465,tls='ssl',auth_mode='password'),
 'gmail':dict(label='Gmail（需应用专用密码或OAuth）',host='smtp.gmail.com',port=465,tls='ssl',auth_mode='password'),
 'hotmail':dict(label='Hotmail/Outlook（需OAuth2）',host='smtp-mail.outlook.com',port=587,tls='starttls',auth_mode='oauth2'),
 'other':dict(label='其他邮箱（预设）',host='',port=465,tls='ssl',auth_mode='password'),
}
TEMPLATES={
 'platform_event':dict(label='平台收款/接口/开票运营通知',subject='【{platform_name}】运营事项提醒',body='{result}\n请登录平台管理核对：{link}',enabled=True),
 'merchant_authorization':dict(label='企业支付宝授权状态',subject='【{platform_name}】企业支付宝授权需处理',body='账套：{tenant_name}\n{result}\n请登录系统的企业设置核对：{link}',enabled=True),
 'subscription_event':dict(label='租户订阅/退款/发票状态通知',subject='【{platform_name}】订阅办理进度',body='账套：{tenant_name}\n{result}\n请登录原订阅订单查看：{link}\n消息不代替付款、退款或税务发票的正式核验。',enabled=True),
 'account_recovery':dict(label='特殊账号维护',subject='【{platform_name}】账号维护通知',body='账套：{tenant_name}。平台维护了账号设置：{result}。旧登录会话已撤销；如非本人知悉，请及时联系运营人员。{link}',enabled=True),
 'verify':dict(label='邮箱验证/邀请',subject='【{platform_name}】邮箱验证',body='本次操作：{result}\n账套/身份：{tenant_name}\n请在{minutes}分钟内使用验证码：{code}\n或打开：{link}\n如非本人申请，请忽略，不要把验证码交给他人。',enabled=True),
 'activated':dict(label='注册与激活成功',subject='【{platform_name}】账号已激活',body='您的邮箱已验证，可使用邮箱登录。账套：{tenant_name}。\n登录：{link}',enabled=True),
 'payment_paid':dict(label='订阅支付确认',subject='【{platform_name}】订阅付款已确认',body='账套：{tenant_name}\n订单：{order_no}\n金额：{amount}元\n套餐：{plan_name}\n权益处理：{result}\n请在系统查看，邮件不代替发票或会计凭证。\n{link}',enabled=True),
 'billing_issue':dict(label='到账但权益需核验',subject='【{platform_name}】订阅订单需核验',body='账套：{tenant_name}\n订单：{order_no}\n状态：{result}\n请联系运营人员核验；不要重复付款。\n{link}',enabled=True),
 'expiry_7':dict(label='到期前7天',subject='【{platform_name}】订阅将到期',body='账套：{tenant_name}\n到期日：{expires_at}\n请按实际需要续订；系统不会未经授权自动扣款。\n{link}',enabled=True),
 'expiry_3':dict(label='到期前3天',subject='【{platform_name}】订阅到期提醒',body='账套：{tenant_name}\n到期日：{expires_at}\n请及时查看订阅状态。\n{link}',enabled=True),
 'expiry_1':dict(label='到期前1天',subject='【{platform_name}】订阅明日到期',body='账套：{tenant_name}\n到期日：{expires_at}\n未续订时按订阅规则暂停业务写入，不删除账务。\n{link}',enabled=True),
 'expiry_today':dict(label='到期当天',subject='【{platform_name}】订阅今日到期',body='账套：{tenant_name}\n到期日：{expires_at}\n请进入套餐与支付查看手动续费选项。\n{link}',enabled=True),
 'expired':dict(label='到期/试用结束',subject='【{platform_name}】订阅已到期',body='账套：{tenant_name}\n到期日：{expires_at}\n请联系企业管理员查看续订；既有数据保留，不自动删除。\n{link}',enabled=True),
 'password_changed':dict(label='密码已变更',subject='【{platform_name}】账号安全通知',body='账号密码已变更，旧登录会话已失效。如非本人操作，请立即重设密码并联系运营人员。\n{link}',enabled=True),
 'email_changed':dict(label='邮箱身份已绑定/变更',subject='【{platform_name}】邮箱身份变更通知',body='您的登录邮箱身份已通过验证并变更。如非本人操作，请及时联系运营人员。\n{link}',enabled=True),
 'refund_update':dict(label='退款/退订处理通知（事件预设）',subject='【{platform_name}】订阅处理更新',body='账套：{tenant_name}\n订单：{order_no}\n处理结果：{result}\n退订不自动等同退款，已付款权益按实际处理记录核对。\n{link}',enabled=True),
 'monthly_statement':dict(label='月度订阅收款汇总',subject='【{platform_name}】{period}订阅账单摘要',body='账套：{tenant_name}\n月份：{period}\n已确认订阅付款：{order_count}笔，合计{amount}元\n包括待人工核验权益的实收订单，不表示已开票或完成退款。请在系统核对。\n{link}',enabled=True),
 'test':dict(label='配置测试邮件',subject='【{platform_name}】发送测试',body='这是一封由管理员明确发起的配置测试邮件，不含企业账务、验证码或支付凭据。',enabled=True),
}
FIELDS={'platform_name','minutes','code','link','tenant_name','order_no','amount','plan_name','result','expires_at','period','order_count'}

def now():return datetime.now(timezone.utc).replace(tzinfo=None)
def digest(v):return hashlib.sha256(v if isinstance(v,bytes) else json.dumps(v,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
def vault():
 payment_crypto.vault()
 return Fernet(base64.urlsafe_b64encode(hashlib.sha256(('cw-platform-mail-v1:'+settings.auth_secret).encode()).digest()))
def seal(value):return vault().encrypt(json.dumps(value,ensure_ascii=False).encode()).decode()
def unseal(value):
 try:return json.loads(vault().decrypt(value.encode())) if value else {}
 except (ValueError,InvalidToken,TypeError):raise HTTPException(409,'邮件材料无法解密，请恢复原AUTH_SECRET或重新保存停用配置') from None
def email(value):
 if not isinstance(value,str) or len(value)>254 or any(c.isspace() for c in value):raise HTTPException(422,'邮箱格式无效')
 value=value.strip().lower()
 if value.count('@')!=1:raise HTTPException(422,'请填写完整邮箱地址')
 local,domain=value.rsplit('@',1)
 try:domain=domain.encode('idna').decode('ascii')
 except UnicodeError:raise HTTPException(422,'邮箱域名无效') from None
 if not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}",local) or local.startswith('.') or local.endswith('.') or '..' in local or '.' not in domain or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',part) for part in domain.split('.')):raise HTTPException(422,'邮箱格式无效')
 return local+'@'+domain
def masked(value):
 local,domain=value.rsplit('@',1);return local[:1]+'***@'+domain
def get(db):return db.get(PlatformMailConfig,1)
def defaults():return dict(provider='163',**{k:v for k,v in PROVIDERS['163'].items() if k!='label'},username='',sender_email='',sender_name='CW2.0',public_origin='',public_registration='inherit')
def fingerprint(c):return digest([{k:v for k,v in c.settings_json.items() if k!='public_registration'},c.encrypted_secret])
def ready(c):
 if not(c and c.enabled and c.verified_fingerprint==fingerprint(c) and c.encrypted_secret):return False
 try:return bool(unseal(c.encrypted_secret).get('credential'))
 except HTTPException:return False
def registration_open(db):
 c=get(db)
 mode=c.settings_json.get('public_registration','inherit') if c else 'inherit'
 return settings.deploy_mode=='saas' and ready(c) and (mode=='enabled' or mode=='inherit' and settings.allow_self_registration)
def merged_templates(c):return {key:{**value,**(c.templates or {}).get(key,{})} for key,value in TEMPLATES.items()}
def public(c):
 return dict(configured=bool(c),revision=c.revision if c else None,settings=c.settings_json if c else defaults(),enabled=bool(c and c.enabled),secret_saved=bool(c and c.encrypted_secret),test=c.test_result if c else {},ready=ready(c),providers=PROVIDERS,placeholders=sorted(FIELDS),templates=merged_templates(c) if c else TEMPLATES)
def lock(db):
 if db.get_bind().dialect.name=='sqlite':
  conn=db.connection()
  if not conn.connection.driver_connection.in_transaction:conn.exec_driver_sql('BEGIN IMMEDIATE')
 c=db.scalar(select(PlatformMailConfig).where(PlatformMailConfig.id==1).with_for_update().execution_options(populate_existing=True))
 return c
def save(db,payload):
 c=lock(db)
 if c and payload.get('expected_revision')!=c.revision:raise HTTPException(409,'邮件设置已更新，请刷新后保存')
 if not c:c=PlatformMailConfig(id=1,settings_json=defaults(),encrypted_secret='',templates={});db.add(c)
 old=fingerprint(c)
 values=payload.get('settings') or {}
 if not isinstance(values,dict) or set(values)-set(defaults()):raise HTTPException(422,'邮件配置字段无效')
 cfg={**c.settings_json,**values}
 if cfg['provider'] not in PROVIDERS or cfg['tls'] not in ('ssl','starttls') or cfg['auth_mode'] not in ('password','oauth2'):raise HTTPException(422,'邮箱提供方、TLS或认证方式无效')
 if type(cfg['port']) is not int or cfg['port'] not in (465,994,587):raise HTTPException(422,'仅使用465/994加密连接或587 STARTTLS')
 if any(not isinstance(v,str) or len(v)>300 or '\r' in v or '\n' in v for k,v in cfg.items() if k!='port'):raise HTTPException(422,'邮件配置文本无效')
 if cfg['username']:cfg['username']=email(cfg['username'])
 if cfg['sender_email']:cfg['sender_email']=email(cfg['sender_email'])
 if cfg['username'] and cfg['sender_email'] and cfg['username']!=cfg['sender_email']:raise HTTPException(422,'发件邮箱须与认证邮箱一致，不能冒用其他地址')
 if cfg['public_origin']:cfg['public_origin']=payment_config.origin(cfg['public_origin'])
 if cfg['public_registration'] not in ('inherit','enabled','disabled'):raise HTTPException(422,'注册策略无效')
 if cfg['provider']!='other' and cfg['host'] not in ({'smtp-mail.outlook.com','smtp.office365.com'} if cfg['provider']=='hotmail' else {PROVIDERS[cfg['provider']]['host']}):raise HTTPException(422,'请使用所选提供方官方SMTP主机')
 if cfg['provider']=='hotmail' and cfg['auth_mode']!='oauth2':raise HTTPException(422,'Hotmail须使用OAuth2，不能使用普通邮箱密码')
 if cfg['tls']=='ssl' and cfg['port'] not in (465,994) or cfg['tls']=='starttls' and cfg['port']!=587:raise HTTPException(422,'端口与TLS方式不一致')
 if any(c.settings_json.get(k)!=cfg.get(k) for k in ('provider','username')):c.encrypted_secret=''
 c.settings_json=cfg
 secret=payload.get('secret')
 if secret:
  if not isinstance(secret,str) or len(secret)>8192 or '\r' in secret or '\n' in secret:raise HTTPException(422,'认证材料须为单行授权码或访问令牌')
  c.encrypted_secret=seal({'credential':secret.strip()})
 if old!=fingerprint(c):c.enabled=False;c.verified_fingerprint='';c.test_result={}
 if 'templates' in payload:
  templates=payload['templates']
  if not isinstance(templates,dict) or set(templates)-set(TEMPLATES):raise HTTPException(422,'通知模板目录无效')
  for key,value in templates.items():
   if key=='verify' and isinstance(value,dict) and value.get('enabled') is False:raise HTTPException(422,'身份验证通知不可停用，请通过注册策略关闭公开注册')
   if not isinstance(value,dict) or set(value)-{'subject','body','enabled'} or type(value.get('enabled',True)) is not bool:raise HTTPException(422,'通知模板格式无效')
   for field,limit in [('subject',200),('body',10000)]:
    text=value.get(field,TEMPLATES[key][field])
    if not isinstance(text,str) or len(text)>limit or field=='subject' and ('\n' in text or '\r' in text):raise HTTPException(422,'通知标题/正文格式无效')
    try:
     for _,name,fmt,conversion in string.Formatter().parse(text):
      if name is not None and (name not in FIELDS or fmt or conversion):raise ValueError()
    except ValueError:raise HTTPException(422,'模板仅允许界面列出的简单占位符，不执行脚本或属性访问') from None
  verify=templates.get('verify',{})
  verify_body=verify.get('body',TEMPLATES['verify']['body'])
  if '{code}' not in verify_body or '{link}' not in verify_body:raise HTTPException(422,'身份验证正文必须保留验证码和验证链接占位符')
  c.templates=templates
 if payload.get('enabled'):
  if cfg['provider']=='other' or c.verified_fingerprint!=fingerprint(c):raise HTTPException(409,'先保存停用配置并通过SMTP连接验证，其他邮箱仅预留')
  if not unseal(c.encrypted_secret).get('credential'):raise HTTPException(409,'邮件认证材料需重新上传')
  c.enabled=True
 elif 'enabled' in payload:c.enabled=False
 c.revision=(c.revision or 0)+1;db.commit();return public(c)

def smtp(c):
 cfg=c.settings_json
 if cfg['provider']=='other' or not cfg['username'] or cfg['sender_email']!=cfg['username']:raise HTTPException(409,'请先完善官方发件账户，其他邮箱接口暂未启用')
 credential=unseal(c.encrypted_secret).get('credential','')
 if not credential:raise HTTPException(409,'请先保存SMTP授权码或OAuth2访问令牌')
 context=ssl.create_default_context()
 client=None
 try:
  if cfg['tls']=='ssl':client=smtplib.SMTP_SSL(cfg['host'],cfg['port'],timeout=8,context=context)
  else:
   client=smtplib.SMTP(cfg['host'],cfg['port'],timeout=8);client.ehlo();client.starttls(context=context);client.ehlo()
  if cfg['auth_mode']=='oauth2':
   auth=base64.b64encode(('user='+cfg['username']+'\x01auth=Bearer '+credential+'\x01\x01').encode()).decode()
   code,_=client.docmd('AUTH','XOAUTH2 '+auth)
   if code!=235:raise smtplib.SMTPAuthenticationError(code,b'OAuth failed')
  else:client.login(cfg['username'],credential)
  return client
 except Exception:
  if client:
   try:client.close()
   except Exception:pass
  raise

def error_message(exc):
 if isinstance(exc,smtplib.SMTPResponseException):return 'SMTP服务拒绝（代码'+str(exc.smtp_code)+'），请核授权码、SMTP开关或OAuth令牌；未回显服务器原文'
 if isinstance(exc,HTTPException):return str(exc.detail)
 return 'SMTP连接/TLS/网络未完成，请核官方主机、端口及部署网络；未输出认证材料'
def test(db,c):
 try:
  if not c.settings_json.get('public_origin'):raise HTTPException(409,'请先保存系统公网HTTPS地址，用于验证和登录链接')
  client=smtp(c)
  try:
   code,_=client.noop()
   if code!=250:raise smtplib.SMTPResponseException(code,b'NOOP failed')
  finally:client.close()
 except Exception as exc:
  c.test_result=dict(ok=False,message=error_message(exc),at=now().isoformat());c.verified_fingerprint='';c.enabled=False;db.commit();return c.test_result
 c.verified_fingerprint=fingerprint(c);c.test_result=dict(ok=True,message='TLS及SMTP认证通过；尚未发送邮件，投递成功仍需单独测试',at=now().isoformat());db.commit();return c.test_result

def enqueue(db,event,key,recipient,values,tenant_id=None,required=False):
 c=get(db)
 if not ready(c):
  if required:raise HTTPException(503,'邮箱服务未启用或需重新验证，请联系平台管理员')
  return None
 recipient=email(recipient);template=merged_templates(c).get(event)
 if not template or not template['enabled'] and event!='verify':return None
 existing=db.scalar(select(MailOutbox).where(MailOutbox.event_key==key))
 if existing:return existing
 values={'platform_name':c.settings_json['sender_name'],**{name:'' for name in FIELDS},**values}
 values['platform_name']=c.settings_json['sender_name']
 subject=template['subject'].format_map(values);body=template['body'].format_map(values)
 row=MailOutbox(event_key=key,event_type=event,tenant_id=tenant_id,recipient=recipient,encrypted_message=seal(dict(subject=subject,body=body)),next_attempt_at=now())
 try:
  with db.begin_nested():db.add(row);db.flush()
 except IntegrityError:return db.scalar(select(MailOutbox).where(MailOutbox.event_key==key))
 return row

def contact_valid(db,tenant):
 if not tenant.notification_email or not tenant.notification_email_verified_at:return False
 admin=db.scalar(select(models.User).join(models.TenantMembership,models.TenantMembership.user_id==models.User.id).where(models.TenantMembership.tenant_id==tenant.id,models.TenantMembership.is_tenant_admin.is_(True),models.TenantMembership.is_active.is_(True),models.User.is_super_admin.is_(False),models.User.is_active.is_(True),models.User.id==tenant.notification_confirmed_by_user_id)) if tenant.notification_confirmed_by_user_id else None
 if admin and admin.email_verified_at:return True
 # 旧版本没有确认人记录时，仅接受仍属本企业的已验证管理员本人邮箱。
 return bool(db.scalar(select(models.User.id).join(models.TenantMembership,models.TenantMembership.user_id==models.User.id).where(models.TenantMembership.tenant_id==tenant.id,models.TenantMembership.is_tenant_admin.is_(True),models.TenantMembership.is_active.is_(True),models.User.is_super_admin.is_(False),models.User.is_active.is_(True),models.User.email==tenant.notification_email,models.User.email_verified_at.is_not(None))))

def recipients(db,tenant_id):
 tenant=db.get(models.Tenant,tenant_id)
 if not tenant:return []
 if contact_valid(db,tenant):return [tenant.notification_email]
 return list(db.scalars(select(models.User.email).join(models.TenantMembership,models.TenantMembership.user_id==models.User.id).where(models.TenantMembership.tenant_id==tenant_id,models.TenantMembership.is_tenant_admin.is_(True),models.TenantMembership.is_active.is_(True),models.User.is_super_admin.is_(False),models.User.is_active.is_(True),models.User.email_verified_at.is_not(None),models.User.email.is_not(None))).unique())
def notify(db,event,key,tenant_id,values):
 c=get(db)
 if not ready(c):return
 tenant=db.get(models.Tenant,tenant_id)
 for recipient in recipients(db,tenant_id):enqueue(db,event,key+':'+digest(recipient)[:12],recipient,{'tenant_name':tenant.name,'link':c.settings_json['public_origin']+'/settings/subscription',**values},tenant_id)

def days_to_expiry(tenant,day):
 try:return (date.fromisoformat(tenant.expires_at)-day).days
 except (ValueError,TypeError):return None

def expiry_event(days):
 if days in (7,3,1):return 'expiry_'+str(days)
 if days==0:return 'expiry_today'
 if days==-1:return 'expired'
 return None

def expiry_status(db,tenant,day):
 days=days_to_expiry(tenant,day)
 config=get(db)
 status='待到提醒日'
 if days is None:status='无可核算的到期日'
 elif not ready(config):status='邮件服务未启用或尚未验证'
 elif not recipients(db,tenant.id):status='缺少有效的已验证通知邮箱'
 else:
  event=expiry_event(days)
  if event and not merged_templates(config)[event]['enabled']:status='本次邮件模板已关闭'
  else:
   prefix=f'expiry:{tenant.id}:{tenant.expires_at}:'
   states=set(db.scalars(select(MailOutbox.state).where(MailOutbox.tenant_id==tenant.id,MailOutbox.event_key.startswith(prefix+(event+':' if event else '')))))
   if states & {'failed','queued','sending'}:
    status='存在投递失败，请核对' if 'failed' in states else '等待邮件服务器确认'
   elif states=={'sent'}:status='邮件服务器已接收'
   elif states:status='有邮件已取消，请核对通知地址'
 return dict(days_to_expiry=days,email_status=status)
