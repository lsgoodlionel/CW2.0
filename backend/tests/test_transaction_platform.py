"""T+1状态与同运营主体双来源关联；仅合成数据，不请求真实网关。"""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from app import models, auth_svc, payment_providers as gateway, payment_crypto as crypto
from app import transaction_platform as platform, transaction_config as cfg, transaction_service as svc, transaction_provider as provider
from app.payment_models import PaymentOrder, PaymentEvent, PaymentConfig
from app.billing_models import PlatformBusinessConfig, PaymentRefund
from app.transaction_models import ExternalTransaction, TransactionRun
from app.transaction_router import router
from app.tenant import set_current_tenant
from tests.test_transaction_connections import connected, cash, import_rows
from tests.test_payments import keys, ledger, http_app, pem
from tests.test_alipay_merchant import system, redirect_flow, authorization, TENANT, PID, merchant

REAL_CALL = provider.call


@pytest.fixture
def platform_order(connected,keys):
    db,t,u,engine,conn=connected
    db.add(PlatformBusinessConfig(key='operator',value={'company_name':'合成企业','credit_code':'SYNTHETIC_TAX'}))
    from app.alipay_merchant_models import MerchantGrant
    c=db.scalar(select(PaymentConfig).where(PaymentConfig.provider=='alipay'))
    merchant.save_application(db,dict(expected_revision=None,application_type='third_party',
        funds_bill_delegation_confirmed=True,app_id=c.app_id,merchant_id=c.merchant_id,
        public_origin='https://billing.example.test',reference=c.id,enabled=True),{})
    app=merchant.application(db)
    conn.settings_json={**conn.settings_json,'access_mode':'alipay_merchant','sync_mode':'bill'}
    conn.verified_fingerprint=cfg.signature(conn)
    grant=MerchantGrant(tenant_id=t.id,connection_id=conn.id,app_revision=app.revision,
        merchant_id=c.merchant_id,merchant_app_id=c.app_id,company_fingerprint=conn.company_fingerprint,
        confirmed_by=u.id,confirmed_at=svc.now(),encrypted_tokens='synthetic-fixture-not-a-real-token',
        access_expires_at=svc.now()+timedelta(days=1),refresh_expires_at=svc.now()+timedelta(days=2),status='active')
    db.add(grant);db.commit()
    buyer=models.Tenant(name='买方目录名称',code='buyer-platform',plan='standard',status='active',expires_at='2099-12-31');db.add(buyer);db.flush()
    db.add(models.CompanyInfo(tenant_id=buyer.id,name='NEVER_READ_OTHER_COMPANY',tax_number='PRIVATE_TAX_SENTINEL'))
    c=db.scalar(select(PaymentConfig).where(PaymentConfig.provider=='alipay'))
    order=PaymentOrder(order_no='CW_SYNTHETIC_PLATFORM_ORDER',tenant_id=buyer.id,provider='alipay',config_id=c.id,
        amount_fen=500,plan_code='standard',plan_snapshot={'name':'合成订阅','buyer_identity':{'company_name':'下单时买方企业名称'}},
        tenant_snapshot={},state='paid',provider_trade_no='TRADE_001',paid_at=svc.now()-timedelta(minutes=5),
        expires_at=svc.now(),idempotency_key='synthetic-platform-order',fulfillment='applied')
    db.add(order);db.flush();db.add(PaymentEvent(order_no=order.order_no,source='query',digest='a'*64,result='TRADE_SUCCESS'));db.commit()
    return order


def receipt(connected, **values):
    return import_rows(connected,[cash(merchant_order_no='CW_SYNTHETIC_PLATFORM_ORDER',direction='in',trans_amount='5.00',type='交易',trans_memo='订阅',**values)])[0]


def test_platform_hints_do_not_create_ledger_and_do_not_read_other_company(connected,platform_order,monkeypatch):
    db,t,u,engine,conn=connected
    hints=platform.activity(db)
    assert len(hints)==1 and hints[0]['buyer_name']=='下单时买方企业名称' and not hints[0]['ledger_matched']
    assert db.query(ExternalTransaction).count()==0 and db.query(models.Voucher).count()==0
    assert 'NEVER_READ_OTHER_COMPANY' not in json.dumps(hints) and 'PRIVATE_TAX_SENTINEL' not in json.dumps(hints)
    client=http_app((db,t,u,engine),monkeypatch)
    client.app.include_router(router)
    result=client.get('/api/transaction-feed',headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)})
    assert result.status_code==200 and result.json()['total']==0 and len(result.json()['platform_activity'])==1


