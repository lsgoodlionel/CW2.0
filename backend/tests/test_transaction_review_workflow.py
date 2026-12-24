"""交易复核指派以真实账号绑定为准；来源审核不自动过账。"""
from types import SimpleNamespace
from sqlalchemy import select
from fastapi import HTTPException
import pytest
from app import models,schemas,auth_svc,transaction_service as svc,transaction_review as flow
from app.transaction_models import ExternalTransaction
from app.transaction_router import router
from app.routers import data_io
from app.tenant import set_current_tenant
from tests.test_transaction_connections import connected,cash,import_rows
from tests.test_payments import ledger,keys,http_app


@pytest.fixture
def assigned(connected):
    db,t,user,engine,conn=connected
    emp=models.Employee(employee_no='REVIEW_1',name='合成审核甲',status='active',position='财务审核')
    db.add(emp);db.flush()
    member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.user_id==user.id))
    member.employee_id=emp.id;user.employee_id=emp.id;user._is_tenant_admin=True
    owner=db.scalar(select(models.CompanyInfo));owner.auditor_employee_id=emp.id;owner.auditor=emp.name
    db.commit()
    row=import_rows(connected,[cash()])[0];svc.generate(db,[row.id]);voucher=db.get(models.Voucher,row.voucher_id)
    return db,t,user,engine,conn,emp,row,voucher


def decision(state,approved=True,**kwargs):
    return SimpleNamespace(instance_id=state['instance_id'],approved=approved,fingerprint=state['fingerprint'],confirmed_sales_treatment=False,comment='合成原件和分录已核对',**kwargs)


def test_assigned_review_is_idempotent_bound_to_real_employee_and_never_posts(assigned):
    db,t,user,e,conn,emp,row,v=assigned
    initial=flow.context(db,v,user);assert initial['default_reviewer_id']==emp.id and not initial['reviewed']
    result=flow.request(db,v,user)
    assert flow.request(db,v,user)['existing'] and result['instance_id']==flow.pending(db,v.id).id
    state=flow.context(db,v,user);assert state['can_decide']
    with pytest.raises(HTTPException,match='指定人员'):svc.review(db,row,user.id)
    flow.decide(db,v,user,decision(state))
    assert row.reviewed_at and v.status=='draft' and v.workflow_instance_id is None
    assert flow.pending(db,v.id) is None and flow.context(db,v,user)['reviewed']
    svc.ensure_postable(db,v)
    assert flow.decide(db,v,user,decision(state))['existing']
    v.entries[0].summary+='已修改';db.commit()
    assert not flow.decide(db,v,user,decision(state))['reviewed']


def test_stale_version_or_wrong_employee_cannot_review(assigned):
    db,t,user,e,conn,emp,row,v=assigned;flow.request(db,v,user)
    state=flow.context(db,v,user)
    other=models.User(username='other-review',password_hash=auth_svc.hash_password('synthetic-only'),is_active=True,is_super_admin=False)
    db.add(other);db.flush();db.add(models.TenantMembership(user_id=other.id,tenant_id=t.id,is_tenant_admin=True));db.commit();other._is_tenant_admin=True
    with pytest.raises(HTTPException,match='指派'):flow.decide(db,v,other,decision(state))
    v.entries[0].summary+='已修改';db.commit()
    with pytest.raises(HTTPException,match='发生变化'):flow.decide(db,v,user,decision(state))
    db.rollback();assert row.reviewed_at is None and flow.pending(db,v.id)


def test_assignment_requires_active_finance_position_and_local_user(assigned):
    db,t,user,e,conn,emp,row,v=assigned
    emp.position='销售';db.commit()
    assert flow.context(db,v,user)['reviewers']==[]
    with pytest.raises(HTTPException,match='人员与审批'):flow.request(db,v,user,emp.id)
    assert not flow.pending(db,v.id)


