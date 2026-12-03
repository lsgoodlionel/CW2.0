"""委托代领的候选提取、人工确认快照及与单次报销付款的交叉核对。"""
from datetime import date
from decimal import Decimal
import hashlib
import json
import re

from sqlalchemy import select

from . import models
from .intake_grouping import amount, business_date, field

TYPE = "claim_authorization"
MARKER = "_authorization_review"
TITLE = "委托代领授权书"
SCOPE = "代领报销款"


def extract_authorization(fields, text, source):
    """只识别明确写出的指定事项，任何 OCR 结果都不能写入核验状态。"""
    from .intake_service import _append_candidate, _date, _money

    if not re.search(r"委托代领授权书|报销款代领委托书|代领报销款授权书|授权委托书|代领委托书",
                     "".join(text[:100].split())):
        return
    compact = "".join(text.split())
    if "报销" not in compact or not re.search("代领|代收", compact):
        return
    _append_candidate(fields, "attachment_type", TITLE, source, TITLE)
    day = r"20\d{2}[-年./]\d{1,2}[-月./]\d{1,2}日?"
    for line in text.splitlines():
        row = "".join(line.split())
        for key, label, pattern in (
            ("principal_name", r"(?:委托人|授权人|被代理人)(?:姓名|名称)?", r"[^，。；:：]{2,80}"),
            ("agent_name", r"(?:代理人|受托人|代领人)(?:姓名|名称)?", r"[^，。；:：]{2,80}"),
            ("claim_no", r"(?:对应)?报销单(?:编号|号)", r"[A-Za-z0-9_-]{4,40}"),
            ("agent_account", r"(?:代理人|受托人|代领人)?(?:收款账号|收款账户|银行账号|收款银行卡号)", r"[0-9]{8,32}"),
            ("authorization_company", r"(?:付款单位|付款企业|报销单位)(?:名称)?", r"[^，。；:：]{2,100}"),
            ("authorization_tax_id", r"(?:付款单位税号|付款企业税号|付款单位统一社会信用代码)", r"[0-9A-Za-z]{15,20}"),
            ("total_amount", r"(?:授权|代领|报销)金额", r"(?:人民币)?[¥￥]?\d+(?:,\d{3})*(?:\.\d{1,2})?元?"),
            ("authority", r"(?:授权事项|授权范围|代理事项|代理权限|授权权限|委托事项|权限|事项及权限)",
             r"(?:仅限|仅)?(?:代领|代收)(?:本笔|该笔|本次|上述)?(?:费用)?报销款(?:项)?[。]?"),
        ):
            hit = re.fullmatch(label + r"[:：](" + pattern + r")", row)
            if not hit:
                continue
            value = hit[1]
            if key == "total_amount":
                value = _money(value.removeprefix("人民币").rstrip("元").lstrip("¥￥"))
            if key == "authority":
                value = SCOPE
            if value:
                _append_candidate(fields, key, value, source, line)
        period = re.fullmatch(r"(?:授权期限|有效期限|有效期|委托期限|代理期限)[:：]自?(" + day +
                              r")(?:至|到|—|~|～)(" + day + r")止?", row)
        if period:
            for key, raw in zip(("valid_from", "valid_until"), period.groups()):
                if parsed := _date(raw):
                    _append_candidate(fields, key, parsed, source, line)
    if re.search(r"撤销|撤回|作废|终止授权|禁止代领|不得代收|不得代领|已失效|取消委托", compact):
        _append_candidate(fields, "authority", "授权状态待核实", source, "授权状态待核实")


def _fields(doc):
    return {k: v for k, v in doc.extracted_fields.items() if k != MARKER}


def fingerprint(doc, company):
    data = [doc.tenant_id, doc.id, doc.sha256, doc.document_type, _fields(doc),
            company.name.strip(), company.tax_number.strip().upper()]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def form_issue(doc, company):
    if not company or not company.name.strip() or not company.tax_number.strip() or doc.tenant_id != company.tenant_id:
        return "请先核对本企业名称及税号"
    if (doc.document_type != TYPE or field(doc, "attachment_type") != TITLE or doc.warnings
            or any(isinstance(x, dict) and x.get("conflicts") for x in _fields(doc).values())):
        return "委托书识别存在冲突，请复核原件后补传"
    if field(doc, "authorization_company") != company.name.strip() or (
            field(doc, "authorization_tax_id") and field(doc, "authorization_tax_id").upper()
            != company.tax_number.strip().upper()):
        return "须在委托书列明本企业为付款单位，已注明的税号也须一致"
    if not field(doc, "principal_name") or not field(doc, "agent_name") or (
            field(doc, "principal_name") == field(doc, "agent_name")):
        return "请补齐委托人和代理人姓名，双方不能相同"
    if field(doc, "authority") != SCOPE or not re.fullmatch(r"[A-Za-z0-9_-]{4,40}", field(doc, "claim_no")):
        return "缺少明确代领报销款权限或具体报销单号"
    if not re.fullmatch(r"[0-9]{8,32}", field(doc, "agent_account")):
        return "委托书须列明代理人完整收款账号，不能只凭姓名或尾号"
    if not re.fullmatch(r"\d{1,14}(?:\.\d{1,2})?", field(doc, "total_amount")) or (
            Decimal(field(doc, "total_amount")) <= 0 or amount(doc) != Decimal(field(doc, "total_amount"))):
        return "请核对委托书中的单笔授权金额"
    try:
        if date.fromisoformat(field(doc, "valid_from")) > date.fromisoformat(field(doc, "valid_until")):
            return "委托期限起止错误"
    except ValueError:
        return "请补齐委托期限的起止日期"
    return ""


