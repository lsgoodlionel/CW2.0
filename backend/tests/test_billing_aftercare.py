"""订阅售后与运营公开资料；合成数据，不发起真实资金操作。"""
import hashlib,hmac,json,time
from types import SimpleNamespace
from sqlalchemy import select
from fastapi import HTTPException
import pytest
from tests.test_payments import keys,ledger,order,paid
from app import payment_service as payments,payment_config as cfg,payment_providers as gateway,billing_aftercare as service,stripe_gateway as stripe
from app.billing_models import PaymentRefund,SubscriptionInvoice
from app.payment_models import SubscriptionGrant
from app.billing_router import business_save,OperatorIn
from app.routers.about import about


def paid_order(ledger):
    db,t,u,_=ledger;o=order(ledger);payments.accept(db,o,paid(o),'query','synthetic-paid');return o


def success(order,row,query=False):
    result=dict(code='10000',trade_no=order.provider_trade_no,out_trade_no=order.order_no)
    if query:result.update(out_request_no=row.id,refund_amount='100.00',refund_status='REFUND_SUCCESS')
    else:result.update(refund_fee='100.00',fund_change='Y')
    return result


def test_full_refund_once_restores_unchanged_subscription(ledger,monkeypatch):
    db,t,u,_=ledger;before=payments.snapshot(t);o=paid_order(ledger)
    r=service.request_refund(db,o.order_no,t,u,'合成测试不再使用服务','request-key-1')
    assert service.request_refund(db,o.order_no,t,u,'相同申请无需再退','request-key-1').id==r.id
    calls=[];monkeypatch.setattr(gateway,'alipay_call',lambda *a:(calls.append(a[-1]) or success(o,r)))
    service.process_refund(db,r.id,u,True,'合成运营审核确认全额退款')
    assert r.state=='succeeded' and r.entitlement=='restored' and payments.snapshot(t)==before
    service.process_refund(db,r.id,u,True,'重复请求不得重新退款')
    assert len(calls)==1 and calls[0]['out_request_no']==r.id and o.fulfillment=='refunded'
    payments.accept(db,o,paid(o),'query','replayed-paid')
    assert payments.snapshot(t)==before and len(list(db.scalars(select(SubscriptionGrant))))==1


def test_unknown_refund_uses_original_query(ledger,monkeypatch):
    db,t,u,_=ledger;o=paid_order(ledger);r=service.request_refund(db,o.order_no,t,u,'网络中断等待原单核对','request-key-2')
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:(_ for _ in ()).throw(gateway.PaymentError('合成网络未完成')))
    service.process_refund(db,r.id,u,True,'合成运营审核确认全额退款');assert r.state=='unknown'
    with pytest.raises(HTTPException):service.process_refund(db,r.id,u,True,'不能换新号再次退款')
    calls=[];monkeypatch.setattr(gateway,'alipay_call',lambda *a:(calls.append(a[-2:]) or success(o,r,True)))
    service.process_refund(db,r.id,u,False)
    assert r.state=='succeeded' and calls[0][0]=='alipay.trade.fastpay.refund.query' and calls[0][1]['out_request_no']==r.id


def test_refund_changed_period_not_overwritten_wrong_tenant_hidden(ledger,monkeypatch):
    db,t,u,_=ledger;o=paid_order(ledger)
    with pytest.raises(HTTPException) as ex:service.request_refund(db,o.order_no,SimpleNamespace(id=t.id+10),u,'跨租户请求无权办理','request-key-3')
    assert ex.value.status_code==404
    r=service.request_refund(db,o.order_no,t,u,'合成订阅申请全额退回','request-key-3');t.expires_at='2099-01-01';db.commit()
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:success(o,r))
    service.process_refund(db,r.id,u,True,'合成运营审核确认全额退款')
    assert r.state=='succeeded' and r.entitlement=='needs_review' and t.expires_at=='2099-01-01'
    from app.billing_models import UserNotice
    assert all('needs_review' not in n.message for n in db.scalars(select(UserNotice)))


def test_invoice_blocks_refund(ledger):
    db,t,u,_=ledger;o=paid_order(ledger)
    db.add(SubscriptionInvoice(order_no=o.order_no,tenant_id=t.id,amount_fen=o.amount_fen,buyer={'name':'合成买方'}));db.commit()
    with pytest.raises(HTTPException):service.request_refund(db,o.order_no,t,u,'先核发票红冲状态','request-key-4')


def test_operator_info_revision_and_urls(ledger):
    db,t,u,_=ledger
    result=business_save(OperatorIn(expected_revision=0,company_name='合成软件运营企业',website_name='合成网站',icp_number='合成备案'),db,u)
    assert result['revision']==1 and about(db)['developer']=='合成软件运营企业'
    with pytest.raises(HTTPException):business_save(OperatorIn(expected_revision=0,company_name='不能覆盖新资料'),db,u)
    with pytest.raises(HTTPException):business_save(OperatorIn(expected_revision=1,website_url='javascript:alert(1)'),db,u)


def test_operator_public_security_filing_url(ledger):
    db, _, operator, _ = ledger
    official_urls = [
        'https://beian.mps.gov.cn/#/query/webSearch?code=11010102000001',
        'https://www.beian.gov.cn/portal/registerSystemInfo?recordcode=11010102000001',
        'https://beian.gov.cn/',
    ]
    revision = 0
    for url in official_urls:
        saved = business_save(OperatorIn(expected_revision=revision, public_security_url=url), db, operator)
        revision = saved['revision']
        assert saved['value']['public_security_url'] == url
        assert about(db)['operator']['public_security_url'] == url
    for url in (
        'https://beian.pms.gov.cn/',
        'https://beian.mps.gov.cn.example.test/',
        'http://beian.mps.gov.cn/',
        'https://operator@beian.mps.gov.cn/',
        'https://[beian.mps.gov.cn',
    ):
        with pytest.raises(HTTPException) as exc:
            business_save(OperatorIn(expected_revision=revision, public_security_url=url), db, operator)
        assert exc.value.status_code == 422
    assert about(db)['operator']['public_security_url'] == official_urls[-1]


