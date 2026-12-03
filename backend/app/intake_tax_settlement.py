"""单税种整笔缴款核销：缴款编号连接原件，凭证分录证明原期计提。"""
from calendar import monthrange
from collections import defaultdict
from datetime import date
import re

from sqlalchemy import or_, select

from . import models
from .intake_bank import bank_detail
from .intake_grouping import business_date, field, is_red
from .intake_models import IntakeDocument
from .intake_support_proposal import _amount, support_proposal
from .tenant import get_current_tenant

_SERIAL = r"[A-Za-z0-9][A-Za-z0-9/-]{7,39}"
_CONTEXT = "单税种已计提并缴清"


def tax_fields(fields, text, source):
    from .intake_service import _append_candidate
    label = fields.get("attachment_type", {}).get("value")
    if label not in {"税收缴款凭证", "银行回单"}:
        return
    patterns = {
        "tax_payment_no": r"(?:电子缴款书(?:号码|编号|号)|缴款书(?:号码|编号|号)|缴款序号|税票号码)"
                          r"[ \t]*[:：][ \t]*(" + _SERIAL + r")(?![A-Za-z0-9/-])",
        "tax_period": r"(?:税款所属期(?:间)?|税款所属时期|税收所属期)[ \t]*[:：][ \t]*"
                      r"(20\d\d-\d\d(?:-\d\d至20\d\d-\d\d-\d\d)?)(?![\d./至年月~-])",
        "taxpayer_name": r"纳税人名称[ \t]*[:：][ \t]*([^\n\r]{2,100})",
    }
    if label == "银行回单":
        patterns["taxpayer_id"] = r"纳税人识别号[ \t]*[:：][ \t]*([A-Z0-9]{15,20})(?![A-Z0-9])"
        patterns["tax_type"] = r"税种[ \t]*[:：][ \t]*([^\n\r]{2,40})"
    for key, regex in patterns.items():
        for m in re.finditer(regex, text):
            _append_candidate(fields, key, m[1].strip(), source, m[0])
    from .intake_tax_mixed import mixed_tax_fields
    if mixed_tax_fields(fields, text, source):
        return
    if (label == "银行回单" and fields.get("tax_payment_no")
            and re.search(r"(?m)^(?:交易摘要|摘要|用途)[：:]\s*(?:税款及滞纳金|税款及税收滞纳金|税收滞纳金)\s*$", text)
            and not re.search(r"罚款|部分缴|分期缴|冲正|退款|退税|缴款失败|未缴清|作废|撤销|退库|减免", text)):
        _append_candidate(fields, "tax_includes_late_fee", "含税收滞纳金", source, "含税收滞纳金")
        return
    if re.search(r"滞纳金|罚款|分期缴|部分缴|退税|冲正|缴款失败|未缴清", text):
        _append_candidate(fields, "tax_review", "需拆分或核对缴款状态", source, "需拆分或核对缴款状态")


def tax_groups(db, pool):
    tenant = get_current_tenant() or 1
    by_no = defaultdict(list)
    for doc in pool:
        number = field(doc, "tax_payment_no")
        if doc.tenant_id == tenant and doc.document_type in {"tax_payment", "payment"} and number:
            by_no[number].append(doc)
    return list(by_no.values())


def _period(raw):
    try:
        if re.fullmatch(r"20\d\d-\d\d", raw):
            first = date.fromisoformat(raw+"-01")
            return first, first.replace(day=monthrange(first.year, first.month)[1])
        start, end = map(date.fromisoformat, raw.split("至"))
        if (start.day == 1 and start.year == end.year and end.day == monthrange(end.year, end.month)[1]
                and (start.month == end.month or (start.month in (1, 4, 7, 10) and end.month == start.month+2)
                     or (start.month == 1 and end.month == 12))):
            return start, end
    except ValueError:
        pass
    return None


