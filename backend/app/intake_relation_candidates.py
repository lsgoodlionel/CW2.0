"""组合建议只描述关联证据。制证时须另行校验结算、验收、税额及原件归属。"""
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from itertools import combinations
from pathlib import Path
import re
import unicodedata

from fastapi import HTTPException
from sqlalchemy import select

from . import models
from .intake_grouping import amount, business_date, field, invoice_identity, is_red, service_period
from .intake_models import IntakeDocument
from .tenant import get_current_tenant


_NUMBERS = {
    "order_no": "订单号一致", "contract_no": "引用同一合同", "claim_no": "报销单号一致",
    "invoice_no": "引用同一发票号码", "transaction_no": "交易流水一致",
    "acceptance_no": "验收单号一致", "tax_payment_no": "税收缴款编号一致",
}


def _norm(value):
    return "".join(unicodedata.normalize("NFKC", value).upper().split())


def _number(doc, key):
    raw = _norm(field(doc, key))
    if re.fullmatch(r"[A-Z0-9][A-Z0-9_/-]{5,79}", raw) and re.search("[1-9]", raw):
        return raw
    return ""


def _file_key(doc):
    # 仅去掉附件类型后缀，不截断数字、订单号或日期；不向客户端返回文件名。
    stem = _norm(Path(doc.original_name or "").stem)
    stem = re.sub(r"[-_.]*(?:电子发票|发票|订单|合同|回单|付款凭证|验收单|报销单)$", "", stem)
    if (len(stem) < 5 or not re.search("[1-9]", stem)
            or re.fullmatch(r"(?:IMG|SCAN|SAMPLE|附件|扫描件|微信图片|截图|D)[-_]?\d+|20\d{6}", stem)):
        return ""
    return stem


def _file_sequence(doc):
    """同批整理时的两位文件序号只能提示候选，不能证明业务归属。"""
    match = re.match(r"^(\d{2})[_-]", Path(doc.original_name or "").stem)
    return match.group(1) if match else ""


def _day(doc):
    if business_date(doc):
        return business_date(doc)
    try:
        return date.fromisoformat(field(doc, "issued_on") or field(doc, "acceptance_on") or
                                  field(doc, "order_paid_on") or field(doc, "order_date"))
    except ValueError:
        return None


def _money(doc):
    value = amount(doc)
    if value and 0 < value < Decimal("10000000000000000") and value.as_tuple().exponent >= -2:
        return value
    return None


def _types(docs, kind):
    return [d for d in docs if d.document_type == kind]


def _identifiers_disagree(docs):
    return any(len({_norm(field(d, key)) for d in docs if field(d, key)}) > 1
               for key in ("order_no", "contract_no", "claim_no", "tax_payment_no"))