def verified(doc, company):
    marker = doc.extracted_fields.get(MARKER)
    return (not form_issue(doc, company) and isinstance(marker, dict) and bool(marker.get("reviewer_id"))
            and bool(marker.get("reviewed_at")) and marker.get("state") == "verified"
            and marker.get("fingerprint") == fingerprint(doc, company))


def authorization_issue(claim, payment, letters, company=None):
    if not letters:
        return "申请人与实际收款人不一致，请补委托代领证明、收款账户及审批记录"
    if len(letters) != 1:
        return "同号委托书不唯一，请核对是否有重复或撤销授权"
    letter = letters[0]
    if (not field(claim, "claim_no") or field(claim, "claim_no") != field(letter, "claim_no")
            or field(claim, "claimant_name") != field(letter, "principal_name")):
        return "委托人与报销申请人或具体报销单号不一致"
    if field(letter, "agent_name") != field(payment, "payee_name"):
        return "代理人和银行实际收款人姓名不一致"
    if (not re.fullmatch(r"[0-9]{8,32}", field(payment, "payee_account"))
            or field(letter, "agent_account") != field(payment, "payee_account")):
        return "代理人收款账号与银行回单不一致或不完整，不能只凭姓名或尾号"
    if amount(letter) != amount(claim) or amount(letter) != amount(payment):
        return "委托书授权金额、报销金额及付款金额必须相同"
    day = business_date(payment)
    if not day or not field(letter, "valid_from") <= day.isoformat() <= field(letter, "valid_until"):
        return "银行付款日不在明确授权期限内，请核对期限"
    if company and (form_issue(letter, company) or not verified(letter, company)):
        return form_issue(letter, company) or "请由报销审批人员核对授权原件、签名或盖章并确认"
    if not company and (letter.extracted_fields.get(MARKER) or {}).get("state") != "verified":
        return "请由报销审批人员核对授权原件、签名或盖章并确认"
    return ""


def check_voucher_authority(db, voucher, docs, payload=None):
    from fastapi import HTTPException
    letters = [d for d in docs if d.document_type == TYPE]
    if not letters:
        return
    claims = [d for d in docs if d.document_type == "expense_claim"]
    pays = [d for d in docs if d.document_type == "payment"]
    if len(claims) != 1 or len(pays) != 1:
        raise HTTPException(409, "代领凭证须关联一张报销单及一张完整银行回单")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == voucher.tenant_id))
    if not company or (issue := authorization_issue(claims[0], pays[0], letters, company)):
        raise HTTPException(409, issue if company else "请先核对本企业名称及税号")
    from .financial_rules import PresetChart
    from .intake_settlement import _items
    from collections import Counter
    source = payload or voucher
    bank, _ = PresetChart(db).parent("1002")
    customer = db.scalar(select(models.Customer).where(
        models.Customer.tenant_id == voucher.tenant_id, models.Customer.id == source.customer_id))
    if (not bank or not customer or customer.name != field(pays[0], "payee_name")
            or field(pays[0], "payer_name") != company.name.strip()
            or source.voucher_date != business_date(pays[0])
            or sum(row.credit for row in source.entries) != amount(letters[0])
            or sum(row.credit for row in source.entries if row.account_id == bank.id) != amount(letters[0])):
        raise HTTPException(409, "凭证日期、付款企业、往来单位或银行付款金额与代领回单不符")
    invoices = [d for d in docs if d.document_type == "invoice"]
    if (field(claims[0], "claim_approved") != "已通过" or not invoices
            or any(field(d, "buyer_tax_id") != company.tax_number.strip() for d in invoices)
            or sum(amount(d) or 0 for d in invoices) != amount(letters[0])
            or Counter(amount(d) for d in invoices) != _items(claims[0])):
        raise HTTPException(409, "报销审批、发票购方或逐项金额与委托代领记录不符")
