"""把明确选择的一批收集资料组成可复核的证据组。"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import combinations
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from .intake_models import IntakeDocument
from .tenant import get_current_tenant


@dataclass(frozen=True)
class GroupSuggestion:
    document_ids: tuple[int, ...]
    reasons: tuple[str, ...]
    warnings: tuple[str, ...] = ()


def field(document: IntakeDocument, name: str) -> str:
    value = (document.extracted_fields or {}).get(name)
    if isinstance(value, dict):
        value = value.get("value")
    return str(value or "").strip()


def amount(document: IntakeDocument) -> Decimal | None:
    try:
        raw = (field(document, "transaction_amount") or field(document, "total_amount")
               or field(document, "amount"))
        value = Decimal(raw) if raw else None
        return value if value is None or value.is_finite() else None
    except InvalidOperation:
        return None


def business_date(document: IntakeDocument) -> date | None:
    # 开票日只用于票面核对，不作为交易发生日或跨单据自动归属条件。
    raw = (field(document, "transaction_on") or field(document, "occurred_on")
           or field(document, "business_date"))
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def service_period(document: IntakeDocument) -> str:
    """仅使用明确提取的服务所属期；发票开具日期不推算所属期。"""
    raw = field(document, "service_period")
    match = re.fullmatch(r"(20\d{2})[-年/](0?[1-9]|1[0-2])月?", raw)
    return f"{match.group(1)}-{int(match.group(2)):02d}" if match else ""


def is_red(document: IntakeDocument) -> bool:
    if field(document, "original_invoice_no") or field(document, "is_red").lower() in {"true", "1", "yes"}:
        return True
    value = amount(document)
    if value is not None and value < 0:
        return True
    indicator = " ".join(field(document, name) for name in
                         ("is_red", "invoice_type", "description", "item_summary"))
    return any(word in indicator for word in ("红字", "红票", "冲销", "退款")) or field(document, "is_red").lower() == "true"


def invoice_identity(document: IntakeDocument) -> tuple[str, str, str] | None:
    if document.document_type != "invoice":
        return None
    values = tuple("".join(field(document, name).upper().split()) for name in
                   ("invoice_no", "seller_tax_id", "buyer_tax_id"))
    return values if all(values) else None


def _order(document: IntakeDocument) -> str:
    return "".join(ch for ch in field(document, "order_no").upper() if ch.isalnum())


def _party(document: IntakeDocument) -> set[str]:
    return {
        value for name in ("seller_tax_id", "buyer_tax_id", "seller_name", "buyer_name", "merchant")
        if (value := field(document, name))
    }


def _link_reason(left: IntakeDocument, right: IntakeDocument) -> str | None:
    if is_red(left) != is_red(right):
        return None
    left_order, right_order = _order(left), _order(right)
    if left_order and right_order and left_order != right_order:
        return None
    if left_order and len(left_order) >= 6 and left_order == right_order:
        return "订单号一致"
    if left.document_type == right.document_type == "invoice":
        return None
    left_amount, right_amount = amount(left), amount(right)
    if left_amount is not None and right_amount is not None and left_amount != right_amount:
        return None
    left_period, right_period = service_period(left), service_period(right)
    if left_period and right_period and left_period != right_period:
        return None
    if {left.document_type, right.document_type} == {"invoice", "payment"}:
        bill, bank = (left, right) if left.document_type == "invoice" else (right, left)
        parties = [(field(bill, a), field(bank, b)) for a, b in
                   (("buyer_name", "payer_name"), ("seller_name", "payee_name"))]
        if any(a and b and a != b for a, b in parties):
            return None
        if left_amount and left_amount == right_amount and all(a and a == b for a, b in parties):
            # 双方和金额完全一致时开票日仅限定候选窗口，入账日仍取回单。
            day = business_date(bill)
            if not day:
                try:
                    day = date.fromisoformat(field(bill, "issued_on") or "")
                except ValueError:
                    pass
            paid = business_date(bank)
            if paid and day and abs((paid-day).days) <= 3:
                return "金额、购销双方与回单方向一致且日期相近"
    if (left_amount is not None and left_amount == right_amount
            and left_period and left_period == right_period and _party(left) & _party(right)):
        return "金额、服务期间和交易主体一致"
    left_date, right_date = business_date(left), business_date(right)
    if (left_amount is not None and left_amount == right_amount and left_date and right_date
            and abs((left_date - right_date).days) <= 3 and _party(left) & _party(right)):
        return "金额、业务日期和交易主体一致"
    return None


def group_documents(db: Session, document_ids: list[int]) -> list[GroupSuggestion]:
    """返回建议分组；只接受当前租户未归属的资料，不改写任何记录。"""
    if not document_ids or len(document_ids) != len(set(document_ids)) or len(document_ids) > 100:
        raise ValueError("请选择 1 至 100 份互不重复的收集资料")
    tenant_id = get_current_tenant() or 1
    documents = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == tenant_id, IntakeDocument.id.in_(document_ids))).all()
    if len(documents) != len(document_ids):
        raise ValueError("部分资料不存在或不属于当前账套")
    if any(document.voucher_id or document.expense_claim_id for document in documents):
        raise ValueError("已归属凭证或报销单的资料不能再次归组")
    by_id = {document.id: document for document in documents}
    identities: dict[tuple[str, str, str], list[int]] = {}
    for document in documents:
        if (identity := invoice_identity(document)) is not None:
            identities.setdefault(identity, []).append(document.id)
    repeated = {document_id for ids in identities.values() if len(ids) > 1 for document_id in ids}
    parents = {document_id: document_id for document_id in document_ids}
    edges: dict[tuple[int, int], str] = {}
    for left, right in combinations(sorted(documents, key=lambda item: item.id), 2):
        reason = _link_reason(left, right)
        if reason:
            edges[left.id, right.id] = reason
    # 弱证据只在双方均只有一个可能对象时使用，避免同金额多笔串单。
    links: dict[int, list[int]] = {document_id: [] for document_id in document_ids}
    for left_id, right_id in edges:
        links[left_id].append(right_id)
        links[right_id].append(left_id)
    for (left_id, right_id), reason in edges.items():
        if reason != "订单号一致" and (len(links[left_id]) != 1 or len(links[right_id]) != 1):
            continue
        left_root = left_id
        while parents[left_root] != left_root:
            left_root = parents[left_root]
        right_root = right_id
        while parents[right_root] != right_root:
            right_root = parents[right_root]
        parents[right_root] = left_root
    groups: dict[int, list[int]] = {}
    for document_id in document_ids:
        root = document_id
        while parents[root] != root:
            root = parents[root]
        groups.setdefault(root, []).append(document_id)
    result = []
    for members in groups.values():
        members.sort()
        member_set = set(members)
        reasons = sorted({reason for (left_id, right_id), reason in edges.items()
                          if left_id in member_set and right_id in member_set})
        warnings = []
        if len(members) == 1 and links[members[0]]:
            warnings.append("存在多个相近资料，请人工确认归属")
        if member_set & repeated:
            warnings.append("发票号码及购销方税号重复，请核查是否重复上传或入账")
        periods = {period for item_id in members if (period := service_period(by_id[item_id]))}
        if len(periods) > 1:
            warnings.append("组内服务期间不一致，请核对是否属于同一业务")
        invoices = [by_id[item_id] for item_id in members if by_id[item_id].document_type == "invoice"]
        payments = [by_id[item_id] for item_id in members if by_id[item_id].document_type == "payment"]
        invoice_amounts = [amount(item) for item in invoices]
        payment_amounts = [amount(item) for item in payments]
        if (invoices and payments and all(value is not None for value in invoice_amounts + payment_amounts)
                and sum(invoice_amounts) != sum(payment_amounts)):
            warnings.append("发票合计与付款合计不一致，可能存在分次支付或其他费用")
        result.append(GroupSuggestion(tuple(members), tuple(reasons), tuple(warnings)))
    return sorted(result, key=lambda group: group.document_ids[0])
