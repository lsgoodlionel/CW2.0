from decimal import Decimal

import pytest

from app import models
from app.intake_invoice_totals import text_totals
from app.intake_reconcile import reconcile
from app.intake_relation_candidates import APPLE_REVIEW, TRAVEL_REVIEW
from tests.test_intake_reconcile import ledger  # noqa: F401


@pytest.mark.parametrize("sign", ["-", "−"])
def test_discount_sign(sign):
    table = f"金额 税率 税额\n商品 50.00 13% 6.50\n折扣 {sign}10.00 13% {sign}1.30\n价税合计 45.20"
    assert text_totals(table, Decimal("45.20"))[:2] == (Decimal("40"), Decimal("5.20"))


def test_conflicting_printed_subtotals():
    table = "合计 40.00 5.20\n合计 43.00 5.20\n价税合计 45.20"
    assert text_totals(table, Decimal("45.20")) is None


@pytest.mark.parametrize("duplicate", [False, True])
def test_only_new_trip_selected(ledger, duplicate):
    db, doc, _ = ledger
    inv = doc("invoice", description="网约车", seller_name="合成出行公司", total_amount="19.70",
              issued_on="2026-09-13")
    fields = dict(travel_platform="合成出行", service_from="2026-09-12",
                  service_until="2026-09-12", total_amount="19.70")
    trip = doc("travel_itinerary", **fields)
    if duplicate:
        doc("travel_itinerary", **fields)
    rows = reconcile(db, 1, [trip.id], False)
    matches = [r for r in rows if TRAVEL_REVIEW in r["evidence"]]
    assert len(matches) == (0 if duplicate else 1)
    if matches:
        assert set(matches[0]["document_ids"]) == {trip.id, inv.id}
        assert not matches[0]["action"] and not matches[0]["open_prefill"]


@pytest.mark.parametrize("settled,expected", [("81.47", True), ("81.48", False)])
def test_two_explicit_cny_settlements(ledger, settled, expected):
    db, doc, _ = ledger
    detail = doc("payment_proof", payment_provider="PayPal", paypal_transaction_id="PAY123456",
                 merchant="Apple Inc", currency="CNY", transaction_amount="81.47",
                 transaction_on="2026-09-13")
    card = doc("payment_proof", statement_descriptor="PP*APPLE.COM/BILL", card_last4="5555",
               currency="CNY", transaction_amount=settled, transaction_on="2026-09-14")
    rows = reconcile(db, 1, [detail.id, card.id], False)
    assert any(APPLE_REVIEW in r["evidence"] for r in rows) == expected
    assert all(not r.get("action") for r in rows)


@pytest.mark.parametrize("items,expected", [("生产用原材料", True), ("数据线", False)])
def test_acceptance_scene_from_printed_items(ledger, items, expected):
    db, doc, invoice = ledger
    invoice.extracted_fields = {**invoice.extracted_fields, "description": {"value": "采购"},
                                "invoice_items": {"value": items}}
    receipt = doc("acceptance", acceptance_no="YS123456", order_no="ORDER123", acceptance_on="2026-11-21",
                  seller_name="供应商", buyer_name="本企业", total_amount="200.00",
                  acceptance_status="合格", settlement_status="未付款")
    row, = reconcile(db, 1, [receipt.id], False)
    assert (row.get("action") == "draft") == expected
    if expected:
        assert row["context"] == "材料已验收尚未付款"
        assert set(row["document_ids"]) == {invoice.id, receipt.id}
    assert db.query(models.Voucher).count() == 0


def test_overprinted_invoice_separates_subtotal_and_gross():
    from app.intake_invoice_totals import printed_currency_totals

    labels = [(10, 70, "合 计"), (10, 70, "合计"), (10, 85, "小计"), (10, 40, "价税合计(大写)"),
              (140, 40, "(小写)")]
    amounts = [(100, 69, "¥30.00"), (190, 69, "¥3.90"), (170, 39, "¥33.90"),
               (100, 84, "¥11.00"), (190, 84, "¥1.43")]
    result = dict(printed_currency_totals(labels + amounts))
    assert [result[k][-1] for k in ("net_amount", "tax_amount", "total_amount")] == [
        Decimal("30.00"), Decimal("3.90"), Decimal("33.90")]
    assert not printed_currency_totals(labels + amounts + [(160, 69, "¥3.90")])
    assert not printed_currency_totals(labels[:-1] + amounts)


