"""支付宝乐企正向开票：原订阅交易、唯一申请号、查询验签与抬头金额核对。"""
import hashlib,json,re,logging,time,uuid
from decimal import Decimal,InvalidOperation
from urllib.parse import urlsplit
from sqlalchemy import select
from fastapi import HTTPException
from . import models,payment_service as payments,payment_providers as gateway,payment_config as configs
from .billing_models import PlatformBusinessConfig,SubscriptionInvoice,PaymentRefund
from . import billing_aftercare as care

PREFIX='alipay.commerce.ec.industryinvoice.'
DEFAULTS=dict(enabled=False,auto_submit=True,seller_name='',tax_no='',product_id='',invoice_kind='ALL_ELECTRONIC_GENERAL',use_default_item=True)


def settings(db):
    # 开票主体只有一个来源：平台运营方；不回退租户资料或历史手填值。
    operator=care.config(db,'operator')
    return {**DEFAULTS,**care.config(db,'invoice_alipay'),
        'seller_name':str(operator.get('company_name','')).strip(),
        'tax_no':str(operator.get('credit_code','')).strip().upper()}



def fingerprint(value,config):
    return hashlib.sha256(json.dumps([{k:v for k,v in value.items() if k not in {'enabled','verification'}},config.id if config else None],sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def ready(db,value=None):
    value=value or settings(db);c=configs.get_current(db,'alipay')
    return bool(c and value.get('enabled') and value.get('verification',{}).get('ok') and value['verification'].get('fingerprint')==fingerprint(value,c))


def public(db):
    value=settings(db);row=db.get(PlatformBusinessConfig,'invoice_alipay');config=configs.get_current(db,'alipay')
    current=bool(config and value.get('verification',{}).get('ok') and value['verification'].get('fingerprint')==fingerprint(value,config))
    return dict(settings=value,revision=row.revision if row else 0,ready=ready(db,value),
        identity_source='platform_operator',verification_current=current,
        methods=['alipay.commerce.ec.invoice.product.query',PREFIX+'company.query',PREFIX+'invoiceapply.create',PREFIX+'invoiceapply.query'],
        note='乐企正向开票不支持沙箱；仅支付宝原交易。应用开通权限、企业正向产品、默认商品与税务开票员均须具备，支付证书校验不代替开票能力核验。')


def save(db,value,revision):
    payments.lock(db);row=db.scalar(select(PlatformBusinessConfig).where(PlatformBusinessConfig.key=='invoice_alipay').with_for_update())
    if revision!=(row.revision if row else 0):raise HTTPException(409,'开票配置已变化，请刷新后修改')
    if set(value)-set(DEFAULTS):raise HTTPException(422,'开票配置字段无效')
    merged={**DEFAULTS,**value}
    current=settings(db)
    merged.update(seller_name=current['seller_name'],tax_no=current['tax_no'])
    for key in ('enabled','auto_submit','use_default_item'):
        if type(merged[key]) is not bool:raise HTTPException(422,'开票开关须为布尔值')
    for key,limit in [('seller_name',150),('tax_no',20),('product_id',16),('invoice_kind',40)]:
        if not isinstance(merged[key],str) or len(merged[key])>limit:raise HTTPException(422,'开票字段格式或长度无效')
        merged[key]=merged[key].strip()
    if merged['tax_no'] and not re.fullmatch(r'[A-Z0-9]{15,20}',merged['tax_no']):raise HTTPException(422,'销售方税号须为15至20位大写字母或数字')
    if merged['product_id'] and not re.fullmatch(r'\d{16}',merged['product_id']):raise HTTPException(422,'发票产品ID须为官方返回的16位产品ID')
    if merged['invoice_kind'] not in {'ALL_ELECTRONIC_GENERAL','ALL_ELECTRONIC_SPECIAL'}:raise HTTPException(422,'发票票种不支持')
    if not merged['use_default_item']:raise HTTPException(422,'当前订阅开票使用官方已配置默认商品，请先在支付宝发票平台维护真实税收分类/税率，不自动推断税率')
    previous=settings(db);c=configs.get_current(db,'alipay')
    if c and merged['product_id'] and merged['product_id']==c.app_id:raise HTTPException(422,'正向开票产品ID不是应用AppID，请留空后用只读核验查询企业已开通产品')
    if fingerprint(previous,c)==fingerprint(merged,c):merged['verification']=previous.get('verification',{})
    if merged['enabled'] and (not c or not merged.get('verification',{}).get('ok') or merged['verification'].get('fingerprint')!=fingerprint(merged,c)):raise HTTPException(409,'请先保存停用配置并通过乐企企业/产品/默认商品只读核验，再启用')
    if row:row.value=merged;row.revision+=1
    else:db.add(PlatformBusinessConfig(key='invoice_alipay',value=merged))
    db.commit();return public(db)


def test(db):
    value=settings(db);config,material=payments.current_config(db,'alipay',enabled=False)
    original_fingerprint=fingerprint(value,config)
    record=db.get(PlatformBusinessConfig,'invoice_alipay');expected_revision=record.revision if record else 0
    if config.environment!='production':raise HTTPException(409,'乐企正向开票不支持沙箱，请配置真实生产产品并先做只读验证')
    if not value['tax_no'] or not value['seller_name']:raise HTTPException(422,'请先在平台管理→运营方信息维护企业全称和统一社会信用代码；开票主体自动引用该处')
    if not re.fullmatch(r'[A-Z0-9]{15,20}',value['tax_no']):raise HTTPException(422,'运营方统一社会信用代码格式不适用于开票，请先核对运营方信息')
    diagnostic_id=uuid.uuid4().hex[:12];started=time.monotonic()
    logging.getLogger('uvicorn.error').info('alipay_invoice_test start diagnostic_id=%s',diagnostic_id)
    result=dict(diagnostic_id=diagnostic_id,ok=False,message='尚未完成核验',at=payments.now().isoformat(),fingerprint=fingerprint(value,config),products=[])
    try:
        # 空产品号先查询正向产品目录，绝不把AppID或目录唯一值当成企业已开通。
        catalog=gateway.alipay_call(config,material,'alipay.commerce.ec.invoice.product.query',dict(product_type='INVOICE'))
        if catalog.get('code')!='10000':raise gateway.PaymentError('正向产品目录查询未通过，请核应用的发票产品查询权限；产品ID不是AppID')
        published={str(p.get('product_id')) for p in catalog.get('invoice_product_list',[]) if isinstance(p,dict) and p.get('product_type')=='INVOICE'}
        data=gateway.alipay_call(config,material,PREFIX+'company.query',dict(tax_no=value['tax_no'],update_tax_info=False))
        if data.get('code')=='40006' and data.get('sub_code')=='isv.insufficient-isv-permissions':
            raise gateway.PaymentError('企业查询权限不足（40006 / isv.insufficient-isv-permissions）。请在支付宝开放平台选择当前应用，检查“支付宝电子发票 → 正向开票”的接入检测结果。仅有“开通乐企开票”权限无法查询企业。权限生效后请重新核验。')
        if data.get('code')!='10000':raise gateway.PaymentError('乐企企业查询（company.query）未通过，请凭诊断编号核对网关返回结果和企业开通状态。')
        if data.get('tax_no')!=value['tax_no'] or data.get('company_name')!=value['seller_name']:raise gateway.PaymentError('乐企返回销售方名称/税号与运营方信息不一致，请先核运营方主体和商户授权')
        products=[p for p in data.get('company_product_info_list',[]) if isinstance(p,dict) and re.fullmatch(r'\d{16}',str(p.get('product_id',''))) and str(p['product_id']) in published]
        result['products']=[dict(product_id=str(p['product_id']),product_name=str(p.get('product_name',''))[:128]) for p in products]
        if not value['product_id']:
            if len(products)!=1:raise gateway.PaymentError('已查询企业正向产品；请选择一个实际已开通产品后保存核验' if products else '企业尚未查到已开通正向产品；请先在支付宝发票平台完成正向开票开通及授权')
            value['product_id']=str(products[0]['product_id'])
        selected=next((p for p in products if str(p['product_id'])==value['product_id']),None)
        default_item=next((p.get('config_value') for p in (selected or {}).get('company_product_config',[]) if p.get('config_key')=='DEFAULT_ITEM_CONFIG'),None)
        if not selected or not default_item:raise gateway.PaymentError('尚未查到所选正向产品及默认商品，请在支付宝发票平台补齐产品、税收分类/税率和开票员授权')
        result.update(ok=True,message='官方验签企业资料、所选产品和默认商品核验通过；未申请开票。实际开票员授权/额度仍由每次开票结果核验',product_name=str(selected.get('product_name',''))[:128],default_item_configured=True)
    except gateway.PaymentError as exc:result['message']=str(exc)
    result['elapsed_ms']=int((time.monotonic()-started)*1000)
    logging.getLogger('uvicorn.error').info('alipay_invoice_test complete diagnostic_id=%s ok=%s elapsed_ms=%s',diagnostic_id,result['ok'],result['elapsed_ms'])
    result['fingerprint']=fingerprint(value,config)
    # 避免慢网关响应覆盖管理员期间修改的资料或证书。
    config_id=config.id
    db.expire_all()
    latest=configs.get_current(db,'alipay')
    row=db.scalar(select(PlatformBusinessConfig).where(PlatformBusinessConfig.key=='invoice_alipay').with_for_update())
    if not latest or latest.id!=config_id or (row.revision if row else 0)!=expected_revision or fingerprint(settings(db),latest)!=original_fingerprint:raise HTTPException(409,'核验期间运营方、开票设置或支付配置已变化，请刷新后重试')
    if row is None:row=PlatformBusinessConfig(key='invoice_alipay',value={},revision=1);db.add(row)
    elif row.value.get('product_id','')!=value['product_id']:row.revision+=1
    row.value={**value,'enabled':bool(value['enabled'] and result['ok']),'verification':result};db.commit();return public(db)


def request(db,number,tenant,buyer,confirmed):
    order=care.locked_order(db,number,tenant.id)
    if not confirmed:raise HTTPException(422,'请确认订阅交易、企业抬头及开票后退款需先核红冲')
    if order.provider!='alipay' or order.state!='paid' or order.fulfillment=='refunded' or not order.provider_trade_no:raise HTTPException(409,'仅支持已确认支付宝订阅付款原单开票')
    old=db.scalar(select(SubscriptionInvoice).where(SubscriptionInvoice.order_no==number))
    if old:return old
    if db.scalar(select(PaymentRefund.id).where(PaymentRefund.order_no==number,PaymentRefund.state.not_in(['rejected']))):raise HTTPException(409,'原单正在退款或已退款，不能申请订阅蓝字发票')
    if not ready(db):raise HTTPException(409,'平台尚未启用或需重新验证乐企开票配置，请联系运营方')
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant.id))
    if not company or not company.name.strip() or not company.tax_number.strip():raise HTTPException(409,'请先在本企业信息中维护真实企业名称和税号')
    if buyer.get('name')!=company.name.strip() or buyer.get('tax_no')!=company.tax_number.strip().upper():raise HTTPException(422,'开票抬头与当前账套企业资料不一致，请先核对企业信息')
    from .mail_service import email,recipients
    try:buyer={**buyer,'email':email(buyer.get('email',''))}
    except HTTPException:raise HTTPException(422,'请填写有效收票邮箱') from None
    if buyer['email'] not in recipients(db,tenant.id):raise HTTPException(422,'收票邮箱须为本企业已验证的通知邮箱；请在企业信息→通知邮件确认地址后再申请')
    value=settings(db);config,_=payments.effective_config(db,order)
    if config.id!=configs.get_current(db,'alipay').id:raise HTTPException(409,'原交易收款主体与当前开票配置不一致，请由运营方核对历史主体')
    row=SubscriptionInvoice(order_no=number,tenant_id=tenant.id,amount_fen=order.amount_fen,buyer=buyer,
        issuer_snapshot={**{k:v for k,v in value.items() if k not in {'verification','enabled'}},'app_id':config.app_id,'merchant_id':config.merchant_id},state='requested')
    db.add(row);db.commit()
    if value['auto_submit']:return submit(db,row.id)
    return row


