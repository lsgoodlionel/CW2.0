"""合成证书与模拟官方网关；不使用真实凭据、不发起真实支付。"""
import base64
import json
import time
import os
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from urllib.parse import urlencode,parse_qs,urlsplit
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session,sessionmaker
from sqlalchemy.pool import StaticPool
from cryptography import x509
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from app import models,auth_svc,payment_crypto as crypto,payment_config as cfg,payment_providers as gateway,payment_service as svc
from app.database import Base,get_db
from app.config import settings
from app.payment_models import PaymentOrder,PaymentConfig,PaymentEvent,SubscriptionGrant
from app.payment_router import router
from app.tenant import set_current_tenant,install_tenant_isolation

APP='2021000000000001';PID='2088000000000001';WXAPP='wxsynthetic000001';MCH='1234567890'
def pem(key):return key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()).decode()
def cert(key,cn,issuer_key=None,issuer=None,ca=False,expired=False):
    name=x509.Name([x509.NameAttribute(NameOID.COUNTRY_NAME,'CN'),x509.NameAttribute(NameOID.ORGANIZATION_NAME,'Synthetic test CA'),x509.NameAttribute(NameOID.COMMON_NAME,cn)])
    stamp=datetime.now(timezone.utc)
    c=x509.CertificateBuilder().subject_name(name).issuer_name(issuer or name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(stamp-timedelta(days=20)).not_valid_after(stamp+timedelta(days=-1 if expired else 30)).add_extension(x509.BasicConstraints(ca=ca,path_length=None),critical=True).sign(issuer_key or key,hashes.SHA256())
    return c,c.public_bytes(serialization.Encoding.PEM).decode()

@pytest.fixture(scope='module')
def keys():
    root_key=rsa.generate_private_key(public_exponent=65537,key_size=2048);root,root_pem=cert(root_key,'test root',ca=True)
    app=rsa.generate_private_key(public_exponent=65537,key_size=2048);_,appcert=cert(app,APP,root_key,root.subject)
    provider=rsa.generate_private_key(public_exponent=65537,key_size=2048);_,providercert=cert(provider,'openapi.alipay.com',root_key,root.subject)
    _,wxcert=cert(app,MCH,root_key,root.subject)
    return dict(app=app,provider=provider,root_key=root_key,root=root,material=dict(private_key=pem(app),aes_key=base64.b64encode(b'0123456789abcdef').decode(),app_cert=appcert,alipay_cert=providercert,root_cert=root_pem),wxmaterial=dict(private_key=pem(app),merchant_cert=wxcert,wechat_public_key=provider.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode(),wechat_public_key_id='PUB_KEY_ID_SYNTHETIC',api_v3_key='01234567890123456789012345678901'))

@pytest.fixture()
def ledger(keys,monkeypatch):
    monkeypatch.setattr(settings,'auth_secret','synthetic-payment-secret-at-least-32-bytes')
    monkeypatch.setattr(settings,'deploy_mode','saas')
    install_tenant_isolation();set_current_tenant(None)
    url=os.environ.get('CW_PAYMENT_TEST_DATABASE_URL','sqlite://')
    schema=None
    if url!='sqlite://':
        from sqlalchemy import text
        from sqlalchemy.engine import make_url
        import uuid
        parsed=make_url(url)
        assert parsed.host in {'127.0.0.1','localhost'} and parsed.database=='cw_payment_test','Only a dedicated local payment test database is allowed'
        schema='payment_test_'+uuid.uuid4().hex
        setup=create_engine(url)
        with setup.begin() as c:c.execute(text('CREATE SCHEMA '+schema))
        setup.dispose()
        engine=create_engine(url,connect_args={'options':'-csearch_path='+schema+' -cstatement_timeout=30000 -clock_timeout=10000'})
    else:engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        tenant=models.Tenant(name='合成企业',code='synthetic',plan='trial',status='trial',expires_at='')
        user=models.User(username='synthetic-admin',password_hash=auth_svc.hash_password('synthetic-test-password'),is_super_admin=True,is_active=True)
        db.add_all([tenant,user,models.PlatformPlan(code='standard',name='合成标准套餐',price=100,max_users=5,billing_cycle='month',is_active=True)]);db.commit()
        for name,appid,merchant,material in [('alipay',APP,PID,keys['material']),('wechat',WXAPP,MCH,keys['wxmaterial'])]:
            cfg.save(db,name,dict(app_id=appid,merchant_id=merchant,public_origin='https://billing.example.test',enabled=False),material)
            c=cfg.get_current(db,name);c.connection_test={'ok':True,'message':'synthetic fixture only'};db.commit()
            cfg.save(db,name,dict(enabled=True))
        yield db,tenant,user,engine
    set_current_tenant(None)
    if schema:
        from sqlalchemy import text
        with engine.begin() as c:c.execute(text('DROP SCHEMA '+schema+' CASCADE'))
    engine.dispose()

def published_terms(db,actor):
    from app import platform_agreements as legal
    from app.billing_models import PlatformBusinessConfig
    if not db.get(PlatformBusinessConfig,'operator'):
        db.add(PlatformBusinessConfig(key='operator',value=dict(company_name='合成协议运营方',contact_email='operator@example.test')));db.commit()
    for kind,(title,content) in legal.TEMPLATES.items():
        if kind=='renewal':continue
        if not legal.row_for(db,kind):legal.save(kind,legal.PublishIn(expected_revision=0,title=title,content=content,publish=True,confirmed_review=True),db,actor)
    return {d['kind']:d['current']['digest'] for d in legal.public(db) if d['kind']!='renewal'}

def order(ledger,provider='alipay',key='synthetic-order-key'):
    db,t,u,_=ledger
    return svc.create_order(db,t,u,provider,'standard',key,False)

def paid(o,provider='alipay'):
    stamp=svc.now()
    if provider=='alipay':return dict(out_trade_no=o.order_no,trade_no='SYNTHETIC'+o.order_no,app_id=APP,seller_id=PID,trade_status='TRADE_SUCCESS',total_amount='100.00',gmt_payment=(stamp+timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S'))
    return dict(out_trade_no=o.order_no,transaction_id='WX'+o.order_no,appid=WXAPP,mchid=MCH,trade_state='SUCCESS',amount=dict(total=10000,currency='CNY'),success_time=stamp.replace(tzinfo=timezone.utc).isoformat())

def signed_notice(keys,data):
    data={**data,'sign_type':'RSA2'}
    content='&'.join(k+'='+v for k,v in sorted(data.items()) if k!='sign_type')
    return {**data,'sign':crypto.sign(pem(keys['provider']),content)}

def test_certificate_aes_private_storage_and_pairing(ledger,keys):
    db,_,_,_=ledger;c=cfg.get_current(db,'alipay');output=cfg.public(c)
    assert output['validation']['ready'] and all(c['ok'] for c in output['validation']['checks'] if c['required'])
    assert 'PRIVATE KEY' not in c.encrypted_material and keys['material']['aes_key'] not in json.dumps(output)
    assert 'private_key' not in output and output['material_status']['private_key']
    value='{"subject":"中文套餐", "amount":"100.00"}'
    assert crypto.decrypt_aes(crypto.encrypt_aes(value,keys['material']['aes_key']),keys['material']['aes_key'])==value
    assert crypto.aes_key('AES: '+keys['material']['aes_key'])==crypto.aes_key(keys['material']['aes_key'])
    # 实际应用证书CN可登记商户PID，不能错误要求等于AppID；网关测试另行确认登记关系。
    _,pidcert=cert(keys['app'],PID,keys['root_key'],keys['root'].subject)
    pid_result=cfg.validate(c,{**keys['material'],'app_cert':pidcert})
    assert pid_result['ready'] and pid_result['merchant_candidate']==PID
    assert not cfg.validate(c,{**keys['material'],'aes_key':'bad'})['ready']
    assert not cfg.validate(c,{**keys['material'],'private_key':pem(keys['provider'])})['ready']
    c.app_id='2021000000000099';assert not cfg.validate(c,keys['material'])['ready']

def test_price_snapshot_order_retry_and_disabled_channels(ledger):
    db,t,u,_=ledger;o=order(ledger)
    assert o.amount_fen==10000 and o.plan_snapshot['max_users']==5
    db.get(models.PlatformPlan,'standard').price=999;db.commit()
    assert svc.create_order(db,t,u,'alipay','standard','synthetic-order-key',False).order_no==o.order_no
    with pytest.raises(HTTPException):svc.create_order(db,t,u,'alipay','standard','another-key',False)
    cfg.get_current(db,'alipay').enabled=False;db.commit()
    with pytest.raises(HTTPException):svc.checkout(db,o)

def test_checkout_uses_signed_ciphertext_fixed_gateway_no_grant(ledger,keys):
    db,_,_,_=ledger;o=order(ledger);r=svc.checkout(db,o)
    params={k:v[0] for k,v in parse_qs(urlsplit(r['url']).query).items()};sig=params.pop('sign')
    assert r['kind']=='redirect' and urlsplit(r['url']).hostname=='openapi.alipay.com'
    assert crypto.verify(keys['app'].public_key(),sig,'&'.join(k+'='+params[k] for k in sorted(params)))
    biz=json.loads(crypto.decrypt_aes(params['biz_content'],keys['material']['aes_key']))
    assert biz['out_trade_no']==o.order_no and biz['total_amount']=='100.00' and 'subject' in biz
    assert db.query(SubscriptionGrant).count()==0

@pytest.mark.parametrize('encrypted',[False,True])
def test_response_verifies_exact_raw_json_before_decryption(ledger,keys,encrypted):
    db,_,_,_=ledger;c=cfg.get_current(db,'alipay');m=keys['material']
    content='{ "code": "10000", "message": "中文" }'
    if encrypted:content=json.dumps(crypto.encrypt_aes(content,m['aes_key']))
    raw='{"alipay_trade_query_response":'+content+',"sign":'+json.dumps(crypto.sign(pem(keys['provider']),content))+'}'
    assert gateway.alipay_response(c,m,'alipay.trade.query',raw)['code']=='10000'
    with pytest.raises(gateway.PaymentError):gateway.alipay_response(c,m,'alipay.trade.query',raw.replace('10000','10001') if not encrypted else raw.replace('response":','response":{} ,"fake":',1))

@pytest.mark.parametrize('provider',['alipay','wechat'])
def test_payment_updates_once_duplicates_and_query_do_not_extend_twice(ledger,provider):
    db,t,_,_=ledger;o=order(ledger,provider)
    result=svc.accept(db,o,paid(o,provider),'notify','notice1')
    assert result.state=='paid' and result.fulfillment=='applied' and t.plan=='standard' and t.max_users==5
    expiry=t.expires_at
    svc.accept(db,o,paid(o,provider),'query','notice2')
    svc.accept(db,o,paid(o,provider),'notify','notice1')
    assert t.expires_at==expiry and db.query(SubscriptionGrant).count()==1 and db.query(PaymentEvent).count()==2

@pytest.mark.parametrize('changed',['amount','merchant','app','order','missing_date'])
def test_wrong_business_identity_or_amount_never_grants(ledger,changed):
    db,_,_,_=ledger;o=order(ledger);data=paid(o)
    if changed=='amount':data['total_amount']='0.01'
    elif changed=='merchant':data['seller_id']='2088000000000099'
    elif changed=='app':data['app_id']='2021000000000099'
    elif changed=='order':data['out_trade_no']='CWanother'
    else:data.pop('gmt_payment')
    if changed=='missing_date':
        assert svc.accept(db,o,data,'notify','notice').fulfillment=='needs_review'
    else:
        with pytest.raises(gateway.PaymentError):svc.accept(db,o,data,'notify','notice')
    assert db.query(SubscriptionGrant).count()==0

def test_suspended_or_changed_tenant_and_sandbox_do_not_overwrite(ledger):
    db,t,_,_=ledger;o=order(ledger)
    t.status='suspended';db.commit()
    assert svc.accept(db,o,paid(o),'notify','n1').fulfillment=='needs_review'
    assert t.status=='suspended' and db.query(SubscriptionGrant).count()==0

def test_sandbox_payment_is_not_production_subscription(ledger):
    db,t,u,_=ledger;c=cfg.get_current(db,'alipay');c.environment='sandbox';db.commit()
    o=order(ledger);result=svc.accept(db,o,paid(o),'notify','n1')
    assert result.fulfillment=='sandbox_verified' and t.plan=='trial' and db.query(SubscriptionGrant).count()==0

def test_replace_unlimited_requires_confirmation_and_renewal_preserves_time(ledger):
    db,t,u,_=ledger;t.plan='standard';t.status='active';db.commit()
    assert svc.quote(db,t,'standard')['requires_replace_confirmation']
    with pytest.raises(HTTPException):order(ledger)
    o=svc.create_order(db,t,u,'alipay','standard','replace-001',True)
    svc.accept(db,o,paid(o),'notify','n1');first=t.expires_at
    o2=svc.create_order(db,t,u,'alipay','standard','renew-002',False)
    svc.accept(db,o2,paid(o2),'notify','n2')
    assert t.expires_at>first and db.query(SubscriptionGrant).count()==2

def test_wechat_raw_signature_gcm_and_unknown_serial(ledger,keys):
    db,_,_,_=ledger;o=order(ledger,'wechat');c=cfg.get_current(db,'wechat');m=keys['wxmaterial']
    nonce='123456789012';aad='transaction'
    encrypted=AESGCM(m['api_v3_key'].encode()).encrypt(nonce.encode(),json.dumps(paid(o,'wechat')).encode(),aad.encode())
    raw=json.dumps(dict(event_type='TRANSACTION.SUCCESS',resource=dict(algorithm='AEAD_AES_256_GCM',ciphertext=base64.b64encode(encrypted).decode(),nonce=nonce,associated_data=aad)))
    ts=str(int(time.time()));headers={'Wechatpay-Timestamp':ts,'Wechatpay-Nonce':'nonce','Wechatpay-Serial':'PUB_KEY_ID_SYNTHETIC','Wechatpay-Signature':crypto.sign(pem(keys['provider']),ts+'\nnonce\n'+raw+'\n')}
    assert gateway.wechat_notify(c,m,raw,headers)['out_trade_no']==o.order_no
    for edited in ({**headers,'Wechatpay-Serial':'PUB_KEY_ID_OTHER'},{**headers,'Wechatpay-Timestamp':'1'}):
        with pytest.raises(gateway.PaymentError):gateway.wechat_notify(c,m,raw,edited)
    with pytest.raises(gateway.PaymentError):gateway.wechat_notify(c,m,raw+' ',headers)


def http_app(ledger,monkeypatch):
    from app.auth_mw import AuthMiddleware
    from app import auth_mw
    from app.routers.auth import router as auth_router
    db,_,_,engine=ledger
    sessions=sessionmaker(bind=engine,autoflush=False,expire_on_commit=False)
    monkeypatch.setattr(auth_mw,'SessionLocal',sessions)
    app=FastAPI();app.include_router(router);app.include_router(auth_router)
    def request_session():
        with sessions() as session:yield session
    app.dependency_overrides[get_db]=request_session
    @app.get('/api/vouchers')
    def guarded_business():return []
    app.add_middleware(AuthMiddleware)
    return TestClient(app)

def test_real_http_callback_idempotency_and_cross_tenant_permissions(ledger,keys,monkeypatch):
    db,t,u,_=ledger
    u.is_super_admin=False;db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True));db.commit()
    client=http_app(ledger,monkeypatch)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    assert client.get('/api/platform/payments').status_code==401
    quote=client.post('/api/billing/quote',headers=headers,json={'plan_code':'standard'}).json()
    result=client.post('/api/billing/orders',headers=headers,json=dict(provider='alipay',plan_code='standard',idempotency_key='http-synthetic',quote_token=quote['quote_token'],agreements=published_terms(db,u)))
    assert result.status_code==201,result.text
    o=db.get(PaymentOrder,result.json()['order_no']);data=signed_notice(keys,paid(o))
    assert client.post('/api/payments/alipay/notify',content=urlencode(data)).text=='success'
    db.expire_all();expiry=db.get(models.Tenant,t.id).expires_at
    assert client.post('/api/payments/alipay/notify',content=urlencode(data)).text=='success'
    db.expire_all();assert db.get(models.Tenant,t.id).expires_at==expiry and db.query(SubscriptionGrant).count()==1
    bad={**data,'total_amount':'0.01'}
    assert client.post('/api/payments/alipay/notify',content=urlencode(bad)).status_code==400
    assert client.post('/api/payments/alipay/notify',content=urlencode(data)+'&total_amount=100.00').status_code==400
    other=models.Tenant(name='合成另一企业',code='other',plan='trial',status='trial');db.add(other);db.flush();db.add(models.TenantMembership(user_id=u.id,tenant_id=other.id,is_tenant_admin=True));db.commit()
    foreign={'Authorization':'Bearer '+auth_svc.make_token(u.id,other.id)}
    assert client.get('/api/billing/orders/'+o.order_no,headers=foreign).status_code==404
    assert client.post('/api/billing/orders',headers=headers,json=dict(provider='alipay',plan_code='standard',idempotency_key='tamper-001',amount_fen=1)).status_code==422

def test_http_expired_admin_only_gets_renewal_not_business_or_platform(ledger,monkeypatch):
    db,t,_,_=ledger
    user=models.User(username='tenant-admin',password_hash=auth_svc.hash_password('synthetic-test-password'),is_active=True,is_super_admin=False)
    db.add(user);db.flush();db.add(models.TenantMembership(tenant_id=t.id,user_id=user.id,is_tenant_admin=True))
    t.status='expired';t.expires_at='2020-01-01';db.commit()
    client=http_app(ledger,monkeypatch)
    logged=client.post('/api/auth/login',json=dict(username='tenant-admin',password='synthetic-test-password'))
    assert logged.status_code==200,logged.text
    assert logged.json()['user']['billing_only']
    headers={'Authorization':'Bearer '+logged.json()['token']}
    assert client.get('/api/billing',headers=headers).status_code==200
    assert client.get('/api/vouchers',headers=headers).status_code==403
    assert client.get('/api/platform/payments',headers=headers).status_code==403
    t.is_active=False;db.commit()
    assert client.post('/api/auth/login',json=dict(username='tenant-admin',password='synthetic-test-password')).status_code==403

def test_http_sensitive_config_errors_do_not_echo_private_material(ledger,monkeypatch):
    db,t,u,_=ledger;client=http_app(ledger,monkeypatch)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    secret='synthetic-private-do-not-echo'
    result=client.put('/api/platform/payments/alipay',headers=headers,json=dict(private_key=secret,enabled=True))
    assert result.status_code==422 and secret not in result.text
    result=client.post('/api/platform/payments/alipay/materials/private_key',headers=headers,files={'file':('private.pem',b'X'*64001,'text/plain')})
    assert result.status_code==413

def test_platform_backup_keeps_grants_and_tenant_restore_cannot_edit_billing(ledger,keys):
    from app import payment_backup
    db,t,u,_=ledger;o=order(ledger);svc.accept(db,o,paid(o),'notify','n1')
    old=t.expires_at;data=payment_backup.export(db)
    assert 'PRIVATE KEY' not in json.dumps(data) and data['orders'][0]['creator_username']==u.username
    with pytest.raises(ValueError):payment_backup.prepare_restore(db,{},None)
    with pytest.raises(ValueError):payment_backup.prepare_restore(db,{'platform_payments':data},t.id)
    prepared=payment_backup.prepare_restore(db,{'platform_payments':data},None)
    payment_backup.restore(db,prepared);db.commit()
    restored=db.get(PaymentOrder,o.order_no)
    svc.accept(db,restored,paid(restored),'notify','n1')
    assert t.expires_at==old and db.query(SubscriptionGrant).count()==1

def test_enabled_requires_gateway_validation_and_changes_invalidate_it(ledger,keys):
    db,_,_,_=ledger
    with pytest.raises(ValueError):cfg.save(db,'alipay',dict(app_id='2021000000000099',enabled=True))
    cfg.save(db,'alipay',dict(public_origin='https://changed.example.test',enabled=False))
    assert not cfg.get_current(db,'alipay').connection_test
    with pytest.raises(ValueError):cfg.save(db,'alipay',dict(enabled=True))

def test_postgres_parallel_callback_and_query_grant_once(ledger):
    from concurrent.futures import ThreadPoolExecutor
    db,_,_,engine=ledger
    if engine.dialect.name!='postgresql':pytest.skip('PostgreSQL parallel transaction test')
    original=order(ledger);data=paid(original);number=original.order_no
    def run(source):
        with Session(engine) as worker:
            item=worker.get(PaymentOrder,number)
            svc.accept(worker,item,data,source,source)
    with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(run,['notify','query']))
    db.expire_all()
    assert db.query(SubscriptionGrant).count()==1 and db.get(PaymentOrder,number).fulfillment=='applied'

