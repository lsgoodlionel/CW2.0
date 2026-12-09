"""共同费用的三件证据链，只生成本企业实际份额。"""
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import models
from app.intake_guard import review_voucher
from app.intake_router import UploadSelection, complete_upload
from app.intake_service import _document_type, extract_text_fields, validation_warnings
from app.intake_split import MARKER, SPLIT, STATEMENT, split_groups, split_issue, split_proposal
from app.intake_split_router import SplitReview, review_split, split_status
from app.tenant import set_current_tenant
from tests.test_intake_reconcile import ledger  # noqa: F401


PARTIES = """分割单号：FG20261203
开具方名称：分割甲
开具方税号：913000000000000001
受益方名称：受益乙
受益方税号：913000000000000002
费用所属期：2026年10月"""
SHEET = """共同费用分割单
原发票号码：12345678901234567890
原票销方税号：913000000000000003
原票价税合计：500.00
开具方承担金额：300.00
受益方承担金额：200.00
分摊依据：实际用量
分摊总量：100
受益方用量：40
费用项目：办公电费
审批结论：已通过
""" + PARTIES
PAID = """银行回单
交易日期：2026-10-31
交易金额：200.00
交易流水号：TR20261031
交易状态：成功
付款人：受益乙
收款人：分割甲
分割单号：FG20261203"""
UNPAID = """分割结算确认单
结算状态：代垫未付
结算金额：200.00
确认日期：2026-10-31
双方确认：已确认
""" + PARTIES
ADMIN = SimpleNamespace(id=3, is_super_admin=False, _is_tenant_admin=True)


def _document(doc, text):
    values = extract_text_fields(text, "pdf")
    warnings = validation_warnings(values)
    row = doc(_document_type(values, warnings))
    row.extracted_fields = values
    row.warnings = warnings
    return row


def make_group(ledger, *, paid=True):
    db, doc, _ = ledger
    company = db.scalar(select(models.CompanyInfo))
    company.name, company.tax_number = "受益乙", "913000000000000002"
    db.add(models.Customer(tenant_id=1, name="分割甲", tax_number="913000000000000001"))
    expense = db.scalar(select(models.Account).where(models.Account.code == "6602"))
    db.add(models.SubAccount(tenant_id=1, account_id=expense.id, name="水电费", code="660260"))
    sheet = _document(doc, SHEET + ("\n结算状态：已付款" if paid else "\n结算状态：代垫未付"))
    invoice = doc("invoice", buyer_name="分割甲", buyer_tax_id="913000000000000001",
                  seller_name="电力丙", seller_tax_id="913000000000000003",
                  invoice_type="普通发票", invoice_no="12345678901234567890", issued_on="2026-10-29",
                  total_amount="500.00", description="办公电费")
    settlement = _document(doc, PAID if paid else UNPAID)
    db.flush()
    assert sheet.document_type == SPLIT and settlement.document_type == ("payment" if paid else STATEMENT)
    assert MARKER not in sheet.extracted_fields
    return db, [sheet, invoice, settlement]


def decide(db, sheet, verify=True, token=None):
    token = token or split_status(sheet.id, db, ADMIN)["review_token"]
    payload = SplitReview(review_token=token, decision="verify" if verify else "revoke", evidence_checked=True)
    return review_split(sheet.id, payload, db, ADMIN)


@pytest.mark.parametrize("paid", [True, False])
def test_split_evidence_review_and_amount(ledger, paid):
    db, docs = make_group(ledger, paid=paid)
    sheet, invoice, settlement = docs
    assert not split_proposal(db, docs)
    assert "原发票" in split_issue([sheet, settlement])
    assert "未付" in split_issue([sheet, invoice])
    assert not split_proposal(db, [sheet, invoice])
    assert len(split_groups(db, docs)) == 1
    status = split_status(sheet.id, db, ADMIN)
    assert not status["issue"], status["issue"]
    assert decide(db, sheet)["verified"]
    proposal = split_proposal(db, docs)
    assert proposal and proposal["ready_to_save"]
    assert [db.get(models.Account, e["account_id"]).code for e in proposal["entries"]] == [
        "6602", "1002" if paid else "2241"]
    assert sum(Decimal(e["debit"]) for e in proposal["entries"]) == 200
    assert sum(Decimal(e["credit"]) for e in proposal["entries"]) == 200
    assert not decide(db, sheet, False)["verified"]
    assert not split_proposal(db, docs)


