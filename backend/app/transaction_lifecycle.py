"""交易凭证生命周期：同事务留存不可覆盖的业务快照，删除后仅显式重建。"""
import json
import uuid
from decimal import Decimal
from pathlib import Path
from fastapi import HTTPException
from sqlalchemy import select,or_
from . import models
from .tenant import get_current_tenant, tenant_get
from .transaction_models import ExternalTransaction, TransactionDocument, TransactionStatement

KIND = 'voucher_history'
LABELS = {'generated':'生成草稿','reviewed':'复核交易来源','deleted':'删除凭证',
          'regenerated':'重新生成草稿','monthly_deleted':'删除订阅分月草稿','summary_updated':'更新系统摘要','amend_requested':'撤回修改','customer_confirmed':'确认企业客户'}


def has_voucher_source(db, row, voucher, statement):
    """核对系统生成的凭证与本笔资金的归属，兼容留痕上线前的系统原件。"""
    from .config import settings
    from .transaction_service import digest, evidence_blob
    if (voucher.tenant_id!=row.tenant_id or voucher.id!=row.voucher_id or not statement
        or statement.tenant_id!=row.tenant_id or statement.connection_id!=row.connection_id
        or statement.id!=row.statement_id or digest(statement.content)!=statement.sha256):
        return False
    docs=db.scalars(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,
        TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind==KIND,
        TransactionDocument.business_ref==row.id,TransactionDocument.state=='ready'))
    matched=False
    for doc in docs:
        if digest(doc.content)!=doc.sha256:return False
        try:
            event=json.loads(doc.content)
            source=(event['transaction_id'],event['connection_id'],event['voucher']['id'])
            current=(row.id,row.connection_id,voucher.id)
            restored=doc.verification.get('restored_source')
            bound=source==current or (restored and restored['archived']==list(source) and restored['current']==list(current))
            if (bound and doc.verification.get('transaction_id')==row.id and event['version']==1
                and event['action'] in {'generated','summary_updated'} and event['external_key']==row.external_key
                and event['statement_sha256']==statement.sha256 and event['voucher']['number']==voucher.voucher_no):
                matched=True
        except (ValueError,KeyError,TypeError):return False
    if matched:return True
    marker='交易接口草稿；来源流水 '+row.external_key[:120]+'；规则 '
    if not voucher.note.startswith(marker):return False
    stored=tenant_get(db,ExternalTransaction,row.id)
    if not stored:return False
    expected=evidence_blob(stored,statement)
    path=Path(settings.upload_dir)/'transaction-evidence'/str(row.tenant_id)/(row.id+'.json')
    for item in voucher.attachments:
        # 普通附件上传由服务端分配独立随机路径，不能写入这份系统资金原件。
        if (item.tenant_id==row.tenant_id and item.voucher_id==voucher.id and item.kind=='payment_record'
            and item.original_name=='支付宝资金依据-'+row.id[:8]+'.json' and Path(item.stored_path)==path):
            try:return path.stat().st_size==len(expected) and path.read_bytes()==expected
            except OSError:return False
    return False


def snapshot(db, voucher, row):
    workflow=tenant_get(db,models.WorkflowInstance,voucher.workflow_instance_id) if voucher.workflow_instance_id else None
    return dict(id=voucher.id,number=voucher.voucher_no,date=str(voucher.voucher_date),status=voucher.status,
        customer_id=voucher.customer_id,customer_name=voucher.customer.name if voucher.customer else '',note=voucher.note,total_debit=str(voucher.total_debit),total_credit=str(voucher.total_credit),
        workflow_instance_id=voucher.workflow_instance_id,
        workflow_status=workflow.status if workflow else None,
        reviewed_at=row.reviewed_at.isoformat() if row.reviewed_at else None,reviewer_id=row.reviewer_id,
        entries=[dict(account_code=(a.code if (a:=tenant_get(db,models.Account,e.account_id)) else ''),
            account_name=a.name if a else '科目已停用或不存在',sub_account=e.sub_account,summary=e.summary,
            debit=str(e.debit),credit=str(e.credit)) for e in voucher.entries],
        attachments=[dict(name=a.original_name,kind=a.kind,size_bytes=a.size_bytes) for a in voucher.attachments])


