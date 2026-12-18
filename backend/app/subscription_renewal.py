"""显式签约、固定价格续费与先停本地再解约。未知扣款只查原单，绝不重发扣款。"""
from types import SimpleNamespace
from contextlib import contextmanager
import threading
import hashlib,json,re,time
import uuid
from datetime import date,datetime,timedelta,timezone
from urllib.parse import urlencode
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,Field,ConfigDict
from sqlalchemy import select,text
from . import models,payment_service as pay,payment_providers as gateway,payment_crypto as crypto,billing_notifications as notices
from .payment_models import PaymentConfig,PaymentOrder
from .billing_models import PlatformBusinessConfig
from .renewal_models import SubscriptionRenewal,RenewalCycle
from .database import get_db,SessionLocal
from .payment_router import tenant_admin
from .auth_mw import current_user
from .routers.platform import require_super_admin
from .tenant import set_current_tenant
from .platform_agreements import require_acceptance

router=APIRouter(tags=['subscription-renewal'])
DEFAULTS=dict(enabled=False,sign_scene='',product_code='CYCLE_PAY_AUTH',personal_product_code='CYCLE_PAY_AUTH_P',channel='QRCODE',reminder_days=5,contract_confirmed=False)
LOCK=threading.RLock()

@contextmanager
def serial(db,tenant_id):
 # 独立会话级锁跨越业务commit，避免取消与扣款交错；失败不等待另发扣款。
 with LOCK:
  conn=None
  try:
   if db.get_bind().dialect.name=='postgresql':
    conn=db.get_bind().connect()
    if not conn.scalar(text('SELECT pg_try_advisory_lock(:key)'),{'key':740330000000+tenant_id}):raise HTTPException(409,'该企业续费正在处理中，请稍后刷新')
   yield
  finally:
   if conn:
    conn.execute(text('SELECT pg_advisory_unlock(:key)'),{'key':740330000000+tenant_id});conn.close()

def options(db):
 row=db.get(PlatformBusinessConfig,'alipay_renewal')
 return {**DEFAULTS,**(row.value if row else {})}

def out(row):
 return {k:getattr(row,k) for k in ('id','state','next_charge_date','notice_at','message','created_at','cancelled_at')}|dict(plan=row.terms.get('plan'),amount_fen=row.terms.get('amount_fen'),provider='alipay')

def owned(db,ident,tenant):
 row=db.scalar(select(SubscriptionRenewal).where(SubscriptionRenewal.id==ident,SubscriptionRenewal.tenant_id==tenant.id).with_for_update())
 if not row:raise HTTPException(404,'自动续费授权不存在')
 return row

def config_for(db,row,enabled=False):
 saved=db.get(PaymentConfig,row.config_id)
 latest,material=pay.current_config(db,'alipay',enabled=enabled)
 if not saved or (latest.app_id,latest.merchant_id,latest.environment)!=(saved.app_id,saved.merchant_id,saved.environment):raise HTTPException(409,'续费签约的收款应用、主体或环境已变化；请取消旧授权并重新确认')
 # 协议签约API使用普通biz_content，不将收款AES设置误套到授权页面。
 plain=SimpleNamespace(**{c.name:getattr(latest,c.name) for c in latest.__table__.columns});plain.encryption_mode='none'
 return plain,material

def call(db,row,method,biz):
 config,material=config_for(db,row)
 return gateway.alipay_call(config,material,method,biz)

def agreement_biz(row):
 o=row.terms['provider_options']
 return dict(external_agreement_no=row.id,personal_product_code=o['personal_product_code'],sign_scene=o['sign_scene'])

