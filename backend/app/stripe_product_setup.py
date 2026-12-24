"""Stripe 沙盒业务配置核对与租户原单商业账单读取。"""
import hashlib
import re
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import models, payment_config, payment_service, stripe_gateway
from .billing_models import PlatformBusinessConfig
from .payment_providers import PaymentError

PRICE_MAP_KEY = 'stripe_billing_prices'
CHECKOUT_DOC_KEY = 'stripe_checkout_documents'
TAX_VERIFICATION_KEY = 'stripe_tax_verifications'
CYCLES = {'month', 'year'}
US_REGISTRATION_TYPE_LABELS = {
    'state_sales_tax': '州级销售税',
    'home_rule_tax': '市级自治销售税',
}


def sandbox_config(db):
    config, material = payment_service.current_config(db, 'stripe', enabled=False)
    if config.environment != 'sandbox':
        raise PaymentError('Stripe 周期价格和 Tax 准备检查仅接受已保存的沙盒配置')
    stripe_gateway.verify_account(config, material)
    return config, material


def plan_amount(plan):
    if not plan or not plan.is_active or plan.billing_cycle not in CYCLES:
        raise HTTPException(409, '仅可绑定已启用、有价格的月付或年付套餐')
    amount = plan.price * 100
    if not 1 <= amount <= 100000000 or amount != int(amount):
        raise HTTPException(409, '周期价格须为 0.01 至 100 万元内的人民币金额')
    return int(amount)


def mapping_overview(db):
    row = db.get(PlatformBusinessConfig, PRICE_MAP_KEY)
    entries = row.value if row else {}
    config = payment_config.get_current(db, 'stripe')
    result = []
    plans = db.scalars(select(models.PlatformPlan).order_by(models.PlatformPlan.code))
    for plan in plans:
        entry = entries.get(plan.code)
        eligible = plan.is_active and plan.billing_cycle in CYCLES and 1 <= plan.price * 100 <= 100000000
        if not eligible and not entry:
            continue
        current = bool(entry and eligible and config and config.environment == 'sandbox'
            and entry['config_id'] == config.id and entry['amount'] == int(plan.price * 100)
            and entry['interval'] == plan.billing_cycle)
        result.append(dict(code=plan.code, name=plan.name, interval=plan.billing_cycle,
            amount=int(plan.price * 100), currency='CNY', eligible=eligible,
            price_id=entry['price_id'] if entry else None, managed=bool(entry and entry.get('managed')), mapping_current=current))
    return dict(revision=row.revision if row else 0, plans=result)


def require_price(price, price_id, amount, interval):
    recurring = price.get('recurring')
    if (price.get('object') != 'price' or price.get('id') != price_id
        or not isinstance(price_id, str) or not re.fullmatch(r'price_[A-Za-z0-9]{1,190}', price_id)
        or price.get('livemode') is not False or price.get('active') is not True
        or price.get('type') != 'recurring' or price.get('billing_scheme') != 'per_unit'
        or price.get('transform_quantity') is not None or price.get('currency') != 'cny'
        or type(price.get('unit_amount')) is not int or price['unit_amount'] != amount
        or not isinstance(recurring, dict) or recurring.get('usage_type') != 'licensed'
        or recurring.get('interval') != interval or recurring.get('interval_count') != 1):
        raise PaymentError('周期价格须为沙盒中启用的固定金额价格，且币种、金额、月付或年付周期与 CW 套餐一致')


def save_mapping(db, plan_code, price_id, revision, actor):
    if not price_id:
        return persist_mapping(db, plan_code, revision, actor, None)
    plan = db.get(models.PlatformPlan, plan_code)
    amount = plan_amount(plan)
    interval = plan.billing_cycle
    config, material = sandbox_config(db)
    config_id = config.id
    price = stripe_gateway.call(material, 'GET', '/prices/' + price_id)
    require_price(price, price_id, amount, interval)
    db.rollback()
    return persist_mapping(db, plan_code, revision, actor,
        dict(price_id=price_id, config_id=config_id, amount=amount, interval=interval))