def _checks(docs, company):
    """验证整组，不在票据中枚举恰好等额的子集。"""
    issues, facts = [], []
    invoices, payments = _types(docs, "invoice"), _types(docs, "payment")
    if any(d.warnings or any(isinstance(v, dict) and v.get("conflicts")
                             for v in (d.extracted_fields or {}).values()) for d in docs):
        issues.append("原件存在识别冲突，请先核对冲突字段")
    if any(field(d, "currency") not in ("", "人民币", "人民币元", "CNY", "RMB") for d in docs):
        issues.append("请核对外币金额、结算币种和汇率")
    if _identifiers_disagree(docs):
        issues.append("订单、合同、报销或缴款编号冲突，请分组")
    if not invoices:
        if _types(docs, "tax_payment"):
            issues.append("请核对缴款编号、税种、所属期、原计提和滞纳金，不得仅凭同额冲销")
        elif len(payments) > 1:
            issues.append("请关联原收付款凭证并核实退款原因，不自动确认收入或抵销原交易")
        else:
            issues.append("缺少对应发票或专用业务凭证，请先核对附件用途")
        return issues, facts
    if any(field(d, "invoice_no") and _norm(field(d, "invoice_no")) not in
           {_norm(field(i, "invoice_no")) for i in invoices} for d in docs if d not in invoices):
        issues.append("附件引用的发票号码与本组发票不符")
    if len({_norm(field(d, "transaction_no")) for d in docs if field(d, "transaction_no")}) > 1:
        issues.append("交易流水不一致，请核对付款范围")
    if _types(docs, "expense_claim"):
        if not payments:
            issues.append("请补对应报销付款回单或核实是否仅挂账")
        if any(field(d, "claim_approved") != "已通过" for d in _types(docs, "expense_claim")):
            issues.append("请核实报销审批记录")
        if any(field(d, "claimant_name") != field(pay, "payee_name")
               for pay in payments for d in _types(docs, "expense_claim")):
            issues.append("申请人与收款人不一致，请补经核对的委托代领授权")
    if not company or not company.tax_number or not company.name or any(
            field(d, "buyer_name") != company.name.strip() or
            _norm(field(d, "buyer_tax_id")) != _norm(company.tax_number) for d in invoices):
        issues.append("请核实购方企业名称和税号，销项业务需另查履约依据")
    identities = [invoice_identity(d) for d in invoices]
    if not all(identities) or len(set(identities)) != len(invoices):
        issues.append("发票身份不齐或重复，请核对票号和购销双方税号")
    sellers = {(field(d, "seller_name"), field(d, "seller_tax_id")) for d in invoices}
    if len(sellers) != 1 or not all(next(iter(sellers))):
        issues.append("销方信息不完整或涉及多个供应商，请核对分配")
    if any(not _money(d) for d in docs):
        issues.append("附件金额不齐或异常，请逐份核实")
    total = sum(_money(d) or 0 for d in invoices)
    order_day = None
    if not payments:
        if len(docs) == 2 and len(invoices) == 1 and (orders := _types(docs, "order")):
            from .intake_paid_order import paid_on
            order_day = paid_on(invoices[0], orders[0])
        if order_day:
            facts.append("同号同额订单有银行卡实付记录，收货和付款归属留作复核")
        elif not _types(docs, "acceptance"):
            issues.append("请补银行回单、报销审批或已验收未付证明，不能仅凭发票推断结算")
    elif len(payments) != 1:
        issues.append("存在多张收付凭据，请按流水核对分次结算")
    else:
        pay = payments[0]
        if _money(pay) != total:
            issues.append("全部发票合计与回单不符，请检查缺票、分次付款或手续费")
        elif total:
            facts.append("全部发票合计与回单一致")
        if any(not field(pay, target) or field(d, source) != field(pay, target)
               for source, target in (("buyer_name", "payer_name"), ("seller_name", "payee_name")) for d in invoices
               ) or any(field(pay, side + "_tax_id") and
                         _norm(field(pay, side + "_tax_id")) != _norm(field(d, role + "_tax_id"))
                         for side, role in (("payer", "buyer"), ("payee", "seller")) for d in invoices):
            issues.append("收付款人与购销方不一致，请核对报销或代领授权")
        else:
            facts.append("购销双方与回单收付方向一致")
        if (not field(pay, "transaction_no") or not field(pay, "transaction_on")
                or not (field(pay, "receipt_no") or field(pay, "transaction_status"))
                or field(pay, "transaction_status") not in ("", "成功", "交易成功", "已完成", "已入账", "已扣款", "已到账", "SUCCESS")
                or re.search("失败|撤销|处理中|退款|退回|预付|押金|冲正|未成功|未到账", field(pay, "description"))):
            issues.append("请补充有效银行流水、交易日和交易成功依据")
    dates = [_day(d) for d in invoices + payments]
    if order_day:
        dates.append(order_day)
    periods = {d.isoformat()[:7] for d in dates if d} | {service_period(d) for d in docs if service_period(d)}
    if not all(dates) or len(periods) != 1:
        issues.append("日期不完整或涉及跨期，请查原凭证、计提和费用归属")
    else:
        facts.append("开票、结算及已识别账期相符")
    for aux in [d for d in docs if d.document_type in {"order", "acceptance"}]:
        # 订单只是同一业务的辅助证据；完整编号与发票一致时不要求截图再次打印购销抬头。
        # 验收仍必须有完整双方、总额和明确结论；订单中已写明的冲突字段不能忽略。
        shared_order = aux.document_type == "order" and bool(_number(aux, "order_no")) and all(
            _number(aux, "order_no") == _number(i, "order_no") for i in invoices)
        missing_party = not shared_order and any(not field(aux, k) for k in ("buyer_name", "seller_name"))
        wrong_party = any(field(aux, k) and field(aux, k) != field(invoices[0], k)
                          for k in ("buyer_name", "seller_name", "buyer_tax_id", "seller_tax_id"))
        if _money(aux) != total or missing_party or wrong_party:
            issues.append("订单或验收单的已知购销双方及总额需与整组发票一致")
    return list(dict.fromkeys(issues)), facts


