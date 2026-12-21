"""合成邮件与邮箱身份验证；不连接真实SMTP，不返回OTP或授权码。"""
import re
from datetime import timedelta
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from app.main import app as registered_models
from app import models,auth_svc,mail_service as mail,email_identity as identity,mail_worker
from app.identity_models import PlatformMailConfig,EmailChallenge,MailOutbox
from app.tenant import set_current_tenant
from app.config import settings
from tests.test_payments import ledger,keys,http_app

class SMTP:
 def __init__(self,sent):self.sent=sent
 def noop(self):return 250,b'OK'
 def send_message(self,message,**kwargs):self.sent.append(message);return {}
 def close(self):pass

@pytest.fixture()
def configured(ledger,monkeypatch):
 db,t,u,engine=ledger;sent=[]
 monkeypatch.setattr(mail,'smtp',lambda c:SMTP(sent))
 mail.save(db,{'settings':{'username':'sender@163.com','sender_email':'sender@163.com','public_origin':'https://cw.example.test','public_registration':'enabled'},'secret':'SYNTHETIC_MAIL_CODE','enabled':False})
 cfg=mail.get(db);assert mail.test(db,cfg)['ok']
 mail.save(db,{'expected_revision':cfg.revision,'enabled':True})
 return db,t,u,engine,cfg,sent

def code_for(db,row):
 out=db.scalar(select(MailOutbox).where(MailOutbox.event_key=='verify:'+row.id))
 body=mail.unseal(out.encrypted_message)['body']
 return re.search(r'验证码：([0-9]{6})',body)[1]

def test_email_canonical_format_and_identity_uniqueness(configured):
 assert mail.email('Owner+Tag@EXAMPLE.COM')=='owner+tag@example.com'
 for address in ['a@b..com','a\r\n@163.com','a@localhost','a@-bad.com','.a@163.com','a..b@163.com']:
  with pytest.raises(HTTPException):mail.email(address)
 db,_,u,_,_,_=configured;u.email='owner@example.com';u.email_verified_at=mail.now();db.commit()
 with pytest.raises(HTTPException):identity.unused_address(db,'owner@example.com')

def test_smtp_secret_encrypted_and_provider_switch_requires_new_material(configured):
 db,_,_,_,c,_=configured
 assert 'SYNTHETIC_MAIL_CODE' not in str(mail.public(c)) and c.encrypted_secret!='SYNTHETIC_MAIL_CODE'
 mail.save(db,{'expected_revision':c.revision,'settings':{'provider':'gmail','host':'smtp.gmail.com'}})
 assert not c.enabled and c.encrypted_secret=='' and not mail.ready(c)
 with pytest.raises(HTTPException):mail.save(db,{'expected_revision':c.revision,'settings':{'sender_email':'other@example.com'}})

def test_challenge_private_bounded_and_single_use(configured):
 db,_,_,_,_,_=configured
 row=identity.issue(db,'new@example.com','reset','synthetic');db.commit();code=code_for(db,row)
 assert code not in str(identity.public_challenge(row))
 assert identity.checked(db,row.id,code=code,purposes={'reset'},consume=True).id==row.id;db.commit()
 with pytest.raises(HTTPException):identity.checked(db,row.id,code=code)

def test_code_attempts_expiry_and_resend_cooldown(configured):
 db,_,_,_,_,_=configured
 row=identity.issue(db,'guess@example.com','reset','synthetic');db.commit();correct=code_for(db,row)
 for _ in range(5):
  with pytest.raises(HTTPException):identity.checked(db,row.id,code='bad')
 with pytest.raises(HTTPException):identity.checked(db,row.id,code=correct)
 with pytest.raises(HTTPException):identity.issue(db,'guess@example.com','reset','synthetic')

