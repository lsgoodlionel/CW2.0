from datetime import date
import hashlib
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import models, attach_svc
from app.database import Base
from app.intake_models import IntakeDocument
from app.intake_router import (
    DocumentSelection,
    complete_upload,
    ReconcileApply,
    UploadSelection,
    reconcile_preview,
    reconcile_apply,
)
from app.intake_service import extract_text_fields, _document_type
from app.seed_accounts import ACCOUNTS
from app.seed_financial_rules import seed_financial_rule_presets
from app.tenant import set_current_tenant


@pytest.fixture()
def ledger(tmp_path, monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    monkeypatch.setattr(attach_svc, "upload_root", lambda: tmp_path)
    try:
        with Session(engine) as db:
            db.add_all(
                [
                    models.CompanyInfo(
                        tenant_id=1,
                        name="本企业",
                        tax_number="BUYER",
                        industry="制造业",
                    ),
                    models.Customer(tenant_id=1, name="供应商", tax_number="SELLER"),
                ]
            )
            db.add_all(
                models.Account(tenant_id=1, code=c, name=n, category=k, direction=d)
                for c, n, k, d in ACCOUNTS
            )
            seed_financial_rule_presets(db)

            def doc(kind, **fields):
                path = tmp_path / (str(len(list(tmp_path.iterdir()))) + ".xml")
                path.write_text(path.name)
                record = IntakeDocument(
                    tenant_id=1,
                    document_type=kind,
                    warnings=[],
                    extracted_fields={k: {"value": v} for k, v in fields.items()},
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    original_name=path.name,
                    size_bytes=path.stat().st_size,
                    stored_path=str(path),
                    mime_type="application/xml",
                )
                db.add(record)
                db.flush()
                return record

            invoice = doc(
                "invoice",
                invoice_no="12345678",
                seller_tax_id="SELLER",
                buyer_tax_id="BUYER",
                seller_name="供应商",
                buyer_name="本企业",
                order_no="ORDER123",
                tax_amount="0.00",
                total_amount="200.00",
                issued_on="2026-11-20",
                description="原材料采购",
            )
            yield db, doc, invoice
    finally:
        set_current_tenant(None)


def test_acceptance_and_receipt_across_selection(ledger):
    db, doc, invoice = ledger
    fields = extract_text_fields(
        """采购验收单
验收单号：YS123456
订单号：ORDER123
验收日期：2026-11-21
销售方名称：供应商
购买方名称：本企业
验收含税金额：200.00
验收结论：合格""",
        "test",
    )
    assert _document_type(fields, []) == "acceptance"
    record = doc("acceptance", **{k: v["value"] for k, v in fields.items()})
    selection = DocumentSelection(document_ids=[invoice.id])
    assert not reconcile_preview(selection, db, None)[0]["action"]
    params = dict(
        payer_name="本企业",
        payee_name="供应商",
        transaction_amount="200.00",
        transaction_on="2026-11-21",
    )
    receipt = doc("payment", **params)
    weak = reconcile_preview(selection, db, None)[0]
    assert weak["open_prefill"]
    assert weak["action"] is None and any("共同订单号" in issue for issue in weak["issues"])
    receipt.extracted_fields = {**receipt.extracted_fields, "order_no": invoice.extracted_fields["order_no"]}
    db.flush()
    row = reconcile_preview(selection, db, None)[0]
    assert row["action"] == "draft", row["issues"]
    assert set(row["document_ids"]) == {invoice.id, record.id, receipt.id}
    duplicate = doc("payment", **params)
    with pytest.raises(HTTPException):
        reconcile_apply(ReconcileApply(**row), db, None)
    duplicate.tenant_id = 2
    db.flush()
    saved = reconcile_apply(ReconcileApply(**row), db, None)
    voucher = db.get(models.Voucher, saved["voucher_id"])
    assert voucher.status == "draft" and len(voucher.attachments) == 3
    assert str(voucher.voucher_date) == "2026-11-21"


def test_exact_claim_reference_rechecked(ledger):
    db, doc, invoice = ledger
    claim = models.ExpenseClaim(
        tenant_id=1, claim_no="BX123456", total_amount=200, status="draft"
    )
    db.add(claim)
    invoice.extracted_fields = dict(
        invoice.extracted_fields, claim_no={"value": claim.claim_no}
    )
    db.flush()
    row = reconcile_preview(DocumentSelection(document_ids=[invoice.id]), db, None)[0]
    assert row["action"] == "claim"
    claim.total_amount = 201
    db.flush()
    with pytest.raises(HTTPException):
        reconcile_apply(ReconcileApply(**row), db, None)
    claim.total_amount = 200
    db.flush()
    reconcile_apply(ReconcileApply(**row), db, None)
    assert invoice.expense_claim_id == claim.id and claim.status == "draft"


def test_reverse_claim_requires_seller_tax_number(ledger):
    db, doc, invoice = ledger
    claim = models.ExpenseClaim(
        tenant_id=1,
        claim_no="BX123456",
        total_amount=200,
        status="draft",
        reason="发票号：12345678",
    )
    db.add(claim)
    db.flush()
    selection = DocumentSelection(document_ids=[invoice.id])
    assert reconcile_preview(selection, db, None)[0]["action"] is None
    claim.note = "销售方税号：SELLER"
    db.flush()
    assert reconcile_preview(selection, db, None)[0]["claim_id"] == claim.id

def test_open_prefill_is_read_only_for_orphan_and_sales_invoice(ledger):
    db, doc, invoice = ledger
    def read(document):
        return reconcile_preview(DocumentSelection(document_ids=[document.id]), db, None)[0]
    assert read(invoice)["open_prefill"]
    sale = doc("invoice", invoice_no="23456789", seller_tax_id="BUYER", seller_name="本企业",
               buyer_tax_id="THIRD", buyer_name="客户", total_amount="50", description="技术服务")
    assert read(sale)["open_prefill"] and read(sale)["action"] is None
    sale.warnings = ["金额待核对"]
    db.flush()
    assert not read(sale)["open_prefill"]
    bank = doc("payment", description="客户回款")
    assert read(bank)["open_prefill"] and read(bank)["action"] is None
    assert not read(doc("acceptance", description="验收"))["open_prefill"]


def test_complete_upload_saves_unique_group_once_and_checks_originals(ledger):
    from pathlib import Path
    from app.intake_guard import IntakePostingReview
    db, doc, invoice = ledger
    single = DocumentSelection(document_ids=[invoice.id])
    assert complete_upload(single, db, None)["status"] == "prefill"
    record = doc("acceptance", order_no="ORDER123", acceptance_no="YS123456",
                 acceptance_on="2026-11-21", acceptance_status="合格", settlement_status="未付款",
                 seller_name="供应商", buyer_name="本企业", total_amount="200.00")
    both = DocumentSelection(document_ids=[invoice.id, record.id])
    assert complete_upload(single, db, None)["status"] == "prefill"
    original = Path(record.stored_path)
    payload = original.read_bytes()
    original.write_bytes(b"changed")
    with pytest.raises(HTTPException) as exc:
        complete_upload(both, db, None)
    assert exc.value.status_code == 409 and db.query(models.Voucher).count() == 0
    original.write_bytes(payload)
    result = complete_upload(both, db, None)
    assert result["status"] == "draft" and not result["existing"] and result["matched_rule"]
    assert invoice.voucher_id == record.voucher_id == result["voucher_id"]
    assert db.query(models.Voucher).one().status == "draft"
    assert db.query(IntakePostingReview).one().reviewed_at is None
    again = complete_upload(both, db, None)
    assert again["existing"] and again["voucher_id"] == result["voucher_id"]
    assert db.query(models.Voucher).count() == 1


def test_complete_upload_never_confirms_weak_payment_or_multiple_groups(ledger):
    db, doc, invoice = ledger
    receipt = doc("payment", payer_name="本企业", payee_name="供应商",
                  transaction_amount="200.00", transaction_on="2026-11-20")
    pair = DocumentSelection(document_ids=[invoice.id, receipt.id])
    result = complete_upload(pair, db, None)
    assert result["status"] == "prefill" and any("共同订单号" in issue for issue in result["issues"])
    extra = doc("payment", transaction_amount="100.00")
    group = DocumentSelection(document_ids=[invoice.id, receipt.id, extra.id])
    assert complete_upload(group, db, None)["status"] == "review"
    assert db.query(models.Voucher).count() == 0


@pytest.mark.parametrize("kind", ["invoice", "payment"])
def test_single_auto_uses_only_scoped_ready_basis(ledger, monkeypatch, kind):
    from app import intake_draft_proposal
    from app.intake_guard import IntakePostingReview

    db, doc, invoice = ledger
    if kind == "payment":
        source = doc(kind, transaction_amount="18.00", payer_name="本企业",
                     transaction_no="BK123456", transaction_on="2026-11-30", description="银行手续费")
        basis, context, codes = "bank_receipt", "银行回单业务已核实", ("6603", "1002")
    else:
        source = invoice
        source.extracted_fields = dict(invoice.extracted_fields, service_period={"value": "2026-11"},
                                       description={"value": "通讯费"}, total_amount={"value": "18.00"})
        basis, context, codes = "telecom_bill", "尚未付款", ("6602", "2202")
    accounts = {a.code: a.id for a in db.query(models.Account)}
    proposal = dict(ready_to_save=True, auto_basis=None, missing=[], note="核对单张草稿",
                    voucher_date="2026-11-30", business_context=context, customer_id=None,
                    matched_rule={"name": "本账套测试规则"}, entries=[
                        dict(account_id=accounts[codes[0]], debit="18.00", credit="0.00"),
                        dict(account_id=accounts[codes[1]], credit="18.00", debit="0.00"),
                    ])

    def single(db, ids, *, allow_model):
        assert ids == [source.id] and not allow_model
        return proposal

    monkeypatch.setattr(intake_draft_proposal, "draft_proposal", single)
    selection = DocumentSelection(document_ids=[source.id])
    assert complete_upload(selection, db, None)["status"] == "prefill"
    proposal["auto_basis"] = basis
    proposal["ready_to_save"] = False
    assert complete_upload(selection, db, None)["status"] == "prefill"
    proposal["ready_to_save"] = True
    original = source.extracted_fields
    for key in ["description", "transaction_on" if kind == "payment" else "service_period"]:
        source.extracted_fields = {k: v for k, v in original.items() if k != key}
        assert complete_upload(selection, db, None)["status"] == "prefill"
    source.extracted_fields = original
    row = reconcile_preview(selection, db, None)[0]
    assert row["action"] == "draft" and row["token"]
    peer = doc("payment", transaction_no="BK123456", transaction_amount="18.00",
               transaction_on="2026-11-30", payer_name="本企业")
    assert complete_upload(selection, db, None)["status"] == "prefill"
    with pytest.raises(HTTPException):
        reconcile_apply(ReconcileApply(**row), db, None)
    peer.tenant_id = 2
    db.flush()
    history = models.Voucher(tenant_id=1, voucher_no="记-202611-001",
                             voucher_date=date(2026,11,29), total_debit=18, total_credit=18)
    db.add(history)
    db.flush()
    assert complete_upload(selection, db, None)["status"] == "prefill"
    history.tenant_id = 2
    db.flush()
    result = complete_upload(selection, db, None)
    assert result["status"] == "draft" and not result["existing"]
    assert complete_upload(selection, db, None)["voucher_id"] == source.voucher_id
    assert db.query(IntakePostingReview).one().reviewed_at is None


@pytest.mark.parametrize("period,suffix,save", [
    ("202610", "", True), ("202609", "", False), ("202610", "已付款", False),
    ("202610", "账期：202609", False), ("202612", "", False),
])
def test_real_bill_path_and_duplicate(ledger, period, suffix, save):
    db, doc, invoice = ledger
    fields = extract_text_fields(
        f"电子发票（普通发票）\n*电信服务*通信服务费\n合 计 ¥200.00 *\n账期：{period}\n{suffix}", "pdf")
    invoice.extracted_fields = {**{k: v for k, v in invoice.extracted_fields.items()
                                   if k not in ("tax_amount", "description", "net_amount")}, **fields}
    account = db.query(models.Account).filter_by(code="6602").one()
    db.add(models.SubAccount(tenant_id=1, account_id=account.id, name="通讯费", code="660299"))
    db.flush()
    result = complete_upload(DocumentSelection(document_ids=[invoice.id]), db, None)
    assert (result["status"] == "draft") == save, result
    if save:
        voucher = db.get(models.Voucher, result["voucher_id"])
        assert voucher.voucher_date == date(2026, 10, 31)
        assert voucher.total_debit == 200 and "暂估" in voucher.note
        assert any(entry.sub_account_id for entry in voucher.entries)
        # 模拟旧账仅留凭证附件，原收集记录不存在。
        db.delete(invoice)
        db.flush()
        from app.intake_draft_proposal import draft_proposal
        duplicate = doc("invoice")
        duplicate.extracted_fields = invoice.extracted_fields
        duplicate.sha256, duplicate.size_bytes = invoice.sha256, invoice.size_bytes
        duplicate.stored_path = invoice.stored_path
        db.flush()
        proposal = draft_proposal(db, [duplicate.id])
        assert any("相同原件已关联" in warning for warning in proposal["warnings"])
        assert not proposal["ready_to_save"]
        assert db.query(models.Voucher).count() == 1


def _paid_book_group(doc):
    number = "BOOK20260915"
    invoice = doc("invoice", buyer_name="本企业", buyer_tax_id="BUYER", seller_name="供应商",
                  seller_tax_id="SELLER", invoice_no="10002000300040005000", order_no=number,
                  issued_on="2026-09-17", currency="CNY", total_amount="34.60")
    invoice.extracted_fields = {**invoice.extracted_fields, "description": {
        "source": "pdf:text:page1", "value": "*印刷品*合成图书 无 1 34.6 34.60 ***免税",
    }}
    order = doc("order", order_no=number, total_amount="34.60", order_paid_amount="34.60",
                order_status="已完成", settlement_status="已付款", payment_method="银行卡支付",
                order_paid_on="2026-09-15", currency="CNY")
    return invoice, order


def test_completed_paid_book_creates_one_balanced_review_draft_with_originals(ledger):
    from decimal import Decimal
    from app.intake_draft_proposal import draft_proposal
    from app.intake_guard import pending_order_review, review_voucher

    db, doc, _ = ledger
    invoice, order = _paid_book_group(doc)
    order.extracted_fields = {k: v for k, v in order.extracted_fields.items() if k not in {"order_paid_amount", "order_status"}}
    order.extracted_fields = {**order.extracted_fields, "total_amount": {
        "value": "34.60", "source": "image:ocr", "original_text": "实付款 合计¥34.6",
    }}
    ids = [invoice.id, order.id]
    preview = draft_proposal(db, ids, allow_model=False)
    assert preview["ready_to_save"] and not preview["missing"], preview
    assert preview["voucher_date"] == "2026-09-15" and preview["invoice_date"] == "2026-09-17"
    assert preview["matched_rule"]["code"] == "intake_paid_order_exempt_office"
    assert [(db.get(models.Account, e["account_id"]).code, e["debit"], e["credit"])
            for e in preview["entries"]] == [("6602", "34.60", "0"), ("2241", "0", "34.60")]

    result = complete_upload(UploadSelection(document_ids=ids, include_related=True), db, None)
    assert result["status"] == "draft", result
    voucher = db.get(models.Voucher, result["voucher_id"])
    assert voucher.status == "draft" and voucher.total_credit == voucher.total_debit == Decimal("34.60")
    assert {f.kind for f in voucher.attachments} == {"invoice", "other"}
    assert "实际付款人" in pending_order_review(db, voucher)
    with pytest.raises(HTTPException, match="修改电商订单待核对分录"):
        review_voucher(db, voucher.id, None)
    again = complete_upload(UploadSelection(document_ids=ids, include_related=True), db, None)
    assert again["voucher_id"] == voucher.id and db.query(models.Voucher).count() == 1


@pytest.mark.parametrize("change", [
    {"order_paid_amount": "33.60"}, {"order_status": "待收货"}, {"currency": "USD"},
    {"order_no": "DIFFERENT01"}, {"delivery_on": "2026-09-20"}, {"order_paid_on": ""},
])
def test_paid_book_does_not_promote_conflicting_or_unpaid_order(ledger, change):
    from app.intake_draft_proposal import draft_proposal

    db, doc, _ = ledger
    invoice, order = _paid_book_group(doc)
    order.extracted_fields = {**order.extracted_fields, **{k: {"value": v} for k, v in change.items()}}
    assert not draft_proposal(db, [invoice.id, order.id], allow_model=False)["ready_to_save"]


def test_paid_order_only_pre_fills_identified_fields_when_category_or_original_conflicts(ledger):
    from app.intake_draft_proposal import draft_proposal

    db, doc, _ = ledger
    invoice, order = _paid_book_group(doc)
    invoice.extracted_fields = {**invoice.extracted_fields, "description": {
        "source": "pdf:text:page1", "value": "*日用杂品*用途未说明 无 1 34.6 34.60 ***免税",
    }}
    ids = [invoice.id, order.id]
    preview = draft_proposal(db, ids, allow_model=False)
    assert preview["voucher_date"] == "2026-09-15" and not preview["entries"]
    assert not preview["ready_to_save"] and any("用途规则" in m for m in preview["missing"])
    invoice.extracted_fields = {**invoice.extracted_fields, "description": {
        "source": "pdf:text:page1", "value": "*印刷品*合成图书 无 1 34.6 34.60 ***免税",
    }}
    doc("acceptance", order_no="BOOK20260915")
    preview = draft_proposal(db, ids, allow_model=False)
    assert not preview["ready_to_save"] and any("完整范围" in m for m in preview["missing"])


def test_ordinary_daily_supplies_paid_order_creates_provisional_voucher(ledger):
    from decimal import Decimal
    from pathlib import Path
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen.canvas import Canvas
    from app.intake_prefill import invoice_amount_fields
    from app.intake_draft_proposal import draft_proposal

    db, doc, _ = ledger
    invoice, order = _paid_book_group(doc)
    invoice.extracted_fields = {**invoice.extracted_fields, **{
        field: {"value": value, "source": "pdf:text:page1"}
        for field, value in dict(description="*日用杂品*日用品", total_amount="96.92").items()
    }}
    path = Path(invoice.stored_path).with_suffix(".pdf")
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    page = Canvas(str(path))
    page.setFont("STSong-Light", 12)
    for index, line in enumerate((
        "电子发票（普通发票）", "发票号码：10002000300040005000", "金额 税率 税额",
        "*日用杂品*日用品 104.25 13% 13.55", "折扣 -18.48 13% -2.40", "价税合计：96.92",
    )):
        page.drawString(30, 680 - index * 24, line)
    page.save()
    invoice.stored_path = str(path)
    invoice.original_name = path.name
    invoice.mime_type = "application/pdf"
    invoice.size_bytes = path.stat().st_size
    invoice.sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    original = dict(invoice.extracted_fields)
    recovered = invoice_amount_fields(invoice)
    assert recovered["tax_amount"]["value"] == "11.15", recovered
    assert recovered["net_amount"]["value"] == "85.77" and invoice.extracted_fields == original
    order.extracted_fields = {**order.extracted_fields, **{
        field: {"value": value} for field, value in dict(
            order_paid_on="2026-09-04", order_paid_amount="96.92", total_amount="96.92").items()
    }}
    ids = [invoice.id, order.id]
    proposal = draft_proposal(db, ids, allow_model=False)
    assert proposal["ready_to_save"] and proposal["voucher_date"] == "2026-09-04", proposal
    assert proposal["matched_rule"]["code"] == "intake_paid_order_ordinary"
    from app.intake_checklist import build
    assert build([invoice, order])["category"] == "办公用品"
    assert "实际付款人" in " ".join(proposal["review_notes"])
    saved = complete_upload(UploadSelection(document_ids=ids, include_related=True), db, None)
    voucher = db.get(models.Voucher, saved["voucher_id"])
    assert voucher.status == "draft" and voucher.total_debit == voucher.total_credit == Decimal("96.92")
    assert len(voucher.attachments) == 2


def test_reimbursement_checklist_preserves_ambiguous_and_foreign_cases(ledger):
    from app.intake_checklist import build

    _, doc, _ = ledger
    mixed = doc("invoice", description="*日用杂品*日用品 *印刷品*图书")
    cable = doc("invoice", description="*移动通信设备*手机转接头")
    local = doc("order", currency="CNY", original_currency="人民币")
    foreign = doc("order", currency="CNY", original_currency="USD")
    assert build([mixed])["category"] == "待分类"
    extracted = extract_text_fields("电子发票（普通发票）\n*日用杂品*日用品 10.00\n*印刷品*图书 30.00", "pdf")
    mixed.extracted_fields = extracted
    assert build([mixed])["category"] == "待分类"
    assert "\n" in extracted["invoice_items"]["value"]
    assert build([cable])["category"] == "易耗品"
    assert "原始发票" in build([local])["items"][0]["label"]
    assert "境外订单" in build([foreign])["items"][0]["label"]