def persist_mapping(db, plan_code, revision, actor, entry):
    payment_service.lock(db)
    row = db.scalar(select(PlatformBusinessConfig).where(
        PlatformBusinessConfig.key == PRICE_MAP_KEY).with_for_update())
    if revision != (row.revision if row else 0):
        raise HTTPException(409, '周期价格映射已更新，请刷新')
    entries = dict(row.value) if row else {}
    if entry:
        current = payment_config.get_current(db, 'stripe')
        plan = db.get(models.PlatformPlan, plan_code)
        if (not current or current.id != entry['config_id'] or plan_amount(plan) != entry['amount']
            or plan.billing_cycle != entry['interval']):
            raise HTTPException(409, '套餐或 Stripe 连接已变更，请重新核对')
        if any(code != plan_code and other['config_id'] == entry['config_id'] and other['price_id'] == entry['price_id']
               for code, other in entries.items()):
            raise HTTPException(409, '该周期价格已绑定另一套餐')
        entries[plan_code] = entry
    elif plan_code in entries:
        entries.pop(plan_code)
    else:
        return mapping_overview(db)
    if row is None:
        row = PlatformBusinessConfig(key=PRICE_MAP_KEY, revision=0, value={})
        db.add(row)
    row.value, row.revision = entries, revision + 1
    from .identity_models import PlatformAudit
    db.add(PlatformAudit(actor_id=actor.id, actor=actor.username, action='更新 Stripe 沙盒套餐周期价格映射',
                         reason=plan_code, method='PUT', path='/api/platform/payments/stripe/price-mappings',
                         status_code=200))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, '周期价格映射已更新，请刷新') from None
    return mapping_overview(db)


def sync_managed_price(db, plan_code, revision, actor):
    row = db.get(PlatformBusinessConfig, PRICE_MAP_KEY)
    if revision != (row.revision if row else 0):
        raise HTTPException(409, '周期价格映射已更新，请刷新')
    plan = db.get(models.PlatformPlan, plan_code)
    amount = plan_amount(plan)
    interval = plan.billing_cycle
    config, material = sandbox_config(db)
    config_id = config.id
    version = hashlib.sha256(f'{config.merchant_id}:{plan_code}:cny:{amount}:{interval}'.encode()).hexdigest()
    lookup_key = 'cw2_' + version
    result = stripe_gateway.call(material, 'GET', '/prices?' + urlencode({'lookup_keys[0]': lookup_key, 'limit': 2}))
    prices = result.get('data')
    if result.get('object') != 'list' or not isinstance(prices, list) or len(prices) > 1 or result.get('has_more'):
        raise PaymentError('Stripe 周期价格目录返回冲突，未更新映射')
    if prices:
        price = prices[0]
    else:
        price = stripe_gateway.call(material, 'POST', '/prices', {
            'currency': 'cny', 'unit_amount': amount, 'recurring[interval]': interval,
            'product_data[name]': 'CW2.0 ' + plan_code, 'lookup_key': lookup_key,
            'metadata[cw_plan_code]': plan_code,
        }, key=lookup_key)
    if not isinstance(price, dict) or price.get('lookup_key') != lookup_key:
        raise PaymentError('Stripe 周期价格与本次 CW 套餐版本不一致')
    price_id = price.get('id')
    require_price(price, price_id, amount, interval)
    db.rollback()
    return persist_mapping(db, plan_code, revision, actor,
        dict(price_id=price_id, config_id=config_id, amount=amount, interval=interval, managed=True))