def test_verified_registration_is_atomic_and_not_platform(configured):
 db,_,_,_,_,_=configured
 response=identity.begin_registration(db,'new-owner@example.com','合成邮箱企业','负责人','synthetic')
 row=db.get(EmailChallenge,response['challenge_id'])
 user,tenant=identity.complete_public(db,row.id,code_for(db,row),None,'new-owner-password')
 assert user.email_verified_at and not user.is_super_admin and tenant.code.startswith('CW')
 assert db.scalar(select(models.TenantMembership.is_tenant_admin).where(models.TenantMembership.user_id==user.id,models.TenantMembership.tenant_id==tenant.id))
 with pytest.raises(HTTPException):identity.complete_public(db,row.id,code_for(db,row),None,'another-password')

def test_failed_password_policy_does_not_consume_registration(configured):
 db,_,_,_,_,_=configured
 row=identity.issue(db,'weak@example.com','register','synthetic',dict(tenant_name='合成企业',display_name=''));db.commit();code=code_for(db,row)
 before=db.query(models.User).count()
 with pytest.raises(HTTPException):identity.complete_public(db,row.id,code,None,'short')
 db.rollback();assert db.query(models.User).count()==before and db.get(EmailChallenge,row.id).used_at is None

def test_bind_requires_password_and_owner_proof_and_revokes_old_sessions(configured):
 db,t,u,_,_,_=configured
 with pytest.raises(HTTPException):identity.begin_bind(db,u,'operator@example.com','wrong','synthetic')
 reply=identity.begin_bind(db,u,'operator@example.com','synthetic-test-password','synthetic')
 row=db.get(EmailChallenge,reply['challenge_id']);old=auth_svc.make_token(u.id,t.id)
 identity.complete_bind(db,u,row.id,code_for(db,row),None)
 assert u.email=='operator@example.com' and u.email_verified_at and u.auth_version==1
 assert auth_svc.parse_token_payload(old)['av']==0

def test_owner_invite_no_direct_business_authority(configured):
 db,t,u,_,_,_=configured
 other=models.Tenant(name='待验证企业',code='CWTEST',plan='trial',status='trial',is_active=True,max_users=3);db.add(other);db.commit()
 response=identity.invite(db,u,other,'invite-owner@example.com',True,[],'synthetic',owner=True)
 assert db.query(models.TenantMembership).filter_by(tenant_id=other.id).count()==0
 row=db.get(EmailChallenge,response['challenge_id'])
 user,tenant=identity.complete_public(db,row.id,code_for(db,row),None,'owner-invite-password')
 assert tenant.id==other.id and not user.is_super_admin and tenant.notification_email==user.email
 with pytest.raises(HTTPException):identity.invite(db,u,other,'another-owner@example.com',True,[],'synthetic',owner=True)

def test_revoked_inviter_cannot_grant_membership(configured):
 db,t,u,_,_,_=configured
 u.is_super_admin=False;db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True));db.commit()
 response=identity.invite(db,u,t,'member@example.com',False,[],'synthetic')
 row=db.get(EmailChallenge,response['challenge_id']);membership=db.scalar(select(models.TenantMembership));membership.is_tenant_admin=False;db.commit()
 with pytest.raises(HTTPException):identity.complete_public(db,row.id,code_for(db,row),None,'member-password')

def test_mail_worker_dedup_and_expired_verification_not_sent(configured,monkeypatch):
 db,_,_,engine,_,sent=configured
 a=mail.enqueue(db,'test','same-event','sender@163.com',{});b=mail.enqueue(db,'test','same-event','sender@163.com',{});assert a.id==b.id
 row=identity.issue(db,'expired@example.com','reset','synthetic');db.commit();row.expires_at=mail.now()-timedelta(seconds=1);db.commit()
 monkeypatch.setattr(mail_worker,'SessionLocal',sessionmaker(bind=engine,expire_on_commit=False));mail_worker.tick();db.expire_all()
 assert len(sent)==1 and db.get(MailOutbox,a.id).state=='sent'
 verify=db.scalar(select(MailOutbox).where(MailOutbox.event_key=='verify:'+row.id));assert verify.state=='canceled'

