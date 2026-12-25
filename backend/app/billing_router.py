"""平台主体资料、租户退款/发票申请与运营售后入口。"""
import re
from decimal import Decimal
from urllib.parse import urlsplit
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,Field,ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session
from .database import get_db
from .routers.platform import require_super_admin
from .payment_router import tenant_admin,order_for
from .auth_mw import current_user
from .billing_models import PlatformBusinessConfig,PaymentRefund,SubscriptionInvoice
from . import billing_aftercare as service,payment_service as payments,models

router=APIRouter(tags=['subscription-aftercare'])
PUBLIC_SECURITY_FILING_HOSTS = {'beian.mps.gov.cn', 'beian.gov.cn', 'www.beian.gov.cn'}
OPERATOR_FIELDS={'company_name','website_name','website_url','credit_code','registered_address','contact_email','contact_phone','icp_number','public_security_number','public_security_url','copyright'}


def operator_public(db):
    return {k:v for k,v in service.config(db,'operator').items() if k in OPERATOR_FIELDS}


class OperatorIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:int=Field(ge=0)
    company_name:str=Field(default='',max_length=150)
    website_name:str=Field(default='',max_length=100)
    website_url:str=Field(default='',max_length=300)
    credit_code:str=Field(default='',max_length=30)
    registered_address:str=Field(default='',max_length=300)
    contact_email:str=Field(default='',max_length=200)
    contact_phone:str=Field(default='',max_length=60)
    icp_number:str=Field(default='',max_length=100)
    public_security_number:str=Field(default='',max_length=100)
    public_security_url:str=Field(default='',max_length=300)
    copyright:str=Field(default='',max_length=200)


@router.get('/api/platform/business')
def business_read(db:Session=Depends(get_db),_=Depends(require_super_admin)):
    row=db.get(PlatformBusinessConfig,'operator')
    return dict(value=operator_public(db),revision=row.revision if row else 0)


@router.put('/api/platform/business')
def business_save(payload:OperatorIn,db:Session=Depends(get_db),_=Depends(require_super_admin)):
    payments.lock(db)
    row=db.scalar(select(PlatformBusinessConfig).where(PlatformBusinessConfig.key=='operator').with_for_update())
    if payload.expected_revision!=(row.revision if row else 0):raise HTTPException(409,'运营信息已变化，请刷新后修改')
    value={k:v.strip() for k,v in payload.model_dump(exclude={'expected_revision'}).items()}
    for key in ('website_url','public_security_url'):
        if value[key]:
            try:
                address = urlsplit(value[key])
                host = address.hostname
            except ValueError as exc:
                raise HTTPException(422, '网站及备案链接格式无效') from exc
            if address.scheme != 'https' or not host or address.username is not None:
                raise HTTPException(422, '网站及备案链接须为无账号的 HTTPS 地址')
            if key == 'public_security_url' and host not in PUBLIC_SECURITY_FILING_HOSTS:
                raise HTTPException(422, '公安备案链接须使用官方域名 beian.mps.gov.cn、beian.gov.cn 或 www.beian.gov.cn')
    if value['contact_email'] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',value['contact_email']):raise HTTPException(422,'联系邮箱格式无效')
    if row:row.value=value;row.revision+=1
    else:row=PlatformBusinessConfig(key='operator',value=value);db.add(row)
    db.commit();return dict(value=operator_public(db),revision=row.revision)


class RefundIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    reason:str=Field(min_length=5,max_length=300)
    termination_date:str|None=None
    quote_digest:str=Field(pattern=r'^[0-9a-f]{64}$')
    request_key:str=Field(min_length=8,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')


class RefundDecision(BaseModel):
    model_config=ConfigDict(extra='forbid')
    action:str=Field(pattern=r'^(approve|reject|query)$')
    reason:str=Field(default='',max_length=300)
    confirm_full_refund:bool=False


@router.get('/api/billing/aftercare')
def aftercare(db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    from . import alipay_invoicing
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant.id))
    from .mail_service import recipients
    emails=recipients(db,tenant.id)
    return dict(invoice_buyer=dict(name=company.name.strip() if company else '',tax_no=company.tax_number.strip().upper() if company else '',email=emails[0] if emails else ''),refunds=[service.refund_out(r,db) for r in db.scalars(select(PaymentRefund).where(PaymentRefund.tenant_id==tenant.id).order_by(PaymentRefund.created_at.desc()).limit(100))],
        invoices=[service.invoice_out(r) for r in db.scalars(select(SubscriptionInvoice).where(SubscriptionInvoice.tenant_id==tenant.id).order_by(SubscriptionInvoice.created_at.desc()).limit(100))],
        invoice_available=alipay_invoicing.ready(db),
        refund_policy='支付宝已收款原单按未使用服务期核算退款，须平台审核；已申请发票须先完成撤销/红冲核验。不支持自行转账退款，不会仅凭申请撤销服务期。')


@router.get('/api/billing/orders/{number}/refund-quote')
def refund_quote(number:str,termination_date:str|None=None,db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    from .platform_agreements import digest
    order=service.locked_order(db,number,tenant.id)
    if order.state!='paid' or order.provider!='alipay':raise HTTPException(409,'仅已核实支付宝收款原单可核算')
    value=service.refund_quote(db,order,termination_date)
    return dict(calculation=value,quote_digest=digest(value))


@router.post('/api/billing/orders/{number}/refund',status_code=201)
def refund_request(number:str,payload:RefundIn,db:Session=Depends(get_db),tenant=Depends(tenant_admin),actor=Depends(current_user)):
    if len(payload.reason.strip())<5:raise HTTPException(422,'请填写至少5字退款原因')
    return service.refund_out(service.request_refund(db,number,tenant,actor,payload.reason.strip(),payload.request_key,payload.termination_date,payload.quote_digest),db)


@router.get('/api/platform/billing/aftercare')
def platform_aftercare(db:Session=Depends(get_db),_=Depends(require_super_admin)):
    return dict(refunds=[service.refund_out(r,db) for r in db.scalars(select(PaymentRefund).order_by(PaymentRefund.created_at.desc()).limit(200))],
        invoices=[service.invoice_out(r) for r in db.scalars(select(SubscriptionInvoice).order_by(SubscriptionInvoice.created_at.desc()).limit(200))])


@router.post('/api/platform/billing/refunds/{ident}')
def refund_decide(ident:str,payload:RefundDecision,db:Session=Depends(get_db),actor=Depends(require_super_admin)):
    if payload.action=='reject':
        row=db.get(PaymentRefund,ident)
        if not row:raise HTTPException(404,'退款申请不存在')
        service.locked_order(db,row.order_no)
        row=db.scalar(select(PaymentRefund).where(PaymentRefund.id==ident).with_for_update().execution_options(populate_existing=True))
        if row.state!='requested':raise HTTPException(409,'仅未发起的申请可以驳回')
        if len(payload.reason.strip())<8:raise HTTPException(422,'请填写至少8字驳回依据')
        row.state='rejected';row.result=payload.reason.strip();row.operator_id=actor.id;row.updated_at=payments.now()
        service.audit(db,actor,'订阅退款申请驳回',service.locked_order(db,row.order_no),payload.reason)
        from .billing_notifications import both
        both(db,'refund:'+row.id+':rejected','订阅退款申请已驳回',row.result,row.tenant_id);db.commit();return service.refund_out(row,db)
    if payload.action=='approve' and not payload.confirm_full_refund:raise HTTPException(422,'请核对本次退款金额并确认原路退款及服务期处理')
    return service.refund_out(service.process_refund(db,ident,actor,execute=payload.action=='approve',reason=payload.reason),db)


class InvoiceSettingsIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:int=Field(ge=0)
    enabled:bool=Field(default=False,strict=True)
    auto_submit:bool=Field(default=True,strict=True)
    seller_name:str=Field(default='',max_length=128)
    tax_no:str=Field(default='',max_length=20)
    product_id:str=Field(default='',max_length=16)
    invoice_kind:str=Field(default='ALL_ELECTRONIC_GENERAL',max_length=40)
    use_default_item:bool=Field(default=True,strict=True)


@router.get('/api/platform/payments/alipay/invoicing')
def invoice_settings(db:Session=Depends(get_db),_=Depends(require_super_admin)):
    from . import alipay_invoicing
    return alipay_invoicing.public(db)


@router.put('/api/platform/payments/alipay/invoicing')
def invoice_settings_save(payload:InvoiceSettingsIn,db:Session=Depends(get_db),_=Depends(require_super_admin)):
    from . import alipay_invoicing
    return alipay_invoicing.save(db,payload.model_dump(exclude={'expected_revision'}),payload.expected_revision)


@router.post('/api/platform/payments/alipay/invoicing/test')
def invoice_settings_test(db:Session=Depends(get_db),_=Depends(require_super_admin)):
    from . import alipay_invoicing
    return alipay_invoicing.test(db)


class InvoiceIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=1,max_length=128)
    tax_no:str=Field(min_length=15,max_length=20)
    email:str=Field(min_length=3,max_length=254)
    confirmed:bool=Field(strict=True)


