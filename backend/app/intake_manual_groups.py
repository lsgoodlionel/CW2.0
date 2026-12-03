"""持久人工关联只确认原件关系，不替代结算、验收或税务证据。"""
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from . import models
from .auth_mw import current_user
from .database import get_db
from .intake_models import IntakeDocument
from .intake_relation_candidates import relation_candidates, manual_proposal
from .intake_vouchers import _load_documents, attach_to_voucher
from .tenant import get_current_tenant

MARKER='_manual_relation'
router=APIRouter()


class ManualSelection(BaseModel):
    document_ids:list[int]=Field(min_length=2,max_length=100)
    reason:str=Field(min_length=5,max_length=500)


class ManualConfirmation(ManualSelection):
    token:str=Field(min_length=64,max_length=64)


class RelationsSelection(BaseModel):
    document_ids:list[int]=Field(min_length=1,max_length=100)


def pool_for(db):
    tenant=get_current_tenant() or 1
    docs=db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id==tenant).order_by(IntakeDocument.id).limit(5001)).all()
    if len(docs)>5000:raise HTTPException(409,'本账套原件过多，请先按批次缩小关联范围')
    return docs


def groups(pool):
    result={}
    by_hash={d.sha256:d for d in pool}
    for doc in pool:
        marker=doc.extracted_fields.get(MARKER)
        if not isinstance(marker,dict) or not marker.get('group_id'):continue
        members=[by_hash[h] for h in marker.get('hashes',[]) if h in by_hash]
        if not 2<=len(members)<=100:continue
        result[marker['group_id']]=(marker,members)
    return result


def expand(pool,docs):
    ids={d.id for d in docs}
    for _ in range(100):
        before=len(ids)
        for _,members in groups(pool).values():
            if ids.intersection(d.id for d in members):ids.update(d.id for d in members)
        if len(ids)>100:raise HTTPException(409,'原关联范围超过100份，请先取消不正确的关联')
        if len(ids)==before:break
    return [d for d in pool if d.id in ids]


def proposal_for(db,docs,reason,confirmed=False):
    from .intake_grouping import field
    specialized=None
    if any(d.document_type=='expense_split' for d in docs):
        from .intake_split import split_proposal
        specialized=split_proposal(db,docs)
    elif any(field(d,'tax_payment_no') for d in docs):
        from .intake_tax_settlement import tax_proposal
        specialized=tax_proposal(db,docs)
    elif any(field(d,'settlement_origin') for d in docs):
        from .intake_installment import installment_proposal
        specialized=installment_proposal(db,docs)
    elif any(field(d,'accrual_voucher_no') for d in docs):
        from .intake_accrual import accrual_proposal
        specialized=accrual_proposal(db,docs)
    elif any(field(d,'bank_kind') for d in docs):
        from .intake_fee_group import fee_proposal
        specialized=fee_proposal(db,docs)
    else:
        from .intake_settlement import settlement_proposal
        specialized=settlement_proposal(db,docs)
    return specialized or manual_proposal(db,docs,reason,confirmed=confirmed)


def preview(db,user,payload):
    from .intake_router import _guard, _tenant_id
    from .intake_reconcile import verify_sources
    _guard(user,'view');_guard(user,'create');tenant=_tenant_id()
    docs=expand(pool_for(db),_load_documents(db,payload.document_ids))
    verify_sources(docs)
    if any(d.expense_claim_id for d in docs):raise HTTPException(409,'原件已归属报销，请从原报销单补件')
    from .intake_journal_reference import referenced_vouchers
    targets={d.voucher_id for d in docs if d.voucher_id} | referenced_vouchers(db,tenant,docs)
    if len(targets)>1:raise HTTPException(409,'原件属于不同凭证，不可合并已有账务，请逐笔补件或调整')
    if targets:
        _guard(user,'edit')
        target=next(iter(targets))
        voucher=db.get(models.Voucher,target)
        if not voucher or voucher.tenant_id!=tenant:raise HTTPException(404,'原凭证不存在')
        action='attach'
        proposal=dict(entries=[],ready_to_save=False,missing=[],note=f'仅补原凭证 {voucher.voucher_no} 附件，不改分录',target_voucher_id=target)
    else:
        proposal=proposal_for(db,docs,payload.reason,confirmed=True)
        from .intake_perspective import group_perspective
        perspective=group_perspective(db,docs)
        if perspective['blocking']:
            proposal={**proposal,'ready_to_save':False,'missing':list(dict.fromkeys(proposal['missing']+perspective['issues']))}
        action='draft' if proposal['ready_to_save'] and not proposal['missing'] else 'related'
    entries=[]
    for line in proposal['entries']:
        account=db.get(models.Account,line['account_id'])
        entries.append({**line,'account_name':f'{account.code} {account.name}'})
    proposal={**proposal,'entries':entries}
    state=[payload.reason,action,proposal,[(d.id,d.sha256,d.voucher_id,d.expense_claim_id,d.extracted_fields) for d in docs]]
    token=hashlib.sha256(json.dumps(state,sort_keys=True,default=str,ensure_ascii=False).encode()).hexdigest()
    return dict(token=token,action=action,document_ids=[d.id for d in docs],proposal=proposal,
                target_voucher_id=proposal.get('target_voucher_id'),issues=proposal['missing'],evidence=[payload.reason,'仅确认关联；付款、税额及验收由原件和规则独立核对'])


