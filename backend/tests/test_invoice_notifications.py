"""乐企发票及FROM消息双通道隔离验收，全为合成主体、假网关、假SMTP。"""
import io,json,zipfile
from urllib.parse import urlencode
from types import SimpleNamespace
from sqlalchemy import select
import pytest
from fastapi import HTTPException
from tests.test_payments import keys,ledger,http_app,order,paid,signed_notice
from tests.test_email_identity import configured
from app import models,auth_svc,mail_service as mail,payment_service as payments,payment_config as configs,payment_providers as gateway,alipay_invoicing as invoice,billing_notifications as notices,billing_router
from app.billing_models import SubscriptionInvoice,ProviderMessage,UserNotice,PlatformBusinessConfig
from app.identity_models import MailOutbox
from app.tenant import set_current_tenant

SELLER='913100000000000001';BUYER='913100000000000002';PRODUCT='2026000000000001'

@pytest.fixture()
def ready_invoice(configured,monkeypatch):
    db,t,platform,engine,c,sent=configured
    platform.email='platform@example.test';platform.email_verified_at=mail.now()
    owner=models.User(username='synthetic-owner',password_hash=auth_svc.hash_password('synthetic-owner-password'),email='owner@example.test',email_verified_at=mail.now(),is_active=True,is_super_admin=False)
    db.add(owner);db.flush();db.add(models.TenantMembership(tenant_id=t.id,user_id=owner.id,is_tenant_admin=True,is_active=True))
    db.add(models.CompanyInfo(tenant_id=t.id,name='合成购买企业',tax_number=BUYER));db.commit()
    db.add(PlatformBusinessConfig(key='operator',value={'company_name':'合成软件运营企业','credit_code':SELLER}));db.commit()
    value={**invoice.DEFAULTS,'seller_name':'合成软件运营企业','tax_no':SELLER,'product_id':PRODUCT}
    calls=[]
    def fake(config,material,method,biz):
        calls.append((method,biz))
        if method=='alipay.commerce.ec.invoice.product.query':return dict(code='10000',invoice_product_list=[dict(product_id=PRODUCT,product_type='INVOICE')])
        if method.endswith('company.query'):return dict(code='10000',tax_no=SELLER,company_name=value['seller_name'],invoice_clerk={},company_product_info_list=[dict(product_id=PRODUCT,product_name='通用正向发票',company_product_config=[dict(config_key='DEFAULT_ITEM_CONFIG',config_value='SYNTHETIC_ITEM')])])
        if method.endswith('invoiceapply.create'):return dict(code='10000',invoice_apply_id='2026000000000000000000000001')
        raise AssertionError('Unexpected fake gateway method')
    monkeypatch.setattr(gateway,'alipay_call',fake)
    invoice.save(db,value,0);assert invoice.test(db)['settings']['verification']['ok'];invoice.save(db,{**value,'enabled':True},1)
    o=order((db,t,owner,engine));payments.accept(db,o,paid(o),'query','synthetic-verified-paid')
    buyer=dict(name='合成购买企业',tax_no=BUYER,email=owner.email)
    return db,t,platform,owner,engine,o,buyer,calls


@pytest.mark.parametrize('sub_code,denied',[('isv.insufficient-isv-permissions',True),('unknown',False)])
def test_company_query_denial_disables_invoice_without_echo(ready_invoice,monkeypatch,sub_code,denied):
    db=ready_invoice[0]
    original=gateway.alipay_call
    def probe(config,material,method,biz):
        if method.endswith('product.query'):return original(config,material,method,biz)
        assert method==invoice.PREFIX+'company.query' and biz['update_tax_info'] is False
        return dict(code='40006',sub_code=sub_code,sub_msg='SENSITIVE_TEST_DETAIL')
    monkeypatch.setattr(gateway,'alipay_call',probe)
    settings=invoice.test(db)['settings']
    result=settings['verification']
    assert not result['ok'] and not settings['enabled'] and not result['products']
    assert ('40006 / isv.insufficient-isv-permissions' in result['message']) is denied
    assert 'SENSITIVE_TEST_DETAIL' not in str(settings)


def query_result(row,order):
    return dict(code='10000',outer_apply_id=row.id,invoice_apply_id=row.provider_apply_id,tax_no=SELLER,seller_tax_no=SELLER,product_id=PRODUCT,buyer_name=row.buyer['name'],buyer_tax_no=BUYER,invoice_type='BLUE',invoice_status='INVOICE_SUCCESS',invoice_no='20260000000000000001',invoice_amount='100.00',pdf_file_url='https://files.alipay.net/synthetic.pdf')


