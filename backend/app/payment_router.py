"""平台配置、租户收银台、仅验签后可处理的公开回调。"""
import json
import re
import uuid
import logging,time
from typing import Literal
from urllib.parse import parse_qsl
from fastapi import APIRouter,Depends,HTTPException,Request,UploadFile,File,Form
from fastapi.responses import PlainTextResponse,JSONResponse
from pydantic import BaseModel,Field,ConfigDict,model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from .database import get_db
from . import models,payment_config as configs,payment_service as service,payment_crypto as crypto,payment_providers as gateways
from .payment_models import PaymentConfig,PaymentOrder,SubscriptionGrant
from . import billing_models  # Register subscription aftercare/notice tables for isolated sessions.
from .transaction_models import TransactionConnection  # Register event-subscriber storage before test/standalone create_all.
from .routers.platform import require_super_admin,plan_catalog
from .auth_mw import current_user
from .tenant import set_current_tenant
from .config import is_saas

router=APIRouter(tags=['payments'])
Provider=Literal['alipay','wechat','stripe','apple','bank']

async def bounded_body(request,limit):
    chunks=[];size=0
    async for chunk in request.stream():
        size+=len(chunk)
        if size>limit:raise HTTPException(413,'支付报文过大')
        chunks.append(chunk)
    return b''.join(chunks)

def tenant_admin(request:Request,db:Session=Depends(get_db),user=Depends(current_user)):
    if not is_saas():raise HTTPException(409,'套餐在线支付用于SaaS平台，私有化部署无需自行购买平台套餐')
    if not user:raise HTTPException(401,'请先登录')
    if user.is_super_admin:raise HTTPException(403,'平台运营不能进入企业订阅页面，请使用独立企业账号')
    tid=getattr(request.state,'tenant_id',None)
    tenant=db.get(models.Tenant,tid) if tid else None
    if not tenant:raise HTTPException(403,'请先切换到要续费的租户')
    if not user.is_super_admin:
        member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.tenant_id==tid,models.TenantMembership.user_id==user.id))
        if not member or not member.is_tenant_admin:raise HTTPException(403,'仅本租户管理员可购买或查看平台支付订单')
    return tenant

def order_for(db,number,tenant):
    order=db.get(PaymentOrder,number)
    if not order or order.tenant_id!=tenant.id:raise HTTPException(404,'支付订单不存在')
    return order

@router.get('/api/platform/payments')
def settings_list(db:Session=Depends(get_db),_=Depends(require_super_admin)):
    return [dict(provider=k,label=v,implemented=k in {'alipay','wechat','stripe'},settings=configs.public(configs.get_current(db,k))) for k,v in configs.PROVIDERS.items() if k!='bank']

@router.put('/api/platform/payments/{provider}')
async def settings_save(provider:Provider,request:Request,db:Session=Depends(get_db),_=Depends(require_super_admin)):
    # 手动过滤错误信息，避免Pydantic默认input字段回显私钥/AES。
    raw=await bounded_body(request,131072)
    if len(raw)>131072:raise HTTPException(413,'支付配置过大')
    try:
        payload=crypto.json_unique(raw)
        if not isinstance(payload,dict):raise ValueError('配置须为对象')
        allowed={'environment','app_id','merchant_id','signing_mode','encryption_mode','public_origin','enabled','expected_config_id'}|configs.MATERIALS
        if set(payload)-allowed:raise ValueError('存在不支持的配置字段')
        if 'expected_config_id' in payload:configs.require_revision(db,provider,payload.pop('expected_config_id'))
        material={k:v.strip() for k,v in payload.items() if k in configs.MATERIALS and isinstance(v,str) and v.strip()}
        if any(not isinstance(v,str) or len(v)>64000 for k,v in payload.items() if k in configs.MATERIALS):raise ValueError('密钥或证书字段格式/长度不支持')
        return configs.save(db,provider,{k:v for k,v in payload.items() if k not in configs.MATERIALS},material)
    except (ValueError,TypeError,json.JSONDecodeError) as exc:
        # JSON解析错误本身可能包含密钥片段，统一只给固定提示。
        detail='配置JSON格式无效' if isinstance(exc,json.JSONDecodeError) else str(exc)
        raise HTTPException(422,detail) from None

