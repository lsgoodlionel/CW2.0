"""Stripe托管卡支付：固定官方API，CW不接收卡号；验签后仍核原订单金额。"""
import hashlib,hmac,re,time
from concurrent.futures import ThreadPoolExecutor
from datetime import timezone
from urllib.parse import urlencode,quote,urlsplit
from .payment_providers import transport,PaymentError
from . import payment_crypto as crypto

API='https://api.stripe.com/v1'


def call(material,method,path,data=None,key=None):
    headers={'Authorization':'Bearer '+material['stripe_secret_key'],'Content-Type':'application/x-www-form-urlencoded'}
    if key:headers['Idempotency-Key']=key
    raw,_=transport(method,API+path,urlencode(data).encode() if data is not None else None,headers)
    try:result=crypto.json_unique(raw)
    except Exception:raise PaymentError('Stripe响应格式无效，未确认支付') from None
    if not isinstance(result,dict) or result.get('error'):raise PaymentError('Stripe接口未完成，请核对账号权限、币种与测试/生产环境；未据此认定付款失败')
    return result


_ACCOUNT_REASONS = {
    'requirements.pending_verification': 'Stripe 正在核验账户',
    'requirements.past_due': 'Stripe 账户有逾期验证要求',
    'requirements.fields_needed': 'Stripe 账户需要补充验证资料',
    'under_review': 'Stripe 正在审查账户',
}


def verify_account(config, material):
    account = call(material, 'GET', '/account')
    if account.get('id') != config.merchant_id:
        raise PaymentError('Stripe账户与所填收款账户ID不一致')
    requirements = account.get('requirements')
    requirements = requirements if isinstance(requirements, dict) else {}
    reason = requirements.get('disabled_reason')
    reason = reason if isinstance(reason, str) and reason in _ACCOUNT_REASONS else None
    counts = {}
    for field in ('currently_due', 'past_due', 'pending_verification'):
        entries = requirements.get(field)
        counts[field] = len(entries) if isinstance(entries, list) else None
    charges_enabled = account.get('charges_enabled') is True
    message = 'Stripe只读账户核对通过。未创建付款；Webhook投递、套餐币种及真实付款仍需单独核验'
    if not charges_enabled:
        message = 'Stripe账户连接正常，收款尚未启用。' + _ACCOUNT_REASONS.get(reason, '请在官方控制台查看账户状态')
        if reason and all(counts[field] == 0 for field in counts):
            message += '，接口未列出待补或待核验字段'
        message += '。未创建付款。'
    capabilities = account.get('capabilities')
    card_payments = capabilities.get('card_payments') if isinstance(capabilities, dict) else None
    country, currency = account.get('country'), account.get('default_currency')
    return dict(ok=charges_enabled, account_connected=True, charges_enabled=charges_enabled,
        details_submitted=account.get('details_submitted') is True, disabled_reason=reason,
        requirement_counts=counts,
        card_payments=card_payments if card_payments in ('active', 'inactive', 'pending') else None,
        account_country=country if isinstance(country, str) and re.fullmatch('[A-Z]{2}', country) else '',
        account_default_currency=currency.upper() if isinstance(currency, str) and re.fullmatch('[a-z]{3}', currency) else '',
        message=message)


def product_readiness(config, material):
    """Only probe the selected sandbox. A readable product never authorizes collection."""
    if config.environment != 'sandbox':
        raise PaymentError('产品只读检查仅支持已保存的 Stripe 沙盒配置')
    account = verify_account(config, material)

    def exists(path):
        response = call(material, 'GET', path)
        if response.get('object') != 'list' or not isinstance(response.get('data'), list):
            raise PaymentError('Stripe列表响应无法核对')
        if any(not isinstance(item, dict) or item.get('livemode') is not False for item in response['data']):
            raise PaymentError('Stripe产品响应环境无法确认')
        return bool(response['data'])

    def billing():
        found = exists('/prices?active=true&type=recurring&limit=1')
        return dict(status='present' if found else 'missing',
                    message='发现启用的周期价格，仍需绑定 CW 套餐、币种和周期' if found else '沙盒没有启用的周期价格')

    def invoicing():
        found = exists('/invoices?limit=1')
        return dict(status='readable', message='商业账单读取权限通过；未验证开具、发送或收款',
                    existing_invoice=found)

    def tax():
        settings = call(material, 'GET', '/tax/settings')
        if settings.get('object') != 'tax.settings' or settings.get('livemode') is not False:
            raise PaymentError('Stripe Tax设置环境无法确认')
        if settings.get('status') != 'active':
            message = 'Stripe Tax 设置尚未启用'
            details = settings.get('status_details')
            pending = details.get('pending') if isinstance(details, dict) else None
            missing = pending.get('missing_fields') if isinstance(pending, dict) else None
            if isinstance(missing, list) and 'head_office' in missing:
                message += '，Stripe 尚缺总部地址'
            return dict(status='missing', message=message)
        registered = exists('/tax/registrations?status=active&limit=1')
        return dict(status='present' if registered else 'missing',
                    message='有生效的税务登记，仍需核对适用地区、商品税码和价格税务行为'
                    if registered else 'Stripe Tax 设置已启用，但未发现生效税务登记')

    def probe(check):
        try:
            return check()
        except PaymentError:
            return dict(status='unavailable', message='无法读取，请核对沙盒密钥权限或连接，再查官方控制台')

    with ThreadPoolExecutor(max_workers=3) as pool:
        checks = dict(zip(('billing', 'invoicing', 'tax'), pool.map(probe, (billing, invoicing, tax))))
    return dict(account=account, products=checks)


