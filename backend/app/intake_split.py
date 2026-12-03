"""跨单位共同费用按本账套实际承担份额制证，仅处理双方独立、单票单次结算。"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import re

from fastapi import HTTPException
from sqlalchemy import select

from . import models
from .financial_rules import PresetChart, match_approved, match_system_preset
from .intake_account_rules import Evidence
from .intake_bank import bank_detail
from .intake_grouping import field, is_red, service_period
from .tenant import get_current_tenant


SPLIT = "expense_split"
STATEMENT = "split_settlement"
MARKER = "_split_review"
TITLES = {"费用分割单": SPLIT, "分割结算确认单": STATEMENT}
# 分割单必须明确是本期办公用途。按已启用的账套科目及模板落行。
PURPOSES = {
    "办公电费": ("办公电费", "水电费", ("电费", "电力")),
    "办公水费": ("办公水费", "水电费", ("水费", "自来水")),
    "办公物业费": ("物业服务", "物业费", ("物业管理费", "物业服务费")),
    "办公软件订阅": ("软件服务", "办公费", ("软件服务", "软件订阅")),
}
LABELS = {
    "开具方名称": "split_issuer", "分割方名称": "split_issuer", "开具方税号": "split_issuer_tax",
    "分割方税号": "split_issuer_tax", "受益方名称": "split_receiver", "接受方名称": "split_receiver",
    "受益方税号": "split_receiver_tax", "接受方税号": "split_receiver_tax", "原发票号码": "split_invoice",
    "原发票号": "split_invoice", "原票销方税号": "split_seller_tax", "发票销方税号": "split_seller_tax",
    "原票价税合计": "split_gross", "价税合计": "split_gross", "开具方承担金额": "issuer_share",
    "分割方承担金额": "issuer_share", "受益方承担金额": "total_amount", "接受方承担金额": "total_amount",
    "结算金额": "total_amount", "费用项目": "split_purpose", "费用所属期": "service_period",
    "分摊依据": "split_basis", "分摊总量": "split_units", "受益方用量": "receiver_units",
    "受益方权重": "receiver_units", "审批结论": "split_approval", "审批结果": "split_approval",
    "结算状态": "split_status", "确认日期": "split_date", "双方确认": "split_agreed",
    "分割单号": "split_no", "分割单编号": "split_no",
}


def split_fields(text, source):
    """只读取有明确标题的分割资料。关联票号不能当成本单发票号码或红字原票号。"""
    from .intake_service import _append_candidate, _date, _money, _period
    lines = ["".join(line.split()) for line in text.splitlines() if line.strip()]
    if not lines or lines[0] not in {"费用分割单", "共同费用分割单", "共同支出分割单",
                                    "分割单", "费用分割结算确认单", "分割结算确认单"}:
        return None
    title = "分割结算确认单" if "结算确认" in lines[0] else "费用分割单"
    fields = {}
    _append_candidate(fields, "attachment_type", title, source, lines[0])
    for line in lines[1:]:
        match = re.fullmatch(r"([^：:]+)[:：](.{1,150})", line)
        if not match or match[1] not in LABELS:
            continue
        key, raw = LABELS[match[1]], match[2]
        value = raw
        if key in {"total_amount", "issuer_share", "split_gross"}:
            if not re.fullmatch(r"[¥￥]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?元?", raw):
                value = "金额待核对"
            else:
                value = _money(raw.lstrip("¥￥").rstrip("元")) or "金额待核对"
        if key == "service_period":
            value = _period(raw) if re.fullmatch(r"20\d\d[-/年.]\d{1,2}月?", raw) else None
        if key == "split_date":
            value = _date(raw) if re.fullmatch(r"20\d\d[-/年.]\d{1,2}[-/月.]\d{1,2}日?", raw) else None
        _append_candidate(fields, key, value or "待核对", source, line)
    if re.search(r"撤销|作废|退款|红字|已冲销|已撤回|审批中|待审批|未通过|代收|跨期|暂估|交易失败|银行回单|电子发票（", "".join(lines)):
        _append_candidate(fields, "split_warning", "有冲突或混排", source, "请核对分割资料状态及是否混排")
    return fields


def split_groups(db, pool):
    by_number, invoices = defaultdict(list), defaultdict(list)
    unnumbered = []
    for doc in pool:
        if doc.tenant_id != get_current_tenant():
            continue
        if doc.document_type == "invoice":
            invoices[field(doc, "invoice_no")].append(doc)
        elif doc.document_type in {SPLIT, STATEMENT, "payment"}:
            number = field(doc, "split_no")
            if number:
                by_number[number].append(doc)
            elif doc.document_type in (SPLIT, STATEMENT):
                unnumbered.append([doc])
    groups = unnumbered
    for group in by_number.values():
        sheets = [d for d in group if d.document_type == SPLIT]
        numbers = {field(d, "split_invoice") for d in sheets} - {""}
        linked = [d for number in sorted(numbers) for d in invoices[number]]
        if len(group) + len(linked) > 100:
            raise HTTPException(409, "同号分割单关联超过 100 件，请先排除重复资料")
        groups.append(group + linked)
    return groups


def _value(doc, key, quantity=False):
    raw = field(doc, key)
    if re.fullmatch(r"\d{1,12}(?:\.\d{1,6})?" if quantity else r"\d{1,14}(?:\.\d{1,2})?", raw):
        return Decimal(raw)
    return Decimal(-1)


def _members(docs):
    return tuple(next((d for d in docs if d.document_type in kinds), None)
                 for kinds in ({SPLIT}, {"invoice"}, {"payment", STATEMENT}))


def split_issue(docs):
    sheet, invoice, settlement = _members(docs)
    if not sheet:
        return "请补传同编号费用分割单，列明各方名称、税号、金额、分摊依据与审批结论"
    if not field(sheet, "split_no") or not field(sheet, "split_invoice"):
        return "分割单缺少单号或原发票号码，请补传完整资料"
    if not invoice:
        return "请补传分割单所列原发票，用于核对购销方及分摊总额"
    if not settlement:
        return "请补同分割单号的成功付款回单，或双方确认的未付代垫结算单；缺回单不推定未付"
    if len(docs) != 3:
        return "存在多个分割单、原发票或付款候选，请排查重号、部分付款及历史归属"
    if not (sheet.extracted_fields.get(MARKER) or {}).get("verified"):
        return "请由审批人员在分割单上核对原件、双方税号、审批与分摊依据后确认"
    return "请核对分割资料是否有变、历史归属、往来档案、启用的费用模板和明细科目"


def _fingerprint(docs, company):
    rows = sorted((d.id, d.sha256, d.document_type,
                   {k: v for k, v in d.extracted_fields.items() if k != MARKER}) for d in docs)
    return hashlib.sha256(json.dumps([company.tenant_id, company.name, company.tax_number, rows],
                                    ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _issue(docs, company):
    sheet, invoice, settlement = _members(docs)
    if not sheet or not invoice or not settlement or len(docs) != 3:
        return split_issue(docs)
    if (not company or not company.name or not company.tax_number or any(
            d.tenant_id != company.tenant_id or is_red(d) or d.warnings or field(d, "split_warning")
            or field(d, "currency") not in ("", "CNY", "人民币", "人民币元", "RMB")
            or any(isinstance(v, dict) and v.get("conflicts") for v in d.extracted_fields.values())
            for d in docs)):
        return "企业信息不完整，或存在红冲、混排、币种及识别冲突"
    issuer, tax = field(sheet, "split_issuer"), field(sheet, "split_issuer_tax")
    receiver, recv_tax = field(sheet, "split_receiver"), field(sheet, "split_receiver_tax")
    number, period = field(sheet, "split_no"), service_period(sheet)
    if (not re.fullmatch(r"[A-Za-z0-9_-]{4,60}", number) or number != field(settlement, "split_no")
            or field(sheet, "attachment_type") != "费用分割单"
            or field(sheet, "split_approval") not in {"通过", "已通过", "审批通过"}):
        return "分割单编号或审批结论不一致，请核对同号已审批原件"
    if (not issuer or not tax or receiver != company.name.strip() or recv_tax != company.tax_number.strip()
            or issuer == receiver or tax == recv_tax or issuer != field(invoice, "buyer_name")
            or tax != field(invoice, "buyer_tax_id") or not field(invoice, "seller_tax_id")
            or field(invoice, "seller_tax_id") in (tax, recv_tax)
            or field(sheet, "split_seller_tax") != field(invoice, "seller_tax_id")):
        return "开具方应为原票购方，受益方应为本企业，请核对名称和三方税号"
    purpose = field(sheet, "split_purpose")
    description = field(invoice, "description") or field(invoice, "item_summary")
    if (field(invoice, "invoice_type") not in {"普通发票", "增值税普通发票"}
            or not field(invoice, "invoice_no") or field(invoice, "invoice_no") != field(sheet, "split_invoice")
            or purpose not in PURPOSES or not any(t in description for t in PURPOSES[purpose][2])):
        return "需核对原普票号码及办公水电、物业或软件订阅项目，不能据分割单自动抵扣"
    gross, share, remainder = (_value(sheet, k) for k in ("split_gross", "total_amount", "issuer_share"))
    if min(share, remainder) <= 0 or gross != share + remainder or gross != _value(invoice, "total_amount"):
        return "开具方和受益方的份额应为正数并合计等于原发票价税合计"
    units, our_units = (_value(sheet, k, True) for k in ("split_units", "receiver_units"))
    if (field(sheet, "split_basis") not in {"面积", "实际用量", "用量", "人数", "受益比例", "表计读数"}
            or not 0 < our_units < units
            or (gross * our_units / units).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) != share):
        return "请核对分摊依据、总量与受益方用量，按权重计算至分应等于本企业份额"
    paid = settlement.document_type == "payment"
    try:
        issued = date.fromisoformat(field(invoice, "issued_on"))
        day = date.fromisoformat(field(settlement, "transaction_on" if paid else "split_date"))
    except ValueError:
        return "原发票及结算日期须明确"
    if (not period or day.isoformat()[:7] != period or issued.isoformat()[:7] != period
            or service_period(invoice) not in ("", period) or service_period(settlement) not in ("", period)):
        return "所属期、开票及结算月份不一致，请核对计提、预付或跨期"
    if paid:
        if (field(sheet, "split_status") != "已付款" or field(settlement, "attachment_type") != "银行回单"
                or field(settlement, "transaction_status") not in {"成功", "交易成功", "已完成", "已扣款", "已到账"}
                or not field(settlement, "transaction_no") or field(settlement, "payer_name") != receiver
                or field(settlement, "payee_name") != issuer or _value(settlement, "transaction_amount") != share
                or field(settlement, "payer_tax_id") not in ("", recv_tax)
                or field(settlement, "payee_tax_id") not in ("", tax)):
            return "请核对分割单已付标记、付款成功流水、本企业向开具方支付的金额及方向"
    elif (field(sheet, "split_status") != "代垫未付" or field(settlement, "split_status") != "代垫未付"
          or field(settlement, "attachment_type") != "分割结算确认单" or field(settlement, "split_agreed") != "已确认"
          or _value(settlement, "total_amount") != share or any(field(sheet, k) != field(settlement, k) for k in
              ("split_issuer", "split_issuer_tax", "split_receiver", "split_receiver_tax", "service_period"))):
        return "未付须有同号双方确认的代垫未付结算单，且双方名称、税号、期间和金额一致"
    return ""


def _verified(docs, company):
    sheet, _, _ = _members(docs)
    marker = sheet.extracted_fields.get(MARKER) if sheet else None
    return (isinstance(marker, dict) and marker.get("verified") and marker.get("reviewer_id")
            and marker.get("fingerprint") == _fingerprint(docs, company))


def split_proposal(db, docs):
    tenant = get_current_tenant()
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    if (not tenant or _issue(docs, company) or not _verified(docs, company)
            or any(d.voucher_id or d.expense_claim_id or d.status == "assigned" for d in docs)):
        return None
    sheet, invoice, settlement = _members(docs)
    customers = db.scalars(select(models.Customer).where(models.Customer.tenant_id == tenant,
        models.Customer.name == field(sheet, "split_issuer"), models.Customer.is_active.is_(True),
        models.Customer.tax_number == field(sheet, "split_issuer_tax"))).all()
    if len(customers) != 1:
        return None
    paid = settlement.document_type == "payment"
    purpose = field(sheet, "split_purpose")
    signal, default_detail, _ = PURPOSES[purpose]
    evidence = Evidence("buyer", "payment_confirmed" if paid else "unpaid", (signal,), ())
    rule = match_approved(db, evidence)
    if rule:
        # 已批准的普通采购应付规则不能自动改作垫付往来。
        if (len(rule.lines) != 2 or {(x["side"], x["account_code"]) for x in rule.lines}
                != {("debit", "6602"), ("credit", "1002" if paid else "2241")}
                or any(x.get("amount_basis") != "gross" for x in rule.lines)):
            return None
    elif not match_system_preset(db, evidence, company):
        return None
    chart = PresetChart(db)
    debit, _ = chart.parent("6602")
    credit, _ = chart.parent("1002" if paid else "2241")
    if not debit or not credit:
        return None
    explicit = {line["side"]: line.get("sub_account_name") for line in rule.lines} if rule else {}
    detail = explicit.get("debit") or default_detail
    options = chart.details.get((debit.id, detail), [])
    if len(options) != 1 or not options[0].is_active:
        return None
    bank = bank_detail(db, settlement, company, credit) if paid else ""
    if explicit.get("credit") and explicit["credit"] != bank:
        return None
    value = str(_value(sheet, "total_amount"))
    note = f'{service_period(sheet)} {purpose}分割 · 本企业份额（{"已付" if paid else "代垫未付"}，不计进项）'
    return dict(document_ids=[d.id for d in docs], customer_id=customers[0].id, customer_name=customers[0].name,
        voucher_date=field(settlement, "transaction_on" if paid else "split_date"), invoice_date=field(invoice, "issued_on"),
        note=note, business_context="已经付款" if paid else "尚未付款", ready_to_save=True, missing=[],
        auto_basis="expense_split", account_candidate=None, warnings=["只确认本企业份额，税前扣除及抵扣另行核对"],
        matched_rule={"name": "已核验共同费用分割", "source": "tenant" if rule else "system"},
        entries=[dict(account_id=debit.id, sub_account=detail, debit=value, credit="0", summary=note),
                 dict(account_id=credit.id, sub_account=bank, debit="0", credit=value, summary=note)])


def check_split_voucher(db, voucher, docs, payload=None):
    if not any(d.document_type in {SPLIT, STATEMENT} or field(d, "split_no") for d in docs):
        return
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == voucher.tenant_id))
    if issue := _issue(docs, company):
        raise HTTPException(409, issue)
    if not _verified(docs, company):
        raise HTTPException(409, "分割单核验已失效，请重新核对三份原件及分摊依据")
    sheet, _, settlement = _members(docs)
    source = payload or voucher
    paid = settlement.document_type == "payment"
    chart = PresetChart(db)
    debit, _ = chart.parent("6602")
    credit, _ = chart.parent("1002" if paid else "2241")
    customer = db.scalar(select(models.Customer).where(models.Customer.tenant_id == voucher.tenant_id,
        models.Customer.id == source.customer_id, models.Customer.name == field(sheet, "split_issuer"),
        models.Customer.tax_number == field(sheet, "split_issuer_tax")))
    share = _value(sheet, "total_amount")
    if (not customer or not debit or not credit or len(source.entries) != 2
            or source.voucher_date.isoformat() != field(settlement, "transaction_on" if paid else "split_date")
            or {(e.account_id, e.debit, e.credit) for e in source.entries}
            != {(debit.id, share, Decimal(0)), (credit.id, Decimal(0), share)}):
        raise HTTPException(409, "分割单仅可按本企业份额、实际结算日期及正确往来单位制证，不得借记进项或整票金额")
