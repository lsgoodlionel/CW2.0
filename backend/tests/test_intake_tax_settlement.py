from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app import models
from app.intake_router import _save_reconciled_draft
from app.intake_service import extract_text_fields
from app.intake_tax_settlement import tax_groups, tax_proposal, tax_issue
from tests.test_intake_reconcile import ledger  # noqa: F401


@pytest.fixture()
def taxes(ledger):
    db, doc, _ = ledger
    db.query(models.CompanyInfo).one().tax_number = "A" * 18
    accounts = {a.code: a for a in db.query(models.Account)}
    detail = models.SubAccount(tenant_id=1, code="222101", name="应交印花税", account_id=accounts["2221"].id)
    bank = models.SubAccount(tenant_id=1, code="100201", name="示例银行", account_id=accounts["1002"].id)
    db.add_all([detail, bank])
    db.flush()
    origin = models.Voucher(tenant_id=1, voucher_no="记-202611-001", voucher_date=date(2026, 11, 30),
                            status="posted", note="计提印花税", total_credit=10, total_debit=10)
    origin.entries = [
        models.VoucherEntry(tenant_id=1, line_no=1, account_id=accounts["6403"].id, debit=10),
        models.VoucherEntry(tenant_id=1, line_no=2, account_id=accounts["2221"].id,
                            sub_account=detail.name, sub_account_id=detail.id, credit=10),
    ]
    db.add(origin)
    db.flush()

    def document(kind, text):
        fields = extract_text_fields(text, "pdf")
        return doc(kind, **{k: v["value"] for k, v in fields.items()})

    tax = document("tax_payment", "税收缴款书\n税种：印花税\n纳税人识别号：" + "A"*18 +
                   "\n纳税人名称：本企业\n实缴金额合计：10.00\n收款国库：本地国库\n缴款日期：2026-12-01"
                   "\n税款所属期：2026-11\n缴款序号：PAY0000123")
    receipt = document("payment", "银行回单\n付款人：本企业\n收款人：本地国库\n交易金额：10.00\n交易日期：2026-12-01"
                       "\n交易状态：成功\n交易流水：BANK1234567\n缴款序号：PAY0000123\n付款人开户行：示例银行总行")
    return db, doc, origin, tax, receipt


def test_payment_write_off(taxes):
    db, doc, origin, tax, receipt = taxes
    rows = tax_groups(db, [tax, receipt])
    assert rows == [[tax, receipt]] and "补传" in tax_issue([tax])
    proposal = tax_proposal(db, rows[0])
    assert proposal["ready_to_save"] and proposal["origin_voucher_id"] == origin.id, proposal
    assert [e["sub_account"] for e in proposal["entries"]] == ["应交印花税", "示例银行"]
    saved = _save_reconciled_draft(db, [tax.id, receipt.id], proposal)
    link = db.query(models.VoucherLink).one()
    assert (link.source_id, link.target_id, link.relation_type) == (saved["voucher_id"], origin.id, "write_off")
    assert tax.voucher_id == receipt.voucher_id == saved["voucher_id"]
    assert db.get(models.Voucher, saved["voucher_id"]).status == "draft"
    assert origin.status == "posted"
    with pytest.raises(HTTPException):
        _save_reconciled_draft(db, [tax.id, receipt.id], proposal)
    assert db.query(models.Voucher).count() == 2


@pytest.mark.parametrize("kind,key,value", [
    ("tax", "tax_type", "企业所得税"), ("tax", "taxpayer_id", "B"*18),
    ("tax", "taxpayer_name", "另一企业"), ("tax", "tax_period", "2026-10"),
    ("tax", "tax_period", "2026-11-02至2026-11-30"), ("tax", "tax_review", "滞纳金"),
    ("tax", "tax_paid", "9.00"), ("receipt", "tax_payment_no", "PAY0000124"),
    ("receipt", "transaction_on", "2026-12-02"), ("receipt", "payer_name", "其他付款人"),
    ("receipt", "payee_name", "其他国库"), ("receipt", "transaction_status", "交易失败"),
    ("receipt", "transaction_amount", "9.00"), ("receipt", "currency", "USD"),
    ("receipt", "payer_bank", "其他银行"), ("receipt", "transaction_no", ""),
    ("receipt", "tax_type", "个人所得税"),
])
def test_tax_conflicts(taxes, kind, key, value):
    db, doc, origin, tax, receipt = taxes
    source = tax if kind == "tax" else receipt
    source.extracted_fields = {**source.extracted_fields, key: {"value": value}}
    assert not tax_proposal(db, [tax, receipt])["ready_to_save"]


