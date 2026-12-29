"""合成账套：不把旧来源核对追认为入账同意，不跳过大额和自定义授权。"""
from types import SimpleNamespace
from decimal import Decimal
import pytest
from sqlalchemy import select
from fastapi import HTTPException
from app import models,auth_svc,transaction_review as review,voucher_approval as entry,transaction_service as tx
from app.transaction_router import router
from app.routers.workflow import router as wf_router
from app.tenant import set_current_tenant
from tests.test_transaction_review_workflow import assigned,decision
from tests.test_transaction_connections import connected
from tests.test_payments import ledger,keys,http_app


def source_review(assigned,continuing=False,consent=False):
    db,t,user,e,conn,emp,row,v=assigned
    review.request(db,v,user,emp.id);state=review.context(db,v,user)
    return review.decide(db,v,user,decision(state,continue_after_review=continuing,confirmed_posting=consent))


def test_defaults_are_idempotent_and_do_not_reenable_custom_disabled(assigned):
    db,t,u,e,c,emp,row,v=assigned
    custom=models.WorkflowDefinition(name='企业停用的自定义流程',biz_type='voucher',is_active=False,note='manual')
    db.add(custom);db.commit()
    assert entry.ensure_defaults(db)==1
    assert entry.ensure_defaults(db)==0
    assert not custom.is_active and custom.note=='manual'
    with pytest.raises(HTTPException,match='停用'):entry.definition(db,v)


def test_combined_explicit_consent_posts_once_and_keeps_both_audit_steps(assigned):
    db,t,u,e,c,emp,row,v=assigned
    result=source_review(assigned,True,True)
    assert result['continuation']['status']=='posted' and v.status=='posted'
    assert review.context(db,v,u)['reviewed'] and review.context(db,v,u)['entry_processing']['status']=='posted'
    inst=db.get(models.WorkflowInstance,v.workflow_instance_id)
    assert inst.status=='approved' and '复用' in inst.tasks[0].comment
    assert '来源核对单#' in inst.tasks[0].comment and tx.fingerprint(db,v)[:12] in inst.tasks[0].comment
    count=db.query(models.WorkflowInstance).count()
    assert entry.continue_entry(db,v,u,True,tx.fingerprint(db,v))['existing']
    assert db.query(models.WorkflowInstance).count()==count


def test_no_consent_only_submits_and_later_confirmation_reuses_same_pending_task(assigned):
    db,t,u,e,c,emp,row,v=assigned
    result=source_review(assigned,True,False)
    assert result['continuation']['status']=='pending_approval' and v.status=='draft'
    ident=v.workflow_instance_id;count=db.query(models.WorkflowInstance).count()
    answer=entry.continue_entry(db,v,u,True,tx.fingerprint(db,v));db.commit()
    assert answer['status']=='posted' and v.workflow_instance_id==ident
    assert db.query(models.WorkflowInstance).count()==count


def test_historical_source_review_never_posts_without_new_explicit_confirmation(assigned):
    db,t,u,e,c,emp,row,v=assigned
    source_review(assigned)
    assert v.status=='draft' and not v.workflow_instance_id
    entry.ensure_defaults(db);db.commit()
    assert v.status=='draft'  # 预设/升级不补办业务同意。
    assert entry.continue_entry(db,v,u,False,tx.fingerprint(db,v))['status']=='pending_approval'
    assert v.status=='draft'