def sync_after_plan_change(db, plan, actor):
    row = db.get(PlatformBusinessConfig, PRICE_MAP_KEY)
    entry = row.value.get(plan.code) if row else None
    if not entry or not entry.get('managed'):
        return None
    if not plan.is_active or plan.billing_cycle not in CYCLES or plan.price <= 0:
        return '套餐不再符合周期价格条件，原映射已不可用'
    if entry['amount'] == int(plan.price * 100) and entry['interval'] == plan.billing_cycle:
        return None
    current = payment_config.get_current(db, 'stripe')
    if not current or current.id != entry['config_id'] or current.environment != 'sandbox':
        return 'Stripe 沙盒配置已变更，请到支付管理重新确认同步'
    try:
        sync_managed_price(db, plan.code, row.revision, actor)
    except (HTTPException, PaymentError):
        db.rollback()
        return 'CW 套餐已保存，Stripe 沙盒价格同步未完成，请在支付管理重试'
    return 'CW 套餐已保存，Stripe 沙盒周期价格已同步'


def checkout_documents(db, config=None):
    if config is None:
        config = payment_config.get_current(db, 'stripe')
    row = db.get(PlatformBusinessConfig, CHECKOUT_DOC_KEY)
    return dict(invoice_creation=bool(row and config and config.environment == 'sandbox'
        and row.value.get('config_id') == config.id and row.value.get('invoice_creation') is True),
        revision=row.revision if row else 0)


def save_checkout_documents(db, revision, invoice_creation):
    config = payment_config.get_current(db, 'stripe')
    if not config or config.environment != 'sandbox':
        raise PaymentError('仅可为 Stripe 沙盒配置一次性付款的商业账单')
    payment_service.lock(db)
    row = db.scalar(select(PlatformBusinessConfig).where(
        PlatformBusinessConfig.key == CHECKOUT_DOC_KEY).with_for_update())
    if revision != (row.revision if row else 0):
        raise HTTPException(409, '商业账单设置已变更，请刷新')
    if not row:
        row = PlatformBusinessConfig(key=CHECKOUT_DOC_KEY, revision=0, value={})
        db.add(row)
    row.value = dict(config_id=config.id, invoice_creation=invoice_creation)
    row.revision += 1
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, '商业账单设置已变更，请刷新') from None
    return checkout_documents(db, config)


def operator_tax_address(db):
    row = db.get(PlatformBusinessConfig, 'operator')
    return str(row.value.get('registered_address') or '').strip() if row else ''


def update_tax_head_office(config, material, address):
    if config.environment != 'sandbox':
        raise PaymentError('总部地址同步仅支持 Stripe 沙盒')
    payload = {f'head_office[address][{key}]': value for key, value in address.items() if value}
    result = stripe_gateway.call(material, 'POST', '/tax/settings', payload)
    office = result.get('head_office')
    actual = office.get('address') if isinstance(office, dict) else None
    if (result.get('object') != 'tax.settings' or result.get('livemode') is not False
        or not isinstance(actual, dict) or any(actual.get(key) != value for key,value in address.items() if value)):
        raise PaymentError('Stripe 未确认沙盒总部地址，请在官方网关核对')
    return dict(address_saved=True, tax_settings_active=result.get('status') == 'active')


def tax_head_office(settings):
    office = settings.get('head_office')
    address = office.get('address') if isinstance(office, dict) else None
    if not isinstance(address, dict):
        return {}
    return {key: address[key] for key in ('country','state','city','postal_code','line1','line2')
            if isinstance(address.get(key), str) and 0 < len(address[key]) <= 250}


def read_tax_head_office(db):
    _, material = sandbox_config(db)
    settings = stripe_gateway.call(material, 'GET', '/tax/settings')
    if settings.get('object') != 'tax.settings' or settings.get('livemode') is not False:
        raise PaymentError('Stripe 总部地址响应并非已配置的沙盒')
    return dict(head_office=tax_head_office(settings), tax_settings_active=settings.get('status') == 'active')


