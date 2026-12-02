"""把明确选择的一批收集资料组成可复核的证据组。"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import combinations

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
        raw = field(document, "total_amount") or field(document, "amount")
        return Decimal(raw) if raw else None
    except InvalidOperation:
        return None


def business_date(document: IntakeDocument) -> date | None:
    # 开票日只用于票面核对，不作为交易发生日或跨单据自动归属条件。
    raw = field(document, "occurred_on") or field(document, "business_date")
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _order(document: IntakeDocument) -> str:
    return "".join(ch for ch in field(document, "order_no").upper() if ch.isalnum())


def _party(document: IntakeDocument) -> set[str]:
    return {
        value for name in ("seller_tax_id", "buyer_tax_id", "seller_name", "buyer_name", "merchant")
        if (value := field(document, name))
    }


def _link_reason(left: IntakeDocument, right: IntakeDocument) -> str | None:
    if left.document_type == right.document_type == "invoice":
        return None
    left_order, right_order = _order(left), _order(right)
    if left_order and right_order and left_order != right_order:
        return None
    left_amount, right_amount = amount(left), amount(right)
    if left_amount is not None and right_amount is not None and left_amount != right_amount:
        return None
    if left_order and left_order == right_order:
        return "订单号一致"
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
    if any(document.voucher_id for document in documents):
        raise ValueError("已关联凭证的资料不能再次归组")
    by_id = {document.id: document for document in documents}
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
        invoice_nos = [field(by_id[item_id], "invoice_no") for item_id in members]
        if len(invoice_nos) != len(set(number for number in invoice_nos if number)) + invoice_nos.count(""):
            warnings.append("组内发票号码重复，请核查是否重复上传或入账")
        result.append(GroupSuggestion(tuple(members), tuple(reasons), tuple(warnings)))
    return sorted(result, key=lambda group: group.document_ids[0])
