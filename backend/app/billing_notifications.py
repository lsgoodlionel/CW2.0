"""验签FROM消息可靠留存、确定归属后双通道分流；未知消息只提醒平台核对。"""
import hashlib,json,re,threading
from datetime import timedelta
from urllib.parse import parse_qsl
from sqlalchemy import select,func
from sqlalchemy.exc import IntegrityError
from fastapi import APIRouter,Depends,HTTPException,Request
from fastapi.responses import PlainTextResponse
from . import models,mail_service as mail,payment_config as configs,payment_crypto as crypto,payment_providers as gateway,payment_service as payments
from .billing_models import ProviderMessage,UserNotice,SubscriptionInvoice,PaymentRefund
from .payment_models import PaymentConfig,PaymentOrder
from .database import get_db,SessionLocal
from .auth_mw import current_user
from .tenant import set_current_tenant
from .routers.platform import require_super_admin

router=APIRouter(tags=['personal-notifications'])
ROUTES={
 'alipay.commerce.ec.industryinvoice.invoiceapply.notify':('开票申请状态变更','invoice'),
 'alipay.commerce.ec.invoice.merchantproduct.notify':('乐企产品开通状态','platform'),
 'alipay.trade.saas.order.changed':('支付宝SaaS订单变更','order'),
 'alipay.trade.saas.invoice.changed':('支付宝SaaS发票变更','order'),
 'alipay.trade.subscription.charge.notify':('支付宝主动续费通知','order'),
 'alipay.trade.subscription.pay.notify':('支付宝订阅可扣款通知','order'),
 'alipay.trade.subscription.refund.notify':('支付宝订阅退款通知','order'),
 'alipay.trade.refund.depositback.completed':('支付宝退款退银行卡完成通知','refund'),
 'alipay.commerce.ec.fund.sign.notify':('支付宝账户签约通知','platform'),
 'alipay.fund.trans.order.changed':('支付宝资金单据变更','platform'),
 'alipay.fund.trans.refund.success':('支付宝资金退回通知','platform'),
 'alipay.open.auth.appauth.cancelled':('支付宝应用授权取消','platform'),
}


def admins(db,tid=None):
    q=select(models.User).where(models.User.is_active.is_(True),models.User.is_super_admin.is_(tid is None))
    if tid is not None:q=q.join(models.TenantMembership,models.TenantMembership.user_id==models.User.id).where(models.TenantMembership.tenant_id==tid,models.TenantMembership.is_active.is_(True),models.TenantMembership.is_tenant_admin.is_(True))
    return list(db.scalars(q).unique())


def emit(db,key,title,message,tid=None,send_email=True,link=None):
    digest=hashlib.sha256((str(tid)+':'+key).encode()).hexdigest()
    link=link or ('/platform?tab=payments' if tid is None else '/settings/subscription')
    for user in admins(db,tid):
        condition=UserNotice.tenant_id.is_(None) if tid is None else UserNotice.tenant_id==tid
        if not db.scalar(select(UserNotice.id).where(UserNotice.user_id==user.id,condition,UserNotice.event_key==digest)):
            try:
                with db.begin_nested():db.add(UserNotice(user_id=user.id,tenant_id=tid,event_key=digest,title=title[:150],message=message[:1000],link=link));db.flush()
            except IntegrityError:pass
    if send_email:
        if tid is None:
            c=mail.get(db)
            for user in admins(db):
                if user.email and user.email_verified_at:
                    mail.enqueue(db,'platform_event',digest+':'+str(user.id),user.email,dict(result=title+'：'+message,link=(c.settings_json.get('public_origin','') if c else '')+'/platform?tab=payments'))
        else:mail.notify(db,'subscription_event',digest,tid,dict(result=title+'：'+message))


def both(db,key,title,message,tid):
    emit(db,key+':tenant',title,message,tid)
    emit(db,key+':platform',title,'租户编号 '+str(tid)+'；'+message)


def notice_scope(request,user):
    if not user:raise HTTPException(401,'请先登录')
    tid=None if user.is_super_admin else getattr(request.state,'tenant_id',None)
    if not user.is_super_admin and tid is None:raise HTTPException(403,'请先选择本企业身份')
    return tid