def _currency(doc):
    value = _norm(field(doc, "currency"))
    return {"": "CNY", "人民币": "CNY", "人民币元": "CNY", "RMB": "CNY",
            "美元": "USD", "港币": "HKD", "欧元": "EUR", "日元": "JPY"}.get(value, value)


def _original_money(doc):
    if doc.document_type not in {"order", "payment_proof", "payment"}:
        return None
    currency = _norm(field(doc, "original_currency")) or _currency(doc)
    if not re.fullmatch(r"[A-Z]{3}", currency) or currency == "CNY":
        return None
    if raw := field(doc, "original_amount"):
        if not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,2})?", raw):
            return None
        value = Decimal(raw)
    elif _currency(doc) == currency:
        value = _money(doc)
    else:
        return None
    return (currency, value) if value and value > 0 else None


def _party_names(doc):
    return {_norm(field(doc, key)) for key in ("seller_name", "payee_name", "merchant", "claimant_name")} - {""}


def _evidence_checklist(docs):
    """Only report inventory of documents, never that accounting checks passed."""
    kinds = {doc.document_type for doc in docs}
    rows = []

    def append(label, present, hint):
        rows.append(dict(label=label, present=present, hint=hint))

    if "tax_payment" in kinds:
        append("税收缴款凭据", True, "核对税种、所属期和实缴金额")
        append("扣税回单", "payment" in kinds, "核对实际扣款及原计提，确认滞纳金是否需单列")
    elif kinds & {"invoice", "order", "payment", "payment_proof", "travel_itinerary", "acceptance"}:
        append("发票或其他业务凭据", "invoice" in kinds,
               "核对发票及购销主体；无票业务需提供适用的合法原始凭据")
        unpaid = any(d.document_type == "acceptance" and field(d, "settlement_status") in {"未付款", "尚未付款"}
                     for d in docs)
        append("结算或报销依据", unpaid or bool(kinds & {"payment", "expense_claim"}),
               "补银行回单、报销审批或明确的未付依据。订单和支付截图不能单独确认企业付款")
    if kinds & {"order", "acceptance", "travel_itinerary"}:
        append("订单或业务明细", bool(kinds & {"order", "travel_itinerary"}),
               "核对完整订单编号；差旅材料需核对实际发生期和公务用途")
    if "acceptance" in kinds or any(re.search("原材料采购|库存商品采购|入库",field(d,"description")) for d in docs):
        append("验收或入库记录", "acceptance" in kinds, "核对验收日期、结论、金额和采购主体")
    if any(_original_money(d) for d in docs):
        append("原币、本币及汇率依据", False, "另核对实际人民币结算金额与适用汇率；同原币金额仅供找单")
    return rows


def _priority(reasons):
    # Borrow the independent signals from Invoice Sorting, not its auto-accept threshold.
    weights = {
        TRAVEL_REVIEW: 95, APPLE_REVIEW: 95, LATE_TRAVEL_REVIEW: 75,
        "交易对方、金额及服务期间一致": 90,
        "交易对方、金额一致且日期相差不超过三天": 90,
        "原币币种、金额一致，且日期相近或交易对方一致，仅供核对": 70,
        "出行平台与销方名称线索一致，仅供核对": 55,
        "交通发票与行程合计一致，需核对行程归属和实际发生期；不证明付款": 40,
        "文件名主体相同，仅作核对线索": 10,
        "文件名前缀序号一致，仅作核对线索": 5,
    }
    return max((weights.get(reason, 0) for reason in reasons), default=0)


TRAVEL_REVIEW = "出行平台、行程金额和日期窗口吻合，请核对公务用途及付款归属"
APPLE_REVIEW = "Apple PayPal 明细与结算记录金额和日期吻合，请核对原币、本币及业务用途"
LATE_TRAVEL_REVIEW = "整理序号、出行平台和金额一致，发票晚开，需逐笔核对原行程及所属期"
_REVIEW_REASONS = {TRAVEL_REVIEW, LATE_TRAVEL_REVIEW, APPLE_REVIEW}
_LOCAL = {"CNY", "RMB", "人民币", "人民币元"}