def test_large_amount_keeps_management_authorization_even_if_same_person(assigned,monkeypatch):
    db,t,u,e,c,emp,row,v=assigned
    emp.role_type='management';tx.cfg.company(db).large_voucher_threshold=Decimal('1');db.commit()
    result=source_review(assigned,True,True)
    assert result['continuation']['status']=='pending_approval' and v.status=='draft'
    inst=db.get(models.WorkflowInstance,v.workflow_instance_id)
    assert inst.current_step_no==2
    tasks=list(db.scalars(select(models.WorkflowTask).where(models.WorkflowTask.instance_id==inst.id).order_by(models.WorkflowTask.step_no)))
    assert [x.result for x in tasks]==['approved','pending']
    # 再点连续办理也不代签后续管理授权。
    assert entry.continue_entry(db,v,u,True,tx.fingerprint(db,v))['status']=='pending_approval'
    db.commit()  # 直接服务调用由调用者提交；释放行锁后才开启独立HTTP会话。
    client=http_app((db,t,u,e),monkeypatch);client.app.include_router(wf_router)
    h={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    assert client.post('/api/workflow/tasks/'+str(tasks[1].id)+'/approve',headers=h,json={'comment':'合成大额管理授权'}).status_code==200
    db.expire_all();assert v.status=='posted'


def test_custom_flow_is_preserved_and_never_auto_reused(assigned):
    db,t,u,e,c,emp,row,v=assigned
    entry.ensure_defaults(db)
    d=models.WorkflowDefinition(name='企业特批流程',biz_type='voucher',is_active=True,note='custom')
    d.steps=[models.WorkflowStep(step_no=1,name='企业专门授权',approver_type='employee',approver_employee_id=emp.id)]
    db.add(d);db.commit()
    result=source_review(assigned,True,True)
    assert result['continuation']['status']=='pending_approval'
    assert v.status=='draft' and db.get(models.WorkflowInstance,v.workflow_instance_id).definition_id==d.id


def test_missing_accounting_approver_keeps_successful_source_review_and_no_orphan(assigned):
    db,t,u,e,c,emp,row,v=assigned
    # 当前核对人可以审核，但企业责任人未指定，不自动按首人兜底入账。
    company=tx.cfg.company(db);company.auditor_employee_id=None;company.auditor='';db.commit()
    result=source_review(assigned,True,True)
    assert result['reviewed'] and result['continuation']['status']=='needs_attention'
    assert row.reviewed_at and v.status=='draft' and not v.workflow_instance_id
    assert not db.scalar(select(models.WorkflowInstance.id).where(models.WorkflowInstance.biz_type=='voucher'))


def test_changed_fingerprint_or_foreign_voucher_cannot_continue(assigned,monkeypatch):
    db,t,u,e,c,emp,row,v=assigned;source_review(assigned)
    old=tx.fingerprint(db,v);v.note+='更改';db.commit()
    with pytest.raises(HTTPException):entry.continue_entry(db,v,u,True,old)
    db.rollback()
    client=http_app((db,t,u,e),monkeypatch);client.app.include_router(router)
    foreign=models.Tenant(name='合成其他企业',code='continuation-other',plan='trial',status='trial');db.add(foreign);db.flush()
    db.add(models.TenantMembership(user_id=u.id,tenant_id=foreign.id,is_tenant_admin=True));db.commit()
    h={'Authorization':'Bearer '+auth_svc.make_token(u.id,foreign.id)}
    assert client.post(f'/api/vouchers/{v.id}/transaction-review/continue',headers=h,json={'fingerprint':old,'confirmed_posting':True}).status_code==404


def test_pending_voucher_approval_rejects_different_actual_employee(assigned,monkeypatch):
    db,t,u,e,c,emp,row,v=assigned;source_review(assigned,True,False)
    task=db.scalar(select(models.WorkflowTask).where(models.WorkflowTask.instance_id==v.workflow_instance_id))
    other=models.User(username='not-assigned-accounting',password_hash=auth_svc.hash_password('synthetic-only'),is_active=True,is_super_admin=False)
    db.add(other);db.flush();db.add(models.TenantMembership(user_id=other.id,tenant_id=t.id,is_tenant_admin=True));db.commit()
    client=http_app((db,t,u,e),monkeypatch);client.app.include_router(wf_router)
    h={'Authorization':'Bearer '+auth_svc.make_token(other.id,t.id)}
    assert client.post(f'/api/workflow/tasks/{task.id}/approve',headers=h,json={'comment':'不能借页面员工名称代签'}).status_code==403
    db.expire_all();assert task.result=='pending' and v.status=='draft'


def test_http_historical_confirmation_is_explicit_and_idempotent(assigned,monkeypatch):
    db,t,u,e,c,emp,row,v=assigned;source_review(assigned)
    client=http_app((db,t,u,e),monkeypatch);client.app.include_router(router)
    h={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    url=f'/api/vouchers/{v.id}/transaction-review/continue'
    payload={'fingerprint':tx.fingerprint(db,v),'confirmed_posting':True}
    assert client.post(url,headers=h,json=payload).json()['status']=='posted'
    assert client.post(url,headers=h,json=payload).json()['existing']
    db.expire_all();assert v.status=='posted'


def test_backup47_remaps_entry_approval_and_cancels_unfinished_consent(assigned):
    import io,json,zipfile
    from app.routers import data_io
    db,t,u,e,c,emp,row,v=assigned;source_review(assigned,True,False)
    raw=data_io.build_backup_zip(db)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:payload=json.loads(archive.read('data.json'))
    assert payload['version']==52
    broken=next(w for w in payload['workflow_instances'] if w['biz_type']=='voucher');broken['biz_id']=999999
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        with pytest.raises(HTTPException):data_io._restore(db,archive,payload)
    db.rollback();assert v.workflow_instance_id
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:payload=json.loads(archive.read('data.json'))
    other=models.Tenant(name='合成占用ID账套',code='entry-restore-anchor',plan='trial',status='trial');db.add(other);db.commit()
    set_current_tenant(other.id)
    db.add(models.Voucher(voucher_no='ANCHOR',voucher_date=v.voucher_date,status='draft',total_debit=0,total_credit=0));db.commit()
    set_current_tenant(t.id)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:data_io._restore(db,archive,payload)
    db.expire_all()
    inst=db.scalar(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_type=='voucher'))
    restored=db.get(models.Voucher,inst.biz_id)
    assert inst.status=='cancelled' and restored.status=='draft' and not restored.workflow_instance_id
    from app.transaction_models import ExternalTransaction
    assert not db.scalar(select(ExternalTransaction)).reviewed_at


def test_changed_threshold_does_not_reuse_old_pending_financial_approval(assigned):
    db,t,u,e,c,emp,row,v=assigned;source_review(assigned,True,False)
    emp.role_type='management';tx.cfg.company(db).large_voucher_threshold=Decimal('1');db.commit()
    with pytest.raises(HTTPException,match='阈值'):entry.continue_entry(db,v,u,True,tx.fingerprint(db,v))
    db.rollback();assert v.status=='draft'


def test_defaults_stay_tenant_scoped_and_disabled_settings_are_preserved(assigned):
    db,t,u,e,c,emp,row,v=assigned;entry.ensure_defaults(db);db.commit()
    d=entry.definition(db,v);d.is_active=False;db.commit()
    other=models.Tenant(name='合成新账套',code='entry-preset-other',plan='trial',status='trial');db.add(other);db.commit()
    set_current_tenant(other.id);assert entry.ensure_defaults(db)==2;db.commit()
    assert len(list(db.scalars(select(models.WorkflowDefinition))))==2
    set_current_tenant(t.id);assert entry.ensure_defaults(db)==0 and not d.is_active


def test_explicit_cashier_position_cannot_be_reused_as_auditor(assigned):
    db,t,u,e,c,emp,row,v=assigned
    emp.position='财务审核兼出纳';db.commit()
    assert review.candidates(db)==[] and entry.resolve(db,'finance') is None


def test_ordinary_assigned_finance_account_needs_no_admin_or_direct_permission(assigned,monkeypatch):
    db,t,u,e,c,emp,row,v=assigned;review.request(db,v,u,emp.id)
    member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.user_id==u.id));member.is_tenant_admin=False;u._is_tenant_admin=False
    role=models.Role(name='普通财务入账审核');role.permissions=[models.RolePermission(perm=p) for p in ('voucher:view','approval:view','approval:approve')]
    u.roles=[role];db.commit()
    client=http_app((db,t,u,e),monkeypatch);client.app.include_router(router)
    h={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)};url=f'/api/vouchers/{v.id}/transaction-review'
    state=client.get(url,headers=h).json()
    response=client.post(url+'/decision',headers=h,json={'instance_id':state['instance_id'],'approved':True,'fingerprint':state['fingerprint'],'continue_after_review':True,'confirmed_posting':True})
    assert response.status_code==200 and response.json()['continuation']['status']=='posted'
    db.expire_all();assert v.status=='posted' and not auth_svc.user_has(u,'voucher','direct')


