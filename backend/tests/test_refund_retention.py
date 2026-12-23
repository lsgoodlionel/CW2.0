from datetime import datetime,date,timedelta
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from app import billing_aftercare as care,payment_service as pay,payment_providers as gateway,models,data_lifecycle as life
from app.billing_models import RefundSettlement
from app.platform_agreements import digest
from app.payment_models import SubscriptionGrant
from tests.test_payments import ledger,keys,order,paid


def original(ledger,monkeypatch):
    db,t,u,_=ledger
    monkeypatch.setattr(pay,'now',lambda:datetime(2026,12,1,2))
    o=order(ledger)
    o.created_at=pay.now()
    db.commit()
    pay.accept(db,o,paid(o),'query','synthetic-refund-period')
    assert o.fulfillment=='applied' and o.paid_at==pay.now()
    g=db.get(SubscriptionGrant,o.order_no)
    assert g.after['expires_at']==t.expires_at=='2026-12-31'
    monkeypatch.setattr(pay,'now',lambda:datetime(2026,12,11,2))
    return o


def test_prorata_settlement_idempotent(ledger,monkeypatch):
    db,t,u,_=ledger;o=original(ledger,monkeypatch)
    q=care.refund_quote(db,o,'2026-12-11');assert (q['total_days'],q['unused_days'],q['amount_fen'])==(31,21,6774)
    r=care.request_refund(db,o.order_no,t,u,'合成按未用期间核算退款','prorata-key-1','2026-12-11',digest(q))
    calls=[]
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:(calls.append(a[-1]) or dict(code='10000',trade_no=o.provider_trade_no,out_trade_no=o.order_no,refund_fee='67.74',fund_change='Y')))
    care.process_refund(db,r.id,u,True,'合成审核核对原单服务期间')
    assert r.entitlement=='settled' and t.expires_at=='2026-12-10' and o.fulfillment=='partially_refunded'
    care.process_refund(db,r.id,u,True,'重复审核不会重复原路退款')
    assert len(calls)==1 and db.get(RefundSettlement,r.id).outcome['after']['expires_at']=='2026-12-10'
    assert care.refund_quote(db,o,'2026-12-11')['amount_fen']==0


def test_quote_conflict_and_entitlement_drift(ledger,monkeypatch):
    db,t,u,_=ledger;o=original(ledger,monkeypatch);q=care.refund_quote(db,o,'2026-12-11')
    with pytest.raises(HTTPException):care.request_refund(db,o.order_no,t,u,'错误核算摘要不能继续退款','prorata-key-2',None,'0'*64)
    r=care.request_refund(db,o.order_no,t,u,'合成申请核算订阅未用期间','prorata-key-2','2026-12-11',digest(q))
    t.expires_at='2027-12-31';db.commit()
    monkeypatch.setattr(gateway,'alipay_call',lambda *a:dict(code='10000',trade_no=o.provider_trade_no,out_trade_no=o.order_no,refund_fee='67.74',fund_change='Y'))
    care.process_refund(db,r.id,u,True,'合成审核只退金额保护后单')
    assert r.entitlement=='needs_review' and t.expires_at=='2027-12-31'


