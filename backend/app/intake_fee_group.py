"""银行收费汇总票只按完整回单组核对，不搜索金额子集，不自动拆分跨期费用。"""
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
import re

from sqlalchemy import or_, select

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


def _external_split(doc):
    # 税务总局公告 2018 年第 28 号第十八条涉及企业所得税税前扣除凭证，
    # 共同接受劳务的分割单不能作为本企业银行扣费发票自动确认进项。
    return any(re.search(r"分割单|共同接受|费用分摊单", _compact(field(doc, key)))
               for key in ("invoice_type", "attachment_type", "description", "item_summary"))


def fee_issues(docs):
    invoices, fees = [d for d in docs if _bill(d)], [d for d in docs if _fee(d)]
    if any(_external_split(d) for d in docs):
        return ["共同接受劳务的分割单请另核企业所得税扣除凭证及分摊依据，不能据此自动抵扣进项税"]
    if not invoices:
        return []
    if not fees:
        return ["金融服务发票缺对应的银行扣费回单，请补传或核对已有扣费凭证"]
    if len(invoices) != 1 or len(fees) + 1 != len(docs) or len(fees) > 99:
        return ["多张金融服务发票或存在其他附件，请按银行、账期和流水核对各自覆盖范围，勿重复入账"]
    invoice = invoices[0]
    issues = []
    issued = _issued(invoice)
    periods = set()
    for fee in fees:
        day = business_date(fee)
        if not day or not issued:
            issues.append("请补齐银行扣费日期和开票日期")
        elif (day.year, day.month) != (issued.year, issued.month):
            issues.append("银行扣费和发票跨月，请查原期凭证，已记费用时只补发票")
        elif issued < day:
            issues.append("开票早于扣费，请核对是否已计提或另有对应流水")
        if day:
            periods.add(day.isoformat()[:7])
            if any(field(d, "service_period") and field(d, "service_period") != day.isoformat()[:7]
                   for d in (fee, invoice)):
                issues.append("发票或回单服务期与扣费期间不一致，请核对跨期费用归属")
        if field(invoice, "transaction_no") and _compact(field(invoice, "transaction_no")) != _compact(field(fee, "transaction_no")):
            issues.append("金融服务发票标注的交易流水与回单不一致")
    gross, net, tax = (_amount(invoice, k) for k in ("total_amount", "net_amount", "tax_amount"))
    amounts = [_amount(fee, "transaction_amount") for fee in fees]
    if len(fees) > 1:
        accounts = {_compact(field(fee, "payer_account")) for fee in fees}
        if len(accounts) != 1 or not re.fullmatch(r"[0-9]{8,32}", next(iter(accounts))):
            issues.append("多笔扣费须核实同一本方完整银行账号，请按账号拆分或补传回单")
        if len(periods) > 1:
            issues.append("多笔扣费跨期共用发票，请按各期已计提和实际扣款逐笔核销")
        for name, label in (("transaction_no", "流水号"), ("receipt_no", "回单编号")):
            keys = {_compact(field(fee, name)) for fee in fees}
            if "" in keys or len(keys) != len(fees):
                issues.append(f"共用发票的{label}缺失或重复，请核对原件")
    if not gross or not all(amounts):
        issues.append("请核对发票总额及每笔扣费金额，须为正数、最多两位小数且在账簿金额范围内")
    else:
        covered = sum(amounts)
        if covered != gross:
            diff = gross - covered
            action = (f"还差 {diff:.2f} 元，请补传缺失扣费回单或核对原期凭证" if diff > 0 else
                      f"超出 {-diff:.2f} 元，请检查重复扣费或其他发票，不自动挑选金额子集")
            issues.append(f"共用发票 {gross:.2f} 元，{len(fees)} 笔回单合计 {covered:.2f} 元，{action}")
    if net is None or tax is None or net <= 0 or net + tax != gross:
        issues.append("金融服务发票的未税金额与税额需齐全且合计等于价税合计")
    if field(invoice, "invoice_type") not in {"普通发票", "增值税普通发票"}:
        issues.append("金融服务发票票种待核实，专票应另行确认抵扣口径")
    return list(dict.fromkeys(issues))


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
    fees, by_month, by_account = defaultdict(list), defaultdict(list), defaultdict(set)
    for doc in pool:
        if not _fee(doc) or doc.tenant_id != tenant or doc.voucher_id or doc.expense_claim_id:
            continue
        when = business_date(doc)
        month = when.strftime("%Y-%m") if when else ""
        by_account[month, _compact(field(doc, "payer_account"))].add(doc.id)
        if when and _eligible(doc, tenant):
            fees[(month, _amount(doc, "transaction_amount"))].append(doc)
            by_month[month].append(doc)
    counts, pairs, details = Counter(), [], {}
    for invoice in invoices:
        when = _issued(invoice)
        if not when:
            continue
        month = when.strftime("%Y-%m")
        candidates = fees.get((month, _amount(invoice, "total_amount")), ())
        if len(candidates) > 100:
            continue
        for fee in candidates:
            number = _compact(field(fee, "payer_account"))
            # 同账号还有其他扣费时，单笔碰巧同额不足以否定这是多笔共用的汇总票。
            if (not field(invoice, "transaction_no") and number
                    and (len(by_account[month, number]) > 1 or by_account["", number])):
                continue
            if fee_issues([invoice, fee]):
                continue
            if fee.id not in details:
                details[fee.id] = bank_detail(db, fee, company, bank)
            if _matches(invoice, fee, company, details[fee.id]):
                pairs.append([invoice, fee])
                counts.update((invoice.id, fee.id))
        # 汇总票须覆盖当月同一银行的全部适用扣费，不通过拆分账号、枚举子集凑数。
        monthly = by_month.get(month, ())
        if counts[invoice.id] or not 2 <= len(monthly) <= 99 or field(invoice, "transaction_no"):
            continue
        matched = []
        for fee in monthly:
            if fee.id not in details:
                details[fee.id] = bank_detail(db, fee, company, bank)
            if _matches(invoice, fee, company, details[fee.id]):
                matched.append(fee)
        if len(matched) < 2 or fee_issues([invoice, *matched]):
            continue
        account = _compact(field(matched[0], "payer_account"))
        # 同账号下还存在缺日期或识别冲突的扣费，不能跳过它们拼出恰好相等的金额。
        if by_account["", account] or by_account[month, account] != {doc.id for doc in matched}:
            continue
        group = [invoice, *sorted(matched, key=lambda d: (business_date(d), d.id))]
        pairs.append(group)
        counts.update(d.id for d in group)
    return [pair for pair in pairs if all(counts[doc.id] == 1 for doc in pair)]


