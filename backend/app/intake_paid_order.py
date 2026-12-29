"""已完成电商实付证明的草稿规则和结算复核。"""
from datetime import date
from decimal import Decimal
import re

from sqlalchemy import select

from .intake_grouping import amount, field
from .intake_models import IntakeDocument

REVIEW_NOTE = (
    "电商订单已付款。请核对收货或履约、实际付款人、本账套用途与结算归属，"
    "确认是本单位付款还是个人垫付后，调整贷方及相关凭证；待核对分录不得入账。"
)
PENDING_LINE = "电商付款归属待核对"


def order_paid_field(order):
    fields = order.extracted_fields or {}
    explicit = fields.get("order_paid_amount")
    if isinstance(explicit, dict) and explicit.get("value"):
        return explicit if not explicit.get("conflicts") else {}
    total = fields.get("total_amount", {})
    if not isinstance(total, dict) or total.get("conflicts"):
        return {}
    raw = str(total.get("original_text") or "")
    # 旧识别记录仅保存合计时，限定为带人民币符号的实付行，排除商品、订单总额与优惠。
    match = re.fullmatch(
        r"实付款\s*[:：]?\s*(?:共减\s*[￥¥]\s*[\d,.]+\s*)?(?:合计\s*)?"
        r"(?:[￥¥]|CNY|RMB)\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)", raw)
    if match and total.get("value") and Decimal(match[1].replace(",", "")) == amount(order):
        return {**total, "source": "derived:explicit-order-paid-row"}
    return {}


def paid_on(invoice, order):
    if (not field(invoice, "order_no") or field(invoice, "order_no") != field(order, "order_no")
            or field(order, "order_status") not in ("", "已完成") or field(order, "settlement_status") != "已付款"
            or field(order, "payment_method") != "银行卡支付"
            or field(order, "currency") not in ("", "CNY", "RMB", "人民币", "人民币元")
            or not amount(invoice) or amount(invoice) != amount(order)):
        return None
    try:
        when = date.fromisoformat(field(order, "order_paid_on"))
        if Decimal(str(order_paid_field(order).get("value", ""))) != amount(invoice):
            return None
    except (ValueError, ArithmeticError):
        return None
    delivery = field(order, "delivery_on")
    return when if not delivery or delivery == when.isoformat() else None


def proposal(db, invoice, result, fields, total, tax, net):
    from .financial_rules import PresetChart

    from .intake_checklist import classify
    items = fields.get("invoice_items", {})
    category, _ = classify(invoice, items.get("value", ""))
    if items.get("conflicts"):
        result["missing"].append("发票商品明细存在冲突，请核对原件")
    if category not in {"办公用品", "图书", "印刷快递"}:
        result["missing"].append(f"{category}须先核对用途、履约或验收，并确认费用、资产或库存归属" if category
                                 else "尚无唯一适配的用途规则，请核对票面商品及实际用途")
    exempt = tax == 0 and fields.get("tax_display", {}).get("value") == "免税" and not fields["tax_display"].get("conflicts")
    invoice_type = fields.get("invoice_type", {})
    invoice_label = "".join(str(invoice_type.get("value") or "").split())
    ordinary = ("普通发票" in invoice_label and "专用" not in invoice_label and not invoice_type.get("conflicts"))
    if total is None or tax is None or net is None or net + tax != total:
        if not result["missing"]:
            result["missing"].append("票面金额、税额与价税合计尚未勾稽")
    elif not (exempt or ordinary) or (tax > 0 and fields.get("tax_display", {}).get("value") == "免税"):
        result["missing"].append("票种或税务处理待确认，预填不推定可抵扣")
    if tax is not None and not exempt and ordinary and not result["missing"]:
        result["warnings"].append("普通发票先按票面总额预填。费用用途、会计口径和抵扣资格仍须审批人员复核。")
    if result["missing"]:
        return result
    chart = PresetChart(db)
    expense, expense_issue = chart.parent("6602")
    settlement, settlement_issue = chart.parent("2241")
    if expense_issue or settlement_issue:
        result["missing"].append("本账套缺少唯一启用的管理费用或其他应付款科目，请核对科目表")
        return result

    names = {"图书": ("图书资料费", "资料费", "办公费"),
             "印刷快递": ("印刷费", "办公费")}.get(category, ("办公费",))
    detail = ""
    for name in names:
        rows = chart.details.get((expense.id, name), [])
        if rows:
            if len(rows) != 1 or not rows[0].is_active:
                result["missing"].append("费用明细重名或已停用，请核对科目")
                return result
            detail = name
            break
    result.update(
        auto_basis="paid_order",
        matched_rule={"name": f"电商{category}（{'免税' if exempt else '普通发票'}）", "source": "system",
                      "version": 2, "code": "intake_paid_order_exempt_office" if exempt else "intake_paid_order_ordinary"},
        entries=[
            {"summary": result["note"], "account_id": expense.id, "sub_account": detail,
             "debit": str(total), "credit": "0"},
            {"summary": PENDING_LINE, "account_id": settlement.id, "sub_account": "",
             "debit": "0", "credit": str(total)},
        ],
        ready_to_save=True,
    )
    return result


def review_note(documents):
    invoices = [doc for doc in documents if doc.document_type == "invoice"]
    orders = [doc for doc in documents if doc.document_type == "order"]
    if len(invoices) == len(orders) == 1 and paid_on(invoices[0], orders[0]):
        return REVIEW_NOTE
    return ""


def competing_evidence(db, invoice, ids):
    from .intake_reconcile import payment_match

    others = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == invoice.tenant_id, IntakeDocument.id.not_in(ids),
        IntakeDocument.document_type.in_(("invoice", "payment", "acceptance", "expense_claim", "order")),
    ).limit(5001)).all()
    if len(others) > 5000 or any(
        field(doc, "order_no") == field(invoice, "order_no")
        or (doc.document_type == "invoice" and field(doc, "invoice_no") == field(invoice, "invoice_no")
            and field(doc, "seller_tax_id") == field(invoice, "seller_tax_id"))
        or (doc.document_type == "payment" and payment_match(invoice, doc))
        for doc in others
    ):
        return "另有同单、同票、付款或验收候选，请核对完整范围后制证"
    return ""