def tax_config_check(config, material, profile, *, include_head_office=False):
    settings = stripe_gateway.call(material, 'GET', '/tax/settings')
    registration = stripe_gateway.call(material, 'GET', '/tax/registrations/' + profile.registration_id)
    sandbox = (config.environment == 'sandbox' and settings.get('livemode') is False
               and registration.get('livemode') is False and settings.get('object') == 'tax.settings'
               and registration.get('object') == 'tax.registration' and registration.get('id') == profile.registration_id)
    if not sandbox:
        raise PaymentError('Stripe Tax 响应与沙盒配置或登记编号不一致')
    defaults = settings.get('defaults')
    address = tax_head_office(settings)
    defaults = defaults if isinstance(defaults, dict) else {}
    checks = [
        ('Stripe Tax 设置', settings.get('status') == 'active'),
        ('总部地址国家', address.get('country') == profile.seller_country),
        ('默认商品税码', defaults.get('tax_code') == profile.tax_code),
        ('默认价格税务行为', defaults.get('tax_behavior') == profile.tax_behavior),
        ('指定国家的税务登记', registration.get('country') == profile.registration_country
            and registration.get('status') == 'active'),
    ]
    results = [dict(label=label, ok=ok) for label, ok in checks]
    if profile.registration_country == 'US':
        country_options = registration.get('country_options')
        us = country_options.get('us') if isinstance(country_options, dict) else None
        us = us if registration.get('country') == 'US' and isinstance(us, dict) else {}
        state = us.get('state')
        registration_type = us.get('type')
        checked_state = state if isinstance(state, str) and re.fullmatch(r'[A-Z]{2}', state) else '未返回有效州代码'
        type_label = (US_REGISTRATION_TYPE_LABELS.get(registration_type, '其他登记类型')
                      if isinstance(registration_type, str) and registration_type else '未返回登记类型')
        results.extend([
            dict(label='登记州代码', ok=state == profile.registration_state,
                 detail=f'预期 {profile.registration_state}，Stripe 返回 {checked_state}'),
            dict(label='登记类型', ok=registration_type == profile.registration_type,
                 detail=f'预期 {US_REGISTRATION_TYPE_LABELS[profile.registration_type]}，Stripe 返回 {type_label}'),
        ])
        if profile.registration_type == 'home_rule_tax':
            local = us.get('home_rule_tax') if registration_type == 'home_rule_tax' else None
            jurisdiction = local.get('jurisdiction') if isinstance(local, dict) else None
            checked_city = (jurisdiction if isinstance(jurisdiction, str)
                            and re.fullmatch(r'[A-Za-z0-9_-]{1,40}', jurisdiction) else '未返回有效城市辖区')
            results.append(dict(label='城市辖区', ok=jurisdiction == profile.city_jurisdiction,
                                detail=f'预期 {profile.city_jurisdiction}，Stripe 返回 {checked_city}'))
    result = dict(ok=all(check['ok'] for check in results), checks=results)
    if include_head_office:
        result['head_office'] = address
    return result


def tax_verifications(db):
    row = db.get(PlatformBusinessConfig, TAX_VERIFICATION_KEY)
    config = payment_config.get_current(db, 'stripe')
    return [dict(record, connection_matches=bool(config and config.environment == 'sandbox'
        and config.id == record['config_id'])) for record in (row.value.get('records', []) if row else [])]


def save_tax_verification(db, config, material, profile, actor):
    result = tax_config_check(config, material, profile, include_head_office=True)
    if not result['ok']:
        return dict(result, saved=False)
    payment_service.lock(db)
    current = payment_config.get_current(db, 'stripe')
    if not current or current.id != config.id:
        raise HTTPException(409, 'Stripe 连接已变化，请重新核对后保存')
    row = db.scalar(select(PlatformBusinessConfig).where(
        PlatformBusinessConfig.key == TAX_VERIFICATION_KEY).with_for_update())
    if row is None:
        row = PlatformBusinessConfig(key=TAX_VERIFICATION_KEY, revision=0, value={})
        db.add(row)
    values = profile.model_dump()
    record = dict(profile=values, checks=result['checks'], head_office=result['head_office'], config_id=config.id,
                  checked_at=payment_service.now().isoformat() + 'Z')
    previous = row.value.get('records', [])
    row.value = {'records': [record, *(r for r in previous if
        (r['config_id'], r['profile']['registration_id']) != (config.id, profile.registration_id))][:30]}
    row.revision += 1
    from .identity_models import PlatformAudit
    db.add(PlatformAudit(actor_id=actor.id, actor=actor.username, action='保存 Stripe 沙盒税务登记核验记录',
                         reason=profile.registration_id, method='POST',
                         path='/api/platform/payments/stripe/tax-verifications', status_code=200))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, '税务核验记录已更新，请刷新后重试') from None
    return dict(result, saved=True, records=tax_verifications(db))