def _prior_fee(db, invoice, receipts, account_id):
    """按同账套费用科目查原计提及已入账扣款，不用其他往来科目上的同额交易判重。"""
    tenant = get_current_tenant()
    first = business_date(receipts[0]).replace(day=1)
    previous = (first - timedelta(days=1)).replace(day=1)
    next_month = (first + timedelta(days=32)).replace(day=1)
    gross = _amount(invoice, "total_amount")
    rows = {(business_date(doc), _amount(doc, "transaction_amount")) for doc in receipts}
    amounts = {value for _, value in rows} | {gross}
    numbers = {_compact(field(doc, "transaction_no")) for doc in receipts}
    numbers.add(_compact(field(invoice, "invoice_no")))
    v, line = models.Voucher, models.VoucherEntry
    stmt = (select(v.voucher_date, v.note, line.summary, line.debit, v.total_debit, line.sub_account)
            .join(line, v.id == line.voucher_id)
            .where(v.tenant_id == tenant, line.tenant_id == tenant,
                   v.status.in_(("draft", "posted")), line.account_id == account_id,
                   v.voucher_date >= previous, v.voucher_date < next_month,
                   or_(line.debit.in_(amounts), v.total_debit.in_(amounts))))
    for day, note, summary, debit, total, detail in db.execute(stmt):
        text = _compact(f"{note} {summary} {detail}")
        if any(n and n in text for n in numbers):
            return True
        if not re.search("手续费|银行收费|银行服务费|银行扣费", text):
            continue
        if (day, debit) in rows or (day >= first and gross in (debit, total)):
            return True
        if re.search("预提|计提|暂估|待摊", text):
            return True
    return False


