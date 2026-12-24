"""邮箱所有权证明与一次性激活，不返回验证码/令牌，不替平台授予账务身份。"""
import hmac,hashlib,secrets,uuid
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import select,func
from . import models,auth_svc,subscription,mail_service as mail
from .identity_models import EmailChallenge
from .tenant import get_current_tenant

def hashed(value):return hmac.new(mail.settings.auth_secret.encode(),value.encode(),hashlib.sha256).hexdigest()
def verified_user(db,address):return db.scalar(select(models.User).where(models.User.email==address,models.User.email_verified_at.is_not(None)))
def issue(db,address,purpose,ip,context=None,minutes=15):
 address=mail.email(address);cfg=mail.lock(db)
 if not mail.ready(cfg) or not cfg.settings_json.get('public_origin'):raise HTTPException(503,'邮件验证尚未启用，请联系运营方完善TLS发件配置及公网地址')
 ip_hash=hashed('ip:'+ip);clock=mail.now()
 last=db.scalar(select(EmailChallenge.created_at).where(EmailChallenge.email==address).order_by(EmailChallenge.created_at.desc()).limit(1))
 count=db.scalar(select(func.count()).select_from(EmailChallenge).where(EmailChallenge.created_at>clock-timedelta(hours=1),EmailChallenge.ip_digest==ip_hash)) or 0
 by_email=db.scalar(select(func.count()).select_from(EmailChallenge).where(EmailChallenge.email==address,EmailChallenge.created_at>clock-timedelta(hours=1))) or 0
 if last and last>clock-timedelta(seconds=60) or count>=20 or by_email>=10:raise HTTPException(429,'验证邮件发送过于频繁，请稍后再试')
 token=secrets.token_urlsafe(32);code=str(secrets.randbelow(1000000)).zfill(6)
 row=EmailChallenge(id=uuid.uuid4().hex,email=address,purpose=purpose,token_digest=hashed(token),code_digest='',ip_digest=ip_hash,context=context or {},expires_at=clock+timedelta(minutes=minutes))
 row.code_digest=hashed(row.id+':'+code);db.add(row);db.flush()
 link=cfg.settings_json['public_origin']+'/email-action#challenge='+row.id+'&token='+token
 tenant=db.get(models.Tenant,(context or {}).get('tenant_id')) if (context or {}).get('tenant_id') else None
 label={'register':'验证邮箱并开通账套','reset':'本人密码重设','bind':'绑定/变更本人登录邮箱','contact':'确认企业账单通知地址','invite':'企业成员邀请','owner_invite':'企业首位管理员邀请','platform_invite':'独立平台运营账号邀请'}.get(purpose,'验证邮箱')
 if (context or {}).get('is_admin'):label+='（企业管理员权限）'
 mail.enqueue(db,'verify','verify:'+row.id,address,dict(minutes=minutes,code=code,link=link,result=label,tenant_name=tenant.name if tenant else (context or {}).get('tenant_name','本人账号')),tenant_id=(context or {}).get('tenant_id'),required=True)
 return row

def public_challenge(row):return dict(success=True,challenge_id=row.id,recipient=mail.masked(row.email),expires_in=max(0,int((row.expires_at-mail.now()).total_seconds())),message='如果该地址可用于此操作，验证邮件已排队；请查收并注意有效期')
def checked(db,number,code=None,token=None,purposes=None,actor_id=None,consume=False):
 mail.lock(db)
 row=db.scalar(select(EmailChallenge).where(EmailChallenge.id==number).with_for_update().execution_options(populate_existing=True))
 if not row or row.used_at or row.expires_at<=mail.now() or row.attempts>=5:raise HTTPException(409,'验证已失效或尝试次数超限，请重新申请')
 valid=bool(token and hmac.compare_digest(hashed(token),row.token_digest) or code and hmac.compare_digest(hashed(row.id+':'+str(code)),row.code_digest))
 if not valid:
  row.attempts+=1;db.commit();raise HTTPException(400,'验证码或链接无效')
 if purposes and row.purpose not in purposes or actor_id is not None and row.context.get('actor_id')!=actor_id:raise HTTPException(403,'验证用途或账号不匹配')
 if consume:row.used_at=mail.now()
 return row