def test_merchant_receipt_preserves_dollar_symbol_without_inventing_currency():
    from app.intake_service import _document_type, extract_text_fields

    text = ("Purchases from Apple\nReceipt\nMarch 2, 2026\nOrder ID:\nABC123456\nApple Account:\n"
            "Billing and Payment\nSubtotal\n$12.00\nPayPal\n$12.90")
    fields = extract_text_fields(text, "pdf:text:page1")
    assert _document_type(fields, []) == "order"
    assert fields["order_date"]["value"] == "2026-03-02"
    assert fields["receipt_total"]["value"] == "12.90"
    assert fields["receipt_currency"]["value"] == "$"
    assert "settlement_status" not in fields and "original_currency" not in fields
    assert "merchant_receipt" not in extract_text_fields(text.replace("Order ID:", "Memo:"), "pdf")


def test_late_trip_is_only_a_review_suggestion(ledger):
    from app.intake_relation_candidates import LATE_TRAVEL_REVIEW
    db, doc, _ = ledger
    inv = doc("invoice", seller_name="合成市测试出行公司", description="客运", total_amount="18.20",
              issued_on="2026-09-13", invoice_no="10000001")
    trip = doc("travel_itinerary", travel_platform="测试出行", service_from="2026-05-01",
               service_until="2026-05-02", total_amount="18.20")
    inv.original_name, trip.original_name = "08_发票.pdf", "08_行程.pdf"
    row, = reconcile(db, 1, [trip.id], False)
    assert LATE_TRAVEL_REVIEW in row["evidence"] and not row["action"] and not row["open_prefill"]
    trip.original_name = "09_行程.pdf"
    assert not any(LATE_TRAVEL_REVIEW in r["evidence"] for r in reconcile(db, 1, [trip.id], False))


def test_repeated_labels_at_same_coordinates_preserve_party_columns():
    from app.intake_service import _invoice_columns

    blocks = [(10, 300, "购购购"), (300, 300, "销"), (300.02, 300, "销"),
              (31, 298, "名称：名称："), (48, 298, "测试买方"), (340, 298, "测试卖方"),
              (30, 267, "纳税人识别号"), (312, 267, "纳税人识别号"),
              (140, 267, "BUYER00000000001"), (440, 267, "SELLER0000000001"),
              (395, 352, "发票号码："), (395.01, 351.99, "发票号码："), (460, 352, "12345678901234567890"),
              (395, 333, "开票日期："), (395.02, 333, "开票日期："), (460, 333, "2026年03月10日")]
    fields = {}
    _invoice_columns(fields, blocks, 1)
    assert {k: fields[k]["value"] for k in ("buyer_name", "seller_name", "issued_on", "invoice_no")} == {
        "buyer_name": "测试买方", "seller_name": "测试卖方", "issued_on": "2026-03-10",
        "invoice_no": "12345678901234567890"}
    fields = {}
    _invoice_columns(fields, blocks + [(395, 394, "发票号码：")], 1)
    assert "invoice_no" not in fields


def test_receipt_cover_identifies_order_without_borrowing_another_page_amount():
    from app.intake_service import _document_type, extract_text_fields

    cover = "Purchases from Apple\nReceipt\nApril 4, 2026\nOrder ID:\nABC123456"
    fields = extract_text_fields(cover, "pdf:text:page1")
    assert _document_type(fields, []) == "order"
    assert fields["order_no"]["value"] == "ABC123456"
    assert fields["order_date"]["value"] == "2026-04-04"
    assert not {"receipt_total", "transaction_amount", "settlement_status"}.intersection(fields)
    competing = extract_text_fields(cover + "\nOrder ID:\nDEF234567", "pdf:text:page1")
    assert "merchant_receipt" not in competing
    tail = extract_text_fields("Apple Account:\nBilling and Payment\nPayPal\n$39.00", "pdf:text:page2")
    assert not {"merchant_receipt", "receipt_total", "order_no"}.intersection(tail)