@pytest.mark.parametrize("reason", ["draft", "partial", "not_accrual", "other", "consumed", "reversed", "duplicate"])
def test_origin_is_not_an_inferred_balance(taxes, reason):
    db, doc, origin, tax, receipt = taxes
    if reason == "draft":
        origin.status = "draft"
    elif reason == "partial":
        origin.entries[1].credit = Decimal("12")
    elif reason == "not_accrual":
        origin.note = "其他业务"
    elif reason == "other":
        origin.tenant_id = 2
    elif reason == "duplicate":
        doc("payment", transaction_no="BANK1234567")
    else:
        another = models.Voucher(tenant_id=1, voucher_no="记-202612-002", voucher_date=date(2026, 12, 1))
        db.add(another)
        db.flush()
        if reason == "reversed":
            db.add(models.VoucherLink(tenant_id=1, source_id=another.id, target_id=origin.id, relation_type="reversal"))
        else:
            original = origin.entries[1]
            another.entries.append(models.VoucherEntry(tenant_id=1, account_id=original.account_id,
                                                        sub_account=original.sub_account, debit=1))
    db.flush()
    result = tax_proposal(db, [tax, receipt])
    assert not result["ready_to_save"] and result["missing"]


@pytest.mark.parametrize("change", ["status", "origin", "detail", "direction", "deleted", "duplicate", "total"])
def test_review_and_post_recheck_writeoff(taxes, change):
    from app.intake_guard import ensure_postable, review_voucher
    db, doc, origin, tax, receipt = taxes
    saved = _save_reconciled_draft(db, [tax.id, receipt.id], tax_proposal(db, [tax, receipt]))
    draft = db.get(models.Voucher, saved["voucher_id"])
    review_voucher(db, draft.id, None)
    ensure_postable(db, draft)
    if change == "status":
        origin.status = "draft"
    elif change == "origin":
        origin.note = "改为其他计提"
    elif change == "detail":
        draft.entries[0].sub_account = "应交企业所得税"
    elif change == "direction":
        for entry in draft.entries:
            entry.debit, entry.credit = entry.credit, entry.debit
    elif change == "deleted":
        db.delete(db.query(models.VoucherLink).one())
    elif change == "duplicate":
        db.add(models.VoucherLink(tenant_id=1, source_id=draft.id, target_id=origin.id, relation_type="reversal"))
    elif change == "total":
        origin.total_debit = origin.total_credit = 20
    db.flush()
    with pytest.raises(HTTPException) as changed:
        ensure_postable(db, draft)
    assert changed.value.status_code == 409
    with pytest.raises(HTTPException):
        review_voucher(db, draft.id, None)


def test_preexisting_manual_link_not_treated_as_automatic(taxes):
    from app.intake_guard import ensure_postable, review_voucher
    db, doc, origin, tax, receipt = taxes
    proposal = tax_proposal(db, [tax, receipt])
    proposal.pop("origin_voucher_id")
    proposal.pop("source_entry_id")
    saved = _save_reconciled_draft(db, [tax.id, receipt.id], proposal)
    draft = db.get(models.Voucher, saved["voucher_id"])
    db.add(models.VoucherLink(tenant_id=1, source_id=draft.id, target_id=origin.id,
                              relation_type="write_off", note="原有人工关联"))
    db.flush()
    review_voucher(db, draft.id, None)
    origin.note = "人工调整"
    db.flush()
    ensure_postable(db, draft)


def test_tax_new_upload_completes_prior_slip_and_records_source(taxes):
    from app.intake_router import complete_upload, UploadSelection
    from app.intake_guard import review_voucher, ensure_postable
    from app.intake_draft_proposal import draft_proposal
    db, doc, origin, tax, receipt = taxes
    assert draft_proposal(db, [tax.id, receipt.id])["source_entry_id"] == origin.entries[1].id
    followup = UploadSelection(document_ids=[receipt.id], include_related=True)
    result = complete_upload(followup, db, None)
    assert result["status"] == "draft" and result["related_ids"] == [tax.id], result
    assert complete_upload(followup, db, None)["existing"]
    link = db.query(models.VoucherLink).one()
    assert link.source_id == result["voucher_id"] and link.target_id == origin.id
    review_voucher(db, link.source_id, None)
    ensure_postable(db, db.get(models.Voucher, link.source_id))
    assert db.query(models.Attachment).count() == 2


