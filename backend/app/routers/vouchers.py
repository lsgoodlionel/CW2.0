"""记账凭证 API:CRUD + 借贷平衡校验。"""
from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import String, case, cast, select, func, or_
from sqlalchemy.orm import Session, selectinload

from ..database import get_db
from ..intake_guard import ensure_postable
from .. import models, schemas, subaccounts_svc, workflow_svc, voucher_revision
from ..auth_mw import current_user
from ..tenant import tenant_get
from ..transaction_models import ExternalTransaction
from ..voucher_attachments import (
    attachment_context,
    bank_receipt_waived,
    bank_transaction_ids,
    receipt_waiver_for_write,
    revision_book_id,
    revision_required_kinds,
    dump_required_attachment_kinds,
    effective_required_kinds,
    missing_attachment_kinds,
    parse_required_attachment_kinds,
)

router = APIRouter(prefix="/api/vouchers", tags=["vouchers"])


def _next_voucher_no(db: Session, voucher_date: date) -> str:
    """生成凭证号:记-YYYYMM-NNN。"""
    prefix = f"记-{voucher_date:%Y%m}-"
    numbers=list(db.scalars(select(models.Voucher.voucher_no).where(models.Voucher.voucher_no.startswith(prefix))))
    from ..transaction_lifecycle import reserved_numbers
    numbers+=reserved_numbers(db,f'{voucher_date:%Y-%m}')
    from ..voucher_corrections import DISCARD_ACTION
    discarded = db.scalars(select(models.OperationLog.summary).where(
        models.OperationLog.action == DISCARD_ACTION, models.OperationLog.summary.startswith(prefix),
    ))
    numbers.extend(summary.partition(' ')[0] for summary in discarded)
    suffixes=[int(n[len(prefix):]) for n in numbers if n.startswith(prefix) and n[len(prefix):].isdigit()]
    return f"{prefix}{max(suffixes,default=0) + 1:03d}"


def _linked_vouchers(db: Session, voucher_id: int) -> list[schemas.LinkedVoucher]:
    """收集与该凭证相关的凭证(双向)。"""
    links = db.scalars(
        select(models.VoucherLink).where(or_(
            models.VoucherLink.source_id == voucher_id,
            models.VoucherLink.target_id == voucher_id,
        ))
    ).all()
    out: list[schemas.LinkedVoucher] = []
    for link in links:
        outgoing = link.source_id == voucher_id
        other_id = link.target_id if outgoing else link.source_id
        other = tenant_get(db, models.Voucher, other_id)
        if other is None:
            continue
        out.append(schemas.LinkedVoucher(
            link_id=link.id, relation_type=link.relation_type, note=link.note,
            direction="out" if outgoing else "in",
            voucher_id=other.id, voucher_no=other.voucher_no,
            voucher_date=other.voucher_date, voucher_note=other.note,
            total_debit=other.total_debit,
        ))
    return out


def _related_attachments(db: Session, voucher_id: int) -> list[schemas.RelatedAttachmentOut]:
    links = db.execute(
        select(models.VoucherLink.source_id, models.VoucherLink.target_id).where(or_(
            models.VoucherLink.source_id == voucher_id,
            models.VoucherLink.target_id == voucher_id,
        ))
    ).all()
    other_ids = {target if source == voucher_id else source for source, target in links}
    result: list[schemas.RelatedAttachmentOut] = []
    if other_ids:
        rows = db.execute(
            select(models.Attachment, models.Voucher.voucher_no)
            .join(models.Voucher, models.Attachment.voucher_id == models.Voucher.id)
            .where(models.Attachment.voucher_id.in_(other_ids))
        ).all()
        result.extend(schemas.RelatedAttachmentOut(
            **schemas.AttachmentOut.model_validate(att).model_dump(),
            source="linked_voucher", source_label=f"关联凭证 {number}",
        ) for att, number in rows)
    contract_ids = db.scalars(
        select(models.ContractVoucherLink.contract_id)
        .where(models.ContractVoucherLink.voucher_id == voucher_id)
    ).all()
    if contract_ids:
        rows = db.execute(
            select(models.Attachment, models.Contract.contract_no)
            .join(models.Contract, models.Attachment.contract_id == models.Contract.id)
            .where(models.Attachment.contract_id.in_(contract_ids))
        ).all()
        result.extend(schemas.RelatedAttachmentOut(
            **schemas.AttachmentOut.model_validate(att).model_dump(),
            source="linked_contract", source_label=f"关联合同 {number}",
        ) for att, number in rows)
    return result


