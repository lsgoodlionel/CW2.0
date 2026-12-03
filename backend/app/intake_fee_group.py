"""银行扣费与金融服务发票只形成一笔费用。跨月、共享和不等额均交由核对。"""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
import re

from sqlalchemy import select

from . import models
from .intake_bank import _compact, bank_detail
from .intake_grouping import business_date, field, is_red
from .tenant import get_current_tenant


def _bill(doc):
    text = _compact(field(doc, "description") or field(doc, "item_summary"))
    return (doc.document_type == "invoice" and "金融服务" in text
            and not re.search(r"贷款|利息|担保|融资|保险|贴现|理财|证券|退款|冲正", text))


def _fee(doc):
    return doc.document_type == "payment" and field(doc, "bank_kind") == "企业银行收费"


def _amount(doc, key):
    raw = field(doc, key)
    if not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,2})?", raw):
        return None
    return Decimal(raw)


def _issued(doc):
    try:
        return date.fromisoformat(field(doc, "issued_on"))
    except ValueError:
        return None


def fee_issues(docs):
    invoices, fees = [d for d in docs if _bill(d)], [d for d in docs if _fee(d)]
    if not invoices:
        return []
    if not fees:
        return ["金融服务发票缺对应的银行扣费回单，请补传或核对已有扣费凭证"]
    if len(invoices) != 1 or len(fees) != 1:
        return ["金融服务发票可能由多笔扣费共用，请核对各笔流水及已入账金额，不要逐张重复制证"]
    invoice, fee = invoices[0], fees[0]
    issues = []
    day, issued = business_date(fee), _issued(invoice)
    if not day or not issued:
        issues.append("请补齐银行扣费日期和开票日期")
    elif (day.year, day.month) != (issued.year, issued.month):
        issues.append("银行扣费和发票跨月，请查原期凭证，已记费用时只补发票")
    elif issued < day:
        issues.append("开票早于扣费，请核对是否已计提或另有对应流水")
    if field(invoice, "service_period") and day and field(invoice, "service_period") != day.isoformat()[:7]:
        issues.append("发票服务期与扣费期间不一致，请核对跨期费用归属")
    gross, net, tax = (_amount(invoice, k) for k in ("total_amount", "net_amount", "tax_amount"))
    if not gross or gross != _amount(fee, "transaction_amount"):
        issues.append("发票与本笔银行扣费不等额或金额缺失，请核对是否多笔共用发票并补齐回单")
    if net is None or tax is None or net <= 0 or net + tax != gross:
        issues.append("金融服务发票的未税金额与税额需齐全且合计等于价税合计")
    if field(invoice, "transaction_no") and _compact(field(invoice, "transaction_no")) != _compact(field(fee, "transaction_no")):
        issues.append("金融服务发票标注的交易流水与回单不一致")
    if field(invoice, "invoice_type") not in {"普通发票", "增值税普通发票"}:
        issues.append("金融服务发票票种待核实，专票应另行确认抵扣口径")
    return issues


def _eligible(doc, tenant):
    return (doc.tenant_id == tenant and not doc.voucher_id and not doc.expense_claim_id
            and doc.status in (None, "needs_review") and not doc.warnings and not is_red(doc)
            and not field(doc, "claim_no") and not any(
                isinstance(v, dict) and v.get("conflicts") for v in (doc.extracted_fields or {}).values()))


def _matches(invoice, fee, company, detail):
    if (not company or not company.name or not company.tax_number or not field(invoice, "invoice_no")
            or not field(invoice, "seller_tax_id") or not field(invoice, "seller_name")
            or _compact(field(invoice, "buyer_tax_id")) != _compact(company.tax_number)
            or _compact(field(invoice, "buyer_name")) != _compact(company.name)
            or _compact(field(fee, "payer_name")) != _compact(company.name)
            or _compact(field(invoice, "seller_tax_id")) == _compact(company.tax_number)
            or field(fee, "payee_name") or not field(fee, "transaction_no") or not field(fee, "receipt_no")):
        return False
    seller, bank = _compact(field(invoice, "seller_name")), _compact(detail)
    stated = _compact(field(fee, "payer_bank"))
    if "银行" in stated and not seller.startswith(stated.partition("银行")[0] + "银行"):
        return False
    if bank.endswith("银行") and not seller.startswith(bank):
        return False
    shared = bool(field(invoice, "transaction_no") and
                  _compact(field(invoice, "transaction_no")) == _compact(field(fee, "transaction_no")))
    text = _compact(field(invoice, "description") or field(invoice, "item_summary"))
    if "转账汇款" in text and field(fee, "bank_service") != "转账手续费":
        return False
    return shared or (bank.endswith("银行") and len(bank) >= 4
                      and any(key in text for key in ("银行", "转账汇款", "手续费", "结算")))


