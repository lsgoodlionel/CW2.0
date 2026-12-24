"""套餐订单及一次性权益发放；金额以分持久化，客户端不决定价格或配额。"""
import calendar
import hashlib
import uuid
import json
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation
from sqlalchemy import select
from fastapi import HTTPException
from . import models,subscription,payment_crypto as crypto,payment_config as configs,payment_providers as gateways
from .payment_models import PaymentOrder,PaymentConfig,PaymentEvent,SubscriptionGrant

def now():return datetime.now(timezone.utc).replace(tzinfo=None)
def today():return (now()+timedelta(hours=8)).date()
def snapshot(tenant):
    state = {k:getattr(tenant,k) for k in ('plan','status','expires_at','max_users','is_active')}
    if getattr(tenant, 'plan_limits', None) is not None:
        state['plan_limits'] = tenant.plan_limits
    return state

def restore_snapshot(tenant, state):
    for key in ('plan','status','expires_at','max_users','is_active','plan_limits'):
        if key in state or key == 'plan_limits':
            setattr(tenant, key, state.get(key))
def lock(db):
    if db.get_bind().dialect.name=='sqlite':
        c=db.connection()
        if not c.connection.driver_connection.in_transaction:c.exec_driver_sql('BEGIN IMMEDIATE')

def current_config(db,provider,enabled=True):
    config=configs.get_current(db,provider)
    if config is None:raise HTTPException(409,'该支付通道尚未配置')
    material=crypto.unseal(config.encrypted_material)
    if not configs.validate(config,material)['ready'] or enabled and not config.enabled:
        raise HTTPException(409,'支付通道未启用或校验未通过，请联系平台管理员')
    return config,material

def effective_config(db,order):
    saved=db.get(PaymentConfig,order.config_id)
    if saved is None:raise HTTPException(409,'订单关联支付配置缺失')
    latest=configs.get_current(db,order.provider)
    # 同主体/环境的新证书或私钥版本可以接续旧订单；不能把旧订单转给其他收款主体。
    if latest and (latest.app_id,latest.merchant_id,latest.environment)==(saved.app_id,saved.merchant_id,saved.environment):
        material=crypto.unseal(latest.encrypted_material)
        if configs.validate(latest,material)['ready']:return latest,material
    material=crypto.unseal(saved.encrypted_material)
    if not configs.validate(saved,material)['ready']:raise HTTPException(409,'订单支付证书已失效，请补充同主体的新版本后核对')
    return saved,material

def quote(db,tenant,plan_code):
    from .routers.platform import plan_catalog
    from .plan_limits import member_count
    plan=next((p for p in plan_catalog(db) if p['code']==plan_code and p['is_active']),None)
    if not plan or plan['billing_cycle'] not in {'month','year'}:raise HTTPException(409,'仅启用且有月/年计费周期的套餐可在线购买')
    amount=Decimal(str(plan['price']))*100
    if not amount.is_finite() or amount!=amount.to_integral_value() or not 1<=amount<=100000000:
        raise HTTPException(409,'在线支付套餐价格须为0.01至100万元；免费或人工报价套餐不进入收银台')
    if plan['max_users'] and plan['max_users']<subscription.user_count(db,tenant.id):raise HTTPException(409,'所选套餐人数上限低于现有成员数，请先调整成员或选择更高套餐')
    limits = plan.get('plan_limits')
    account_limit = (limits or {}).get('max_members', 0)
    if account_limit and account_limit < member_count(db, tenant.id):
        raise HTTPException(409,'所选套餐账号总数低于现有成员账号数，请先调整成员或选择更高套餐')
    if not tenant.is_active or tenant.status=='suspended':raise HTTPException(409,'租户已停用，付款不会自动解除停用，请联系平台管理员')
    replace=tenant.plan!='trial' and (not tenant.expires_at or tenant.expires_at>=today().isoformat()) and (tenant.plan!=plan_code or not tenant.expires_at)
    token_data = {'tenant_id':tenant.id,'subscription':snapshot(tenant),'plan':plan['code'],'name':plan['name'],'amount':int(amount),'max_users':plan['max_users'],'cycle':plan['billing_cycle']}
    if limits is not None:
        token_data['plan_limits'] = limits
    token=hashlib.sha256(json.dumps(token_data,sort_keys=True).encode()).hexdigest()
    start=today()
    if tenant.plan==plan_code and tenant.expires_at and tenant.expires_at>=start.isoformat() and not replace:
        start=date.fromisoformat(tenant.expires_at)+timedelta(days=1)
    end=extend(start,1 if plan['billing_cycle']=='month' else 12)
    policy_snapshot = {'plan_limits': limits} if limits is not None or tenant.plan_limits is not None else {}
    return dict(estimated_start=start.isoformat(),estimated_end=end.isoformat(),quote_token=token,plan={**{k:plan[k] for k in ('code','name','max_users','billing_cycle')},**policy_snapshot,'price':format(Decimal(str(plan['price'])),'.2f')},amount_fen=int(amount),currency='CNY',
        current=snapshot(tenant),requires_replace_confirmation=replace,
        policy='同套餐有效期续费顺延；到期/试用从付款日开始。变更套餐或把人工不限期改为付费周期：立即替换，从付款日计新周期，不折算旧剩余时长、不自动退款，须明确确认。')

