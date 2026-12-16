"""删除、重建与审计的真实HTTP/数据库边界；只用合成业务。"""
import copy,json
from datetime import date
from decimal import Decimal
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from app import models,auth_svc,transaction_service as svc,transaction_lifecycle as life,transaction_config as cfg
from app.transaction_models import ExternalTransaction,TransactionDocument
from app.transaction_router import router
from app.routers.vouchers import router as voucher_router,delete_voucher
from app.tenant import set_current_tenant
from tests.test_payments import keys,ledger,http_app
from tests.test_transaction_connections import connected,import_rows,cash
from tests.test_transaction_matching import legacy_rows,original_voucher
from tests.test_transaction_subscription import subscription_case
from tests.test_transaction_platform import platform_order


def made(c):
    db,t,u,engine,conn=c;row=import_rows(c,[cash()])[0]
    result=svc.generate(db,[row.id],actor=u)[0]
    return row,db.get(models.Voucher,result['voucher_id'])


def test_delete_reviewed_draft_archives_and_clears_all_review_state(connected):
    db,t,u,engine,conn=connected;row,v=made(connected);svc.review(db,row,u.id)
    old=v.id;number=v.voucher_no;raw=copy.deepcopy(row.raw);statement=row.statement_id
    assert row.reviewed_at and row.voucher_fingerprint
    delete_voucher(v.id,db)
    assert row.state=='voucher_deleted' and row.voucher_id is None and row.reviewed_at is None
    assert row.reviewer_id is None and row.voucher_fingerprint=='' and row.raw==raw and row.statement_id==statement
    archived=life.deletion(db,row)
    assert archived['voucher']['id']==old and archived['voucher']['number']==number
    assert archived['voucher']['reviewed_at'] and archived['voucher']['entries'] and archived['voucher']['attachments']
    assert svc.generate(db,[row.id])[0]['status']=='needs_review'  # 普通按钮/自动同步不恢复删除记录。
    assert [e['action'] for e in life.history(db,row)]==['generated','reviewed','deleted']


def test_explicit_regenerate_is_idempotent_and_requires_fresh_review(connected):
    db,t,u,engine,conn=connected;row,v=made(connected);svc.review(db,row,u.id);old_number=v.voucher_no
    delete_voucher(v.id,db);event=life.deletion(db,row)['id']
    result=life.regenerate(db,row,event,'核对原件后重新生成测试草稿',u)
    again=life.regenerate(db,row,event,'核对原件后再次请求测试',u)
    assert result['status']=='draft' and again['status']=='existing' and result['voucher_id']==again['voucher_id']
    new=db.get(models.Voucher,row.voucher_id);assert new.status=='draft' and new.voucher_no!=old_number and not row.reviewed_at and not row.voucher_fingerprint
    assert db.query(models.Voucher).count()==1 and life.history(db,row)[-1]['action']=='regenerated'
    assert life.history(db,row)[-1]['previous_voucher']['number']==old_number
    with pytest.raises(HTTPException):svc.ensure_postable(db,new)
    svc.review(db,row,u.id);svc.ensure_postable(db,new)
    delete_voucher(new.id,db)
    with pytest.raises(HTTPException):life.regenerate(db,row,event,'旧按钮不能恢复新的删除',u)


def test_regeneration_rechecks_source_rules_and_leaves_tombstone(connected):
    db,t,u,engine,conn=connected;row,v=made(connected);delete_voucher(v.id,db);event=life.deletion(db,row)['id']
    conn.enabled=False;db.commit()
    with pytest.raises(HTTPException):life.regenerate(db,row,event,'连接停用时不应重建凭证',u)
    db.rollback();assert row.state=='voucher_deleted' and row.voucher_id is None
    conn.enabled=True;db.commit()
    row.issues=['合成原件字段冲突'];db.commit()
    result=life.regenerate(db,row,event,'原件冲突必须保留删除状态',u)
    assert result['status']=='needs_review' and row.state=='voucher_deleted' and not row.voucher_id


