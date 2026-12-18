"""邮箱身份、运营通知配置及企业通知偏好。敏感值不回显。"""
from fastapi import APIRouter,Depends,Request,HTTPException
from pydantic import BaseModel,Field,ConfigDict
from sqlalchemy import select,func
from .database import get_db
from .auth_mw import current_user
from .routers.platform import require_super_admin
from . import models,auth_svc,mail_service as mail,email_identity as identity,payment_crypto
from .identity_models import MailOutbox
from .payment_router import bounded_body
from .tenant import get_current_tenant

router=APIRouter(tags=['email-identity'])

class Strict(BaseModel):model_config=ConfigDict(extra='forbid')
class RequestIn(Strict):
 email:str
 purpose:str
 tenant_name:str=''
 display_name:str=''
 agreements:dict[str,str]=Field(default_factory=dict)
class CompleteIn(Strict):
 challenge_id:str=Field(min_length=32,max_length=32)
 code:str|None=Field(default=None,max_length=10)
 token:str|None=Field(default=None,max_length=100)
 password:str|None=Field(default=None,max_length=200)
 consent:bool=False
class BindIn(Strict):
 email:str
 current_password:str=Field(max_length=200)
class InviteIn(Strict):
 email:str
 is_tenant_admin:bool=False
 role_ids:list[int]=Field(default_factory=list,max_length=100)
 job_name:str|None=Field(default=None,max_length=60)
class EmailIn(Strict):email:str

def authenticated(user=Depends(current_user)):
 if not user:raise HTTPException(401,'请先登录')
 return user
def tenant_admin(user=Depends(authenticated)):
 if auth_svc.platform_operator(user) or get_current_tenant() is None or not(getattr(user,'_is_tenant_admin',False) or mail.settings.deploy_mode=='private' and user.is_super_admin):raise HTTPException(403,'仅本企业管理员可维护通知与邀请')
 return user
def ip(request):return request.client.host if request.client else 'unknown'

@router.post('/api/auth/email/request')
def request_verification(payload:RequestIn,request:Request,db=Depends(get_db)):
 if payload.purpose=='register':
  from .platform_agreements import require_acceptance
  accepted=require_acceptance(db,payload.agreements,{'service','privacy'})
  result=identity.begin_registration(db,payload.email,payload.tenant_name,payload.display_name,ip(request))
  from .identity_models import EmailChallenge
  proof=db.get(EmailChallenge,result['challenge_id'])
  if proof:proof.context={**proof.context,'agreements':accepted};db.commit()
  return result
 if payload.purpose=='reset':return identity.begin_reset(db,payload.email,ip(request))
 raise HTTPException(422,'公开入口仅支持注册或重设申请')

@router.post('/api/auth/email/state')
def challenge_state(payload:CompleteIn,db=Depends(get_db)):
 if not payload.token:raise HTTPException(400,'请通过邮件内的完整链接继续')
 row=identity.checked(db,payload.challenge_id,token=payload.token,purposes={'register','reset','invite','owner_invite','platform_invite'})
 existing=identity.verified_user(db,row.email)
 tenant=db.get(models.Tenant,row.context.get('tenant_id')) if row.context.get('tenant_id') else None
 return dict(purpose=row.purpose,recipient=mail.masked(row.email),existing_account=bool(existing),tenant_name=tenant.name if tenant else row.context.get('tenant_name',''),is_tenant_admin=bool(row.context.get('is_admin') or row.purpose=='register'),message='已有邮箱账号接受邀请时填写当前密码，新账号填写新密码；链接仅用于当前申请')