def _review_evidence(a, b):
    if (is_red(a) or is_red(b) or _identifiers_disagree([a, b]) or any(
            d.warnings or any(isinstance(v, dict) and v.get("conflicts")
                              for v in (d.extracted_fields or {}).values()) for d in (a, b))):
        return None
    if {a.document_type, b.document_type} == {"invoice", "travel_itinerary"}:
        bill, trip = (a, b) if a.document_type == "invoice" else (b, a)
        platform = _norm(field(trip, "travel_platform"))
        seller = _norm(field(bill, "seller_name"))
        numbered_platform = (len(platform) >= 2 and platform in seller and bool(_file_sequence(trip))
                             and _file_sequence(trip) == _file_sequence(bill))
        referenced = _norm(field(trip, "reference_invoice_no") or field(trip, "invoice_no"))
        if (not platform or not (seller.startswith(platform) or numbered_platform)
                or (referenced and referenced != _norm(field(bill, "invoice_no")))
                or not re.search("客运|交通运输|网约车|出租车", field(bill, "description"))
                or _currency(bill) != "CNY" or _currency(trip) != "CNY"
                or not _money(bill) or _money(bill) != _money(trip)):
            return None
        try:
            begin = date.fromisoformat(field(trip, "service_from"))
            end = date.fromisoformat(field(trip, "service_until"))
            issued = date.fromisoformat(field(bill, "issued_on"))
        except ValueError:
            return None
        period = service_period(bill)
        if begin <= end <= issued and (not period or begin.isoformat()[:7] == end.isoformat()[:7] == period):
            if issued - end <= timedelta(days=31):
                return TRAVEL_REVIEW
            if numbered_platform:
                return LATE_TRAVEL_REVIEW
        return None
    kinds = {a.document_type, b.document_type}
    if kinds not in ({"payment_proof", "payment"}, {"order", "payment"},
                     {"order", "payment_proof"}, {"payment_proof"}):
        return None
    descriptors = [[_norm(field(d, key)) for key in
                    ("statement_descriptor", "merchant", "seller_name", "payee_name", "description")]
                   for d in (a, b)]
    if (not all(any(re.search(r"APPLE(?:\.COM[/.]?BILL|STORE|INC|$)", v) for v in values)
                for values in descriptors)
            or not (any(field(d, "payment_provider") == "PayPal" for d in (a, b)) or
                    any(re.search(r"PAYPAL|PP\*?APPLE", v) for values in descriptors for v in values))
            or any(re.search(r"退款|退回|失败|冲正|撤销|REFUND|REVERSED",
                             field(d, "transaction_status") + field(d, "description"), re.I) for d in (a, b))):
        return None
    if kinds == {"payment_proof"}:
        # 两张截图须分别有 PayPal 详情与独立的持卡扣款字段，避免重复截图被当成结算链。
        role_count = sum(bool(field(d, "paypal_transaction_id")) for d in (a, b))
        if role_count != 1 or not any(field(d, "card_last4") and not field(d, "paypal_transaction_id")
                                     for d in (a, b)):
            return None
    days = [_explicit_paid_day(d) if d.document_type == "order" else business_date(d) for d in (a, b)]
    if not all(days) or abs(days[0] - days[1]) > timedelta(days=3):
        return None
    left, right = _original_money(a), _original_money(b)
    if left and right and left != right:
        return None
    if all(field(d, "currency") in _LOCAL for d in (a, b)):
        if not _money(a) or _money(a) != _money(b):
            return None
        # 独立的平台交易详情和持卡扣款均明确显示本币，无须推定原币或汇率。
        if kinds == {"payment_proof"} and all(
                not field(d, "original_currency") or field(d, "original_currency") in _LOCAL
                or _original_money(d) for d in (a, b)):
            return APPLE_REVIEW
    if left and left == right and left[0] == "USD":
        return APPLE_REVIEW
    if ((left or right) and (left or right)[0] == "USD"
            and all(field(d, "currency") in _LOCAL for d in (a, b))
            and _money(a) and _money(a) == _money(b)):
        return APPLE_REVIEW
    return None


def _explicit_paid_day(doc):
    try:
        return date.fromisoformat(field(doc, "order_paid_on"))
    except ValueError:
        return None