@router.post('/api/platform/payments/{provider}/materials/{kind}')
async def material_upload(provider:Provider,kind:str,file:UploadFile=File(...),expected_config_id:str | None=Form(default=None),db:Session=Depends(get_db),_=Depends(require_super_admin)):
    if kind not in configs.MATERIALS:raise HTTPException(404,'未知支付材料类型')
    if expected_config_id is not None:configs.require_revision(db,provider,expected_config_id)
    raw=await file.read(64001)
    if len(raw)>64000:raise HTTPException(413,'单份支付材料不能超过64KB')
    try:
        text=raw.decode('utf-8-sig').strip()
        if not text:raise ValueError('支付材料为空')
        # 上传变更后必须重新查看校验并显式启用；旧订单保留旧配置版本。
        return configs.save(db,provider,{'enabled':False},{kind:text})
    except (ValueError,UnicodeError):raise HTTPException(422,'文件不是有效UTF-8文本材料；请上传PEM证书/私钥或密钥文本') from None

@router.post('/api/platform/payments/{provider}/test')
def connection_test(provider:Provider,db:Session=Depends(get_db),_=Depends(require_super_admin)):
    diagnostic_id=uuid.uuid4().hex[:12];started=time.monotonic()
    logging.getLogger('uvicorn.error').info('payment_connection_test start provider=%s diagnostic_id=%s',provider,diagnostic_id)
    config,material=service.current_config(db,provider,enabled=False)
    try:
        if provider=='stripe':
            from .stripe_gateway import verify_account
            outcome=verify_account(config,material)
        else:
            result=gateways.query(config,material,'CWPROBE'+uuid.uuid4().hex)
            expected=result.get('sub_code')=='ACQ.TRADE_NOT_EXIST' if provider=='alipay' else result.get('code')=='ORDER_NOT_EXIST'
            outcome=dict(ok=expected,message='官方网关响应验签通过，合成测试订单不存在（预期）；未创建真实付款、未更改套餐' if expected else '响应已验签，但返回非预期结果；请核对产品权限、环境与收款主体')
    except gateways.PaymentError as exc:outcome=dict(ok=False,message=str(exc))
    outcome.update(diagnostic_id=diagnostic_id,elapsed_ms=int((time.monotonic()-started)*1000))
    logging.getLogger('uvicorn.error').info('payment_connection_test complete provider=%s diagnostic_id=%s ok=%s elapsed_ms=%s',provider,diagnostic_id,outcome['ok'],outcome['elapsed_ms'])
    config.connection_test={**outcome,'at':service.now().isoformat()};db.commit()
    return config.connection_test

@router.post('/api/platform/payments/stripe/product-readiness')
def stripe_product_readiness(db:Session=Depends(get_db),_=Depends(require_super_admin)):
    from .stripe_gateway import product_readiness

    config, material = service.current_config(db, 'stripe', enabled=False)
    try:
        return product_readiness(config, material)
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None

class StripePriceMappingIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    plan_code: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,19}$')
    price_id: str | None = Field(default=None, pattern=r'^price_[A-Za-z0-9]{1,190}$')
    expected_revision: int = Field(ge=0, strict=True)


class StripeManagedPriceIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    plan_code: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,19}$')
    expected_revision: int = Field(ge=0, strict=True)
    confirmed: Literal[True]


class StripeHeadOfficeIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    country: str = Field(pattern=r'^[A-Z]{2}$')
    line1: str = Field(min_length=1, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    state: str = Field(default='', max_length=100)
    postal_code: str = Field(default='', max_length=20)
    use_operator_address: bool = False
    confirmed: Literal[True]


@router.post('/api/platform/payments/stripe/sync-price')
def stripe_sync_price(payload: StripeManagedPriceIn, db: Session = Depends(get_db), actor=Depends(require_super_admin)):
    from .stripe_product_setup import sync_managed_price
    try:
        return sync_managed_price(db, payload.plan_code, payload.expected_revision, actor)
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get('/api/platform/payments/stripe/tax-head-office')
def stripe_tax_head_office_source(db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .stripe_product_setup import operator_tax_address
    return dict(operator_address=operator_tax_address(db))


@router.get('/api/platform/payments/stripe/tax-head-office/saved')
def stripe_tax_head_office_saved(db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .stripe_product_setup import read_tax_head_office
    try:
        return JSONResponse(read_tax_head_office(db), headers={'Cache-Control': 'private, no-store'})
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None


@router.put('/api/platform/payments/stripe/tax-head-office')
def stripe_tax_head_office_update(payload: StripeHeadOfficeIn, db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .stripe_product_setup import operator_tax_address, sandbox_config, update_tax_head_office
    address = payload.model_dump(exclude={'confirmed','use_operator_address'})
    if payload.use_operator_address:
        source = operator_tax_address(db)
        if not source or payload.line1 != source:
            raise HTTPException(409,'运营方地址未配置或已变动，请重载后确认')
        if len(source)>200:
            raise HTTPException(422,'运营方地址较长，请手动拆分填写后核对')
    try:
        config, material = sandbox_config(db)
        return update_tax_head_office(config, material, address)
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None


class StripeCheckoutDocumentsIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    invoice_creation: bool = Field(strict=True)
    expected_revision: int = Field(ge=0, strict=True)
    confirmed: Literal[True]


@router.get('/api/platform/payments/stripe/checkout-documents')
def stripe_checkout_documents_read(db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .stripe_product_setup import checkout_documents
    return checkout_documents(db)


@router.put('/api/platform/payments/stripe/checkout-documents')
def stripe_checkout_documents_save(payload: StripeCheckoutDocumentsIn, db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .stripe_product_setup import save_checkout_documents
    try:
        return save_checkout_documents(db, payload.expected_revision, payload.invoice_creation)
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None


class StripeTaxCheckIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    seller_country: str = Field(pattern=r'^[A-Z]{2}$')
    registration_country: str = Field(pattern=r'^[A-Z]{2}$')
    registration_id: str = Field(pattern=r'^taxreg_[A-Za-z0-9]{1,190}$')
    tax_code: str = Field(pattern=r'^txcd_[0-9]{8}$')
    tax_behavior: Literal['inclusive', 'exclusive']
    registration_state: str | None = Field(default=None, pattern=r'^[A-Z]{2}$')
    registration_type: Literal['state_sales_tax', 'home_rule_tax'] | None = None
    city_jurisdiction: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{1,40}$')

    @model_validator(mode='after')
    def validate_scope(self):
        if self.registration_country != 'US':
            if any((self.registration_state, self.registration_type, self.city_jurisdiction)):
                raise ValueError('州代码、登记类型和城市辖区仅用于美国登记')
        elif not self.registration_state or not self.registration_type:
            raise ValueError('美国登记须填写州代码和登记类型')
        elif self.registration_type == 'home_rule_tax':
            if not self.city_jurisdiction:
                raise ValueError('市级自治销售税登记须填写城市辖区代码')
            if self.registration_state == 'CO' and not re.fullmatch(r'[0-9]{5}', self.city_jurisdiction):
                raise ValueError('Colorado 城市辖区须填写五位城市代码')
        elif self.city_jurisdiction:
            raise ValueError('州级销售税登记无需填写城市辖区')
        return self


@router.get('/api/platform/payments/stripe/price-mappings')
def stripe_price_mappings(db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .stripe_product_setup import mapping_overview
    return mapping_overview(db)


@router.put('/api/platform/payments/stripe/price-mappings')
def stripe_price_mapping_save(payload: StripePriceMappingIn, db: Session = Depends(get_db), actor=Depends(require_super_admin)):
    from .stripe_product_setup import save_mapping
    try:
        return save_mapping(db, payload.plan_code, payload.price_id, payload.expected_revision, actor)
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post('/api/platform/payments/stripe/tax-check')
def stripe_tax_check(payload: StripeTaxCheckIn, db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .stripe_product_setup import sandbox_config, tax_config_check
    try:
        config, material = sandbox_config(db)
        return tax_config_check(config, material, payload)
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get('/api/platform/payments/stripe/tax-verifications')
def stripe_tax_verifications(db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .stripe_product_setup import tax_verifications
    return JSONResponse(tax_verifications(db), headers={'Cache-Control': 'private, no-store'})


@router.post('/api/platform/payments/stripe/tax-verifications')
def stripe_save_tax_verification(payload: StripeTaxCheckIn, db: Session = Depends(get_db), actor=Depends(require_super_admin)):
    from .stripe_product_setup import sandbox_config, save_tax_verification
    try:
        config, material = sandbox_config(db)
        return save_tax_verification(db, config, material, payload, actor)
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None


class StripeInvoicePreviewIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    price_id: str = Field(pattern=r'^price_[A-Za-z0-9]{1,190}$')
    customer_id: str = Field(pattern=r'^cus_[A-Za-z0-9]{1,190}$')
    subscription_id: str | None = Field(default=None, pattern=r'^sub_[A-Za-z0-9]{1,190}$')


@router.post('/api/platform/payments/stripe/invoice-preview')
def stripe_invoice_preview(payload: StripeInvoicePreviewIn, db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .stripe_product_setup import preview_sandbox_invoice
    try:
        result = preview_sandbox_invoice(db, payload.price_id, payload.customer_id, payload.subscription_id)
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None
    return JSONResponse(result, headers={'Cache-Control': 'private, no-store'})


@router.get('/api/platform/payments/orders')
def platform_orders(db:Session=Depends(get_db),_=Depends(require_super_admin)):
    return [service.order_out(o) for o in db.scalars(select(PaymentOrder).order_by(PaymentOrder.created_at.desc()).limit(200))]

@router.post('/api/platform/payments/orders/{number}/refresh')
def platform_refresh(number:str,db:Session=Depends(get_db),_=Depends(require_super_admin)):
    order=db.get(PaymentOrder,number)
    if not order:raise HTTPException(404,'订单不存在')
    try:return service.order_out(service.refresh(db,order))
    except gateways.PaymentError as exc:raise HTTPException(409,str(exc)) from None

@router.get('/api/platform/payments/orders/{number}')
def platform_order_detail(number:str,db:Session=Depends(get_db),_=Depends(require_super_admin)):
    from .payment_models import PaymentEvent
    order=db.get(PaymentOrder,number)
    if not order:raise HTTPException(404,'订单不存在')
    grant=db.get(SubscriptionGrant,number)
    config=db.get(PaymentConfig,order.config_id)
    return dict(order=service.order_out(order),grant=dict(before=grant.before,after=grant.after) if grant else None,
        payment_identity=dict(config_version=config.id,provider=config.provider,app_id=config.app_id,merchant_id=config.merchant_id,environment=config.environment),
        tenant_current=service.snapshot(db.get(models.Tenant,order.tenant_id)),
        events=[dict(source=e.source,digest=e.digest,result=e.result,created_at=e.created_at) for e in db.scalars(select(PaymentEvent).where(PaymentEvent.order_no==number).order_by(PaymentEvent.created_at))])

class ManualResolution(BaseModel):
    model_config=ConfigDict(extra='forbid')
    reason:str=Field(min_length=8,max_length=300)
    expected_subscription:dict

@router.post('/api/platform/payments/orders/{number}/resolve')
def manual_resolution(number:str,payload:ManualResolution,db:Session=Depends(get_db),actor=Depends(require_super_admin)):
    if len(payload.reason.strip())<8:raise HTTPException(422,'请填写至少8字的实际核验和人工处理依据')
    service.lock(db)
    order=db.scalar(select(PaymentOrder).where(PaymentOrder.order_no==number).with_for_update().execution_options(populate_existing=True))
    if not order or order.state!='paid':raise HTTPException(409,'仅已验签确认收款的订单可以记录人工处理，不能用此操作标记付款')
    tenant=db.scalar(select(models.Tenant).where(models.Tenant.id==order.tenant_id).with_for_update().execution_options(populate_existing=True))
    current=service.snapshot(tenant)
    if current!=payload.expected_subscription:raise HTTPException(409,'租户订阅已变化，请刷新依据后重新核验')
    if order.fulfillment=='manual_resolved':return service.order_out(order)
    if order.fulfillment!='needs_review':raise HTTPException(409,'该订单没有待处理的权益例外')
    if not db.get(SubscriptionGrant,number):db.add(SubscriptionGrant(order_no=number,before=order.tenant_snapshot,after=current))
    order.fulfillment='manual_resolved';order.issue='已由平台管理员记录人工处理，不再自动叠加权益'
    db.add(models.OperationLog(tenant_id=tenant.id,action_type='user',action='支付权益例外人工结案',method='POST',path='/api/platform/payments/orders/'+number+'/resolve',
        operator=actor.username,summary=payload.reason.strip(),detail=json.dumps({'order_no':number,'current_subscription':current,'no_automatic_subscription_change':True},ensure_ascii=False),status_code=200))
    db.commit();return service.order_out(order)

@router.get('/api/billing')
def billing(include_archived:bool=False,db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    channels=[]
    for provider in ('alipay','wechat','stripe'):
        c=configs.get_current(db,provider)
        if c:
            p=configs.public(c)
            if c.enabled and p['validation']['ready']:channels.append(dict(provider=provider,label=configs.PROVIDERS[provider],environment=c.environment))
    from .mail_service import expiry_status
    pending=db.scalars(select(PaymentOrder).where(PaymentOrder.tenant_id==tenant.id,PaymentOrder.state=='pending',PaymentOrder.expires_at>service.now()).order_by(PaymentOrder.created_at.desc()))
    manual=next((o for o in pending if not o.plan_snapshot.get('automatic_renewal')),None)
    return dict(pending_manual_order=service.order_out(manual) if manual else None,expiry_reminder=expiry_status(db,tenant,service.today()),current=service.snapshot(tenant),plans=[p for p in plan_catalog(db) if p['is_active']],channels=channels,
        orders=[service.order_out(o) for o in db.scalars(select(PaymentOrder).where(PaymentOrder.tenant_id==tenant.id,*([] if include_archived else [PaymentOrder.tenant_hidden.is_(False)])).order_by(PaymentOrder.created_at.desc()).limit(100))])

class QuoteIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    plan_code:str=Field(max_length=20)
class OrderIn(QuoteIn):
    agreements:dict[str,str]=Field(default_factory=dict)
    replacement_for:str|None=Field(default=None,max_length=64)
    provider:Literal['alipay','wechat','stripe']
    idempotency_key:str=Field(min_length=8,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')
    accept_replace_period:bool=Field(default=False,strict=True)
    quote_token:str=Field(pattern=r'^[0-9a-f]{64}$')

@router.post('/api/billing/quote')
def price_quote(payload:QuoteIn,db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    return service.quote(db,tenant,payload.plan_code)

@router.post('/api/billing/orders',status_code=201)
def order_create(payload:OrderIn,db:Session=Depends(get_db),tenant=Depends(tenant_admin),user=Depends(current_user)):
    from .platform_agreements import require_acceptance
    accepted=require_acceptance(db,payload.agreements,{'service','privacy'})
    try:return service.order_out(service.create_order(db,tenant,user,payload.provider,payload.plan_code,payload.idempotency_key,payload.accept_replace_period,payload.quote_token,payload.replacement_for,accepted))
    except IntegrityError:
        db.rollback();raise HTTPException(409,'订单创建存在并发请求，请刷新现有订单，使用原请求标识重试') from None

@router.get('/api/billing/orders/{number}')
def order_read(number:str,db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    order=order_for(db,number,tenant)
    from .billing_models import PaymentRefund,SubscriptionInvoice
    from .billing_aftercare import refund_out,invoice_out
    grant=db.get(SubscriptionGrant,number)
    return dict(order=service.order_out(order),service_period=dict(before=grant.before,after=grant.after) if grant else None,
        refunds=[refund_out(r) for r in db.scalars(select(PaymentRefund).where(PaymentRefund.order_no==number,PaymentRefund.tenant_id==tenant.id))],
        invoices=[invoice_out(r) for r in db.scalars(select(SubscriptionInvoice).where(SubscriptionInvoice.order_no==number,SubscriptionInvoice.tenant_id==tenant.id))],
        agreements=order.plan_snapshot.get('agreements',{}))

@router.get('/api/billing/orders/{number}/stripe-invoice')
def stripe_order_invoice(number: str, db: Session = Depends(get_db), tenant=Depends(tenant_admin)):
    from .stripe_product_setup import invoice_for_order
    order = order_for(db, number, tenant)
    try:
        result = invoice_for_order(db, order)
    except gateways.PaymentError as exc:
        raise HTTPException(409, str(exc)) from None
    return JSONResponse(result, headers={'Cache-Control': 'private, no-store'})


class ArchiveIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    hidden:bool=Field(strict=True)

@router.post('/api/billing/orders/{number}/archive')
def archive_order(number:str,payload:ArchiveIn,db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    service.lock(db)
    order=order_for(db,number,tenant)
    if payload.hidden and (order.state=='paid' or order.state=='pending' and order.expires_at>service.now()):raise HTTPException(409,'只能隐藏过期未支付/已关闭订单；不能删除收款台账')
    order.tenant_hidden=payload.hidden;db.commit();return service.order_out(order)

@router.post('/api/billing/orders/{number}/checkout')
def order_checkout(number:str,db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    try:return service.checkout(db,order_for(db,number,tenant))
    except gateways.PaymentError as exc:raise HTTPException(409,str(exc)) from None

@router.post('/api/billing/orders/{number}/refresh')
def order_refresh(number:str,db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    try:return service.order_out(service.refresh(db,order_for(db,number,tenant)))
    except gateways.PaymentError as exc:raise HTTPException(409,str(exc)) from None

@router.post('/api/payments/{provider}/notify')
async def notify(provider:Literal['alipay','wechat','stripe'],request:Request,db:Session=Depends(get_db)):
    set_current_tenant(None)
    raw=await bounded_body(request,65536)
    if len(raw)>65536:return PlainTextResponse('failure',status_code=413)
    try:
        text=raw.decode('utf-8')
        if provider=='stripe':
            from . import stripe_gateway
            verified_event=None;matching_config=None
            for candidate_config in db.scalars(select(PaymentConfig).where(PaymentConfig.provider=='stripe').order_by(PaymentConfig.created_at.desc()).limit(100)):
                try:
                    event=stripe_gateway.verified_event(crypto.unseal(candidate_config.encrypted_material),raw,request.headers.get('stripe-signature',''))
                    if bool(event.get('livemode'))!=(candidate_config.environment=='production'):continue
                    verified_event=event;matching_config=candidate_config;break
                except (ValueError,HTTPException):continue
            if verified_event is None:raise ValueError()
            if verified_event.get('type') not in {'checkout.session.completed','checkout.session.async_payment_succeeded','checkout.session.expired'}:return JSONResponse({'received':True})
            session=verified_event.get('data',{}).get('object',{})
            order=db.get(PaymentOrder,session.get('client_reference_id',''))
            saved=db.get(PaymentConfig,order.config_id) if order and order.provider=='stripe' else None
            if not saved or (saved.merchant_id,saved.environment)!=(matching_config.merchant_id,matching_config.environment) or session.get('id')!=order.checkout_data.get('session_id'):raise ValueError()
            config,material=service.effective_config(db,order)
            data=stripe_gateway.query(config,material,session['id'])
            service.accept(db,order,data,'stripe_notify',verified_event['id'])
            return JSONResponse({'received':True})
        if provider=='alipay':
            pairs=parse_qsl(text,keep_blank_values=True,max_num_fields=100)
            data=dict(pairs)
            if len(data)!=len(pairs):raise ValueError()
            order=db.get(PaymentOrder,data.get('out_trade_no',''))
            if not order or order.provider!='alipay':raise ValueError()
            saved=db.get(PaymentConfig,order.config_id);verified=None
            for config in db.scalars(select(PaymentConfig).where(PaymentConfig.provider=='alipay',PaymentConfig.app_id==saved.app_id,
                    PaymentConfig.merchant_id==saved.merchant_id,PaymentConfig.environment==saved.environment).order_by(PaymentConfig.created_at.desc()).limit(100)):
                try:
                    material=crypto.unseal(config.encrypted_material)
                    if not config.validation.get('ready'):continue
                    verified=gateways.alipay_notify(config,material,data);break
                except (ValueError,HTTPException):continue
            if verified is None:raise ValueError()
        else:
            # 加密回调在解密前没有订单号；仅遍历平台已验证配置，按签名serial选钥，不信任回调里的证书URL。
            verified=None;order=None
            for config in db.scalars(select(PaymentConfig).where(PaymentConfig.provider=='wechat').order_by(PaymentConfig.created_at.desc()).limit(100)):
                try:
                    if config.validation.get('serials',{}).get('wechat_key')!=request.headers.get('wechatpay-serial'):continue
                    material=crypto.unseal(config.encrypted_material)
                    if not configs.validate(config,material)['ready']:continue
                    candidate=gateways.wechat_notify(config,material,text,dict(request.headers))
                    found=db.get(PaymentOrder,candidate.get('out_trade_no',''))
                    saved=db.get(PaymentConfig,found.config_id) if found and found.provider=='wechat' else None
                    if saved and (saved.app_id,saved.merchant_id,saved.environment)==(config.app_id,config.merchant_id,config.environment):verified=candidate;order=found;break
                except (ValueError,HTTPException):continue
            if verified is None:raise ValueError()
        service.accept(db,order,verified,'notify',text)
        if provider=='alipay' and order.state=='paid' and order.paid_at:
            from .transaction_worker import queue_owned_account
            from datetime import timedelta
            queue_owned_account(db,verified.get('app_id',''),verified.get('seller_id',''),verified.get('trade_no',''),(order.paid_at+timedelta(hours=8)).date().isoformat())
        return PlainTextResponse('success') if provider=='alipay' else JSONResponse({},status_code=200)
    except (ValueError,TypeError,HTTPException,IntegrityError):
        db.rollback()
        return PlainTextResponse('failure',status_code=400) if provider=='alipay' else JSONResponse({'code':'FAIL','message':'通知未通过核验，未更新订单或套餐'},status_code=400)