def test_business_hold_purge_and_restore_replay(ledger,monkeypatch,tmp_path):
    db,t,u,_=ledger
    monkeypatch.setattr(life.settings,'upload_dir',str(tmp_path/'uploads'));(tmp_path/'uploads').mkdir()
    (tmp_path/'journal').mkdir(mode=0o700)
    (tmp_path/'journal'/'deployment-id').write_text('fixture-deployment')
    monkeypatch.setenv('CW_DELETION_DEPLOYMENT_ID','fixture-deployment')
    monkeypatch.setenv('CW_DELETION_JOURNAL_DIR',str(tmp_path/'journal'))
    life.set_policy(life.RetentionPolicyIn(enabled=True,confirmed=True),db,u)
    db.add(models.CompanyInfo(tenant_id=t.id,name='仅合成企业资料'));db.commit()
    row=life.DataRequest(tenant_id=t.id,user_id=u.id,scope='business',reason='合成企业已取回全部业务资料',reply_due_at=life.response_target(life.now())[0])
    db.add(row);db.commit()
    life.decide(row.id,life.PrivacyDecisionIn(action='hold',reason='合成档案留存尚未解除限制'),db,u)
    row.state='requested'
    db.commit()
    life.replay(db)
    assert row.state=='held'
    with pytest.raises(HTTPException):life.decide(row.id,life.PrivacyDecisionIn(action='execute',reason='不能绕开未解除的留存限制',confirmed=True,archive_return_confirmed=True,no_legal_hold=True),db,u)
    with pytest.raises(HTTPException):
        life.decide(row.id,life.PrivacyDecisionIn(action='verify',reason='仅核实身份尚未解除留存',identity_verified=True),db,u)
    life.decide(row.id,life.PrivacyDecisionIn(action='verify',reason='已核实身份并确认限制解除',identity_verified=True,no_legal_hold=True),db,u)
    result=life.decide(row.id,life.PrivacyDecisionIn(action='execute',reason='合成企业资料已返还并无留存限制',confirmed=True,archive_return_confirmed=True,no_legal_hold=True),db,u)
    assert result['state']=='completed',result
    assert not list(db.scalars(select(models.CompanyInfo))) and not t.is_active
    db.add(models.CompanyInfo(tenant_id=t.id,name='旧副本合成数据'));db.commit();life.replay(db)
    assert not list(db.scalars(select(models.CompanyInfo)))


def test_last_admin_and_disabled_cleanup(ledger,monkeypatch):
    db,t,u,_=ledger;u.is_super_admin=False;db.add(models.TenantMembership(user_id=u.id,tenant_id=t.id,is_tenant_admin=True));db.commit()
    with pytest.raises(ValueError):life.purge_account(db,u.id)
    assert u.is_active and db.scalar(select(models.TenantMembership.id))
    monkeypatch.delenv('CW_DELETION_JOURNAL_DIR',raising=False)
    life.tick(db,datetime(2099,1,1));assert db.get(models.User,u.id).is_active


def test_quote_retry_is_bound_to_request_and_order(ledger,monkeypatch):
    db,t,u,_=ledger
    o=original(ledger,monkeypatch)
    args=(db,o.order_no,t,u,'合成核验原单未用期退款','same-refund-test')
    day='2026-12-11'
    q=care.refund_quote(db,o,day)
    refund=care.request_refund(*args,day,digest(q))
    assert care.request_refund(*args,day,digest(q)).id==refund.id
    for alternate in (None,'2026-12-12'):
        with pytest.raises(HTTPException) as exc:
            care.request_refund(*args,alternate,digest(q))
        assert exc.value.status_code==409
    from app import payment_backup
    payload=payment_backup.export(db)
    assert payload['refund_settlements'][0]['calculation']['order_no']==o.order_no
    value=payment_backup.prepare_restore(db,{'version':49,'platform_payments':payload},None)
    value['refund_settlements'][0]['calculation']['unused_days']=0
    with pytest.raises(ValueError,match='原单服务期'):
        payment_backup.restore(db,value)
    db.rollback()