@pytest.mark.parametrize("idx,key,value", [
    (0, "split_receiver_tax", "913000000000000009"), (0, "split_basis", "估计"),
    (0, "issuer_share", "299.99"), (0, "split_approval", "拒绝"), (0, "receiver_units", "39.99"),
    (1, "buyer_tax_id", "913000000000000009"), (1, "seller_tax_id", "913000000000000009"),
    (1, "invoice_type", "专用发票"), (1, "issued_on", "2026-11-02"), (1, "total_amount", "499.99"),
    (2, "transaction_amount", "500"), (2, "payee_name", "收款丁"), (2, "transaction_status", "失败"),
    (2, "split_no", "FG10009999"), (2, "transaction_on", "2026-11-01")
])
def test_no_split_if_evidence_changed(ledger, idx, key, value):
    db, docs = make_group(ledger)
    sheet = docs[0]
    token = split_status(sheet.id, db, ADMIN)["review_token"]
    docs[idx].extracted_fields = {**docs[idx].extracted_fields, key: {"value": value}}
    db.flush()
    with pytest.raises(HTTPException) as exc:
        decide(db, sheet, token=token)
    assert exc.value.status_code == 409
    assert split_status(sheet.id, db, ADMIN)["issue"]
    assert not split_proposal(db, docs)


def test_split_rejected_cross_tenant_and_unqualified_user(ledger):
    db, docs = make_group(ledger)
    sheet = docs[0]
    with pytest.raises(HTTPException) as exc:
        split_status(sheet.id, db, None)
    assert exc.value.status_code == 403
    set_current_tenant(2)
    try:
        assert split_groups(db, docs) == []
        with pytest.raises(HTTPException) as exc:
            split_status(sheet.id, db, ADMIN)
        assert exc.value.status_code == 404
    finally:
        set_current_tenant(1)


@pytest.mark.parametrize("paid", [True, False])
def test_full_upload_reuses_one_draft_and_revocation_blocks_review(ledger, paid):
    db, docs = make_group(ledger, paid=paid)
    sheet, invoice, settlement = docs
    first = UploadSelection(document_ids=[d.id for d in docs], include_related=True)
    pending = complete_upload(first, db, ADMIN)
    assert pending["status"] == "review"
    assert not db.scalar(select(models.Voucher.id))
    decide(db, sheet)
    saved = complete_upload(first, db, ADMIN)
    assert saved["status"] == "draft", saved
    voucher = db.get(models.Voucher, saved["voucher_id"])
    assert voucher.tenant_id == 1 and voucher.total_debit == Decimal("200.00")
    assert len(voucher.attachments) == 3
    assert complete_upload(first, db, ADMIN)["voucher_id"] == voucher.id
    assert review_voucher(db, voucher.id, ADMIN.id).fingerprint
    decide(db, sheet, verify=False)
    with pytest.raises(HTTPException) as exc:
        review_voucher(db, voucher.id, ADMIN.id)
    assert exc.value.status_code == 409


def test_split_restore_keeps_evidence_but_not_approval(ledger, monkeypatch, tmp_path):
    import io
    import json
    import zipfile
    from app.config import settings
    from app.intake_models import IntakeDocument
    from app.routers import data_io
    from app.tenant import install_tenant_isolation
    install_tenant_isolation()
    db, docs = make_group(ledger)
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(settings, "deploy_mode", "saas")
    db.add(models.Tenant(id=1, name="演示", code="demo"))
    db.flush()
    decide(db, docs[0])
    with zipfile.ZipFile(io.BytesIO(data_io.build_backup_zip(db))) as archive:
        payload = json.loads(archive.read("data.json"))
        assert any(MARKER in d["extracted_fields"] for d in payload["intake_documents"])
        data_io._restore(db, archive, payload)
    restored = db.scalar(select(IntakeDocument).where(IntakeDocument.document_type == SPLIT))
    assert restored and MARKER not in restored.extracted_fields
    assert restored.extracted_fields["split_no"]["value"] == "FG20261203"