def _to_detail(voucher: models.Voucher, db: Session) -> schemas.VoucherDetail:
    from ..transaction_review import sources
    entries = []
    for e in voucher.entries:
        item = schemas.EntryOut.model_validate(e)
        item.account_code = e.account.code if e.account else ""
        item.account_name = e.account.name if e.account else ""
        entries.append(item)
    bank_transaction = voucher.id in bank_transaction_ids(db, [voucher.id])
    required = effective_required_kinds(voucher.required_attachment_kinds, bank_transaction)
    kind_counts, source_counts, kind_sources = attachment_context(db, [voucher.id]).get(
        voucher.id, ({}, {}, {"self": {}, "linked_voucher": {}, "linked_contract": {}}))
    detail = schemas.VoucherDetail(
        transaction_review_href=f'/approvals?review_voucher_id={voucher.id}' if sources(db,voucher) else None,
        id=voucher.id,
        voucher_no=voucher.voucher_no,
        voucher_date=voucher.voucher_date,
        note=voucher.note,
        customer_id=voucher.customer_id,
        customer=schemas.CustomerBrief.model_validate(voucher.customer)
        if voucher.customer else None,
        total_debit=voucher.total_debit,
        total_credit=voucher.total_credit,
        status=voucher.status,
        workflow_instance_id=voucher.workflow_instance_id,
        bank_transaction=bank_transaction,
        required_attachment_kinds=required,
        configured_required_attachment_kinds=parse_required_attachment_kinds(voucher.required_attachment_kinds),
        bank_receipt_waived=bank_receipt_waived(voucher.required_attachment_kinds),
        missing_attachment_kinds=missing_attachment_kinds(
            required, kind_counts, kind_sources["self"], bank_transaction),
        created_at=voucher.created_at,
        entries=entries,
        attachments=[schemas.AttachmentOut.model_validate(a) for a in voucher.attachments],
        related_attachments=_related_attachments(db, voucher.id),
        attachment_kind_counts=kind_counts,
        attachment_source_counts=source_counts,
        attachment_kind_source_counts=kind_sources,
        links=_linked_vouchers(db, voucher.id),
    )

    revision = voucher_revision.latest(db, voucher.id)
    if revision is None:
        return detail
    packet = revision.counterparty_change
    target = schemas.VoucherCreate.model_validate(packet['after'])
    visible_ids = set(packet.get('visible_attachment_ids', [a.id for a in detail.attachments]))
    visible_files = [a for a in detail.attachments if a.id in visible_ids]
    account_ids = {e.account_id for e in target.entries}
    accounts = {a.id:a for a in db.scalars(select(models.Account).where(models.Account.id.in_(account_ids)))}
    party = tenant_get(db, models.Customer, target.customer_id) if target.customer_id is not None else None
    entries = [schemas.EntryOut(id=-i, line_no=i, **entry.model_dump(),
        account_code=accounts[entry.account_id].code if entry.account_id in accounts else '',
        account_name=accounts[entry.account_id].name if entry.account_id in accounts else '')
        for i, entry in enumerate(target.entries, 1)]
    book_id = revision_book_id(voucher.id, packet)
    bank_transaction = book_id in bank_transaction_ids(db, [book_id])
    required = effective_required_kinds(revision_required_kinds(packet, None), bank_transaction)
    return detail.model_copy(update=dict(voucher_date=target.voucher_date, note=target.note,
        customer_id=target.customer_id, customer=schemas.CustomerBrief.model_validate(party) if party else None,
        total_debit=sum(e.debit for e in target.entries), total_credit=sum(e.credit for e in target.entries),
        required_attachment_kinds=required, entries=entries, attachments=visible_files,
        configured_required_attachment_kinds=target.required_attachment_kinds,
        bank_receipt_waived=target.bank_receipt_waived, bank_transaction=bank_transaction,
        missing_attachment_kinds=missing_attachment_kinds(required, kind_counts, kind_sources["self"], bank_transaction),
        links=[link for link in detail.links if link.relation_type not in voucher_revision.ACCOUNTING_LINKS]))


def _validate_customer(db: Session, customer_id: int | None) -> None:
    if customer_id is not None and tenant_get(db, models.Customer, customer_id) is None:
        raise HTTPException(status_code=400, detail="客户不存在")