@router.post('/api/auth/email/complete')
def complete(payload:CompleteIn,db=Depends(get_db)):
 if not payload.consent:raise HTTPException(422,'请确认本人邮箱及本次目标身份/操作')
 proof=identity.checked(db,payload.challenge_id,payload.code,payload.token,{'register','reset','invite','owner_invite','platform_invite'})
 if proof.purpose=='register':
  from .platform_agreements import require_acceptance
  require_acceptance(db,{k:v['digest'] for k,v in proof.context.get('agreements',{}).items()},{'service','privacy'})
 proof.context={**proof.context,'accepted_at':mail.now().isoformat(),'notice_version':'identity-2026-12'};db.flush()
 user,tenant=identity.complete_public(db,payload.challenge_id,payload.code,payload.token,payload.password)
 if user and proof.purpose=='register':
  from .renewal_models import RegistrationAgreement
  if not db.get(RegistrationAgreement,proof.id):db.add(RegistrationAgreement(id=proof.id,user_id=user.id,tenant_id=tenant.id,documents=proof.context['agreements']))
  db.commit()
 if not user:return {'success':True,'message':'如该邮箱对应有效账号，密码已更新，请重新登录'}
 from .routers.auth import _issue
 membership=db.scalar(select(models.TenantMembership.is_tenant_admin).where(models.TenantMembership.user_id==user.id,models.TenantMembership.tenant_id==tenant.id)) if tenant else False
 return _issue(db,user,tenant.id if tenant else None,bool(membership))

@router.get('/api/auth/email/profile')
def profile(db=Depends(get_db),actor=Depends(authenticated)):
 user=db.get(models.User,actor.id);c=mail.get(db)
 return dict(email=user.email,email_verified=bool(user.email_verified_at),legacy_username=user.username if not user.email_verified_at else None,mail_available=mail.ready(c),platform_only=auth_svc.platform_operator(user),message='新账号使用唯一验证邮箱；既有账号可继续过渡登录，绑定后SaaS仅接受验证邮箱登录')

@router.post('/api/auth/email/bind/request')
def request_bind(payload:BindIn,request:Request,db=Depends(get_db),actor=Depends(authenticated)):
 return identity.begin_bind(db,actor,payload.email,payload.current_password,ip(request))

@router.post('/api/auth/email/bind/complete')
def complete_bind(payload:CompleteIn,request:Request,db=Depends(get_db),actor=Depends(authenticated)):
 if not payload.consent:raise HTTPException(422,'请确认本人申请变更邮箱身份')
 user=identity.complete_bind(db,actor,payload.challenge_id,payload.code,payload.token)
 from .routers.auth import _issue
 return _issue(db,user,get_current_tenant(),bool(getattr(actor,'_is_tenant_admin',False)))

@router.get('/api/company/notifications')
def company_notifications(db=Depends(get_db),actor=Depends(tenant_admin)):
 t=db.get(models.Tenant,get_current_tenant());u=db.get(models.User,actor.id)
 valid=mail.contact_valid(db,t)
 return dict(email=t.notification_email or None,verified=valid,
  address_verified=bool(t.notification_email_verified_at),
  verified_at=t.notification_email_verified_at,
  status_reason=('已验证并可接收本企业通知' if valid else '地址所有权已验证，但确认人的管理员身份或本人验证邮箱尚未就绪；请先完成本人邮箱验证' if t.notification_email_verified_at else '尚未完成接收地址验证'),
  suggested=u.email if u.email_verified_at else None,mail_available=mail.ready(mail.get(db)),fallback='未另设地址时发送给本企业已验证邮箱的管理员，不使用其他企业或平台账号邮箱')

@router.post('/api/company/notifications')
def set_contact(payload:EmailIn,request:Request,db=Depends(get_db),actor=Depends(tenant_admin)):
 address=mail.email(payload.email);u=db.get(models.User,actor.id);t=db.get(models.Tenant,get_current_tenant())
 if u.email_verified_at and u.email==address:
  t.notification_email=address;t.notification_email_verified_at=mail.now();t.notification_confirmed_by_user_id=u.id;db.commit();return dict(success=True,confirmed=True)
 row=identity.issue(db,address,'contact',ip(request),dict(actor_id=u.id,tenant_id=t.id));db.commit();return identity.public_challenge(row)

@router.post('/api/company/notifications/confirm')
def confirm_contact(payload:CompleteIn,db=Depends(get_db),actor=Depends(tenant_admin)):
 row=identity.checked(db,payload.challenge_id,payload.code,payload.token,{'contact'},actor.id)
 if row.context['tenant_id']!=get_current_tenant():raise HTTPException(403,'通知地址验证不属于当前企业')
 t=db.get(models.Tenant,get_current_tenant());t.notification_email=row.email;t.notification_email_verified_at=mail.now();t.notification_confirmed_by_user_id=actor.id;row.used_at=mail.now();db.commit();return dict(success=True,confirmed=True)