def test_invoice_permission_denial_does_not_disable_payment_or_entitlement(ready_invoice,monkeypatch):
    db,t,p,u,e,o,buyer,_=ready_invoice
    client,h,ph=client_for(ready_invoice,monkeypatch)
    before=payments.snapshot(t)
    original=gateway.alipay_call
    def probe(config,material,method,biz):
        if method.endswith('company.query'):
            return dict(code='40006',sub_code='isv.insufficient-isv-permissions')
        if method=='alipay.trade.query':
            return dict(code='40004',sub_code='ACQ.TRADE_NOT_EXIST')
        return original(config,material,method,biz)
    monkeypatch.setattr(gateway,'alipay_call',probe)
    result=client.post('/api/platform/payments/alipay/invoicing/test',headers=ph)
    assert result.status_code==200 and not result.json()['ready']
    assert not result.json()['settings']['enabled']
    assert client.post('/api/platform/payments/alipay/test',headers=ph).json()['ok']
    billing=client.get('/api/billing',headers=h)
    assert billing.status_code==200 and any(c['provider']=='alipay' for c in billing.json()['channels'])
    assert not client.get('/api/billing/aftercare',headers=h).json()['invoice_available']
    request=client.post('/api/billing/orders/'+o.order_no+'/invoice',headers=h,json={**buyer,'confirmed':True})
    assert request.status_code==409 and not list(db.scalars(select(SubscriptionInvoice)))
    assert payments.snapshot(t)==before and db.get(type(o),o.order_no).state=='paid'


def test_invoice_unique_request_and_verified_query(ready_invoice,monkeypatch):
    db,t,platform,owner,engine,o,buyer,calls=ready_invoice
    row=invoice.request(db,o.order_no,t,buyer,True)
    assert row.state=='submitted' and row.provider_apply_id
    assert invoice.request(db,o.order_no,t,buyer,True).id==row.id
    creates=[b for m,b in calls if m.endswith('invoiceapply.create')];assert len(creates)==1
    assert creates[0]['trade_list'][0]['trade_no']==o.provider_trade_no and creates[0]['outer_apply_id']==row.id and creates[0]['leqi_invoice_mode']=='PAYMENT_INVOICE'
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:query_result(row,o))
    invoice.query(db,row.id);assert row.state=='issued' and row.invoice_no and row.file_url.startswith('https://')


def test_invoice_wrong_owner_email_and_refund_guard(ready_invoice):
    db,t,platform,owner,engine,o,buyer,_=ready_invoice
    for value in ({**buyer,'tax_no':SELLER},{**buyer,'email':'unverified@example.test'}):
        with pytest.raises(HTTPException):invoice.request(db,o.order_no,t,value,True)
    from app.billing_aftercare import request_refund
    request_refund(db,o.order_no,t,owner,'合成测试取消订阅申请','refund-before-invoice')
    with pytest.raises(HTTPException):invoice.request(db,o.order_no,t,buyer,True)


def test_invoice_unknown_not_recreated_and_query_mismatch_preserves_state(ready_invoice,monkeypatch):
    db,t,platform,owner,engine,o,buyer,calls=ready_invoice
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:(_ for _ in ()).throw(gateway.PaymentError('合成网络未完成')))
    row=invoice.request(db,o.order_no,t,buyer,True);assert row.state=='unknown'
    assert invoice.submit(db,row.id).state=='unknown'
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:{**query_result(row,o),'buyer_tax_no':SELLER})
    invoice.query(db,row.id);assert row.state=='unknown' and not row.invoice_no and '不一致' in row.result


def test_invoice_policy_material_change_requires_retest(ready_invoice):
    db,t,platform,owner,engine,o,buyer,_=ready_invoice
    assert invoice.ready(db)
    configs.save(db,'alipay',{'enabled':False})
    assert not invoice.ready(db)
    with pytest.raises(HTTPException):invoice.request(db,o.order_no,t,buyer,True)


