"""将原件和已启用规则合成为可反复补充的凭证草稿预填，不写账。"""
from calendar import monthrange
from datetime import date

from fastapi import HTTPException
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .financial_rules import PresetChart, approved_matches, match_system_preset
from .intake_account_rules import Evidence, classify
from .intake_bank import bank_context, bank_detail, posted_fee_detail
from .intake_prefill import invoice_amount_fields
from .intake_grouping import business_date, field, group_documents, is_red
from .intake_vouchers import _load_documents
from .intake_llm import suggest_account
from .tenant import get_current_tenant


def _money(document, name: str, raw=None) -> Decimal | None:
    raw = field(document, name) if raw is None else raw
    try:
        value = Decimal(raw)
        return value if value.is_finite() and value >= 0 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def draft_proposal(db: Session, document_ids: list[int], context: str = "未说明",
                   gross_expense_confirmed: bool = False,
                   tax_choices: dict[int, str] | None = None, confirmed_date: date | None = None, *, allow_model=True) -> dict:
    documents = _load_documents(db, document_ids, lock=False)
    tenant_id = get_current_tenant() or 1
    warnings = [warning for doc in documents for warning in (doc.warnings or [])]
    if any(isinstance(item, dict) and item.get("conflicts")
           for doc in documents for item in (doc.extracted_fields or {}).values()):
        warnings.append("原件字段存在多个冲突值，请先核对")
    # 旧账附件可能没有智能收集记录。按大小缩小范围，再核对原件哈希。
    import hashlib
    from pathlib import Path
    pending = [d for d in documents if not d.voucher_id and d.document_type in {"invoice", "payment", "order", "contract", "tax_payment"}]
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
    if any(doc.voucher_id or doc.expense_claim_id or doc.status == "assigned" for doc in documents):
        result["missing"].append("原件已有归属，请打开原凭证或报销单核对")
        return result
    from .intake_perspective import group_perspective
    result["perspective"] = group_perspective(db, documents)
    if result["perspective"]["blocking"]:
        result["missing"].extend(result["perspective"]["issues"])
        return result
    tax_choices = tax_choices or {}
    if (set(tax_choices) - {doc.id for doc in invoices}
            or (gross_expense_confirmed and (len(invoices) != 1 or tax_choices))):
        raise HTTPException(422, "请逐张发票指定唯一的税务口径")
    if (len(documents) == len(payments)+1 and len(invoices) == 1 and payments and not critical_warnings
            and not confirmed_date and context in {"未说明", "已经付款", "银行回单业务已核实"}
            and all(field(p, "bank_kind") == "企业银行收费" for p in payments)
            and tax_choices.get(invoices[0].id) in (None, "gross")
            and not any(field(d, "claim_no") for d in documents)):
        from .intake_fee_group import fee_proposal
        proposal = fee_proposal(db, documents, gross_confirmed=(
            gross_expense_confirmed or tax_choices.get(invoices[0].id) == "gross"))
        if proposal:
            return proposal
    if any(field(d,"settlement_origin") for d in documents):
        from .intake_installment import installment_proposal
        return installment_proposal(db,documents)
    if any(field(d, "tax_payment_no") for d in documents) and context in {"未说明", "单税种已计提并缴清"}:
        from .intake_tax_settlement import tax_proposal, tax_issue
        proposal = tax_proposal(db, documents) if not critical_warnings else None
        if proposal:
            return proposal
        result["missing"].append(tax_issue(documents))
        return result
    if any(field(d, "accrual_voucher_no") for d in documents):
        from .intake_accrual import accrual_proposal, accrual_issue
        proposal = accrual_proposal(db, documents) if not critical_warnings else None
        if proposal:
            return proposal
        result["missing"].append(accrual_issue(documents))
        return result
    from .contract_accounting import contract_proposal
    contract = contract_proposal(db, documents, result)
    if contract is not None:
        return contract
    if not invoices and any(d.document_type in {"order", "contract", "tax_payment"} for d in documents):
        from .intake_support_proposal import support_proposal
        return support_proposal(db, documents, result)
    if any(field(d, "claim_no") for d in documents):
        result["missing"].append("原件标注报销单号，请先核对报销归属，避免重复入账")
        return result
    if len(invoices) > 1:
        return _multiple(db, invoices, payments, result, tax_choices, confirmed_date)
    return _single(db, documents, invoices, payments, result, critical_warnings,
                   gross_expense_confirmed, tax_choices, confirmed_date, allow_model=allow_model)