def test_pending_request_blocks_delete_and_generic_approval_and_can_reject(assigned):
    from app.transaction_lifecycle import before_delete
    from app.routers.workflow import _act,delete_instance,reassign_task
    db,t,user,e,conn,emp,row,v=assigned;flow.request(db,v,user);state=flow.context(db,v,user)
    inst=flow.pending(db,v.id);task=inst.tasks[0]
    with pytest.raises(HTTPException,match='撤销'):before_delete(db,v,user)
    with pytest.raises(HTTPException,match='交易核对页'):_act(task.id,True,'不可绕开',db)
    with pytest.raises(HTTPException,match='不直接删除'):delete_instance(inst.id,db)
    with pytest.raises(HTTPException,match='重新指派'):reassign_task(task.id,schemas.TaskReassign(employee_id=emp.id),db)
    flow.decide(db,v,user,decision(state,False))
    assert inst.status=='rejected' and v.status=='draft' and row.reviewed_at is None


def test_http_review_link_auth_and_saved_draft_invalidation(assigned,monkeypatch):
    from app.routers.vouchers import router as vouchers
    db,t,user,e,conn,emp,row,v=assigned;client=http_app((db,t,user,e),monkeypatch)
    client.app.include_router(router);client.app.include_router(vouchers)
    headers={'Authorization':'Bearer '+auth_svc.make_token(user.id,t.id)}
    url=f'/api/vouchers/{v.id}/transaction-review'
    response=client.get(url,headers=headers);assert response.status_code==200
    assert str(v.id) in response.json()['review_href']
    assert client.post(url+'/request',headers=headers,json={}).status_code==200
    state=client.get(url,headers=headers).json()
    assert client.post(url+'/decision',headers=headers,json={'instance_id':state['instance_id'],'approved':True,'fingerprint':state['fingerprint']}).status_code==200
    db.expire_all()
    data=client.get('/api/vouchers/'+str(v.id),headers=headers).json()
    assert data['transaction_review_href']==state['review_href']
    payload={k:data[k] for k in ('voucher_no','voucher_date','note','customer_id','status','required_attachment_kinds')}
    payload['entries']=[{k:en[k] for k in ('summary','account_id','sub_account','debit','credit')} for en in data['entries']]
    assert client.put('/api/vouchers/'+str(v.id),headers=headers,json=payload).status_code==200
    db.expire_all()
    assert row.reviewed_at  # 无修改保存不重置有效复核。
    payload['note']+='修改草稿'
    assert client.put('/api/vouchers/'+str(v.id),headers=headers,json=payload).status_code==200
    db.expire_all()
    assert row.reviewed_at is None and v.status=='draft'
    assert not client.get(url,headers=headers).json()['reviewed']


def test_refund_review_task_keeps_original_posting_dependency(assigned):
    from tests.test_transaction_matching import original_voucher
    db,t,user,e,conn,emp,fee,v=assigned
    import_rows((db,t,user,e,conn),[cash(account_log_id='REVIEW_ORIGINAL',alipay_order_no='ORIG_REVIEW',type='交易',direction='in',trans_amount='5')])
    original=db.scalar(select(ExternalTransaction).where(ExternalTransaction.external_key=='ledger:REVIEW_ORIGINAL'))
    original_voucher((db,t,user,e,conn),original,posted=False)
    import_rows((db,t,user,e,conn),[cash(account_log_id='REVIEW_REFUND',alipay_order_no='REFUND_REVIEW',orig_trade_no=original.transaction_no,type='退款',direction='out',trans_amount='5')])
    refund=db.scalar(select(ExternalTransaction).where(ExternalTransaction.external_key=='ledger:REVIEW_REFUND'))
    svc.generate(db,[refund.id]);rv=db.get(models.Voucher,refund.voucher_id);flow.request(db,rv,user)
    state=flow.context(db,rv,user);assert state['issues'] and '原交易' in ''.join(state['issues'])
    with pytest.raises(HTTPException,match='原交易'):flow.decide(db,rv,user,decision(state))
    db.rollback();assert refund.reviewed_at is None and rv.status=='draft' and flow.pending(db,rv.id)