def client_for(ready,monkeypatch):
    db,t,p,u,e,*_=ready
    client=http_app((db,t,p,e),monkeypatch)
    client.app.include_router(billing_router.router);client.app.include_router(notices.router)
    return client,{'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)},{'Authorization':'Bearer '+auth_svc.make_token(p.id,None)}


def test_from_notify_signature_replay_and_no_unknown_tenant_mail(ready_invoice,keys,monkeypatch):
    db,t,platform,owner,engine,o,buyer,_=ready_invoice;client,headers,super_headers=client_for(ready_invoice,monkeypatch)
    data=signed_notice(keys,dict(app_id=configs.get_current(db,'alipay').app_id,notify_id='SYNTHETIC-NOTIFY-1',msg_method='alipay.trade.subscription.refund.notify',biz_content=json.dumps(dict(out_trade_no=o.order_no,trade_no=o.provider_trade_no))))
    raw=urlencode(data)
    assert client.post('/api/payments/alipay/messages',content=raw).text=='success'
    assert client.post('/api/payments/alipay/messages',content=raw).text=='success'
    assert db.scalar(select(ProviderMessage.id)) and len(list(db.scalars(select(ProviderMessage))))==1
    assert client.post('/api/payments/alipay/messages',content=raw+'x').status_code==400
    row=db.scalar(select(ProviderMessage));notices.route(db,row);db.commit()
    assert row.state=='routed' and row.tenant_id==t.id
    assert client.get('/api/notifications',headers=headers).json()['unread']>=1
    assert client.get('/api/notifications',headers=super_headers).status_code==200
    tenant_notice=db.scalar(select(UserNotice).where(UserNotice.tenant_id==t.id))
    assert client.post('/api/notifications/'+tenant_notice.id+'/read',headers=super_headers).status_code==404
    assert client.post('/api/notifications/'+tenant_notice.id+'/read',headers=headers).status_code==200
    assert o.state=='paid' and o.fulfillment=='applied'  # 退款消息不等同平台实际退款或撤销服务。
    before=len(list(db.scalars(select(MailOutbox))))
    notices.route(db,row);db.commit();assert len(list(db.scalars(select(MailOutbox))))==before


def test_unmatched_and_irrelevant_from_messages_do_not_reach_tenant(ready_invoice):
    db,t,platform,owner,engine,o,buyer,_=ready_invoice
    before=len(list(db.scalars(select(UserNotice).where(UserNotice.tenant_id==t.id))))
    from app import payment_crypto as crypto
    row=ProviderMessage(app_id=configs.get_current(db,'alipay').app_id,notify_id='unmatched',method='alipay.trade.saas.order.changed',digest='a'*64,encrypted_payload=crypto.seal(dict(out_trade_no='OTHER',trade_no='OTHER')))
    db.add(row);db.commit();notices.route(db,row);db.commit()
    assert row.state=='needs_review' and row.tenant_id is None
    assert len(list(db.scalars(select(UserNotice).where(UserNotice.tenant_id==t.id))))==before
    row2=ProviderMessage(app_id=row.app_id,notify_id='marketing',method='alipay.marketing.unused.notify',digest='b'*64,encrypted_payload=crypto.seal({}));db.add(row2);db.commit()
    notices.route(db,row2);db.commit();assert row2.state=='ignored'


def test_smtp_rechecks_platform_recipient_after_demotion(ready_invoice,monkeypatch):
    db,t,platform,owner,engine,o,buyer,_=ready_invoice
    notices.emit(db,'synthetic-platform-test','合成平台通知','不含敏感业务字段');db.commit()
    pending=list(db.scalars(select(MailOutbox).where(MailOutbox.event_type=='platform_event')));assert pending
    platform.is_super_admin=False;db.commit()
    from sqlalchemy.orm import sessionmaker
    from app import mail_worker
    monkeypatch.setattr(mail_worker,'SessionLocal',sessionmaker(bind=engine,expire_on_commit=False))
    monkeypatch.setattr(mail_worker,'reminders',lambda db:None)
    mail_worker.tick();db.expire_all()
    assert all(db.get(MailOutbox,r.id).state=='canceled' for r in pending)


def test_aftercare_http_tenant_admin_and_platform_settings(ready_invoice,monkeypatch):
    db,t,p,u,e,o,buyer,_=ready_invoice;client,h,ph=client_for(ready_invoice,monkeypatch)
    assert client.get('/api/billing/aftercare',headers=h).json()['invoice_available']
    assert client.get('/api/platform/payments/alipay/invoicing',headers=h).status_code==403
    result=client.post('/api/billing/orders/'+o.order_no+'/invoice',headers=h,json={**buyer,'confirmed':True})
    assert result.status_code==201,result.text
    assert client.get('/api/billing/aftercare',headers=ph).status_code==403
    assert client.get('/api/platform/payments/messages',headers=ph).status_code==200


def test_platform_v42_backup_and_tenant_export_isolation(ready_invoice,monkeypatch):
    from app.routers import data_io
    from app import payment_crypto as crypto
    db,t,p,u,e,o,buyer,_=ready_invoice
    row=invoice.request(db,o.order_no,t,buyer,True)
    message=ProviderMessage(app_id=configs.get_current(db,'alipay').app_id,notify_id='restore-pending',method='alipay.trade.saas.order.changed',digest='c'*64,encrypted_payload=crypto.seal({}))
    db.add(message);db.commit();set_current_tenant(None)
    row_id,message_id,tid=row.id,message.id,t.id
    raw=data_io.build_backup_zip(db)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        payload=json.loads(z.read('data.json'));assert payload['version']==43
        assert payload['platform_payments']['invoices'][0]['id']==row.id and payload['platform_payments']['notices']
        assert payload['platform_payments']['notices'][0]['username']
        from app.config import settings
        with monkeypatch.context() as m:
            m.setattr(settings,'deploy_mode','private')
            data_io._restore(db,z,payload)
    db.expire_all()
    assert not invoice.ready(db) and db.get(SubscriptionInvoice,row_id).state=='submitted'
    assert db.get(ProviderMessage,message_id).state=='needs_review'
    assert all(db.get(models.User,r.user_id) for r in db.scalars(select(UserNotice)))
    set_current_tenant(tid)
    raw=data_io.build_backup_zip(db)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        private=json.loads(z.read('data.json'));assert not private.get('platform_payments')
    set_current_tenant(None)


def test_issued_invoice_not_downgraded_by_late_create_or_query(ready_invoice,monkeypatch):
    from sqlalchemy import update
    from sqlalchemy.orm import Session
    db,t,platform,owner,engine,o,buyer,_=ready_invoice
    row=invoice.request(db,o.order_no,t,buyer,True)
    row.state='requested';row.provider_apply_id='';db.commit()
    def late_create(*args):
        with Session(engine) as other:
            other.execute(update(SubscriptionInvoice).where(SubscriptionInvoice.id==row.id).values(state='issued',provider_apply_id='2026000000000000000000000001',invoice_no='SYNTHETIC_FINAL',file_url='https://files.alipay.net/synthetic.pdf',result='合成通知已核验正式发票'))
            other.commit()
        return dict(code='10000',invoice_apply_id='2026000000000000000000000001')
    monkeypatch.setattr(gateway,'alipay_call',late_create)
    invoice.submit(db,row.id);db.refresh(row)
    assert row.state=='issued' and row.invoice_no=='SYNTHETIC_FINAL'
    result=query_result(row,o);result['invoice_status']='INVOICE_SUBMIT'
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:result)
    invoice.query(db,row.id);db.refresh(row)
    assert row.state=='issued' and row.invoice_no=='SYNTHETIC_FINAL' and '较早办理状态' in row.result