def tax_issue(docs):
    if any(field(doc, "tax_review") for doc in docs):
        return "部分缴款、多税种、滞纳金或退款须分项核对，不能整笔核销"
    kinds = [d.document_type for d in docs]
    if "payment" not in kinds:
        return "请补传注明同一缴款序号的银行扣税回单"
    if "tax_payment" not in kinds:
        return "请补传注明同一缴款序号的缴款书，并核对原计提凭证"
    if sorted(kinds) != ["payment", "tax_payment"]:
        return "同一缴款序号有多份原件，请排查重复、分次付款及合并缴税"
    return "请核对缴款序号、所属期和税种、纳税人及收款国库、银行回单与已过账原计提"


def _origin(db, tenant, account_id, detail, dates, day, total, tax_type):
    entry, voucher = models.VoucherEntry, models.Voucher
    query = (select(entry, voucher).join(voucher, voucher.id == entry.voucher_id).where(
        voucher.tenant_id == tenant, entry.tenant_id == tenant, entry.account_id == account_id,
        or_(entry.sub_account == detail.name, entry.sub_account_id == detail.id)))
    # 按所属期内完整计提分录定位，不从明细余额倒推初始凭证。
    credits = db.execute(query.where(voucher.voucher_date.between(*dates), entry.credit != 0)).all()
    if len(credits) != 1:
        return None, "所属期未找到唯一同税种计提贷方分录，请核对原凭证，不能凭余额核销"
    line, origin = credits[0]
    summary = origin.note + " " + line.summary
    if (origin.status != "posted" or line.credit != total or line.debit != 0
            or line.sub_account_id not in (None, detail.id) or line.sub_account != detail.name
            or origin.total_credit != total or origin.total_debit != total
            or any(e.tenant_id != tenant or e.credit < 0 or e.debit < 0 for e in origin.entries)
            or sum(e.credit for e in origin.entries) != total or sum(e.debit for e in origin.entries) != total
            or origin.voucher_date > day or tax_type not in summary
            or not re.search(r"计提|代扣", summary) or re.search(r"冲回|冲销|调整|补提|暂估|红冲|未计提", summary)):
        return None, "原计提未过账、非整笔或摘要不符，请核对计提金额及税种，部分缴款另行处理"
    if db.scalar(query.with_only_columns(entry.id).where(
            voucher.voucher_date >= origin.voucher_date, entry.debit != 0).limit(1)):
        return None, "计提后已有同明细借方记录，请排查已缴、部分缴纳或冲回"
    link = models.VoucherLink
    if db.scalar(select(link.id).where(link.tenant_id == tenant, link.relation_type.in_(("write_off", "reversal")),
                 or_(link.source_id == origin.id, link.target_id == origin.id)).limit(1)):
        return None, "原计提已有核销或冲销关联，请核对原凭证"
    return (line, origin), None


