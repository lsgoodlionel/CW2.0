"""为收集证据组查找 CW 已有凭证或报销单，输出候选供人工确认。"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .intake_grouping import GroupSuggestion, amount, business_date, field
from .intake_models import IntakeDocument
from .tenant import get_current_tenant


@dataclass(frozen=True)
class TargetCandidate:
    target_type: str
    target_id: int
    score: int
    reasons: tuple[str, ...]
    recommended: bool = False


def _normalized(value: str) -> str:
    return "".join(character for character in value.upper() if character.isalnum())


def find_target_candidates(db: Session, group: GroupSuggestion) -> list[TargetCandidate]:
    """按当前账套候选；仅强业务证据能进入推荐，结果不产生归属动作。"""
    tenant_id = get_current_tenant() or 1
    documents = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == tenant_id,
        IntakeDocument.id.in_(group.document_ids))).all()
    if len(documents) != len(group.document_ids):
        raise ValueError("组内资料不存在或不属于当前账套")
    if any(document.voucher_id for document in documents):
        raise ValueError("已关联凭证的资料不能再次建议归属")
    money = next((value for document in documents if (value := amount(document)) is not None), None)
    occurred = next((value for document in documents if (value := business_date(document)) is not None), None)
    order_numbers = {_normalized(field(document, "order_no")) for document in documents}
    order_numbers.discard("")
    parties = {_normalized(field(document, name)) for document in documents
               for name in ("seller_name", "buyer_name", "merchant")}
    parties.discard("")
    candidates: list[TargetCandidate] = []
    vouchers = db.scalars(select(models.Voucher).where(
        models.Voucher.tenant_id == tenant_id).order_by(models.Voucher.id.desc()).limit(500)).all()
    claims = db.scalars(select(models.ExpenseClaim).where(
        models.ExpenseClaim.tenant_id == tenant_id).order_by(models.ExpenseClaim.id.desc()).limit(500)).all()
    for target_type, targets in (("voucher", vouchers), ("expense_claim", claims)):
        for target in targets:
            target_amount: Decimal = (target.total_debit if target_type == "voucher"
                                      else target.total_amount)
            target_date: date | None = (target.voucher_date if target_type == "voucher"
                                        else target.created_at.date() if target.created_at else None)
            text = target.note if target_type == "voucher" else f"{target.reason} {target.note}"
            normalized_text = _normalized(text or "")
            reasons: list[str] = []
            score = 0
            strong = any(len(number) >= 6 and number in normalized_text for number in order_numbers)
            if strong:
                reasons.append("业务编号一致")
                score += 100
            if money is not None and money == target_amount:
                reasons.append("金额相同")
                score += 40
            if occurred and target_date:
                days = abs((occurred - target_date).days)
                if days <= 3:
                    reasons.append(f"业务日期相差 {days} 天")
                    score += 30
                elif days <= 7:
                    reasons.append(f"业务日期相差 {days} 天")
                    score += 15
            party_match = False
            if target_type == "voucher" and target.customer_id:
                customer = db.get(models.Customer, target.customer_id)
                party_match = bool(customer and customer.tenant_id == tenant_id and
                                   _normalized(customer.name) in parties)
            if not party_match:
                party_match = any(len(party) >= 3 and party in normalized_text for party in parties)
            if party_match:
                reasons.append("交易主体一致")
                score += 20
            if score >= 40:
                candidates.append(TargetCandidate(target_type, target.id, score, tuple(reasons)))
    ranked = sorted(candidates, key=lambda item: (-item.score, item.target_type, item.target_id))[:5]
    if ranked and ranked[0].score >= 70 and (len(ranked) == 1 or ranked[0].score - ranked[1].score >= 15):
        winner = ranked[0]
        if "业务编号一致" in winner.reasons or "交易主体一致" in winner.reasons:
            ranked[0] = TargetCandidate(winner.target_type, winner.target_id, winner.score,
                                        winner.reasons, recommended=True)
    return ranked