def submit(db,ident):
    row=db.get(SubscriptionInvoice,ident)
    if not row:raise HTTPException(404,'开票申请不存在')
    order=care.locked_order(db,row.order_no)
    row=db.scalar(select(SubscriptionInvoice).where(SubscriptionInvoice.id==ident).with_for_update().execution_options(populate_existing=True))
    if row.state!='requested':return row
    if not ready(db) or row.issuer_snapshot['tax_no']!=settings(db)['tax_no']:raise HTTPException(409,'开票政策已变化，请运营方核对，未提交新开票')
    if db.scalar(select(PaymentRefund.id).where(PaymentRefund.order_no==order.order_no,PaymentRefund.state!='rejected')):raise HTTPException(409,'原单已有退款申请，不继续开票')
    config,material=payments.effective_config(db,order)
    if (config.app_id,config.merchant_id)!=(row.issuer_snapshot['app_id'],row.issuer_snapshot['merchant_id']):raise HTTPException(409,'原收款主体变化，未提交开票')
    row.state='processing';row.result='已登记唯一申请号，正在等待乐企平台返回';db.commit()
    amount=format(Decimal(row.amount_fen)/100,'.2f')
    biz=dict(outer_apply_id=row.id,invoice_kind=row.issuer_snapshot['invoice_kind'],invoice_type='BLUE',tax_no=row.issuer_snapshot['tax_no'],product_id=row.issuer_snapshot['product_id'],
        buyer_name=row.buyer['name'],buyer_tax_no=row.buyer['tax_no'],buyer_tax_no_type='BUSINESS_CERT',nature_person_flag='N',show_seller_bank_info='N',show_buyer_bank_info='N',leqi_invoice_mode='PAYMENT_INVOICE',
        trade_list=[dict(channel_type='ALIPAY',trade_product='ALIPAY_SINGLE_TRANS',trade_no=order.provider_trade_no,invoice_amount=amount)],remark='CW订阅订单 '+order.order_no)
    try:
        data=gateway.alipay_call(config,material,PREFIX+'invoiceapply.create',biz)
        if data.get('code')!='10000' or not isinstance(data.get('invoice_apply_id'),str) or not data['invoice_apply_id']:raise gateway.PaymentError('乐企尚未确认开票申请，请核对权限/产品/额度；勿重新创建，先按原申请号查询')
        # FROM通知可能在create返回前已查到正式发票；重新锁定读取，不让迟到受理覆盖终态。
        care.locked_order(db,row.order_no)
        row=db.scalar(select(SubscriptionInvoice).where(SubscriptionInvoice.id==ident).with_for_update().execution_options(populate_existing=True))
        if row.state=='processing':
            row.provider_apply_id=data['invoice_apply_id'];row.state='submitted';row.result='开票申请已提交，尚未取得正式发票；等待通知或查询'
    except gateway.PaymentError as exc:
        db.rollback();row=db.get(SubscriptionInvoice,ident);care.locked_order(db,row.order_no)
        row=db.scalar(select(SubscriptionInvoice).where(SubscriptionInvoice.id==ident).with_for_update().execution_options(populate_existing=True))
        if row.state=='processing':row.state='unknown';row.result=str(exc)[:500]
    row.updated_at=payments.now();db.commit();return row