def test_posted_counterparty_correction_applies_only_after_approval(assigned):
    from app.routers.workflow import _act
    from app.voucher_corrections import submit_counterparty

    db, tenant, user, engine, connection, employee, row, voucher = assigned
    source_review(assigned, True, True)
    posting_instance = voucher.workflow_instance_id
    original_source_stamp = row.voucher_fingerprint
    original_source_review = (row.reviewed_at, row.reviewer_id)
    number = voucher.voucher_no
    amounts = [(e.account_id, e.debit, e.credit) for e in voucher.entries]
    count = db.query(models.Voucher).count()
    party = models.Customer(name='合成更正后的企业')
    db.add(party)
    db.commit()
    instance = submit_counterparty(db, voucher, user, party.id, '原发票抬头核对后补正')
    db.commit()
    assert voucher.customer_id is None
    assert instance.counterparty_change['new_name'] == party.name
    with pytest.raises(HTTPException, match='已有待审批'):
        submit_counterparty(db, voucher, user, party.id, '重复申请应当被阻止')
    db.rollback()
    _act(instance.tasks[0].id, True, '已经核对往来单位依据', db, user)
    db.refresh(voucher)
    assert voucher.customer_id == party.id
    assert voucher.workflow_instance_id == posting_instance
    assert voucher.status == 'posted' and voucher.voucher_no == number
    assert [(e.account_id, e.debit, e.credit) for e in voucher.entries] == amounts
    assert db.query(models.Voucher).count() == count
    assert instance.counterparty_change['previous_source_fingerprint'] == original_source_stamp
    assert (row.reviewed_at, row.reviewer_id) == original_source_review
    tx.ensure_postable(db, voucher)