def focused_review_rows(db, pool, selected, output):
    """待核对组从现有候选读取，只替换未采取动作的独立待核项。"""
    eligible = {d.id for d in pool if d.id in selected and
                d.document_type in {"travel_itinerary", "payment_proof", "payment", "order", "invoice"}}
    if not eligible:
        return output
    singleton = {r["document_ids"][0] for r in output
                 if len(r["document_ids"]) == 1 and not r.get("action") and not r.get("manual_group_id")}
    reserved = {key for r in output if len(r["document_ids"]) != 1 or r.get("action") or r.get("manual_group_id") for key in r["document_ids"]}
    candidates = relation_candidates(db, pool, eligible)
    if len(candidates) == 100:
        return output
    pairs = [(row, reason) for row in candidates if row["strength"] == "weak" and
             (reason := next((r for r in row["reasons"] if r in _REVIEW_REASONS), None))]
    if not pairs:
        return output
    # 从旧件反查其他批次的竞争者，不能把本次只勾选一份当作唯一归属。
    peers = {key for row, _ in pairs for key in row["document_ids"]} - eligible
    if len(peers) > 100:
        return output
    reverse = relation_candidates(db, pool, peers) if peers else []
    if len(reverse) == 100:
        return output
    competing = {tuple(row["document_ids"]) for row in candidates + reverse
                 if row["strength"] == "strong" or _REVIEW_REASONS.intersection(row["reasons"])}
    counts = Counter(key for ids in competing for key in ids)
    grouped, replaced = [], set()
    for row, reason in pairs:
        ids = row["document_ids"]
        if reserved.intersection(ids) or not singleton.intersection(ids) or any(counts[key] != 1 for key in ids):
            continue
        finding = ("请核对出行人、公务用途、报销审批和实付回单。行程日期独立于发票日期。"
                   if reason in {TRAVEL_REVIEW, LATE_TRAVEL_REVIEW} else
                   "请补 Apple 收据或订阅订单，核对 PayPal 原币、银行结算币种和金额、汇率及入账归属。")
        grouped.append(dict(document_ids=ids, action=None, invoice_id=None, claim_id=None,
                            context="未说明", open_prefill=False, evidence=[reason], issues=[finding]))
        replaced.update(ids)
    return [r for r in output if not replaced.intersection(r["document_ids"])] + grouped


def _weak_match(a, b):
    if _identifiers_disagree([a, b]):
        return []
    if reason := _review_evidence(a, b):
        return [reason]
    if a.document_type == b.document_type:
        if (a.document_type == "payment" and _currency(a) == _currency(b) and _money(a) and _money(a) == _money(b)
                and business_date(a) and business_date(a) == business_date(b)
                and field(a, "payer_name") and field(a, "payee_name")
                and field(a, "payer_name") != field(a, "payee_name")
                and field(a, "payer_name") == field(b, "payee_name")
                and field(a, "payee_name") == field(b, "payer_name")
                and sum("退款" in field(d, "description") for d in (a,b)) == 1):
            return ["同日同额反向流水且一方标注退款"]
        return []
    if is_red(a) or is_red(b):
        return []
    reasons = []
    same_party = bool(_party_names(a) & _party_names(b))
    both_dates = _day(a), _day(b)
    original = _original_money(a)
    if (original and original == _original_money(b) and {a.document_type, b.document_type} & {"order"}
            and (same_party or (all(both_dates) and abs((both_dates[0]-both_dates[1]).days) <= 3))):
        reasons.append("原币币种、金额一致，且日期相近或交易对方一致，仅供核对")
    same_amount = _currency(a) == _currency(b) and _money(a) and _money(a) == _money(b)
    if same_amount:
        if same_party:
            if service_period(a) and service_period(a) == service_period(b):
                reasons.append("交易对方、金额及服务期间一致")
            elif _day(a) and _day(b) and abs((_day(a)-_day(b)).days) <= 3:
                reasons.append("交易对方、金额一致且日期相差不超过三天")
        if {a.document_type, b.document_type} == {"tax_payment", "payment"}:
            tax, pay = (a, b) if a.document_type == "tax_payment" else (b, a)
            if (field(tax, "taxpayer_id") and field(tax, "taxpayer_id") == field(pay, "taxpayer_id")
                    and _day(tax) and _day(tax) == business_date(pay) and "缴税" in field(pay, "description")):
                reasons.append("纳税主体、缴税日期和实缴金额一致")
        if {a.document_type, b.document_type} == {"invoice", "payment"}:
            inv, pay = (a, b) if a.document_type == "invoice" else (b, a)
            if (service_period(inv) and service_period(inv) == service_period(pay)
                    and field(inv, "buyer_name") and field(inv, "buyer_name") == field(pay, "payer_name")
                    and "报销" in field(pay, "description") and "通讯" in field(pay, "description")
                    and field(inv, "billing_type") == "通信月结账单"):
                reasons.append("通信报销用途、账期及金额相同，需补垫付依据")
    if {a.document_type, b.document_type} == {"invoice", "travel_itinerary"} and same_amount:
        bill, trip = (a,b) if a.document_type == "invoice" else (b,a)
        if any(word in field(bill, "description") for word in ("客运", "交通运输", "网约车", "出租车")):
            reasons.append("交通发票与行程合计一致，需核对行程归属和实际发生期；不证明付款")
            platform = _norm(field(trip, "travel_platform"))
            if platform and _norm(field(bill, "seller_name")).startswith(platform):
                reasons.append("出行平台与销方名称线索一致，仅供核对")
    if _file_key(a) and _file_key(a) == _file_key(b):
        reasons.append("文件名主体相同，仅作核对线索")
    if _file_sequence(a) and _file_sequence(a) == _file_sequence(b):
        reasons.append("文件名前缀序号一致，仅作核对线索")
    return reasons


