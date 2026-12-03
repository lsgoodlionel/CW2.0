"""按同一缴款序号核对多行已计提税费；税收滞纳金单列且不得税前扣除。"""
from decimal import Decimal
import json
import re

from sqlalchemy import or_, select

from . import models
from .financial_rules import PresetChart, match_approved, match_system_preset
from .intake_account_rules import Evidence
from .intake_bank import bank_detail
from .intake_claim_group import _attachment_issue
from .intake_grouping import business_date, field, is_red
from .intake_models import IntakeDocument
from .intake_support_proposal import _amount
from .tenant import get_current_tenant

_KINDS = ("增值税", "消费税", "房产税", "城镇土地使用税", "车船税", "资源税", "土地增值税", "契税", "环境保护税", "印花税", "企业所得税", "个人所得税", "城市维护建设税", "教育费附加", "地方教育费附加")
_LATE = "税收滞纳金"
_NUMBER = r"[A-Za-z0-9\u4e00-\u9fff/-]{3,40}"
_PERIOD = r"20\d\d-\d\d(?:-\d\d至20\d\d-\d\d-\d\d)?"
_MONEY = r"(?:\d{1,3}(?:,\d{3})+|\d{1,16})\.\d{2}"
_SEP = r"[ \t|，,；;]+"
_LINE = re.compile(
    r"(?:\d{1,2}[.、]?[ \t]+)?(?:税种[：:]\s*)?(" + "|".join(_KINDS) + r"|(?:税收)?滞纳金)"
    + _SEP + r"(?:(?:税款)?所属期[：:]\s*)?(" + _PERIOD + r")"
    + _SEP + r"(?:(?:实缴金额|实缴税额|金额)[：:]\s*)?[¥￥]?(" + _MONEY + r")"
    + r"(?:" + _SEP + r"(?:原计提凭证号[：:]\s*)?(" + _NUMBER + r"|-))?"
)
_SECTION = re.compile(r"(?m)^[ \t]*(?:(?:税款|税费|缴款)明细[：:]?|(?:税种|征收项目)[ \t|]+(?:税款)?所属期"
                      r"[ \t|]+(?:实缴金额|实缴税额|金额)[ \t|]+原计提凭证号)[ \t]*\r?$")
_TOTAL = re.compile(r"(?m)^[ \t]*(?:实缴金额合计|实缴税额合计|金额合计|合计金额)[：:]?[ \t]*[¥￥]?[ \t]*("
                    + _MONEY + r")[ \t]*\r?$")


def mixed_tax_fields(fields, text, source):
    """只处理列义明确、边界完整的明细区；遇到一行不完整时整组转人工。"""
    from .intake_service import _append_candidate
    if fields.get("attachment_type", {}).get("value") != "税收缴款凭证":
        return False
    headers = list(_SECTION.finditer(text))
    if not headers:
        return False

    def reject():
        _append_candidate(fields, "tax_review", "混合缴款明细不完整或合计不符", source, "请逐项核对")
        return False

    totals = list(_TOTAL.finditer(text))
    if (len(totals) != 1 or len(headers) > 2 or totals[0].start() <= headers[-1].end()
            or re.search(r"罚款|分期缴|部分缴|退税|冲正|缴款失败|未缴清|作废|已撤销|减免|退库", text)
            or (len(headers) == 2 and text[headers[0].end():headers[1].start()].strip())):
        return reject()
    body = text[headers[-1].end():totals[0].start()]
    outside = text[:headers[0].start()] + text[totals[0].end():]
    if re.search(r"原计提凭证号|原挂账凭证号|滞纳金|(?:税款)?所属期\s*[:：]|税种\s*[:：]", outside):
        return reject()
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if not 2 <= len(lines) <= 50:
        return reject()
    items = []
    for line in lines:
        match = _LINE.fullmatch(line)
        if not match:
            return reject()
        kind, period, raw, origin = match.groups()
        kind = _LATE if kind.endswith("滞纳金") else kind
        if origin == "-":
            origin = ""
        if (kind == _LATE) == bool(origin) or Decimal(raw.replace(",", "")) <= 0:
            return reject()
        items.append(dict(tax_type=kind, period=period, amount=raw.replace(",", ""), origin_no=origin or ""))
    if sum(Decimal(i["amount"]) for i in items) != Decimal(totals[0][1].replace(",", "")):
        return reject()
    # 单值提取器把同一表内多行当成冲突。只有本页整表已验证，且表外没有相同字段时才用行值替代。
    for key in ("tax_type", "tax_period", "accrual_voucher_no", "tax_review"):
        if fields.get(key, {}).get("source") == source:
            fields.pop(key)
    _append_candidate(fields, "tax_items", json.dumps(items, ensure_ascii=False, separators=(",", ":")),
                      source, body.strip(), {"start": headers[-1].end(), "end": totals[0].start()})
    _append_candidate(fields, "total_amount", totals[0][1].replace(",", ""), source, totals[0][0])
    return True


