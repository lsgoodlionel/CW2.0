"""以单据之间可核验的事实归组。金额相等只筛选候选，不证明同一业务。"""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
import re

from fastapi import HTTPException
from sqlalchemy import select

from . import models
from .financial_rules import PresetChart, match_approved, match_system_preset
from .intake_account_rules import Evidence, classify
from .intake_bank import bank_detail
from .intake_authorization import TYPE as LETTER, authorization_issue
from .intake_grouping import amount, business_date, field, invoice_identity, is_red, service_period
from .tenant import get_current_tenant


def _purpose(doc):
    text = field(doc, "description").replace(" ", "")
    if "报销" in text:
        if any(w in text for w in ("油费", "汽油")):
            return "车辆燃油"
        if any(w in text for w in ("通讯费", "通信费")):
            return "通讯服务"
    for kind in ("车辆租赁", "服务器租赁"):
        if kind in text:
            return kind
    return ""


def _zero_or_absent(doc, key):
    raw = field(doc, key)
    if not raw:
        return True
    try:
        number = Decimal(raw)
        return number.is_finite() and number == 0
    except InvalidOperation:
        return False


def _period(doc):
    return service_period(doc) or field(doc, "issued_on")[:7]


def _items(claim):
    try:
        values = [Decimal(v) for v in field(claim, "claim_items").split("|")]
        return Counter(values) if all(v.is_finite() and v > 0 for v in values) else Counter()
    except InvalidOperation:
        return Counter()


def settlement_groups(db, pool):
    """不遍历金额子集。只按订单全组、报销逐行清单、明确用途和月份匹配。"""
    tenant = get_current_tenant()
    orders, invoices, claims = defaultdict(list), defaultdict(list), defaultdict(list)
    fuels, payments, acceptance = defaultdict(list), [], set()
    letters = defaultdict(list)
    for d in pool:
        if d.tenant_id != tenant:
            continue
        if d.document_type == LETTER and field(d, "claim_no"):
            letters[field(d, "claim_no")].append(d)
            continue
        order = field(d, "order_no")
        if d.document_type == "acceptance" and order:
            acceptance.add(order)
        if d.voucher_id or d.expense_claim_id or d.status == "assigned":
            continue
        if d.document_type == "invoice":
            if order:
                orders[order].append(d)
            elif not field(d, "claim_no"):
                invoices[amount(d)].append(d)
                if "汽油" in field(d, "description") or "加油费" in field(d, "description"):
                    fuels[amount(d)].append(d)
        elif d.document_type == "expense_claim":
            claims[amount(d)].append(d)
        elif d.document_type == "payment" and not field(d, "bank_kind"):
            payments.append(d)
    groups = []
    for pay in payments:
        if len(groups) > 5000:
            raise HTTPException(409, "同订单或同账期的候选过多，请先核对重复原件")
        order = field(pay, "order_no")
        if order:
            if order not in acceptance and len(order) >= 6 and 2 <= len(orders[order]) <= 99:
                groups.append([*orders[order], pay])
            continue
        period, purpose, total = service_period(pay), _purpose(pay), amount(pay)
        if not period or not total or total <= 0 or not purpose:
            continue
        if purpose == "车辆燃油":
            if len(claims[total]) > 100:
                raise HTTPException(409, "同金额报销单过多，请先核对报销单号")
            for claim in claims[total]:
                if service_period(claim) and service_period(claim) != period:
                    continue
                items = _items(claim)
                months = {period, field(pay, "transaction_on")[:7]}
                if sum(len(fuels[value]) for value in items) > 500:
                    raise HTTPException(409, "报销发票候选过多，请先核对报销金额及归属")
                candidates = [d for value in items for d in fuels[value] if _period(d) in months]
                if len(candidates) <= 98:
                    linked = letters[field(claim, "claim_no")]
                    groups.append([*candidates, claim, pay, *linked])
        else:
            if len(invoices[total]) > 100:
                raise HTTPException(409, "同金额发票候选过多，请先核对账期及归属")
            for invoice in invoices[total]:
                if purpose == "通讯服务":
                    if (field(invoice, "billing_type") != "通信月结账单"
                            or service_period(invoice) != period):
                        continue
                elif (_period(invoice) != period or field(invoice, "tax_display") != "免税"
                      or "有形动产经营租赁" not in field(invoice, "description")):
                    continue
                groups.append([invoice, pay])
    return groups