def password(value):
 if not isinstance(value,str) or len(value)<8 or len(value)>200:raise HTTPException(422,'新密码须为8至200位')
 return value
def unused_address(db,address,exclude_user=None):
 user=db.scalar(select(models.User).where(models.User.email==address))
 legacy=db.scalar(select(models.User).where(func.lower(models.User.username)==address))
 if user and user.id!=exclude_user or legacy and legacy.id!=exclude_user:raise HTTPException(409,'该邮箱已关联账号，请登录原账号后绑定，不重复创建身份')

def begin_registration(db,address,tenant_name,display_name,ip):
 if not mail.registration_open(db):raise HTTPException(403,'当前未开放经邮箱验证的公开注册')
 name=tenant_name.strip()
 if not name or len(name)>200 or '\n' in name or '\r' in name:raise HTTPException(422,'请填写有效企业/账套名称')
 row=issue(db,address,'register',ip,dict(tenant_name=name,display_name=display_name[:60]))
 db.commit();return public_challenge(row)

def begin_reset(db,address,ip):
 row=issue(db,address,'reset',ip);db.commit();return public_challenge(row)

def begin_bind(db,actor,address,current_password,ip):
 user=db.get(models.User,actor.id)
 if not auth_svc.verify_password(current_password,user.password_hash):raise HTTPException(400,'当前密码不正确')
 address=mail.email(address);unused_address(db,address,user.id)
 row=issue(db,address,'bind',ip,dict(actor_id=user.id));db.commit();return public_challenge(row)

def new_user(db,address,name,pw):
 unused_address(db,address)
 user=models.User(username='mail_'+uuid.uuid4().hex,email=address,email_verified_at=mail.now(),display_name=(name or address.split('@')[0])[:60],password_hash=auth_svc.hash_password(password(pw)),is_super_admin=False,is_active=True)
 db.add(user);db.flush();return user

def invite(db,actor,tenant,address,is_admin,role_ids,ip,owner=False):
 from .plan_limits import member_limit_exceeded
 if not tenant or not tenant.is_active:raise HTTPException(409,'账套尚未启用')
 if subscription.quota_exceeded(db,tenant):raise HTTPException(409,'该账套账号数已达套餐上限')
 address=mail.email(address);existing=verified_user(db,address)
 if member_limit_exceeded(db,tenant) and (not existing or not db.scalar(select(models.TenantMembership.id)
  .where(models.TenantMembership.tenant_id==tenant.id,models.TenantMembership.user_id==existing.id))):
  raise HTTPException(409,'该账套已达套餐账号总数上限（含停用账号）')
 if existing and existing.is_super_admin:raise HTTPException(409,'平台账号不能兼任企业身份，请使用独立企业邮箱账号')
 if not owner:
  membership=db.scalar(select(models.TenantMembership).where(models.TenantMembership.tenant_id==tenant.id,models.TenantMembership.user_id==actor.id))
  if not membership or not membership.is_active or not membership.is_tenant_admin or actor.is_super_admin:raise HTTPException(403,'仅本企业管理员可邀请成员')
 else:
  if not auth_svc.platform_operator(actor):raise HTTPException(403,'仅平台运营可开通首位负责人')
  has_owner=db.scalar(select(models.TenantMembership.id).join(models.User,models.User.id==models.TenantMembership.user_id).where(models.TenantMembership.tenant_id==tenant.id,models.User.is_super_admin.is_(False)).limit(1))
  from .intake_models import IntakeDocument
  has_business=db.scalar(select(models.Voucher.id).where(models.Voucher.tenant_id==tenant.id).execution_options(skip_tenant=True).limit(1)) or db.scalar(select(IntakeDocument.id).where(IntakeDocument.tenant_id==tenant.id).execution_options(skip_tenant=True).limit(1))
  if has_owner or has_business:raise HTTPException(409,'已有负责人或真实业务的账套不能由平台重设首位负责人，请由原企业管理员邀请')
  tenant.owner_email=address
 for rid in role_ids:
  if not db.scalar(select(models.Role.id).where(models.Role.id==rid,models.Role.tenant_id==tenant.id).execution_options(skip_tenant=True)):raise HTTPException(422,'邀请角色不属于目标企业')
 row=issue(db,address,'owner_invite' if owner else 'invite',ip,dict(tenant_id=tenant.id,actor_id=actor.id,is_admin=bool(is_admin),role_ids=role_ids),minutes=1440)
 db.commit();return public_challenge(row)