def record(db, row, action, voucher, actor=None, reason='', **extra):
    from . import transaction_service as svc
    statement=tenant_get(db,TransactionStatement,row.statement_id)
    if not statement:raise HTTPException(409,'原资金来源缺失，未删除凭证或覆盖审计，请先恢复完整来源')
    value=dict(version=1,action=action,label=LABELS[action],at=svc.now().isoformat()+'Z',
        actor_id=getattr(actor,'id',None),operator=getattr(actor,'username','') or '系统自动处理',reason=reason,
        transaction_id=row.id,external_key=row.external_key,connection_id=row.connection_id,
        statement_sha256=statement.sha256,
        voucher=snapshot(db,voucher,row),**extra)
    raw=json.dumps(value,ensure_ascii=False,sort_keys=True).encode()
    doc=TransactionDocument(tenant_id=row.tenant_id,connection_id=row.connection_id,kind=KIND,
        period=row.occurred_at[:10],request_key=uuid.uuid4().hex,business_ref=row.id,state='ready',
        content=raw,sha256=svc.digest(raw),filename='交易凭证操作留痕.json',mime_type='application/json',
        verification={'transaction_id':row.id,'voucher_number':voucher.voucher_no,'voucher_month':str(voucher.voucher_date)[:7]},message=LABELS[action]+'；历史快照不替代当前凭证或新复核')
    db.add(doc);db.flush()
    db.add(models.OperationLog(tenant_id=row.tenant_id,action_type='voucher',action='交易凭证：'+LABELS[action],
        method='POST' if action!='deleted' else 'DELETE',path='/api/transaction-feed/'+row.id+'/history',
        entity_id=voucher.id,operator=value['operator'],summary=reason or value['label'],
        detail=json.dumps({'凭证号':voucher.voucher_no,'交易记录':row.id,'操作':value['label'],'留痕编号':doc.id},ensure_ascii=False),status_code=200))
    return doc.id


def reserved_numbers(db,month):
    """删除记录不是可复用凭证号池；新旧凭证号须可区分。"""
    from .transaction_service import digest
    stamp=TransactionDocument.verification['voucher_month'].as_string()
    docs=db.scalars(select(TransactionDocument).where(TransactionDocument.kind==KIND,
        or_(stamp==month,stamp.is_(None))))
    out=[]
    for doc in docs:
        if digest(doc.content)!=doc.sha256:raise HTTPException(409,'历史凭证编号归档哈希异常，请先核审计，不复用旧号')
        try:value=json.loads(doc.content)['voucher'];number=value['number']
        except (ValueError,KeyError,TypeError):raise HTTPException(409,'历史凭证编号归档格式异常') from None
        if str(value.get('date',''))[:7]==month:out.append(number)
    return out