def fee_proposal(db, docs, *, gross_confirmed=False):
    from .intake_draft_proposal import draft_proposal

    if not 2 <= len(docs) <= 100 or not (pairs := fee_groups(db, docs)):
        return None
    if len(pairs) != 1 or len(pairs[0]) != len(docs) or len({d.id for d in docs}) != len(docs):
        return None
    invoice, *receipts = pairs[0]
    parts = [draft_proposal(db, [receipt.id], allow_model=False) for receipt in receipts]
    if any(not part["ready_to_save"] or part.get("auto_basis") != "bank_receipt"
           or len(part["entries"]) != 2 for part in parts):
        return None
    proposal = parts[0]
    if len(receipts) > 1:
        # 同一总账凭证保留每笔借贷对及原件索引，不能将汇总票金额再次计入。
        lines, warnings, coverage = [], [], []
        for doc, part in zip(receipts, parts):
            value = _amount(doc, "transaction_amount")
            if any(sum(Decimal(row[key]) for row in part["entries"]) != value for key in ("debit", "credit")):
                return None
            warnings.extend(part["warnings"])
            lines.extend(dict(row, summary=f'{part["voucher_date"]} 回单 #{doc.id} {part["note"]}'[:200])
                         for row in part["entries"])
            coverage.append(dict(document_id=doc.id, transaction_on=part["voucher_date"],
                                 amount=str(value), first_line=len(lines) - 1))
        proposal.update(entries=lines, voucher_date=parts[-1]["voucher_date"], fee_coverage=coverage,
                        warnings=list(dict.fromkeys(warnings)), note=f"银行扣费汇总 · {len(receipts)} 笔")
        proposal["warnings"].append("按本组最后扣费日生成草稿，每笔回单独立列示，汇总发票不重复计费")
    fee_account = next((row["account_id"] for row in proposal["entries"] if Decimal(row["debit"]) > 0), None)
    if fee_account and _prior_fee(db, invoice, receipts, fee_account):
        proposal["missing"].append("发现相近的扣费凭证或原期计提，请核实原分录，已列支的仅补附件或核销")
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
                    ready_to_save=not needs_choice and not proposal["missing"], can_deduct=False)
    proposal["allocations"] = [dict(document_id=invoice.id, invoice_no=field(invoice, "invoice_no"),
        issued_on=proposal["invoice_date"], service_period=field(invoice, "service_period"),
        gross=field(invoice, "total_amount"), tax=field(invoice, "tax_amount"),
        can_gross=needs_choice, can_deduct=False)]
    if needs_choice:
        proposal["missing"].append("已核对金融服务发票和银行扣费，请确认含税计入费用且不抵扣后再保存")
    note = "待确认税务口径" if needs_choice else "含税计入，不抵扣"
    proposal["note"] = f'{proposal["note"]}（回单与发票合记一笔，{note}）'
    if len(receipts) == 1:
        for line in proposal["entries"]:
            line["summary"] = proposal["note"]
    return proposal


def pending_fee_groups(db, pool, selected):
    """仅拦截待补证据，不将弱关联交给保存逻辑。输入为已排除强关联组的原件。"""
    tenant = get_current_tenant()
    if not tenant or not selected:
        return []
    invoices, fees = [], []
    for doc in pool:
        if doc.tenant_id != tenant or doc.voucher_id or doc.expense_claim_id or doc.status == "assigned":
            continue
        if _bill(doc) and _issued(doc):
            invoices.append(doc)
        if _fee(doc) and business_date(doc):
            fees.append(doc)
    if not invoices or not fees:
        return []
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    bank = db.scalar(select(models.Account).where(models.Account.tenant_id == tenant, models.Account.code == "1002"))
    # 按月份编索引，跨期只看明示流水或对应服务期间，另保留近月唯一同额的补票提醒。
    months, serials = defaultdict(list), defaultdict(list)
    for fee in fees:
        months[business_date(fee).isoformat()[:7]].append(fee)
        serials[_compact(field(fee, "transaction_no"))].append(fee)
    related, near, details = defaultdict(set), [], {}
    docs = {d.id: d for d in invoices + fees}
    for invoice in invoices:
        issued = _issued(invoice)
        serial = _compact(field(invoice, "transaction_no"))
        period = field(invoice, "service_period")
        first = issued.replace(day=1)
        previous = (first - timedelta(days=1)).isoformat()[:7]
        month = issued.isoformat()[:7]
        candidates = (serials[serial] if serial else
                      [d for key in {month, period, previous} for d in months.get(key, ())])
        if invoice.id not in selected and not any(fee.id in selected for fee in candidates):
            continue
        for fee in candidates:
            day = business_date(fee)
            if fee.id not in details:
                details[fee.id] = bank_detail(db, fee, company, bank)
            if not _matches(invoice, fee, company, details[fee.id]):
                continue
            fee_month = day.isoformat()[:7]
            if not serial and fee_month not in (month, period):
                gross = _amount(invoice, "total_amount")
                if (gross and gross == _amount(fee, "transaction_amount") and 0 < (issued - day).days <= 31):
                    near.append((invoice.id, fee.id))
                continue
            related[invoice.id].add(fee.id)
            related[fee.id].add(invoice.id)
    counts = Counter(i for pair in near for i in pair)
    for inv_id, fee_id in near:
        if counts[inv_id] == counts[fee_id] == 1 and not related[inv_id] and not related[fee_id]:
            related[inv_id].add(fee_id)
            related[fee_id].add(inv_id)
    groups, seen = [], set()
    for key in sorted(selected):
        if key in seen or not related.get(key):
            continue
        pending, members = [key], set()
        while pending:
            current = pending.pop()
            if current in members:
                continue
            members.add(current)
            pending.extend(related[current] - members)
        seen.update(members)
        groups.append([docs[i] for i in sorted(members)])
    return groups