def complete_public(db,number,code,token,pw):
 row=checked(db,number,code,token,{'register','reset','invite','owner_invite','platform_invite'})
 user=verified_user(db,row.email)
 tenant=None
 if row.purpose=='register':
  if not mail.registration_open(db):raise HTTPException(403,'注册已暂停')
  if user:
   if user.is_super_admin or not user.is_active:raise HTTPException(409,'请使用独立启用的企业邮箱账号注册账套')
   if not auth_svc.verify_password(pw or '',user.password_hash):
    row.attempts+=1;db.commit();raise HTTPException(400,'已有邮箱账号请填写当前密码开通新账套')
  else:user=new_user(db,row.email,row.context.get('display_name',''),pw)
  from .config import settings
  expires=(mail.now().date()+timedelta(days=settings.trial_days)).isoformat()
  from .routers.platform import plan_catalog
  trial=next((p for p in plan_catalog(db) if p['code']=='trial' and p['is_active']),None)
  if not trial:raise HTTPException(409,'平台暂未开放试用账套，请联系运营方')
  tenant=models.Tenant(name=row.context['tenant_name'],code='',is_active=True,plan='trial',status='trial',expires_at=expires,max_users=trial['max_users'],plan_limits=trial.get('plan_limits'),owner_email=row.email,notification_email=row.email,notification_email_verified_at=mail.now())
  db.add(tenant);db.flush()
  from .tenant_codes import assign
  assign(db,tenant)
  db.add(models.TenantMembership(user_id=user.id,tenant_id=tenant.id,is_tenant_admin=True));db.flush()
  tenant.notification_confirmed_by_user_id=user.id
  from .tenant_provision import provision_tenant
  provision_tenant(db,tenant.id,commit=False)
 elif row.purpose=='reset':
  if user and user.is_active:
   user.password_hash=auth_svc.hash_password(password(pw));user.auth_version=(user.auth_version or 0)+1
   c=mail.get(db);mail.enqueue(db,'password_changed','pwreset:'+row.id,user.email,{'link':c.settings_json['public_origin']+'/login'})
  # 地址不存在也消耗凭证并返回相同结果，不泄露账号存在性。
  row.used_at=mail.now();db.commit();return None,None
 elif row.purpose=='platform_invite':
  creator=db.get(models.User,row.context['actor_id'])
  if not creator or not creator.is_active or not auth_svc.platform_operator(creator):raise HTTPException(403,'邀请人的平台授权已变化，请重新邀请')
  if user:
   if not user.is_active or db.scalar(select(models.TenantMembership.id).where(models.TenantMembership.user_id==user.id).limit(1)):raise HTTPException(409,'该账号不能兼任平台和企业身份')
   if not auth_svc.verify_password(pw or '',user.password_hash):
    row.attempts+=1;db.commit();raise HTTPException(400,'请填写已有平台邮箱账号的当前密码')
   user.is_super_admin=True
  else:
   user=new_user(db,row.email,'平台运营人员',pw);user.is_super_admin=True
 else:
  tenant=db.scalar(select(models.Tenant).where(models.Tenant.id==row.context['tenant_id']).with_for_update())
  if not tenant or not tenant.is_active or tenant.status=='suspended':raise HTTPException(409,'邀请所属账套不可用，请联系企业管理员')
  creator=db.get(models.User,row.context['actor_id'])
  if not creator or not creator.is_active:raise HTTPException(403,'邀请人已停用')
  if row.purpose=='owner_invite':
   if not auth_svc.platform_operator(creator):raise HTTPException(403,'邀请人的平台身份已失效')
  else:
   permission=db.scalar(select(models.TenantMembership.is_tenant_admin).where(models.TenantMembership.tenant_id==tenant.id,models.TenantMembership.user_id==creator.id,models.TenantMembership.is_active.is_(True)))
   if not permission or creator.is_super_admin:raise HTTPException(403,'邀请人的企业管理员身份已失效')
  if user and (user.is_super_admin or not user.is_active):raise HTTPException(409,'该邮箱身份不能加入企业，请使用独立启用的企业账号')
  if user:
   if not auth_svc.verify_password(pw or '',user.password_hash):
    row.attempts+=1;db.commit();raise HTTPException(400,'已有邮箱账号请填写当前密码接受邀请；忘记密码可先重设')
  else:user=new_user(db,row.email,'',pw)
  membership=db.scalar(select(models.TenantMembership).where(models.TenantMembership.tenant_id==tenant.id,models.TenantMembership.user_id==user.id))
  if not membership:
   from .plan_limits import member_limit_exceeded
   if member_limit_exceeded(db,tenant):raise HTTPException(409,'账套账号总数已达上限（含停用账号）')
   if subscription.quota_exceeded(db,tenant):raise HTTPException(409,'账套人数已达上限，请联系管理员后重试')
   membership=models.TenantMembership(user_id=user.id,tenant_id=tenant.id,is_tenant_admin=row.context['is_admin']);db.add(membership)
  else:
   if not membership.is_active and subscription.quota_exceeded(db,tenant):raise HTTPException(409,'账套人数已达上限，请联系管理员后重试')
   membership.is_active=True
   if row.context['is_admin']:membership.is_tenant_admin=True
  if row.purpose=='owner_invite':
   if tenant.owner_email!=row.email:raise HTTPException(409,'负责人邀请已变更，请使用最新邀请')
   tenant.notification_email=row.email;tenant.notification_email_verified_at=mail.now();tenant.notification_confirmed_by_user_id=user.id
  for rid in row.context.get('role_ids',[]):
   role=db.scalar(select(models.Role).where(models.Role.id==rid,models.Role.tenant_id==tenant.id).execution_options(skip_tenant=True))
   if not role:raise HTTPException(409,'邀请角色已变化，请重新邀请')
   if not db.scalar(select(models.UserRole.user_id).where(models.UserRole.user_id==user.id,models.UserRole.role_id==rid).execution_options(skip_tenant=True)):db.add(models.UserRole(tenant_id=tenant.id,user_id=user.id,role_id=rid))
 row.used_at=mail.now();c=mail.get(db)
 mail.enqueue(db,'activated','activated:'+row.id,user.email,dict(tenant_name=tenant.name if tenant else '运营平台',link=c.settings_json['public_origin']+'/login'),tenant.id if tenant else None)
 db.commit();return user,tenant