def _claim_matches(claim, buckets, payments):
    """报销打印单须逐行完整匹配；若同额候选多于明细行数则不猜测取舍。"""
    raw = field(claim, "claim_items").split("|")
    if not 1 <= len(raw) <= 98 or not all(re.fullmatch(r"\d{1,16}(?:\.\d{1,2})?", v) for v in raw):
        return []
    values = [Decimal(v) for v in raw]
    if not all(values) or sum(values) != _money(claim) or "油费" not in field(claim, "description"):
        return []
    period = service_period(claim)
    periods = set()
    if period:
        following = (date.fromisoformat(period + "-01") + timedelta(days=32)).isoformat()[:7]
        periods = {period, following}
    bills = []
    for value, count in Counter(values).items():
        matched = [d for d in buckets[value] if not period or (service_period(d) or field(d, "issued_on")[:7]) in periods]
        if len(matched) != count:
            return []
        bills.extend(matched)
    paid = [d for d in payments[_money(claim)] if "报销" in field(d, "description")
            and "油费" in field(d, "description") and (not period or service_period(d) == period)]
    return [claim, *bills, *(paid if len(paid) == 1 else [])]


def relation_candidates(db, pool, selected):
    """按账套筛选可用原件。编号组不被弱边传递合并，业务关联与凭证保存分别判断。"""
    tenant = get_current_tenant()
    if not tenant:
        return []
    selected = set(selected)
    if not selected:
        return []
    if len(selected) > 100 or len(pool) > 5000:
        raise HTTPException(409, "关联候选超过核对范围，请缩小当前选择")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    docs = {d.id: d for d in pool if d.id and d.tenant_id == tenant and not d.voucher_id
            and not d.expense_claim_id and d.status in (None, "needs_review", "recognized", "unassigned")
            and (not is_red(d) or (d.document_type == "payment" and "退款" in field(d, "description")
                                   and _money(d)))}
    indexes, found = defaultdict(list), {}
    fuels, payments = defaultdict(list), defaultdict(list)
    for doc in docs.values():
        if is_red(doc):
            # 退款只参与同日同额反向流水提示，不能通过编号归并或视为付款。
            indexes["amount", _money(doc)].append(doc)
            continue
        for key in _NUMBERS:
            if value := _number(doc, key):
                indexes[key, value].append(doc)
        if doc.document_type == "invoice" and re.search("汽油|加油费", field(doc, "description")):
            fuels[_money(doc)].append(doc)
        if doc.document_type == "payment":
            payments[_money(doc)].append(doc)
        if value := _money(doc):
            indexes["amount", value].append(doc)
        if original := _original_money(doc):
            indexes["original", original].append(doc)
        if name := _file_key(doc):
            indexes["file", name].append(doc)
        if sequence := _file_sequence(doc):
            indexes["sequence", sequence].append(doc)

    truncated=False

    def add(members, reasons, strong=False):
        nonlocal truncated
        ids = tuple(sorted(d.id for d in members))
        if not 2 <= len(ids) <= 100 or not selected.intersection(ids):
            return
        if ids not in found:
            if len(found) >= 500:
                truncated=True
                return
            missing, facts = _checks(members, company)
            found[ids] = dict(document_ids=list(ids), reasons=facts, strength="weak", missing=missing,
                              checklist=_evidence_checklist(members))
        result = found[ids]
        if strong and not _identifiers_disagree(members):
            result["strength"] = "strong"
        result["reasons"] = list(dict.fromkeys([*result["reasons"], *reasons]))

    for (key, _), group in sorted(indexes.items(),key=lambda item:item[0][0] not in _NUMBERS):
        if len(group) < 2 or len(group) > 100 or not selected.intersection(d.id for d in group):
            continue
        if key in _NUMBERS:
            types = {d.document_type for d in group}
            if len(types) == 1 and not (types == {"invoice"} and key in {"order_no", "claim_no"}):
                continue
            add(group, [_NUMBERS[key]], key != "contract_no")
        else:
            if key == "sequence" and (len(group) > 3 or
                    len({doc.document_type for doc in group}) != len(group)):
                continue
            for a, b in combinations(group, 2):
                if (a.id in selected or b.id in selected) and (reasons := _weak_match(a, b)):
                    add([a, b], reasons)
    for claim in _types(docs.values(), "expense_claim"):
        group = _claim_matches(claim, fuels, payments)
        if group:
            add(group, ["报销逐项金额、发票数量及费用类型吻合，请核实审批和收款人"])
    # 单号组有多个独立解释时保留候选，但不允许自动挑一个；弱候选不得拆散完整编号组。
    anchors = [set(ids) for ids, r in found.items() if r["strength"] == "strong"]
    rows = [r for ids, r in found.items() if not any(set(ids) < group for group in anchors)]
    multiplicity = Counter(i for r in rows if r["strength"] == "strong" for i in r["document_ids"])
    for row in rows:
        if truncated:
            row["strength"]="weak"
            row["missing"].append("候选较多，当前仅展示部分线索；请缩小勾选范围核对，不自动合并")
        if row["strength"] == "weak":
            row["missing"].append("仅为关联线索，请核实原件归属；不能据此确认付款、验收或抵扣")
        elif any(multiplicity[i] > 1 for i in row["document_ids"]):
            row["missing"].append("同一原件对应多组编号，请核实唯一业务归属")
            row["strength"] = "weak"
    return sorted(rows, key=lambda r: (r["strength"] != "strong", bool(r["missing"]),
                                       -_priority(r["reasons"]), r["document_ids"]))[:100]