def _read_items(tax):
    from .intake_tax_settlement import _period
    raw = field(tax, "tax_items")
    if not raw or len(raw) > 20000:
        return None
    try:
        items = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(items, list) or not 2 <= len(items) <= 50:
        return None
    seen = set()
    for line in items:
        if (not isinstance(line, dict) or set(line) != {"tax_type", "period", "amount", "origin_no"}
                or not all(isinstance(v, str) for v in line.values())):
            return None
        kind, period, value, ref = (line[key] for key in ("tax_type", "period", "amount", "origin_no"))
        if (kind not in (*_KINDS, _LATE) or not _period(period)
                or not re.fullmatch(r"\d{1,16}\.\d{2}", value) or Decimal(value) <= 0
                or (kind == _LATE and ref) or (kind != _LATE and not re.fullmatch(_NUMBER, ref))
                or (kind, _period(period)) in seen):
            return None
        seen.add((kind, _period(period)))
    if not all(any(k != _LATE and p == dates for k, p in seen) for _, dates in seen):
        return None
    return items


def _detail_name(kind, company):
    if kind == _LATE:
        return _LATE
    if kind == "增值税":
        return "未交增值税" if company and company.taxpayer_kind == "general" else "应交增值税" if company and company.taxpayer_kind == "small" else "增值税纳税人身份待核对"
    return "应交" + kind


def _source(db, tenant, account, detail, line, day):
    from .intake_tax_settlement import _period
    first, last = _period(line["period"])
    amount = Decimal(line["amount"])
    origins = db.scalars(select(models.Voucher).where(
        models.Voucher.tenant_id == tenant, models.Voucher.voucher_no == line["origin_no"])).all()
    if len(origins) != 1:
        return None
    origin = origins[0]
    if (origin.status != "posted" or not first <= origin.voucher_date <= last <= day
            or origin.total_debit != origin.total_credit
            or any(e.tenant_id != tenant or e.debit < 0 or e.credit < 0 for e in origin.entries)
            or sum(e.credit for e in origin.entries) != origin.total_credit
            or sum(e.debit for e in origin.entries) != origin.total_debit):
        return None
    candidates = [e for e in origin.entries if e.account_id == account.id and e.sub_account == detail.name
                  and e.sub_account_id in (None, detail.id) and not e.debit and e.credit > 0]
    if len(candidates) != 1 or candidates[0].credit != amount:
        return None
    entry = candidates[0]
    text = origin.note + " " + entry.summary
    if (line["tax_type"] not in text or not re.search("计提|代扣|结转未交增值税|转出未交增值税" if line["tax_type"] == "增值税" else "计提|代扣", text)
            or re.search("未计提|暂估|补提|冲回|调整|冲销|红冲", text)):
        return None
    link = models.VoucherLink
    if db.scalar(select(link.id).where(link.tenant_id == tenant, link.relation_type.in_(("write_off", "reversal")),
                 or_(link.source_id == origin.id, link.target_id == origin.id)).limit(1)):
        return None
    v, e = models.Voucher, models.VoucherEntry
    if db.scalar(select(e.id).join(v, v.id == e.voucher_id).where(
            e.tenant_id == tenant, v.tenant_id == tenant, v.voucher_date >= origin.voucher_date,
            e.account_id == account.id, e.debit != 0,
            or_(e.sub_account == detail.name, e.sub_account_id == detail.id)).limit(1)):
        return None
    return dict(origin_voucher_id=origin.id, source_entry_id=entry.id, amount=line["amount"], side="credit")