def inspect_agreement(db,row):
 result=call(db,row,'alipay.user.agreement.query',agreement_biz(row))
 if result.get('code')!='10000':raise gateway.PaymentError('支付宝协议核验未通过，请核对商家扣款产品、签约场景和应用权限；未启用自动扣款')
 if result.get('external_agreement_no')!=row.id or result.get('personal_product_code')!=row.terms['provider_options']['personal_product_code'] or result.get('sign_scene')!=row.terms['provider_options']['sign_scene']:
  raise gateway.PaymentError('已验签协议与本次企业签约号、产品或场景不一致，未开启扣款')
 number=result.get('agreement_no')
 if not isinstance(number,str) or not number or len(number)>100:raise gateway.PaymentError('支付宝协议编号缺失，未开启扣款')
 saved=crypto.unseal(row.encrypted_agreement) if row.encrypted_agreement else {}
 if saved and saved.get('agreement_no')!=number:raise gateway.PaymentError('协议编号发生冲突，已保留旧授权等待核对')
 status=result.get('status')
 if status=='NORMAL':
  row.encrypted_agreement=crypto.seal(dict(agreement_no=number))
  if row.state=='pending':row.state='active';row.message='支付宝协议已验签确认；按已确认套餐金额续费，扣款前提醒'
 elif status in {'UNSIGN','STOP','INVALID'}:row.state='cancelled';row.cancelled_at=pay.now();row.message='支付宝授权已取消或暂停，本系统不再发起扣款'
 else:raise gateway.PaymentError('协议尚未生效，未开启自动续费')
 return result

def probe_fingerprint(db,value):
 config=pay.configs.get_current(db,'alipay')
 core={k:value.get(k) for k in ('sign_scene','product_code','personal_product_code','channel')}
 core['config_id']=config.id if config else None
 return hashlib.sha256(json.dumps(core,sort_keys=True).encode()).hexdigest()

class ProbeIn(BaseModel):
 model_config=ConfigDict(extra='forbid')
 expected_revision:int=Field(ge=0)

@router.post('/api/platform/payments/alipay/renewal/test')
def test_interface(payload:ProbeIn,db=Depends(get_db),actor=Depends(require_super_admin)):
 row=db.get(PlatformBusinessConfig,'alipay_renewal')
 if not row:raise HTTPException(409,'请先保存自动续费设置，再执行只读接口校验')
 if row.revision!=payload.expected_revision:raise HTTPException(409,'设置已变化，请刷新后校验')
 value=options(db)
 if not value.get('sign_scene') or '|' not in value['sign_scene']:raise HTTPException(409,'请先保存支付宝合同确认的签约场景码')
 started=time.monotonic();diagnostic_id=uuid.uuid4().hex[:12]
 result=dict(ok=False,diagnostic_id=diagnostic_id,at=pay.now().isoformat(),fingerprint=probe_fingerprint(db,value))
 try:
  config,material=pay.current_config(db,'alipay',enabled=False)
  plain=SimpleNamespace(**{c.name:getattr(config,c.name) for c in config.__table__.columns});plain.encryption_mode='none'
  answer=gateway.alipay_call(plain,material,'alipay.user.agreement.query',dict(external_agreement_no=uuid.uuid4().hex,personal_product_code=value['personal_product_code'],sign_scene=value['sign_scene']))
  def code(key):
   raw=answer.get(key,'')
   return raw if isinstance(raw,str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,100}',raw) else ''
  result.update(code=code('code'),sub_code=code('sub_code'))
  if result['code']=='40004' and result['sub_code'] in {'USER_AGREEMENT_NOT_EXIST','USER_AGREEMENT_NOT_EXSIT','AGREEMENT_NOT_EXIST','AGREEMENT_NOT_EXSIT'}:
   result.update(ok=True,message='协议查询响应验签通过，随机测试协议不存在（预期）；未签约、未扣款。产品合同、签约入口及本人授权仍须分别核实')
  elif result['code']=='40006' or 'PERMISSION' in result['sub_code'].upper():result['message']='响应已验签，但当前应用协议查询权限不足；请核对商家扣款产品与应用授权，不要重复付款'
  else:result['message']='响应已验签，但结果非预期；请按返回代码核对产品、场景码与应用主体。未开启签约或扣款'
 except (gateway.PaymentError,HTTPException):result['message']='未取得可验证的协议查询结果，请检查已保存收款材料、证书有效期及网络；未签约或扣款'
 result['elapsed_ms']=int((time.monotonic()-started)*1000)
 # 探针不改变启用、合同确认或版本；不留上游正文、个人资料或协议编号。
 from .identity_models import PlatformAudit
 row=db.scalar(select(PlatformBusinessConfig).where(PlatformBusinessConfig.key=='alipay_renewal').with_for_update().execution_options(populate_existing=True))
 if not row or row.revision!=payload.expected_revision or probe_fingerprint(db,{**DEFAULTS,**row.value})!=result['fingerprint']:
  db.rollback();raise HTTPException(409,'校验期间配置已变化，结果未保存；请刷新后重新校验')
 row.value={**row.value,'read_only_test':result}
 db.add(PlatformAudit(actor_id=actor.id,actor=actor.username,action='自动续费只读接口校验',reason=result['message']+'；诊断'+diagnostic_id,method='POST',path='/api/platform/payments/alipay/renewal/test',status_code=200))
 db.commit();return result