def test_files_pending_retry_and_deployment_binding(ledger,monkeypatch,tmp_path):
    from pathlib import Path
    db,t,u,_=ledger
    upload=tmp_path/'uploads'
    upload.mkdir()
    journal=tmp_path/'journal'
    journal.mkdir(mode=0o700)
    marker=journal/'deployment-id'
    marker.write_text('fixture-volume')
    monkeypatch.setattr(life.settings,'upload_dir',str(upload))
    monkeypatch.setenv('CW_DELETION_DEPLOYMENT_ID','fixture-volume')
    monkeypatch.setenv('CW_DELETION_JOURNAL_DIR',str(journal))
    life.set_policy(life.RetentionPolicyIn(enabled=True,confirmed=True),db,u)
    asset=upload/'evidence.bin'
    asset.write_bytes(b'synthetic')
    other=models.Tenant(name='独立合成企业')
    db.add(other)
    db.flush()
    def attachment(tid,path):
        return models.Attachment(tenant_id=tid,original_name='evidence.bin',stored_path=str(path))
    shared=attachment(other.id,asset)
    db.add_all([shared,attachment(t.id,asset)])
    row=life.DataRequest(tenant_id=t.id,user_id=u.id,scope='business',reason='合成退出并已归档资料',reply_due_at=life.now(),state='verified')
    db.add(row)
    db.commit()
    execute=life.PrivacyDecisionIn(action='execute',reason='仅核实合成企业的存档返还',confirmed=True,archive_return_confirmed=True,no_legal_hold=True)
    assert life.decide(row.id,execute,db,u)['state']=='failed'
    assert not list(journal.glob('*.json')) and asset.exists() and t.is_active
    db.delete(shared)
    db.commit()
    with monkeypatch.context() as patch:
        original_unlink=Path.unlink
        def unavailable(path,*args,**kwargs):
            if path==asset:raise OSError('fixture')
            return original_unlink(path,*args,**kwargs)
        patch.setattr(Path,'unlink',unavailable)
        assert life.decide(row.id,execute,db,u)['state']=='files_pending'
    deadline=row.backup_due_at
    assert life.decide(row.id,execute,db,u)['state']=='completed'
    assert not asset.exists() and row.backup_due_at==deadline and other.is_active
    life.set_policy(life.RetentionPolicyIn(enabled=False,confirmed=True),db,u)
    marker.write_text('different-volume')
    with pytest.raises(ValueError,match='部署标识'):
        life.replay(db)
    marker.write_text('fixture-volume')
    file=next(journal.glob('*.json'))
    import json
    data=json.loads(file.read_text())
    data['identity']=other.lifecycle_ref
    file.write_text(json.dumps(data))
    with pytest.raises(RuntimeError,match='完整性'):
        life.replay(db)
    assert other.is_active


def test_account_replay_follows_identity_after_ids_change(ledger,monkeypatch,tmp_path):
    db,t,operator,_=ledger
    journal=tmp_path/'journal'
    journal.mkdir(mode=0o700)
    (journal/'deployment-id').write_text('remap-test')
    monkeypatch.setenv('CW_DELETION_DEPLOYMENT_ID','remap-test')
    monkeypatch.setenv('CW_DELETION_JOURNAL_DIR',str(journal))
    life.set_policy(life.RetentionPolicyIn(enabled=True,confirmed=True),db,operator)
    user=models.User(username='synthetic-owner',password_hash='!')
    db.add(user)
    db.flush()
    identity=user.lifecycle_ref
    req=life.DataRequest(user_id=user.id,tenant_id=t.id,scope='account',state='verified',reason='本人核实后申请注销',reply_due_at=life.now())
    db.add(req)
    db.commit()
    result=life.decide(req.id,life.PrivacyDecisionIn(action='execute',reason='合成归档与身份均已完成核验',confirmed=True,archive_return_confirmed=True,no_legal_hold=True),db,operator)
    assert result['state']=='completed'
    user.lifecycle_ref='f'*32
    user.is_active=True
    user.username='synthetic-other'
    restored=models.User(username='synthetic-owner',password_hash='!',lifecycle_ref=identity)
    db.add(restored)
    db.commit()
    life.set_policy(life.RetentionPolicyIn(enabled=False,confirmed=True),db,operator)
    life.replay(db)
    assert user.is_active and not restored.is_active
    completed = (restored.password_hash, restored.auth_version)
    life.replay(db)
    assert (restored.password_hash, restored.auth_version) == completed