def test_private_backup_preserves_email_but_revokes_sessions_and_sends_nothing(configured,monkeypatch,tmp_path):
 import io,json,zipfile
 from app.routers import data_io
 db,t,u,_,c,_=configured
 monkeypatch.setattr(settings,'deploy_mode','private');monkeypatch.setattr(settings,'upload_dir',str(tmp_path));set_current_tenant(t.id)
 u.email='operator@example.com';u.email_verified_at=mail.now();db.commit()
 proof=identity.issue(db,'restore@example.com','reset','synthetic');db.commit();old_token=auth_svc.make_token(u.id,t.id);proof_id=proof.id
 blob=data_io.build_backup_zip(db)
 with zipfile.ZipFile(io.BytesIO(blob)) as archive:
  payload=json.loads(archive.read('data.json'));assert payload['version']==51
  assert payload['platform_identity'] and any(row['email']=='operator@example.com' for row in payload['users'])
  data_io._restore(db,archive,payload)
 user=db.scalar(select(models.User).where(models.User.email=='operator@example.com'))
 assert user.email_verified_at and user.auth_version!=auth_svc.parse_token_payload(old_token)['av']
 assert not mail.get(db).enabled and not db.get(EmailChallenge,proof_id)
 assert all(row.state in {'sent','canceled'} for row in db.scalars(select(MailOutbox)))

def test_tenant_zip_has_no_global_credentials_and_does_not_import_foreign_identity(configured,monkeypatch,tmp_path):
 import io,json,zipfile
 from app.routers import data_io
 db,t,u,_,_,_=configured
 u.is_super_admin=False;u.email='existing@example.com';u.email_verified_at=mail.now()
 db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True));db.commit();set_current_tenant(t.id)
 monkeypatch.setattr(settings,'upload_dir',str(tmp_path));original=u.password_hash
 blob=data_io.build_backup_zip(db)
 with zipfile.ZipFile(io.BytesIO(blob)) as archive:
  payload=json.loads(archive.read('data.json'))
  assert payload['platform_identity'] is None
  assert all(not {'password_hash','email','email_verified_at'} & set(row) for row in payload['users'])
  assert all(not {'owner_email','notification_email','notification_email_verified_at'} & set(row) for row in payload['tenants'])
  for row in payload['users']:row.update(password_hash='attacker-controlled',email='attacker@example.com',email_verified_at=mail.now().isoformat())
  data_io._restore(db,archive,payload)
 assert db.get(models.User,u.id).password_hash==original and db.get(models.User,u.id).email=='existing@example.com'
 assert mail.get(db).enabled
 set_current_tenant(None)

def test_verified_email_can_open_second_company_without_duplicate_identity(configured):
 db,_,_,_,_,_=configured
 user=models.User(username='email-existing',password_hash=auth_svc.hash_password('existing-password'),is_active=True,is_super_admin=False,email='multi@example.com',email_verified_at=mail.now());db.add(user);db.commit()
 response=identity.begin_registration(db,user.email,'第二合成企业','','synthetic')
 proof=db.get(EmailChallenge,response['challenge_id']);count=db.query(models.User).count()
 actual,tenant=identity.complete_public(db,proof.id,code_for(db,proof),None,'existing-password')
 assert actual.id==user.id and db.query(models.User).count()==count and tenant.owner_email==user.email

def test_verify_template_must_preserve_proof_and_link(configured):
 db,_,_,_,cfg,_=configured
 with pytest.raises(HTTPException):mail.save(db,{'expected_revision':cfg.revision,'templates':{'verify':{'body':'No proof allowed'}}})
 db.rollback()

