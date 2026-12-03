"""报销整单多票核对，实际补件由 reconcile_apply 再次校验。"""
import pytest

from app import models
from app.intake_claim_group import claim_groups, claim_row
from app.intake_models import IntakeDocument
from tests.test_intake_reconcile import ledger  # noqa: F401


@pytest.fixture()
def multi(ledger):
    db, doc, first = ledger
    claim = models.ExpenseClaim(tenant_id=1, claim_no="BX123456", total_amount=300, status="approved")
    db.add(claim)
    first.extracted_fields = dict(first.extracted_fields, claim_no={"value": claim.claim_no})
    values = {key: field["value"] for key, field in first.extracted_fields.items()}
    second = doc("invoice", **dict(values, invoice_no="23456789", total_amount="100.00"))
    groups = claim_groups(db, db.query(IntakeDocument).all(), True)
    assert groups == [[first, second]]
    return db, doc, groups[0], claim


@pytest.mark.parametrize("state", ["draft", "pending", "approved"])
def test_claim_multi_valid_state_and_permission(multi, state):
    db, doc, docs, claim = multi
    claim.status = state
    hidden = claim_row(db, docs, False)
    assert not hidden["action"] and hidden["claim_id"] is None and hidden["evidence"] == []
    row = claim_row(db, docs, True)
    assert row["action"] == "claim" and row["claim_id"] == claim.id, row
    assert not db.query(models.Voucher).count() and not claim.attachments


@pytest.mark.parametrize("error", ["red", "identity", "seller", "conflict", "duplicate", "rejected", "claimed",
                                    "other_claim", "missing", "extra", "applicant", "total_payment", "payment", "foreign", "cost", "old"])
def test_claim_multi_blocked(multi, error):
    db, doc, docs, claim = multi
    first, second = docs
    if error == "red":
        second.extracted_fields = dict(second.extracted_fields, is_red={"value": "true"})
    elif error == "identity":
        first.extracted_fields = dict(first.extracted_fields, buyer_name={"value": "另一企业"})
    elif error == "seller":
        db.query(models.Customer).one().is_active = False
    elif error == "conflict":
        second.extracted_fields = dict(second.extracted_fields, claim_no={"value": claim.claim_no, "conflicts": [{}]})
    elif error == "duplicate":
        doc("invoice", invoice_no="12345678", seller_tax_id="SELLER", buyer_tax_id="BUYER")
    elif error == "rejected":
        claim.status = "rejected"
    elif error == "claimed":
        second.expense_claim_id = claim.id
    elif error == "other_claim":
        db.add(models.ExpenseClaim(tenant_id=1, claim_no="BX654321", total_amount=200, status="draft",
                                   note="票号：12345678"))
    elif error == "missing":
        claim.total_amount = 301
    elif error == "extra":
        claim.total_amount = 299
    elif error == "applicant":
        first.extracted_fields = dict(first.extracted_fields, claimant_name={"value": "其他申请人"})
    elif error == "total_payment":
        doc("payment", payer_name="本企业", payee_name="供应商", transaction_amount="300.00",
            transaction_on="2026-11-20")
    elif error == "payment":
        doc("payment", payer_name="本企业", payee_name="供应商", transaction_amount="200.00",
            transaction_on="2026-11-20")
    elif error == "foreign":
        second.tenant_id = 2
    elif error == "cost":
        claim.items.append(models.ExpenseItem(tenant_id=1, amount=250))
    elif error == "old":
        db.add(models.Attachment(tenant_id=1, kind="invoice", original_name=first.original_name,
                                 stored_path=first.stored_path, size_bytes=first.size_bytes,
                                 mime_type=first.mime_type))
    db.flush()
    row = claim_row(db, docs, True)
    assert not row["action"] and row["issues"], (error, row)
    if error in {"missing", "extra"}:
        assert "1.00" in row["issues"][0]
