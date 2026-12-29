from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from openpyxl import Workbook

from app import models
from app.intake_manifest import recognize_manifest
from app.intake_router import (DocumentSelection, PreVoucherDecision, complete_upload,
                               reconcile_preview, review_pre_voucher)
from tests.test_intake_reconcile import ledger


@pytest.mark.parametrize("decision", ["confirm", "reject"])
def test_pre_voucher_review_survives_refresh_and_retry(ledger, decision):
    db, doc, invoice = ledger
    receipt = doc("payment", payer_name="本企业", payee_name="供应商",
                  transaction_amount="200.00", transaction_on="2026-11-20")
    ids = [receipt.id, invoice.id]
    selected = DocumentSelection(document_ids=ids)
    number = complete_upload(selected, db, None)["pre_voucher_number"]
    db.expire_all()
    pre = reconcile_preview(selected, db, None)[0]["pre_voucher"]
    assert pre["number"] == number and len(pre["facts"]) == 2
    from app.intake_vouchers import create_draft
    with pytest.raises(HTTPException, match="待初审") as error:
        create_draft(db, ids, SimpleNamespace(status="draft"))
    assert error.value.status_code == 409
    request = PreVoucherDecision(document_ids=ids, token=pre["token"], decision=decision, reason="已比对原件")
    assert review_pre_voucher(request, db, None) == review_pre_voucher(request, db, None)
    assert invoice.extracted_fields["_pre_vouchers"][number]["status"] == decision
    assert not any(r.get("pre_voucher") for r in reconcile_preview(selected, db, None))
    assert db.query(models.Voucher).count() == 0
    assert bool(receipt.extracted_fields.get("_manual_relation")) == (decision == "confirm")


def test_manifest_alone_and_changed_evidence(ledger, tmp_path):
    db, doc, invoice = ledger
    invoice.original_name = "01_发票.pdf"
    order = doc("order", order_no="ORDER123")
    order.original_name = "01_订单.pdf"
    book = Workbook()
    book.active.append(["序号", "金额", "发票号码", "附件清单"])
    book.active.append([1, 200, "12345678", "发票、订单明细"])
    path = tmp_path / "sheet.xlsx"
    book.save(path)
    fields, kind, _ = recognize_manifest(path)
    sheet = doc(kind)
    sheet.extracted_fields = fields
    db.flush()
    result = reconcile_preview(DocumentSelection(document_ids=[sheet.id]), db, None)
    row = next(r for r in result if r.get("pre_voucher"))
    assert row["pre_voucher"]["sources"] == [(sheet.id, 2)]
    Path(sheet.stored_path).write_bytes(b"changed")
    request = PreVoucherDecision(document_ids=row["document_ids"], token=row["pre_voucher"]["token"],
                                 decision="confirm", reason="核对原件")
    with pytest.raises(HTTPException) as exc:
        review_pre_voucher(request, db, None)
    assert exc.value.status_code == 409 and db.query(models.Voucher).count() == 0


def test_same_currency_conflict_and_overlapping_payment_dates(ledger):
    from app.intake_pre_vouchers import preliminary_rows

    db, doc, _ = ledger
    order = doc("order", order_no="ABC98765", payment_provider="PayPal", currency="USD",
                total_amount="19.00", platform_dates="2026-10-01")
    order.original_name = "03_订单.png"
    banks = [doc("payment_proof", transaction_on="2026-10-01", original_currency=currency,
                 original_amount="100.00", transaction_amount="100.00", statement_descriptor="PAYPAL")
             for currency in ("USD", "CNY", "CNY")]
    for seq, bank in zip(("03", "03", "04"), banks):
        bank.original_name = seq + "_扣款.png"
    row, = preliminary_rows([order, *banks], 1, [order.id], [])
    assert row["document_ids"] == sorted([order.id, banks[1].id])
    assert row["pre_voucher"]["alternatives"] == [sorted([order.id, banks[2].id])]
    assert row["context"] == "平台消费待核对"


def test_reverse_order_records_verified_page_position(ledger):
    from hashlib import sha256
    from reportlab.pdfgen.canvas import Canvas
    from app.intake_pre_vouchers import reverse_orders
    db, doc, _ = ledger
    order = doc("order", order_no="PO123456789", total_amount="101.25")
    bill = doc("invoice", total_amount="101.25")
    path = Path(bill.stored_path)
    canvas = Canvas(str(path))
    canvas.drawString(20, 70, "Invoice")
    canvas.showPage()
    canvas.drawString(20, 70, "Ref PO123456789")
    canvas.save()
    bill.mime_type = "application/pdf"
    bill.size_bytes = path.stat().st_size
    bill.sha256 = sha256(path.read_bytes()).hexdigest()
    pair, reason = next(reverse_orders([order, bill]))
    assert pair == [bill, order] and "第 2 页" in reason and "5–15" in reason
    bill.sha256 = "0" * 64
    assert not list(reverse_orders([order, bill]))