def _bill_date(doc, company, evidence):
    if (not company or not company.tax_number or evidence.blocked or evidence.role != "buyer"
            or evidence.signals != ("通讯服务",) or not field(doc, "invoice_no")
            or field(doc, "buyer_tax_id").upper() != company.tax_number.strip().upper()
            or not field(doc, "seller_tax_id") or not field(doc, "seller_name")
            or field(doc, "billing_type") != "通信月结账单" or field(doc, "tax_display") != "星号"
            or any(field(doc, key) for key in ("tax_amount", "tax_rate", "transaction_on", "occurred_on", "business_date"))
            or (field(doc, "net_amount") and _money(doc, "net_amount") != _money(doc, "total_amount"))):
        return None
    try:
        start = date.fromisoformat(field(doc, "service_period") + "-01")
        issued = date.fromisoformat(field(doc, "issued_on"))
    except ValueError:
        return None
    delta = (issued.year - start.year) * 12 + issued.month - start.month
    if delta in (0, 1):
        return min(issued, start.replace(day=monthrange(start.year, start.month)[1]))


def _single(db, documents, invoices, payments, result, critical_warnings, gross_expense_confirmed,
            tax_choices, confirmed_date, *, allocated=False, allow_model=True):
    tenant_id = get_current_tenant() or 1
    warnings = result["warnings"]
    context = result["business_context"]
    document_ids = result["document_ids"]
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
    company = db.scalar(select(models.CompanyInfo).where(
        models.CompanyInfo.tenant_id == tenant_id).order_by(models.CompanyInfo.id).limit(1))
    from . import intake_paid_order
    order_day = None
    supporting = [d for d in documents if d.document_type in {"order", "travel_itinerary"}]
    if supporting and not payment_only:
        from .intake_supplements import support_group_issue
        if issue := support_group_issue(db, documents):
            partial = _single(db, [invoice], invoices, [], result, critical_warnings,
                              gross_expense_confirmed, tax_choices, confirmed_date, allow_model=False)
            partial["entries"] = []
            partial["matched_rule"] = None
            partial["ready_to_save"] = False
            partial["missing"].insert(0, issue)
            return partial
        if (context == "未说明" and len(documents) == 2 and len(supporting) == 1
                and supporting[0].document_type == "order" and not critical_warnings
                and company and company.tax_number
                and field(invoice, "buyer_tax_id").upper() == company.tax_number.strip().upper()):
            order_day = intake_paid_order.paid_on(invoice, supporting[0])
        documents = [doc for doc in documents if doc not in supporting]
        if order_day:
            warnings.append("业务日期取同订单实际支付日，发票日期独立保留")
            result["review_notes"] = [intake_paid_order.REVIEW_NOTE]
        elif not payments and any(field(doc, "order_paid_on") for doc in supporting):
            warnings.append("订单已识别支付日期。请核对付款人、本账套用途与结算归属，并补企业付款回单或垫付报销依据")
    records = [d for d in documents if d.document_type == "acceptance"]
    if records:
        from .intake_reconcile import acceptance_context
        if len(records) != 1 or len(payments) > 1 or len(documents) != 2 + len(payments):
            result["missing"].append("验收单须对应一笔采购及至多一张付款回单")
            return result
        try:
            scene, accepted = acceptance_context(invoice, payments[0] if payments else None, records[0], company)
        except ValueError as error:
            result["missing"].append(str(error))
            return result
        if context not in {"未说明", scene} or (confirmed_date and confirmed_date != accepted):
            result["missing"].append("业务场景或日期与验收记录冲突")
            return result
        context = result["business_context"] = scene
        confirmed_date = accepted
        warnings.append("已关联采购验收记录，请核对原件、签收及结算")
    elif len(documents) > 1:
        core_ids = [d.id for d in documents]
        groups = group_documents(db, core_ids)
        if len(groups) != 1 or set(groups[0].document_ids) != set(core_ids):
            # 原件未成组时仅取发票字段，不借用其它材料的日期或付款事实。
            partial = draft_proposal(db, [invoice.id], context, gross_expense_confirmed, tax_choices, confirmed_date, allow_model=allow_model)
            partial["document_ids"] = document_ids
            partial["perspective"] = result["perspective"]
            partial["missing"].insert(0, "原件没有形成唯一证据组，请拆分或核对归属")
            partial["warnings"] = list(dict.fromkeys(warnings + partial["warnings"]))
            partial["entries"] = []
            partial["matched_rule"] = None
            partial["ready_to_save"] = False
            return partial
        warnings.extend(groups[0].warnings)
        critical_warnings.extend(groups[0].warnings)
        from .intake_reconcile import payment_match
        if (context == "未说明" and len(payments) == 1 and not groups[0].warnings
                and payment_match(invoice, payments[0])
                and ("订单号一致" in groups[0].reasons or
                     any(reason.startswith("金额、") for reason in groups[0].reasons))):
            context = "已经付款"
            result["business_context"] = context
            warnings.append("已根据同组回单推定付款，过账前须核对银行流水")
    bank = bank_context(db, invoice, company) if payment_only else None
    if bank and context not in {"未说明", bank.context}:
        result["missing"].append("业务场景与回单收付方向或业务类型冲突")
        return result
    if bank:
        context = result["business_context"] = bank.context
        result["auto_basis"] = "bank_receipt"
    evidence = classify(invoice, company.name if company else "",
                        company.tax_number if company else "", context)
    bill_date = None
    if (len(documents) == 1 and not allocated and not payment_only and context == "未说明"
            and not confirmed_date and not tax_choices and not gross_expense_confirmed):
        bill_date = _bill_date(invoice, company, evidence)
    if bill_date:
        # 仅借用应付模板生成待复核分录，未取得付款证据不认定实际结算状态。
        context = "通信月结暂估"
        evidence = classify(invoice, company.name, company.tax_number, "尚未付款")
        result["auto_basis"] = "telecom_bill"
        warnings.append("按通信账期暂估应付，不计进项税。请核对原期计提、实际付款或报销及费用部门。")
    if bank:
        evidence = Evidence("neutral", evidence.event, (bank.signal,), ())
        warnings.append("根据本企业单边回单、交易流水及回单编号预填，请核对银行账户和业务用途")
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
    bank_side = bank.bank_side if bank else None
    if payment_only and not bank:
        from .intake_perspective import document_perspective
        perspective = document_perspective(invoice, company.name if company else "", company.tax_number if company else "")
        party_name = perspective["counterparty_name"] or field(invoice, "merchant")
        party_tax = perspective["counterparty_tax_id"]
        bank_side = {"in":"debit", "out":"credit"}.get(perspective["cash_direction"])
        if not bank_side:
            result["missing"].append("回单收付款主体或方向待核对")
    customers = db.scalars(select(models.Customer).where(
        models.Customer.tenant_id == tenant_id, models.Customer.is_active.is_(True))).all()
    matches = [row for row in customers if party_tax and row.tax_number.strip().upper() == party_tax.upper()]
    if not matches and party_name:
        matches = [row for row in customers if row.name.strip() == party_name
                   and (not party_tax or not row.tax_number.strip())]
    if bill_date and (len(matches) != 1 or matches[0].name.strip() != party_name
                      or matches[0].tax_number.strip().upper() != party_tax.upper()):
        result["missing"].append("通信账单销方名称和税号须与同一往来档案一致")
    if len(matches) == 1:
        result["customer_id"] = matches[0].id
        result["customer_name"] = matches[0].name
    elif party_name:
        result["customer_name"] = party_name
        result["missing"].append("往来单位未唯一匹配，请选择或建立往来档案")
    elif not bank:
        result["missing"].append("票面往来单位不足以唯一匹配，请先核对往来档案")
    result["invoice_date"] = field(invoice, "issued_on") or None
    dates = {business_date(doc) for doc in payments if business_date(doc)}
    for key in ("occurred_on", "business_date", "transaction_on"):
        try:
            dates.add(date.fromisoformat(field(invoice, key)))
        except ValueError:
            pass
    if confirmed_date:
        dates.add(confirmed_date)
    if bill_date:
        dates.add(bill_date)
    if order_day:
        dates.add(order_day)
    if len(dates) == 1:
        result["voucher_date"] = next(iter(dates)).isoformat()
    else:
        result["missing"].append("业务日期待确认；开票日不能代替业务发生日")
    periods = {value[:7] for value in (result["invoice_date"], field(invoice, "service_period"),
                                       str(business_date(invoice) or ""), result["voucher_date"]) if value}
    if len(periods) > 1 and not bill_date:
        result["missing"].append("涉及跨期，请核对原期计提或预付凭证；已入账请补件，需调整请另建调整分录")
    if len(dates) > 1:
        result["missing"].append("确认日期与交易日期不同，请分开核对结算和业务确认")
    description = field(invoice, "description") or field(invoice, "item_summary")
    if bill_date:
        result["note"] = f'{field(invoice, "service_period")} 通信服务费（暂估应付，复核结算及归期） {party_name}'[:200]
    elif bank:
        result["note"] = bank.summary
    elif description:
        result["note"] = (f'{party_name} {description}' if party_name else description)[:200]
    else:
        result["missing"].append("业务摘要待确认")
    total = _money(invoice, "transaction_amount" if payment_only else "total_amount")
    amount_fields = invoice_amount_fields(invoice)
    tax_value = amount_fields.get("tax_amount")
    tax = _money(invoice, "tax_amount", tax_value.get("value") if isinstance(tax_value, dict) else tax_value)
    if total is None or total <= 0:
        result["missing"].append("价税合计未可靠识别")
    net_value = amount_fields.get("net_amount")
    net = _money(invoice, "net_amount", net_value.get("value") if isinstance(net_value, dict) else net_value)
    if isinstance(net_value, dict) and net_value.get("source") == "derived:total-minus-tax":
        warnings.append("未提供不含税金额，按价税合计减税额计算，请核对票面")
    if net is None and not field(invoice, "net_amount") and total is not None and tax is not None and total >= tax:
        net = total - tax
        warnings.append("未提供不含税金额，按价税合计减税额计算，请核对票面")
    inconsistent = bool(field(invoice, "net_amount") and net is None) or (
        total is not None and tax is not None and (tax > total or (net is not None and net + tax != total)))
    if inconsistent:
        result["missing"].append("税额、金额与价税合计不一致")
    if any(isinstance(amount_fields.get(key), dict) and amount_fields[key].get("conflicts")
           for key in ("total_amount", "net_amount", "tax_amount")):
        critical_warnings.append("票面金额存在冲突")
        tax = None
    if not payment_only and tax is None and not bill_date:
        result["missing"].append("税额未可靠识别，不能自动按含税金额入费用；请核对发票明细或补传数电原件（PDF、OFD、XML），仅凭实付金额无法确认税额")
    if order_day:
        result["warnings"] = [note for note in result["warnings"] if "仅凭发票不能确认" not in note]
    if order_day and evidence.role == "buyer" and not evidence.blocked and not tax_choices and not gross_expense_confirmed:
        if critical_warnings:
            result["missing"].append("原件存在冲突，请核对来源")
        if issue := intake_paid_order.competing_evidence(db, invoice, document_ids):
            result["missing"].append(issue)
        return intake_paid_order.proposal(db, invoice, result, amount_fields, total, tax, net)
    if context == "未说明":
        result["missing"].append("请补充付款、报销、验收或履约等业务事实")
    if supporting:
        from .intake_supplements import order_payment_issue
        result["missing"].extend(issue for doc in supporting if (issue := order_payment_issue(doc, payments, context)))
    approved = approved_matches(db, evidence)
    rule = approved[0] if len(approved) == 1 else None
    if not approved and not evidence.blocked:
        rule = match_system_preset(db, evidence, company)
    if payment_only and rule:
        sides = [line["side"] for line in rule.lines if line.get("template_code", line["account_code"]) == "1002"]
        if evidence.role != "neutral" or len(sides) != 1 or (bank_side and sides != [bank_side]):
            result["missing"].append("回单收付方向和银行分录不符")
            rule = None
    if not payment_only and payments:
        if len(payments) != 1 or _money(payments[0], "transaction_amount") != total:
            result["missing"].append("回单与发票金额未一对一匹配")
        if evidence.event in {"unpaid", "inventory_received_unpaid"}:
            result["missing"].append("回单与未付款事实冲突")
        if evidence.role == "seller" and company:
            from .intake_perspective import document_perspective, same_party
            receipt = document_perspective(payments[0], company.name, company.tax_number)
            if receipt["cash_direction"] != "in" or not same_party(invoice,"buyer",payments[0],"payer"):
                result["missing"].append("销方收入所附回单须为本企业向同一客户收款；退款或第三方结算请使用专项流程")
        if evidence.role == "buyer" and company and evidence.event in {"payment_confirmed", "inventory_received_paid"}:
            from .intake_perspective import document_perspective, same_party
            receipt = document_perspective(payments[0],company.name,company.tax_number)
            if receipt["cash_direction"] != "out" or not same_party(invoice,"seller",payments[0],"payee"):
                result["missing"].append("回单主体与购销方不一致")
    if rule is None:
        result["missing"].append("有多条已批准账套规则符合条件，请核对模板" if len(approved) > 1
                                 else "没有唯一适配的已批准或系统分录规则")
        if allow_model and not bill_date and not allocated and not payment_only and context != "未说明" and not evidence.blocked:
            candidate = suggest_account(db, invoice.id, context)
            if candidate is not None:
                result["account_candidate"] = {
                    "account_id": candidate.account_id, "account_code": candidate.account_code,
                    "account_name": candidate.account_name, "reason": candidate.reason,
                    "source": candidate.source, "feedback_id": candidate.feedback_id,
                }
    else:
        from .financial_rules import _industry, INDUSTRIES
        from .financial_automation import matching_basis
        result["matched_rule"] = {"name": rule.name, "source": "system" if hasattr(rule, "pack_version") else "tenant",
            "version": rule.pack_version if hasattr(rule, "pack_version") else rule.version,
            "code": rule.code if hasattr(rule, "code") else str(rule.id),
            "matching_basis": matching_basis(company, INDUSTRIES[_industry(company)][0])}
        if bill_date and (not hasattr(rule, "pack_version") or len(rule.lines) != 2 or
                {(line["side"], line.get("template_code", line["account_code"])) for line in rule.lines}
                != {("debit", "6602"), ("credit", "2202")}):
            result["missing"].append("请核对账套自定义规则与通信暂估口径")
        codes = {line["account_code"] for line in rule.lines}
        if any(line.get("template_code", line["account_code"]) == "1002" for line in rule.lines) and not payments and not allocated:
            result["missing"].append("银行存款分录须补齐银行回单")
        accounts = db.scalars(select(models.Account).where(
            models.Account.tenant_id == tenant_id, models.Account.code.in_(codes),
            models.Account.is_active.is_(True))).all()
        by_code = {row.code: row for row in accounts}
        values = {"gross": total, "net": net, "tax": tax}
        # 明确不抵扣只影响本次系统购方费用或采购模板，不改变账套模板金额依据。
        result["can_confirm_gross"] = bool(
            hasattr(rule, "pack_version") and evidence.role == "buyer"
            and len(rule.lines) == 2 and tax and total and not inconsistent
            and all(line.get("amount_basis", "manual") == "manual" for line in rule.lines)
            and any(line["side"] == "debit" and line.get("template_code") in
                    {"6601", "6602", "6603", "1403", "1405"} for line in rule.lines))
        choice = tax_choices.get(invoice.id, "gross" if gross_expense_confirmed else "")
        confirmed = result["can_confirm_gross"] and choice == "gross"
        vat = None
        if (result["can_confirm_gross"] and company and company.taxpayer_kind == "general"
                and _money(invoice, "net_amount") and field(invoice, "invoice_no") and company.tax_number
                and field(invoice, "buyer_tax_id").upper() == company.tax_number.strip().upper()
                and not any(word in description + context + rule.signal for word in ("餐饮", "娱乐", "福利", "招待", "贷款"))):
            chart = PresetChart(db)
            vat_account, issue = chart.parent("2221")
            if not issue:
                details = chart.details.get((vat_account.id, "应交增值税（进项税额）"), [])
                if len(details) == 1 and details[0].is_active:
                    vat = vat_account
        split = choice == "deduct" and vat is not None
        if choice and not (confirmed or split):
            result["missing"].append("本票当前不能使用所选税务口径，请重新核对")
        if not payment_only:
            result["allocations"] = [dict(document_id=invoice.id, invoice_no=field(invoice, "invoice_no"),
                issued_on=result["invoice_date"], service_period=field(invoice, "service_period"),
                gross=str(total) if total is not None else None, tax=str(tax) if tax is not None else None,
                can_gross=result["can_confirm_gross"], can_deduct=vat is not None)]
        if split:
            result["note"] = result["note"][:185] + "（已核实全额抵扣）"
        if confirmed:
            result["note"] = result["note"][:185] + "（含税计入，不抵扣）"
        manual_gross = len(rule.lines) == 2 and (payment_only or bool(bill_date) or tax == 0 or confirmed)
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
            if split:
                amount = net if line["side"] == "debit" else total
            if amount is None or amount <= 0:
                result["missing"].append("规则金额依据不足，需核对税额及分录")
                amount = Decimal("0")
            detail = line.get("sub_account_name", "")
            if bill_date and not detail and line["side"] == "debit" and hasattr(rule, "pack_version"):
                for label in ("通讯费", "通信费", "邮电通讯费"):
                    options = db.scalars(select(models.SubAccount).where(
                        models.SubAccount.tenant_id == tenant_id, models.SubAccount.account_id == account.id,
                        models.SubAccount.name == label)).all()
                    if options:
                        if len(options) == 1 and options[0].is_active:
                            detail = label
                        else:
                            result["missing"].append("通信费用明细已停用或重名，请核对")
                        break
            if len(payments) == 1 and line.get("template_code", line["account_code"]) == "1002":
                receipt = payments[0]
                explicit = bank_detail(db, receipt, company, account)
                if ((field(receipt, "bank_account_type") and not explicit)
                        or (detail and explicit and detail != explicit)):
                    result["missing"].append("回单账户与银行存款明细未唯一匹配，请核对")
                detail = detail or explicit
                if not detail:
                    warnings.append("未匹配银行明细，请补本方开户行全称或核对同账号回单")
            elif (bank and bank.signal == "银行手续费" and hasattr(rule, "pack_version")
                  and line["side"] == "debit" and line.get("template_code", line["account_code"]) == "6603"
                  and detail in {"", "银行手续费", "手续费"}):
                previous = posted_fee_detail(db, invoice, account)
                if previous and previous != detail:
                    detail = previous
                    warnings.append("手续费明细沿用本账套业务日期之前至少三张一致的已过账凭证")
            elif (bank and bank.signal == "银行利息" and not detail and hasattr(rule, "pack_version")
                  and line.get("template_code", line["account_code"]) == "6603"):
                # 旧小企业模板没有指定明细，仅在已启用的账套明细中精确匹配。
                options = db.scalars(select(models.SubAccount).where(
                    models.SubAccount.tenant_id == tenant_id, models.SubAccount.account_id == account.id,
                    models.SubAccount.name == "利息收入")).all()
                if len(options) == 1 and options[0].is_active:
                    detail = options[0].name
                elif options:
                    result["missing"].append("利息收入明细已停用或重名，请核对")
            # 往来单位已由票面主体与本账套档案唯一核对，可复用同名的既有往来明细。
            # 不新建、不取第一条，也不以历史分录反推本次用途。
            details = db.scalars(select(models.SubAccount).where(
                models.SubAccount.tenant_id == tenant_id, models.SubAccount.account_id == account.id)).all()
            if not detail and hasattr(rule, "pack_version") and len(evidence.signals) == 1:
                from .seed_financial_rules import _COMMON_SUBACCOUNTS
                signal = evidence.signals[0]
                standard = line.get("template_code", line["account_code"])
                names = (("通讯费", "通信费", "邮电通讯费") if signal == "通讯服务" and standard == "6602"
                         else ((_COMMON_SUBACCOUNTS[signal],) if signal in _COMMON_SUBACCOUNTS
                               and standard in {"6601", "6602", "6603"} and line["side"] == "debit" else ()))
                for name in names:
                    choices = [row for row in details if row.name == name]
                    if choices:
                        if len(choices) == 1 and choices[0].is_active:
                            detail = choices[0].name
                        break
            if not detail and result["customer_id"] and line.get("template_code", line["account_code"]) in {
                    "1122", "1123", "1221", "2202", "2203", "2241"}:
                from .intake_perspective import norm
                choices = [row for row in details if norm(row.name) == norm(result["customer_name"])]
                if len(choices) == 1 and choices[0].is_active:
                    detail = choices[0].name
                    warnings.append("往来明细已按本次唯一匹配的往来单位与现有明细关联")
            deferred_bank = allocated and line.get("template_code", line["account_code"]) == "1002"
            if details and not detail and not deferred_bank:
                result["missing"].append(f"{account.code} {account.name}明细未唯一匹配，请核对现有明细；银行请补本方开户行或账户对应关系")
            elif detail and details:
                choices = [row for row in details if row.name == detail]
                if len(choices) != 1 or not choices[0].is_active:
                    result["missing"].append(f"{account.code} {account.name}明细已停用、重名或未配置，请核对")
            entries.append({"summary": result["note"], "account_id": account.id,
                            "sub_account": detail,
                            "debit": str(amount if line["side"] == "debit" else 0),
                            "credit": str(amount if line["side"] == "credit" else 0)})
        else:
            if split:
                entries.insert(1, dict(summary=result["note"], account_id=vat.id,
                    sub_account="应交增值税（进项税额）", debit=str(tax), credit="0"))
            debits = sum(Decimal(row["debit"]) for row in entries)
            if total is not None and debits != total:
                result["missing"].append("分录合计与原件金额不符，需核对分摊或重复取数")
            balanced = debits == sum(Decimal(row["credit"]) for row in entries)
            if not balanced:
                result["missing"].append("分录借贷未平衡")
            if (balanced and total == debits and all(Decimal(row["debit"]) + Decimal(row["credit"]) > 0
                                                     for row in entries) and not critical_warnings and len(dates) <= 1):
                result["entries"] = entries
    result["warnings"] = list(dict.fromkeys(warnings))
    result["missing"] = list(dict.fromkeys(result["missing"]))
    result["ready_to_save"] = bool(result["entries"] and not result["missing"]
                                   and not critical_warnings)
    return result

