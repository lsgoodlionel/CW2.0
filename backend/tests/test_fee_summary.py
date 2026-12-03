"""同一张银行费用汇总发票只能覆盖唯一完整的本企业回单组。"""
from datetime import date
from decimal import Decimal
import hashlib

import pytest

from app import attach_svc, models
from app.intake_fee_group import fee_groups, fee_proposal, fee_issues
from app.intake_router import UploadSelection, complete_upload
from tests.test_bank_evidence import fee_pair, ledger, payment  # noqa: F401


def change(doc, **values):
    doc.extracted_fields = {**doc.extracted_fields, **{key: {"value": v} for key, v in values.items()}}


def add_charge(db, index, value):
    receipt = payment(db, index, "样本银行华东支行")
    receipt.extracted_fields = {k: v for k, v in receipt.extracted_fields.items() if not k.startswith("payee")}
    change(receipt, bank_kind="企业银行收费", bank_service="企业银行服务费",
           transaction_amount=value, transaction_on=f"2026-10-{index:02d}")
    return receipt


@pytest.fixture
def group(ledger):
    db, company, _ = ledger
    invoice, first = fee_pair(db, company)
    change(invoice, total_amount="20.00", net_amount="19.66")
    second = add_charge(db, 2, "7.66")
    db.flush()
    return db, company, [invoice, first, second]


def test_full_month_group_retains_all_receipts_and_one_invoice(group):
    db, company, docs = group
    assert fee_groups(db, docs[::-1]) == [docs]
    result = fee_proposal(db, docs)
    assert not result["ready_to_save"] and result["can_confirm_gross"] and not result["can_deduct"]
    result = fee_proposal(db, docs, gross_confirmed=True)
    assert result["ready_to_save"] and result["voucher_date"] == "2026-10-02"
    assert len(result["allocations"]) == 1 and len(result["entries"]) == 4
    assert [r["document_id"] for r in result["fee_coverage"]] == [d.id for d in docs[1:]]
    assert all(sum(Decimal(row[key]) for row in result["entries"]) == Decimal("20.00")
               for key in ("debit", "credit"))
    assert all(f"#{d.id}" in result["entries"][i*2]["summary"] for i, d in enumerate(docs[1:]))


def test_incomplete_and_surplus_do_not_pick_subset(group):
    db, _, docs = group
    assert "还差 7.66" in "".join(fee_issues(docs[:2]))
    assert not fee_groups(db, docs[:2])
    extra = add_charge(db, 3, "5.00")
    assert "超出 5.00" in "".join(fee_issues(docs + [extra]))
    assert not fee_groups(db, docs + [extra])
    assert not fee_proposal(db, docs + [extra], gross_confirmed=True)


@pytest.mark.parametrize("key,value", [
    ("payer_account", "999999991"), ("payer_account", "1234****"),
    ("transaction_on", "2026-09-01"), ("transaction_on", "2026-10-22"),
    ("service_period", "2026-09"), ("transaction_no", "TXN100"), ("receipt_no", "RCPT100"),
    ("transaction_amount", "-7.66"), ("transaction_amount", "7.660"),
    ("transaction_amount", "10000000000000000.00"), ("transaction_amount", ""),
])
def test_summary_guards_all_receipts(group, key, value):
    db, _, docs = group
    change(docs[-1], **{key: value})
    assert fee_issues(docs)
    assert not fee_groups(db, docs)
    assert not fee_proposal(db, docs, gross_confirmed=True)


def test_cost_split_voucher_is_not_input_vat(group):
    db, company, docs = group
    company.taxpayer_kind = "small"
    change(docs[0], description="金融服务 银行 共同接受劳务费用分割单")
    assert "不能据此自动抵扣" in "".join(fee_issues(docs))
    assert fee_proposal(db, docs, gross_confirmed=True) is None


def test_prior_accrual_requires_review_even_if_gross_confirmed(group):
    db, company, docs = group
    company.taxpayer_kind = "small"
    fee = db.query(models.Account).filter_by(code="6603").one()
    db.add(models.Voucher(tenant_id=1, voucher_no="A-002", status="posted", voucher_date=date(2026, 9, 30),
           note="暂估银行服务费", entries=[models.VoucherEntry(tenant_id=1, account_id=fee.id, debit=20)]))
    db.flush()
    result = fee_proposal(db, docs, gross_confirmed=True)
    assert not result["ready_to_save"] and "原期计提" in "".join(result["missing"])


def test_summary_upload_single_voucher_and_retry(group, tmp_path, monkeypatch):
    db, company, docs = group
    company.taxpayer_kind = "small"
    monkeypatch.setattr(attach_svc, "upload_root", lambda: tmp_path)
    for doc in docs:
        path = tmp_path / f"{doc.id}.pdf"
        path.write_bytes(path.name.encode())
        doc.stored_path, doc.size_bytes = str(path), path.stat().st_size
        doc.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    db.flush()
    payload = UploadSelection(document_ids=[d.id for d in docs], include_related=True)
    result = complete_upload(payload, db, None)
    assert result["status"] == "draft", result
    assert complete_upload(payload, db, None)["existing"]
    saved = db.query(models.Voucher).one()
    assert len(saved.entries) == 4 and len(saved.attachments) == 3
    assert saved.total_debit == saved.total_credit == Decimal("20.00")