def complete_bind(db,actor,number,code,token):
 row=checked(db,number,code,token,{'bind'},actor.id);user=db.get(models.User,actor.id)
 unused_address(db,row.email,user.id)
 old=user.email if user.email_verified_at else None
 user.email=row.email;user.email_verified_at=mail.now();user.auth_version=(user.auth_version or 0)+1;row.used_at=mail.now()
 if old and old!=row.email:
  for tenant in db.scalars(select(models.Tenant).where(models.Tenant.notification_confirmed_by_user_id==user.id)):
   if tenant.notification_email==old:
    tenant.notification_email=row.email;tenant.notification_email_verified_at=mail.now()
   else:tenant.notification_email_verified_at=None
   if tenant.owner_email==old:tenant.owner_email=row.email
 for pending in db.scalars(select(EmailChallenge).where(EmailChallenge.purpose=='bind',EmailChallenge.used_at.is_(None))):
  if pending.context.get('actor_id')==actor.id:pending.used_at=mail.now()
 cfg=mail.get(db)
 for recipient in set([row.email]+([old] if old else [])):mail.enqueue(db,'email_changed','bind:'+row.id+':'+mail.digest(recipient)[:10],recipient,dict(link=cfg.settings_json['public_origin']+'/login'))
 db.commit();return user