def test_retention_preserves_financial_log_and_expires_backup(ledger,monkeypatch,tmp_path):
    from pathlib import Path
    from app import platform_backups as backup
    from app.platform_backup_models import PlatformBackupJob
    db,t,user,_=ledger
    journal=tmp_path/'journal'
    journal.mkdir(mode=0o700)
    (journal/'deployment-id').write_text('retention-test')
    monkeypatch.setenv('CW_DELETION_DEPLOYMENT_ID','retention-test')
    monkeypatch.setenv('CW_DELETION_JOURNAL_DIR',str(journal))
    root=tmp_path/'backups'
    root.mkdir()
    monkeypatch.setenv('CW_PLATFORM_BACKUP_ROOT',str(root))
    life.set_policy(life.RetentionPolicyIn(enabled=True,confirmed=True),db,user)
    day=datetime(2020,1,1)
    for path in ('/api/auth/login','/api/vouchers'):
        db.add(models.OperationLog(tenant_id=t.id,created_at=day,path=path,method='POST',action_type='user',action='合成测试'))
    local=root/'CW-platform-fixture.cwb'
    local.write_bytes(b'test')
    job=PlatformBackupJob(id='f'*32,config_revision=1,actor='fixture',state='completed',created_at=day,filename=local.name,local_path=str(local))
    db.add(job)
    db.commit()
    life.tick(db,datetime(2026,1,1))
    assert not local.exists() and job.state=='retained_history'
    assert '/api/vouchers' in db.scalars(select(models.OperationLog.path)).all()
    assert '/api/auth/login' not in db.scalars(select(models.OperationLog.path)).all()


def test_configured_retention_targets_and_revision(ledger,monkeypatch,tmp_path):
    db,tenant,operator,_=ledger
    actor=models.User(username='retention-requester',password_hash='!')
    db.add(actor);db.flush()
    actor_id=actor.id
    at=datetime(2026,12,21,12)
    monkeypatch.setattr(life,'now',lambda:at)
    custom=dict(response_workdays=2,business_days=12,backup_days=35,security_log_days=360,email_challenge_days=18)
    saved=life.set_policy(life.RetentionPolicyIn(enabled=False,confirmed=True,expected_revision=0,
                                                reason='合成运营留存规则变更依据',**custom),db,operator)
    assert saved['policy']==dict(enabled=False,**custom)
    assert life.retention_periods(db,actor)==custom
    request=life.PrivacyRequestIn(scope='account',reason='合成账户权利请求',confirmed=True)
    first=life.request(request,db,actor)
    assert first['reply_local_at'].startswith('2026-12-23T20:00')
    case_id=first['id']
    verify=life.PrivacyDecisionIn(action='verify',reason='已核对合成账号申请身份',identity_verified=True)
    assert life.decide(case_id,verify,db,operator)['delete_due_at']==at+timedelta(days=12)
    update=dict(enabled=False,confirmed=True,reason='合成再次调整运营留存期限',response_workdays=3,business_days=8)
    with pytest.raises(HTTPException) as exc:
        life.set_policy(life.RetentionPolicyIn(expected_revision=0,**update),db,operator)
    assert exc.value.status_code==409
    db.rollback()
    life.set_policy(life.RetentionPolicyIn(expected_revision=saved['policy_revision'],**update),db,operator)
    assert life.policy(db)['backup_days']==35
    assert life.request(request,db,db.get(models.User,actor_id))['reply_due_at']==first['reply_due_at']
    assert life.decide(case_id,verify,db,operator)['delete_due_at']==at+timedelta(days=12)
    journal=tmp_path/'journal'
    journal.mkdir(mode=0o700);(journal/'deployment-id').write_text('fixture-policy')
    monkeypatch.setenv('CW_DELETION_JOURNAL_DIR',str(journal))
    monkeypatch.setenv('CW_DELETION_DEPLOYMENT_ID','fixture-policy')
    life.set_policy(life.RetentionPolicyIn(enabled=True,confirmed=True),db,operator)
    execute=life.PrivacyDecisionIn(action='execute',reason='返还合成资料并核实清理范围',
        confirmed=True,archive_return_confirmed=True,no_legal_hold=True)
    result=life.decide(case_id,execute,db,operator)
    assert result['state']=='completed'
    assert result['backup_due_at']==at+timedelta(days=35)