def history(db,row):
    from .transaction_service import digest
    out=[]
    docs=db.scalars(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,
        TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind==KIND,
        TransactionDocument.business_ref==row.id).order_by(TransactionDocument.created_at,TransactionDocument.id))
    for doc in docs:
        if digest(doc.content)!=doc.sha256:raise HTTPException(409,'交易操作留痕哈希不一致，请恢复审计依据后处理')
        try:
            value=json.loads(doc.content)
            if value['version']!=1 or value['action'] not in LABELS or not isinstance(value['voucher'],dict):raise ValueError()
        except (ValueError,KeyError,TypeError):raise HTTPException(409,'交易操作留痕格式无效，请核对审计备份') from None
        out.append(dict(value,id=doc.id,sha256=doc.sha256,source='transaction_history'))
        legacy=value.get('previous_deletion')
        if isinstance(legacy,dict) and legacy.get('source')=='legacy_log' and not any(e['id']==legacy['id'] for e in out):
            out.append(legacy)  # 首次重建将旧删除日志快照归档，后续幂等不依赖旧日志仍存在。
    # 旧版删除没有交易专属留痕：仅在完整资金唯一号无歧义且删除前快照吻合时提供恢复依据。
    if not out and not row.voucher_id and row.state=='draft':
        same=list(db.scalars(select(ExternalTransaction.id).where(ExternalTransaction.tenant_id==row.tenant_id,
            ExternalTransaction.external_key==row.external_key)))
        if len(same)==1:
            logs=db.scalars(select(models.OperationLog).where(models.OperationLog.tenant_id==row.tenant_id,
                models.OperationLog.method=='DELETE',models.OperationLog.action_type=='voucher',
                models.OperationLog.status_code<400,models.OperationLog.detail.contains(row.external_key)))
            for log in logs:
                try:
                    old=json.loads(log.detail).get('删除前',{})
                    marker='交易接口草稿；来源流水 '+row.external_key+'；规则 '
                    if (not old.get('note','').startswith(marker) or str(old.get('voucher_date'))!=row.occurred_at[:10]
                        or Decimal(str(old.get('total_debit',-1)))*100!=row.amount_fen
                        or Decimal(str(old.get('total_credit',-1)))*100!=row.amount_fen):continue
                    out.append(dict(id='legacy-log:'+str(log.id),action='deleted',label='旧版删除凭证记录',
                        at=log.created_at.isoformat()+'Z',operator=log.operator,reason='旧版操作日志精确匹配，重建须重新核来源',
                        voucher=dict(id=old.get('id'),number=old.get('voucher_no',''),date=old.get('voucher_date'),status=old.get('status'),workflow_instance_id=old.get('workflow_instance_id'),
                            entries=old.get('entries',[]),total_debit=str(old.get('total_debit')),total_credit=str(old.get('total_credit'))),
                        source='legacy_log',sha256=''))
                except (ValueError,TypeError,KeyError):continue
    return sorted(out,key=lambda e:(e['at'],e['id']))


def deletion(db,row):
    events=[e for e in history(db,row) if e['action']=='deleted']
    return events[-1] if events else None


def can_rebuild(event):
    if not event or event['voucher']['status']!='draft':return False
    old=event['voucher']
    return not old.get('workflow_instance_id') or old.get('workflow_status') in {'cancelled','rejected'}


def summary(db,row):
    missing=bool(not row.voucher_id and row.state!='pending')
    old=deletion(db,row) if missing else None
    message=''
    if missing:
        message=('凭证已删除；不会随同步自动重建，请核操作历史后显式重新生成' if can_rebuild(old) else
                 '删除前凭证涉及已过账/审批或状态不明，不能直接重建；请核冲销、调整及审计' if old else
                 '原凭证已缺失，但没有完整删除依据；请核审计或备份，不能直接恢复旧复核结论')
    return dict(voucher_missing=missing,can_regenerate=can_rebuild(old),
        deletion_event_id=old['id'] if old else None,
        message=message)


def before_delete(db,voucher,actor=None,reason='用户删除凭证'):
    from . import transaction_service as svc
    from .transaction_refunds import same_original
    from .transaction_scenarios import scenario
    db.flush()
    svc.lock(db)
    db.scalar(select(models.Tenant).where(models.Tenant.id==voucher.tenant_id).with_for_update())
    db.scalar(select(models.Voucher).where(models.Voucher.id==voucher.id,models.Voucher.tenant_id==voucher.tenant_id)
        .with_for_update().execution_options(populate_existing=True))
    if voucher.status!='draft':raise HTTPException(409,'已过账或非草稿凭证不能直接删除，请按冲销或调整流程处理')
    from .transaction_review import pending
    if pending(db,voucher.id):raise HTTPException(409,'交易来源核对待办尚未结束，请先撤销待办再删除草稿')
    if voucher.workflow_instance_id:
        inst=tenant_get(db,models.WorkflowInstance,voucher.workflow_instance_id)
        if inst and inst.status in {'pending','approved','running'}:
            raise HTTPException(409,'凭证已提交或通过审批，请先按审批流程撤回/调整，不能直接删除')
    rows=list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==voucher.tenant_id,
        ExternalTransaction.voucher_id==voucher.id).with_for_update()))
    for row in rows:
        candidates=db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==row.tenant_id,
            ExternalTransaction.connection_id==row.connection_id,ExternalTransaction.voucher_id.is_not(None),
            ExternalTransaction.id!=row.id))
        if any(scenario(r)['key']=='refund' and scenario(row)['key']!='refund' and same_original(r,row,db) for r in candidates):
            raise HTTPException(409,'该原交易已有退款凭证，请先核关联退款和剩余余额，不能删除原凭证')
    # 先完成所有保护检查，避免普通/分月混合对象部分回退。
    from .transaction_subscription import on_delete as subscription_delete
    monthly=db.scalar(select(TransactionDocument).where(TransactionDocument.tenant_id==voucher.tenant_id,
        TransactionDocument.kind=='subscription_revenue',TransactionDocument.business_ref==str(voucher.id)))
    parent=tenant_get(db,ExternalTransaction,monthly.verification.get('source_transaction_id')) if monthly else None
    if monthly and not parent:raise HTTPException(409,'分月凭证原交易来源缺失，请恢复来源后核对，未删除凭证')
    if parent:record(db,parent,'monthly_deleted',voucher,actor,reason,month=monthly.period,
        monthly_review={k:monthly.verification.get(k) for k in ('reviewer_id','reviewed_at')})
    subscription_delete(db,voucher)
    for review in db.scalars(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_type.in_(('transaction_review','voucher')),models.WorkflowInstance.biz_id==voucher.id)):
        review.biz_id=None  # 所有保护通过后解绑，保留审核轨迹，避免旧ID复用误指。
    for row in rows:
        record(db,row,'deleted',voucher,actor,reason)
        row.voucher_id=None;row.state='voucher_deleted';row.voucher_fingerprint='';row.reviewed_at=None;row.reviewer_id=None
        for doc in db.scalars(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,
            TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='business_context',
            TransactionDocument.request_key==row.external_key)):
            doc.state='paused';doc.message='原凭证已删除；旧业务复核不沿用，重新生成后须本人重新确认'
    db.flush()