def test_cancelled_or_rejected_task_history_is_not_rebound_on_voucher_delete(assigned):
    from app.routers.vouchers import delete_voucher
    db,t,user,e,conn,emp,row,v=assigned;flow.request(db,v,user);state=flow.context(db,v,user)
    inst=flow.pending(db,v.id);flow.decide(db,v,user,decision(state,False))
    delete_voucher(v.id,db)
    assert inst.biz_id is None and inst.status=='rejected' and inst.tasks[0].comment


def test_same_tenant_membership_and_current_position_are_required_at_decision(assigned):
    db,t,user,e,conn,emp,row,v=assigned;flow.request(db,v,user);state=flow.context(db,v,user)
    emp.status='inactive';db.commit()
    with pytest.raises(HTTPException,match='指派'):flow.decide(db,v,user,decision(state))
    emp.status='active';db.scalar(select(models.TenantMembership).where(models.TenantMembership.user_id==user.id)).is_active=False;db.commit()
    with pytest.raises(HTTPException,match='指派'):flow.decide(db,v,user,decision(state))
    assert row.reviewed_at is None


def test_http_other_tenant_and_unbound_employee_cannot_access_or_decide(assigned,monkeypatch):
    db,t,user,e,conn,emp,row,v=assigned;client=http_app((db,t,user,e),monkeypatch);client.app.include_router(router)
    other=models.Tenant(name='另一合成企业',code='review-other',plan='enterprise',status='active',expires_at='2099-12-31');db.add(other);db.flush()
    db.add(models.TenantMembership(tenant_id=other.id,user_id=user.id,is_tenant_admin=True));db.commit()
    foreign={'Authorization':'Bearer '+auth_svc.make_token(user.id,other.id)}
    url=f'/api/vouchers/{v.id}/transaction-review'
    assert client.get(url,headers=foreign).status_code==404
    assert client.post(url+'/request',headers=foreign,json={}).status_code==404
    assert client.post(url+'/decision',headers=foreign,json={'instance_id':1,'approved':True}).status_code==404


def test_backup_remaps_review_voucher_and_cancels_pending_after_restore(assigned):
    import io,json,zipfile
    db,t,user,e,conn,emp,row,v=assigned;flow.request(db,v,user)
    raw=data_io.build_backup_zip(db)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:payload=json.loads(archive.read('data.json'))
    assert payload['version']==52
    # 验证预检拒绝孤立核对引用；不在无效输入时清空现有数据。
    item=next(w for w in payload['workflow_instances'] if w['biz_type']==flow.BIZ);item['biz_id']=999999
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        with pytest.raises(HTTPException):data_io._restore(db,archive,payload)
    db.rollback();assert flow.pending(db,v.id)
    old_id=v.id
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:payload=json.loads(archive.read('data.json'))
    other=models.Tenant(name='保留ID的其他账套',code='restore-anchor',plan='enterprise',status='active');db.add(other);db.commit()
    set_current_tenant(other.id)
    anchor=models.Voucher(voucher_no='ANCHOR',voucher_date=v.voucher_date,status='draft',total_debit=0,total_credit=0);db.add(anchor);db.commit()
    set_current_tenant(t.id)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:data_io._restore(db,archive,payload)
    db.expire_all()
    restored=db.scalar(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_type==flow.BIZ))
    source=db.scalar(select(ExternalTransaction))
    assert restored.status=='cancelled' and restored.biz_id==source.voucher_id and restored.biz_id!=old_id
    assert source.reviewed_at is None


def test_pg_concurrent_requests_create_exactly_one_review_task(assigned):
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy.orm import Session
    db,t,user,engine,conn,emp,row,v=assigned
    if engine.dialect.name!='postgresql':pytest.skip('requires dedicated PostgreSQL test database')
    tid,uid,vid=t.id,user.id,v.id;db.commit()
    def run(_):
        set_current_tenant(tid)
        try:
            with Session(engine,autoflush=False,expire_on_commit=False) as session:
                actor=session.get(models.User,uid);actor._is_tenant_admin=True
                return flow.request(session,session.get(models.Voucher,vid),actor)['instance_id']
        finally:set_current_tenant(None)
    with ThreadPoolExecutor(max_workers=2) as executor:ids=list(executor.map(run,range(2)))
    assert ids[0]==ids[1]
    assert len(list(db.scalars(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_type==flow.BIZ))))==1