def test_same_account_unresolved_line_cannot_be_ignored(group):
    db, _, docs = group
    extra = add_charge(db, 3, "2.00")
    extra.warnings = ["字段冲突"]
    assert not fee_groups(db, docs + [extra])
    extra.warnings = []
    change(extra, transaction_on="")
    assert not fee_groups(db, docs + [extra])


def test_pending_receipt_warns_without_mixing_other_banks_or_inventing_links(group):
    from app.intake_fee_group import pending_fee_groups
    db, _, docs = group
    invoice, first, second = docs
    change(second, payer_bank="对手银行总部")
    assert pending_fee_groups(db, docs, {first.id}) == [[first, invoice]]
    assert not pending_fee_groups(db, docs, {second.id})
    change(first, transaction_on="2026-09-30")
    assert not pending_fee_groups(db, docs, {first.id})
    change(invoice, service_period="2026-09")
    pending = pending_fee_groups(db, docs, {first.id})
    assert "跨月" in "".join(fee_issues(pending[0]))
    assert not fee_proposal(db, pending[0], gross_confirmed=True)


def test_pending_includes_previous_partial_receipts_for_remaining_balance(group):
    from app.intake_fee_group import pending_fee_groups
    db, _, docs = group
    invoice, _, last = docs
    change(invoice, total_amount="22.00", net_amount="21.66")
    pending = pending_fee_groups(db, docs, {last.id})
    assert len(pending) == 1 and {d.id for d in pending[0]} == {d.id for d in docs}
    assert "还差 2.00" in "".join(fee_issues(pending[0]))


def test_exact_single_amount_is_not_enough_when_other_fees_overlap(group):
    db, _, docs = group
    other = add_charge(db, 3, "20.00")
    assert not fee_groups(db, docs + [other])
    change(docs[0], transaction_no="TXN300")
    assert fee_groups(db, docs + [other]) == [[docs[0], other]]


def test_two_competing_bills_block_automatic_summary(group):
    from app.intake_models import IntakeDocument
    db, _, docs = group
    duplicate = IntakeDocument(tenant_id=1, document_type="invoice", original_name="test", stored_path="test",
        mime_type="application/pdf", sha256="f"*64, size_bytes=128,
        extracted_fields={**docs[0].extracted_fields, "invoice_no": {"value": "20266689"}}, warnings=[])
    db.add(duplicate)
    db.flush()
    assert not fee_groups(db, docs + [duplicate])


def test_prior_other_tenant_amount_is_irrelevant(group):
    db, company, docs = group
    company.taxpayer_kind = "small"
    fee = db.query(models.Account).filter_by(code="6603").one()
    db.add(models.Voucher(tenant_id=2, voucher_no="T2-01", status="posted", voucher_date=date(2026, 10, 1),
           note="计提银行服务费", entries=[models.VoucherEntry(tenant_id=2, account_id=fee.id, debit=20)]))
    db.flush()
    assert fee_proposal(db, docs)["ready_to_save"]


def test_fee_upload_preserves_gap_then_joins_supplement(ledger, tmp_path, monkeypatch):
    db, company, _ = ledger
    company.taxpayer_kind = "small"
    monkeypatch.setattr(attach_svc, "upload_root", lambda: tmp_path)
    invoice, first = fee_pair(db, company)
    change(invoice, total_amount="20.00", net_amount="19.66")
    # 初次收到的两件只覆盖部分金额，先核对差额，不能拆出收费草稿。
    for i, doc in enumerate([invoice, first]):
        path = tmp_path / f"input{i}.pdf"
        path.write_bytes(path.name.encode())
        doc.stored_path, doc.size_bytes = str(path), path.stat().st_size
        doc.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    db.flush()
    initial = complete_upload(UploadSelection(document_ids=[first.id], include_related=True), db, None)
    assert initial["status"] == "review" and "还差 7.66" in "".join(initial["issues"]), initial
    assert not db.query(models.Voucher).count()
    supplement = add_charge(db, 3, "7.66")
    path = tmp_path / "input3.pdf"
    path.write_bytes(path.name.encode())
    supplement.stored_path, supplement.size_bytes = str(path), path.stat().st_size
    supplement.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    db.flush()
    final = complete_upload(UploadSelection(document_ids=[supplement.id], include_related=True), db, None)
    assert final["status"] == "draft", final
    assert len(db.query(models.Voucher).one().attachments) == 3


def test_fee_summary_manual_gross_path(group):
    from app.intake_draft_proposal import draft_proposal
    db, _, docs = group
    ids = [d.id for d in docs]
    assert draft_proposal(db, ids, allow_model=False)["can_confirm_gross"]
    assert draft_proposal(db, ids, tax_choices={ids[0]: "gross"}, allow_model=False)["ready_to_save"]
