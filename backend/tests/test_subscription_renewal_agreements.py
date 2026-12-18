"""合成证书/交易，不签真实协议或扣款。覆盖版本、租户边界、取消与结果未知幂等。"""
from datetime import timedelta,date
from types import SimpleNamespace
import hashlib
import pytest
from sqlalchemy import select,func
from fastapi import HTTPException
from app import models,payment_service as pay,payment_config as cfg,payment_crypto as crypto,platform_agreements as legal,subscription_renewal as renew
from app.billing_models import PlatformBusinessConfig
from app.payment_models import PaymentOrder,SubscriptionGrant
from app.renewal_models import SubscriptionRenewal,RenewalCycle
from app.identity_models import MailOutbox
from tests.test_payments import ledger,keys,http_app,paid

@pytest.fixture
def terms(ledger):
 db,t,u,e=ledger
 db.add(PlatformBusinessConfig(key='operator',value=dict(company_name='合成运营企业',contact_email='operator@example.test')));db.commit()
 for kind,(title,body) in legal.TEMPLATES.items():legal.save(kind,legal.PublishIn(expected_revision=0,title=title,content=body,publish=True,confirmed_review=True),db,u)
 return {d['kind']:d['current']['digest'] for d in legal.public(db)}

def setup(ledger,terms):
 db,t,u,e=ledger;t.plan='standard';t.status='active';t.expires_at=(pay.today()+timedelta(days=30)).isoformat();db.commit()
 renew.admin_save(renew.ConfigIn(expected_revision=0,enabled=True,sign_scene='INDUSTRY|SYNTHETIC',contract_confirmed=True),db,u)
 q=pay.quote(db,t,'standard')
 result=renew.begin(renew.StartIn(plan_code='standard',quote_token=q['quote_token'],agreements=terms,confirmed=True),db,t,u)
 return db.get(SubscriptionRenewal,result['agreement']['id']),result

def response(row,status='NORMAL',**kw):
 return dict(code='10000',status=status,external_agreement_no=row.id,agreement_no='synthetic-agreement',personal_product_code='CYCLE_PAY_AUTH_P',sign_scene='INDUSTRY|SYNTHETIC',**kw)

def ready(ledger,terms,monkeypatch):
 db,t,u,e=ledger;row,_=setup(ledger,terms)
 monkeypatch.setattr(renew,'call',lambda *args:response(row))
 renew.refresh(row.id,db,t)
 at=pay.now();due=pay.today();row.next_charge_date=due.isoformat();row.notice_at=at-timedelta(days=6)
 key=hashlib.sha256((str(t.id)+':renew-remind:'+row.id+':'+due.isoformat()).encode()).hexdigest()
 db.add(MailOutbox(event_key=key+':test',event_type='subscription_event',tenant_id=t.id,recipient='synthetic@example.test',encrypted_message='',state='sent',sent_at=row.notice_at,next_attempt_at=at))
 db.commit();return row

def test_published_versions_immutable_and_stale_acceptance_rejected(ledger,terms):
 db,t,u,e=ledger;old=legal.public(db)[0]['current']
 title,body=legal.TEMPLATES['service'];legal.save('service',legal.PublishIn(expected_revision=1,title=title,content=body+'\n新增有效服务说明',publish=True,confirmed_review=True),db,u)
 assert len(legal.row_for(db,'service').value['versions'])==2
 assert legal.row_for(db,'service').value['versions'][0]==old
 with pytest.raises(HTTPException,match='重新确认'):legal.require_acceptance(db,{k:v for k,v in terms.items() if k!='renewal'},{'service','privacy'})

def test_draft_not_public_and_operator_missing_blocks_publish(ledger):
 db,t,u,e=ledger;title,body=legal.TEMPLATES['service']
 with pytest.raises(HTTPException,match='运营企业'):legal.save('service',legal.PublishIn(expected_revision=0,title=title,content=body,publish=True,confirmed_review=True),db,u)
 legal.save('service',legal.PublishIn(expected_revision=0,title=title,content=body),db,u)
 assert legal.public(db)[0]['current'] is None

def test_signing_never_activates_and_url_uses_separate_plaintext_contract(ledger,terms):
 from urllib.parse import urlsplit,parse_qs
 import json
 row,result=setup(ledger,terms)
 assert row.state=='pending' and not row.encrypted_agreement
 params=parse_qs(urlsplit(result['checkout']['url']).query)
 assert 'encrypt_type' not in params
 assert json.loads(params['biz_content'][0])['external_agreement_no']==row.id
 assert 'sign' in params and 'return_url' in params
 assert cfg.get_current(ledger[0],'alipay').encryption_mode=='AES'
 assert json.loads(params['biz_content'][0])['access_params']['channel']=='QRCODE'