@router.post('/api/billing/orders/{number}/invoice',status_code=201)
def invoice_request(number:str,payload:InvoiceIn,db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    from . import alipay_invoicing,billing_notifications as notices
    row=alipay_invoicing.request(db,number,tenant,payload.model_dump(exclude={'confirmed'}),payload.confirmed)
    notices.both(db,'invoice:'+row.id+':'+row.state,'订阅发票办理进度',row.result,row.tenant_id);db.commit()
    return service.invoice_out(row)


@router.post('/api/billing/invoices/{ident}/query')
def invoice_query(ident:str,db:Session=Depends(get_db),tenant=Depends(tenant_admin)):
    from . import alipay_invoicing,billing_notifications as notices
    row=db.get(SubscriptionInvoice,ident)
    if not row or row.tenant_id!=tenant.id:raise HTTPException(404,'开票申请不存在')
    row=alipay_invoicing.query(db,ident)
    notices.both(db,'invoice:'+row.id+':'+row.state,'订阅发票办理进度',row.result,row.tenant_id);db.commit()
    return service.invoice_out(row)


class InvoiceAction(BaseModel):
    model_config=ConfigDict(extra='forbid')
    action:str=Field(pattern=r'^(submit|query|reject)$')
    reason:str=Field(default='',max_length=300)
    confirmed:bool=Field(default=False,strict=True)


@router.post('/api/platform/billing/invoices/{ident}')
def platform_invoice_action(ident:str,payload:InvoiceAction,db:Session=Depends(get_db),actor=Depends(require_super_admin)):
    from . import alipay_invoicing,billing_notifications as notices
    row=db.get(SubscriptionInvoice,ident)
    if not row:raise HTTPException(404,'开票申请不存在')
    if payload.action=='submit':
        if not payload.confirmed:raise HTTPException(422,'请确认以平台销售方身份实际申请开具订阅发票')
        row=alipay_invoicing.submit(db,ident)
    elif payload.action=='query':row=alipay_invoicing.query(db,ident)
    else:
        service.locked_order(db,row.order_no)
        row=db.scalar(select(SubscriptionInvoice).where(SubscriptionInvoice.id==ident).with_for_update().execution_options(populate_existing=True))
        if row.state!='requested' or len(payload.reason.strip())<8:raise HTTPException(409,'仅未提交申请可驳回，须至少8字说明；已提交或结果未知须先核对原申请')
        row.state='rejected';row.result=payload.reason.strip();row.updated_at=payments.now()
    service.audit(db,actor,'订阅发票运营办理',service.locked_order(db,row.order_no),payload.action+'；'+payload.reason)
    notices.both(db,'invoice:'+row.id+':'+row.state,'订阅发票办理进度',row.result,row.tenant_id);db.commit();return service.invoice_out(row)