@router.post('/api/company/members/invite',status_code=201)
def invite_member(payload:InviteIn,request:Request,db=Depends(get_db),actor=Depends(tenant_admin)):
 from .routers.users import _job_ids
 roles=sorted(set(payload.role_ids+_job_ids(db,payload.job_name)))
 return identity.invite(db,actor,db.get(models.Tenant,get_current_tenant()),payload.email,payload.is_tenant_admin,roles,ip(request))

@router.post('/api/platform/tenants/{number}/owner-invite',status_code=201)
def invite_owner(number:int,payload:EmailIn,request:Request,db=Depends(get_db),actor=Depends(require_super_admin)):
 return identity.invite(db,actor,db.get(models.Tenant,number),payload.email,True,[],ip(request),owner=True)

@router.post('/api/platform/operator-invites',status_code=201)
def operator_invite(payload:EmailIn,request:Request,db=Depends(get_db),actor=Depends(require_super_admin)):
 if not auth_svc.platform_operator(actor):raise HTTPException(409,'私有化使用本地用户管理，无独立运营平台')
 address=mail.email(payload.email);existing=identity.verified_user(db,address)
 if existing and db.scalar(select(models.TenantMembership.id).where(models.TenantMembership.user_id==existing.id).limit(1)):raise HTTPException(409,'已有企业成员账号不能兼任运营，请使用独立平台邮箱')
 row=identity.issue(db,address,'platform_invite',ip(request),dict(actor_id=actor.id));db.commit();return identity.public_challenge(row)

@router.get('/api/platform/notifications')
def notification_settings(db=Depends(get_db),_=Depends(require_super_admin)):return mail.public(mail.get(db))

@router.put('/api/platform/notifications')
async def save_notifications(request:Request,db=Depends(get_db),_=Depends(require_super_admin)):
 try:
  payload=payment_crypto.json_unique(await bounded_body(request,200000))
  if not isinstance(payload,dict) or set(payload)-{'expected_revision','settings','secret','enabled','templates'}:raise ValueError()
  if 'enabled' in payload and type(payload['enabled']) is not bool:raise ValueError()
  return mail.save(db,payload)
 except (ValueError,TypeError):raise HTTPException(422,'邮件配置格式无效，认证材料不回显') from None

@router.post('/api/platform/notifications/test')
def test_notifications(db=Depends(get_db),_=Depends(require_super_admin)):
 c=mail.get(db)
 if not c:raise HTTPException(409,'请先保存停用的邮箱配置')
 return mail.test(db,c)

@router.post('/api/platform/notifications/test-message',status_code=202)
def test_message(db=Depends(get_db),_=Depends(require_super_admin)):
 c=mail.get(db)
 if not mail.ready(c):raise HTTPException(409,'请先通过连接验证并启用邮箱')
 import uuid
 row=mail.enqueue(db,'test','test:'+uuid.uuid4().hex,c.settings_json['sender_email'],{},required=True);db.commit()
 return dict(id=row.id,message='测试邮件只发回配置的发件邮箱，请由本人核对实际收件')

@router.get('/api/platform/notifications/outbox')
def outbox(db=Depends(get_db),_=Depends(require_super_admin)):
 rows=list(db.scalars(select(MailOutbox).order_by(MailOutbox.created_at.desc()).limit(100)))
 return [dict(id=r.id,type=r.event_type,recipient=mail.masked(r.recipient),tenant_id=r.tenant_id,state=r.state,attempts=r.attempts,error=r.last_error,created_at=r.created_at,sent_at=r.sent_at) for r in rows]

@router.post('/api/platform/notifications/outbox/{number}/retry')
def retry(number:str,db=Depends(get_db),_=Depends(require_super_admin)):
 row=db.get(MailOutbox,number)
 if not row or row.state!='failed' or row.event_type=='verify':raise HTTPException(409,'仅失败的普通通知可重试；验证邮件须本人重新申请')
 if not mail.ready(mail.get(db)):raise HTTPException(409,'邮件连接未启用')
 row.state='queued';row.attempts=0;row.next_attempt_at=mail.now();row.lease_until=None;db.commit();return dict(success=True)