class ConfigIn(BaseModel):
 model_config=ConfigDict(extra='forbid')
 expected_revision:int=Field(ge=0)
 enabled:bool=False
 sign_scene:str=Field(default='',max_length=64)
 product_code:str=Field(default='CYCLE_PAY_AUTH',pattern=r'^CYCLE_PAY_AUTH$')
 personal_product_code:str=Field(default='CYCLE_PAY_AUTH_P',pattern=r'^CYCLE_PAY_AUTH_P$')
 channel:str=Field(default='QRCODE',pattern=r'^(QRCODE|ALIPAYAPP)$')
 reminder_days:int=Field(default=5,ge=5,le=30)
 contract_confirmed:bool=False

@router.get('/api/platform/payments/alipay/renewal')
def admin_read(db=Depends(get_db),_=Depends(require_super_admin)):
 row=db.get(PlatformBusinessConfig,'alipay_renewal')
 value=options(db);check=value.get('read_only_test',{});value['read_only_test']={**check,'current':bool(check and check.get('fingerprint')==probe_fingerprint(db,value))}
 return dict(config=value,revision=row.revision if row else 0,help='另行开通支付宝商家扣款并核对网页签约场景；普通网页支付成功不证明具备扣款权限。微信、Stripe自动续费暂未接入。')

@router.put('/api/platform/payments/alipay/renewal')
def admin_save(payload:ConfigIn,db=Depends(get_db),_=Depends(require_super_admin)):
 pay.lock(db);row=db.scalar(select(PlatformBusinessConfig).where(PlatformBusinessConfig.key=='alipay_renewal').with_for_update())
 if payload.expected_revision!=(row.revision if row else 0):raise HTTPException(409,'自动续费配置已变化，请刷新')
 if payload.enabled:
  config,_=pay.current_config(db,'alipay')
  if config.environment!='production' or not payload.contract_confirmed or '|' not in payload.sign_scene:raise HTTPException(422,'请先确认正式商家扣款产品已开通，并填写支付宝合同确认的签约场景码')
 if not row:row=PlatformBusinessConfig(key='alipay_renewal',revision=0);db.add(row)
 value=payload.model_dump(exclude={'expected_revision'})
 previous=(row.value or {}).get('read_only_test',{})
 if previous.get('fingerprint')==probe_fingerprint(db,value):value['read_only_test']=previous
 row.value=value;row.revision+=1;db.commit();return admin_read(db)

@router.get('/api/billing/renewals')
def read(db=Depends(get_db),tenant=Depends(tenant_admin)):
 return dict(available=bool(options(db)['enabled']),other_providers='微信、Stripe等自动续费预留，尚不能签约或扣款',items=[out(r) for r in db.scalars(select(SubscriptionRenewal).where(SubscriptionRenewal.tenant_id==tenant.id).order_by(SubscriptionRenewal.created_at.desc()))])

class StartIn(BaseModel):
 model_config=ConfigDict(extra='forbid')
 plan_code:str=Field(max_length=20)
 quote_token:str=Field(pattern=r'^[0-9a-f]{64}$')
 agreements:dict[str,str]
 confirmed:bool=False