def test_stripe_secrets_private_and_environment_bound(ledger):
    db,t,u,_=ledger
    result=cfg.save(db,'stripe',dict(app_id='pk_test_synthetic',merchant_id='acct_synthetic',public_origin='https://billing.example.test',environment='sandbox',encryption_mode='none'),dict(stripe_secret_key='sk_test_syntheticsecret',stripe_webhook_secret='whsec_syntheticsecret'))
    assert result['validation']['ready'] and 'sk_test_syntheticsecret' not in json.dumps(result)
    c=cfg.get_current(db,'stripe');assert not cfg.validate(c,dict(stripe_secret_key='sk_live_wrong',stripe_webhook_secret='whsec_test'))['ready']
    with pytest.raises(ValueError):cfg.save(db,'stripe',dict(enabled=True))


def test_stripe_signature_and_freshness():
    material={'stripe_webhook_secret':'whsec_syntheticsecret'};stamp=str(int(time.time()));raw=b'{"id":"evt_synthetic","type":"checkout.session.completed"}'
    sig=hmac.new(material['stripe_webhook_secret'].encode(),stamp.encode()+b'.'+raw,hashlib.sha256).hexdigest()
    assert stripe.verified_event(material,raw,'t='+stamp+',v1='+sig)['id']=='evt_synthetic'
    for body,header in [(raw+b' ','t='+stamp+',v1='+sig),(raw,'t=1,v1='+sig),(raw,'t='+stamp+',t='+stamp+',v1='+sig)]:
        with pytest.raises(gateway.PaymentError):stripe.verified_event(material,body,header)


def test_stripe_paid_requires_charge_time():
    c=SimpleNamespace(environment='sandbox',merchant_id='acct_synthetic')
    data=dict(id='cs_test_synthetic',mode='payment',livemode=False,client_reference_id='CWsynthetic',payment_status='paid',amount_total=500,currency='cny',payment_intent=dict(id='pi_synthetic',status='succeeded',amount_received=500,currency='cny',metadata={'cw_order_no':'CWsynthetic'},latest_charge={'created':int(time.time()),'status':'succeeded','paid':True,'payment_intent':'pi_synthetic','currency':'cny','amount':500}))
    assert stripe.normalized(c,data)['trade_status']=='PAID'
    data['payment_intent']['latest_charge']='ch_synthetic'
    with pytest.raises(gateway.PaymentError):stripe.normalized(c,data)