@router.get('/api/notifications')
def inbox(request:Request,db=Depends(get_db),user=Depends(current_user)):
    tid=notice_scope(request,user)
    if tid is not None and not any(a.id==user.id for a in admins(db,tid)):return dict(items=[],unread=0)
    q=select(UserNotice).where(UserNotice.user_id==user.id,UserNotice.tenant_id.is_(None) if tid is None else UserNotice.tenant_id==tid)
    rows=list(db.scalars(q.order_by(UserNotice.created_at.desc()).limit(100)))
    return dict(items=[{k:getattr(r,k) for k in ('id','title','message','link','read_at','created_at')} for r in rows],unread=db.scalar(select(func.count()).select_from(UserNotice).where(UserNotice.user_id==user.id,UserNotice.tenant_id.is_(None) if tid is None else UserNotice.tenant_id==tid,UserNotice.read_at.is_(None))) or 0)


@router.post('/api/notifications/{ident}/read')
def read_notice(ident:str,request:Request,db=Depends(get_db),user=Depends(current_user)):
    tid=notice_scope(request,user);row=db.get(UserNotice,ident)
    if not row or row.user_id!=user.id or row.tenant_id!=tid or tid is not None and not any(a.id==user.id for a in admins(db,tid)):raise HTTPException(404,'消息不存在')
    row.read_at=mail.now();db.commit();return dict(success=True)


@router.get('/api/platform/payments/messages')
def messages(db=Depends(get_db),_=Depends(require_super_admin)):
    current=configs.get_current(db,'alipay')
    from .identity_models import MailOutbox
    counts=dict(db.execute(select(ProviderMessage.state,func.count()).group_by(ProviderMessage.state)).all())
    mail_counts=dict(db.execute(select(MailOutbox.state,func.count()).group_by(MailOutbox.state)).all())
    return dict(gateway_url=(current.public_origin if current else '')+'/api/payments/alipay/messages',transport='HTTP',
        health=dict(messages=counts,mail=mail_counts),
        transports=[
            dict(scene='支付 / 退款结果',choice='HTTPS通知 + 验签查单',reason='服务端先核原订单、金额和主体，幂等保存；前台断线不影响权益核验'),
            dict(scene='FROM开票 / 订阅 / 产品消息',choice='HTTPS应用网关 + 持久队列',reason='当前已有公网HTTPS，优先可靠留存再分类，失败重试；不据通知直接执行资金动作'),
            dict(scene='个人消息 / 同步进度',choice='带身份鉴权的HTTP轮询',reason='页面可见时刷新，重新聚焦立即刷新；页面离线后恢复时补取持久化结果'),
            dict(scene='WebSocket长连接',choice='本版本未接入，勿在支付宝订阅时误选',reason='仅未来需要高频双向交互或无公网回调的独立连接器时再接入官方协议；不作为收款或开票成功依据'),
        ],
        setup='开发者平台当前相关消息需选择HTTP接入并将应用网关设为本地址。保留支付notify_url用于收款；无须修改OAuth授权回调。WebSocket订阅不会投递到HTTP网关。',
        routes=[dict(method=k,title=v[0],audience='平台运营' if v[1]=='platform' else '核实本地原订单/开票申请后通知对应租户管理员及平台；无法唯一关联只通知平台',effect='仅提醒/查询原业务；不按通知直接扣款、退款、开票或撤销服务期') for k,v in ROUTES.items()],
        events=[dict(id=r.id,method=r.method,state=r.state,result=r.result,tenant_id=r.tenant_id,attempts=r.attempts,created_at=r.created_at) for r in db.scalars(select(ProviderMessage).order_by(ProviderMessage.created_at.desc()).limit(100))])