def mixed_tax_proposal(db, docs):
    from .intake_tax_settlement import _SERIAL, _period
    if sorted(d.document_type for d in docs) != ["payment", "tax_payment"]:
        return None
    tenant = get_current_tenant() or 1
    tax, receipt = sorted(docs, key=lambda d: d.document_type, reverse=True)
    result = dict(document_ids=[d.id for d in docs], business_context="未说明", customer_id=None,
                  customer_name=None, note="", voucher_date=None, invoice_date=None, entries=[], missing=[],
                  warnings=[], ready_to_save=False, matched_rule=None, settlement_operations=[], tax_adjustments=[])

    def stop(message):
        result["missing"].append(message)
        return result

    if any(d.tenant_id != tenant or d.voucher_id or d.expense_claim_id or d.status != "needs_review"
           or d.warnings or is_red(d) or field(d, "tax_review") or field(d, "claim_no")
           or field(d, "currency") not in ("", "人民币", "人民币元", "CNY", "RMB")
           or any(isinstance(v, dict) and v.get("conflicts") for v in d.extracted_fields.values()) for d in docs):
        return stop("混合税款原件存在冲突、已归属或需核对币种")
    items = _read_items(tax)
    number, day = field(tax, "tax_payment_no"), business_date(tax)
    if (not items or not day or not re.fullmatch(_SERIAL, number) or not re.search(r"[1-9]", number)
            or field(receipt, "tax_payment_no") != number or day != business_date(receipt)):
        return stop("请核对逐行税种、所属期、原计提凭证号、缴款序号与扣款日，补齐同笔回单")
    if field(receipt, "tax_includes_late_fee") and not any(i["tax_type"] == _LATE for i in items):
        return stop("付款摘要包含税收滞纳金，请补齐对应缴款明细")
    if (field(receipt, "tax_type") or field(receipt, "tax_period") or field(tax, "tax_paid")
            or any(_period(i["period"])[1] > day for i in items)):
        return stop("单税种或所属期与混合缴款明细不符，请核对各税所属期")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    if (not company or not company.name.strip() or not company.tax_number.strip()
            or field(tax, "taxpayer_id") != company.tax_number.strip()
            or field(tax, "taxpayer_name") not in ("", company.name.strip())
            or field(receipt, "payer_name") != company.name.strip()
            or field(receipt, "payer_tax_id") not in ("", company.tax_number.strip())
            or field(receipt, "taxpayer_id") not in ("", company.tax_number.strip())
            or field(receipt, "taxpayer_name") not in ("", company.name.strip())
            or field(receipt, "payee_name") != field(tax, "payee_name")
            or not re.search("国库|税务局|税务所", field(tax, "payee_name"))):
        return stop("扣税主体或收款国库与缴款书不一致，请核对本企业名称和税号")
    serial = field(receipt, "transaction_no")
    if (not re.fullmatch(r"[A-Za-z0-9/_-]{4,100}", serial) or not re.search(r"[1-9]", serial)
            or not field(receipt, "transaction_on") or field(receipt, "bank_kind")
            or field(receipt, "transaction_status") not in ("成功", "交易成功", "已完成", "已入账", "已扣款", "SUCCESS")):
        return stop("请核对银行扣税流水、交易结果和实际扣款日期")
    total = sum(Decimal(i["amount"]) for i in items)
    if _amount(tax, "total_amount") != total or _amount(receipt, "transaction_amount") != total:
        return stop("逐行税款与滞纳金合计、缴款书总额和银行实际扣款不一致，禁止自动分摊")
    for other in db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id == tenant,
                             IntakeDocument.id.not_in(result["document_ids"]))):
        if (field(other, "tax_payment_no") == number or field(other, "transaction_no") == serial
                or (field(receipt, "receipt_no") and field(other, "receipt_no") == field(receipt, "receipt_no"))):
            return stop("缴款序号、回单或交易流水已出现，请排查重复扣款")
    if issue := _attachment_issue(db, tenant, docs):
        return stop(issue)
    evidence = Evidence("neutral", "bank_transaction_confirmed", ("税费缴纳",), ())
    rule = match_system_preset(db, evidence, company)
    if match_approved(db, evidence) or not rule or len(rule.lines) != 2 or {
            (line["side"], line.get("template_code", line["account_code"])) for line in rule.lines
    } != {("debit", "2221"), ("credit", "1002")}:
        return stop("税费缴纳规则已调整或未启用，请核对账套口径")
    chart = PresetChart(db)
    payable, error = chart.parent("2221")
    bank, problem = chart.parent("1002")
    if error or problem:
        return stop("应交税费或银行存款科目不唯一、停用或口径不符")
    branch = bank_detail(db, receipt, company, bank)
    if not branch:
        return stop("付款银行未匹配唯一启用明细，请核对本方账号及开户行")
    entries, operations, adjustments = [], [], []
    for item in items:
        kind, period, value = item["tax_type"], item["period"], item["amount"]
        late = kind == _LATE
        parent, issue = chart.parent("6711") if late else (payable, "")
        if issue:
            return stop("请核对营业外支出科目")
        detail = _detail_name(kind, company)
        options = chart.details.get((parent.id, detail), [])
        if len(options) != 1 or not options[0].is_active:
            return stop(f"请核对唯一启用明细：{parent.name} / {detail}")
        if late:
            summary = f"{period} 税收滞纳金（企业所得税不得税前扣除，纳税调增）· 缴款序号{number}"
            adjustments.append(dict(entry_index=len(entries), amount=value, deductible=False,
                                    reason="企业所得税法第十条第三项，税收滞纳金不得扣除"))
        else:
            operation = _source(db, tenant, parent, options[0], item, day)
            if not operation:
                return stop(f"{period} {kind} 未匹配唯一已过账且未核销的原计提明细，请核对原凭证号及金额")
            operations.append(operation)
            summary = f"缴纳{period}{kind} · 核销{item['origin_no']} · 缴款序号{number}"
        entries.append(dict(summary=summary, account_id=parent.id, sub_account=detail, debit=value, credit="0"))
    note = f"混合缴税 · 缴款序号{number} · {len(operations)} 项税款"
    if adjustments:
        note += "，税收滞纳金单列调增"
        result["warnings"].append("税收滞纳金不得税前扣除，过账后请复核企业所得税年度汇算 A105000")
    entries.append(dict(summary=note, account_id=bank.id, sub_account=branch, debit="0", credit=f"{total:.2f}"))
    result.update(voucher_date=day.isoformat(), note=note, entries=entries, ready_to_save=True,
                  matched_rule=dict(name="多税种缴款及税收滞纳金分列" if adjustments else "已计提多税种缴款", source="system"),
                  settlement_operations=operations, tax_adjustments=adjustments)
    return result


