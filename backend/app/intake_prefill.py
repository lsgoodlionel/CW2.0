"""供凭证预填逐份核对的识别字段和原件状态。"""
import hashlib
import re
from pathlib import Path

from .intake_service import _complete_amounts, _field, extract_pdf_fields


_REVIEW_FIELDS = (
    "description", "item_summary", "buyer_name", "seller_name", "payer_name", "payee_name",
    "merchant", "invoice_no", "reference_invoice_no", "order_no", "acceptance_no",
    "order_date", "order_paid_on", "delivery_on", "order_total", "order_paid_amount",
    "payment_method", "order_status", "settlement_status",
    "issued_on", "transaction_on", "occurred_on", "business_date", "acceptance_on",
    "service_from", "service_until", "service_period", "total_amount", "transaction_amount",
    "net_amount", "tax_amount", "tax_rate", "tax_display", "currency", "invoice_type",
    "merchant_receipt", "receipt_total", "receipt_currency", "payment_provider",
)


def invoice_amount_fields(document):
    fields = dict(document.extracted_fields or {})
    # 补算兼容旧快照，不改写历史识别或复核指纹。
    if document.document_type == "invoice" and all(isinstance(item, dict) for item in fields.values()):
        if "tax_amount" not in fields or ("invoice_type" not in fields and fields.get("tax_amount", {}).get("value") not in ("0", "0.00")):
            _recover_invoice_amounts(document, fields)
        _exempt_line(fields)
        _complete_amounts(fields)
    return fields


def _recover_invoice_amounts(document, fields):
    keys = ("invoice_no", "total_amount")
    if not all(fields.get(key, {}).get("value") and not fields[key].get("conflicts") for key in keys):
        return
    path = Path(document.stored_path)
    if document.mime_type == "application/pdf" and 0 < document.size_bytes <= 2_000_000:
        try:
            with path.open("rb") as source:
                valid = hashlib.file_digest(source, "sha256").hexdigest() == document.sha256
        except OSError:
            valid = False
        if valid:
            recovered = extract_pdf_fields(path, scan=False)
            if all(recovered.get(key, {}).get("value") == fields[key]["value"]
                   and not recovered[key].get("conflicts") for key in keys):
                for key in ("net_amount", "tax_amount", "tax_display", "invoice_type", "invoice_items"):
                    if key in recovered:
                        if key not in fields:
                            fields[key] = recovered[key]
                        elif fields[key]["value"] != recovered[key]["value"]:
                            fields[key] = {**fields[key], "conflicts": [
                                *fields[key].get("conflicts", []), recovered[key],
                            ]}

def _exempt_line(fields):
    # 兼容旧快照。只从明确的免税票面行及相等合计补算零税额。
    desc = fields.get("description", {})
    total = fields.get("total_amount", {})
    gross = str(total.get("value", ""))
    tax = fields.get("tax_amount", {})
    if not gross or total.get("conflicts") or tax.get("conflicts") or tax.get("value") not in (None, "0", "0.00"):
        return
    if (desc.get("source", "").startswith("pdf:text:") and not desc.get("conflicts")
            and re.search(r"\A\*[^*]+\*[^*\n]+\s" + re.escape(gross) + r"\s+\*{3}\s*免税\s*\Z", desc.get("value", ""))
            and fields.get("tax_display", {}).get("value", "免税") == "免税"
            and not fields.get("tax_rate", {}).get("value")):
        for key, value in (("tax_display", "免税"), ("net_amount", gross)):
            fields.setdefault(key, _field(value, "derived:explicit-exempt-invoice-line", desc["value"]))


def review_document(document):
    fields = invoice_amount_fields(document)
    if document.document_type == "order" and "order_paid_amount" not in fields:
        from .intake_paid_order import order_paid_field
        if paid := order_paid_field(document):
            fields["order_paid_amount"] = paid
    return {
        "id": document.id,
        "name": document.original_name,
        "kind": document.document_type,
        "available": Path(document.stored_path).is_file(),
        "assigned": bool(document.voucher_id or document.expense_claim_id or document.status == "assigned"),
        "fields": {key: fields[key] for key in _REVIEW_FIELDS if key in fields},
    }