def create_order(db,tenant,user,provider,plan_code,idempotency_key,accept_replace,quote_token=None,replacement_for=None,accepted_agreements=None):
    lock(db)
    tenant=db.scalar(select(models.Tenant).where(models.Tenant.id==tenant.id).with_for_update().execution_options(populate_existing=True))
    existing=db.scalar(select(PaymentOrder).where(PaymentOrder.tenant_id==tenant.id,PaymentOrder.idempotency_key==idempotency_key))
    if existing:
        if existing.provider!=provider or existing.plan_code!=plan_code or (existing.replaces_order_no or None)!=(replacement_for or None):raise HTTPException(409,'重复请求标识已用于其他支付订单')
        return existing
    from .renewal_models import RenewalCycle
    unsettled=db.scalar(select(RenewalCycle.id).join(PaymentOrder,PaymentOrder.order_no==RenewalCycle.order_no).where(PaymentOrder.tenant_id==tenant.id,PaymentOrder.state=='pending',RenewalCycle.state.in_(('submitted','unknown'))).limit(1))
    if unsettled:raise HTTPException(409,'已有自动续费扣款结果待核，请先核对原订单，不要重复手动付款')
    config,_=current_config(db,provider)
    if replacement_for:
        previous=db.get(PaymentOrder,replacement_for)
        if not previous or previous.tenant_id!=tenant.id:raise HTTPException(404,'原订单不存在')
        if previous.state=='paid' or previous.state=='pending' and previous.expires_at>now():raise HTTPException(409,'原单已收款或仍可付款，请先核对，不重复发起')
    q=quote(db,tenant,plan_code)
    if quote_token is not None and quote_token!=q['quote_token']:raise HTTPException(409,'报价或当前订阅已变化，请刷新报价并重新确认；未创建付款订单')
    if q['requires_replace_confirmation'] and not accept_replace:raise HTTPException(409,'请先确认替换旧套餐服务期的规则，再创建支付订单')
    if db.scalar(select(PaymentOrder.order_no).where(PaymentOrder.tenant_id==tenant.id,PaymentOrder.state=='pending',PaymentOrder.expires_at>now())):
        raise HTTPException(409,'已有待支付订单，请先继续支付或等待其到期后再购买，避免重复付款')
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant.id))
    buyer_identity={'company_name':company.name.strip()[:200] if company else '',
                    'tenant_name':tenant.name[:200], 'source':'下单时本企业资料快照'}
    stripe_options = {}
    if provider == 'stripe':
        from .stripe_product_setup import checkout_documents
        stripe_options['stripe_adaptive_pricing'] = True
        if config.environment == 'sandbox' and checkout_documents(db, config)['invoice_creation']:
            stripe_options['stripe_invoice_creation'] = True
    order=PaymentOrder(order_no='CW'+uuid.uuid4().hex,tenant_id=tenant.id,creator_id=user.id,provider=provider,config_id=config.id,
        amount_fen=q['amount_fen'],plan_code=plan_code,plan_snapshot={**q['plan'],**stripe_options,'buyer_identity':buyer_identity,'agreements':accepted_agreements or {},'replace_confirmed':bool(q['requires_replace_confirmation'] and accept_replace),'months':1 if q['plan']['billing_cycle']=='month' else 12},
        tenant_snapshot=q['current'],expires_at=now()+timedelta(minutes=30),idempotency_key=idempotency_key,replaces_order_no=replacement_for)
    db.add(order);db.commit();return order

