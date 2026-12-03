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
    ReconcileApply,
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
    assert not weak["open_prefill"]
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
