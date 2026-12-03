"""合同、订单和缴款凭证的独立草稿建议，不从合同签订推断履约。"""
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from . import models
from .financial_rules import match_approved, match_system_preset
from .intake_account_rules import classify
from .intake_grouping import business_date, field, is_red
from .tenant import get_current_tenant


def _amount(doc, key):
    try:
        value = Decimal(field(doc, key))
        if value.is_finite() and 0 < value < 10**16 and value == value.quantize(Decimal("0.01")):
            return value
    except InvalidOperation:
        pass
    return None


def support_proposal(db, documents, result):
    missing = result["missing"]
    sources = [d for d in documents if d.document_type in {"contract", "order", "tax_payment"}]
    receipts = [d for d in documents if d.document_type == "payment"]
    if len(sources) != 1 or len(receipts) > 1 or len(documents) != 1 + len(receipts):
        missing.append("请选择单份合同、订单或税票，付款时可附同笔银行回单")
        return result
    doc = sources[0]
    context = result["business_context"]
    tax = doc.document_type == "tax_payment"
    party = field(doc, "payee_name") if tax else field(doc, "seller_name") or field(doc, "merchant")
    item = field(doc, "tax_type" if tax else "description")
    number = field(doc, doc.document_type + "_no")
    result["note"] = " ".join(filter(None, (party, item, number)))[:200]
    result["customer_name"] = party or None
    occurred = business_date(doc)
    result["voucher_date"] = occurred.isoformat() if occurred else None
    tenant = get_current_tenant() or 1
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    contexts = ["单税种已计提并缴清"] if tax else ["采购全额预付未交付", "办公用品本期已领用未付款不抵扣"]
    if context not in contexts:
        missing.append("请确认业务事实后选择" + "或".join(contexts))
        return result
    if not company or not company.name or any(is_red(d) for d in documents):
        missing.append("请核对企业信息及红冲标记")
        return result
    evidence = classify(doc, company.name, company.tax_number, context)
    if evidence.blocked:
        missing.extend(evidence.warnings)
        return result
    if tax and item not in {"企业所得税", "个人所得税", "印花税", "城市维护建设税", "教育费附加", "地方教育费附加"}:
        missing.append("税种不明、多税种或需核对结转明细，请逐项核实")
        return result
    if not tax:
        matches = db.scalars(select(models.Customer).where(models.Customer.tenant_id == tenant,
            models.Customer.name == party, models.Customer.is_active.is_(True))).all()
        seller_tax = field(doc, "seller_tax_id")
        if (party and party != company.name and len(matches) == 1
                and (not seller_tax or matches[0].tax_number == seller_tax)):
            result["customer_id"] = matches[0].id
        else:
            missing.append("请核对供应商及往来档案")
        if not number:
            missing.append("合同或订单编号待核对")
    rule = match_approved(db, evidence) or match_system_preset(db, evidence, company)
    if rule is None:
        missing.append("没有启用且兼容的分录规则")
        return result
    system = hasattr(rule, "pack_version")
    result["matched_rule"] = {"name": rule.name, "source": "system" if system else "tenant"}
    result["note"] = (context + " " + result["note"])[:200]
    amount = _amount(doc, "total_amount")
    if not amount:
        missing.append("原件总金额缺失或无效")
        return result
    paid = evidence.event != "unpaid"
    if paid and not receipts:
        missing.append("请补充同笔银行回单")
    if receipts:
        receipt = receipts[0]
        if (not paid or not party or party == company.name or field(receipt, "payer_name") != company.name
                or field(receipt, "payee_name") != party or _amount(receipt, "transaction_amount") != amount
                or not occurred or business_date(receipt) != occurred):
            missing.append("付款事实、主体、金额或日期无法与原件核对")
            return result
    if not occurred:
        missing.append("请核实实际业务日期，不使用签约或下单日期")
    if not system:
        missing.append("已匹配账套覆盖规则，请核对分摊及税务口径后手工填写")
        return result
    for line in rule.lines:
        code = line["account_code"]
        account = db.scalar(select(models.Account).where(models.Account.tenant_id == tenant,
                                                         models.Account.code == code))
        sub = line.get("sub_account_name", "")
        if tax and line.get("template_code", code) == "2221":
            sub = "应交" + item
            if not db.scalar(select(models.SubAccount.id).where(models.SubAccount.tenant_id == tenant,
                    models.SubAccount.account_id == account.id, models.SubAccount.name == sub,
                    models.SubAccount.is_active.is_(True))):
                missing.append("请启用对应应交税费明细")
                return result
        entry = dict(summary=result["note"], account_id=account.id, sub_account=sub, debit="0", credit="0")
        entry[line["side"]] = str(amount)
        result["entries"].append(entry)
    result["ready_to_save"] = not missing and not result["warnings"]
    return result