def test_mismatch_cannot_activate_and_cross_tenant_invisible(ledger,terms,monkeypatch):
 db,t,u,e=ledger;row,_=setup(ledger,terms)
 monkeypatch.setattr(renew,'call',lambda *a:{**response(row),'external_agreement_no':'other'})
 with pytest.raises(HTTPException,match='不一致'):renew.refresh(row.id,db,t)
 assert row.state=='pending'
 other=models.Tenant(name='其他企业',code='other-renewal');db.add(other);db.commit()
 with pytest.raises(HTTPException,match='不存在'):renew.owned(db,row.id,other)

def test_cancel_stops_locally_even_remote_failed_and_keeps_entitlement(ledger,terms,monkeypatch):
 db,t,u,e=ledger;row=ready(ledger,terms,monkeypatch);before=pay.snapshot(t)
 def fail(*a):raise renew.gateway.PaymentError('synthetic timeout')
 monkeypatch.setattr(renew,'call',fail)
 assert renew.cancel(row.id,db,t)['state']=='cancel_pending'
 renew.process(db,row)
 assert pay.snapshot(t)==before and db.scalar(select(func.count()).select_from(PaymentOrder))==0
 monkeypatch.setattr(renew,'call',lambda *a:dict(code='10000'))
 assert renew.cancel(row.id,db,t)['state']=='cancelled'

def test_once_charge_then_only_query_unknown_and_single_grant(ledger,terms,monkeypatch):
 db,t,u,e=ledger;row=ready(ledger,terms,monkeypatch);calls=[]
 def unknown(*args,**kwargs):calls.append(args[2]);raise renew.gateway.PaymentError('synthetic timeout')
 monkeypatch.setattr(renew.gateway,'alipay_call',unknown)
 renew.process(db,row)
 assert calls==['alipay.trade.pay']
 order=db.scalar(select(PaymentOrder));cycle=db.scalar(select(RenewalCycle));assert cycle.state=='unknown'
 with pytest.raises(HTTPException,match='不能另开'):pay.checkout(db,order)
 with pytest.raises(HTTPException,match='结果待核'):pay.create_order(db,t,u,'alipay','standard','new-manual-order',False)
 def query(*args,**kwargs):return {'code':'10000',**paid(order)}
 monkeypatch.setattr(renew.gateway,'query',query)
 renew.process(db,row);renew.process(db,row)
 assert calls==['alipay.trade.pay'] and cycle.state=='paid'
 assert db.scalar(select(func.count()).select_from(SubscriptionGrant))==1
 assert db.scalar(select(func.count()).select_from(PaymentOrder))==1

def test_mail_not_sent_or_price_changed_prevents_charge(ledger,terms,monkeypatch):
 db,t,u,e=ledger;row=ready(ledger,terms,monkeypatch)
 for m in db.scalars(select(MailOutbox)):m.state='queued'
 db.commit();renew.process(db,row)
 assert '邮件' in row.message and not db.scalar(select(PaymentOrder))
 p=db.get(models.PlatformPlan,'standard');p.price=101;db.commit();renew.process(db,row)
 assert row.state=='paused' and not db.scalar(select(PaymentOrder))

def test_duplicate_sign_and_missing_confirmation_blocked(ledger,terms):
 db,t,u,e=ledger;row,_=setup(ledger,terms);q=pay.quote(db,t,'standard')
 with pytest.raises(HTTPException,match='已有'):renew.begin(renew.StartIn(plan_code='standard',quote_token=q['quote_token'],agreements=terms,confirmed=True),db,t,u)
 with pytest.raises(HTTPException,match='明确'):renew.begin(renew.StartIn(plan_code='standard',quote_token=q['quote_token'],agreements=terms),db,t,u)

def test_order_api_requires_exact_terms_and_detail_tenant_scope(ledger,terms,monkeypatch):
 db,t,u,e=ledger;client=http_app(ledger,monkeypatch)
 client.app.include_router(legal.router);client.app.include_router(renew.router)
 assert client.get('/api/public/agreements').status_code==200
 member=models.User(username='renew-tenant',password_hash='unused',is_super_admin=False,is_active=True);db.add(member);db.flush();db.add(models.TenantMembership(user_id=member.id,tenant_id=t.id,is_tenant_admin=True,is_active=True));db.commit()
 from app import auth_svc
 h={'Authorization':'Bearer '+auth_svc.make_token(member.id,t.id)};q=pay.quote(db,t,'standard')
 body=dict(plan_code='standard',provider='alipay',idempotency_key='legal-order-new',quote_token=q['quote_token'])
 assert client.post('/api/billing/orders',headers=h,json=body).status_code==409
 result=client.post('/api/billing/orders',headers=h,json={**body,'agreements':{k:v for k,v in terms.items() if k!='renewal'}})
 assert result.status_code==201,result.text
 detail=client.get('/api/billing/orders/'+result.json()['order_no'],headers=h)
 assert detail.status_code==200 and detail.json()['agreements']['service']['digest']==terms['service']
 assert 'encrypted_material' not in detail.text