def fee_groups(db, pool):
    """只返回双向唯一的候选，不能用附件顺序或最近一个同额交易消除歧义。"""
    tenant = get_current_tenant()
    if not tenant:
        return []
    invoices = [d for d in pool if _bill(d) and _eligible(d, tenant)]
    if not invoices:
        return []
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    bank = db.scalar(select(models.Account).where(models.Account.tenant_id == tenant, models.Account.code == "1002"))
    fees = defaultdict(list)
    for doc in pool:
        if _fee(doc) and _eligible(doc, tenant) and business_date(doc):
            fees[(business_date(doc).strftime("%Y-%m"), _amount(doc, "transaction_amount"))].append(doc)
    counts, pairs, details = Counter(), [], {}
    for invoice in invoices:
        when = _issued(invoice)
        if not when:
            continue
        candidates = fees.get((when.strftime("%Y-%m"), _amount(invoice, "total_amount")), ())
        if len(candidates) > 100:
            continue
        for fee in candidates:
            if fee_issues([invoice, fee]):
                continue
            if fee.id not in details:
                details[fee.id] = bank_detail(db, fee, company, bank)
            if _matches(invoice, fee, company, details[fee.id]):
                pairs.append([invoice, fee])
                counts.update((invoice.id, fee.id))
    return [pair for pair in pairs if all(counts[doc.id] == 1 for doc in pair)]


def fee_proposal(db, docs, *, gross_confirmed=False):
    from .intake_draft_proposal import draft_proposal

    if len(docs) != 2 or not (pairs := fee_groups(db, docs)):
        return None
    invoice, receipt = pairs[0]
    proposal = draft_proposal(db, [receipt.id], allow_model=False)
    if (not proposal["ready_to_save"] or proposal.get("auto_basis") != "bank_receipt"
            or len(proposal["entries"]) != 2):
        return None
    tenant = get_current_tenant()
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    seller = field(invoice, "seller_name")
    customers = [row for row in db.scalars(select(models.Customer).where(
        models.Customer.tenant_id == tenant, models.Customer.is_active.is_(True)))
        if _compact(row.tax_number) == _compact(field(invoice, "seller_tax_id"))]
    if len(customers) != 1 or _compact(customers[0].name) != _compact(seller):
        proposal["missing"].append("请按金融服务发票上的销方名称、税号核对银行往来档案")
        customers = []
    needs_choice = company.taxpayer_kind != "small" and not gross_confirmed
    proposal.update(document_ids=[d.id for d in docs], invoice_date=field(invoice, "issued_on"),
                    customer_id=customers[0].id if customers else None, customer_name=seller,
                    auto_basis="bank_fee_invoice", can_confirm_gross=needs_choice,
                    ready_to_save=not needs_choice and bool(customers), can_deduct=False)
    proposal["allocations"] = [dict(document_id=invoice.id, invoice_no=field(invoice, "invoice_no"),
        issued_on=proposal["invoice_date"], service_period=field(invoice, "service_period"),
        gross=field(invoice, "total_amount"), tax=field(invoice, "tax_amount"),
        can_gross=needs_choice, can_deduct=False)]
    if needs_choice:
        proposal["missing"].append("已核对金融服务发票和银行扣费，请确认含税计入费用且不抵扣后再保存")
    note = "待确认税务口径" if needs_choice else "含税计入，不抵扣"
    proposal["note"] = f'{proposal["note"]}（回单与发票合记一笔，{note}）'
    for line in proposal["entries"]:
        line["summary"] = proposal["note"]
    return proposal