@router.post('/api/billing/renewals',status_code=201)
def begin(payload:StartIn,db=Depends(get_db),tenant=Depends(tenant_admin),actor=Depends(current_user)):
 pay.lock(db);tenant=db.scalar(select(models.Tenant).where(models.Tenant.id==tenant.id).with_for_update().execution_options(populate_existing=True))
 o=options(db)
 if not o['enabled']:raise HTTPException(409,'平台尚未开通自动续费；可继续按次购买套餐')
 if not payload.confirmed:raise HTTPException(422,'请明确确认自动续费的套餐、金额、日期与取消方式')
 terms=require_acceptance(db,payload.agreements,{'service','privacy','renewal'})
 q=pay.quote(db,tenant,payload.plan_code)
 if q['quote_token']!=payload.quote_token or q['requires_replace_confirmation'] or tenant.plan!=payload.plan_code or not tenant.expires_at:raise HTTPException(409,'自动续费只针对当前有明确服务期的同套餐；请先完成一次购买或续费后再开通')
 if db.scalar(select(SubscriptionRenewal.id).where(SubscriptionRenewal.tenant_id==tenant.id,SubscriptionRenewal.state.in_(('pending','active','cancel_pending','paused')))):
  raise HTTPException(409,'已有待签约或未结束的自动续费，请先查看或取消原授权')
 due=date.fromisoformat(tenant.expires_at)+timedelta(days=1)
 due=due.replace(day=min(due.day,28))
 if due<=pay.today()+timedelta(days=o['reminder_days']):raise HTTPException(409,'距下次扣款不足提醒期，请先手动续费，再开通后续自动续费')
 config,_=pay.current_config(db,'alipay')
 if config.environment!='production':raise HTTPException(409,'本入口只办理正式商家扣款；合成测试不能产生正式授权')
 row=SubscriptionRenewal(id=uuid.uuid4().hex,tenant_id=tenant.id,creator_id=actor.id,config_id=config.id,next_charge_date=due.isoformat(),
  terms=dict(plan=q['plan'],amount_fen=q['amount_fen'],agreements=terms,provider_options=o,accepted_at=pay.now().isoformat(),subscription=pay.snapshot(tenant)),state='pending')
 db.add(row);db.commit()
 return dict(agreement=out(row),checkout=sign_url(db,row))

def sign_url(db,row):
 config,material=config_for(db,row,enabled=True);o=row.terms['provider_options'];p=row.terms['plan']
 biz={**agreement_biz(row),'product_code':o['product_code'],'access_params':{'channel':o['channel']},'period_rule_params':dict(period_type='MONTH',period='1' if p['billing_cycle']=='month' else '12',execute_time=row.next_charge_date,single_amount=format(row.terms['amount_fen']/100,'.2f'))}
 params=gateway.alipay_params(config,material,'alipay.user.agreement.page.sign',biz)
 params.update(return_url=config.public_origin+'/settings/subscription?renewal='+row.id)
 return dict(kind='redirect',url=gateway.ALIPAY[config.environment]+'?'+urlencode(gateway.alipay_sign(material,params)))

@router.post('/api/billing/renewals/{ident}/checkout')
def continue_sign(ident:str,db=Depends(get_db),tenant=Depends(tenant_admin)):
 row=owned(db,ident,tenant)
 if not options(db)['enabled'] or row.state!='pending' or date.fromisoformat(row.next_charge_date)<=pay.today():raise HTTPException(409,'该待签约授权已失效或暂停，请取消后重新确认')
 require_acceptance(db,{k:v['digest'] for k,v in row.terms['agreements'].items()},{'service','privacy','renewal'})
 return sign_url(db,row)

@router.post('/api/billing/renewals/{ident}/refresh')
def refresh(ident:str,db=Depends(get_db),tenant=Depends(tenant_admin)):
 with serial(db,tenant.id):return _refresh(ident,db,tenant)