def _validate_accounts(db: Session, payload: schemas.VoucherCreate) -> None:
    account_ids = {e.account_id for e in payload.entries}
    found = set(db.scalars(
        select(models.Account.id).where(models.Account.id.in_(account_ids))
    ).all())
    missing = account_ids - found
    if missing:
        raise HTTPException(status_code=400, detail=f"科目不存在: {sorted(missing)}")


@router.get("", response_model=schemas.VoucherPage)
def list_vouchers(
    start: date | None = None,
    end: date | None = None,
    keyword: str | None = None,
    customer_id: int | None = None,
    account_id: int | None = None,
    flow: str | None = None,       # income 收入 / expense 支出(按分录科目损益方向)
    status: str | None = None,
    missing_attachments: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    history = voucher_revision.approved_packet()
    effective_date = func.coalesce(history['after']['voucher_date'].as_string(), cast(models.Voucher.voucher_date, String))
    effective_note = func.coalesce(history['after']['note'].as_string(), models.Voucher.note)
    effective_customer = case((history.is_not(None), history['after']['customer_id'].as_integer()),
                              else_=models.Voucher.customer_id)
    book_id = func.coalesce(history['book_voucher_id'].as_integer(), models.Voucher.id)
    stmt = select(models.Voucher, history.label('revision')).where(~voucher_revision.is_accounting_revision())
    if start:
        stmt = stmt.where(effective_date >= start.isoformat())
    if end:
        stmt = stmt.where(effective_date <= end.isoformat())
    if keyword:
        like = f"%{keyword}%"
        stmt = stmt.where(or_(
            models.Voucher.voucher_no.ilike(like),
            effective_note.ilike(like),
        ))
    if customer_id:
        stmt = stmt.where(effective_customer == customer_id)
    if status:
        if status not in ("draft", "posted"):
            raise HTTPException(status_code=400, detail="未知凭证状态")
        stmt = stmt.where(models.Voucher.status == status)
    if missing_attachments:
        # 缺件状态会合并关联凭证与合同附件,须沿用同一计算函数后分页。
        candidate_ids = db.scalars(stmt.with_only_columns(models.Voucher.id)).all()
        context = attachment_context(db, candidate_ids)
        candidates = db.execute(select(models.Voucher.id, models.Voucher.required_attachment_kinds,
                                      history).where(models.Voucher.id.in_(candidate_ids))).all()
        bank_ids = bank_transaction_ids(db, [revision_book_id(v, r) for v, _, r in candidates])
        missing_ids = []
        for voucher_id, raw_required, revision in candidates:
            bank_transaction = revision_book_id(voucher_id, revision) in bank_ids
            required = effective_required_kinds(revision_required_kinds(revision, raw_required), bank_transaction)
            counts, _, by_source = context[voucher_id]
            if missing_attachment_kinds(required, counts, by_source["self"], bank_transaction):
                missing_ids.append(voucher_id)
        stmt = stmt.where(models.Voucher.id.in_(missing_ids))
    if account_id or flow:
        # 该凭证的分录中存在满足条件的科目(费用类型=具体科目;收支类型=损益类科目方向)
        sub = (select(models.VoucherEntry.id)
               .where(models.VoucherEntry.voucher_id == book_id).correlate(models.Voucher))
        if account_id:
            sub = sub.where(models.VoucherEntry.account_id == account_id)
        if flow in ("income", "expense"):
            sub = sub.join(models.Account, models.Account.id == models.VoucherEntry.account_id)
            sub = sub.where(models.Account.category == "profit")
            sub = sub.where(models.Account.direction == ("credit" if flow == "income" else "debit"))
        stmt = stmt.where(sub.exists())

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    stmt = (
        stmt.order_by(effective_date.desc(), models.Voucher.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
        .options(selectinload(models.Voucher.entries),
                 selectinload(models.Voucher.attachments),
                 selectinload(models.Voucher.customer))
    )
    vouchers = db.execute(stmt).all()
    ids = [v.id for v, _ in vouchers]
    transaction_ids=set(db.scalars(select(ExternalTransaction.voucher_id).where(ExternalTransaction.voucher_id.in_(ids))))
    link_counts = _link_counts(db, ids)
    contract_link_counts = _contract_link_counts(db, ids)
    attachment_context_by_id = attachment_context(db, ids)
    bank_ids = bank_transaction_ids(db, [revision_book_id(v.id, r) for v, r in vouchers])
    items = []
    for v, revision in vouchers:
        item = schemas.VoucherListItem.model_validate(v)
        item.transaction_review_href=f'/approvals?review_voucher_id={v.id}' if v.id in transaction_ids else None
        item.entry_count = len(v.entries)
        item.attachment_count = len(v.attachments)
        item.attachment_kind_counts, item.attachment_source_counts, item.attachment_kind_source_counts = (
            attachment_context_by_id.get(v.id, ({}, {}, {"self": {}, "linked_voucher": {}, "linked_contract": {}})))
        item.bank_transaction = revision_book_id(v.id, revision) in bank_ids
        item.required_attachment_kinds = effective_required_kinds(
            revision_required_kinds(revision, v.required_attachment_kinds), item.bank_transaction)
        item.missing_attachment_kinds = missing_attachment_kinds(
            item.required_attachment_kinds, item.attachment_kind_counts,
            item.attachment_kind_source_counts["self"], item.bank_transaction)
        item.customer_name = (v.customer.short_name or v.customer.name) if v.customer else ""
        item.link_count = link_counts.get(v.id, 0)
        item.contract_link_count = contract_link_counts.get(v.id, 0)
        if revision:
            target = schemas.VoucherCreate.model_validate(revision['after'])
            customer = tenant_get(db, models.Customer, target.customer_id) if target.customer_id is not None else None
            item.voucher_date = target.voucher_date
            item.note = target.note
            item.customer_id = target.customer_id
            item.customer_name = (customer.short_name or customer.name) if customer else ''
            item.total_debit = sum(e.debit for e in target.entries)
            item.total_credit = sum(e.credit for e in target.entries)
            item.entry_count = len(target.entries)
            visible_ids = set(revision.get('visible_attachment_ids', [a.id for a in v.attachments]))
            item.attachment_count = sum(a.id in visible_ids for a in v.attachments)
        items.append(item)
    return schemas.VoucherPage(items=items, total=total, page=page, page_size=page_size)


def _link_counts(db: Session, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    counts: dict[int, int] = {}
    rows = db.execute(
        select(models.VoucherLink.source_id, models.VoucherLink.target_id)
        .where(or_(models.VoucherLink.source_id.in_(ids),
                   models.VoucherLink.target_id.in_(ids)),
               models.VoucherLink.relation_type.not_in(voucher_revision.ACCOUNTING_LINKS))
    ).all()
    idset = set(ids)
    for src, tgt in rows:
        if src in idset:
            counts[src] = counts.get(src, 0) + 1
        if tgt in idset:
            counts[tgt] = counts.get(tgt, 0) + 1
    return counts


def _contract_link_counts(db: Session, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    rows = db.execute(
        select(models.ContractVoucherLink.voucher_id, func.count(models.ContractVoucherLink.id))
        .where(models.ContractVoucherLink.voucher_id.in_(ids))
        .group_by(models.ContractVoucherLink.voucher_id)
    ).all()
    return {voucher_id: count for voucher_id, count in rows}


@router.get("/{voucher_id}", response_model=schemas.VoucherDetail)
def get_voucher(voucher_id: int, db: Session = Depends(get_db)):
    voucher = db.scalar(
        select(models.Voucher).where(models.Voucher.id == voucher_id).options(
            selectinload(models.Voucher.entries).selectinload(models.VoucherEntry.account),
            selectinload(models.Voucher.attachments),
        )
    )
    if voucher is None:
        raise HTTPException(status_code=404, detail="凭证不存在")
    return _to_detail(voucher, db)


@router.post("", response_model=schemas.VoucherDetail, status_code=201)
def create_voucher(payload: schemas.VoucherCreate, db: Session = Depends(get_db),
                   user=Depends(current_user)):
    from ..plan_limits import require_manual_voucher_capacity
    require_manual_voucher_capacity(db, payload.voucher_date)
    _validate_accounts(db, payload)
    _validate_customer(db, payload.customer_id)
    total_debit = sum((e.debit for e in payload.entries), Decimal("0"))
    total_credit = sum((e.credit for e in payload.entries), Decimal("0"))
    voucher = models.Voucher(
        voucher_no=payload.voucher_no or _next_voucher_no(db, payload.voucher_date),
        voucher_date=payload.voucher_date,
        note=payload.note,
        customer_id=payload.customer_id,
        status="draft",
        required_attachment_kinds=dump_required_attachment_kinds(payload.required_attachment_kinds, waived=payload.bank_receipt_waived),
        total_debit=total_debit,
        total_credit=total_credit,
    )
    _build_entries(db, voucher, payload)
    db.add(voucher)
    db.commit()
    db.refresh(voucher)
    return get_voucher(voucher.id, db)


def _build_entries(db: Session, voucher: models.Voucher, payload: schemas.VoucherCreate):
    """构建分录;二级明细科目按(科目,名称)查找或自动新建(编号延续)。"""
    for idx, e in enumerate(payload.entries, start=1):
        sub = subaccounts_svc.get_or_create(db, e.account_id, e.sub_account)
        voucher.entries.append(models.VoucherEntry(
            line_no=idx, summary=e.summary, account_id=e.account_id,
            sub_account=sub.name if sub else "",
            sub_account_id=sub.id if sub else None,
            debit=e.debit, credit=e.credit,
        ))


@router.put("/{voucher_id}", response_model=schemas.VoucherDetail)
def update_voucher(
    voucher_id: int, payload: schemas.VoucherCreate, db: Session = Depends(get_db)
):
    from ..transaction_service import lock
    lock(db)
    voucher = voucher_revision.locked_original(db, voucher_id)
    if voucher is None:
        raise HTTPException(status_code=404, detail="凭证不存在")
    if voucher.status == 'posted':
        raise HTTPException(409, '凭证已入账，不能改写历史，请在原凭证发起更正审批')
    if voucher.status != 'draft' or payload.status not in {'draft', 'posted'}:
        raise HTTPException(409, '仅可修改未入账的草稿凭证')
    if voucher.workflow_instance_id:
        inst = tenant_get(db, models.WorkflowInstance, voucher.workflow_instance_id)
        if inst and inst.status in {'pending', 'approved'}:
            raise HTTPException(409, '凭证已关联业务审批，请先撤回再修改')
    from ..transaction_subscription import protect_source_update
    protect_source_update(db, voucher, payload)
    from ..transaction_review import sources
    transaction_rows = sources(db, voucher)
    if payload.status == 'posted':
        from ..intake_guard import IntakePostingReview, pending_order_review
        if pending_order_review(db, voucher):
            raise HTTPException(409, "电商订单凭证须提交入账审批，由指定人员确认后入账")
        intake_review = db.scalar(select(IntakePostingReview.id).where(IntakePostingReview.voucher_id == voucher.id))
        if intake_review is None:
            ensure_postable(db, voucher, payload)
            raise HTTPException(409, '请保存草稿并提交审批，由指定人员审核通过后入账')
    retain_review=False
    if transaction_rows and payload.status=='draft' and all(r.voucher_fingerprint for r in transaction_rows):
        from ..transaction_service import fingerprint
        try:retain_review=all(r.voucher_fingerprint==fingerprint(db,voucher,payload) for r in transaction_rows)
        except HTTPException:pass
    _validate_accounts(db, payload)
    _validate_customer(db, payload.customer_id)
    if payload.status == "posted":
        ensure_postable(db, voucher, payload)

    voucher.voucher_no = payload.voucher_no or voucher.voucher_no
    voucher.voucher_date = payload.voucher_date
    voucher.note = payload.note
    voucher.customer_id = payload.customer_id
    voucher.status = payload.status
    from .expense import sync_claim_for_voucher
    sync_claim_for_voucher(db, voucher)
    waived = receipt_waiver_for_write(voucher, payload)
    voucher.required_attachment_kinds = dump_required_attachment_kinds(payload.required_attachment_kinds, waived=waived)
    voucher.total_debit = sum((e.debit for e in payload.entries), Decimal("0"))
    voucher.total_credit = sum((e.credit for e in payload.entries), Decimal("0"))

    # 整体替换分录(附件保留)
    voucher.entries.clear()
    _build_entries(db, voucher, payload)
    if payload.status=='draft' and not retain_review:
        for row in transaction_rows:
            row.voucher_fingerprint='';row.reviewed_at=None;row.reviewer_id=None
    db.commit()
    return get_voucher(voucher_id, db)


@router.post("/{voucher_id}/submit", response_model=schemas.VoucherDetail)
def submit_voucher(voucher_id: int, db: Session = Depends(get_db),user=Depends(current_user)):
    """提交凭证入账审批，完成指定审核步骤后才入账。"""
    voucher = tenant_get(db, models.Voucher, voucher_id)
    if voucher is None:
        raise HTTPException(status_code=404, detail="凭证不存在")
    if voucher.status == "posted":
        raise HTTPException(status_code=400, detail="凭证已过账,无需审批")
    if voucher.workflow_instance_id:
        raise HTTPException(status_code=400, detail="该凭证已提交审批")
    from ..voucher_approval import continue_entry
    continue_entry(db,voucher,user,confirmed_posting=False)
    from ..voucher_corrections import capture
    capture(db,voucher,user)
    db.commit()
    return get_voucher(voucher_id, db)


@router.delete("/{voucher_id}", status_code=204)
def delete_voucher(voucher_id: int, db: Session = Depends(get_db), request: Request = None):
    from ..transaction_service import lock
    lock(db)
    voucher = voucher_revision.locked_original(db, voucher_id)
    if voucher is None:
        raise HTTPException(status_code=404, detail="凭证不存在")
    if voucher.status == 'posted':
        if db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.target_id == voucher_id,
                models.VoucherLink.relation_type == 'correction').limit(1)) is not None:
            raise HTTPException(409, '原凭证仍受保护，不能随关联调整草稿删除')
        raise HTTPException(409, '凭证已过账，不能删除，请通过更正审批或红字冲销处理')
    if voucher.workflow_instance_id:
        instance = tenant_get(db, models.WorkflowInstance, voucher.workflow_instance_id)
        if instance and instance.status == 'pending':
            raise HTTPException(409, '审批中的凭证须先撤回才能删除')
    system_link = db.scalar(select(models.VoucherLink).where(
        models.VoucherLink.note.in_(("智能分次核销", "智能收集整笔核销")),
        or_(models.VoucherLink.target_id == voucher_id,
            (models.VoucherLink.source_id == voucher_id) & (voucher.status != "draft"))))
    if system_link:
        raise HTTPException(409,"该凭证涉及系统核销，请先核对关联结算；仅可删除尚未过账的结算草稿释放占用")
    correction_link = db.scalar(select(models.VoucherLink.id).where(
        models.VoucherLink.relation_type == 'correction',
        or_(models.VoucherLink.source_id == voucher_id, models.VoucherLink.target_id == voucher_id),
    ).limit(1))
    # 红冲凭证与原凭证互为抵消,须成对存在;禁止单独删除任一方,避免账簿失衡
    rev = db.scalar(select(models.VoucherLink).where(
        models.VoucherLink.relation_type == "reversal",
        or_(models.VoucherLink.source_id == voucher_id,
            models.VoucherLink.target_id == voucher_id)))
    if rev is not None:
        raise HTTPException(status_code=409,
                            detail="该凭证存在红字冲销关联,不能单独删除(请先解除冲销关联)")
    # 由报销自动生成的凭证受报销单引用,直接删除会导致会计分录丢失且报销状态回退
    claim = db.scalar(select(models.ExpenseClaim.id).where(
        models.ExpenseClaim.voucher_id == voucher_id))
    if claim is not None:
        raise HTTPException(status_code=409,
                            detail="该凭证由费用报销生成,不能直接删除(请从对应报销单处理)")
    # 被合同关联的凭证:先提示解除关联
    if db.scalar(select(models.ContractVoucherLink.id).where(
            models.ContractVoucherLink.voucher_id == voucher_id)) is not None:
        raise HTTPException(status_code=409,
                            detail="该凭证已关联合同,请先解除合同关联再删除")
    actor = getattr(request.state, 'user', None) if request else None
    if correction_link is not None:
        from ..voucher_corrections import discard_empty
        discard_empty(db, voucher, actor)
    from ..transaction_lifecycle import before_delete
    before_delete(db, voucher, actor)
    if voucher.status == "draft":
        from ..intake_models import IntakeDocument
        from ..intake_guard import IntakePostingReview
        for review in db.scalars(select(IntakePostingReview).where(IntakePostingReview.voucher_id == voucher_id)):
            db.delete(review)
        system_sources = db.scalars(select(models.VoucherLink).where(
            models.VoucherLink.source_id == voucher_id,
            models.VoucherLink.note.in_(("智能分次核销", "智能收集整笔核销")))).all()
        for relation in system_sources:
            db.delete(relation)
        for document in db.scalars(select(IntakeDocument).where(
                IntakeDocument.voucher_id == voucher_id)):
            document.voucher_id = None
            document.status = "assigned" if document.expense_claim_id else "needs_review"
            document.extracted_fields = {k:v for k,v in document.extracted_fields.items()
                if k not in ("_settlement_operations", "_settlement_plan", "_intake_write_off")}
    db.delete(voucher)
    db.commit()


@router.post("/{voucher_id}/links", response_model=schemas.VoucherDetail, status_code=201)
def add_link(
    voucher_id: int, payload: schemas.VoucherLinkCreate, db: Session = Depends(get_db)
):
    """为凭证添加关联(预收款/挂账/核销/应收款等)。"""
    if tenant_get(db, models.Voucher, voucher_id) is None:
        raise HTTPException(status_code=404, detail="凭证不存在")
    if payload.target_id == voucher_id:
        raise HTTPException(status_code=400, detail="不能关联自身")
    if tenant_get(db, models.Voucher, payload.target_id) is None:
        raise HTTPException(status_code=400, detail="目标凭证不存在")
    if payload.relation_type=='correction':raise HTTPException(409,'更正关系须通过原凭证的创建更正草稿入口建立')
    # 去重(无向)
    exists = db.scalar(select(models.VoucherLink).where(or_(
        (models.VoucherLink.source_id == voucher_id)
        & (models.VoucherLink.target_id == payload.target_id),
        (models.VoucherLink.source_id == payload.target_id)
        & (models.VoucherLink.target_id == voucher_id),
    )))
    if exists:
        raise HTTPException(status_code=409, detail="该关联已存在")
    db.add(models.VoucherLink(
        source_id=voucher_id, target_id=payload.target_id,
        relation_type=payload.relation_type, note=payload.note,
    ))
    db.commit()
    return get_voucher(voucher_id, db)


@router.delete("/links/{link_id}", status_code=204)
def delete_link(link_id: int, db: Session = Depends(get_db)):
    link = tenant_get(db, models.VoucherLink, link_id)
    if link is None:
        raise HTTPException(status_code=404, detail="关联不存在")
    if link.relation_type=='correction':raise HTTPException(409,'更正关系是审计依据，不能单独删除')
    if link.note in ("智能分次核销", "智能收集整笔核销"):
        raise HTTPException(409,"系统核销关联不能单独删除，未过账请删除结算草稿后重新办理")
    db.delete(link)
    db.commit()


@router.post("/{voucher_id}/reverse", response_model=schemas.VoucherDetail, status_code=201)
def reverse_voucher(
    voucher_id: int,
    reverse_date: date | None = None,
    db: Session = Depends(get_db),
):
    """生成红字冲销凭证:金额取负,借贷科目不变,并与原凭证建立「冲销」关联。"""
    origin = db.scalar(
        select(models.Voucher).where(models.Voucher.id == voucher_id)
        .options(selectinload(models.Voucher.entries))
    )
    if origin is None:
        raise HTTPException(status_code=404, detail="凭证不存在")
    rows, monthly = voucher_revision.source(db, origin)
    if rows or monthly or voucher_revision.internal(db, origin.id):
        raise HTTPException(409, '交易接口凭证须从原凭证提交更正审批，不能直接生成已入账红字凭证')

    if db.scalar(select(models.VoucherLink.id).where(
            models.VoucherLink.note.in_(("智能分次核销", "智能收集整笔核销")),
            or_(models.VoucherLink.source_id == voucher_id, models.VoucherLink.target_id == voucher_id))):
        raise HTTPException(409,"该凭证存在系统核销，须先核对原结算及退款，不能直接整笔红冲")
    vdate = reverse_date or datetime.now(ZoneInfo("Asia/Shanghai")).date()
    reversal = models.Voucher(
        voucher_no=_next_voucher_no(db, vdate),
        voucher_date=vdate,
        note=f"红字冲销:{origin.note or origin.voucher_no}",
        customer_id=origin.customer_id,
        status="posted",
        total_debit=-origin.total_debit,
        total_credit=-origin.total_credit,
    )
    for e in origin.entries:
        reversal.entries.append(models.VoucherEntry(
            line_no=e.line_no, summary=e.summary, account_id=e.account_id,
            sub_account=e.sub_account, sub_account_id=e.sub_account_id,
            debit=-e.debit, credit=-e.credit,
        ))
    db.add(reversal)
    db.flush()
    db.add(models.VoucherLink(
        source_id=reversal.id, target_id=origin.id,
        relation_type="reversal", note="红字冲销",
    ))
    db.commit()
    return get_voucher(reversal.id, db)
