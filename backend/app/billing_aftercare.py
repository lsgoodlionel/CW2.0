"""订阅售后：租户申请、运营审核、原路退款与原单开票；不进入租户总账。"""
from decimal import Decimal
from sqlalchemy import select
from fastapi import HTTPException
from . import models,payment_service as payments,payment_providers as gateway
from .billing_models import PlatformBusinessConfig,PaymentRefund,SubscriptionInvoice
from .payment_models import PaymentOrder,SubscriptionGrant
from .identity_models import PlatformAudit


def config(db,key):
    row=db.get(PlatformBusinessConfig,key)
    return dict(row.value) if row else {}


def audit(db,actor,action,order,reason=''):
    db.add(PlatformAudit(actor_id=actor.id,actor=actor.username,action=action,reason=reason[:500],tenant_id=order.tenant_id,method='POST',path='/api/platform/billing/'+order.order_no,status_code=200))


def refund_out(row):
    return {k:getattr(row,k) for k in ('id','order_no','tenant_id','amount_fen','reason','state','result','entitlement','provider_refund_no','created_at','updated_at')}


def invoice_out(row):
    return {**{k:getattr(row,k) for k in ('id','order_no','tenant_id','amount_fen','buyer','state','result','provider_apply_id','invoice_no','file_url','created_at','updated_at')},'issuer':{k:row.issuer_snapshot.get(k,'') for k in ('seller_name','tax_no','invoice_kind')}}


def locked_order(db,number,tenant_id=None):
    payments.lock(db)
    existing=db.get(PaymentOrder,number)
    if not existing or tenant_id is not None and existing.tenant_id!=tenant_id:raise HTTPException(404,'订阅订单不存在')
    db.scalar(select(models.Tenant).where(models.Tenant.id==existing.tenant_id).with_for_update())
    return db.scalar(select(PaymentOrder).where(PaymentOrder.order_no==number).with_for_update().execution_options(populate_existing=True))


def request_refund(db,number,tenant,actor,reason,key):
    order=locked_order(db,number,tenant.id)
    old=db.scalar(select(PaymentRefund).where(PaymentRefund.tenant_id==tenant.id,PaymentRefund.request_key==key))
    if old:
        if old.order_no!=number:raise HTTPException(409,'该申请标识已用于其他订单')
        return old
    if order.provider!='alipay' or order.state!='paid' or not order.provider_trade_no:raise HTTPException(409,'当前仅支持已核实支付宝付款订单的原路退款申请')
    if db.scalar(select(PaymentRefund.id).where(PaymentRefund.order_no==number,PaymentRefund.state.in_(['requested','processing','unknown','succeeded']))):raise HTTPException(409,'原单已有退款申请或已退款，请查看原申请进度，不重复提交')
    if db.scalar(select(SubscriptionInvoice.id).where(SubscriptionInvoice.order_no==number,SubscriptionInvoice.state.not_in(['rejected','canceled']))):raise HTTPException(409,'原订单已申请或开具发票，须先由运营方完成发票撤销/红冲核验后办理退款')
    row=PaymentRefund(order_no=number,tenant_id=tenant.id,amount_fen=order.amount_fen,reason=reason,creator_id=actor.id,request_key=key)
    db.add(row);db.flush()
    from .billing_notifications import both
    both(db,'refund:'+row.id+':requested','订阅退款申请已提交','原订阅订单 '+order.order_no+' 已申请全额退款，等待平台审核，未退款或改变服务期。',tenant.id)
    db.commit();return row


def _refund_identity(result,order,row,query=False):
    if result.get('code')!='10000':raise gateway.PaymentError('支付宝未确认退款，请查看申请状态后使用原退款号核对')
    if result.get('trade_no')!=order.provider_trade_no or result.get('out_trade_no')!=order.order_no:
        raise gateway.PaymentError('退款原交易身份不匹配，未确认成功')
    if query and result.get('out_request_no')!=row.id:raise gateway.PaymentError('退款请求号不匹配，未确认成功')
    try:amount=Decimal(str(result.get('refund_amount') if query else result.get('refund_fee')))*100
    except Exception:raise gateway.PaymentError('退款金额缺失或格式无效') from None
    if not amount.is_finite() or amount!=row.amount_fen:raise gateway.PaymentError('退款金额与申请不一致，未确认成功')
    if query and result.get('refund_status')!='REFUND_SUCCESS':raise gateway.PaymentError('退款结果尚未明确成功，请稍后核对原申请')
    if not query and result.get('fund_change') not in {'Y','N'}:raise gateway.PaymentError('退款资金处理标志缺失，须查询原退款申请')