def test_http_verified_signup_cannot_bypass_proof_consent_or_create_super(configured,ledger,monkeypatch):
 from app.email_router import router
 db,_,_,_,_,_=configured
 client=http_app(ledger,monkeypatch);client.app.include_router(router)
 from app.platform_ops import router as ops_router
 client.app.include_router(ops_router)
 assert client.post('/api/auth/register',json={'tenant_name':'unverified','username':'attacker','password':'testing-pass'}).status_code in {403,409}
 from tests.test_payments import published_terms
 response=client.post('/api/auth/email/request',json={'email':'http@example.com','purpose':'register','tenant_name':'合成HTTP企业','agreements':published_terms(db,ledger[2])})
 assert response.status_code==200,response.text
 number=response.json()['challenge_id'];proof=db.get(EmailChallenge,number)
 assert 'http@example.com' not in response.text
 body={'challenge_id':number,'code':code_for(db,proof),'password':'http-owner-password'}
 assert client.post('/api/auth/email/complete',json=body).status_code==422
 result=client.post('/api/auth/email/complete',json={**body,'consent':True})
 assert result.status_code==200,result.text
 from app.renewal_models import RegistrationAgreement
 receipt=db.get(RegistrationAgreement,number)
 assert receipt and receipt.documents['service']['digest'] and receipt.documents['privacy']['digest']
 data=result.json();assert data['user']['email_verified'] and not data['user']['is_super_admin'] and data['user']['is_tenant_admin']
 assert client.post('/api/auth/email/complete',json={**body,'consent':True}).status_code==409
 assert client.get('/api/platform/overview',headers={'Authorization':'Bearer '+data['token']}).status_code==403

def test_operator_invite_does_not_convert_enterprise_identity(configured):
 db,_,u,_,_,_=configured
 proof=identity.issue(db,'new-operator@example.com','platform_invite','synthetic',dict(actor_id=u.id));db.commit()
 user,tenant=identity.complete_public(db,proof.id,code_for(db,proof),None,'new-operator-password')
 assert user.is_super_admin and tenant is None and not db.scalar(select(models.TenantMembership.id).where(models.TenantMembership.user_id==user.id))

def test_monthly_platform_receipt_summary_is_tenant_scoped_and_deduplicated(configured,monkeypatch):
 from datetime import datetime
 from tests.test_payments import order,paid
 from app import payment_service
 from app.payment_models import PaymentOrder
 db,t,u,engine,c,sent=configured
 u.is_super_admin=False;u.email='owner@example.test';u.email_verified_at=mail.now()
 db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True))
 t.notification_email='billing@example.test';t.notification_email_verified_at=mail.now();t.notification_confirmed_by_user_id=u.id;db.commit()
 ledger=(db,t,u,engine);o=order(ledger);payment_service.accept(db,o,paid(o),'notify','synthetic-monthly')
 o.paid_at=datetime(2026,11,15,4,0,0);db.commit()
 monkeypatch.setattr(mail,'now',lambda:datetime(2026,12,1,1,0,0))
 mail_worker.reminders(db);mail_worker.reminders(db)
 rows=list(db.scalars(select(MailOutbox).where(MailOutbox.event_type=='monthly_statement')))
 assert len(rows)==1 and rows[0].tenant_id==t.id and rows[0].recipient=='billing@example.test'
 body=mail.unseal(rows[0].encrypted_message)['body']
 assert '2026-11' in body and '100.00' in body and '1' in body
 assert 'PRIVATE KEY' not in body and 'SYNTHETIC_MAIL_CODE' not in body

def test_tenant_member_profile_and_status_do_not_change_shared_email_identity(configured):
 from app.routers import users,auth
 db,t,admin,_,_,_=configured
 admin.is_super_admin=False;admin._is_tenant_admin=True
 t2=models.Tenant(name='第二企业',code='second',is_active=True,plan='trial',status='active')
 shared=models.User(username='shared-identity',password_hash=auth_svc.hash_password('shared-password'),email='shared@example.test',email_verified_at=mail.now(),display_name='本人姓名',is_active=True)
 db.add_all([t2,shared]);db.flush()
 first=models.TenantMembership(user_id=shared.id,tenant_id=t.id)
 second=models.TenantMembership(user_id=shared.id,tenant_id=t2.id)
 db.add_all([models.TenantMembership(user_id=admin.id,tenant_id=t.id,is_tenant_admin=True),first,second]);db.commit()
 set_current_tenant(t.id)
 employee=models.Employee(name='本企业员工',tenant_id=t.id);db.add(employee);db.commit()
 result=users.update_user(shared.id,users.UserUpdate(display_name='本企业岗位姓名',employee_id=employee.id,is_active=False),db,admin)
 assert result['display_name']=='本企业岗位姓名' and result['employee_id']==employee.id and not result['is_active']
 assert shared.display_name=='本人姓名' and shared.is_active and shared.email=='shared@example.test'
 assert [tenant.id for tenant,_ in auth._memberships(db,shared)]==[t2.id]
 set_current_tenant(t2.id)
 other=users.list_users(db)
 assert next(row for row in other if row['id']==shared.id)['display_name']=='本人姓名'
 set_current_tenant(None)

