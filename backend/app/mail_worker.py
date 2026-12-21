"""有界事务邮件队列；投递与资金/权益处理分开，不在支付回调内连SMTP。"""
import threading
from datetime import timedelta,date
from email.message import EmailMessage
from email.utils import formataddr
from sqlalchemy import select,func
from .database import SessionLocal
from .tenant import set_current_tenant
from . import models,mail_service as mail
from .identity_models import MailOutbox,EmailChallenge

def reminders(db):
 c=mail.get(db)
 day=(mail.now()+timedelta(hours=8)).date()
 for tenant in db.scalars(select(models.Tenant).where(models.Tenant.is_active.is_(True))):
  if not tenant.expires_at or tenant.status=='suspended':continue
  event=mail.expiry_event(mail.days_to_expiry(tenant,day))
  if event:
   from .billing_notifications import emit
   key=f'expiry:{tenant.id}:{tenant.expires_at}:{event}'
   link='/settings/subscription?renew=manual&expires='+tenant.expires_at
   title=mail.TEMPLATES[event]['label']+' · 订阅提醒'
   emit(db,key,title,'本次服务期截止 '+tenant.expires_at+'。打开套餐与支付可核对当前状态及手动续费选项。',tenant.id,send_email=False,link=link)
   if mail.ready(c):
    mail.notify(db,event,key,tenant.id,dict(expires_at=tenant.expires_at,link=c.settings_json['public_origin']+link))
 if mail.ready(c) and day.day<=3:
  from .payment_models import PaymentOrder
  from decimal import Decimal
  end=day.replace(day=1);start=(end-timedelta(days=1)).replace(day=1)
  for tid,count,total in db.execute(select(PaymentOrder.tenant_id,func.count(),func.sum(PaymentOrder.amount_fen)).where(PaymentOrder.state=='paid',PaymentOrder.paid_at>=mail.now().replace(year=start.year,month=start.month,day=1,hour=0,minute=0,second=0,microsecond=0)-timedelta(hours=8),PaymentOrder.paid_at<mail.now().replace(year=end.year,month=end.month,day=1,hour=0,minute=0,second=0,microsecond=0)-timedelta(hours=8)).group_by(PaymentOrder.tenant_id)):
   mail.notify(db,'monthly_statement','month:'+str(tid)+':'+start.strftime('%Y-%m'),tid,dict(period=start.strftime('%Y-%m'),order_count=count,amount=format(Decimal(total)/100,'.2f')))
 db.commit()

def tick():
 from .upgrade_guard import active
 if active():return
 set_current_tenant(None)
 with SessionLocal() as db:
  c=mail.get(db)
  reminders(db)
  if not mail.ready(c):return
  # 每轮最多20封，单次网络8秒；队列/唯一事件键跨进程保留。
  for _ in range(20):
   db.expire_all()
   c=mail.get(db)
   if not mail.ready(c):break
   mail.lock(db)
   row=db.scalar(select(MailOutbox).where(MailOutbox.state.in_(['queued','sending']),MailOutbox.next_attempt_at<=mail.now(),(MailOutbox.lease_until.is_(None))|(MailOutbox.lease_until<mail.now())).order_by(MailOutbox.created_at).with_for_update(skip_locked=True).limit(1))
   if not row:break
   if row.attempts>=3:
    row.state='failed';row.last_error='此前投递中断且达到次数限制，可能已发送；请核收件再决定重试';row.lease_until=None;db.commit();continue
   if row.event_type.startswith('expiry_') or row.event_type=='expired':
    tenant=db.get(models.Tenant,row.tenant_id)
    day=(mail.now()+timedelta(hours=8)).date()
    event=mail.expiry_event(mail.days_to_expiry(tenant,day)) if tenant and tenant.is_active and tenant.status!='suspended' else None
    if event!=row.event_type or not row.event_key.startswith(f'expiry:{tenant.id}:{tenant.expires_at}:{event}:') or not mail.merged_templates(c)[event]['enabled']:
     row.state='canceled';row.last_error='订阅期限、提醒日或模板已变化，停止旧提醒';db.commit();continue
   if row.event_type=='verify':
    challenge=db.get(EmailChallenge,row.event_key.removeprefix('verify:'))
    if not challenge or challenge.used_at or challenge.expires_at<=mail.now():
     row.state='canceled';row.last_error='验证已完成或过时，不再发送，请按需要重新申请';db.commit();continue
   if row.event_type=='platform_event' and not db.scalar(select(models.User.id).where(models.User.is_active.is_(True),models.User.is_super_admin.is_(True),models.User.email==row.recipient,models.User.email_verified_at.is_not(None))):
    row.state='canceled';row.last_error='平台收件账号已停用、降权或邮箱已变化，取消旧通知';db.commit();continue
   if row.tenant_id and row.event_type not in {'verify','activated','password_changed','email_changed','account_recovery','test'} and row.recipient not in mail.recipients(db,row.tenant_id):
    row.state='canceled';row.last_error='收件身份或本企业通知地址已变化，取消旧队列投递';db.commit();continue
   row.state='sending';row.lease_until=mail.now()+timedelta(seconds=60);row.attempts+=1;number=row.id;db.commit()
   try:
    content=mail.unseal(row.encrypted_message);message=EmailMessage()
    message['Subject']=content['subject'];message['From']=formataddr((c.settings_json['sender_name'],c.settings_json['sender_email']));message['To']=row.recipient
    message['Message-ID']='<cw-'+row.id+'@'+c.settings_json['sender_email'].rsplit('@',1)[1]+'>'
    message.set_content(content['body'],charset='utf-8')
    client=mail.smtp(c)
    try:
     refused=client.send_message(message,from_addr=c.settings_json['sender_email'],to_addrs=[row.recipient])
     if refused:raise ValueError('recipient refused')
    finally:client.close()
    row=db.get(MailOutbox,number);row.state='sent';row.sent_at=mail.now();row.last_error=''
   except Exception as exc:
    db.rollback();row=db.get(MailOutbox,number);row.state='failed' if row.attempts>=3 else 'queued';row.last_error=mail.error_message(exc);row.next_attempt_at=mail.now()+timedelta(minutes=1 if row.attempts<=1 else 5)
   row.lease_until=None;db.commit()

def start():
 stop=threading.Event()
 def loop():
  while not stop.wait(30):
   try:tick()
   except Exception:pass  # 不将正文、邮箱授权码或验证码写入诊断日志。
 thread=threading.Thread(target=loop,name='cw-mail-outbox',daemon=True);thread.start();return stop,thread