def test_http_material_upload_revision_and_manual_resolution(ledger,keys,monkeypatch):
    db,t,u,_=ledger;client=http_app(ledger,monkeypatch);headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    c=cfg.get_current(db,'alipay');old=c.id
    response=client.post('/api/platform/payments/alipay/materials/app_cert',headers=headers,data={'expected_config_id':old},files={'file':('synthetic.crt',keys['material']['app_cert'].encode(),'text/plain')})
    assert response.status_code==200,response.text
    assert not response.json()['enabled'] and response.json()['material_status']['app_cert']
    assert client.put('/api/platform/payments/alipay',headers=headers,json=dict(expected_config_id=old,enabled=False)).status_code==409
    # 恢复合成通道；随后只记录人工处理，不实际改订阅、不标记未收款订单。
    cfg.get_current(db,'alipay').enabled=True;db.commit()
    o=order(ledger);t.status='suspended';db.commit();svc.accept(db,o,paid(o),'notify','n1')
    result=client.post('/api/platform/payments/orders/'+o.order_no+'/resolve',headers=headers,json=dict(reason='合成案例：已线下核对，保持暂停，后续人工处理服务',expected_subscription=svc.snapshot(t)))
    assert result.status_code==200 and result.json()['fulfillment']=='manual_resolved'
    db.expire_all();assert db.get(models.Tenant,t.id).status=='suspended'
    svc.accept(db,db.get(PaymentOrder,o.order_no),paid(o),'notify','n2')
    assert db.get(PaymentOrder,o.order_no).fulfillment=='manual_resolved' and db.query(SubscriptionGrant).count()==1