def checkout(config,material,order):
    account=call(material,'GET','/account')
    if account.get('id')!=config.merchant_id or not account.get('charges_enabled'):raise PaymentError('Stripe收款账户身份或收款权限已变化')
    params={
        'mode':'payment','client_reference_id':order.order_no,
        'metadata[cw_order_no]':order.order_no,'payment_intent_data[metadata][cw_order_no]':order.order_no,
        'line_items[0][price_data][currency]':order.currency.lower(),
        'line_items[0][price_data][unit_amount]':order.amount_fen,
        'line_items[0][price_data][product_data][name]':order.plan_snapshot['name'],
        'line_items[0][quantity]':1,'expires_at':int(order.expires_at.replace(tzinfo=timezone.utc).timestamp()),
        'success_url':config.public_origin+'/settings/subscription?order='+order.order_no,
        'cancel_url':config.public_origin+'/settings/subscription?order='+order.order_no,
    }
    if order.plan_snapshot.get('stripe_adaptive_pricing') is True:
        params['adaptive_pricing[enabled]'] = 'true'
    else:
        params['payment_method_types[0]'] = 'card'
    if config.environment == 'sandbox' and order.plan_snapshot.get('stripe_invoice_creation') is True:
        params['customer_creation'] = 'always'
        params['invoice_creation[enabled]'] = 'true'
        params['invoice_creation[invoice_data][metadata][cw_order_no]'] = order.order_no
    result=call(material,'POST','/checkout/sessions',params,key=order.order_no)
    url=result.get('url','');p=urlsplit(url)
    if not isinstance(result.get('id'),str) or not result['id'].startswith('cs_') or p.scheme!='https' or p.hostname!='checkout.stripe.com':raise PaymentError('Stripe未返回有效官方托管收银台地址')
    if bool(result.get('livemode'))!=(config.environment=='production'):raise PaymentError('Stripe支付环境与配置不一致')
    return dict(kind='redirect',url=url,session_id=result['id'])


def query(config,material,session_id):
    if not isinstance(session_id,str) or not session_id.startswith('cs_') or len(session_id)>200:raise PaymentError('订单尚无Stripe收银台会话，请先创建收银台')
    result=call(material,'GET','/checkout/sessions/'+quote(session_id,safe='')+'?expand%5B0%5D=payment_intent.latest_charge')
    if result.get('id')!=session_id:raise PaymentError('Stripe会话编号与原订单不一致')
    return normalized(config,result)


def normalized(config,session):
    if session.get('mode')!='payment' or bool(session.get('livemode'))!=(config.environment=='production'):raise PaymentError('Stripe收银台模式或测试/生产环境不匹配')
    intent=session.get('payment_intent')
    # webhook中的会话常只有支付意向ID，调用方先用同账户官方API重取完整状态。
    presentment = None
    if session.get('payment_status')=='paid':
        if not isinstance(intent,dict) or intent.get('status')!='succeeded':raise PaymentError('Stripe支付意向未确认成功')
        if intent.get('amount_received')!=session.get('amount_total') or intent.get('currency')!=session.get('currency'):raise PaymentError('Stripe支付意向金额/币种与会话不一致')
        charges=intent.get('latest_charge')
        if not isinstance(charges,dict) or charges.get('status')!='succeeded' or charges.get('paid') is not True or charges.get('payment_intent')!=intent.get('id') or charges.get('currency')!=session.get('currency') or charges.get('amount')!=session.get('amount_total') or charges.get('refunded') or charges.get('amount_refunded',0):raise PaymentError('Stripe实际扣款状态、金额或退款情况未通过核对')
        if intent.get('metadata',{}).get('cw_order_no')!=session.get('client_reference_id'):raise PaymentError('Stripe支付意向与原商户订单不一致')
        details = intent.get('presentment_details') or session.get('presentment_details')
        if isinstance(details, dict):
            currency, amount = details.get('presentment_currency'), details.get('presentment_amount')
            if isinstance(currency, str) and re.fullmatch('[a-z]{3}', currency) and type(amount) is int and amount > 0:
                presentment = dict(currency=currency.upper(), amount=amount)
        paid_at=charges.get('created')
        if not paid_at:
            # PaymentIntent.created是创建时间，不能充当实际支付时间。
            raise PaymentError('Stripe实际扣款时间未取到，请核对原支付意向；不使用创建时间代替')
    else:paid_at=None
    return dict(out_trade_no=session.get('client_reference_id'),account_id=config.merchant_id,
        trade_status='PAID' if session.get('payment_status')=='paid' else 'CLOSED' if session.get('status')=='expired' else 'PENDING',
        amount=session.get('amount_total'),currency=str(session.get('currency','')).upper(),
        trade_no=intent.get('id') if isinstance(intent,dict) else intent or (session.get('id') if session.get('status')=='expired' else None),paid_timestamp=paid_at,
        session_id=session.get('id'),presentment=presentment)


def verified_event(material,raw,header):
    try:
        parts={}
        for pair in header.split(','):
            k,v=pair.split('=',1);parts.setdefault(k,[]).append(v)
        stamp=parts['t'][0]
        if len(parts['t'])!=1 or abs(time.time()-int(stamp))>300:raise ValueError()
        expected=hmac.new(material['stripe_webhook_secret'].encode(),stamp.encode()+b'.'+raw,hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(expected,s) for s in parts.get('v1',[])):raise ValueError()
        event=crypto.json_unique(raw.decode())
        if not isinstance(event.get('id'),str) or not event['id'].startswith('evt_'):raise ValueError()
        return event
    except Exception:raise PaymentError('Stripe通知签名或时间校验未通过') from None