def order_out(order):
    return {**{k:getattr(order,k) for k in ('order_no','tenant_id','provider','amount_fen','currency','plan_code','plan_snapshot','state','fulfillment','issue','provider_trade_no','expires_at','paid_at','created_at','tenant_hidden','replaces_order_no')},'checkout_expired':bool(order.state=='pending' and order.expires_at<=now()),
            'presentment':order.checkout_data.get('stripe_presentment') if order.provider == 'stripe' else None,
            'awaiting_payment_time':bool(order.state in {'pending','paid'} and not order.paid_at and order.fulfillment=='needs_review' and order.issue==MISSING_PAYMENT_TIME)}

def checkout(db,order):
    if order.checkout_data.get('kind')=='automatic':raise HTTPException(409,'该订单为自动续费扣款原单，只能核对到账，不能另开收银台重复付款')
    if order.state!='pending' or order.expires_at<=now():raise HTTPException(409,'订单已处理或收银台已过期，请核对订单状态后创建新订单')
    tenant=db.get(models.Tenant,order.tenant_id)
    if not tenant or not tenant.is_active or tenant.status=='suspended':raise HTTPException(409,'租户已停用，不再发起付款，请联系平台管理员')
    config,material=effective_config(db,order)
    current=configs.get_current(db,order.provider)
    if not current or not current.enabled:raise HTTPException(409,'支付通道已停用，不再打开新收银台；已付款结果仍可核验')
    if (current.app_id,current.merchant_id,current.environment)!=(config.app_id,config.merchant_id,config.environment):raise HTTPException(409,'收款主体或环境已变更，本订单只可核对已发生的付款，不再打开收银台')
    if order.checkout_data:return {**order.checkout_data,'environment':config.environment}
    if order.provider=='stripe':order.expires_at=max(order.expires_at,now()+timedelta(minutes=30,seconds=5))
    result=gateways.checkout(config,material,order)
    order.checkout_data=result;db.commit()
    return {**result,'environment':config.environment}

def extend(start,months):
    m=start.month-1+months;y=start.year+m//12;m=m%12+1
    return date(y,m,min(start.day,calendar.monthrange(y,m)[1]))-timedelta(days=1)

MISSING_PAYMENT_TIME='支付时间缺失，须核对网关原始记录后再维护服务期'

def verified_payment_time(order,data):
    """仅解析已验签、身份及金额已核对的数据，不以回调接收时间冒充支付时间。"""
    fields=('gmt_payment','send_pay_date') if order.provider=='alipay' else ('success_time',)
    for field in fields:
        raw=data.get(field)
        if not isinstance(raw,str) or not raw.strip():continue
        try:
            moment=datetime.fromisoformat(raw.strip().replace('Z','+00:00'))
            if moment.tzinfo is None:moment=moment.replace(tzinfo=timezone(timedelta(hours=8)))
            moment=moment.astimezone(timezone.utc).replace(tzinfo=None)
            if moment>now()+timedelta(minutes=5) or moment<order.created_at-timedelta(minutes=5):continue
            return moment
        except (ValueError,TypeError):continue
    return None

def apply_entitlement(db,order):
    from .plan_limits import member_count
    if db.get(SubscriptionGrant,order.order_no):return
    tenant=db.scalar(select(models.Tenant).where(models.Tenant.id==order.tenant_id).with_for_update().execution_options(populate_existing=True))
    config=db.get(PaymentConfig,order.config_id)
    if config.environment=='sandbox':order.fulfillment='sandbox_verified';order.issue='沙箱支付已核验，不改变正式租户权益';return
    p=order.plan_snapshot;before=snapshot(tenant)
    account_limit=(p.get('plan_limits') or {}).get('max_members',0)
    issue=''
    if not order.paid_at:issue=MISSING_PAYMENT_TIME
    elif not tenant.is_active or tenant.status=='suspended':issue='租户已停用，已收款但不自动解除停用'
    elif p['max_users'] and p['max_users']<subscription.user_count(db,tenant.id):issue='现有成员数超过订单套餐配额'
    elif account_limit and account_limit < member_count(db,tenant.id):issue='现有成员账号总数超过订单套餐配额'
    elif tenant.plan!=order.tenant_snapshot['plan']:issue='下单后租户套餐已变更，请核验并人工处理本次权益'
    elif p['replace_confirmed'] and before!=order.tenant_snapshot:issue='已确认替换的原订阅发生变化，请重新核验，未覆盖新设置'
    elif tenant.plan!='trial' and not tenant.expires_at and not p['replace_confirmed']:issue='当前为人工不限期订阅，未确认替换服务期'
    if issue:order.fulfillment='needs_review';order.issue=issue;return
    start=(order.paid_at+timedelta(hours=8)).date()
    if tenant.plan==order.plan_code and tenant.expires_at and tenant.expires_at>=start.isoformat() and not p['replace_confirmed']:
        start=date.fromisoformat(tenant.expires_at)+timedelta(days=1)
    tenant.plan=order.plan_code;tenant.status='active';tenant.expires_at=extend(start,p['months']).isoformat();tenant.max_users=p['max_users']
    if 'plan_limits' in p:
        tenant.plan_limits=p['plan_limits']
    db.add(SubscriptionGrant(order_no=order.order_no,before=before,after=snapshot(tenant)))
    order.fulfillment='applied';order.issue=''
    db.add(models.OperationLog(tenant_id=tenant.id,action_type='user',action='套餐支付权益生效',method='POST',path='/api/payments',
        summary=order.order_no+'；已验签收款，按下单快照一次性更新套餐及期限',status_code=200))