def _accepted_context(company, invoices, accepted, payments):
    """一张整单验收单覆盖多张发票，要求同类、双方、整单金额、日期和结算状态一致。"""
    from .intake_account_rules import classify

    statuses = ("合格", "验收合格", "全部验收合格")
    if (not field(accepted, "acceptance_no") or field(accepted, "acceptance_status") not in statuses
            or any(not field(d, "issued_on") for d in invoices)):
        return None
    try:
        day = date.fromisoformat(field(accepted, "acceptance_on"))
        if any(date.fromisoformat(field(d, "issued_on")).replace(day=1) != day.replace(day=1) for d in invoices):
            return None
    except ValueError:
        return None
    status = field(accepted, "settlement_status")
    if payments:
        if status not in ("", "已付款", "已付清") or day != business_date(payments[0]):
            return None
    elif status not in ("未付款", "尚未付款"):
        return None
    evidence = [classify(d, company.name, company.tax_number) for d in invoices]
    signals = {e.signals for e in evidence}
    if len(signals) != 1 or any(e.blocked or e.role != "buyer" for e in evidence):
        return None
    prefix = {("生产材料",): "材料", ("库存商品采购",): "商品"}.get(next(iter(signals)))
    return (prefix + ("已验收且已付款" if payments else "已验收尚未付款"), day) if prefix else None