def test_exact_order_receipt_customer_and_idempotent_draft_supplement(connected,platform_order):
    db,t,u,engine,conn=connected
    income=models.Account(tenant_id=t.id,code='2203',name='预收账款',category='liability',direction='credit');db.add(income);db.flush()
    conn.rules=[{'kind':'交易','direction':'in','enabled':True,'account_id':income.id,'sub_account':'订阅'}];conn.verified_fingerprint=cfg.signature(conn);db.commit()
    row=receipt(connected)
    context=platform.context(db,row)
    assert context['platform_order_no']==platform_order.order_no and context['legal_name_available']
    p=svc.proposal(db,row);assert p['ready'] and all('下单时买方企业名称' in e['summary'] for e in p['entries'])
    result=svc.generate(db,[row.id]);voucher=db.get(models.Voucher,result[0]['voucher_id'])
    assert voucher.status=='draft' and voucher.total_debit==voucher.total_credit==5
    assert voucher.customer_id is None and db.query(models.Customer).count()==0
    customer=models.Customer(name='下单时买方企业名称',party_type='enterprise');db.add(customer);db.commit()
    assert platform.customer(db,context)==customer.id
    before=[(e.account_id,str(e.debit),str(e.credit),e.summary) for e in voucher.entries]
    assert not platform.supplement(db,row)
    assert len(voucher.attachments)==2 and before==[(e.account_id,str(e.debit),str(e.credit),e.summary) for e in voucher.entries]
    assert platform.activity(db)[0]['ledger_matched']


@pytest.mark.parametrize('case',['wrong-merchant','wrong-operator','missing-event','number-conflict','foreign','wrong-amount','tenant-name','direct-keys','revoked','expired'])
def test_platform_mapping_rejects_wrong_scope_and_conflicts(connected,platform_order,case):
    db,t,u,engine,conn=connected;row=receipt(connected)
    if case=='wrong-merchant':conn.settings_json={**conn.settings_json,'merchant_id':'2088000000000099'};conn.verified_fingerprint=cfg.signature(conn)
    elif case=='wrong-operator':db.get(PlatformBusinessConfig,'operator').value={'company_name':'其他企业','credit_code':'OTHER'}
    elif case=='missing-event':db.query(PaymentEvent).delete()
    elif case=='number-conflict':row.order_no='CW_OTHER_ORDER'
    elif case=='foreign':row.currency='USD'
    elif case=='wrong-amount':row.amount_fen=1
    elif case=='tenant-name':t.name='其他租户名称'
    elif case=='direct-keys':conn.settings_json={**conn.settings_json,'access_mode':'direct'};conn.verified_fingerprint=cfg.signature(conn)
    else:
        from app.alipay_merchant_models import MerchantGrant
        grant=db.get(MerchantGrant,t.id)
        if case=='revoked':grant.status='revoked'
        else:grant.access_expires_at=grant.refresh_expires_at=svc.now()-timedelta(seconds=1)
    db.commit()
    assert platform.context(db,row) is None


def test_refund_requires_exact_original_unique_success_and_amount(connected,platform_order):
    db,t,u,engine,conn=connected
    refund=PaymentRefund(order_no=platform_order.order_no,tenant_id=platform_order.tenant_id,amount_fen=500,
        reason='合成退款',state='succeeded',request_key='refund-key',provider_refund_no='REFUND_NO');db.add(refund);db.commit()
    row=import_rows(connected,[cash(account_log_id='REFUND_LEDGER',merchant_order_no=platform_order.order_no,type='退款',direction='out',trans_amount='5.00')])[0]
    assert platform.context(db,row)['refund_request_no']==refund.id
    another=PaymentRefund(order_no=platform_order.order_no,tenant_id=platform_order.tenant_id,amount_fen=500,reason='重复候选',state='succeeded',request_key='refund-key-2');db.add(another);db.commit()
    assert platform.context(db,row) is None
    row.raw={**row.raw,'refund_request_no':refund.id};db.commit()
    assert platform.context(db,row)['refund_request_no']==refund.id


