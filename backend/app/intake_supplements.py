"""Use explicit references to carry supporting documents into one intake draft."""
from collections import Counter, defaultdict
import json
import re

from fastapi import HTTPException
from sqlalchemy import select

from . import models
from .intake_claim_group import _attachment_issue
from .intake_grouping import amount, field, is_red, service_period
from .intake_guard import IntakePostingReview

_SUPPORT_TYPES = {"order", "travel_itinerary"}
_LOCAL_CURRENCIES = {"", "CNY", "RMB", "人民币", "人民币元"}


def _reference(value):
    value = value.strip().upper()
    return value if re.fullmatch(r"[A-Z0-9][A-Z0-9/_-]{5,79}", value) and any(c.isdigit() for c in value) else ""


def _supporting(doc):
    return doc.document_type in _SUPPORT_TYPES and not doc.voucher_id and not doc.expense_claim_id and doc.status in {
        "unassigned", "recognized", "needs_review",
    }


def _match(invoice, support):
    order = _reference(field(support, "order_no"))
    invoice_order = _reference(field(invoice, "order_no"))
    number = _reference(field(support, "reference_invoice_no"))
    invoice_number = _reference(field(invoice, "invoice_no"))
    if ((order and invoice_order and order != invoice_order)
            or (number and invoice_number and number != invoice_number)):
        return False
    if not ((order and order == invoice_order) or (number and number == invoice_number)):
        return False
    if (any(d.warnings or is_red(d) or field(d, "claim_no")
            or field(d, "currency") not in _LOCAL_CURRENCIES
            or any(isinstance(v, dict) and v.get("conflicts") for v in (d.extracted_fields or {}).values())
            for d in (invoice, support))
            or not field(invoice, "buyer_tax_id") or not field(invoice, "seller_tax_id")
            or not (total := amount(invoice)) or total <= 0 or amount(support) != total):
        return False
    if service_period(invoice) and service_period(support) and service_period(invoice) != service_period(support):
        return False
    return not any(field(support, key) and field(support, key) != field(invoice, key)
                   for key in ("buyer_name", "buyer_tax_id", "seller_name", "seller_tax_id"))


def candidates(pool):
    indexed = defaultdict(list)
    for invoice in pool:
        if invoice.document_type == "invoice":
            for key in ("order_no", "invoice_no"):
                if ref := _reference(field(invoice, key)):
                    indexed[key, ref].append(invoice)
    result = {}
    for support in pool:
        if not _supporting(support):
            continue
        order = _reference(field(support, "order_no"))
        number = _reference(field(support, "reference_invoice_no"))
        matches = {d.id: d for key, value in (("order_no", order), ("invoice_no", number))
                   for d in indexed.get((key, value), ()) if d.tenant_id == support.tenant_id}
        # Treat even an amount-mismatched invoice sharing the reference as ambiguous.
        if len(matches) == 1:
            invoice = next(iter(matches.values()))
            if _match(invoice, support):
                result[support.id] = invoice
    roles = {doc.id: doc.document_type for doc in pool if doc.id in result}
    per_invoice = Counter((invoice.id, roles[key]) for key, invoice in result.items())
    return {key: invoice for key, invoice in result.items()
            if per_invoice[invoice.id, roles[key]] == 1}


def _reviewable(db, tenant, voucher_id, *, lock=False):
    query = select(models.Voucher).where(
        models.Voucher.tenant_id == tenant, models.Voucher.id == voucher_id,
        models.Voucher.status == "draft",
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    voucher = db.scalar(query)
    if voucher is None or voucher.workflow_instance_id is not None:
        return None
    review = db.scalar(select(IntakePostingReview).where(
        IntakePostingReview.tenant_id == tenant, IntakePostingReview.voucher_id == voucher_id,
    ))
    if review is None or review.reviewed_at is not None:
        return None
    workflow = models.WorkflowInstance
    if db.scalar(select(workflow.id).where(
        workflow.tenant_id == tenant, workflow.biz_id == voucher_id, workflow.status == "pending",
        workflow.biz_type.in_(("voucher", "voucher_large", "transaction_review", "voucher_revision", "voucher_counterparty")),
    ).limit(1)):
        return None
    return voucher


def existing_draft_rows(db, tenant, selected, covered, links, by_id):
    grouped = defaultdict(list)
    for support_id in sorted(selected - covered):
        invoice = links.get(support_id)
        if invoice and invoice.voucher_id:
            grouped[invoice.voucher_id].append(by_id[support_id])
    for voucher_id, docs in grouped.items():
        if _reviewable(db, tenant, voucher_id):
            yield dict(invoice_id=None, claim_id=None, document_ids=[d.id for d in docs],
                       action="supplement", target_voucher_id=voucher_id, context="补充原凭证附件",
                       open_prefill=False, issues=[],
                       evidence=["完整订单号或明确引用的发票号唯一，金额与原草稿发票一致"]), docs


def expand_new_drafts(db, tenant, rows, links, by_id, seal):
    """Keep supporting files with the accounting group, without changing its readiness."""
    owners = defaultdict(list)
    for row in rows:
        for key in row["document_ids"]:
            owners[key].append(row)
    absorbed = set()
    for row in rows:
        proposal = row.get("proposal") or {}
        if row["action"] not in (None, "draft") or proposal.get("origin_voucher_id"):
            continue
        keys = set(row["document_ids"])
        extra = [k for k, invoice in links.items() if invoice.id in keys and k not in keys
                 and all(not peer["action"] and peer["document_ids"] == [k] for peer in owners[k])]
        if not extra or len(keys) + len(extra) > 100:
            continue
        if _attachment_issue(db, tenant, [by_id[k] for k in extra]):
            continue
        absorbed.update(extra)
        row["document_ids"] = sorted(keys.union(extra))
        if proposal:
            row["proposal"] = {**proposal, "document_ids": row["document_ids"]}
        row["support_ids"] = sorted(extra)
        row["evidence"].append("已汇入编号与金额一致的辅助原件，其金额不重复计入分录")
        row.pop("token", None)
        seal(row, [by_id[k] for k in row["document_ids"]])
    return [row for row in rows if not (len(row["document_ids"]) == 1 and row["document_ids"][0] in absorbed)]


def attach_existing(db, docs, voucher_id):
    from .intake_reconcile import verify_sources
    from .intake_vouchers import _attach

    tenant = docs[0].tenant_id
    voucher = _reviewable(db, tenant, voucher_id, lock=True)
    if not voucher:
        raise HTTPException(409, "原凭证已复核、进入审批或不可补件，请核对原凭证")
    if any(not _supporting(doc) for doc in docs):
        raise HTTPException(409, "辅助原件归属已变化，请重新核对")
    if issue := _attachment_issue(db, tenant, docs):
        raise HTTPException(409, issue)
    verify_sources(docs)
    _attach(db, docs, voucher)
    db.add(models.OperationLog(tenant_id=tenant, action_type="other", action="自动补入凭证附件",
        method="POST", path="/api/intake/groups", status_code=200, entity_id=str(voucher_id),
        summary="强编号及金额匹配，保留原凭证分录",
        detail=json.dumps({"voucher_id": voucher_id, "document_ids": [doc.id for doc in docs]})))
    db.flush()
    return voucher.id