def invoice_amount_details(invoice):
    subtotal = invoice.get('total_excluding_tax')
    if type(subtotal) is not int:
        subtotal = invoice.get('subtotal_excluding_tax')
    if type(subtotal) is not int:
        subtotal = invoice.get('subtotal')
    taxes = invoice.get('total_taxes', invoice.get('total_tax_amounts'))
    details = []
    if isinstance(taxes, list):
        for row in taxes:
            if not isinstance(row, dict) or type(row.get('amount')) is not int:
                return dict(subtotal=subtotal if type(subtotal) is int else None, tax_amount=None, taxes=[])
            base, reason = row.get('taxable_amount'), row.get('taxability_reason')
            details.append(dict(amount=row['amount'], taxable_amount=base if type(base) is int else None,
                reason=reason if isinstance(reason, str) and re.fullmatch(r'[a-z_]{1,60}', reason) else None))
    return dict(subtotal=subtotal if type(subtotal) is int else None,
        tax_amount=sum(row['amount'] for row in details) if isinstance(taxes, list) else None, taxes=details)


def preview_sandbox_invoice(db, price_id, customer_id, subscription_id):
    _, material = sandbox_config(db)
    price = stripe_gateway.call(material, 'GET', '/prices/' + price_id)
    currency, recurring = price.get('currency'), price.get('recurring')
    if (price.get('object') != 'price' or price.get('id') != price_id
        or price.get('livemode') is not False or price.get('active') is not True
        or price.get('type') != 'recurring' or price.get('billing_scheme') != 'per_unit'
        or price.get('transform_quantity') is not None
        or type(price.get('unit_amount')) is not int or price['unit_amount'] <= 0
        or not isinstance(currency, str) or not re.fullmatch(r'[a-z]{3}', currency)
        or not isinstance(recurring, dict) or recurring.get('usage_type') != 'licensed'
        or recurring.get('interval') not in CYCLES or recurring.get('interval_count') != 1):
        raise PaymentError('账单预览须使用同一沙盒内启用的固定月付或年付价格')
    params = {'customer': customer_id, 'automatic_tax[enabled]': 'true'}
    if subscription_id:
        params.update(subscription=subscription_id, preview_mode='recurring')
    else:
        params.update({'subscription_details[items][0][price]': price_id,
            'subscription_details[items][0][quantity]': 1})
    invoice = stripe_gateway.call(material, 'POST', '/invoices/create_preview', params)
    invoice_id = invoice.get('id')
    tax = invoice.get('automatic_tax')
    lines = invoice.get('lines')
    rows = lines.get('data') if isinstance(lines, dict) else None
    if (invoice.get('object') != 'invoice' or invoice.get('livemode') is not False
        or not isinstance(invoice_id, str) or not invoice_id.startswith('upcoming_in_')
        or invoice.get('customer') != customer_id or invoice.get('currency') != currency
        or type(invoice.get('total')) is not int or not isinstance(tax, dict)
        or tax.get('enabled') is not True or tax.get('status') != 'complete'
        or not isinstance(rows, list) or len(rows) != 1 or lines.get('has_more') is not False
        or not isinstance(rows[0], dict)):
        raise PaymentError('Stripe 未返回完整的同一沙盒客户单行预览和计税结果')
    line = rows[0]
    pricing = line.get('pricing')
    price_details = pricing.get('price_details') if isinstance(pricing, dict) else None
    legacy_price = line.get('price')
    returned_price = price_details.get('price') if isinstance(price_details, dict) else (
        legacy_price.get('id') if isinstance(legacy_price, dict) else None)
    period = line.get('period')
    if (returned_price != price_id or line.get('quantity') != 1 or not isinstance(period, dict)
        or type(period.get('start')) is not int or type(period.get('end')) is not int
        or not 0 < period['start'] < period['end'] <= 253402300799):
        raise PaymentError('账单预览与指定周期价格、单份数量或服务期不一致')
    details = invoice_amount_details(invoice)
    if details['tax_amount'] is None or details['subtotal'] is None:
        raise PaymentError('Stripe 未返回可核对的账单税额明细')
    return dict(kind='renewal' if subscription_id else 'initial', currency=currency.upper(),
        amount=invoice['total'], period_start=period['start'], period_end=period['end'], **details)