def test_successful_deduction_uses_authoritative_query_and_no_duplicate_grant(ledger,terms,monkeypatch):
 db,t,u,e=ledger;row=ready(ledger,terms,monkeypatch);calls=[]
 def pay_response(*args,**kwargs):calls.append(args[2]);return {'code':'10000'}
 def query(config,material,number,**kw):return {'code':'10000',**paid(db.get(PaymentOrder,number))}
 monkeypatch.setattr(renew.gateway,'alipay_call',pay_response);monkeypatch.setattr(renew.gateway,'query',query)
 renew.process(db,row);renew.process(db,row)
 assert calls==['alipay.trade.pay']
 assert db.scalar(select(func.count()).select_from(SubscriptionGrant))==1
 assert db.scalar(select(RenewalCycle)).state=='paid'


def test_registration_receipt_restore_maps_identity_and_never_reuses_challenge(ledger,terms):
 from app.renewal_models import RegistrationAgreement
 from app import identity_backup
 db,t,u,e=ledger
 db.add(RegistrationAgreement(id='a'*32,user_id=u.id,tenant_id=t.id,documents=legal.require_acceptance(db,{k:v for k,v in terms.items() if k!='renewal'},{'service','privacy'})));db.commit()
 exported=identity_backup.export(db);exported['agreements'][0]['user_id']=987654
 identity_backup.restore(db,exported,None);db.commit();db.expire_all()
 receipt=db.get(RegistrationAgreement,'a'*32)
 assert receipt.user_id==u.id and receipt.documents['service']['digest']==terms['service']


def test_readonly_probe_never_signs_charges_or_changes_enablement(ledger,monkeypatch):
 db,t,u,e=ledger
 renew.admin_save(renew.ConfigIn(expected_revision=0,sign_scene='INDUSTRY|SYNTHETIC'),db,u)
 calls=[]
 def query(config,material,method,biz):
  calls.append(method)
  assert method=='alipay.user.agreement.query' and len(biz['external_agreement_no'])==32
  assert config.encryption_mode=='none'
  return dict(code='40004',sub_code='USER_AGREEMENT_NOT_EXIST',sub_msg='DO_NOT_STORE_UPSTREAM')
 monkeypatch.setattr(renew.gateway,'alipay_call',query)
 result=renew.test_interface(renew.ProbeIn(expected_revision=1),db,u)
 assert result['ok'] and calls==['alipay.user.agreement.query']
 assert renew.admin_read(db,u)['config']['read_only_test']['current']
 assert not renew.options(db)['enabled'] and not renew.options(db)['contract_confirmed']
 for model in (SubscriptionRenewal,RenewalCycle,PaymentOrder,SubscriptionGrant):assert db.scalar(select(func.count()).select_from(model))==0
 assert 'DO_NOT_STORE_UPSTREAM' not in str(renew.options(db))
 assert cfg.get_current(db,'alipay').encryption_mode=='AES'
 renew.admin_save(renew.ConfigIn(expected_revision=1,sign_scene='INDUSTRY|OTHER'),db,u)
 assert not renew.admin_read(db,u)['config']['read_only_test']['current']


@pytest.mark.parametrize('answer',[dict(code='40006',sub_code='isv.insufficient-isv-permissions'),dict(code='10000'),None])
def test_probe_permission_unexpected_or_bad_signature_cannot_pass(ledger,monkeypatch,answer):
 db,t,u,e=ledger
 renew.admin_save(renew.ConfigIn(expected_revision=0,sign_scene='INDUSTRY|SYNTHETIC'),db,u)
 def query(*args):
  if answer is None:raise renew.gateway.PaymentError('DO_NOT_STORE_SECRET')
  return answer
 monkeypatch.setattr(renew.gateway,'alipay_call',query)
 result=renew.test_interface(renew.ProbeIn(expected_revision=1),db,u)
 assert not result['ok'] and 'DO_NOT_STORE_SECRET' not in str(result)
 assert not renew.options(db)['enabled']


def test_probe_stale_result_does_not_overwrite_saved_settings(ledger,monkeypatch):
 db,t,u,e=ledger
 renew.admin_save(renew.ConfigIn(expected_revision=0,sign_scene='INDUSTRY|SYNTHETIC'),db,u)
 def changed(*args):
  row=db.get(PlatformBusinessConfig,'alipay_renewal');row.value={**row.value,'sign_scene':'INDUSTRY|CHANGED'};row.revision+=1;db.commit()
  return dict(code='40004',sub_code='USER_AGREEMENT_NOT_EXIST')
 monkeypatch.setattr(renew.gateway,'alipay_call',changed)
 with pytest.raises(HTTPException,match='校验期间配置已变化'):renew.test_interface(renew.ProbeIn(expected_revision=1),db,u)
 assert renew.options(db)['sign_scene']=='INDUSTRY|CHANGED' and 'read_only_test' not in renew.options(db)