@router.post('/api/payments/alipay/messages')
async def receive(request:Request,db=Depends(get_db)):
    from .payment_router import bounded_body
    set_current_tenant(None)
    try:
        raw=await bounded_body(request,65536)
        pairs=parse_qsl(raw.decode('utf-8'),keep_blank_values=True,max_num_fields=100);data=dict(pairs)
        if len(data)!=len(pairs) or data.get('sign_type')!='RSA2':raise ValueError()
        app=data.get('app_id','');notify_id=data.get('notify_id','');method=data.get('msg_method') or data.get('notify_type','')
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',notify_id) or not re.fullmatch(r'[A-Za-z0-9_.]{1,150}',method):raise ValueError()
        current=configs.get_current(db,'alipay')
        if not current or current.app_id!=app or current.environment!='production':raise ValueError()
        verified=False
        for c in db.scalars(select(PaymentConfig).where(PaymentConfig.provider=='alipay',PaymentConfig.app_id==app,PaymentConfig.merchant_id==current.merchant_id,PaymentConfig.environment=='production').order_by(PaymentConfig.created_at.desc()).limit(20)):
            try:gateway.alipay_notify(c,crypto.unseal(c.encrypted_material),data);verified=True;break
            except (ValueError,HTTPException):continue
        if not verified:raise ValueError()
        biz=crypto.json_unique(data.get('biz_content','{}'))
        if not isinstance(biz,dict):raise ValueError()
        digest=hashlib.sha256(json.dumps([method,biz],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        existing=db.scalar(select(ProviderMessage).where(ProviderMessage.app_id==app,ProviderMessage.notify_id==notify_id))
        if existing:
            if existing.digest!=digest:raise ValueError()
            return PlainTextResponse('success')
        db.add(ProviderMessage(app_id=app,notify_id=notify_id,method=method,digest=digest,encrypted_payload=crypto.seal(biz)))
        try:db.commit()
        except IntegrityError:
            db.rollback();existing=db.scalar(select(ProviderMessage).where(ProviderMessage.app_id==app,ProviderMessage.notify_id==notify_id))
            if not existing or existing.digest!=digest:raise ValueError()
        return PlainTextResponse('success')
    except (ValueError,HTTPException,UnicodeError):db.rollback();return PlainTextResponse('failure',status_code=400)


def route(db,row):
    biz=crypto.unseal(row.encrypted_payload)
    if row.method not in ROUTES:
        row.state='ignored';row.result='已验签留存，本系统未使用的产品消息不向用户群发；需接入时由平台明确配置';return
    title,kind=ROUTES[row.method]
    if kind=='invoice':
        outer=biz.get('outer_apply_id');number=biz.get('invoice_apply_id')
        candidate=db.scalar(select(SubscriptionInvoice).where(SubscriptionInvoice.id==outer)) if isinstance(outer,str) else None
        if candidate is None and isinstance(number,str):candidate=db.scalar(select(SubscriptionInvoice).where(SubscriptionInvoice.provider_apply_id==number))
        if candidate and biz.get('tax_no')==candidate.issuer_snapshot.get('tax_no'):
            from . import alipay_invoicing
            invoice=alipay_invoicing.query(db,candidate.id)
            row=db.get(ProviderMessage,row.id);row.tenant_id=invoice.tenant_id
            both(db,'provider:'+row.id,title,invoice.result,invoice.tenant_id);row.state='routed';row.result='已按本地开票申请及税号核验，查询结果通知对应管理员';return
    elif kind in {'order','refund'}:
        number=biz.get('out_trade_no');order=db.get(PaymentOrder,number) if isinstance(number,str) else None
        saved=db.get(PaymentConfig,order.config_id) if order else None
        if order and order.provider=='alipay' and saved and saved.app_id==row.app_id and biz.get('trade_no')==order.provider_trade_no:
            row.tenant_id=order.tenant_id
            # FROM消息只提供变更提示，不据可扣款通知创建扣款，也不据退订消息直接撤销权益。
            both(db,'provider:'+row.id,title,'原订阅订单 '+order.order_no+' 收到官方变更提示，请在订单页核对；未自动扣款、退款或更改服务期。',order.tenant_id)
            row.state='routed';row.result='已匹配同应用及原交易，向对应租户管理员与平台发出核验提醒';return
    emit(db,'provider:'+row.id,title,'已验签收到该类消息。'+('属于运营方接口/产品状态，请核对支付宝后台。' if kind=='platform' else '未匹配唯一的本地原订单/开票申请，未向任何租户转发，未改变权益。'))
    row.state='needs_review' if kind!='platform' else 'routed';row.result='已通知平台；未将未核实归属的消息转发给租户'


def tick():
    from .upgrade_guard import active
    if active():return
    set_current_tenant(None)
    with SessionLocal() as db:
        payments.lock(db)
        row=db.scalar(select(ProviderMessage).where(ProviderMessage.state=='received',ProviderMessage.attempts<3,(ProviderMessage.lease_until.is_(None))|(ProviderMessage.lease_until<mail.now())).order_by(ProviderMessage.created_at).with_for_update(skip_locked=True).limit(1))
        if not row:return
        row.lease_until=mail.now()+timedelta(seconds=60);row.attempts+=1;ident=row.id;db.commit()
        try:route(db,row);db.commit()
        except Exception:
            db.rollback();row=db.get(ProviderMessage,ident)
            if row.attempts>=3:
                row.state='needs_review';row.result='消息后续核验未完成，请运营方查看原业务；未自动重做资金或开票操作'
                emit(db,'provider-failed:'+row.id,'支付宝消息核验待处理',row.result)
            db.commit()
        row=db.get(ProviderMessage,ident);row.lease_until=None;db.commit()


def start():
    stop=threading.Event()
    def loop():
        while not stop.wait(15):
            try:tick()
            except Exception:pass
    thread=threading.Thread(target=loop,name='cw-alipay-from-messages',daemon=True);thread.start();return stop,thread