def settlement_issue(docs):
    payments = [d for d in docs if d.document_type == "payment"]
    invoices = [d for d in docs if d.document_type == "invoice"]
    claims = [d for d in docs if d.document_type == "expense_claim"]
    if len(payments) != 1:
        return "请补一张能够覆盖全部费用的成功付款回单，分次付款需核对分摊"
    pay = payments[0]
    if _purpose(pay) == "车辆燃油" and not claims:
        return "油费报销请补审批单和对应的全部油费发票"
    if claims:
        claim = claims[0]
        letters = [d for d in docs if d.document_type == LETTER]
        if letters or field(claim, "claimant_name") != field(pay, "payee_name"):
            if issue := authorization_issue(claim, pay, letters):
                return issue
        if field(claim, "claim_approved") != "已通过":
            return "请补齐部门和财务审批通过的报销凭证"
        expected, found = _items(claim), Counter(amount(d) for d in invoices)
        if expected and expected - found and not found - expected:
            gap = expected - found
            return f"按报销明细逐笔核对，还缺 {sum(gap.values())} 张票，合计 {sum(k*v for k,v in gap.items()):.2f} 元，请补传后重新匹配"
        if not expected or expected != found:
            return "发票与报销明细不能逐笔对应，请按每行金额补票并排除重复候选"
    if not invoices:
        return "请补齐本次付款对应的全部发票"
    if not amount(pay) or sum(amount(d) or 0 for d in invoices) != amount(pay):
        delta = (amount(pay) or 0) - sum(amount(d) or 0 for d in invoices)
        return f"发票合计与回单相差 {abs(delta):.2f} 元，请核对漏票、部分付款、折扣或手续费"
    if "报销" not in field(pay, "description") and any(
            field(d, "seller_name") != field(pay, "payee_name") for d in invoices):
        return "销方与实际收款人不一致，请核对合同及代收授权"
    if "租赁" in _purpose(pay):
        return "请核对租赁标的、所属期和费用化条件，检查对应已批准规则及明细科目"
    return "请核对账期、往来档案、报销归属、抵扣口径及启用的分录规则"


def _exact_amount(d):
    key = "transaction_amount" if d.document_type == "payment" else "total_amount"
    raw = field(d, key)
    return bool(re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,2})?", raw)
                and Decimal(raw) > 0 and Decimal(raw) == amount(d))


def _valid(docs, company):
    if not company or not company.name or not company.tax_number or len(docs) > 100:
        return False
    if any(d.tenant_id != company.tenant_id or d.voucher_id or d.expense_claim_id
           or d.status not in (None, "needs_review") or d.warnings or is_red(d)
           or any(isinstance(v, dict) and v.get("conflicts") for v in (d.extracted_fields or {}).values())
           or not _exact_amount(d)
           or field(d, "currency") not in ("", "CNY", "RMB", "人民币", "人民币元")
           for d in docs):
        return False
    return True


def _standard_rule(db, company, signal, event, role, debit, credit):
    ev = Evidence(role, event, (signal,), ())
    if match_approved(db, ev):
        # 复合分录不能擅自压缩或改写账套已批准的借贷和取数方式。
        return None
    rule = match_system_preset(db, ev, company)
    if not rule or len(rule.lines) != 2 or {
            (line["side"], line.get("template_code", line["account_code"])) for line in rule.lines
    } != {("debit", debit), ("credit", credit)}:
        return None
    return rule


