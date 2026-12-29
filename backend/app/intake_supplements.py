"""Use explicit references to carry supporting documents into one intake draft."""
from collections import Counter, defaultdict
import json
import re

from fastapi import HTTPException
from sqlalchemy import select

from . import models
from .intake_claim_group import _attachment_issue
from .intake_grouping import amount, business_date, field, is_red, service_period
from .intake_guard import IntakePostingReview
from .intake_models import IntakeDocument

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


SUPPORT_GROUP_ISSUE = "订单或行程单与发票的引用、金额、主体或归属不唯一，请拆分或核对原件"


def support_group_issue(db, documents):
    support = [doc for doc in documents if doc.document_type in _SUPPORT_TYPES]
    invoices = {doc.id for doc in documents if doc.document_type == "invoice"}
    if not support or not invoices:
        return None
    pool = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == documents[0].tenant_id,
        IntakeDocument.document_type.in_({"invoice", *_SUPPORT_TYPES}),
    ).limit(5001)).all()
    links = candidates(pool) if len(pool) <= 5000 else {}
    if any(doc.id not in links or links[doc.id].id not in invoices for doc in support):
        return SUPPORT_GROUP_ISSUE
    return None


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


def order_payment_issue(support, receipts, context):
    if support.document_type != "order" or field(support, "settlement_status") != "已付款":
        return None
    if context in {"尚未付款", "办公用品本期已领用未付款不抵扣", "材料已验收尚未付款", "商品已验收尚未付款"}:
        return "订单显示已付款，请核对垫付人、企业未付往来及验收结论"
    paid_on = field(support, "order_paid_on")
    receipt_dates = {business_date(doc).isoformat() for doc in receipts if business_date(doc)}
    if paid_on and receipt_dates and paid_on not in receipt_dates:
        return "订单支付日期与回单日期不同，请核对同笔结算及日期"
    return None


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
        receipts = [by_id[k] for k in keys if by_id[k].document_type == "payment"]
        issues = [issue for k in extra if (issue := order_payment_issue(by_id[k], receipts, row["context"]))]
        if issues:
            row.update(action=None, open_prefill=True)
            row.pop("proposal", None)
            row["issues"].extend(issues)
        elif not receipts and any(field(by_id[k], "order_paid_on") for k in extra):
            from .intake_draft_proposal import draft_proposal
            if (row["action"] is None and row["context"] == "未说明"
                    and len(row["document_ids"]) == 2
                    and set(row["issues"]) <= {"缺少可唯一关联的付款、验收或报销记录"}):
                paid = draft_proposal(db, row["document_ids"], allow_model=False)
                if paid.get("auto_basis") == "paid_order":
                    proposal = paid
                    row.update(action="draft", issues=[], open_prefill=True)
            row["evidence"].append("订单已识别支付日，请核对付款人及结算归属")
        if proposal and not issues:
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