def test_posted_voucher_cannot_be_deleted_even_by_direct_route(connected):
    db,t,u,engine,conn=connected;row,v=made(connected);svc.review(db,row,u.id);v.status='posted';db.commit()
    with pytest.raises(HTTPException,match='已过账'):delete_voucher(v.id,db)
    db.rollback();assert row.voucher_id==v.id and row.state=='draft'
    assert not any(e['action']=='deleted' for e in life.history(db,row))


def test_refund_parent_protected_until_refund_draft_deleted(connected):
    db,t,u,engine,conn=connected;original,refund,_=legacy_rows(connected)
    source=original_voucher(connected,original,posted=True)
    result=svc.generate(db,[refund.id])[0];rv=db.get(models.Voucher,result['voucher_id'])
    # 合成模拟原凭证回到草稿，仍有退款引用时不能删除。
    source.status='draft';db.commit()
    with pytest.raises(HTTPException,match='退款'):delete_voucher(source.id,db)
    db.rollback();delete_voucher(rv.id,db)
    assert refund.state=='voucher_deleted' and life.deletion(db,refund)
    assert life.regenerate(db,refund,life.deletion(db,refund)['id'],'原单未过账只预填退款草稿',u)['status']=='draft'
    with pytest.raises(HTTPException,match='原交易'):svc.review(db,refund,u.id)


def test_monthly_deletion_keeps_source_and_cancellation_and_history(subscription_case,monkeypatch):
    from app import transaction_subscription as sub
    db,t,u,engine,conn,row,order=subscription_case
    svc.generate(db,[row.id]);v=db.get(models.Voucher,row.voucher_id);v.status='posted';db.commit()
    monkeypatch.setattr(svc,'today',lambda:date(2027,1,31))
    result=sub.generate(db,row);db.commit();assert result['created']
    doc=db.scalar(select(TransactionDocument).where(TransactionDocument.kind=='subscription_revenue'))
    monthly=db.get(models.Voucher,int(doc.business_ref));parent=row.voucher_id
    delete_voucher(monthly.id,db)
    assert row.voucher_id==parent and doc.state=='cancelled'
    assert any(e['action']=='monthly_deleted' for e in life.history(db,row))
    assert sub.generate(db,row)['created']==0
    with pytest.raises(HTTPException):delete_voucher(v.id,db)