def test_custom_contact_and_queued_billing_mail_stop_after_admin_leaves(configured,monkeypatch):
 db,t,_,engine,_,sent=configured
 owner=models.User(username='mail-owner',password_hash='x',email='owner@example.test',email_verified_at=mail.now(),is_active=True)
 db.add(owner);db.flush();membership=models.TenantMembership(user_id=owner.id,tenant_id=t.id,is_tenant_admin=True);db.add(membership)
 t.notification_email='billing@example.test';t.notification_email_verified_at=mail.now();t.notification_confirmed_by_user_id=owner.id;db.commit()
 assert mail.recipients(db,t.id)==['billing@example.test']
 mail.notify(db,'expiry_1','queued-expiry',t.id,{'expires_at':'2026-12-10'});db.commit()
 row=db.scalar(select(MailOutbox).where(MailOutbox.event_type=='expiry_1'))
 membership.is_active=False;db.commit()
 assert mail.recipients(db,t.id)==[]
 monkeypatch.setattr(mail_worker,'SessionLocal',sessionmaker(bind=engine,expire_on_commit=False))
 mail_worker.tick();db.expire_all()
 assert db.get(MailOutbox,row.id).state=='canceled' and not sent

def test_special_platform_recovery_checks_other_tenant_last_admin_and_audits(configured):
 from app.platform_account_recovery import recover,RecoveryIn
 from app.identity_models import PlatformAudit
 db,t,operator,_,_,_=configured
 other=models.Tenant(name='共享身份的另一企业',code='other',is_active=True)
 user=models.User(username='recovery-target',password_hash='x',email='target@example.test',email_verified_at=mail.now(),is_active=True)
 db.add_all([other,user]);db.flush()
 db.add_all([models.TenantMembership(user_id=user.id,tenant_id=t.id),models.TenantMembership(user_id=user.id,tenant_id=other.id,is_tenant_admin=True)]);db.commit()
 base=dict(tenant_id=t.id,reason='已取得企业授权，纠正原成员状态并保留审计')
 with pytest.raises(HTTPException):recover(user.id,RecoveryIn(**base,global_active=False,acknowledge_all_tenants=True),db,operator)
 db.rollback()
 result=recover(user.id,RecoveryIn(**base,display_name='本企业恢复姓名',member_active=True),db,operator)
 assert result['old_sessions_revoked'] and user.is_active
 assert db.scalar(select(PlatformAudit).where(PlatformAudit.target_user_id==user.id,PlatformAudit.tenant_id==t.id)).reason==base['reason']

def test_historical_platform_membership_is_marked_without_enterprise_access(configured):
 from app.routers.platform import list_members
 from app.schemas_read import TenantMemberOut
 from app.platform_account_recovery import recover, RecoveryIn
 db,t,operator,_,_,_=configured
 relation=models.TenantMembership(user_id=operator.id,tenant_id=t.id,is_tenant_admin=True)
 db.add(relation);db.commit()
 row=next(r for r in list_members(t.id,db,operator) if r['user_id']==operator.id)
 assert TenantMemberOut.model_validate(row).is_platform_operator
 with pytest.raises(HTTPException) as exc:
  recover(operator.id,RecoveryIn(tenant_id=t.id,reason='历史平台关联只能标识并不得获得企业业务权限',member_active=True),db,operator)
 assert exc.value.status_code==404
 assert db.get(models.TenantMembership,relation.id) is not None