def test_issuer_is_operator_and_change_invalidates_verification(ready_invoice):
    db,t,platform,owner,engine,o,buyer,calls=ready_invoice
    assert invoice.ready(db)
    operator=db.get(PlatformBusinessConfig,'operator');operator.value={**operator.value,'company_name':'另一合成运营企业'};db.commit()
    assert invoice.settings(db)['seller_name']=='另一合成运营企业' and not invoice.ready(db)
    assert not invoice.public(db)['verification_current']
    # 旧客户端手填主体也不能覆盖运营方来源。
    value={**invoice.DEFAULTS,'seller_name':'不可写回旧主体','tax_no':BUYER,'product_id':PRODUCT}
    assert invoice.save(db,value,2)['settings']['tax_no']==SELLER
    assert invoice.settings(db)['seller_name']=='另一合成运营企业'


def test_discovery_requires_published_and_activated_product(ready_invoice,monkeypatch):
    db,t,platform,owner,engine,o,buyer,calls=ready_invoice
    invoice.save(db,{**invoice.DEFAULTS,'product_id':''},2)
    seen=[]
    def fake(c,m,method,biz):
        seen.append((method,biz))
        if method=='alipay.commerce.ec.invoice.product.query':
            return dict(code='10000',invoice_product_list=[dict(product_id=PRODUCT,product_type='INVOICE',product_name='合成正向')])
        return dict(code='10000',tax_no=SELLER,company_name='合成软件运营企业',company_product_info_list=[dict(product_id=PRODUCT,product_name='合成已开通',company_product_config=[dict(config_key='DEFAULT_ITEM_CONFIG',config_value='ITEM')])])
    monkeypatch.setattr(gateway,'alipay_call',fake)
    result=invoice.test(db)
    assert result['settings']['product_id']==PRODUCT and result['settings']['verification']['ok']
    assert seen[0][1]=={'product_type':'INVOICE'} and len(seen)==2
    assert result['identity_source']=='platform_operator'


