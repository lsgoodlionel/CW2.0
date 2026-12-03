from app.intake_service import _document_type, attachment_kind, extract_text_fields


def test_retail_original_currency_is_not_a_bank_or_invoice_amount():
    text = "SUB TOTAL 44.000\nTOTAL DISC 1.000\nTOTAL ITEMS 2\nTOTAL\n43.000\nCASH Rp. 50.000\nCHANGE 7.000"
    fields = extract_text_fields(text, "ocr")
    warnings = []
    assert _document_type(fields, warnings) == "retail_receipt"
    assert warnings and attachment_kind("retail_receipt") == "other"
    assert fields["receipt_total"]["value"] == "43000.00"
    assert fields["receipt_currency"]["value"] == "IDR"
    assert "transaction_amount" not in fields and "total_amount" not in fields


def test_ambiguous_currency_and_missing_total_are_not_invented():
    fields = extract_text_fields("Sub Total 8\nCASH $10\nCHANGE 2", "ocr")
    assert "receipt_currency" not in fields and "receipt_total" not in fields
    fields = extract_text_fields("Receipt\nTOTAL EUR 1.200,50\nTOTAL USD 1,310.20", "ocr")
    assert fields["receipt_total"]["conflicts"] and fields["receipt_currency"]["conflicts"]


def test_reversed_ocr_total_requires_cash_change_agreement():
    raw = "72.000\nTOTAL\nCASH\n80.000\nCHANGED\n8.000"
    assert extract_text_fields(raw, "ocr")["receipt_total"]["value"] == "72000.00"
    assert "receipt_total" not in extract_text_fields(raw.replace("8.000", "7.000"), "ocr")
    for label in ("GRANDTOTAL", "TOTAL (3 items)"):
        fields = extract_text_fields(f"{label}\n12,000\nCASH 12,000", "ocr")
        assert fields["receipt_total"]["value"] == "12000.00"