def test_quote_change_is_not_silently_charged(ledger):
    db,t,u,_=ledger;q=svc.quote(db,t,'standard')
    db.get(models.PlatformPlan,'standard').price=200;db.commit()
    with pytest.raises(HTTPException):svc.create_order(db,t,u,'alipay','standard','stale-quote',False,q['quote_token'])
    assert db.query(PaymentOrder).count()==0

def test_preloaded_tenant_cannot_overwrite_concurrently_changed_subscription(ledger):
    db,t,_,engine=ledger
    first=order(ledger,key='first-late-payment')
    first.expires_at=svc.now()-timedelta(seconds=1);db.commit()
    second=order(ledger,key='second-pending-payment')
    with Session(engine) as other:
        stale_tenant=other.get(models.Tenant,t.id)
        pending=other.get(PaymentOrder,second.order_no)
        assert stale_tenant.plan=='trial'
        svc.accept(db,first,paid(first),'notify','first-confirmation')
        expected=svc.snapshot(t)
        result=svc.accept(other,pending,paid(second),'notify','second-confirmation')
        assert result.fulfillment=='needs_review'
        assert svc.snapshot(other.get(models.Tenant,t.id))==expected
    assert db.query(SubscriptionGrant).count()==1

def test_wechat_request_signing_and_response_tamper_fail_closed(ledger,keys,monkeypatch):
    db,_,_,_=ledger;c=cfg.get_current(db,'wechat');m=keys['wxmaterial'];seen={}
    def response(method,url,body,headers):
        seen.update(method=method,url=url,body=body,headers=headers)
        stamp=str(int(time.time()));raw='{"code_url":"weixin://wxpay/bizpayurl?pr=synthetic"}'
        return raw,{'Wechatpay-Timestamp':stamp,'Wechatpay-Nonce':'fixture','Wechatpay-Serial':m['wechat_public_key_id'],'Wechatpay-Signature':crypto.sign(pem(keys['provider']),stamp+'\nfixture\n'+raw+'\n')}
    monkeypatch.setattr(gateway,'transport',response)
    o=order(ledger,'wechat');r=svc.checkout(db,o)
    assert r['kind']=='qrcode' and seen['headers']['Wechatpay-Serial']==m['wechat_public_key_id']
    assert seen['url']=='https://api.mch.weixin.qq.com/v3/pay/transactions/native'
    request=json.loads(seen['body']);assert request['amount']['total']==10000 and request['mchid']==MCH