def test_discovery_does_not_select_catalog_only_product(ready_invoice,monkeypatch):
    db,*_=ready_invoice;invoice.save(db,{**invoice.DEFAULTS,'product_id':''},2)
    def fake(c,m,method,biz):
        if method.endswith('product.query'):return dict(code='10000',invoice_product_list=[dict(product_id=PRODUCT,product_type='INVOICE')])
        return dict(code='10000',tax_no=SELLER,company_name='合成软件运营企业',company_product_info_list=[])
    monkeypatch.setattr(gateway,'alipay_call',fake)
    result=invoice.test(db)
    assert not result['ready'] and not result['settings']['product_id'] and '尚未查到' in result['settings']['verification']['message']


def test_discovery_gateway_failure_is_saved_not_success(ready_invoice,monkeypatch):
    db,*_=ready_invoice
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:(_ for _ in ()).throw(gateway.PaymentError('合成连接未完成')))
    result=invoice.test(db)
    assert not result['ready'] and result['settings']['verification']['message']=='合成连接未完成' and not result['settings']['enabled']


def test_slow_verification_cannot_overwrite_new_settings(ready_invoice,monkeypatch):
    db,*_=ready_invoice
    def fake(*args):
        row=db.get(PlatformBusinessConfig,'invoice_alipay');row.value={**row.value,'auto_submit':False};row.revision+=1;db.commit()
        return dict(code='10000',tax_no=SELLER,company_name='合成软件运营企业',company_product_info_list=[])
    monkeypatch.setattr(gateway,'alipay_call',fake)
    with pytest.raises(HTTPException) as exc:invoice.test(db)
    assert exc.value.status_code==409 and not invoice.settings(db)['auto_submit']


def test_first_verification_without_prior_invoice_row(ready_invoice,monkeypatch):
    db,*_=ready_invoice
    db.delete(db.get(PlatformBusinessConfig,'invoice_alipay'));db.commit()
    def fake(c,m,method,biz):
        if method.endswith('product.query'):return dict(code='10000',invoice_product_list=[dict(product_id=PRODUCT,product_type='INVOICE')])
        return dict(code='10000',tax_no=SELLER,company_name='合成软件运营企业',company_product_info_list=[dict(product_id=PRODUCT,company_product_config=[dict(config_key='DEFAULT_ITEM_CONFIG',config_value='ITEM')])])
    monkeypatch.setattr(gateway,'alipay_call',fake)
    result=invoice.test(db)
    assert result['revision']==1 and result['settings']['verification']['ok'] and not result['ready']
    with pytest.raises(HTTPException) as exc:invoice.save(db,{**invoice.DEFAULTS,'product_id':configs.get_current(db,'alipay').app_id},1)
    assert exc.value.status_code==422


def test_http_gateway_failures_return_persisted_diagnostics_not_502(ready_invoice,monkeypatch):
    db,*_=ready_invoice;client,h,ph=client_for(ready_invoice,monkeypatch)
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:(_ for _ in ()).throw(gateway.PaymentError('合成网关超时')))
    for path in ['/api/platform/payments/alipay/test','/api/platform/payments/alipay/invoicing/test']:
        response=client.post(path,headers=ph)
        assert response.status_code==200,response.text
        body=response.json();check=body.get('settings',{}).get('verification',body)
        assert not check['ok'] and check['diagnostic_id'] and check['elapsed_ms']>=0 and '合成网关超时' in check['message']
    providers=client.get('/api/platform/payments',headers=ph).json()
    assert 'stripe' in [p['provider'] for p in providers] and 'bank' not in [p['provider'] for p in providers]
    assert client.post('/api/platform/payments/alipay/invoicing/test',headers=h).status_code==403


def test_platform_transport_health_and_invoice_order_content(ready_invoice,monkeypatch):
    db,t,p,u,e,o,buyer,_=ready_invoice
    client,h,ph=client_for(ready_invoice,monkeypatch)
    row=invoice.request(db,o.order_no,t,buyer,True)
    result=client.get('/api/platform/billing/aftercare',headers=ph)
    assert result.status_code==200
    out=next(x for x in result.json()['invoices'] if x['id']==row.id)
    assert out['issuer']['seller_name']=='合成软件运营企业' and out['buyer']['name']==buyer['name']
    assert 'private_key' not in str(out) and out['order_no']==o.order_no
    result=client.get('/api/platform/payments/messages',headers=ph)
    assert result.status_code==200 and result.json()['transport']=='HTTP'
    assert len(result.json()['transports'])==4 and 'mail' in result.json()['health']
    assert client.get('/api/platform/payments/messages',headers=h).status_code==403