def test_legacy_name_is_label_only_and_inactive_customer_not_recreated(connected,platform_order):
    db,t,u,engine,conn=connected;platform_order.plan_snapshot={'name':'旧订阅'};db.commit();row=receipt(connected)
    context=platform.context(db,row)
    assert context['buyer_name']=='买方目录名称' and not context['legal_name_available']
    assert platform.customer(db,context) is None
    inactive=models.Customer(tenant_id=t.id,name='下单时买方企业名称',is_active=False);db.add(inactive);db.commit()
    assert platform.customer(db,{**context,'legal_name_available':True,'buyer_name':inactive.name,'kind':'payment'}) is None
    assert db.query(models.Customer).count()==1


def test_today_bill_is_waiting_without_any_gateway_call(connected,monkeypatch):
    db,t,u,engine,conn=connected
    conn.settings_json={**conn.settings_json,'sync_mode':'bill'};conn.verified_fingerprint=cfg.signature(conn);db.commit()
    monkeypatch.setattr(provider,'bill',lambda *a:pytest.fail('当日不得请求账单'))
    result=svc.sync(db,conn,svc.today().isoformat())
    assert result.status=='awaiting_bill' and '09:30' in result.message and conn.enabled
    assert not conn.lease_until and db.query(ExternalTransaction).count()==0


@pytest.mark.parametrize('code',['isp.bill_not_exist','BILL_NOT_EXIST'])
def test_signed_bill_not_exist_is_not_permission_failure(connected,keys,monkeypatch,code):
    db,t,u,engine,conn=connected;identity=cfg.identity(conn,cfg.unseal(conn))
    content=json.dumps({'code':'40004','sub_code':code},separators=(',',':'))
    raw='{"alipay_data_dataservice_bill_downloadurl_query_response":'+content+',"sign":'+json.dumps(crypto.sign(pem(keys['provider']),content))+'}'
    monkeypatch.setattr(gateway,'transport',lambda *a:(raw,{}))
    with pytest.raises(provider.BillNotReady):REAL_CALL(identity,keys['material'],'alipay.data.dataservice.bill.downloadurl.query',{'bill_type':'signcustomer','bill_date':'2026-12-08'})


def test_unavailable_bill_keeps_authorization_and_waiting_state(connected,monkeypatch):
    db,t,u,engine,conn=connected;conn.settings_json={**conn.settings_json,'sync_mode':'bill'};conn.verified_fingerprint=cfg.signature(conn);db.commit()
    def unavailable(*a):raise provider.BillNotReady('已验签但账单尚未生成')
    monkeypatch.setattr(provider,'bill',unavailable)
    result=svc.sync(db,conn,'2026-12-08')
    assert result.status=='awaiting_bill' and conn.enabled and not conn.lease_until


@pytest.mark.parametrize('prior_attempts',[0,3])
def test_waiting_worker_resumes_after_maturity_but_has_daily_bound(connected,monkeypatch,prior_attempts):
    from app import transaction_worker as worker
    db,t,u,engine,conn=connected
    fixed=datetime(2026,12,16,2)
    monkeypatch.setattr(svc,'now',lambda:fixed)
    conn.settings_json={**conn.settings_json,'sync_mode':'bill'};conn.verified_fingerprint=cfg.signature(conn)
    conn.auto_sync=True
    waiting=TransactionRun(tenant_id=t.id,connection_id=conn.id,source='request',period='2026-12-15',status='awaiting_bill',finished_at=fixed-timedelta(hours=2))
    db.add(waiting)
    for i in range(prior_attempts):db.add(TransactionRun(tenant_id=t.id,connection_id=conn.id,source='api',period='2026-12-15',status='awaiting_bill',created_at=fixed-timedelta(hours=2),finished_at=fixed-timedelta(hours=2)))
    db.commit();calls=[]
    def unavailable(*a):calls.append(1);raise provider.BillNotReady('账单尚未生成')
    monkeypatch.setattr(provider,'bill',unavailable)
    monkeypatch.setattr(worker,'SessionLocal',sessionmaker(bind=engine,autoflush=False,expire_on_commit=False))
    worker.tick();worker.tick();set_current_tenant(t.id);db.expire_all()
    assert len(calls)==(1 if prior_attempts==0 else 0)
    assert db.get(TransactionRun,waiting.id).status=='awaiting_bill'
    assert conn.enabled