def _refresh(ident,db,tenant):
 row=owned(db,ident,tenant)
 if row.state in {'cancelled','restored'}:return out(row)
 try:
  if row.state=='cancel_pending':return _cancel(ident,db,tenant)
  inspect_agreement(db,row);db.commit();return out(row)
 except gateway.PaymentError as exc:db.rollback();raise HTTPException(409,str(exc)) from None

@router.post('/api/billing/renewals/{ident}/cancel')
def cancel(ident:str,db=Depends(get_db),tenant=Depends(tenant_admin)):
 with serial(db,tenant.id):return _cancel(ident,db,tenant)

def _cancel(ident,db,tenant):
 row=owned(db,ident,tenant)
 if row.state in {'cancelled','restored'}:return out(row)
 row.state='cancel_pending';row.cancelled_at=pay.now();row.message='本地已停止后续扣款；正在核实支付宝解约，已付服务期保持';db.commit()
 try:
  result=call(db,row,'alipay.user.agreement.unsign',{**agreement_biz(row),'operate_type':'confirm'})
  if result.get('code')!='10000':raise gateway.PaymentError('支付宝解约尚未确认，可稍后重试；本地扣款已停止')
  row.state='cancelled';row.message='自动续费已取消，支付宝解约已验签；已付服务期保持'
 except (gateway.PaymentError,HTTPException):row.message='本地已停止扣款，支付宝解约待确认；请刷新重试或在支付宝授权管理中解除'
 notices.emit(db,'renew-cancel:'+row.id,'自动续费已停止',row.message,row.tenant_id);db.commit();return out(row)


def process(db,row):
 with serial(db,row.tenant_id):
  db.refresh(row)
  return _process(db,row)

