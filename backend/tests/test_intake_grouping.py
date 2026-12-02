"""收集归组与已有 CW 业务对象的候选建议。"""
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models
from app.database import Base
from app.intake_grouping import group_documents
from app.intake_matching import find_target_candidates
from app.intake_models import IntakeDocument
from app.tenant import set_current_tenant


def document(tenant_id: int, digest: str, doc_type: str, fields: dict) -> IntakeDocument:
    return IntakeDocument(
        tenant_id=tenant_id, sha256=digest * 64, original_name=f"{digest}.xml",
        stored_path=f"/tmp/{digest}.xml", mime_type="application/xml", size_bytes=1,
        document_type=doc_type,
        extracted_fields={key: {"value": value} for key, value in fields.items()},
        warnings=[], status="needs_review",
    )


@pytest.fixture
def db():
    from app import llm_settings  # noqa: F401
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        with Session(engine) as session:
            yield session
    finally:
        set_current_tenant(None)
        engine.dispose()


def test_groups_require_strong_or_three_independent_evidence_fields(db):
    invoice = document(1, "a", "invoice", {"total_amount": "800", "issued_on": "2026-07-31",
                                               "seller_name": "甲公司"})
    payment = document(1, "b", "payment", {"amount": "800", "occurred_on": "2026-07-31",
                                               "merchant": "甲公司"})
    other = document(1, "c", "payment", {"amount": "800", "occurred_on": "2026-07-31",
                                             "merchant": "乙公司"})
    db.add_all([invoice, payment, other]); db.commit()
    groups = group_documents(db, [invoice.id, payment.id, other.id])
    assert len(groups) == 3  # 开票日不充当实际业务日，同金额付款不能误并。
    invoice.extracted_fields = {**invoice.extracted_fields, "order_no": {"value": "ORD-123456"}}
    payment.extracted_fields = {**payment.extracted_fields, "order_no": {"value": "ORD123456"}}
    db.commit()
    groups = group_documents(db, [invoice.id, payment.id, other.id])
    assert [group.document_ids for group in groups] == [(invoice.id, payment.id), (other.id,)]
    assert groups[0].reasons == ("订单号一致",)


def test_cross_tenant_and_ambiguous_candidates_stay_for_manual_review(db):
    source = document(1, "d", "payment", {"amount": "800", "occurred_on": "2026-07-31",
                                              "merchant": "甲公司"})
    other_tenant = document(2, "e", "payment", {"amount": "800"})
    db.add_all([source, other_tenant])
    db.add_all([
        models.Voucher(tenant_id=1, voucher_no="记-1", voucher_date=date(2026, 7, 31),
                       note="甲公司付款", total_debit=Decimal("800"), total_credit=Decimal("800")),
        models.Voucher(tenant_id=1, voucher_no="记-2", voucher_date=date(2026, 7, 31),
                       note="甲公司付款", total_debit=Decimal("800"), total_credit=Decimal("800")),
        models.Voucher(tenant_id=2, voucher_no="记-X", voucher_date=date(2026, 7, 31),
                       note="甲公司付款", total_debit=Decimal("800"), total_credit=Decimal("800")),
    ])
    db.commit()
    group = group_documents(db, [source.id])[0]
    candidates = find_target_candidates(db, group)
    assert len(candidates) == 2
    assert all(candidate.score == 90 and not candidate.recommended for candidate in candidates)
    with pytest.raises(ValueError):
        group_documents(db, [other_tenant.id])


def test_unique_claim_candidate_requires_business_evidence(db):
    source = document(1, "f", "invoice", {"total_amount": "120", "issued_on": "2026-08-03",
                                              "seller_name": "甲公司"})
    db.add(source)
    db.add(models.ExpenseClaim(tenant_id=1, claim_no="报-1", reason="甲公司办公用品",
                               total_amount=Decimal("120"), status="draft"))
    db.commit()
    candidates = find_target_candidates(db, group_documents(db, [source.id])[0])
    assert len(candidates) == 1
    assert candidates[0].target_type == "expense_claim"
    assert candidates[0].score == 60
    assert not candidates[0].recommended  # 开票日不能代替业务日期。
    source.extracted_fields = {**source.extracted_fields,
                               "order_no": {"value": "PO-123456"}}
    claim = db.get(models.ExpenseClaim, candidates[0].target_id)
    claim.note = "对应 PO123456"
    db.commit()
    candidates = find_target_candidates(db, group_documents(db, [source.id])[0])
    assert candidates[0].recommended
    assert "业务编号一致" in candidates[0].reasons
