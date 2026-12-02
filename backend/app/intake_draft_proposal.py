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


def draft_proposal(db: Session, document_ids: list[int], context: str = "未说明",
                   gross_expense_confirmed: bool = False) -> dict:
    documents = _load_documents(db, document_ids)
    tenant_id = get_current_tenant() or 1
    warnings = [warning for doc in documents for warning in (doc.warnings or [])]
    if any(isinstance(item, dict) and item.get("conflicts")
           for doc in documents for item in (doc.extracted_fields or {}).values()):
        warnings.append("原件字段存在多个冲突值，请先核对")
    # 旧账附件可能没有智能收集记录。按大小缩小范围，再核对原件哈希。
    import hashlib
    from pathlib import Path
    pending = [d for d in documents if not d.voucher_id and d.document_type in {"invoice", "payment"}]
    hashes = {d.sha256 for d in pending}
    linked = set()
    if hashes:
        for attachment in db.scalars(select(models.Attachment).where(
                models.Attachment.tenant_id == tenant_id, models.Attachment.voucher_id.is_not(None),
                models.Attachment.size_bytes.in_({d.size_bytes for d in pending}))):
            try:
                with Path(attachment.stored_path).open("rb") as source:
                    if hashlib.file_digest(source, "sha256").hexdigest() in hashes:
                        linked.add(attachment.voucher_id)
            except OSError:
                warnings.append("同大小的历史附件不可读，请核对重复归属")
    if linked:
        warnings.append("相同原件已关联凭证 ID " + "、".join(map(str, sorted(linked))) + "，请核对旧账，避免重复制证")
    critical_warnings = list(warnings)
    invoices = [doc for doc in documents if doc.document_type == "invoice"]
    payments = [doc for doc in documents if doc.document_type == "payment"]
    result = {"document_ids": document_ids, "voucher_date": None, "invoice_date": None,
              "note": "", "customer_id": None, "customer_name": None,
              "entries": [], "matched_rule": None, "account_candidate": None,
              "business_context": context, "warnings": warnings,
              "missing": [], "ready_to_save": False}
    payment_only = len(documents) == len(payments) == 1
    if not payment_only and len(invoices) != 1:
        if len(documents) == 1:
            doc = documents[0]
            result["note"] = (field(doc, "description") or field(doc, "item_summary"))[:200]
            result["customer_name"] = field(doc, "merchant") or None
            occurred = business_date(doc)
            result["voucher_date"] = occurred.isoformat() if occurred else None
        result["missing"].append("请补充同一业务的发票或银行回单；多张发票需逐笔核对")
        return result
    invoice = payments[0] if payment_only else invoices[0]
    if is_red(invoice):
        result["missing"].append("红字发票须先关联原凭证")
        return result
    if len(documents) > 1:
        groups = group_documents(db, document_ids)
        if len(groups) != 1 or set(groups[0].document_ids) != set(document_ids):
            # 原件未成组时仅取发票字段，不借用其它材料的日期或付款事实。
            partial = draft_proposal(db, [invoice.id], context, gross_expense_confirmed)
            partial["document_ids"] = document_ids
            partial["missing"].insert(0, "原件没有形成唯一证据组，请拆分或核对归属")
            partial["warnings"] = list(dict.fromkeys(warnings + partial["warnings"]))
            partial["ready_to_save"] = False
            return partial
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
    if payment_only and context == "未说明":
        tentative = "银行利息已入账" if evidence.signals == ("银行利息",) else "银行回单业务已核实"
        evidence = classify(invoice, company.name if company else "",
                            company.tax_number if company else "", tentative)
        result["missing"].append("回单仅供预填，请核实交易成功和用途后选择“" + tentative + "”")
    warnings.extend(evidence.warnings)
    if payment_only:
        if evidence.blocked or evidence.role != "neutral":
            result["missing"].append("请核实银行流水和用途后选择银行回单业务已核实或银行利息已入账")
    elif evidence.blocked or evidence.role not in {"buyer", "seller"}:
        result["missing"].append("请在企业信息核对税号及购销方身份")
    if evidence.event == "reimbursement" and classify(
            invoice, company.name if company else "", company.tax_number if company else "").role != "buyer":
        result["missing"].append("报销票据购方与本账套身份尚未核实")
    party_name = field(invoice, "seller_name" if evidence.role == "buyer" else "buyer_name")
    party_tax = field(invoice, "seller_tax_id" if evidence.role == "buyer" else "buyer_tax_id")
    bank_side = None
    if payment_only:
        payer, payee = field(invoice, "payer_name"), field(invoice, "payee_name")
        ours = company.name.strip() if company else ""
        party_tax = ""
        party_name = field(invoice, "merchant")
        if ours and payer and payee and payer != payee:
            if ours == payer:
                party_name, bank_side = payee, "credit"
            elif ours == payee:
                party_name, bank_side = payer, "debit"
        if not bank_side:
            result["missing"].append("回单收付款主体或方向待核对")
    customers = db.scalars(select(models.Customer).where(
        models.Customer.tenant_id == tenant_id, models.Customer.is_active.is_(True))).all()
    matches = [row for row in customers if party_tax and row.tax_number.strip().upper() == party_tax.upper()]
    if not matches and party_name:
        matches = [row for row in customers if row.name.strip() == party_name
                   and (not party_tax or not row.tax_number.strip())]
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
    if not payments and business_date(invoice):
        dates.add(business_date(invoice))
    if len(dates) == 1:
        result["voucher_date"] = next(iter(dates)).isoformat()
    else:
        result["missing"].append("业务日期待确认；开票日不能代替业务发生日")
    description = field(invoice, "description") or field(invoice, "item_summary")
    if description:
        result["note"] = (f'{party_name} {description}' if party_name else description)[:200]
    else:
        result["missing"].append("业务摘要待确认")
    total = _money(invoice, "transaction_amount" if payment_only else "total_amount")
    tax = _money(invoice, "tax_amount")
    if total is None or total <= 0:
        result["missing"].append("价税合计未可靠识别")
    net = _money(invoice, "net_amount")
    inconsistent = total is not None and tax is not None and (
        tax > total or (net is not None and net + tax != total))
    if inconsistent:
        result["missing"].append("税额、金额与价税合计不一致")
    if not payment_only and tax is None:
        result["missing"].append("税额未可靠识别，不能自动按含税金额入费用")
    if context == "未说明":
        result["missing"].append("请补充付款、报销、验收或履约等业务事实")
    rule = match_approved(db, evidence) if not evidence.blocked else None
    rule = rule or (match_system_preset(db, evidence, company) if not evidence.blocked else None)
    if payment_only and rule:
        sides = [line["side"] for line in rule.lines if line["account_code"] == "1002"]
        if evidence.role != "neutral" or len(sides) != 1 or (bank_side and sides != [bank_side]):
            result["missing"].append("回单收付方向和银行分录不符")
            rule = None
    if not payment_only and payments:
        if len(payments) != 1 or _money(payments[0], "transaction_amount") != total:
            result["missing"].append("回单与发票金额未一对一匹配")
        if evidence.event in {"unpaid", "inventory_received_unpaid"}:
            result["missing"].append("回单与未付款事实冲突")
        if evidence.role == "buyer" and company and evidence.event in {"payment_confirmed", "inventory_received_paid"}:
            payer = field(payments[0], "payer_name")
            payee = field(payments[0], "payee_name")
            if (payer and payer != company.name.strip()) or (payee and payee != party_name):
                result["missing"].append("回单主体与购销方不一致")
    if rule is None:
        result["missing"].append("没有唯一适配的已批准或系统分录规则")
        if not payment_only and context != "未说明" and not evidence.blocked:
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
        if "1002" in codes and not payments:
            result["missing"].append("银行存款分录须补齐银行回单")
        accounts = db.scalars(select(models.Account).where(
            models.Account.tenant_id == tenant_id, models.Account.code.in_(codes),
            models.Account.is_active.is_(True))).all()
        by_code = {row.code: row for row in accounts}
        values = {"gross": total, "net": _money(invoice, "net_amount"), "tax": tax}
        # 明确不抵扣只影响本次系统购方费用或采购模板，不改变账套模板金额依据。
        result["can_confirm_gross"] = bool(
            hasattr(rule, "pack_version") and evidence.role == "buyer"
            and len(rule.lines) == 2 and tax and total and not inconsistent
            and all(line.get("amount_basis", "manual") == "manual" for line in rule.lines)
            and any(line["side"] == "debit" and line["account_code"] in
                    {"6601", "6602", "6603", "1403", "1405"} for line in rule.lines))
        confirmed = result["can_confirm_gross"] and gross_expense_confirmed
        if confirmed:
            result["note"] = result["note"][:185] + "（含税计入，不抵扣）"
        manual_gross = len(rule.lines) == 2 and (payment_only or tax == 0 or confirmed)
        if inconsistent:
            manual_gross = False
            values = {}
        entries = []
        for line in rule.lines:
            account = by_code.get(line["account_code"])
            if account is None:
                result["missing"].append("规则中的科目已停用")
                break
            basis = line.get("amount_basis", "manual")
            amount = total if basis == "manual" and manual_gross else values.get(basis)
            if amount is None or amount <= 0:
                result["missing"].append("规则金额依据不足，需核对税额及分录")
                amount = Decimal("0")
            entries.append({"summary": result["note"], "account_id": account.id,
                            "sub_account": line.get("sub_account_name", ""),
                            "debit": str(amount if line["side"] == "debit" else 0),
                            "credit": str(amount if line["side"] == "credit" else 0)})
        else:
            result["entries"] = entries
            debits = sum(Decimal(row["debit"]) for row in entries)
            if total is not None and debits != total:
                result["missing"].append("分录合计与原件金额不符，需核对分摊或重复取数")
            if debits != sum(Decimal(row["credit"]) for row in entries):
                result["missing"].append("分录借贷未平衡")
    result["warnings"] = list(dict.fromkeys(warnings))
    result["missing"] = list(dict.fromkeys(result["missing"]))
    result["ready_to_save"] = bool(result["entries"] and not result["missing"]
                                   and not critical_warnings)
    return result