def test_private_local_admin_can_review_but_saas_platform_operator_cannot(assigned,monkeypatch):
    from app.config import settings
    db,t,user,e,conn,emp,row,v=assigned
    user.is_super_admin=True;db.commit()
    assert flow.employee_for(db,user) is None and flow.candidates(db)==[]
    monkeypatch.setattr(settings,'deploy_mode','private')
    assert flow.employee_for(db,user).id==emp.id and flow.candidates(db)[0]['id']==emp.id
    flow.request(db,v,user);state=flow.context(db,v,user)
    assert state['can_decide'];flow.decide(db,v,user,decision(state))
    assert row.reviewed_at and v.status=='draft'


def test_ordinary_finance_reviewer_uses_existing_permission_catalog(assigned,monkeypatch):
    db,t,user,e,conn,emp,row,v=assigned
    flow.request(db,v,user)
    member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.user_id==user.id))
    member.is_tenant_admin=False;user._is_tenant_admin=False
    role=models.Role(name='合成财务审核员')
    role.permissions=[models.RolePermission(perm=p) for p in ('voucher:view','approval:view','approval:approve')]
    user.roles=[role];db.commit()
    assert 'approve' not in auth_svc.MODULE_ACTIONS['voucher']
    state=flow.context(db,v,user)
    assert state['can_decide'] and flow.candidates(db)[0]['id']==emp.id
    client=http_app((db,t,user,e),monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(user.id,t.id)}
    assert client.get('/api/transaction-review/tasks',headers=headers).status_code==200
    url=f'/api/vouchers/{v.id}/transaction-review'
    assert client.post(url+'/request',headers=headers,json={}).status_code==403
    assert client.post(url+'/decision',headers=headers,json={'instance_id':state['instance_id'],'approved':True,'fingerprint':state['fingerprint']}).status_code==200
    db.expire_all()
    assert row.reviewed_at and v.status=='draft'
    other=models.Tenant(name='合成隔离企业',code='review-other-permissions',plan='trial',status='trial')
    db.add(other);db.flush()
    foreign=models.Role(tenant_id=other.id,name='其他企业删除权')
    foreign.permissions=[models.RolePermission(tenant_id=other.id,perm='voucher:delete')]
    db.add(foreign);db.flush()
    db.add(models.UserRole(tenant_id=other.id,user_id=user.id,role_id=foreign.id));db.commit()
    assert client.delete('/api/vouchers/'+str(v.id),headers=headers).status_code==403
    role.permissions=[p for p in role.permissions if p.perm!='approval:view'];db.commit()
    assert not flow.reviewer_permissions(user) and flow.candidates(db)==[]


def test_legacy_endpoint_cannot_self_review_without_assigned_task(assigned,monkeypatch):
    db,t,user,e,conn,emp,row,v=assigned
    member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.user_id==user.id))
    member.is_tenant_admin=False;user._is_tenant_admin=False
    role=models.Role(name='合成仅录入员')
    role.permissions=[models.RolePermission(perm=p) for p in ('voucher:view','voucher:create','voucher:edit')]
    user.roles=[role];db.commit()
    client=http_app((db,t,user,e),monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(user.id,t.id)}
    response=client.post('/api/transaction-feed/'+row.id+'/review',headers=headers)
    assert response.status_code==409 and '/approvals?review_voucher_id='+str(v.id) in response.json()['detail']
    db.expire_all()
    assert row.reviewed_at is None and row.voucher_fingerprint=='' and not flow.pending(db,v.id)
    assert not flow.context(db,v,user)['reviewed']