@router.post('/manual-groups/preview')
def manual_preview(payload:ManualSelection,db:Session=Depends(get_db),user=Depends(current_user)):
    return preview(db,user,payload)


@router.post('/manual-groups/confirm')
def manual_confirm(payload:ManualConfirmation,db:Session=Depends(get_db),user=Depends(current_user)):
    from .intake_router import _tenant_id,_save_reconciled_draft
    tenant=_tenant_id()
    from .intake_router import _guard
    _guard(user,'view');_guard(user,'create')
    original=_load_documents(db,payload.document_ids)
    markers=[d.extracted_fields.get(MARKER) or {} for d in original]
    if markers and all(m.get('preview_token')==payload.token for m in markers):
        linked={d.voucher_id for d in original}
        if len(linked)==1 and None not in linked:
            voucher=db.get(models.Voucher,next(iter(linked)))
            return dict(status='draft' if voucher.status=='draft' else 'attached',voucher_id=voucher.id,
                        existing=True,document_ids=payload.document_ids)
        if linked=={None}:
            return dict(status='related',group_id=markers[0]['group_id'],document_ids=payload.document_ids,
                        issues=[],next_step='关联已保存，补证后重新匹配')
    # 与自动制证采用相同账套锁，确认时重建全部证据。
    conn=db.connection()
    if conn.dialect.name=='sqlite' and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
    db.scalar(select(models.CompanyInfo.id).where(models.CompanyInfo.tenant_id==tenant).with_for_update())
    plan=preview(db,user,ManualSelection(**payload.model_dump(exclude={'token'})))
    if plan['token']!=payload.token:raise HTTPException(409,'关联范围、原件或规则已变化，请重新预览')
    docs=_load_documents(db,plan['document_ids'])
    if plan['action']=='attach':
        voucher=attach_to_voucher(db,plan['document_ids'],plan['proposal']['target_voucher_id'])
        return dict(status='attached',voucher_id=voucher.id,document_ids=plan['document_ids'])
    marker=dict(group_id=uuid4().hex,hashes=sorted(d.sha256 for d in docs),reason=payload.reason,
                actor_id=user.id if user else None,preview_token=plan['token'],created_at=datetime.now(timezone.utc).isoformat())
    for doc in docs:doc.extracted_fields={**doc.extracted_fields,MARKER:marker}
    db.add(models.OperationLog(tenant_id=tenant,action_type='other',action='确认原件关联',method='POST',
        path='/api/intake/manual-groups/confirm',summary=payload.reason,status_code=200,
        detail=json.dumps(dict(group_id=marker['group_id'],document_ids=plan['document_ids']),ensure_ascii=False)))
    db.commit()
    if plan['action']=='draft':
        proposal=plan['proposal']
        for line in proposal['entries']:line.pop('account_name',None)
        return {**_save_reconciled_draft(db,plan['document_ids'],proposal),'document_ids':plan['document_ids']}
    return dict(status='related',group_id=marker['group_id'],document_ids=plan['document_ids'],
                issues=plan['issues'],next_step='关联已保存。补齐同一业务的原件后重新匹配，证据不足不会制证')


@router.get('/manual-groups')
def manual_groups(db:Session=Depends(get_db),user=Depends(current_user)):
    from .intake_router import _guard
    _guard(user,'view')
    return [dict(group_id=key,document_ids=[d.id for d in members],reason=marker['reason'],
                 voucher_ids=sorted({d.voucher_id for d in members if d.voucher_id}))
            for key,(marker,members) in groups(pool_for(db)).items()]