def test_tax_extraction_serial_conflict_late_fee_and_partial(taxes):
    text = ("税收缴款书\n纳税人识别号：" + "A" * 18 +
            "\n税款所属期：2026-11-01至2026-11-30\n缴款书号：ABC112233\n缴款序号：XYZ776655\n滞纳金：5.00")
    fields = extract_text_fields(text, "pdf")
    assert fields["tax_period"]["value"] == "2026-11-01至2026-11-30"
    assert fields["tax_payment_no"]["conflicts"] and "tax_review" in fields


@pytest.mark.parametrize("duplicate", ["serial", "period", "transaction"])
def test_duplicate_tax_sources_require_review(taxes, duplicate):
    from app.intake_router import UploadSelection, complete_upload
    db, doc, origin, tax, receipt = taxes
    if duplicate == "serial":
        doc("payment", tax_payment_no="PAY0000123", transaction_no="BANK876543")
    elif duplicate == "period":
        doc("tax_payment", tax_payment_no="PAY0000124", tax_type="印花税",
            taxpayer_id="A"*18, tax_period="2026-11-01至2026-11-30")
    else:
        doc("payment", transaction_no="BANK1234567")
    result = complete_upload(UploadSelection(document_ids=[receipt.id], include_related=True), db, None)
    assert result["status"] != "draft" and result["issues"]
    assert db.query(models.Voucher).count() == 1 and not db.query(models.VoucherLink).count()


@pytest.mark.parametrize("identified", [True, False])
def test_cross_period_accrual_upload_and_post_guard(ledger, identified):
    from app.intake_router import complete_upload, UploadSelection
    from app.intake_guard import review_voucher, ensure_postable, WRITE_OFF_MARKER
    db, doc, _ = ledger
    customer = db.query(models.Customer).one()
    customer.tax_number = "B"*18 if identified else ""
    accounts = {a.code: a for a in db.query(models.Account)}
    db.add(models.SubAccount(tenant_id=1, code="100201", name="示例银行", account_id=accounts["1002"].id))
    origin = models.Voucher(tenant_id=1, customer_id=customer.id, voucher_no="记-202610-001",
                            voucher_date=date(2026, 10, 31), status="posted", note="计提服务费",
                            total_credit=10, total_debit=10)
    origin.entries = [
        models.VoucherEntry(tenant_id=1, line_no=1, account_id=accounts["6602"].id, debit=10),
        models.VoucherEntry(tenant_id=1, line_no=2, account_id=accounts["2202"].id, credit=10),
    ]
    db.add(origin)
    db.flush()
    text = ("银行回单\n付款人：本企业\n收款人：供应商\n交易金额：10.00\n交易日期：2026-12-01"
            "\n交易状态：成功\n交易流水：BANK1234567\n付款人开户行：示例银行总行"
            "\n回单编号：BK2345678\n原计提凭证号：记-202610-001")
    fields = extract_text_fields(text, "pdf")
    if identified:
        fields["payee_tax_id"] = {"value": customer.tax_number}
    receipt = doc("payment", **{key: val["value"] for key, val in fields.items()})
    submission = UploadSelection(document_ids=[receipt.id], include_related=True)
    result = complete_upload(submission, db, None)
    assert result["status"] == "draft" and result["origin_voucher_id"] == origin.id, result
    assert WRITE_OFF_MARKER in receipt.extracted_fields
    draft = db.get(models.Voucher, result["voucher_id"])
    assert [line.account.code for line in draft.entries] == ["2202", "1002"]
    assert db.query(models.VoucherLink).one().target_id == origin.id
    assert complete_upload(submission, db, None)["existing"]
    review_voucher(db, draft.id, None)
    ensure_postable(db, draft)
    origin.entries[0].summary = "原凭证改动"
    db.flush()
    with pytest.raises(HTTPException):
        ensure_postable(db, draft)