def _refund_entitlement(db,order,row):
    grant=db.get(SubscriptionGrant,order.order_no)
    tenant=db.scalar(select(models.Tenant).where(models.Tenant.id==order.tenant_id).with_for_update().execution_options(populate_existing=True))
    if row.entitlement=='restored':return
    later=db.scalar(select(SubscriptionGrant.order_no).join(PaymentOrder,PaymentOrder.order_no==SubscriptionGrant.order_no).where(PaymentOrder.tenant_id==order.tenant_id,SubscriptionGrant.order_no!=order.order_no,SubscriptionGrant.created_at>=grant.created_at)) if grant else None
    if grant and not later and payments.snapshot(tenant)==grant.after:
        # 原单整额退回且订阅未被后续支付/人工修改时，恢复订单发放前的服务期。
        for k,v in grant.before.items():setattr(tenant,k,v)
        row.entitlement='restored';order.fulfillment='refunded';order.issue='原路全额退款已核实，已恢复发放前订阅快照'
    elif not grant:
        row.entitlement='unchanged';order.fulfillment='refunded';order.issue='原路全额退款已核实，原单未发放订阅权益'
    else:
        row.entitlement='needs_review';order.fulfillment='needs_review';order.issue='退款已核实，但订阅已发生后续变化，请运营方核对服务期；未覆盖当前权益'


def process_refund(db,ident,actor,execute=False,reason=''):
    row=db.get(PaymentRefund,ident)
    if not row:raise HTTPException(404,'退款申请不存在')
    order=locked_order(db,row.order_no)
    row=db.scalar(select(PaymentRefund).where(PaymentRefund.id==ident).with_for_update().execution_options(populate_existing=True))
    if row.state=='succeeded':return row
    if order.state!='paid' or order.provider!='alipay':raise HTTPException(409,'原单未确认支付宝收款，不能退款')
    if execute:
        if row.state!='requested':raise HTTPException(409,'申请已发起或结果未知，请核对原申请，不能再次发起退款')
        if len(reason.strip())<8:raise HTTPException(422,'请填写至少8字的退款审核依据')
        if db.scalar(select(SubscriptionInvoice.id).where(SubscriptionInvoice.order_no==order.order_no,SubscriptionInvoice.state.not_in(['rejected','canceled']))):raise HTTPException(409,'发票状态阻止退款，请先核实撤销或红冲')
        row.state='processing';row.operator_id=actor.id;row.result='已登记唯一退款号，正在等待官方网关确认';db.commit()
    elif row.state not in {'processing','unknown'}:raise HTTPException(409,'仅已发起或结果未知的申请可查询网关')
    cfg,material=payments.effective_config(db,order)
    try:
        method='alipay.trade.refund' if execute else 'alipay.trade.fastpay.refund.query'
        biz=dict(out_trade_no=order.order_no,trade_no=order.provider_trade_no,out_request_no=row.id)
        if execute:biz.update(refund_amount=format(Decimal(row.amount_fen)/100,'.2f'),refund_reason=row.reason[:64])
        response=gateway.alipay_call(cfg,material,method,biz)
        _refund_identity(response,order,row,query=not execute)
        payments.lock(db)
        order=locked_order(db,row.order_no)
        row=db.scalar(select(PaymentRefund).where(PaymentRefund.id==ident).with_for_update().execution_options(populate_existing=True))
        if row.state!='succeeded':
            row.state='succeeded';row.result='官方网关验签确认原路全额退款成功';row.provider_refund_no=str(response.get('refund_settlement_id',''))[:100]
            _refund_entitlement(db,order,row)
            audit(db,actor,'订阅原路退款确认',order,reason or '按原退款号验签查询确认')
        row.updated_at=payments.now();db.commit()
    except (gateway.PaymentError,ValueError) as exc:
        db.rollback();row=db.get(PaymentRefund,ident)
        if row.state!='succeeded':row.state='unknown';row.result=str(exc)[:500];row.updated_at=payments.now();db.commit()
    from .billing_notifications import both
    both(db,'refund:'+row.id+':'+row.state,'订阅退款办理进度',row.result+'；'+{'restored':'已恢复原发放前服务期','unchanged':'原单无已发放权益，服务期未变更','needs_review':'订阅已有后续变化，服务期需运营方核验，未覆盖当前权益'}.get(row.entitlement,'服务期处理待核验'),row.tenant_id);db.commit()
    return row