def _multiple(db, invoices, payments, result, tax_choices, confirmed_date):
    """同一购销双方的多票，按每票实额分行，不按比例猜测部分付款。"""
    missing = result["missing"]
    tenant = get_current_tenant() or 1
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    buyers = {field(d, "buyer_tax_id").upper() for d in invoices}
    sellers = {(field(d, "seller_tax_id").upper(), field(d, "seller_name")) for d in invoices}
    numbers = {field(d, "invoice_no") for d in invoices}
    if (not company or not company.tax_number or buyers != {company.tax_number.strip().upper()}
            or len(sellers) != 1 or not all(next(iter(sellers))) or next(iter(sellers))[0] in buyers
            or "" in numbers or len(numbers) != len(invoices) or any(is_red(d) for d in invoices)):
        missing.append("合并须为本企业购方、同一销方且票号齐全无重复的蓝字发票")
        return result
    if len(payments) > 1 or len(invoices) + len(payments) != len(result["document_ids"]):
        missing.append("多票请单独选择发票或配一张全额回单，其余材料另行补件")
        return result
    amounts = [_money(d, "total_amount") for d in invoices]
    if not all(amounts):
        missing.append("多票金额不齐，请先核对各票金额")
        return result
    when = confirmed_date
    if payments:
        receipt = payments[0]
        if (not company.name.strip() or field(receipt, "payer_name") != company.name.strip()
                or field(receipt, "payee_name") != next(iter(sellers))[1]
                or _money(receipt, "transaction_amount") != sum(amounts)
                or not business_date(receipt)):
            missing.append("回单主体、日期或金额与多票合计不匹配")
            return result
        if result["business_context"] not in {"已经付款", "材料已验收且已付款", "商品已验收且已付款"}:
            missing.append("请核实同一笔付款覆盖全部发票并选择已付款场景")
            return result
        if when and when != business_date(receipt):
            missing.append("确认日期与付款日期不同，请区分业务确认和结算")
        when = business_date(receipt)
    elif result["business_context"] not in {"尚未付款", "材料已验收尚未付款", "商品已验收尚未付款",
                                          "费用报销", "管理差旅报销", "公务用车报销", "业务招待报销"}:
        missing.append("请选择已核实的未付或报销场景，付款业务须配银行回单")
        return result
    if not when:
        missing.append("请核实并选择本组共同业务日期")
    if any(not field(d, "issued_on") for d in invoices):
        missing.append("部分开票日期缺失，无法核对期间")
    parts = []
    for doc in invoices:
        part = dict(result, document_ids=[doc.id], entries=[], warnings=[], missing=[])
        parts.append(_single(db, [doc], [doc], [], part, [], False, tax_choices, when, allocated=True))
    result["allocations"] = []
    ready = not result["warnings"]
    bank_account = db.scalar(select(models.Account).where(models.Account.tenant_id == tenant,
                                                         models.Account.code == "1002"))
    bank_id = bank_account.id if bank_account else None
    detail = bank_detail(db, payments[0], company, bank_account) if payments and bank_account else ""
    for doc, part in zip(invoices, parts):
        prefix = f"发票 #{doc.id} "
        missing.extend(prefix + reason for reason in part["missing"])
        result["warnings"].extend(part["warnings"])
        result["allocations"].extend(part.get("allocations", []))
        bank_rows = [line for line in part["entries"] if line["account_id"] == bank_id]
        if (payments and (len(bank_rows) != 1 or Decimal(bank_rows[0]["credit"]) != _money(doc, "total_amount"))
                or not payments and bank_rows):
            missing.append(prefix + "银行分录与回单不符")
        if payments and detail:
            for bank_row in bank_rows:
                if bank_row["sub_account"] and bank_row["sub_account"] != detail:
                    missing.append(prefix + "回单开户行与银行存款明细不符")
                else:
                    bank_row["sub_account"] = detail
        if payments and bank_rows and db.scalar(select(models.SubAccount.id).where(
                models.SubAccount.tenant_id == tenant, models.SubAccount.account_id == bank_id).limit(1)):
            if any(not row["sub_account"] for row in bank_rows):
                missing.append(prefix + "银行存款明细未唯一匹配，请补本方开户行或账户对应关系")
        for row in part["entries"]:
            row["summary"] = prefix + row["summary"][-(200-len(prefix)):]
            result["entries"].append(row)
    if not all(p["entries"] for p in parts):
        result["entries"] = []
    result["warnings"] = list(dict.fromkeys(result["warnings"]))
    result["note"] = f"{len(invoices)} 张发票 · {next(iter(sellers))[1]}"[:200]
    result["customer_id"] = parts[0]["customer_id"]
    result["customer_name"] = parts[0]["customer_name"]
    result["voucher_date"] = when.isoformat() if when else None
    result["ready_to_save"] = bool(ready and not missing and all(p["ready_to_save"] for p in parts))
    return result
