"""供凭证预填逐份核对的识别字段和原件状态。"""
from pathlib import Path

from .intake_service import _complete_amounts


_REVIEW_FIELDS = (
    "description", "item_summary", "buyer_name", "seller_name", "payer_name", "payee_name",
    "merchant", "invoice_no", "reference_invoice_no", "order_no", "acceptance_no",
    "order_date", "order_paid_on", "delivery_on", "order_total", "order_paid_amount",
    "payment_method", "order_status", "settlement_status",
    "issued_on", "transaction_on", "occurred_on", "business_date", "acceptance_on",
    "service_from", "service_until", "service_period", "total_amount", "transaction_amount",
    "net_amount", "tax_amount", "tax_rate", "tax_display", "currency",
)


def invoice_amount_fields(document):
    fields = dict(document.extracted_fields or {})
    # 补算兼容旧快照，不改写历史识别或复核指纹。
    if document.document_type == "invoice" and all(isinstance(item, dict) for item in fields.values()):
        _complete_amounts(fields)
    return fields


def review_document(document):
    fields = invoice_amount_fields(document)
    return {
        "id": document.id,
        "name": document.original_name,
        "kind": document.document_type,
        "available": Path(document.stored_path).is_file(),
        "assigned": bool(document.voucher_id or document.expense_claim_id or document.status == "assigned"),
        "fields": {key: fields[key] for key in _REVIEW_FIELDS if key in fields},
    }