def test_repeat_today_request_reuses_waiting_task(connected,monkeypatch):
    db,t,u,engine,conn=connected
    client=http_app((db,t,u,engine),monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    path='/api/company/transaction-connections/'+conn.id+'/sync'
    first=client.post(path,headers=headers,json={'day':svc.today().isoformat()})
    assert first.status_code==202
    run=db.get(TransactionRun,first.json()['id']);run.status='awaiting_bill';db.commit()
    second=client.post(path,headers=headers,json={'day':svc.today().isoformat()})
    assert second.status_code==202 and second.json()['id']==run.id and second.json()['status']=='awaiting_bill'


def test_real_isv_binding_can_read_only_own_operator_order_evidence(system,keys,monkeypatch):
    db,t,other,user,operator,client,calls,switches=system
    set_current_tenant(t.id);company=cfg.company(db)
    db.add(PlatformBusinessConfig(key='operator',value={'company_name':company.name,'credit_code':company.tax_number}));db.commit()
    # 运营钱包只允许本运营企业已验证的历史连接迁移，不放宽原有归属守卫。
    cfg.save(db,'alipay',{'settings':{'merchant_id':PID,'app_id':'2021000000000001',
        'public_origin':'https://billing.example.test','owner_name':company.name,'ownership_confirmed':True}},keys['material'])
    conn=cfg.get(db,'alipay')
    monkeypatch.setattr(provider,'call',lambda *a:({'code':'10000'},'{}'))
    assert svc.test(db,conn,'2026-12-08')['ok']
    cfg.save(db,'alipay',{'expected_revision':conn.revision,'enabled':True})
    switches['merchant']=PID
    auth=authorization(user,t)
    params=redirect_flow(client,auth)
    assert client.get(merchant.CALLBACK,params=params).status_code==303
    confirmed=client.post(TENANT+'/confirm',headers=auth,json={'merchant_pid':PID})
    assert confirmed.status_code==200,confirmed.text
    set_current_tenant(t.id);db.expire_all();conn=cfg.get(db,'alipay');company=cfg.company(db)
    payment_config=db.scalar(select(PaymentConfig).where(PaymentConfig.provider=='alipay'))
    order=PaymentOrder(order_no='CW_ISV_SAME_OWNER',tenant_id=other.id,provider='alipay',config_id=payment_config.id,
        amount_fen=1,plan_code='standard',plan_snapshot={'name':'测试订阅','buyer_identity':{'company_name':'账单买方企业'}},
        tenant_snapshot={},state='paid',provider_trade_no='ISV_TRADE',paid_at=svc.now(),expires_at=svc.now(),idempotency_key='isv-test')
    db.add(order);db.flush();db.add(PaymentEvent(order_no=order.order_no,source='notify',digest='b'*64,result='TRADE_SUCCESS'));db.commit()
    count=len(calls)
    result=client.get('/api/transaction-feed',headers=auth)
    assert result.status_code==200 and result.json()['platform_activity'][0]['buyer_name']=='账单买方企业'
    assert len(calls)==count  # 查看平台提示不额外请求授权token/网关。
    assert client.get('/api/transaction-feed',headers=authorization(user,other)).json()['platform_activity']==[]


def test_supplement_only_adds_attachment_to_unreviewed_draft(connected,platform_order):
    db,t,u,engine,conn=connected;row=receipt(connected)
    voucher=models.Voucher(tenant_id=t.id,voucher_no='SYN-SUPPLEMENT',voucher_date=svc.today(),note='原人工摘要',status='draft',total_debit=5,total_credit=5)
    db.add(voucher);db.flush();row.voucher_id=voucher.id;row.state='draft';db.commit()
    assert platform.supplement(db,row);db.commit()
    assert not platform.supplement(db,row)
    assert voucher.note=='原人工摘要' and voucher.total_debit==voucher.total_credit==5
    assert db.query(models.Attachment).count()==1
    platform_order.plan_snapshot={'name':'测试新名称','buyer_identity':{'company_name':'变更后抬头'}}
    row.reviewed_at=svc.now();db.commit();assert not platform.supplement(db,row)
    row.reviewed_at=None;voucher.status='posted';db.commit();assert not platform.supplement(db,row)
    assert db.query(models.Attachment).count()==1


def test_unverified_bill_error_never_becomes_waiting(connected,keys,monkeypatch):
    db,t,u,engine,conn=connected;identity=cfg.identity(conn,cfg.unseal(conn))
    raw=json.dumps({'alipay_data_dataservice_bill_downloadurl_query_response':{'code':'40004','sub_code':'isp.bill_not_exist'}})
    monkeypatch.setattr(gateway,'transport',lambda *a:(raw,{}))
    with pytest.raises(gateway.PaymentError):REAL_CALL(identity,keys['material'],'alipay.data.dataservice.bill.downloadurl.query',{})


def test_checkout_snapshots_only_own_buyer_name(ledger):
    from app import payment_service
    db,t,u,engine=ledger
    db.add(models.CompanyInfo(tenant_id=t.id,name='下单企业法定名称',tax_number='PRIVATE_TAX_NOT_CAPTURED'))
    db.commit()
    order=payment_service.create_order(db,t,u,'alipay','standard','buyer-snapshot-case',False)
    assert order.plan_snapshot['buyer_identity']['company_name']=='下单企业法定名称'
    assert 'PRIVATE_TAX_NOT_CAPTURED' not in json.dumps(order.plan_snapshot)


def test_conflicting_invoice_title_stops_automatic_customer(connected,platform_order):
    from app.billing_models import SubscriptionInvoice
    db,t,u,engine,conn=connected
    invoice=SubscriptionInvoice(order_no=platform_order.order_no,tenant_id=platform_order.tenant_id,
        buyer={'name':'不同的发票抬头'},amount_fen=500,state='requested')
    db.add(invoice);db.commit()
    info=platform.context(db,receipt(connected))
    assert info['name_conflict'] and not info['legal_name_available']
    assert platform.customer(db,info) is None



def test_supplement_route_forbids_nonoperator_and_nonmatching_tenant_name(connected,platform_order,monkeypatch):
    db,t,u,engine,conn=connected;row=receipt(connected)
    client=http_app((db,t,u,engine),monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    path='/api/transaction-feed/platform-evidence'
    assert client.post(path,headers=headers,json={'ids':[row.id]}).status_code==200
    t.name='其他企业名称';db.commit()
    assert client.get('/api/transaction-feed',headers=headers).json()['platform_evidence_available'] is False
    assert client.post(path,headers=headers,json={'ids':[row.id]}).status_code==403
    assert db.query(models.Attachment).count()==0


def test_platform_online_payment_prefers_verified_subscription_over_type(connected,platform_order):
    from tests.test_transaction_alipay_sales import sales_chart
    from app.transaction_alipay import classification
    db,t,u,e,conn=connected;sales_chart(db,t.id)
    row=import_rows(connected,[cash(type='在线支付',direction='in',trans_amount='5',merchant_order_no=platform_order.order_no,trans_memo='')])[0]
    assert classification(row,db)=='advance'
    p=svc.proposal(db,row)
    assert p['ready'] and any(x['account_name']=='预收账款' for x in p['entries'])
    assert not any(x['account_name']=='主营业务收入' for x in p['entries'])
    row.order_no='UNMATCHED_ORDER';db.commit()
    assert classification(row,db) is None


def legacy_clearing_refund(connected,platform_order,monkeypatch):
    from app import transaction_alipay
    from tests.test_transaction_alipay_sales import sales_chart
    db,t,u,e,conn=connected
    sales_chart(db,t.id)
    db.add(models.Account(tenant_id=t.id,code='2241',name='其他应付款',category='liability',direction='credit'));db.commit()
    original=import_rows(connected,[cash(type='在线支付',direction='in',trans_amount='5',merchant_order_no=platform_order.order_no,trans_memo='')])[0]
    with monkeypatch.context() as m:
        m.setattr(transaction_alipay,'classification',lambda *args:None)
        svc.generate(db,[original.id])
    voucher=db.get(models.Voucher,original.voucher_id)
    from app.transaction_models import TransactionDocument
    db.query(TransactionDocument).filter_by(kind='voucher_history',business_ref=original.id).delete()
    voucher.note='交易接口草稿；来源流水 '+original.external_key+'；规则 历史暂收模板'
    for entry in voucher.entries:entry.summary=platform.summary(platform.context(db,original),original,legacy=True)
    assert any(x.sub_account=='暂收款项' for x in voucher.entries)
    refund=PaymentRefund(order_no=platform_order.order_no,tenant_id=platform_order.tenant_id,amount_fen=500,
        reason='合成退款',state='succeeded',request_key='legacy-clear-refund',provider_refund_no='CLEAR_REFUND_NO')
    db.add(refund);db.commit()
    import_rows(connected,[cash(account_log_id='CLEAR_REFUND_LEDGER',type='交易退款',direction='out',trans_amount='5',merchant_order_no=refund.id,orig_trade_no=original.transaction_no)])
    row=db.scalar(select(ExternalTransaction).where(ExternalTransaction.external_key=='ledger:CLEAR_REFUND_LEDGER'))
    return original,voucher,row


def test_verified_legacy_clearing_refund_prefills_without_review_or_duplicate(connected,platform_order,monkeypatch):
    from fastapi import HTTPException
    db,t,u,e,conn=connected
    original,voucher,row=legacy_clearing_refund(connected,platform_order,monkeypatch)
    assert svc.proposal(db,row)['ready']
    assert platform.supplement(db,original,actor=u)
    db.commit()
    assert voucher.note.endswith('在线支付-无（自动交易接口）') and '来源流水' not in voucher.note
    p=svc.proposal(db,row)
    assert p['ready'] and p['provisional'] and p['review_issues'] and '暂收退款' in p['rule_name']
    assert sum(__import__('decimal').Decimal(x['debit']) for x in p['entries'])==5
    result=svc.generate(db,[row.id]);new_id=row.voucher_id
    assert result[0]['status']=='draft' and new_id!=voucher.id
    assert svc.generate(db,[row.id])[0]['status']=='existing'
    assert svc.proposal(db,row)['review_issues']
    with pytest.raises(HTTPException,match='原收款'):svc.review(db,row,u.id)
    with pytest.raises(HTTPException,match='暂记'):svc.review(db,original,u.id)
    assert row.reviewed_at is None and original.reviewed_at is None
    assert all(v.status=='draft' for v in db.scalars(select(models.Voucher)))
    assert db.scalar(select(models.VoucherLink.id))


@pytest.mark.parametrize('case',['wrong-operator','bad-hash','reviewed-original','manual-source','forged-note','posted-clearing','wrong-sub',
    'history-hash','history-transaction','history-connection','history-voucher','history-statement'])
def test_legacy_clearing_refund_never_expands_business_trust(connected,platform_order,monkeypatch,case):
    from app.transaction_models import TransactionDocument,TransactionStatement
    db,t,u,e,conn=connected
    original,voucher,row=legacy_clearing_refund(connected,platform_order,monkeypatch)
    if case=='wrong-operator':db.get(PlatformBusinessConfig,'operator').value={'company_name':'其他企业','credit_code':'OTHER'}
    elif case=='bad-hash':db.get(TransactionStatement,original.statement_id).sha256='f'*64
    elif case=='reviewed-original':original.reviewed_at=svc.now()
    elif case=='manual-source':voucher.note='手工凭证'
    elif case=='forged-note':
        proof=next(a for a in voucher.attachments if a.original_name.startswith('支付宝资金依据-'))
        from pathlib import Path
        source=Path(proof.stored_path);uploaded=source.parent/'ordinary-upload.json'
        uploaded.write_bytes(source.read_bytes());proof.stored_path=str(uploaded)
    elif case.startswith('history-'):
        assert platform.supplement(db,original,actor=u)
        audit=db.scalar(select(TransactionDocument).where(TransactionDocument.kind=='voucher_history',
            TransactionDocument.business_ref==original.id))
        if case=='history-hash':audit.sha256='f'*64
        else:
            event=json.loads(audit.content)
            if case=='history-voucher':event['voucher']['id']+=1
            else:event[{'history-transaction':'transaction_id','history-connection':'connection_id','history-statement':'statement_sha256'}[case]]='other'
            audit.content=json.dumps(event).encode();audit.sha256=svc.digest(audit.content)
    elif case=='posted-clearing':voucher.status='posted'
    else:
        for entry in voucher.entries:
            if entry.sub_account=='暂收款项':entry.sub_account='其他业务'
    db.commit()
    assert not svc.proposal(db,row)['ready']
    assert svc.generate(db,[row.id])[0]['status']=='needs_review'