@router.delete('/manual-groups/{group_id}')
def cancel_group(group_id:str,db:Session=Depends(get_db),user=Depends(current_user)):
    from .intake_router import _guard
    _guard(user,'edit')
    members=[d for d in pool_for(db) if (d.extracted_fields.get(MARKER) or {}).get('group_id')==group_id]
    if any(d.voucher_id or d.expense_claim_id for d in members):
        raise HTTPException(409,'已有归属，请从原业务处理，不能取消归档关系')
    for doc in members:
        doc.extracted_fields={k:v for k,v in doc.extracted_fields.items() if k!=MARKER}
    db.commit()
    return dict(status='cancelled')


@router.post('/relation-candidates')
def relations_preview(payload:RelationsSelection,db:Session=Depends(get_db),user=Depends(current_user)):
    from .intake_router import _guard
    _guard(user,'view')
    _load_documents(db,payload.document_ids)
    return relation_candidates(db,pool_for(db),set(payload.document_ids))


def relation_rows(db,pool,selected,covered,mode="both",can_claim=False):
    # 显式关联优先于其他候选。强编号的补件可以扩充；金额或文件名不会自动吸入。
    saved=groups(pool)
    possible=relation_candidates(db,[d for d in pool if not d.voucher_id and not d.expense_claim_id],selected)
    for c in possible:
        if sum(bool({d.id for d in members} & set(c['document_ids'])) for _,members in saved.values())>1:
            c['strength']='weak'
            c['missing'].append('涉及多组已确认关联，请先人工核对是否合并')
    handled=set(covered)
    for marker,members in (saved.values() if mode!='auto' else []):
        keys={d.id for d in members}
        if any(d.voucher_id or d.expense_claim_id for d in members):continue
        expanded=keys.copy()
        for c in possible:
            if c['strength']=='strong' and set(c['document_ids']) & keys:
                other_groups=[1 for _,g in saved.values() if {d.id for d in g} & set(c['document_ids'])]
                if len(other_groups)==1:expanded.update(c['document_ids'])
        if not selected.intersection(expanded) or handled.intersection(expanded):continue
        docs=[d for d in pool if d.id in expanded]
        from .intake_claim_group import claim_row
        from .intake_grouping import field
        if all(d.document_type=='invoice' and field(d,'claim_no') for d in docs):
            row=claim_row(db,docs,can_claim)
            row['evidence'].append('已保存人工关联：'+marker['reason'])
            handled.update(expanded)
            yield row,docs
            continue
        proposal=proposal_for(db,docs,marker['reason'],confirmed=True)
        row=dict(invoice_id=None,claim_id=None,document_ids=sorted(expanded),context=proposal['business_context'],
                 action='draft' if proposal['ready_to_save'] else None,open_prefill=True,issues=proposal['missing'],
                 evidence=['已保存人工关联：'+marker['reason']],proposal=proposal,manual_group_id=marker['group_id'])
        handled.update(expanded)
        yield row,docs
    if mode=="manual":return
    strong=[c for c in possible if c['strength']=='strong' and not handled.intersection(c['document_ids'])]
    # 单票验收/付款已有专用路径，可见其全部弱付款候选，不能被较小的编号子组遮住。
    kept=[]
    by_id={d.id:d for d in pool}
    from .intake_grouping import field
    for c in strong:
        members=[by_id[k] for k in c['document_ids']]
        invoices=[d for d in members if d.document_type=='invoice']
        payments=[d for d in members if d.document_type=='payment']
        shared=(len(invoices)==len(payments)==1 and any(field(invoices[0],key) and
                field(invoices[0],key)==field(payments[0],key) for key in ('invoice_no','transaction_no')))
        if len(invoices)==1 and all(d.document_type in ('invoice','payment','acceptance') for d in members) and not shared:
            continue
        kept.append(c)
    strong=kept
    overlap=Counter(key for c in strong for key in c['document_ids'])
    for c in strong:
        keys=c['document_ids']
        if not selected.intersection(keys):continue
        docs=[d for d in pool if d.id in keys]
        proposal=manual_proposal(db,docs,'自动强证据：'+'；'.join(c['reasons']))
        issues=list(dict.fromkeys(c['missing']+proposal['missing']))
        if any(overlap[k]>1 for k in keys):issues.append('同一原件存在多个关联候选，请核对唯一归属')
        yield dict(invoice_id=None,claim_id=None,document_ids=keys,context=proposal['business_context'],
                   action='draft' if proposal['ready_to_save'] and not issues else None,open_prefill=True,
                   issues=issues,evidence=c['reasons'],proposal=proposal),docs