def regenerate(db,row,event_id,reason,actor):
    from . import transaction_service as svc
    svc.lock(db)
    db.scalar(select(models.Tenant).where(models.Tenant.id==row.tenant_id).with_for_update())
    row=db.scalar(select(ExternalTransaction).where(ExternalTransaction.id==row.id,ExternalTransaction.tenant_id==get_current_tenant())
        .with_for_update().execution_options(populate_existing=True))
    events=history(db,row)
    old=next((e for e in reversed(events) if e['action']=='deleted'),None)
    if not old or old['id']!=event_id:raise HTTPException(409,'删除历史已变化或缺少可信依据，请刷新后核对')
    if not can_rebuild(old):raise HTTPException(409,'旧凭证已过账、涉及审批或状态不明，须核冲销/调整，不直接重建')
    if row.voucher_id:
        return dict(status='existing',voucher_id=row.voucher_id,message='已重新生成，不重复制证')
    if row.state not in {'voucher_deleted','draft'}:raise HTTPException(409,'交易状态已变化，请刷新后核对')
    conn=svc.cfg.checked(db,row.connection_id);svc.active(db,conn)
    statement=tenant_get(db,TransactionStatement,row.statement_id)
    if (not statement or statement.connection_id!=row.connection_id or svc.digest(statement.content)!=statement.sha256
        or not (statement.verification.get('signature_verified') is True or statement.verification.get('manually_confirmed_by'))):
        raise HTTPException(409,'原账单哈希、归属或验签/人工核验依据不完整，未重新生成')
    p=svc.proposal(db,row,allow_deleted=True)
    if not p['ready']:return dict(status='needs_review',issues=p['issues'],message='当前来源、原单或规则未满足，删除状态保留')
    row.state='pending';row.voucher_fingerprint='';row.reviewed_at=None;row.reviewer_id=None
    db.flush()  # SessionLocal autoflush=False；generate的加锁重读不能覆盖本次显式回退。
    # generate默认提交；此处在同事务统一提交历史和新凭证。
    result=svc.generate(db,[row.id],commit=False,actor=actor)[0]
    if result['status']!='draft':raise HTTPException(409,'重新生成条件发生变化，请刷新后重试')
    voucher=tenant_get(db,models.Voucher,result['voucher_id'])
    record(db,row,'regenerated',voucher,actor,reason,deleted_event_id=old['id'],previous_voucher=old['voucher'],
        previous_deletion=old if old.get('source')=='legacy_log' else None)
    db.commit()
    return {**result,'message':'已重新生成待复核草稿；旧审核/审批结论未继承'}