def _process(db,row):
 # 调用方持有行锁；每次扣款前再核当前价格、协议、租户状态和提前通知。
 if row.state!='active':return
 o=options(db)
 if not o['enabled']:return
 due=date.fromisoformat(row.next_charge_date);today=pay.today()
 if today<due-timedelta(days=o['reminder_days']):return
 cycle=db.scalar(select(RenewalCycle).where(RenewalCycle.renewal_id==row.id,RenewalCycle.due_date==row.next_charge_date))
 if cycle:
  order=db.get(PaymentOrder,cycle.order_no)
  if cycle.state in {'submitted','unknown'}:
   try:pay.refresh(db,order)
   except (gateway.PaymentError,HTTPException):return
  finish_cycle(db,row,cycle,order);return
 tenant=db.get(models.Tenant,row.tenant_id)
 try:
  q=pay.quote(db,tenant,row.terms['plan']['code'])
  if q['plan']!=row.terms['plan'] or q['amount_fen']!=row.terms['amount_fen'] or tenant.expires_at!=row.terms['subscription']['expires_at']:raise HTTPException(409,'当前套餐、价格、人数或服务期已变化，请重新确认授权')
  require_acceptance(db,{k:v['digest'] for k,v in row.terms['agreements'].items()},{'service','privacy','renewal'})
  config_for(db,row,enabled=True)
 except HTTPException:
  row.state='paused';row.message='套餐、服务期、条款或收款配置已变化，暂停扣款，请取消旧授权并重新确认';db.commit();return
 if row.notice_at is None:
  notices.emit(db,'renew-remind:'+row.id+':'+row.next_charge_date,'自动续费扣款提醒',f"{row.terms['plan']['name']}，预计{row.next_charge_date}扣款{row.terms['amount_fen']/100:.2f}元。可从企业信息→套餐与支付随时取消；取消不影响已付服务期。",row.tenant_id)
  row.notice_at=pay.now();db.commit();return
 if today<due:return
 from .identity_models import MailOutbox
 import hashlib
 event_key=hashlib.sha256((str(row.tenant_id)+':renew-remind:'+row.id+':'+row.next_charge_date).encode()).hexdigest()
 delivered=db.scalar(select(MailOutbox.sent_at).where(MailOutbox.tenant_id==row.tenant_id,MailOutbox.event_key.startswith(event_key+':'),MailOutbox.state=='sent').order_by(MailOutbox.sent_at).limit(1))
 if not delivered or pay.now()-delivered<timedelta(days=o['reminder_days']):
  row.message='提醒邮件尚未确认发送或等待期不足，不发起扣款；请核对通知邮箱或手动续费';db.commit();return
 if today>due:
  row.state='paused';row.message='已错过约定扣款日，未补扣，请手动续费后重新签约';db.commit();return
 if pay.now()-row.notice_at<timedelta(days=o['reminder_days']):
  row.message='扣款提醒等待期尚未满足，不发起扣款；本期请手动续费';db.commit();return
 try:inspect_agreement(db,row)
 except (gateway.PaymentError,HTTPException):row.message='扣款前协议核对未完成，本期未发起扣款';db.commit();return
 if row.state!='active':db.commit();return
 # create_order核现价并创建持久化原单；下一次只允许查询这笔，不重发扣款。
 actor=db.get(models.User,row.creator_id)
 if not actor or not actor.is_active:
  row.state='paused';row.message='原签约发起账号已停用，请本企业管理员重新确认授权';db.commit();return
 order=pay.create_order(db,tenant,actor,'alipay',row.terms['plan']['code'],'renew-'+row.id+'-'+due.isoformat(),False,q['quote_token'],accepted_agreements=row.terms['agreements'])
 cycle=RenewalCycle(id=uuid.uuid4().hex,renewal_id=row.id,due_date=row.next_charge_date,order_no=order.order_no,state='submitted',message='已建立唯一周期订单；请求结果未知时仅查单')
 order.plan_snapshot={**order.plan_snapshot,'automatic_renewal':row.id}
 db.add(cycle);order.checkout_data={'kind':'automatic','renewal_id':row.id};db.commit()
 try:
  config,material=config_for(db,row,enabled=True)
  result=gateway.alipay_call(config,material,'alipay.trade.pay',dict(out_trade_no=order.order_no,product_code='CYCLE_PAY_AUTH',subject='CW订阅续费 '+row.terms['plan']['name'],total_amount=format(order.amount_fen/100,'.2f'),agreement_params=dict(agreement_no=crypto.unseal(row.encrypted_agreement)['agreement_no'])))
  if result.get('code')=='10000':pay.refresh(db,order)
  else:cycle.state='unknown';cycle.message='扣款未确认；仅查原单，不重复扣款';db.commit()
 except (gateway.PaymentError,HTTPException):cycle.state='unknown';cycle.message='扣款结果待核，仅查原单';db.commit()
 finish_cycle(db,row,cycle,order)

def finish_cycle(db,row,cycle,order):
 if order.state=='paid' and order.fulfillment=='applied':
  cycle.state='paid';cycle.message='已验签收款并发放本期权益'
  tenant=db.get(models.Tenant,row.tenant_id);row.terms={**row.terms,'subscription':pay.snapshot(tenant)}
  next_due=pay.extend(date.fromisoformat(row.next_charge_date),1 if row.terms['plan']['billing_cycle']=='month' else 12)+timedelta(days=1)
  row.next_charge_date=next_due.isoformat();row.notice_at=None;row.message='本期已续费，下期扣款前重新提醒'
  notices.emit(db,'renew-paid:'+cycle.id,'自动续费已完成',row.terms['plan']['name']+'本期到账核对通过，服务期已顺延。',row.tenant_id)
 elif order.state=='closed':cycle.state='closed';row.state='paused';row.message='本期未收款，暂停自动续费，可手动购买'
 db.commit()

def tick(db):
 from .upgrade_guard import active
 if active():return
 for row in db.scalars(select(SubscriptionRenewal).where(SubscriptionRenewal.state=='active').with_for_update(skip_locked=True)):
  process(db,row)

def start():
 stop=threading.Event()
 def loop():
  while not stop.wait(60):
   set_current_tenant(None)
   try:
    with LOCK,SessionLocal() as db:tick(db)
   except Exception:pass
   finally:set_current_tenant(None)
 worker=threading.Thread(target=loop,name='subscription-renewal',daemon=True);worker.start();return stop,worker