def tax_proposal(db, docs):
    if any(field(d, "tax_items") or field(d, "tax_includes_late_fee") for d in docs):
        from .intake_tax_mixed import mixed_tax_proposal
        return mixed_tax_proposal(db, docs)
    if sorted(d.document_type for d in docs) != ["payment", "tax_payment"]:
        return None
    tenant = get_current_tenant() or 1
    tax, receipt = sorted(docs, key=lambda d: d.document_type, reverse=True)
    row = dict(document_ids=[d.id for d in docs], business_context=_CONTEXT, invoice_date=None,
               voucher_date=None, customer_id=None, customer_name=None, entries=[], warnings=[],
               missing=[], matched_rule=None, note="", ready_to_save=False)

    def stop(reason):
        row["ready_to_save"] = False
        row["missing"].append(reason)
        return row

    if any(d.tenant_id != tenant or d.voucher_id or d.expense_claim_id or d.status != "needs_review"
           or d.warnings or is_red(d) or field(d, "tax_review") or field(d, "claim_no")
           or field(d, "currency") not in ("", "人民币", "人民币元", "CNY", "RMB")
           or any(isinstance(v, dict) and v.get("conflicts") for v in d.extracted_fields.values()) for d in docs):
        return stop(tax_issue(docs))
    number = field(tax, "tax_payment_no")
    if (not re.fullmatch(_SERIAL, number) or not re.search(r"[1-9]", number)
            or number != field(receipt, "tax_payment_no")):
        return stop("缴款书和扣税回单须有相同的完整缴款序号")
    day = business_date(tax)
    dates = _period(field(tax, "tax_period"))
    item = field(tax, "tax_type")
    if (not day or not dates or dates[1] > day or not item
            or field(receipt, "tax_type") not in ("", item)
            or (field(receipt, "tax_period") and _period(field(receipt, "tax_period")) != dates)):
        return stop("请核对完整税款所属期、缴款日期和税种，暂不合并多税种")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    if (not company or not company.tax_number or field(tax, "taxpayer_id") != company.tax_number.strip()
            or field(tax, "taxpayer_name") not in ("", company.name.strip())
            or field(receipt, "payer_tax_id") not in ("", company.tax_number.strip())
            or field(receipt, "taxpayer_id") not in ("", company.tax_number.strip())
            or field(receipt, "taxpayer_name") not in ("", company.name.strip())
            or not re.search("国库|税务局|税务所", field(tax, "payee_name"))):
        return stop("请核对本企业纳税人识别号、名称及收款国库")
    serial = field(receipt, "transaction_no")
    if (not re.fullmatch(r"[A-Za-z0-9/_-]{4,100}", serial) or not re.search("[1-9]", serial)
            or not field(receipt, "transaction_on") or field(receipt, "bank_kind")
            or field(receipt, "transaction_status") not in ("成功", "交易成功", "已完成", "已入账", "已扣款", "SUCCESS")):
        return stop("请补带银行流水及明确成功状态的扣税回单")
    total = _amount(tax, "total_amount")
    if not total or (field(tax, "tax_paid") and _amount(tax, "tax_paid") != total):
        return stop("实缴金额与整单合计不一致，请核对分期及滞纳金")
    for peer in db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id == tenant,
                             IntakeDocument.id.not_in(row["document_ids"]))):
        if (peer.document_type == "tax_payment" and field(peer, "taxpayer_id") == field(tax, "taxpayer_id")
                and field(peer, "tax_type") == item and _period(field(peer, "tax_period")) == dates):
            return stop("同一税种及所属期已有其他缴款原件，请核对分次缴款与原计提")
        if (field(peer, "tax_payment_no") == number or field(peer, "transaction_no") == serial
                or (field(receipt, "receipt_no") and field(peer, "receipt_no") == field(receipt, "receipt_no"))):
            return stop("缴款序号或流水已有其他原件，请核对原凭证和重复上传")
    from .intake_claim_group import _attachment_issue
    if issue := _attachment_issue(db, tenant, docs):
        return stop(issue)
    support_proposal(db, docs, row)
    if not row["ready_to_save"]:
        return row
    lines = row["entries"]
    if len(lines) != 2 or len([e for e in lines if e["debit"] != "0"]) != 1:
        return stop("税款核销仅支持一借一贷的整笔规则")
    debit, credit = sorted(lines, key=lambda e: e["debit"] == "0")
    debit_account = db.get(models.Account, debit["account_id"])
    bank = db.get(models.Account, credit["account_id"])
    if (debit_account.tenant_id != tenant or debit_account.name != "应交税费" or not debit_account.is_active
            or bank.tenant_id != tenant or bank.name != "银行存款" or not bank.is_active):
        return stop("请核对已启用的应交税费与银行存款科目")
    details = db.scalars(select(models.SubAccount).where(models.SubAccount.tenant_id == tenant,
        models.SubAccount.account_id == debit_account.id, models.SubAccount.name == "应交" + item)).all()
    if len(details) != 1 or not details[0].is_active:
        return stop("税种明细不存在、停用或重名，需核对")
    resolved, issue = _origin(db, tenant, debit_account.id, details[0], dates, day, total, item)
    if issue:
        return stop(issue)
    source, origin = resolved
    credit["sub_account"] = bank_detail(db, receipt, company, bank)
    if not credit["sub_account"]:
        return stop("扣税回单缺少可唯一匹配的本方银行明细，请核对付款开户行和账号")
    row.update(origin_voucher_id=origin.id, source_entry_id=source.id,
               note=f"缴纳{field(tax, 'tax_period')}{item} · 核销{origin.voucher_no} · 缴款序号{number}")
    for line in lines:
        line["summary"] = row["note"]
    return row
