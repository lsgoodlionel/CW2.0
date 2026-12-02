"""将原件和已启用规则合成为可反复补充的凭证草稿预填，不写账。"""
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .financial_rules import match_approved, match_system_preset
from .intake_account_rules import classify
from .intake_grouping import business_date, field, group_documents, is_red
from .intake_vouchers import _load_documents
from .intake_llm import suggest_account
from .tenant import get_current_tenant


def _money(document, name: str) -> Decimal | None:
    raw = field(document, name)
    try:
        value = Decimal(raw)
        return value if value.is_finite() and value >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def draft_proposal(db: Session, document_ids: list[int], context: str = "未说明") -> dict:
    documents = _load_documents(db, document_ids)
    tenant_id = get_current_tenant() or 1
    warnings = [warning for doc in documents for warning in (doc.warnings or [])]
    critical_warnings = list(warnings)
    invoices = [doc for doc in documents if doc.document_type == "invoice"]
    payments = [doc for doc in documents if doc.document_type == "payment"]
    result = {"document_ids": document_ids, "voucher_date": None, "invoice_date": None,
              "note": "", "customer_id": None, "customer_name": None,
              "entries": [], "matched_rule": None, "account_candidate": None,
              "business_context": context, "warnings": warnings,
              "missing": [], "ready_to_save": False}
    if len(invoices) != 1:
        result["missing"].append("请选择同一业务的一张发票及相关回单；多张发票需逐笔核对")
        return result
    invoice = invoices[0]
    if is_red(invoice):
        result["missing"].append("红字发票须先关联原凭证")
        return result
    if len(documents) > 1:
        groups = group_documents(db, document_ids)
        if len(groups) != 1 or set(groups[0].document_ids) != set(document_ids):
            result["missing"].append("原件没有形成唯一证据组，请拆分或核对归属")
            return result
        warnings.extend(groups[0].warnings)
        critical_warnings.extend(groups[0].warnings)
        if (context == "未说明" and payments and not groups[0].warnings
                and any(reason.startswith("金额、") for reason in groups[0].reasons)
                and len(payments) == 1 and _money(payments[0], "transaction_amount") == _money(invoice, "total_amount")):
            context = "已经付款"
            result["business_context"] = context
            warnings.append("已根据同组回单推定付款，过账前须核对银行流水")
    company = db.scalar(select(models.CompanyInfo).where(
        models.CompanyInfo.tenant_id == tenant_id).order_by(models.CompanyInfo.id).limit(1))
    evidence = classify(invoice, company.name if company else "",
                        company.tax_number if company else "", context)
    warnings.extend(evidence.warnings)
    if evidence.blocked or evidence.role not in {"buyer", "seller"}:
        result["missing"].append("请在企业信息核对税号及购销方身份")
    party_name = field(invoice, "seller_name" if evidence.role == "buyer" else "buyer_name")
    party_tax = field(invoice, "seller_tax_id" if evidence.role == "buyer" else "buyer_tax_id")
    customers = db.scalars(select(models.Customer).where(
        models.Customer.tenant_id == tenant_id, models.Customer.is_active.is_(True))).all()
    matches = [row for row in customers if party_tax and row.tax_number.strip().upper() == party_tax.upper()]
    if not matches and party_name:
        matches = [row for row in customers if row.name.strip() == party_name]
    if len(matches) == 1:
        result["customer_id"] = matches[0].id
        result["customer_name"] = matches[0].name
    elif party_name:
        result["customer_name"] = party_name
        result["missing"].append("往来单位未唯一匹配，请选择或建立往来档案")
    else:
        result["missing"].append("票面往来单位不足以唯一匹配，请先核对往来档案")
    result["invoice_date"] = field(invoice, "issued_on") or None
    dates = {business_date(doc) for doc in payments if business_date(doc)}
    if len(dates) == 1:
        result["voucher_date"] = next(iter(dates)).isoformat()
    else:
        result["missing"].append("业务日期待确认；开票日不能代替业务发生日")
    description = field(invoice, "description") or field(invoice, "item_summary")
    if description:
        result["note"] = (f'{party_name} {description}' if party_name else description)[:200]
    else:
        result["missing"].append("业务摘要待确认")
    total = _money(invoice, "total_amount")
    tax = _money(invoice, "tax_amount")
    if total is None or total <= 0:
        result["missing"].append("价税合计未可靠识别")
    if tax is None:
        result["missing"].append("税额未可靠识别，不能自动按含税金额入费用")
    if context == "未说明":
        result["missing"].append("请补充付款、报销、验收或履约等业务事实")
    rule = match_approved(db, evidence) if not evidence.blocked else None
    rule = rule or (match_system_preset(db, evidence, company) if not evidence.blocked else None)
    if rule is None:
        result["missing"].append("没有唯一适配的已批准或系统分录规则")
        if context != "未说明" and not evidence.blocked:
            candidate = suggest_account(db, invoice.id, context)
            if candidate is not None:
                result["account_candidate"] = {
                    "account_id": candidate.account_id, "account_code": candidate.account_code,
                    "account_name": candidate.account_name, "reason": candidate.reason,
                    "source": candidate.source, "feedback_id": candidate.feedback_id,
                }
    else:
        result["matched_rule"] = {"name": rule.name, "source": "system" if hasattr(rule, "pack_version") else "tenant"}
        codes = {line["account_code"] for line in rule.lines}
        accounts = db.scalars(select(models.Account).where(
            models.Account.tenant_id == tenant_id, models.Account.code.in_(codes),
            models.Account.is_active.is_(True))).all()
        by_code = {row.code: row for row in accounts}
        values = {"gross": total, "net": _money(invoice, "net_amount"), "tax": tax}
        # 旧模板的 manual 只在明确零税额、两行等额时可填；非零税额不得擅自决定抵扣。
        manual_gross = len(rule.lines) == 2 and tax == 0 and total is not None
        entries = []
        for line in rule.lines:
            account = by_code.get(line["account_code"])
            if account is None:
                result["missing"].append("规则中的科目已停用")
                break
            basis = line.get("amount_basis", "manual")
            amount = total if basis == "manual" and manual_gross else values.get(basis)
            if amount is None:
                result["missing"].append("规则金额依据不足，需核对税额及分录")
                amount = Decimal("0")
            entries.append({"summary": result["note"], "account_id": account.id,
                            "sub_account": line.get("sub_account_name", ""),
                            "debit": str(amount if line["side"] == "debit" else 0),
                            "credit": str(amount if line["side"] == "credit" else 0)})
        else:
            result["entries"] = entries
            if sum(Decimal(row["debit"]) for row in entries) != sum(Decimal(row["credit"]) for row in entries):
                result["missing"].append("分录借贷未平衡")
    result["warnings"] = list(dict.fromkeys(warnings))
    result["missing"] = list(dict.fromkeys(result["missing"]))
    result["ready_to_save"] = bool(result["entries"] and not result["missing"]
                                   and not critical_warnings)
    return result
