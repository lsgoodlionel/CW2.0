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


def test_multi_invoice_reimbursement_uses_invoice_sum_without_double_counting_payment(db):
    fields = {"order_no": "FUEL-202611", "service_period": "2026-11", "seller_name": "中石化"}
    first = document(1, "g", "invoice", {**fields, "invoice_no": "11111111", "total_amount": "385.33"})
    second = document(1, "h", "invoice", {**fields, "invoice_no": "22222222", "total_amount": "371.26"})
    payment = document(1, "i", "payment", {**fields, "amount": "756.59", "occurred_on": "2026-12-01"})
    claim = models.ExpenseClaim(tenant_id=1, claim_no="报-多票", reason="2026年11月中石化车辆油费",
                                total_amount=Decimal("756.59"), status="approved")
    db.add_all([first, second, payment, claim]); db.commit()
    groups = group_documents(db, [first.id, second.id, payment.id])
    assert len(groups) == 1
    assert groups[0].reasons == ("订单号一致",)
    assert not groups[0].warnings
    candidates = find_target_candidates(db, groups[0])
    assert candidates[0].target_type == "expense_claim"
    assert candidates[0].recommended
    assert "组内发票合计金额相同" in candidates[0].reasons
    assert "服务期间一致" in candidates[0].reasons


def test_late_invoice_matches_service_month_not_issue_month(db):
    seller = models.Customer(tenant_id=1, name="联通", short_name="联通", party_type="supplier")
    late = document(1, "j", "invoice", {"total_amount": "149.20", "issued_on": "2026-07-31",
                                          "service_period": "2026-06", "seller_name": "联通"})
    db.add_all([seller, late]); db.flush()
    june = models.Voucher(tenant_id=1, voucher_no="记-六月", voucher_date=date(2026, 6, 30),
                          note="补记2026年6月联通通讯费", customer_id=seller.id,
                          total_debit=Decimal("149.20"), total_credit=Decimal("149.20"))
    july = models.Voucher(tenant_id=1, voucher_no="记-七月", voucher_date=date(2026, 7, 31),
                          note="2026年7月联通通讯费", customer_id=seller.id,
                          total_debit=Decimal("149.20"), total_credit=Decimal("149.20"))
    db.add_all([june, july]); db.commit()
    candidates = find_target_candidates(db, group_documents(db, [late.id])[0])
    assert candidates[0].target_id == june.id and candidates[0].recommended
    assert "服务期间一致" in candidates[0].reasons
    assert all("业务日期相差" not in candidate.reasons for candidate in candidates)


def test_red_invoice_excludes_positive_voucher_even_with_same_business_number(db):
    red = document(1, "k", "invoice", {"total_amount": "400.00", "invoice_type": "红字发票",
                                         "contract_no": "CONTRACT123456"})
    db.add(red)
    db.add_all([
        models.Voucher(tenant_id=1, voucher_no="正", voucher_date=date(2026, 7, 10),
                       note="CONTRACT123456 服务费", total_debit=Decimal("400"), total_credit=Decimal("400")),
        models.Voucher(tenant_id=1, voucher_no="红", voucher_date=date(2026, 7, 11),
                       note="CONTRACT123456 红字冲销", total_debit=Decimal("-400"), total_credit=Decimal("-400")),
    ]); db.commit()
    candidates = find_target_candidates(db, group_documents(db, [red.id])[0])
    assert len(candidates) == 1
    assert candidates[0].recommended
    assert db.get(models.Voucher, candidates[0].target_id).voucher_no == "红"


def test_duplicate_invoice_identity_warns_each_group(db):
    fields = {"invoice_no": "12345678", "seller_tax_id": "SELLER123", "buyer_tax_id": "BUYER123"}
    first = document(1, "l", "invoice", {**fields, "total_amount": "100", "order_no": "ORDER111111"})
    second = document(1, "m", "invoice", {**fields, "total_amount": "100", "order_no": "ORDER222222"})
    db.add_all([first, second]); db.commit()
    groups = group_documents(db, [first.id, second.id])
    assert len(groups) == 2
    assert all(any("重复" in warning for warning in group.warnings) for group in groups)


def test_bank_transaction_fields_are_used_for_grouping(db):
    invoice = document(1, "x", "invoice", {"total_amount": "500", "business_date": "2026-12-01",
                                               "seller_name": "乙公司"})
    bank = document(1, "y", "payment", {"transaction_amount": "500",
                                            "transaction_on": "2026-12-01", "merchant": "乙公司"})
    db.add_all([invoice, bank])
    db.commit()
    groups = group_documents(db, [invoice.id, bank.id])
    assert len(groups) == 1
    assert groups[0].reasons == ("金额、业务日期和交易主体一致",)
