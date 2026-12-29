"""智能收集的保守科目规则：只给出待复核的业务科目，不构造分录。"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .intake_models import IntakeDocument


@dataclass(frozen=True)
class Evidence:
    role: str
    event: str
    signals: tuple[str, ...]
    warnings: tuple[str, ...]
    blocked: bool = False


@dataclass(frozen=True)
class RuleCandidate:
    account_code: str
    reason: str


_SIGNALS = (
    ("银行账户管理费", ("账户管理费", "账户维护费")),
    ("银行手续费", ("转账手续费", "汇款手续费", "银行手续费", "网银手续费", "跨行手续费")),
    ("银行利息", ("银行利息", "存款利息", "结息")),
    ("服务器租赁", ("服务器租赁", "云服务器租赁", "主机租赁")),
    ("车辆租赁", ("车辆租赁", "汽车租赁")),
    ("通讯服务", ("通讯费", "通信费", "话费", "手机费", "宽带费", "基础电信服务", "通信服务费")),
    ("车辆燃油", ("车辆油费", "汽车油费", "加油费", "燃油费", "车用汽油", "汽油")),
    ("有形动产经营租赁", ("有形动产经营租赁",)),
    ("技术服务", ("技术服务", "技术咨询", "咨询服务")),
    ("办公租赁", ("办公租赁", "办公室租赁", "办公场地租赁")),
    ("软件服务", ("软件服务", "软件订阅", "软件许可")),
    ("办公用品", ("办公用品", "文具")),
    ("物业服务", ("物业管理费", "物业服务费")),
    ("办公电费", ("办公电费", "办公用电")),
    ("办公水费", ("办公水费", "办公用水")),
    ("差旅服务", ("差旅费", "出差交通费", "出差住宿费")),
    ("审计服务", ("年报审计费", "年度审计费", "财务报表审计费")),
    ("财务代理", ("代理记账费", "代理记账服务")),
    ("公务用车", ("公务车辆通行费", "公务车辆停车费")),
    ("业务招待", ("业务招待费",)),
    ("办公维修", ("办公设备维修", "办公室维修", "办公维修费")),
    ("广告推广", ("广告费", "推广服务费", "广告推广费")),
    ("销售运输", ("销售运费", "发货运费", "物流运费")),
    ("借款利息", ("借款利息", "贷款利息")),
    ("生产材料", ("生产用原材料", "原材料采购", "生产材料", "工程材料采购", "餐饮原料采购", "饲料采购", "肥料采购")),
    ("库存商品采购", ("库存商品采购", "商品采购", "外购商品")),
    ("支付可退押金", ("支付可退押金", "支付可退还押金")),
    ("收取可退押金", ("收取可退押金", "收到可退还押金")),
    ("员工归还备用金", ("员工归还备用金", "员工交回备用金")),
    ("股东出资", ("股东出资", "实缴出资", "股东投资款")),
    ("短期借款到账", ("短期借款到账", "短期贷款发放")),
    ("短期借款归还", ("短期借款本金归还", "短期贷款本金还款")),
    ("客户回款", ("客户回款", "应收货款到账", "应收账款收回")),
    ("供应商付款", ("供应商货款支付", "应付账款支付")),
    ("工资发放", ("工资发放", "工资代发")),
    ("税费缴纳", ("缴纳税款", "税费缴纳")),
    ("备用金借支", ("员工备用金借支", "备用金发放")),
    ("报销款支付", ("员工报销款支付", "费用报销款支付")),
)


def _field(document: IntakeDocument, name: str) -> str:
    value = (document.extracted_fields or {}).get(name)
    if isinstance(value, dict):
        value = value.get("value")
    return str(value or "").strip()


def _tax_number(value: str) -> str:
    return "".join(character for character in value.upper() if character.isalnum())


def _role(document: IntakeDocument, company_name: str, company_tax_id: str) -> str:
    from .intake_perspective import trade_role
    return trade_role(document, company_name, company_tax_id)


# 通用票面只证明消费种类，需要经办人选择用途才能进入对应报销规则。
_PURPOSES = {
    "管理差旅报销": ("差旅服务", ("铁路客票", "铁路旅客运输", "行程单", "机票", "住宿", "出租车", "网约车", "客运")),
    "公务用车报销": ("公务用车", ("停车费", "通行费", "过路费", "停车服务")),
    "业务招待报销": ("业务招待", ("餐费", "餐饮", "工作餐")),
}


def _event(context: str) -> str:
    # 仅接受受控场景；自由文本既不能作为付款证据，也不会送往外部模型。
    value = context.strip()
    if value in _PURPOSES:
        return "reimbursement"
    return {
        "已付款": "payment_confirmed",
        "已经付款": "payment_confirmed",
        "未付款": "unpaid",
        "尚未付款": "unpaid",
        "报销": "reimbursement",
        "费用报销": "reimbursement",
        "服务已完成": "service_fulfilled",
        "服务已经完成": "service_fulfilled",
        "预收服务已经完成": "advance_fulfilled",
        "仅开票未履约": "invoice_unfulfilled",
        "仅开票尚未履约": "invoice_unfulfilled",
        "红字冲销": "reversal",
        "退款或红冲": "reversal",
        "银行手续费": "bank_fee_context",
        "银行利息": "bank_interest_context",
        "银行利息已入账": "bank_interest_received",
        "生产用途": "production_use",
        "材料已验收且已付款": "inventory_received_paid",
        "材料已验收尚未付款": "inventory_received_unpaid",
        "商品已验收且已付款": "inventory_received_paid",
        "商品已验收尚未付款": "inventory_received_unpaid",
        "银行回单业务已核实": "bank_transaction_confirmed",
    }.get(value, "invoice_only")


def classify(document: IntakeDocument, company_name: str = "",
             company_tax_id: str = "", business_context: str = "") -> Evidence:
    description = " ".join(_field(document, name) for name in (
        "description", "item_summary", "item_name", "project_name", "product_name"))
    lowered = description.lower()
    compacted = "".join(lowered.split())
    signals = tuple(label for label, keywords in _SIGNALS
                    if any("".join(keyword.lower().split()) in compacted for keyword in keywords))
    # 结构化商品行有时比“采购”等票面摘要更具体。只接受逐行明确且一致的采购用途。
    if document.document_type == "invoice":
        items = (document.extracted_fields or {}).get("invoice_items")
        if isinstance(items, dict) and not items.get("conflicts"):
            lines = [line.strip() for line in str(items.get("value") or "").splitlines() if line.strip()]
            lines = [line.split("*", 2)[-1].strip() if line.startswith("*") and line.count("*") == 2
                     else line for line in lines]
            matches = [tuple(label for label, words in _SIGNALS if line in words)
                       for line in lines]
            if matches and all(hit == matches[0] for hit in matches) and matches[0] in {
                    ("生产材料",), ("库存商品采购",)}:
                signals = tuple(dict.fromkeys((*signals, *matches[0])))
    role = _role(document, company_name, company_tax_id)
    event = _event(business_context)
    from .intake_perspective import document_perspective
    perspective = document_perspective(document, company_name, company_tax_id)
    if perspective["blocking"]:
        return Evidence(role, event, signals, tuple(perspective["issues"]), True)
    if event == "bank_interest_received":
        # 银行回单与人工确认的业务事实须同时具备；不从票面或利息字样自动认定收入。
        if document.document_type != "payment":
            return Evidence("unknown", event, signals,
                            ("银行利息模板仅接受银行回单并要求人工核对入账事实",), True)
        role = "neutral"
        if "银行利息" not in signals:
            signals = (*signals, "银行利息")
    if event.startswith("inventory_received") and document.document_type != "invoice":
        return Evidence("unknown", event, signals,
                        ("采购入库规则需要购方发票与验收事实",), True)
    if event.startswith("inventory_received"):
        expected = "生产材料" if business_context.startswith("材料") else "库存商品采购"
        if expected not in signals or role != "buyer":
            return Evidence(role, event, signals,
                            ("入库类型、业务标签或本公司购方身份不一致",), True)
    if event == "bank_transaction_confirmed":
        if document.document_type != "payment":
            return Evidence("unknown", event, signals,
                            ("银行往来规则仅接受银行回单",), True)
        role = "neutral"
    if event == "reimbursement" and role == "unknown":
        if _field(document, "buyer_tax_id") or (company_tax_id and
                _tax_number(_field(document, "seller_tax_id")) == _tax_number(company_tax_id)):
            return Evidence(role, event, signals, ("报销票据税号与本企业购方身份不符",), True)
        role = "buyer"
    purpose = _PURPOSES.get(business_context.strip())
    if purpose:
        label, terms = purpose
        if (role != "buyer" or set(signals) - {label}
                or not (label in signals or any(term in compacted for term in terms))):
            return Evidence(role, event, signals, ("报销用途与票面项目不一致",), True)
        signals = (label,)
    warnings: list[str] = []
    if role == "unknown":
        warnings.append("票据中的本公司角色尚未核实")
    if event == "invoice_only":
        warnings.append("仅凭发票不能确认付款、履约或业务期间")
    if event == "advance_fulfilled":
        warnings.append("须核对原预收账款余额、合同履约证据及已计税额")
    if event == "bank_interest_received":
        warnings.append("须核对本次银行回单和利息收入明细")
    if event == "bank_transaction_confirmed":
        warnings.append("须核对回单用途、既有往来余额和银行流水；摘要不能单独证明业务性质")
    if event == "payment_confirmed":
        warnings.append("付款场景由经办人选择，仍须核对本次银行回单")
    if event == "production_use":
        warnings.append("生产用途需财务核定成本归属")
    from .intake_grouping import is_red
    red = is_red(document) or any(term in lowered for term in ("红字", "红冲", "冲销", "退款", "退货"))
    try:
        amount = Decimal(_field(document, "total_amount") or "0")
        red = red or amount < 0
    except InvalidOperation:
        pass
    if _field(document, "invoice_status") in ("red", "红票", "红字"):
        red = True
    if red or event == "reversal":
        return Evidence(role, "reversal", signals,
                        tuple(warnings + ["红字或退款事项须关联原凭证后人工处理"]), True)
    if business_context in {"采购全额预付未交付", "办公用品本期已领用未付款不抵扣", "单税种已计提并缴清"}:
        if business_context == "单税种已计提并缴清":
            if (document.document_type == "tax_payment" and company_tax_id
                    and _tax_number(_field(document, "taxpayer_id")) == _tax_number(company_tax_id)):
                return Evidence("neutral", "bank_transaction_confirmed", ("税费缴纳",), ())
        elif document.document_type in {"contract", "order"} and role == "buyer":
            if business_context == "采购全额预付未交付":
                return Evidence(role, "payment_confirmed", ("采购预付",), ())
            if signals == ("办公用品",):
                return Evidence(role, "unpaid", ("办公用品暂估",), ())
        return Evidence(role, event, signals, ("原件类型、业务项目或本企业身份与确认场景不符",), True)
    if event == "invoice_unfulfilled":
        return Evidence(role, event, signals,
                        tuple(warnings + ["仅开票未履约，需核对预收、应收及税务处理"]), True)
    return Evidence(role, event, signals, tuple(warnings))


def rule_candidate(evidence: Evidence) -> RuleCandidate | None:
    """仅对历史已核对的窄场景给科目候选；付款不改变主业务科目。"""
    if evidence.blocked or evidence.event == "production_use":
        return None
    signals = set(evidence.signals)
    bank_fee = signals & {"银行账户管理费", "银行手续费"}
    if bank_fee and evidence.role in {"buyer", "unknown"}:
        if signals & {"服务器租赁", "车辆租赁", "通讯服务", "车辆燃油"}:
            return None
        return RuleCandidate("6603", "内置规则将银行账户管理费或手续费列为财务费用候选；须核对本账套口径、主体与回单")
    if evidence.role == "buyer":
        if signals & {"服务器租赁", "车辆租赁", "通讯服务"}:
            return RuleCandidate("6602", "内置规则将此类租赁或通讯费列为管理费用候选；须核对本账套用途和所属期间")
        if evidence.event == "reimbursement" and "车辆燃油" in signals:
            return RuleCandidate("6602", "内置规则将报销车辆燃油列为管理费用候选；须核对本账套口径、审批和发票")
    if evidence.role == "seller" and evidence.event == "service_fulfilled" and "技术服务" in signals:
        return RuleCandidate("6001", "已明确技术服务履约，内置规则列主营业务收入为候选；须核对本账套合同和预收核销")
    return None


def safe_model_signals(evidence: Evidence) -> str:
    """外部模型只看到受控业务标签，不传票据原文、姓名、税号或历史摘要。"""
    return ",".join(evidence.signals[:6])


def model_eligible(evidence: Evidence) -> bool:
    """已批准账套规则优先；无规则时严格限制模型兜底的业务类型。"""
    if evidence.blocked or evidence.role not in {"buyer", "seller"} or not evidence.signals:
        return False
    signals = set(evidence.signals)
    if "有形动产经营租赁" in signals and not signals.intersection({"服务器租赁", "车辆租赁"}):
        return False
    if "车辆燃油" in signals and evidence.event != "reimbursement":
        return False
    return True