def test_stripe_http_checkout_webhook_exactly_once(ledger,monkeypatch):
    from tests.test_payments import http_app
    from app import auth_svc,models
    from app.payment_models import PaymentOrder
    db,t,u,engine=ledger;u.is_super_admin=False;db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True));db.commit()
    cfg.save(db,'stripe',dict(app_id='pk_live_synthetic',merchant_id='acct_synthetic',public_origin='https://billing.example.test',environment='production',encryption_mode='none'),dict(stripe_secret_key='sk_live_syntheticsecret',stripe_webhook_secret='whsec_syntheticsecret'))
    c=cfg.get_current(db,'stripe');c.connection_test={'ok':True};db.commit();cfg.save(db,'stripe',dict(enabled=True))
    calls=[];state={'paid':False,'expired':False}
    def fake_call(material,method,path,data=None,key=None):
        calls.append((method,path,data,key))
        if path=='/account':return dict(id='acct_synthetic',charges_enabled=True)
        if path=='/checkout/sessions':
            assert data['adaptive_pricing[enabled]']=='true'
            assert data['line_items[0][price_data][currency]']=='cny'
            assert data['line_items[0][price_data][unit_amount]']==10000
            state['number']=data['client_reference_id'];return dict(id='cs_synthetic',url='https://checkout.stripe.com/c/pay/cs_synthetic',livemode=True)
        if path.startswith('/checkout/sessions/'):
            return dict(id='cs_synthetic',mode='payment',livemode=True,client_reference_id=state['number'],payment_status='paid' if state['paid'] else 'unpaid',status='expired' if state['expired'] else 'complete' if state['paid'] else 'open',amount_total=10000,currency='cny',payment_intent=dict(id='pi_synthetic',status='succeeded',amount_received=10000,currency='cny',metadata={'cw_order_no':state['number']},presentment_details=dict(presentment_currency='usd',presentment_amount=1408),latest_charge=dict(status='succeeded',paid=True,payment_intent='pi_synthetic',currency='cny',amount=10000,created=int(time.time()))) if state['paid'] else None)
        raise AssertionError('Unexpected Stripe API path')
    monkeypatch.setattr(stripe,'call',fake_call)
    client=http_app(ledger,monkeypatch);h={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    q=client.post('/api/billing/quote',headers=h,json={'plan_code':'standard'}).json()
    from tests.test_payments import published_terms
    accepted=published_terms(db,u)
    result=client.post('/api/billing/orders',headers=h,json=dict(plan_code='standard',provider='stripe',idempotency_key='stripe-http-synthetic',quote_token=q['quote_token'],agreements=accepted))
    assert result.status_code==201,result.text
    number=result.json()['order_no']
    assert client.post('/api/billing/orders/'+number+'/checkout',headers=h).status_code==200
    assert len([c for c in calls if c[0]=='POST'])==1
    state['paid']=True
    event=json.dumps(dict(id='evt_http_synthetic',type='checkout.session.completed',livemode=True,data={'object':{'id':'cs_synthetic','client_reference_id':number}})).encode()
    stamp=str(int(time.time()));sig=hmac.new(b'whsec_syntheticsecret',stamp.encode()+b'.'+event,hashlib.sha256).hexdigest();headers={'stripe-signature':'t='+stamp+',v1='+sig}
    assert client.post('/api/payments/stripe/notify',content=event,headers=headers).status_code==200
    assert client.post('/api/payments/stripe/notify',content=event,headers=headers).status_code==200
    db.expire_all();o=db.get(PaymentOrder,number)
    assert o.state=='paid' and o.fulfillment=='applied' and len(list(db.scalars(select(SubscriptionGrant))))==1
    assert payments.order_out(o)['presentment']==dict(currency='USD',amount=1408)
    assert (o.currency,o.amount_fen)==('CNY',10000)
    assert client.post('/api/payments/stripe/notify',content=event+b' ',headers=headers).status_code==400
    assert len(list(db.scalars(select(SubscriptionGrant))))==1


def test_stripe_closed_unpaid_session_has_stable_identity():
    c=SimpleNamespace(environment='sandbox',merchant_id='acct_synthetic')
    result=stripe.normalized(c,dict(id='cs_expired',mode='payment',livemode=False,client_reference_id='CWexpired',payment_status='unpaid',status='expired',amount_total=500,currency='cny',payment_intent=None))
    assert result['trade_status']=='CLOSED' and result['trade_no']=='cs_expired' and result['paid_timestamp'] is None


def test_stripe_sandbox_account_probe_is_read_only_and_bound_to_saved_configuration(ledger, monkeypatch):
    from app import auth_svc
    from app.payment_models import PaymentOrder
    from tests.test_payments import http_app

    db, _, actor, _ = ledger
    settings = dict(app_id='pk_test_synthetic', merchant_id='acct_synthetic', environment='sandbox',
                    public_origin='https://billing.example.test:15008', encryption_mode='none', enabled=False)
    cfg.save(db, 'stripe', settings, dict(stripe_secret_key='rk_test_synthetic',
                                         stripe_webhook_secret='whsec_synthetic'))
    calls = []

    def account_read(material, method, path):
        calls.append((method, path))
        assert material['stripe_secret_key'].startswith('rk_test_')
        return dict(id='acct_synthetic', charges_enabled=True, country='US', default_currency='usd',
                    unrelated_private_profile='must-not-be-returned')

    monkeypatch.setattr(stripe, 'call', account_read)
    client = http_app(ledger, monkeypatch)
    headers = {'Authorization': 'Bearer ' + auth_svc.make_token(actor.id)}
    response = client.post('/api/platform/payments/stripe/test', headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['ok'] and result['account_country'] == 'US' and result['account_default_currency'] == 'USD'
    assert len(result['diagnostic_id']) == 12 and result['elapsed_ms'] >= 0
    assert 'unrelated_private_profile' not in response.text
    assert calls == [('GET', '/account')] and db.query(PaymentOrder).count() == 0
    assert not cfg.get_current(db, 'stripe').enabled
    cfg.save(db, 'stripe', {'merchant_id': 'acct_different'})
    assert cfg.get_current(db, 'stripe').connection_test == {}
    bad = client.post('/api/platform/payments/stripe/test', headers=headers)
    assert bad.status_code == 200 and not bad.json()['ok']
    assert bad.json()['diagnostic_id'] != result['diagnostic_id']


def test_stripe_publishable_key_fits_old_postgresql_install_after_migration(ledger):
    from sqlalchemy import inspect, text
    from app.init_db import _widen_payment_app_id
    from app.payment_models import PaymentConfig

    db, _, _, engine = ledger
    prior = cfg.get_current(db, 'alipay')
    old_identity = (prior.id, prior.app_id, prior.encrypted_material)
    alpha = 'pk_test_' + ('A' * 99)
    values = dict(app_id=alpha, merchant_id='acct_synthetic', environment='sandbox',
                  public_origin='https://billing.example.test', enabled=False)
    materials = dict(stripe_secret_key='rk_test_synthetic', stripe_webhook_secret='whsec_synthetic')
    db.commit()
    if engine.dialect.name == 'postgresql':
        import importlib.util
        from pathlib import Path

        from sqlalchemy.exc import DataError
        from app.tenant import set_current_tenant
        from app.workflow_presets import ensure_defaults

        runtime_path = Path(__file__).resolve().parents[2] / 'scripts' / 'upgrade-runtime.py'
        spec = importlib.util.spec_from_file_location('stripe_upgrade_fixture', runtime_path)
        runtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runtime)
        tenant = ledger[1]
        set_current_tenant(tenant.id)
        ensure_defaults(db)
        db.commit()
        set_current_tenant(None)
        with engine.begin() as conn:
            conn.execute(text('ALTER TABLE payment_configs ALTER COLUMN app_id TYPE VARCHAR(80)'))
        with pytest.raises(DataError):
            cfg.save(db, 'stripe', values, materials)
        db.rollback()
        before = runtime.snapshot(engine)
        for _ in range(2):
            pg_schema = inspect(engine)
            _widen_payment_app_id(engine, pg_schema, set(pg_schema.get_table_names()))
        col = next(c for c in inspect(engine).get_columns('payment_configs') if c['name'] == 'app_id')
        assert col['type'].length == 300
        after = runtime.snapshot(engine)
        assert runtime.expected(before, after, engine) == {'payment_configs.widened_columns':['app_id']}
        assert before['tables']['payment_configs']['rows'] == after['tables']['payment_configs']['rows']

    config = cfg.save(db, 'stripe', values, materials)
    assert config['app_id'] == alpha and config['validation']['ready'] and not config['enabled']
    db.expire_all()
    previous = db.get(PaymentConfig, old_identity[0])
    assert (previous.id, previous.app_id, previous.encrypted_material) == old_identity


def test_stripe_pending_verification_is_distinct_from_bad_credentials(monkeypatch):
    config = SimpleNamespace(merchant_id='acct_synthetic', environment='sandbox')
    account = dict(id=config.merchant_id, charges_enabled=False, details_submitted=False,
                   requirements=dict(disabled_reason='requirements.pending_verification',
                                     currently_due=[], past_due=[], pending_verification=[]))
    monkeypatch.setattr(stripe, 'call', lambda *args: account)
    result = stripe.verify_account(config, {})
    assert result['account_connected'] and not result['ok'] and not result['charges_enabled']
    assert result['disabled_reason'] == 'requirements.pending_verification'
    assert '接口未列出待补' in result['message']

    account['requirements']['currently_due'] = ['private.field']
    account['requirements']['disabled_reason'] = 'do-not-echo'
    result = stripe.verify_account(config, {})
    assert result['requirement_counts']['currently_due'] == 1
    assert result['disabled_reason'] is None
    assert 'private.field' not in str(result) and 'do-not-echo' not in str(result)
    account['id'] = 'acct_other'
    with pytest.raises(gateway.PaymentError, match='账户ID不一致'):
        stripe.verify_account(config, {})


def test_stripe_product_probe_is_sandbox_only_stateless_and_super_admin_only(ledger, monkeypatch):
    from app import auth_svc
    from app.payment_models import PaymentOrder
    from tests.test_payments import http_app

    db, tenant, actor, _ = ledger
    cfg.save(db, 'stripe', dict(app_id='pk_test_synthetic', merchant_id='acct_synthetic',
             environment='sandbox', public_origin='https://billing.example.test', enabled=False),
             dict(stripe_secret_key='rk_test_synthetic', stripe_webhook_secret='whsec_synthetic'))
    calls = []
    tax_settings = dict(object='tax.settings', livemode=False, status='active')

    def request_read(material, method, path):
        calls.append((method, path))
        if path == '/account':
            return dict(id='acct_synthetic', charges_enabled=False)
        if path.startswith('/prices?'):
            return dict(object='list', data=[dict(livemode=False, product='hidden-product')])
        if path.startswith('/invoices?'):
            raise gateway.PaymentError('do not echo upstream')
        if path == '/tax/settings':
            return tax_settings
        if path.startswith('/tax/registrations?'):
            return dict(object='list', data=[])
        pytest.fail('Unexpected Stripe request')

    monkeypatch.setattr(stripe, 'call', request_read)
    client = http_app(ledger, monkeypatch)
    url = '/api/platform/payments/stripe/product-readiness'
    assert client.post(url).status_code == 401
    from app.models import TenantMembership, User
    member = User(username='synthetic-non-operator', password_hash=actor.password_hash, is_active=True)
    db.add(member)
    db.flush()
    db.add(TenantMembership(user_id=member.id, tenant_id=tenant.id, is_tenant_admin=True))
    db.commit()
    tenant_headers = {'Authorization': 'Bearer ' + auth_svc.make_token(member.id, tenant.id)}
    assert client.post(url, headers=tenant_headers).status_code == 403
    assert calls == []
    headers = {'Authorization': 'Bearer ' + auth_svc.make_token(actor.id)}
    response = client.post(url, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result['account']['ok']
    assert {name: value['status'] for name, value in result['products'].items()} == {
        'billing': 'present', 'invoicing': 'unavailable', 'tax': 'missing',
    }
    assert 'hidden-product' not in response.text and 'do not echo upstream' not in response.text
    assert len(calls) == 5 and all(method == 'GET' for method, _ in calls)
    config = cfg.get_current(db, 'stripe')
    assert not config.enabled and config.connection_test == {}
    assert db.query(PaymentOrder).count() == 0
    assert db.query(SubscriptionGrant).count() == 0
    with pytest.raises(gateway.PaymentError, match='仅支持'):
        stripe.product_readiness(SimpleNamespace(environment='production'), {})
    assert len(calls) == 5

    tax_settings.update(status='pending', status_details={'pending': {'missing_fields': ['head_office', 'hidden']}})
    calls.clear()
    response = client.post(url, headers=headers)
    assert response.status_code == 200
    assert '尚缺总部地址' in response.json()['products']['tax']['message']
    assert 'hidden' not in response.text
    assert len(calls) == 4 and all('/tax/registrations' not in path for _, path in calls)


def test_stripe_product_setup_never_enables_billing(ledger, monkeypatch):
    from app import auth_svc, models
    from app.payment_models import PaymentOrder
    from tests.test_payments import http_app

    db, _, actor, _ = ledger
    cfg.save(db, 'stripe', dict(app_id='pk_test_synthetic', merchant_id='acct_synthetic',
             environment='sandbox', public_origin='https://billing.example.test', enabled=False),
             dict(stripe_secret_key='rk_test_synthetic', stripe_webhook_secret='whsec_synthetic'))
    calls = []
    price = dict(object='price', id='price_synthetic', livemode=False, active=True, type='recurring',
                 currency='cny', unit_amount=10000, billing_scheme='per_unit',
                 recurring=dict(interval='month', interval_count=1, usage_type='licensed'))
    registration = dict(object='tax.registration', id='taxreg_Synthetic', livemode=False, country='US', status='active',
                        country_options={'us': {'state': 'CO', 'type': 'state_sales_tax'}})
    settings = dict(object='tax.settings', livemode=False, status='active',
                    head_office={'address':{'country':'US','line1':'hidden-street'}},
                    defaults=dict(tax_code='txcd_10000000',tax_behavior='inclusive'))

    def transport(_, method, path):
        calls.append((method, path))
        if path == '/account':
            return dict(id='acct_synthetic', charges_enabled=False)
        return {'/prices/price_synthetic':price,'/tax/settings':settings,
                '/tax/registrations/taxreg_Synthetic':registration}[path]

    monkeypatch.setattr(stripe, 'call', transport)
    client = http_app(ledger, monkeypatch)
    headers = {'Authorization':'Bearer '+auth_svc.make_token(actor.id)}
    url = '/api/platform/payments/stripe/price-mappings'
    assert client.get(url).status_code == 401
    payload = dict(plan_code='standard',price_id='price_synthetic',expected_revision=0)
    price['currency'] = 'usd'
    assert client.put(url,json=payload,headers=headers).status_code == 409
    assert client.get(url,headers=headers).json()['revision'] == 0
    price['currency'] = 'cny'
    r = client.put(url,json=payload,headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()['revision'] == 1 and r.json()['plans'][0]['mapping_current']
    assert client.put(url,json=payload,headers=headers).status_code == 409
    plan = db.get(models.PlatformPlan,'standard')
    plan.price = 101
    db.commit()
    assert not client.get(url,headers=headers).json()['plans'][0]['mapping_current']

    tax_url = '/api/platform/payments/stripe/tax-check'
    tax = dict(seller_country='US',registration_country='US',registration_id='taxreg_Synthetic',
               tax_code='txcd_10000000',tax_behavior='inclusive',
               registration_state='CO',registration_type='state_sales_tax')
    r = client.post(tax_url,json=tax,headers=headers)
    assert r.status_code == 200 and r.json()['ok'] and 'hidden-street' not in r.text
    registration['country'] = 'CA'
    assert not client.post(tax_url,json=tax,headers=headers).json()['ok']
    ca_profile = {key: value for key, value in tax.items() if key not in ('registration_state', 'registration_type')}
    assert client.post(tax_url,json={**ca_profile, 'registration_country':'CA'},headers=headers).json()['ok']
    settings['livemode'] = True
    assert client.post(tax_url,json=tax,headers=headers).status_code == 409

    assert all(method=='GET' for method,_ in calls)
    assert not cfg.get_current(db,'stripe').enabled
    assert db.query(PaymentOrder).count() == db.query(SubscriptionGrant).count() == 0


def test_stripe_tax_registration_checks_us_state_and_city(ledger, monkeypatch):
    from app import auth_svc
    from tests.test_payments import http_app

    db, _, actor, _ = ledger
    cfg.save(db, 'stripe', dict(app_id='pk_test_synthetic', merchant_id='acct_synthetic',
             environment='sandbox', public_origin='https://billing.example.test', enabled=False),
             dict(stripe_secret_key='rk_test_synthetic', stripe_webhook_secret='whsec_synthetic'))
    settings = dict(object='tax.settings', livemode=False, status='active',
                    head_office={'address': {'country': 'US'}},
                    defaults={'tax_code': 'txcd_10000000', 'tax_behavior': 'exclusive'})
    registrations = {
        'taxreg_State': {'state': 'CO', 'type': 'state_sales_tax'},
        'taxreg_Denver': {'state': 'CO', 'type': 'home_rule_tax', 'home_rule_tax': {'jurisdiction': '20000'}},
        'taxreg_MissingCity': {'state': 'CO', 'type': 'home_rule_tax'},
    }
    calls = []

    def transport(_, method, path):
        calls.append((method, path))
        if path == '/account':
            return {'id': 'acct_synthetic', 'charges_enabled': False}
        if path == '/tax/settings':
            return settings
        registration_id = path.rsplit('/', 1)[-1]
        return dict(object='tax.registration', id=registration_id, livemode=False, country='US', status='active',
                    country_options={'us': registrations[registration_id]})

    monkeypatch.setattr(stripe, 'call', transport)
    client = http_app(ledger, monkeypatch)
    headers = {'Authorization': 'Bearer ' + auth_svc.make_token(actor.id)}
    url = '/api/platform/payments/stripe/tax-check'
    common = dict(seller_country='US', registration_country='US',
                  tax_code='txcd_10000000', tax_behavior='exclusive', registration_state='CO')
    state = dict(common, registration_id='taxreg_State', registration_type='state_sales_tax')
    city = dict(common, registration_id='taxreg_Denver', registration_type='home_rule_tax', city_jurisdiction='20000')

    for payload in (state, city):
        assert client.post(url, json=payload, headers=headers).json()['ok']

    for payload, label, detail in (
        (dict(city, registration_id='taxreg_State'), '登记类型', 'Stripe 返回 州级销售税'),
        (dict(state, registration_id='taxreg_Denver'), '登记类型', 'Stripe 返回 市级自治销售税'),
        (dict(city, registration_state='WA'), '登记州代码', 'Stripe 返回 CO'),
        (dict(city, city_jurisdiction='20001'), '城市辖区', 'Stripe 返回 20000'),
        (dict(city, registration_id='taxreg_MissingCity'), '城市辖区', '未返回有效城市辖区'),
    ):
        result = client.post(url, json=payload, headers=headers).json()
        assert not result['ok']
        mismatch = next(check for check in result['checks'] if check['label'] == label)
        assert not mismatch['ok'] and detail in mismatch['detail']

    before = list(calls)
    for payload, detail in (
        (dict(state, registration_state=None), '须填写州代码和登记类型'),
        (dict(city, city_jurisdiction=None), '须填写城市辖区代码'),
        (dict(city, city_jurisdiction='2000'), '五位城市代码'),
        (dict(state, city_jurisdiction='20000'), '无需填写城市辖区'),
        (dict(state, registration_country='CA'), '仅用于美国登记'),
    ):
        result = client.post(url, json=payload, headers=headers)
        assert result.status_code == 422 and detail in result.text
    assert calls == before
    evidence_url='/api/platform/payments/stripe/tax-verifications'
    assert client.get(evidence_url,headers=headers).json()==[]
    assert client.get('/api/platform/payments/stripe/tax-head-office/saved',headers=headers).json()==dict(
        head_office={'country':'US'},tax_settings_active=True)
    for payload in (state,city):
        assert client.post(evidence_url,json=payload,headers=headers).json()['saved']
    records=client.get(evidence_url,headers=headers).json()
    assert [r['profile']['registration_id'] for r in records]==['taxreg_Denver','taxreg_State']
    assert all(r['connection_matches'] and r['checked_at'].endswith('Z') for r in records)
    assert not client.post(evidence_url,json=dict(city,city_jurisdiction='20001'),headers=headers).json()['saved']
    assert client.get(evidence_url,headers=headers).json()==records
    assert all(method == 'GET' for method, _ in calls)
    assert not cfg.get_current(db, 'stripe').enabled


def test_plan_policy_freezes_at_order_and_blocks_only_configured_limits(ledger):
    from datetime import date
    from fastapi import HTTPException
    from app import models, plan_limits
    from app.tenant import set_current_tenant
    from tests.test_payments import paid

    db,tenant,operator,_=ledger
    p=db.get(models.PlatformPlan,'standard')
    policy=dict(max_members=7,monthly_manual_vouchers=1,modules=['contract'])
    p.plan_limits=policy
    db.commit()
    set_current_tenant(tenant.id)
    q=payments.quote(db,tenant,'standard')
    original=q['quote_token']
    p.plan_limits={**policy,'modules':['tax']};db.commit()
    with pytest.raises(HTTPException,match='刷新报价'):
        payments.create_order(db,tenant,operator,'alipay','standard','old-price-policy',False,original)
    current=payments.quote(db,tenant,'standard')
    o=payments.create_order(db,tenant,operator,'alipay','standard','policy-order',False,current['quote_token'])
    p.plan_limits=None;db.commit()
    payments.accept(db,o,paid(o),'notify','fixture-policy')
    assert tenant.plan_limits=={**policy,'modules':['tax']}
    assert not plan_limits.module_allowed(tenant,'contract') and plan_limits.module_allowed(tenant,'tax')
    assert plan_limits.module_allowed(tenant,'voucher')
    assert tenant.max_users==5
    first=date(2027,1,1)
    plan_limits.require_manual_voucher_capacity(db,first)
    db.add(models.Voucher(tenant_id=tenant.id,voucher_no='记-202701-001',voucher_date=first))
    db.commit()
    with pytest.raises(HTTPException,match='暂不能新增手工凭证'):
        plan_limits.require_manual_voucher_capacity(db,first)
    plan_limits.require_manual_voucher_capacity(db,date(2027,2,1))
    payments.restore_snapshot(tenant,db.get(SubscriptionGrant,o.order_no).before)
    assert tenant.plan_limits is None


def test_stripe_sandbox_invoice_preview_initial_and_renewal(ledger, monkeypatch):
    from app import auth_svc, models
    from app.payment_models import PaymentOrder
    from tests.test_payments import http_app

    db, tenant, operator, _ = ledger
    config = dict(app_id='pk_test_synthetic', merchant_id='acct_synthetic', environment='sandbox',
                  public_origin='https://billing.example.test', enabled=False)
    cfg.save(db, 'stripe', config,
             dict(stripe_secret_key='rk_test_synthetic', stripe_webhook_secret='whsec_synthetic'))
    tenant_admin = models.User(username='preview-tenant-admin', password_hash=operator.password_hash, is_active=True)
    db.add(tenant_admin)
    db.flush()
    db.add(models.TenantMembership(user_id=tenant_admin.id, tenant_id=tenant.id, is_tenant_admin=True))
    db.commit()
    price = dict(object='price', id='price_Denver', livemode=False, active=True, type='recurring',
                 billing_scheme='per_unit', currency='usd', unit_amount=10000,
                 recurring=dict(interval='month', interval_count=1, usage_type='licensed'))
    preview = dict(object='invoice', id='upcoming_in_Denver', livemode=False,
        customer='cus_Denver', currency='usd', total_excluding_tax=10000, total=10915,
        automatic_tax=dict(enabled=True, status='complete'),
        total_taxes=[dict(amount=915, taxable_amount=10000, taxability_reason='standard_rated')],
        lines=dict(has_more=False, data=[dict(quantity=1, pricing=dict(price_details=dict(price='price_Denver')),
                                              period=dict(start=1798995600, end=1801674000))]))
    calls = []

    def transport(_, method, path, form=None):
        calls.append((method, path, form))
        return {'/account': {'id': 'acct_synthetic'}, '/prices/price_Denver': price,
                '/invoices/create_preview': preview}[path]

    monkeypatch.setattr(stripe, 'call', transport)
    client = http_app(ledger, monkeypatch)
    url = '/api/platform/payments/stripe/invoice-preview'
    payload = dict(price_id='price_Denver', customer_id='cus_Denver')
    assert client.post(url, json=payload).status_code == 401
    assert client.post(url, json=payload, headers={
        'Authorization': 'Bearer ' + auth_svc.make_token(tenant_admin.id, tenant.id)}).status_code == 403
    assert not calls
    headers = {'Authorization': 'Bearer ' + auth_svc.make_token(operator.id)}
    order_count = db.query(PaymentOrder).count()
    initial = client.post(url, json=payload, headers=headers)
    assert initial.status_code == 200, initial.text
    assert initial.headers['Cache-Control'] == 'private, no-store'
    assert initial.json() == dict(kind='initial', currency='USD', subtotal=10000, amount=10915,
        period_start=1798995600, period_end=1801674000, tax_amount=915,
        taxes=[dict(amount=915, taxable_amount=10000, reason='standard_rated')])
    assert calls[-1] == ('POST', '/invoices/create_preview', {
        'customer': 'cus_Denver', 'automatic_tax[enabled]': 'true',
        'subscription_details[items][0][price]': 'price_Denver', 'subscription_details[items][0][quantity]': 1})
    preview['lines']['data'][0]['period'] = dict(start=1801674000, end=1804093200)
    renewal = client.post(url, json=dict(payload, subscription_id='sub_Denver'), headers=headers)
    assert renewal.json()['kind'] == 'renewal' and renewal.json()['period_end'] == 1804093200
    assert calls[-1] == ('POST', '/invoices/create_preview', {
        'customer': 'cus_Denver', 'automatic_tax[enabled]': 'true', 'subscription': 'sub_Denver',
        'preview_mode': 'recurring'})
    preview['automatic_tax']['status'] = 'requires_location_inputs'
    assert client.post(url, json=payload, headers=headers).status_code == 409
    preview['automatic_tax']['status'] = 'complete'
    preview['lines']['data'][0]['pricing']['price_details']['price'] = 'price_Other'
    assert client.post(url, json=payload, headers=headers).status_code == 409
    calls.clear()
    cfg.get_current(db, 'stripe').environment = 'production'
    db.commit()
    assert client.post(url, json=payload, headers=headers).status_code == 409
    assert calls == []
    assert db.query(PaymentOrder).count() == order_count
    assert db.query(SubscriptionGrant).count() == 0


def test_stripe_commercial_invoice_is_read_from_the_tenant_original_order(ledger, monkeypatch):
    from app import auth_svc, models
    from app.payment_models import PaymentOrder
    from tests.test_payments import http_app

    db, tenant, operator, _ = ledger
    cfg.save(db,'stripe',dict(app_id='pk_test_synthetic',merchant_id='acct_synthetic',environment='sandbox',
             public_origin='https://billing.example.test',enabled=False),
             dict(stripe_secret_key='rk_test_synthetic',stripe_webhook_secret='whsec_synthetic'))
    admin = models.User(username='stripe-tenant-admin', password_hash=operator.password_hash,is_active=True)
    foreign = models.Tenant(name='Stripe 另一企业',code='stripe_other',status='active')
    db.add_all([admin,foreign]);db.flush()
    db.add_all([models.TenantMembership(user_id=admin.id, tenant_id=t.id,is_tenant_admin=True)
                for t in (tenant,foreign)])
    original = PaymentOrder(order_no='CWsyntheticinvoice',provider='stripe',tenant_id=tenant.id,
                config_id=cfg.get_current(db,'stripe').id,amount_fen=10000,currency='CNY',
                plan_code='standard',state='paid',expires_at=payments.now(),paid_at=payments.now(),
                provider_trade_no='pi_original',checkout_data={'session_id':'cs_synthetic'},idempotency_key='invoice-fixture')
    db.add(original);db.commit()
    calls = []
    session = dict(object='checkout.session',id='cs_synthetic',livemode=False,mode='payment',
                   client_reference_id=original.order_no,payment_status='paid',payment_intent='pi_original',
                   amount_total=10000,currency='cny',customer='cus_original',invoice='in_original')
    invoice = dict(object='invoice',id='in_original',livemode=False,customer='cus_original',currency='cny',
                   total=10000,total_excluding_tax=9500,status='paid',number='CW-SANDBOX-1',customer_email='hidden@example.test',
                   total_taxes=[dict(amount=500,taxable_amount=9500,taxability_reason='standard_rated')],
                   hosted_invoice_url='https://invoice.stripe.com/collect',invoice_pdf='https://pay.stripe.com/fixture/pdf')

    def transport(_,method,path):
        calls.append((method,path))
        return {'/account':dict(id='acct_synthetic',charges_enabled=False),
                '/checkout/sessions/cs_synthetic':session,'/invoices/in_original':invoice}[path]

    monkeypatch.setattr(stripe,'call',transport)
    client = http_app(ledger,monkeypatch)
    url = '/api/billing/orders/'+original.order_no+'/stripe-invoice'
    def headers(tid):return {'Authorization':'Bearer '+auth_svc.make_token(admin.id,tid)}
    assert client.get(url,headers=headers(foreign.id)).status_code==404
    assert calls == []
    r = client.get(url,headers=headers(tenant.id))
    assert r.status_code==200, r.text
    assert r.json()['status']=='paid' and r.json()['pdf_url']==invoice['invoice_pdf']
    assert (r.json()['subtotal'], r.json()['tax_amount']) == (9500,500)
    assert r.json()['taxes'] == [dict(amount=500,taxable_amount=9500,reason='standard_rated')]
    assert r.headers['Cache-Control']=='private, no-store'
    assert 'hidden@example.test' not in r.text and '/collect' not in r.text
    invoice['customer']='cus_another'
    assert client.get(url,headers=headers(tenant.id)).status_code==409
    invoice['customer']='cus_original'
    invoice['invoice_pdf']='https://not-stripe.example/fixture/pdf'
    assert client.get(url,headers=headers(tenant.id)).json()['pdf_url'] is None
    session['invoice']=None
    assert client.get(url,headers=headers(tenant.id)).json()['status']=='not_issued'
    assert all(m=='GET' for m,_ in calls) and db.query(SubscriptionGrant).count()==0


def test_stripe_managed_price_sync_reuses_version_and_follows_plan_changes(ledger, monkeypatch):
    from app import auth_svc
    from app.payment_models import PaymentOrder
    from app.routers.platform import PlanIn, save_plan
    from tests.test_payments import http_app
    from urllib.parse import parse_qs, urlsplit

    db, _, actor, _ = ledger
    cfg.save(db, 'stripe', dict(app_id='pk_test_synthetic', merchant_id='acct_synthetic',
             environment='sandbox', public_origin='https://billing.example.test', enabled=False),
             dict(stripe_secret_key='rk_test_synthetic', stripe_webhook_secret='whsec_synthetic'))
    seen, catalog = [], {}
    def route(material, method, path, data=None, key=None):
        seen.append((method, path))
        if path == '/account':
            return dict(id='acct_synthetic', charges_enabled=False)
        if method == 'GET':
            lookup = parse_qs(urlsplit(path).query)['lookup_keys[0]'][0]
            return dict(object='list',data=[catalog[lookup]] if lookup in catalog else [],has_more=False)
        assert (method,path)==('POST','/prices') and key==data['lookup_key']
        price=dict(object='price',id=f'price_Synthetic{len(catalog)}', lookup_key=key,
                   livemode=False,active=True,type='recurring',currency='cny',unit_amount=data['unit_amount'],
                   billing_scheme='per_unit',recurring=dict(interval=data['recurring[interval]'],interval_count=1,usage_type='licensed'))
        assert key not in catalog
        catalog[key]=price
        return price

    monkeypatch.setattr(stripe,'call',route)
    client=http_app(ledger,monkeypatch)
    headers={'Authorization':'Bearer '+auth_svc.make_token(actor.id)}
    url='/api/platform/payments/stripe/sync-price'
    payload=dict(plan_code='standard',expected_revision=0,confirmed=True)
    assert client.post(url,json=payload,headers=headers).status_code==200
    assert len(catalog)==1
    again=client.post(url,json={**payload,'expected_revision':1},headers=headers)
    assert again.status_code==200 and len(catalog)==1
    saved=save_plan('standard',PlanIn(name='合成新版套餐',price='120.00',billing_cycle='year'),db,actor)
    assert saved['stripe_price_sync']=='CW 套餐已保存，Stripe 沙盒周期价格已同步'
    assert len(catalog)==2
    overview=client.get('/api/platform/payments/stripe/price-mappings',headers=headers).json()
    assert overview['plans'][0]['mapping_current'] and overview['plans'][0]['price_id']=='price_Synthetic1'
    assert all(method=='GET' or path=='/prices' for method,path in seen)
    assert db.query(PaymentOrder).count()==db.query(SubscriptionGrant).count()==0
    assert not cfg.get_current(db,'stripe').enabled


def test_stripe_tax_head_office_uses_admin_confirmed_operator_address(ledger, monkeypatch):
    from app import auth_svc
    from app.billing_models import PlatformBusinessConfig
    from tests.test_payments import http_app

    db, _, actor, _=ledger
    db.add(PlatformBusinessConfig(key='operator',value={'registered_address':'合成运营地址'}));db.commit()
    cfg.save(db,'stripe',dict(app_id='pk_test_synthetic',merchant_id='acct_synthetic',environment='sandbox',
             public_origin='https://billing.example.test',enabled=False),
             dict(stripe_secret_key='rk_test_synthetic',stripe_webhook_secret='whsec_synthetic'))
    calls=[]
    def route(material,method,path,data=None):
        calls.append((method,path,data))
        if method=='GET':return dict(id='acct_synthetic',charges_enabled=False)
        return dict(object='tax.settings',livemode=False,status='active',head_office=dict(address=dict(country='CN',city='合成城市',line1='合成运营地址')))
    monkeypatch.setattr(stripe,'call',route)
    client=http_app(ledger,monkeypatch)
    headers={'Authorization':'Bearer '+auth_svc.make_token(actor.id)}
    url='/api/platform/payments/stripe/tax-head-office'
    assert client.get(url,headers=headers).json()=={'operator_address':'合成运营地址'}
    payload=dict(country='CN',city='合成城市',line1='旧地址',use_operator_address=True,confirmed=True)
    assert client.put(url,json=payload,headers=headers).status_code==409 and calls==[]
    r=client.put(url,json={**payload,'line1':'合成运营地址'},headers=headers)
    assert r.status_code==200,r.text
    assert r.json()=={'address_saved':True,'tax_settings_active':True}
    assert calls[-1]==('POST','/tax/settings',{'head_office[address][country]':'CN',
                         'head_office[address][city]':'合成城市','head_office[address][line1]':'合成运营地址'})
    assert '合成运营地址' not in r.text and not cfg.get_current(db,'stripe').enabled


def test_stripe_checkout_documents_are_opt_in_and_never_requested_in_live_mode(ledger, monkeypatch):
    from app import auth_svc
    from app.payment_models import PaymentOrder
    from tests.test_payments import http_app

    db, _, actor, _=ledger
    cfg.save(db,'stripe',dict(app_id='pk_test_synthetic',merchant_id='acct_synthetic',environment='sandbox',
             public_origin='https://billing.example.test',enabled=False),
             dict(stripe_secret_key='rk_test_synthetic',stripe_webhook_secret='whsec_synthetic'))
    headers={'Authorization':'Bearer '+auth_svc.make_token(actor.id)}
    client=http_app(ledger,monkeypatch)
    path='/api/platform/payments/stripe/checkout-documents'
    calls=[]
    def route(material,method,path,data=None,key=None):
        calls.append((method,path,data))
        if method=='GET':return dict(id='acct_synthetic',charges_enabled=True)
        return dict(id='cs_synthetic',url='https://checkout.stripe.com/pay/synthetic',livemode=live)
    monkeypatch.setattr(stripe,'call',route)
    assert client.get(path,headers=headers).json()=={'invoice_creation':False,'revision':0}
    response=client.put(path,json=dict(invoice_creation=True,expected_revision=0,confirmed=True),headers=headers)
    assert response.status_code==200 and response.json()['invoice_creation']
    assert calls==[] and db.query(PaymentOrder).count()==0
    config=cfg.get_current(db,'stripe')
    mock_order=SimpleNamespace(order_no='CWsynthetic',amount_fen=300,currency='CNY',
        plan_snapshot=dict(name='合成订阅',stripe_invoice_creation=True),expires_at=payments.now())
    live=False
    stripe.checkout(config,{},mock_order)
    assert calls[-1][2]['invoice_creation[enabled]']=='true'
    assert calls[-1][2]['customer_creation']=='always'
    assert calls[-1][2]['invoice_creation[invoice_data][metadata][cw_order_no]']==mock_order.order_no
    live=True
    stripe.checkout(SimpleNamespace(environment='production',public_origin=config.public_origin,merchant_id=config.merchant_id),{},mock_order)
    assert 'invoice_creation[enabled]' not in calls[-1][2]
    assert db.query(PaymentOrder).count()==0 and not config.enabled