def invoice_for_order(db, order):
    if order.provider != 'stripe' or order.state != 'paid' or not order.paid_at or not order.provider_trade_no:
        return dict(status='not_applicable')
    session_id = order.checkout_data.get('session_id')
    if not isinstance(session_id, str) or not re.fullmatch(r'cs_[A-Za-z0-9_]{1,196}', session_id):
        return dict(status='unavailable')
    config, material = payment_service.effective_config(db, order)
    # Same-subject config rotations are allowed; a different account is rejected before invoice lookup.
    stripe_gateway.verify_account(config, material)
    session = stripe_gateway.call(material, 'GET', '/checkout/sessions/' + session_id)
    is_live = config.environment == 'production'
    if (session.get('object') != 'checkout.session' or session.get('id') != session_id
        or session.get('livemode') is not is_live or session.get('mode') != 'payment'
        or session.get('client_reference_id') != order.order_no or session.get('payment_status') != 'paid'
        or session.get('payment_intent') != order.provider_trade_no
        or session.get('currency') != order.currency.lower() or type(session.get('amount_total')) is not int
        or session['amount_total'] != order.amount_fen):
        raise PaymentError('Stripe 会话未能与已核验原单匹配')
    invoice_id = session.get('invoice')
    if invoice_id is None:
        return dict(status='not_issued')
    customer = session.get('customer')
    if (not isinstance(invoice_id, str) or not re.fullmatch(r'in_[A-Za-z0-9]{1,190}', invoice_id)
        or not isinstance(customer, str) or not customer.startswith('cus_')):
        raise PaymentError('Stripe 原单商业账单关联不完整')
    invoice = stripe_gateway.call(material, 'GET', '/invoices/' + invoice_id)
    state = invoice.get('status')
    if (invoice.get('object') != 'invoice' or invoice.get('id') != invoice_id
        or invoice.get('livemode') is not is_live or invoice.get('customer') != customer
        or invoice.get('currency') != session['currency'] or type(invoice.get('total')) is not int
        or invoice['total'] != order.amount_fen
        or state not in ('draft', 'open', 'paid', 'uncollectible', 'void')):
        raise PaymentError('Stripe 商业账单与原单的主体、金额或状态未能匹配')
    number = invoice.get('number')
    pdf_url = invoice.get('invoice_pdf')
    safe_pdf = None
    if state != 'draft' and isinstance(pdf_url, str) and len(pdf_url) <= 2048:
        try:
            url = urlsplit(pdf_url)
            if (url.scheme == 'https' and url.netloc in {'pay.stripe.com', 'invoice.stripe.com'}
                and url.path.endswith('/pdf')):
                safe_pdf = pdf_url
        except ValueError:
            pass
    return dict(status=state, number=number if isinstance(number, str) and len(number) <= 80 else None,
                amount=invoice['total'], currency=order.currency, pdf_url=safe_pdf,
                sandbox=not is_live, **invoice_amount_details(invoice))