def verify_mixed_tax(db, voucher, docs, payload=None, records=None):
    """通用核销守卫核对来源金额；此处额外核对不占用计提的滞纳金和扣款总额。"""
    from collections import Counter
    from fastapi import HTTPException

    slips = [d for d in docs if d.document_type == "tax_payment" and field(d, "tax_items")]
    if not slips:
        return
    receipts = [d for d in docs if d.document_type == "payment"]
    if len(slips) != 1 or len(receipts) != 1:
        raise HTTPException(409, "混合缴税凭证需保留唯一缴款书和付款回单")
    tax, receipt = slips[0], receipts[0]
    items = _read_items(tax)
    source = payload or voucher
    if (not items or field(tax, "tax_payment_no") != field(receipt, "tax_payment_no")
            or business_date(receipt) != source.voucher_date or business_date(tax) != source.voucher_date):
        raise HTTPException(409, "缴款明细、缴款序号或实际扣款日期已变化")
    refs = Counter((i["origin_no"], Decimal(i["amount"])) for i in items if i["tax_type"] != _LATE)
    if refs != Counter((r["origin_no"], Decimal(r["amount"])) for r in records or [] if r["side"] == "credit"):
        raise HTTPException(409, "缴款书与原计提核销依据不一致")
    chart = PresetChart(db)
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == voucher.tenant_id))
    expected = Counter()
    for item in items:
        late = item["tax_type"] == _LATE
        account, issue = chart.parent("6711" if late else "2221")
        detail = _detail_name(item["tax_type"], company)
        options = chart.details.get((account.id, detail), []) if not issue else []
        if len(options) != 1 or not options[0].is_active:
            raise HTTPException(409, "应交税费或税收滞纳金明细已变更，请核对启用状态")
        expected[account.id, detail, Decimal(item["amount"]), Decimal(0)] += 1
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == voucher.tenant_id))
    bank, issue = chart.parent("1002")
    detail = bank_detail(db, receipt, company, bank) if not issue else ""
    total = sum(Decimal(item["amount"]) for item in items)
    if not detail or _amount(receipt, "transaction_amount") != total or _amount(tax, "total_amount") != total:
        raise HTTPException(409, "混合缴款总额或扣款账户无法核对")
    expected[bank.id, detail, Decimal(0), total] += 1
    actual = Counter((e.account_id, e.sub_account, e.debit, e.credit) for e in source.entries)
    if expected != actual:
        raise HTTPException(409, "核对税款与滞纳金分行取数，税收滞纳金须单列营业外支出并纳税调增")