def query(db,ident):
    row=db.get(SubscriptionInvoice,ident)
    if not row:raise HTTPException(404,'开票申请不存在')
    if row.state in {'requested','canceled','rejected'}:return row
    order=care.locked_order(db,row.order_no);config,material=payments.effective_config(db,order)
    if (config.app_id,config.merchant_id)!=(row.issuer_snapshot['app_id'],row.issuer_snapshot['merchant_id']):raise HTTPException(409,'原开票收款主体不一致，未更新发票')
    biz=dict(tax_no=row.issuer_snapshot['tax_no'],product_id=row.issuer_snapshot['product_id'],outer_apply_id=row.id)
    try:
        data=gateway.alipay_call(config,material,PREFIX+'invoiceapply.query',biz)
        if data.get('code')!='10000':raise gateway.PaymentError('乐企查询尚未确认原开票申请，请核对接口权限及原申请号')
        for key,wanted in [('outer_apply_id',row.id),('tax_no',row.issuer_snapshot['tax_no']),('product_id',row.issuer_snapshot['product_id']),('buyer_name',row.buyer['name']),('buyer_tax_no',row.buyer['tax_no']),('invoice_type','BLUE')]:
            if data.get(key)!=wanted:raise gateway.PaymentError('开票结果的主体、抬头或原申请归属不一致，未更新发票')
        if row.provider_apply_id and data.get('invoice_apply_id')!=row.provider_apply_id:raise gateway.PaymentError('开票平台申请号不一致，未更新')
        status=data.get('invoice_status')
        if status=='INVOICE_SUCCESS':
            amount=Decimal(str(data.get('invoice_amount','NaN')))*100
            if not amount.is_finite() or amount!=row.amount_fen or not data.get('invoice_no'):raise gateway.PaymentError('正式发票金额或号码未通过核验')
            p=urlsplit(str(data.get('pdf_file_url','')))
            if p.scheme!='https' or p.username or p.password or not p.hostname or not any(p.hostname==d or p.hostname.endswith('.'+d) for d in ('alipay.com','alipay.net','alipayobjects.com')):raise gateway.PaymentError('发票文件地址非官方HTTPS地址，请运营方核验，不自动下载或跳转')
            row.state='issued';row.invoice_no=str(data['invoice_no'])[:100];row.file_url=data['pdf_file_url'];row.result='官方网关验签及抬头、税号、原申请、金额核对通过，发票已开具'
        elif status in {'INIT','INVOICE_SUBMIT'}:
            if row.state!='issued':row.state='submitted';row.result='乐企已接收，发票尚在办理，请稍后查询'
            else:row.result='原正式发票已核验；本次返回较早办理状态，保留原发票，请运营方核原申请'
        else:
            if row.state!='issued':row.state='failed'
            row.result='乐企开票状态需核验；错误码 '+str(data.get('invoice_fail_code','待核'))[:64]+'。请核开票员授权、商品、额度或税务状态，不自动另建申请'
        row.provider_apply_id=str(data.get('invoice_apply_id',''))[:100];row.updated_at=payments.now()
        if row.state=='issued':
            from .transaction_invoices import queue_owned_invoice
            queue_owned_invoice(db,row,order)
        db.commit()
    except (gateway.PaymentError,InvalidOperation) as exc:
        db.rollback();row=db.get(SubscriptionInvoice,ident);row.result=str(exc)[:500] if isinstance(exc,gateway.PaymentError) else '发票金额格式异常，请核原申请';row.updated_at=payments.now();db.commit()
    return row