def test_platform_can_restore_global_account_without_changing_member_state(configured):
 from app.routers.platform import list_members
 from app.platform_account_recovery import recover,RecoveryIn
 db,t,operator,_,_,_=configured
 user=models.User(username='globally-disabled',password_hash='x',is_active=False)
 db.add(user);db.flush()
 member=models.TenantMembership(user_id=user.id,tenant_id=t.id,is_active=True)
 db.add(member);db.commit()
 row=next(r for r in list_members(t.id,db,operator) if r['user_id']==user.id)
 assert row['member_active'] and not row['global_active'] and not row['is_active']
 assert t.name in row['affected_tenants']
 base=dict(tenant_id=t.id,reason='已核实全部企业授权，恢复被错误停用的全局账号',global_active=True)
 with pytest.raises(HTTPException) as exc:recover(user.id,RecoveryIn(**base),db,operator)
 assert exc.value.status_code==422
 db.rollback()
 recover(user.id,RecoveryIn(**base,acknowledge_all_tenants=True),db,operator)
 assert user.is_active and member.is_active
 row=next(r for r in list_members(t.id,db,operator) if r['user_id']==user.id)
 assert row['is_active'] and row['member_active'] and row['global_active']


def test_saved_verified_contact_visible_before_confirmer_login_email_binding(configured):
 from app.email_router import company_notifications
 db,t,u,_,_,_=configured
 u.is_super_admin=False;u.email='';u.email_verified_at=None
 db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True))
 t.notification_email='billing@example.test';t.notification_email_verified_at=mail.now();t.notification_confirmed_by_user_id=u.id;db.commit()
 set_current_tenant(t.id)
 try:
  out=company_notifications(db,u)
  assert out['email']=='billing@example.test' and out['address_verified'] and out['verified_at']
  assert not out['verified'] and '本人邮箱验证' in out['status_reason']
  assert mail.recipients(db,t.id)==[]
  u.email='owner@example.test';u.email_verified_at=mail.now();db.commit()
  assert company_notifications(db,u)['verified']
 finally:set_current_tenant(None)


def test_platform_super_admin_has_no_current_tenant_and_plan_code_is_server_generated(configured,monkeypatch):
 from app.routers import platform
 db,t,u,_,_,_=configured
 monkeypatch.setattr(platform,'is_saas',lambda:True)
 u.is_super_admin=True;db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id));db.commit()
 assert platform._platform_user_out(db,u)['tenants']==[]
 one=platform.create_plan(platform.PlanIn(name='合成月套餐',billing_cycle='month',price=10),db,u)
 two=platform.create_plan(platform.PlanIn(name='合成月套餐',billing_cycle='month',price=10),db,u)
 assert one['code']!=two['code'] and one['code'].startswith('p')
 saved=platform.save_plan(one['code'],platform.PlanIn(name='改名'),db,u)
 assert saved['code']==one['code']