def manual_proposal(db, docs, reason, *, confirmed=False):
    """手动确认只确定原件之间的关系；不解析手工理由为业务状态，也不保存凭证。"""
    from .intake_claim_group import _attachment_issue
    from .intake_draft_proposal import draft_proposal
    from .intake_settlement import settlement_proposal

    tenant = get_current_tenant()
    ids = sorted(d.id for d in docs)
    if (not tenant or not 2 <= len(ids) <= 100 or len(set(ids)) != len(ids)
            or any(d.tenant_id != tenant for d in docs)):
        raise HTTPException(422, "请选择本账套内 2 至 100 份不同原件")
    base = dict(document_ids=ids, voucher_date=None, invoice_date=None, note="", customer_id=None,
                customer_name=None, entries=[], matched_rule=None, account_candidate=None,
                business_context="未说明", warnings=[], ready_to_save=False)

    def stop(*issues):
        return dict(base, missing=list(dict.fromkeys(issues)))

    if not isinstance(reason, str) or len(reason.strip()) < 5:
        return stop("请说明原件属于同一业务的核对依据")
    if any(d.voucher_id or d.expense_claim_id or d.status not in (None, "needs_review", "recognized", "unassigned")
           or is_red(d) or d.warnings or any(isinstance(v, dict) and v.get("conflicts")
                                            for v in (d.extracted_fields or {}).values()) for d in docs):
        return stop("存在已有归属、红字或识别冲突，请先核对原业务")
    if problem := _attachment_issue(db, tenant, docs):
        return stop(problem)
    if any(field(d, "claim_no") or field(d, "settlement_origin") or field(d, "accrual_voucher_no")
           or field(d, "tax_payment_no") or field(d, "bank_kind") for d in docs):
        return stop("请使用对应的报销、银行收费、原往来核销或缴税流程，关联说明不能代替专项审核")
    if any(d.document_type not in {"invoice", "payment", "acceptance", "order"} for d in docs):
        return stop("其他附件只作关联；行程单证明出行日期和金额，仍须核对公务用途、垫付人及报销审批")
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    missing, _ = _checks(docs, company)
    if missing:
        return stop(*missing)
    bills, payments = _types(docs, "invoice"), _types(docs, "payment")
    orders, acceptance = _types(docs, "order"), _types(docs, "acceptance")
    if len(orders) > 1 or len(acceptance) > 1:
        return stop("多份订单或验收记录需逐笔核对")
    identifier = {field(d, "order_no") for d in docs}
    same_order = len(identifier) == 1 and bool(_number(docs[0], "order_no"))
    same_ref = (len(bills) == 1 and len(payments) == 1 and len(docs) == 2 and any(
        _number(bills[0], key) and _number(bills[0], key) == _number(payments[0], key)
        for key in ("transaction_no", "invoice_no")))
    if not same_order and not same_ref and not confirmed:
        return stop("需补共同订单、回单引用的票号或发票引用的流水号；确认关联不代表已付款")
    if any(field(d, "settlement_status") in {"未付款", "尚未付款"} for d in docs) and payments:
        return stop("附件标注未付款，与付款回单冲突")
    if same_order and len(docs) == 2 and len(bills) == len(orders) == 1:
        from .intake_paid_order import paid_on
        if paid_on(bills[0], orders[0]):
            return draft_proposal(db, ids, allow_model=False)
    if orders and any(field(d, "settlement_status") in {"已付款", "已付清"} for d in orders) and not payments:
        return stop("订单提示已付款，请补回单")
    if any(field(d, "transaction_amount") for d in bills):
        return stop("发票混有交易金额，请核对拆分原件")
    if payments and (field(payments[0], "transaction_status") == "" and
                     field(payments[0], "attachment_type") != "银行回单" and not field(payments[0], "receipt_no")):
        return stop("请补交易成功依据")
    # 不能通过只勾选其中几张绕过同一订单的其他资料或重复流水。
    selected = set(ids)
    identities = {invoice_identity(d) for d in bills}
    serials = {(key, _norm(field(d, key))) for d in payments for key in ("transaction_no", "receipt_no")
               if field(d, key)}
    others = db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id == tenant,
                                                     IntakeDocument.id.not_in(selected)).limit(5001)).all()
    if len(others) > 5000:
        return stop("候选较多，需先核对未选原件")
    for other in others:
        if (invoice_identity(other) in identities or (same_order and _number(other, "order_no") == _number(docs[0], "order_no"))
                or (other.document_type == "payment" and any((key, _norm(field(other, key))) in serials
                                                             for key in ("transaction_no", "receipt_no")))):
            return stop("另有同订单、同发票或同流水原件，请核对完整范围及重复归属")
    primary = [*bills, *payments]
    if acceptance:
        result = _accepted_context(company, bills, acceptance[0], payments)
        if not result:
            return stop("请核实整单验收编号、合格状态、入库日期、采购类别及付款情况")
        context, day = result
        proposal = draft_proposal(db, [d.id for d in primary], context, confirmed_date=day, allow_model=False)
    elif len(bills) > 1:
        proposal = settlement_proposal(db, primary)
        if not proposal:
            proposal = draft_proposal(db, [d.id for d in primary], "已经付款",
                confirmed_date=business_date(payments[0]) if confirmed and len(payments)==1 else None, allow_model=False)
            if not confirmed:
                proposal["ready_to_save"] = False
                proposal["missing"].append("请逐票核对税额、结算及适用的分录模板")
    else:
        proposal = draft_proposal(db, [d.id for d in primary], "已经付款", allow_model=False)
    proposal["document_ids"] = ids
    proposal["warnings"].append("原件关联只用于核对范围，过账前请复核原件、结算与税务处理")
    return proposal