def test_worker_uses_all_configured_age_rules(ledger,monkeypatch,tmp_path):
    from app.identity_models import EmailChallenge
    from app.platform_backup_models import PlatformBackupJob
    db,tenant,operator,_=ledger
    journal=tmp_path/'journal'
    journal.mkdir(mode=0o700);(journal/'deployment-id').write_text('fixture-sweep')
    monkeypatch.setenv('CW_DELETION_JOURNAL_DIR',str(journal))
    monkeypatch.setenv('CW_DELETION_DEPLOYMENT_ID','fixture-sweep')
    root=tmp_path/'backups';root.mkdir()
    monkeypatch.setenv('CW_PLATFORM_BACKUP_ROOT',str(root))
    life.set_policy(life.RetentionPolicyIn(enabled=True,confirmed=True,expected_revision=0,
        reason='合成自动清理边界核对',backup_days=35,security_log_days=200,email_challenge_days=18),db,operator)
    at=datetime(2026,12,23)
    frozen=[]
    for days in (199,201):
        record=models.OperationLog(tenant_id=tenant.id,created_at=at-timedelta(days=days),
                                   path='/api/auth/login',method='POST',action_type='user',action='合成测试')
        db.add(record);frozen.append(record)
    for days in (17,19):
        db.add(EmailChallenge(email=f'fixture-{days}@example.invalid',purpose='verify',
                              token_digest=f'token-{days}',code_digest='fixture',ip_digest='fixture',
                              expires_at=at-timedelta(days=days)))
    for days in (34,36):
        local=root/f'fixture-{days}.cwb';local.write_bytes(b'synthetic-regression')
        db.add(PlatformBackupJob(id=f'{days:032x}',config_revision=1,actor='fixture',state='completed',created_at=at-timedelta(days=days),
                                 filename=local.name,local_path=str(local)))
    db.commit()
    life.tick(db,at)
    assert db.scalars(select(models.OperationLog.id)).all()==[frozen[0].id]
    assert db.scalars(select(EmailChallenge.email)).all()==['fixture-17@example.invalid']
    assert (root/'fixture-34.cwb').exists() and not (root/'fixture-36.cwb').exists()


@pytest.mark.parametrize(('submitted', 'expected_local', 'pending'), [
    ('2026-02-13T10:00', '2026-03-12T18:00', False),
    ('2026-09-19T10:00', '2026-10-15T18:00', False),
    ('2026-12-21T16:30', '2027-01-13T00:30', False),
    ('2026-12-22T00:30+08:00', '2027-01-13T00:30', False),
    ('2027-01-30T10:00', '2027-02-25T18:00', False),
    ('2027-09-25T10:00', '2027-10-20T18:00', False),
    ('2027-12-28T10:00', '2028-01-12T18:00', True),
])
def test_response_calendar_persistence(ledger, monkeypatch, submitted, expected_local, pending):
    db, _, user, _ = ledger
    user.is_super_admin = False
    payload = life.PrivacyRequestIn(scope='account', reason='本人申请核对账号数据', confirmed=True)
    monkeypatch.setattr(life, 'now', lambda: datetime.fromisoformat(submitted))
    result = life.request(payload, db, user)
    assert result['reply_calendar']['version'] == 'CN-2026-2027-v1'
    if pending:
        assert result['reply_due_at'] is None
        assert result['reply_calendar']['missing_year'] == 2028
        assert result['review_local_at'].startswith(expected_local)
    else:
        assert result['reply_calendar']['status'] == 'confirmed'
        assert result['reply_local_at'].startswith(expected_local)
    db.expire_all()
    monkeypatch.setattr(life, 'now', lambda: datetime(2030, 1, 1))
    assert life.request(payload, db, user) == result
    row = db.get(life.DataRequest, result['id'])
    row.evidence = {}
    db.commit()
    legacy = life.out(row)
    assert legacy['reply_calendar']['status'] == 'legacy'
    assert legacy['reply_due_at'] == row.reply_due_at