def test_http_existing_employee_position_then_company_selection_and_notifications(configured,monkeypatch):
 from app.routers import personnel,company,platform
 from app.email_router import router as email_router
 db,t,u,_,_,_=configured
 u.is_super_admin=False;u.email='owner@example.test';u.email_verified_at=mail.now()
 db.add_all([models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True),models.CompanyInfo(tenant_id=t.id,name='合成企业',tax_number='SYNTHETIC')]);db.commit()
 client=http_app(configured[:4],monkeypatch)
 for router in (personnel.router,company.router,email_router,platform.router):client.app.include_router(router)
 headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
 r=client.post('/api/personnel/employees',headers=headers,json={'name':'合成员工','status':'active','positions':[]})
 assert r.status_code==201,r.text
 employee=r.json();ident=employee['id']
 options=client.get('/api/company/staff-options',headers=headers).json()
 role=next(r for r in options['roles'] if r['key']=='bookkeeper')
 assert not role['candidates'] and '会计' in role['required_positions']
 employee['positions']=[{'role_type':'staff','position':'会计','org_unit_id':None}]
 assert client.put('/api/personnel/employees/'+str(ident),headers=headers,json=employee).status_code==200
 options=client.get('/api/company/staff-options',headers=headers).json()
 assert next(r for r in options['roles'] if r['key']=='bookkeeper')['candidates'][0]['id']==ident
 payload=client.get('/api/company',headers=headers).json();payload['bookkeeper_employee_id']=ident
 r=client.put('/api/company',headers=headers,json=payload);assert r.status_code==200,r.text
 assert client.get('/api/company',headers=headers).json()['bookkeeper_employee_id']==ident
 assert len(client.get('/api/personnel/employees',headers=headers).json())==1
 t.notification_email='billing@example.test';t.notification_email_verified_at=mail.now();t.notification_confirmed_by_user_id=u.id;db.commit()
 r=client.get('/api/company/notifications',headers=headers);assert r.status_code==200 and r.json()['email']=='billing@example.test' and r.json()['verified']
 assert client.get('/api/platform/users',headers=headers).status_code==403


def test_expiry_inbox_without_mail_and_stale_queue_after_renewal(configured,monkeypatch):
 from app.billing_models import UserNotice
 from datetime import datetime
 db,tenant,user,engine,config,sent=configured
 monkeypatch.setattr(mail,'now',lambda:datetime(2026,12,11,2))
 user.is_super_admin=False
 user.email='expiry-owner@example.test'
 user.email_verified_at=mail.now()
 db.add(models.TenantMembership(tenant_id=tenant.id,user_id=user.id,is_tenant_admin=True))
 tenant.expires_at='2026-12-12'
 config.enabled=False
 db.commit()
 mail_worker.reminders(db)
 mail_worker.reminders(db)
 notices=list(db.scalars(select(UserNotice)))
 assert len(notices)==1 and tenant.expires_at in notices[0].link
 assert not list(db.scalars(select(MailOutbox)))
 assert '未启用' in mail.expiry_status(db,tenant,mail.now().date())['email_status']
 config.enabled=True
 db.commit()
 mail_worker.reminders(db)
 mail_worker.reminders(db)
 row=db.scalars(select(MailOutbox)).one()
 assert row.event_type=='expiry_1' and row.state=='queued'
 assert '等待' in mail.expiry_status(db,tenant,mail.now().date())['email_status']
 tenant.expires_at='2027-01-12'
 db.commit()
 monkeypatch.setattr(mail_worker,'SessionLocal',sessionmaker(bind=engine,expire_on_commit=False))
 mail_worker.tick()
 db.refresh(row)
 assert row.state=='canceled' and not sent


def test_manual_quote_period_and_pending_order(ledger,monkeypatch):
 from app import payment_service as pay,payment_router
 from datetime import datetime
 db,tenant,user,_=ledger
 monkeypatch.setattr(pay,'now',lambda:datetime(2026,12,11,2))
 tenant.plan='standard';tenant.expires_at='2026-12-31'
 db.commit()
 q=pay.quote(db,tenant,'standard')
 assert (q['estimated_start'],q['estimated_end'])==('2027-01-01','2027-01-31')
 assert payment_router.billing(False,db,tenant)['expiry_reminder']['days_to_expiry']==20
 o=pay.create_order(db,tenant,user,'alipay','standard','manual-renew-test',True,q['quote_token'])
 assert not o.plan_snapshot['replace_confirmed']
 assert payment_router.billing(False,db,tenant)['pending_manual_order']['order_no']==o.order_no
 o.state='closed';tenant.expires_at=''
 db.commit()
 assert payment_router.billing(False,db,tenant)['pending_manual_order'] is None
 assert pay.quote(db,tenant,'standard')['requires_replace_confirmation']
