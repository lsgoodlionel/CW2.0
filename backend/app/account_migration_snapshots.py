"""科目纯编号/同义名称变更的结算快照衔接；不重新签审、不修复旧无效快照。"""
from collections import defaultdict
from copy import deepcopy
from fastapi import HTTPException
from sqlalchemy import select, or_
from . import models
from .intake_models import IntakeDocument
from .intake_guard import (
    IntakePostingReview, WRITE_OFF_MARKER, WRITE_OFF_NOTE, _verify_documents,
    _verify_bank_receipt, _fingerprint, _write_off_snapshot, write_off_stamp,
)
from . import settlement_operations as operations


def _invariant(voucher):
    # 编号/名称来自Account档案，只有这些允许变化；业务字段和全部原分录必须相同。
    return (voucher.voucher_no,voucher.voucher_date,voucher.note,voucher.status,
            voucher.customer_id,voucher.total_debit,voucher.total_credit,voucher.workflow_instance_id,
            tuple((e.id,e.line_no,e.account_id,e.sub_account_id,e.sub_account,e.debit,e.credit,e.summary)
                  for e in sorted(voucher.entries,key=lambda e:(e.line_no,e.id))),
            (voucher.customer.name,voucher.customer.tax_number) if voucher.customer else None)


def prepare(db, tenant, affected_account_ids):
    """在改Account前调用；验证旧守卫，仅捕获有效机制，所有写入留给finish。"""
    affected=set(affected_account_ids)
    state=dict(tenant=tenant,valid=[],needs_review=[],draft_ids=set(),invariants={})
    if not affected:return state
    impacted=set(db.scalars(select(models.VoucherEntry.voucher_id).where(
        models.VoucherEntry.tenant_id==tenant,models.VoucherEntry.account_id.in_(affected))))
    links=db.scalars(select(models.VoucherLink).where(models.VoucherLink.tenant_id==tenant,
        or_(models.VoucherLink.source_id.in_(impacted),models.VoucherLink.target_id.in_(impacted)))).all()
    ids=impacted|{link.source_id for link in links}|{link.target_id for link in links}
    relevant=impacted|{link.source_id for link in links if link.target_id in impacted
        and link.relation_type=='write_off' and link.note in {WRITE_OFF_NOTE,operations.NOTE}}
    if not ids:return state
    vouchers={v.id:v for v in db.scalars(select(models.Voucher).where(
        models.Voucher.tenant_id==tenant,models.Voucher.id.in_(ids)).with_for_update())}
    db.scalars(select(models.VoucherEntry).where(models.VoucherEntry.tenant_id==tenant,
        models.VoucherEntry.voucher_id.in_(ids)).with_for_update()).all()
    grouped=defaultdict(list)
    for doc in db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id==tenant,
            IntakeDocument.voucher_id.in_(ids)).with_for_update()):
        grouped[doc.voucher_id].append(doc)
    for ident,docs in grouped.items():
        if ident not in relevant:continue
        voucher=vouchers[ident]
        if voucher.status=='draft':state['draft_ids'].add(ident)
        full=any(WRITE_OFF_MARKER in (d.extracted_fields or {}) for d in docs)
        partial=any(operations.MARKER in (d.extracted_fields or {}) for d in docs)
        if not full and not partial:continue
        if full and partial:
            state['needs_review'].append(dict(voucher_id=ident,reason='同时存在两类核销快照，保留原标记待核对'))
            continue
        try:
            _verify_documents(db,docs)
            _verify_bank_receipt(db,voucher)
            _fingerprint(db,voucher,docs)  # 还检查授权、分割、红冲及混合税等已有守卫。
            origins=[]
            if partial:
                records=operations.guard(db,voucher,docs)
                if records is None:raise HTTPException(409,'分次核销来源缺失')
                for record in records:
                    origin,line=operations.find_line(db,tenant,record['origin_no'],record['line_no'])
                    origins.append((origin,line))
                captured=[d for d in docs if d.extracted_fields.get(operations.MARKER)]
                kind='partial'
            else:
                verified=_write_off_snapshot(db,voucher,docs,voucher)
                if verified is None:raise HTTPException(409,'整笔核销来源缺失')
                origin=db.get(models.Voucher,verified[1])
                line=next(e for e in origin.entries if write_off_stamp(origin,e)==verified[2])
                origins=[(origin,line)]
                captured=[d for d in docs if WRITE_OFF_MARKER in d.extracted_fields]
                kind='full'
        except HTTPException as error:
            state['needs_review'].append(dict(voucher_id=ident,reason=str(error.detail)))
            continue
        except (KeyError,TypeError,ValueError,StopIteration):
            state['needs_review'].append(dict(voucher_id=ident,reason='旧核销快照结构不完整，保留原标记待核对'))
            continue
        state['valid'].append(dict(voucher=voucher,docs=captured,fields={d.id:deepcopy(d.extracted_fields) for d in captured},
                                  kind=kind,origins=origins))
        for v in [voucher,*(o for o,_ in origins)]:state['invariants'][v.id]=(v,_invariant(v))
    return state


def finish(db, state):
    """在改Account并flush后调用，不commit。仅刷新已验证旧快照，待审草稿须再复核。"""
    tenant=state['tenant']
    for voucher,before in state['invariants'].values():
        db.refresh(voucher)
        db.expire(voucher,['entries','customer'])
        if voucher.tenant_id!=tenant or _invariant(voucher)!=before:
            raise HTTPException(409,'迁移期间原凭证业务字段已变化，请重新预览；未更新结算快照')
    updated=[]
    for record in state['valid']:
        voucher=record['voucher']
        for doc in record['docs']:
            db.refresh(doc)
            if doc.tenant_id!=tenant or doc.extracted_fields!=record['fields'][doc.id]:
                raise HTTPException(409,'迁移期间原件快照已变化，请重新预览')
            fields=deepcopy(doc.extracted_fields)
            if record['kind']=='full':
                origin,line=record['origins'][0]
                fields[WRITE_OFF_MARKER]=write_off_stamp(origin,line)
            else:
                for item,(origin,line) in zip(fields[operations.MARKER],record['origins']):
                    item['fingerprint']=write_off_stamp(origin,line)
                fields['_settlement_plan']=operations.plan_stamp(db,voucher)
            doc.extracted_fields=fields
            updated.append(doc.id)
    invalidated=[]
    if state['draft_ids']:
        reviews=db.scalars(select(IntakePostingReview).where(IntakePostingReview.tenant_id==tenant,
            IntakePostingReview.voucher_id.in_(state['draft_ids'])).with_for_update()).all()
        for review in reviews:
            if review.fingerprint or review.reviewer_id is not None or review.reviewed_at is not None:
                review.fingerprint='';review.reviewer_id=None;review.reviewed_at=None
                invalidated.append(review.voucher_id)
    db.flush()
    return dict(refreshed_documents=sorted(set(updated)),invalidated_reviews=sorted(set(invalidated)),
                needs_review=state['needs_review'])