def test_full_zip_preserves_paid_payment_grant_and_wrong_secret_disables_config(ledger,keys,monkeypatch,tmp_path):
    import io,zipfile
    from app.routers import data_io
    db,t,_,_=ledger;o=order(ledger);svc.accept(db,o,paid(o),'notify','notice')
    # 应用ZIP的整站恢复沿用私有化维护模式；SaaS线上整个平台采用PG一致性恢复。
    monkeypatch.setattr(settings,'deploy_mode','private')
    monkeypatch.setattr(settings,'upload_dir',str(tmp_path))
    snapshot=data_io.build_backup_zip(db)
    with zipfile.ZipFile(io.BytesIO(snapshot)) as archive:
        payload=json.loads(archive.read('data.json'))
        assert payload['version']==data_io.EXPORT_VERSION and len(payload['platform_payments']['grants'])==1
        data_io._restore(db,archive,payload)
    db.expire_all();assert db.query(SubscriptionGrant).count()==1 and db.get(PaymentOrder,o.order_no).state=='paid'
    from app import payment_backup
    exported=payment_backup.export(db)
    prepared=payment_backup.prepare_restore(db,{'platform_payments':exported},None)
    monkeypatch.setattr(settings,'auth_secret','another-synthetic-secret-at-least-32')
    payment_backup.restore(db,prepared);db.commit()
    assert all(not c.enabled for c in db.scalars(select(PaymentConfig)))
    old_count=db.query(PaymentConfig).count()
    empty_recovery=cfg.save(db,'alipay',dict(enabled=False))
    assert not empty_recovery['connection_test'] and not empty_recovery['validation']['ready']
    recovered=cfg.save(db,'alipay',dict(enabled=False),{'private_key':keys['material']['private_key']})
    assert not recovered['enabled'] and not recovered['validation']['ready']
    assert not recovered['connection_test'] and recovered['material_status']=={'private_key':True}
    assert db.query(PaymentConfig).count()==old_count+2
    assert db.query(SubscriptionGrant).count()==1 and db.get(PaymentOrder,o.order_no).state=='paid'