def settlement_proposal(db, docs):
    """对完整组生成待复核草稿。调用方还需检查跨组冲突、历史附件和报销归属。"""
    tenant = get_current_tenant()
    if not tenant:
        return None
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    if not _valid(docs, company):
        return None
    invoices = [d for d in docs if d.document_type == "invoice"]
    claims = [d for d in docs if d.document_type == "expense_claim"]
    payments = [d for d in docs if d.document_type == "payment"]
    letters = [d for d in docs if d.document_type == LETTER]
    if (not invoices or len(payments) != 1 or len(claims) > 1 or len(letters) > 1
            or (letters and not claims) or len(docs) != len(invoices)+len(claims)+len(letters)+1):
        return None
    pay = payments[0]
    day = business_date(pay)
    total = amount(pay)
    if (not day or not field(pay, "transaction_on") or not field(pay, "transaction_no")
            or not field(pay, "transaction_amount") or field(pay, "payer_name") != company.name.strip()
            or not field(pay, "payee_name") or field(pay, "payee_name") == company.name.strip()
            or field(pay, "payer_tax_id") not in ("", company.tax_number)
            or field(pay, "transaction_status") not in ("", "成功", "交易成功", "已完成", "已入账", "已扣款", "已到账", "SUCCESS")
            or any(field(d, "claim_no") for d in invoices + payments)
            or (not field(pay, "receipt_no") and not field(pay, "transaction_status"))
            or re.search(r"失败|撤销|冲正|退回|退款|退汇|待处理|处理中|预付|押金|保证金|借支|未成功|未到账|未扣款",
                         field(pay, "description"))
            or any(not invoice_identity(d) or field(d, "buyer_name") != company.name.strip()
                   or field(d, "buyer_tax_id") != company.tax_number.strip()
                   or field(d, "seller_tax_id") == company.tax_number.strip()
                   or not field(d, "seller_name") or not field(d, "total_amount") for d in invoices)
            or len({invoice_identity(d) for d in invoices}) != len(invoices)
            or total != sum(amount(d) for d in invoices)):
        return None
    try:
        issued = [date.fromisoformat(field(d, "issued_on")) for d in invoices]
    except ValueError:
        return None
    ids = [d.id for d in docs]
    if field(pay, "order_no"):
        if (claims or len(invoices) < 2 or len(field(pay, "order_no")) < 6
                or any(field(d, "order_no") != field(pay, "order_no")
                       or field(d, "seller_name") != field(pay, "payee_name")
                       or field(pay, "payee_tax_id") not in ("", field(d, "seller_tax_id")) for d in invoices)):
            return None
        from .intake_draft_proposal import draft_proposal
        proposal = draft_proposal(db, ids, "已经付款", allow_model=False)
        if not proposal["ready_to_save"]:
            return None
        bank, _ = PresetChart(db).parent("1002")
        if not bank:
            return None
        credits = [e for e in proposal["entries"] if e["account_id"] == bank.id]
        if (not credits or len({e["sub_account"] for e in credits}) != 1
                or sum(Decimal(e["credit"]) for e in credits) != total):
            return None
        detail = bank_detail(db, pay, company, bank)
        if detail and credits[0]["sub_account"] not in ("", detail):
            return None
        proposal["entries"] = [e for e in proposal["entries"] if e["account_id"] != bank.id]
        proposal["entries"].append(dict(credits[0], credit=str(total), summary=proposal["note"],
                                        sub_account=detail or credits[0]["sub_account"]))
        proposal["matched_rule"] = {"source": "composite", "name": "共同订单逐票计费、一次付款"}
        return proposal

    purpose, period = _purpose(pay), service_period(pay)
    if not period or any(field(d, "order_no") for d in docs):
        return None
    month = day.isoformat()[:7]
    lag = (day.year-int(period[:4]))*12 + day.month-int(period[-2:])
    if lag not in (0, 1) or any(d.isoformat()[:7] not in {period, month} for d in issued):
        return None
    reimbursement = purpose in {"通讯服务", "车辆燃油"}
    if purpose == "车辆燃油":
        if not claims or any(classify(d, company.name, company.tax_number).signals != ("车辆燃油",)
                             or field(d, "invoice_type") != "普通发票" for d in invoices):
            return None
        claim = claims[0]
        if (not field(claim, "claim_no") or field(claim, "claim_approved") != "已通过"
                or (letters and authorization_issue(claim, pay, letters, company))
                or (not letters and field(claim, "claimant_name") != field(pay, "payee_name"))
                or field(claim, "attachment_type") != "费用报销单" or "油费" not in field(claim, "description")
                or service_period(claim) != period or amount(claim) != total
                or _items(claim) != Counter(amount(d) for d in invoices)
                or db.scalar(select(models.ExpenseClaim.id).where(models.ExpenseClaim.tenant_id == tenant,
                    models.ExpenseClaim.claim_no == field(claim, "claim_no")).limit(1))):
            return None
        from .intake_draft_proposal import _money
        if any(_money(d, "tax_amount") is None or _money(d, "net_amount") is None
               or _money(d, "net_amount") + _money(d, "tax_amount") != amount(d) for d in invoices):
            return None
    elif purpose == "通讯服务":
        inv = invoices[0]
        if (len(invoices) != 1 or claims or service_period(inv) != period
                or field(inv, "billing_type") != "通信月结账单" or field(inv, "tax_display") != "星号"
                or field(inv, "seller_name") == field(pay, "payee_name")
                or field(inv, "invoice_type") != "普通发票"
                or (field(inv, "net_amount") and field(inv, "net_amount") != field(inv, "total_amount"))
                or classify(inv, company.name, company.tax_number).signals != ("通讯服务",)
                or any(field(inv, k) for k in ("tax_rate", "tax_amount"))):
            return None
    elif purpose in {"车辆租赁", "服务器租赁"}:
        inv = invoices[0]
        if (lag or claims or len(invoices) != 1 or field(inv, "tax_display") != "免税"
                or field(inv, "invoice_type") != "普通发票" or field(inv, "billing_type") not in ("", purpose)
                or service_period(inv) not in ("", period)
                or field(inv, "seller_name") != field(pay, "payee_name")
                or field(pay, "payee_tax_id") not in ("", field(inv, "seller_tax_id"))
                or "有形动产经营租赁" not in field(inv, "description")
                or field(inv, "net_amount") != field(inv, "total_amount")
                or any(not _zero_or_absent(inv, k) for k in ("tax_amount", "tax_rate"))):
            return None
    else:
        return None
    customers = db.scalars(select(models.Customer).where(models.Customer.tenant_id == tenant,
        models.Customer.name == field(pay, "payee_name"), models.Customer.is_active.is_(True))).all()
    if len(customers) != 1 or (not reimbursement and customers[0].tax_number != field(invoices[0], "seller_tax_id")):
        return None
    approved = None
    if not reimbursement:
        approved = match_approved(db, Evidence("buyer", "payment_confirmed", (purpose,), ()))
        if approved and (len(approved.lines) != 2 or
                         {(x["side"], x["account_code"]) for x in approved.lines}
                         != {("debit", PresetChart(db).parent("6602")[0].code), ("credit", PresetChart(db).parent("1002")[0].code)} or
                         any(x.get("amount_basis") != "gross" for x in approved.lines)):
            return None
    rule = approved or _standard_rule(db, company, purpose, "reimbursement" if reimbursement else "payment_confirmed",
                          "buyer", "6602", "2241" if reimbursement else "1002")
    if not rule or (reimbursement and not _standard_rule(db, company, "报销款支付", "bank_transaction_confirmed",
                                                        "neutral", "2241", "1002")):
        return None
    chart = PresetChart(db)
    expense, _ = chart.parent("6602")
    bank, _ = chart.parent("1002")
    if not expense or not bank:
        return None
    expected = {"通讯服务": ("通讯费", "通信费", "邮电通讯费"), "车辆燃油": ("车辆费用",),
                "车辆租赁": ("车辆租赁费", "租赁费"), "服务器租赁": ("服务器租赁费", "租赁费")}
    detail = ""
    explicit = {x["side"]: x.get("sub_account_name", "") for x in approved.lines} if approved else {}
    if approved and (expense.name != "管理费用" or bank.name != "银行存款"):
        return None
    for label in ([explicit["debit"]] if explicit.get("debit") else expected[purpose]):
        options = chart.details.get((expense.id, label), [])
        if options:
            if len(options) != 1 or not options[0].is_active:
                return None
            detail = label
            break
    if not detail:
        return None
    summary = f"{period} {purpose}（{'报销已付款，复核垫付及前期计提' if reimbursement else '付款，复核费用化及所属期'}）"
    if letters:
        summary += " · 已人工核对代领授权"
    entries = [dict(summary=f"{summary} · 发票 #{d.id}", account_id=expense.id, sub_account=detail,
                    debit=str(amount(d)), credit="0") for d in invoices]
    bank_name = bank_detail(db, pay, company, bank)
    if explicit.get("credit") and explicit["credit"] != bank_name:
        return None
    entries.append(dict(summary=summary, account_id=bank.id, sub_account=bank_name,
                        debit="0", credit=str(total)))
    return dict(document_ids=ids, voucher_date=day.isoformat(), invoice_date=field(invoices[0], "issued_on"),
                customer_id=customers[0].id, customer_name=customers[0].name, entries=entries,
                note=summary, matched_rule={"name": approved.name, "version": approved.version, "source": "tenant"} if approved else {"name": purpose + ("报销及付款" if reimbursement else "月结付款"),
                                           "source": "system"}, account_candidate=None,
                business_context="费用报销" if reimbursement else "已经付款",
                auto_basis="settlement", missing=[], ready_to_save=True,
                warnings=["复核付款账户、原期计提及抵扣口径；若已确认费用请改做往来核销。"])