def test_counterparty_backup_restores_history_and_does_not_resume_pending_approval(assigned):
    import io
    import json
    import zipfile
    from app.routers import data_io
    from app.voucher_corrections import COUNTERPARTY_CHANGE, submit_counterparty

    db, _, user, _, _, _, _, voucher = assigned
    source_review(assigned, True, True)
    party = models.Customer(name='用于恢复验证的合成企业')
    db.add(party)
    db.commit()
    submit_counterparty(db, voucher, user, party.id, '申请中往来单位更正备份')
    db.commit()
    with zipfile.ZipFile(io.BytesIO(data_io.build_backup_zip(db))) as archive:
        payload = json.loads(archive.read('data.json'))
        data_io._restore(db, archive, payload)
    db.expire_all()
    restored = db.scalar(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_type == COUNTERPARTY_CHANGE))
    original = db.get(models.Voucher, restored.biz_id)
    target = db.get(models.Customer, restored.counterparty_change['new_id'])
    assert restored.status == 'cancelled' and target.name == '用于恢复验证的合成企业'
    assert original.status == 'posted' and original.customer_id is None


def test_paid_order_approval_requires_explicit_review_and_reason(assigned, monkeypatch):
    from app import intake_guard

    db, tenant, user, engine, _, _, _, voucher = assigned
    source_review(assigned, True, False)
    task = db.scalar(select(models.WorkflowTask).where(models.WorkflowTask.instance_id == voucher.workflow_instance_id))
    url = f"/api/workflow/tasks/{task.id}/approve"
    marker = "核对电商订单实际付款人和结算归属"
    monkeypatch.setattr(intake_guard, "pending_order_review", lambda db, voucher: marker)
    client = http_app((db, tenant, user, engine), monkeypatch)
    client.app.include_router(wf_router)
    headers = {"Authorization": "Bearer " + auth_svc.make_token(user.id, tenant.id)}
    assert client.post(url, headers=headers, json={"comment": "已核对"}).status_code == 422
    assert client.post(url, headers=headers, json={"confirmed_paid_order": True}).status_code == 422
    db.expire_all()
    assert task.result == "pending" and voucher.status == "draft"
    approved = client.post(url, headers=headers, json={
        "confirmed_paid_order": True, "comment": "合成测试已核对付款人及结算凭据",
    })
    assert approved.status_code == 200, approved.text
    assert approved.json()["paid_order_review"] == marker
    db.expire_all()
    assert "已核对电商订单付款人、用途与结算归属" in task.comment