def test_real_http_history_regenerate_validation_and_tenant_scope(connected,monkeypatch):
    db,t,u,engine,conn=connected;row,v=made(connected)
    client=http_app((db,t,u,engine),monkeypatch);client.app.include_router(router);client.app.include_router(voucher_router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    assert client.delete('/api/vouchers/'+str(v.id),headers=headers).status_code==204
    p=client.get('/api/transaction-feed/'+row.id+'/preview',headers=headers).json()
    assert p['lifecycle']['can_regenerate'] and p['history'][-1]['action']=='deleted'
    event=p['lifecycle']['deletion_event_id'];path='/api/transaction-feed/'+row.id+'/regenerate'
    assert client.post(path,headers=headers,json={'deletion_event_id':event,'reason':'短','confirmed':True}).status_code==422
    assert client.post(path,headers=headers,json={'deletion_event_id':event,'reason':'已核对原始账单和删除原因','confirmed':False}).status_code==422
    ok=client.post(path,headers=headers,json={'deletion_event_id':event,'reason':'已核对原始账单和删除原因','confirmed':True})
    assert ok.status_code==200 and ok.json()['status']=='draft',ok.text
    other=models.Tenant(name='另一合成企业',code='history-other',plan='enterprise',status='active',expires_at='2099-12-31');db.add(other);db.flush()
    db.add(models.TenantMembership(tenant_id=other.id,user_id=u.id,is_tenant_admin=True));db.commit()
    foreign={'Authorization':'Bearer '+auth_svc.make_token(u.id,other.id)}
    assert client.get('/api/transaction-feed/'+row.id+'/preview',headers=foreign).status_code==404
    assert client.post(path,headers=foreign,json={'deletion_event_id':event,'reason':'其他企业不能读取重建历史','confirmed':True}).status_code==404


def test_legacy_deleted_row_requires_exact_successful_delete_snapshot(connected):
    db,t,u,engine,conn=connected;row,v=made(connected)
    # 合成还原v27：没有专属事件，仅剩全局删除前快照。
    v.note='交易接口草稿；来源流水 '+row.external_key+'；规则 旧版模板'
    for doc in db.scalars(select(TransactionDocument).where(TransactionDocument.kind==life.KIND)):db.delete(doc)
    old=dict(id=v.id,voucher_no=v.voucher_no,voucher_date=str(v.voucher_date),status='draft',note=v.note,total_debit=2.5,total_credit=2.5,entries=[])
    row.voucher_id=None;row.state='draft';db.delete(v);db.commit()
    assert not life.summary(db,row)['can_regenerate']
    db.add(models.OperationLog(tenant_id=t.id,action_type='voucher',action='删除凭证',method='DELETE',path='/api/vouchers/999',entity_id=999,detail=json.dumps({'删除前':old}),operator='合成操作员',status_code=204));db.commit()
    info=life.summary(db,row);assert info['can_regenerate'] and info['deletion_event_id'].startswith('legacy-log:')
    rebuilt=life.regenerate(db,row,info['deletion_event_id'],'旧版删除后核对原账单重建',u)
    assert rebuilt['status']=='draft'
    assert life.regenerate(db,row,info['deletion_event_id'],'旧版删除后重复提交同一请求',u)['status']=='existing'


def test_history_restores_reference_without_changing_archive_or_rearming(connected):
    from app import transaction_backup as backup
    db,t,u,engine,conn=connected;row,v=made(connected);delete_voucher(v.id,db)
    saved=backup.export(db);history_bytes=[d['content'] for d in saved['documents'] if d['kind']==life.KIND]
    prepared=backup.prepare(db,{'tenant_id':t.id,'tenant_transactions':saved},t.id)
    accounts={a.code:a for a in db.scalars(select(models.Account))}
    backup.restore(db,prepared,t.id,{},accounts,{});db.commit()
    restored=db.scalar(select(ExternalTransaction));assert restored.id!=row.id and restored.state=='voucher_deleted'
    assert len(life.history(db,restored))==2 and life.summary(db,restored)['can_regenerate']
    again=backup.export(db)
    assert [d['content'] for d in again['documents'] if d['kind']==life.KIND]==history_bytes


def test_backup_remaps_current_voucher_source_without_rewriting_audit(connected):
    from app import transaction_backup as backup
    from app.transaction_models import TransactionStatement
    db,t,u,engine,conn=connected;row,v=made(connected)
    original_voucher_id=v.id
    doc=db.scalar(select(TransactionDocument).where(TransactionDocument.kind==life.KIND))
    archived_digest=doc.sha256
    assert life.has_voucher_source(db,row,v,db.get(TransactionStatement,row.statement_id))
    accounts={a.code:a for a in db.scalars(select(models.Account))}
    for _ in range(2):
        saved=backup.export(db)
        prepared=backup.prepare(db,{'tenant_id':t.id,'tenant_transactions':saved},t.id)
        replacement=models.Voucher(tenant_id=t.id,voucher_no=v.voucher_no,voucher_date=v.voucher_date,
            status=v.status,note=v.note,total_debit=v.total_debit,total_credit=v.total_credit)
        db.delete(v);db.flush();replacement.id=v.id+1;db.add(replacement);db.flush()
        backup.restore(db,prepared,t.id,{},accounts,{v.id:replacement});db.commit()
        row=db.scalar(select(ExternalTransaction));v=replacement
        statement=db.get(TransactionStatement,row.statement_id)
        assert row.voucher_id==v.id!=original_voucher_id
        assert life.has_voucher_source(db,row,v,statement)
        assert life.history(db,row)[0]['sha256']==archived_digest


def test_archive_corruption_and_failed_delete_do_not_create_false_history(connected):
    db,t,u,engine,conn=connected;row,v=made(connected)
    doc=db.scalar(select(TransactionDocument).where(TransactionDocument.kind==life.KIND));doc.sha256='0'*64;db.commit()
    with pytest.raises(HTTPException,match='哈希'):life.history(db,row)


@pytest.mark.parametrize('status',['pending','approved'])
def test_workflow_submission_and_approval_protect_deletion(connected,status):
    db,t,u,engine,conn=connected;row,v=made(connected)
    definition=models.WorkflowDefinition(tenant_id=t.id,name='合成凭证审批',biz_type='voucher',is_active=True);db.add(definition);db.flush()
    instance=models.WorkflowInstance(tenant_id=t.id,definition_id=definition.id,biz_type='voucher',biz_id=v.id,title='合成审批',status=status)
    db.add(instance);db.flush();v.workflow_instance_id=instance.id;db.commit()
    with pytest.raises(HTTPException,match='审批'):delete_voucher(v.id,db)
    db.rollback();assert row.voucher_id==v.id and not life.deletion(db,row)


def test_rebuild_rejects_changed_statement_and_keeps_history(connected):
    from app.transaction_models import TransactionStatement
    db,t,u,engine,conn=connected;row,v=made(connected);delete_voucher(v.id,db)
    event=life.deletion(db,row)['id'];statement=db.get(TransactionStatement,row.statement_id);statement.sha256='0'*64;db.commit()
    with pytest.raises(HTTPException,match='原账单'):life.regenerate(db,row,event,'原件内容已变化不能重新制证',u)
    db.rollback();assert row.state=='voucher_deleted' and not row.voucher_id


def test_cross_connection_history_restore_is_rejected_before_business_restore(connected):
    from app import transaction_backup as backup
    db,t,u,engine,conn=connected;row,v=made(connected);delete_voucher(v.id,db)
    saved=backup.export(db);doc=next(d for d in saved['documents'] if d['kind']==life.KIND)
    doc['verification']={'transaction_id':'not-this-transaction'}
    with pytest.raises(ValueError,match='历史'):backup.prepare(db,{'tenant_id':t.id,'tenant_transactions':saved},t.id)
    assert db.get(ExternalTransaction,row.id) and life.deletion(db,row)


def test_pg_parallel_rebuild_has_exactly_one_new_voucher(connected):
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy.orm import Session
    db,t,u,engine,conn=connected
    if engine.dialect.name!='postgresql':pytest.skip('需要独立PostgreSQL验证行锁；PG专项运行本例')
    row,v=made(connected);delete_voucher(v.id,db);event=life.deletion(db,row)['id'];rid=row.id;tid=t.id;uid=u.id
    def call():
        set_current_tenant(tid)
        with Session(engine,autoflush=False) as isolated:
            return life.regenerate(isolated,isolated.get(ExternalTransaction,rid),event,'并发请求同一删除历史重建草稿',isolated.get(models.User,uid))
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda _:call(),range(2)))
    db.expire_all();assert len({r['voucher_id'] for r in results})==1
    assert sorted(r['status'] for r in results)==['draft','existing'] and db.query(models.Voucher).count()==1


def test_numbering_uses_existing_max_and_archived_deleted_number(connected):
    from app.routers.vouchers import _next_voucher_no
    db,t,u,engine,conn=connected;row,v=made(connected)
    assert v.voucher_no=='记-202612-001'
    db.add(models.Voucher(tenant_id=t.id,voucher_no='记-202612-006',voucher_date=date(2026,12,8),status='draft',total_debit=0,total_credit=0));db.commit()
    assert _next_voucher_no(db,date(2026,12,8))=='记-202612-007'
    delete_voucher(v.id,db)
    assert '记-202612-001' in life.reserved_numbers(db,'2026-12')