def accept(db,order,data,source,raw_digest):
    """仅调用方验签后使用；回调与主动查单汇入同一持久化状态机。"""
    lock(db)
    # 同一企业的替代订单可能由不同回调同时到账；先锁企业行，再读整条链。
    # 与 create_order 的锁顺序保持一致，避免两个订单各自授予一次权益。
    db.scalar(select(models.Tenant).where(models.Tenant.id==order.tenant_id).with_for_update())
    # refresh 的查单时间也尚未自动写入。先锁企业再 flush，保持通知与查单一致的锁顺序。
    db.flush()
    order=db.scalar(select(PaymentOrder).where(PaymentOrder.order_no==order.order_no).with_for_update().execution_options(populate_existing=True))
    config=db.get(PaymentConfig,order.config_id)
    if data.get('out_trade_no')!=order.order_no:raise gateways.PaymentError('商户订单号不一致')
    if order.provider=='alipay':
        if source=='notify' and (data.get('app_id')!=config.app_id or data.get('seller_id')!=config.merchant_id):raise gateways.PaymentError('通知应用或收款方不匹配')
        if data.get('seller_id') and data['seller_id']!=config.merchant_id:raise gateways.PaymentError('收款方不匹配')
        status=data.get('trade_status','')
        if status not in {'TRADE_SUCCESS','TRADE_FINISHED','TRADE_CLOSED'}:return order
        try:money=Decimal(str(data['total_amount']))*100
        except (KeyError,InvalidOperation):raise gateways.PaymentError('通知缺少有效订单金额') from None
        trade=data.get('trade_no','');paid=status in {'TRADE_SUCCESS','TRADE_FINISHED'}
    elif order.provider=='stripe':
        if data.get('session_id')!=order.checkout_data.get('session_id'):raise gateways.PaymentError('Stripe会话与订单保存的收银台不一致')
        if data.get('account_id')!=config.merchant_id or data.get('currency')!=order.currency:raise gateways.PaymentError('Stripe收款账户或币种不一致')
        status=data.get('trade_status','')
        if status not in {'PAID','CLOSED'}:return order
        if type(data.get('amount')) is not int:raise gateways.PaymentError('Stripe订单金额无效')
        money=Decimal(data['amount']);trade=data.get('trade_no','');paid=status=='PAID'
    else:
        if data.get('appid')!=config.app_id or data.get('mchid')!=config.merchant_id:raise gateways.PaymentError('微信应用或收款商户不匹配')
        status=data.get('trade_state','')
        if status not in {'SUCCESS','CLOSED','REVOKED','REFUND'}:return order
        a=data.get('amount',{})
        if a.get('currency')!='CNY' or type(a.get('total')) is not int:raise gateways.PaymentError('微信金额或币种无效')
        money=Decimal(a['total']);trade=data.get('transaction_id','');paid=status=='SUCCESS'
    if not money.is_finite() or money!=order.amount_fen or not isinstance(trade,str) or not trade or len(trade)>100:raise gateways.PaymentError('支付金额、币种或交易编号与订单不一致')
    digest=hashlib.sha256(raw_digest.encode()).hexdigest()
    if not db.scalar(select(PaymentEvent.id).where(PaymentEvent.order_no==order.order_no,PaymentEvent.digest==digest)):
        db.add(PaymentEvent(order_no=order.order_no,source=source,digest=digest,result=status))
    if paid:
        order.tenant_hidden=False
        if order.provider_trade_no and order.provider_trade_no!=trade:raise gateways.PaymentError('已记录的交易编号发生冲突')
        order.provider_trade_no=trade
        if order.provider == 'stripe' and (presentment := data.get('presentment')) is not None:
            previous = order.checkout_data.get('stripe_presentment')
            if previous and previous != presentment:
                raise gateways.PaymentError('Stripe 已核验付款币种或金额发生冲突，请人工核对')
            order.checkout_data = {**order.checkout_data, 'stripe_presentment': presentment}
        first_payment=order.state!='paid'
        # 仅修复“缺支付时间”这一未发放状态；不自动重开人工处理、退款或其他异常。
        recover_time=(not order.paid_at and order.fulfillment=='needs_review' and order.issue==MISSING_PAYMENT_TIME
                      and not db.get(SubscriptionGrant,order.order_no))
        if first_payment or recover_time:
            if order.provider=='stripe':
                try:
                    stamp=data.get('paid_timestamp')
                    if type(stamp) is not int:raise ValueError()
                    order.paid_at=datetime.fromtimestamp(stamp,timezone.utc).replace(tzinfo=None)
                    if order.paid_at<order.created_at.replace(microsecond=0) or order.paid_at>now()+timedelta(minutes=5):raise ValueError()
                except (ValueError,OverflowError,OSError):raise gateways.PaymentError('Stripe实际支付时间不合法，未发放服务期') from None
            else:order.paid_at=verified_payment_time(order,data)
            order.state='paid'
            # 生产会话 autoflush=False；下面的 populate_existing 查重会重新载入订单。
            # 必须先写入当前事务，避免已验签状态/时间被旧 pending 行覆盖。
            db.flush()
            related=list(db.scalars(select(PaymentOrder).where(PaymentOrder.tenant_id==order.tenant_id).execution_options(populate_existing=True)))
            component={order.order_no}
            for _ in range(len(related)):
                added={o.order_no for o in related if o.replaces_order_no in component}
                added.update(o.replaces_order_no for o in related if o.order_no in component and o.replaces_order_no)
                if added.issubset(component):break
                component.update(added)
            if any(o.order_no!=order.order_no and o.order_no in component and o.state=='paid' for o in related):
                order.fulfillment='needs_review';order.issue='替代订单与原单均已到账，请核重复付款及退款选择，不自动叠加第二次权益'
            else:apply_entitlement(db,order)
    elif order.state=='paid':order.issue='网关显示交易关闭或退款，请人工核对退款及服务权益';order.fulfillment='needs_review'
    else:order.state='closed';order.issue='网关确认交易已关闭'
    db.commit()
    # 财务收款/权益已持久化，邮件失败不回滚支付，也不在回调线程连接SMTP。
    try:
        from . import mail_service
        event='billing_issue' if order.fulfillment=='needs_review' else 'payment_paid' if order.state=='paid' else None
        if event:
            mail_service.notify(db,event,'payment:'+order.order_no+':'+event,order.tenant_id,dict(order_no=order.order_no,amount=format(Decimal(order.amount_fen)/100,'.2f'),plan_name=order.plan_snapshot['name'],result=order.issue or '已按下单快照确认服务权益'))
            from .billing_notifications import emit
        if event:
            title='订阅付款已核验' if event=='payment_paid' else '订阅订单需核验'
            emit(db,'payment:'+order.order_no+':'+event,title,order.issue or '原订阅付款已核验，请在本企业订单页查看服务期',order.tenant_id,send_email=False)
            emit(db,'payment:'+order.order_no+':'+event,title,'租户编号 '+str(order.tenant_id)+' 的订阅订单 '+order.order_no+' 已核验；'+(order.issue or '权益已按原订单处理'))
        db.commit()
    except Exception:db.rollback()
    return order

def refresh(db,order):
    if order.last_query_at and (now()-order.last_query_at).total_seconds()<5:return order
    config,material=effective_config(db,order)
    result=gateways.query(config,material,order.order_no,session_id=order.checkout_data.get('session_id')) if order.provider=='stripe' else gateways.query(config,material,order.order_no)
    order.last_query_at=now()
    if config.provider=='alipay' and result.get('code')!='10000':
        if result.get('sub_code')!='ACQ.TRADE_NOT_EXIST':raise gateways.PaymentError('支付宝查询未成功，请核对产品权限及通道配置')
        db.commit();return order
    if config.provider=='wechat' and result.get('code'):
        if result['code']!='ORDER_NOT_EXIST':raise gateways.PaymentError('微信查询未成功，请核对产品权限及通道配置')
        db.commit();return order
    return accept(db,order,result,'query',str(result))