def test_restart_chain_late_payments_grants_once_and_unhides(ledger):
    db,t,u,_=ledger
    first=order(ledger);first.expires_at=svc.now()-timedelta(seconds=1);db.commit()
    second=svc.create_order(db,t,u,'alipay','standard','replacement-2',False,replacement_for=first.order_no)
    second.expires_at=svc.now()-timedelta(seconds=1);db.commit()
    third=svc.create_order(db,t,u,'alipay','standard','replacement-3',False,replacement_for=second.order_no)
    first.tenant_hidden=True;db.commit()
    svc.accept(db,first,paid(first),'notify','first-paid');expiry=t.expires_at
    svc.accept(db,third,paid(third),'notify','third-paid')
    assert not first.tenant_hidden and third.fulfillment=='needs_review'
    assert db.query(SubscriptionGrant).count()==1 and t.expires_at==expiry

def test_postgres_parallel_replacement_payments_grant_once(ledger):
    from concurrent.futures import ThreadPoolExecutor
    db,t,u,engine=ledger
    if engine.dialect.name!='postgresql':pytest.skip('PostgreSQL parallel replacement test')
    first=order(ledger);first.expires_at=svc.now()-timedelta(seconds=1);db.commit()
    second=svc.create_order(db,t,u,'alipay','standard','parallel-replacement',False,replacement_for=first.order_no)
    numbers=(first.order_no,second.order_no)
    def run(number):
        with Session(engine) as worker:
            item=worker.get(PaymentOrder,number)
            svc.accept(worker,item,paid(item),'notify','parallel-'+number)
    with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(run,numbers))
    db.expire_all()
    results=[db.get(PaymentOrder,n) for n in numbers]
    assert all(o.state=='paid' for o in results)
    assert {o.fulfillment for o in results}=={'applied','needs_review'}
    assert db.query(SubscriptionGrant).count()==1

def test_http_order_archive_is_reversible_not_destructive(ledger,monkeypatch):
    db,t,u,_=ledger
    u.is_super_admin=False;db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True));db.commit()
    o=order(ledger);client=http_app(ledger,monkeypatch);headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    path='/api/billing/orders/'+o.order_no+'/archive'
    assert client.post(path,headers=headers,json={'hidden':True}).status_code==409
    o.expires_at=svc.now()-timedelta(seconds=1);db.commit()
    assert client.post(path,headers=headers,json={'hidden':True}).status_code==200
    assert not client.get('/api/billing',headers=headers).json()['orders']
    assert len(client.get('/api/billing?include_archived=true',headers=headers).json()['orders'])==1
    assert client.post(path,headers=headers,json={'hidden':False}).status_code==200
    assert client.get('/api/billing',headers=headers).json()['orders'][0]['order_no']==o.order_no
    assert db.query(PaymentOrder).count()==1
