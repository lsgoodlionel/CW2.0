"""财务规则初始目录：参考历史业务类别和公开准则，绝不预批准账套口径。"""
from sqlalchemy import select

from .financial_rules import FinancialRulePreset

SOURCE = "财政部《小企业会计准则》及科目附录、增值税会计处理规定；科目编码仅对应 CW 初始科目表，须按本账套复核。"


def _line(side: str, code: str, note: str) -> dict:
    return {"side": side, "account_code": code, "amount_basis": "manual", "note": note}


# 历史凭证仅支持选取业务类别，不能证明所有企业适用同一科目或税务处理。
PRESETS = (
    ("bank_account_fee", "银行账户管理费（已扣款）", "银行账户管理费", "buyer", "payment_confirmed",
     [_line("debit", "6603", "按本账套财务费用明细核对"), _line("credit", "1002", "核对本次银行扣款及银行明细")],
     "历史账套出现银行账户管理费；仅在确认已扣款及费用归属后参考。", "本次银行回单、账户流水及费用通知；核对期间与银行明细。"),
    ("bank_transfer_fee", "银行转账手续费（已扣款）", "银行手续费", "buyer", "payment_confirmed",
     [_line("debit", "6603", "核对手续费性质"), _line("credit", "1002", "核对本次银行扣款及银行明细")],
     "银行手续费通常作为财务费用候选，须排除其他交易费用口径。", "本次银行回单及流水、收费项目；核对是否应计入相关资产或交易成本。"),
    ("server_rent_unpaid", "服务器租赁（未付款）", "服务器租赁", "buyer", "unpaid",
     [_line("debit", "6602", "仅限本期管理用途；生产或跨期费用须改科目"), _line("credit", "2202", "核对供应商和应付余额")],
     "历史账套有服务器租赁费用；当前模板只覆盖已发生且未付款的管理用途。", "合同、服务期间、发票及验收记录；核对是否属于预付、生产成本或长期待摊。"),
    ("telecom_unpaid", "通讯服务（未付款）", "通讯服务", "buyer", "unpaid",
     [_line("debit", "6602", "核对管理用途与所属期间"), _line("credit", "2202", "核对供应商和应付余额")],
     "历史账套有通讯服务费用；仅作为本期管理用途的起始分录。", "通讯账单、使用部门、服务期间及未付款证明；生产或销售用途须调整。"),
    ("office_rent_unpaid", "办公租赁（未付款）", "办公租赁", "buyer", "unpaid",
     [_line("debit", "6602", "核对本期费用、预付和分摊"), _line("credit", "2202", "核对出租方及应付余额")],
     "历史账套有按月租赁业务；合同期间和付款阶段决定是否适用。", "租赁合同、使用期间、发票与付款记录；跨期预付或押金不得套用。"),
    ("fuel_reimbursement", "车辆燃油（员工垫付待报销）", "车辆燃油", "buyer", "reimbursement",
     [_line("debit", "6602", "仅限管理用途；销售或生产车辆须改科目"), _line("credit", "2241", "待付员工款项；实际付款另行核销")],
     "历史账套出现两张燃油发票归于同一报销；本模板不表示已向员工付款。", "发票、车辆及用途、报销审批、员工垫付证据；核对同笔费用未重复入账。"),
    ("technical_service_receivable", "技术服务（已履约未收款）", "技术服务", "seller", "service_fulfilled",
     [_line("debit", "1122", "核对应收客户及已收预收款"), _line("credit", "6001", "仅填不含适用税额的确认收入")],
     "历史账套存在预收后履约、随后核销的技术服务；本模板只作收入主线候选。", "合同、验收或履约证据、客户往来、预收及收款记录；适用销项税须另行核定并补齐分录。"),
    ("server_rent_paid", "服务器租赁（已核实付款）", "服务器租赁", "buyer", "payment_confirmed",
     [_line("debit", "6602", "仅限本期管理用途；跨期费用须分摊"), _line("credit", "1002", "核对本次银行付款与明细账户")],
     "历史账套按月支付服务器租赁费；付款须以本次回单证实。", "合同、服务期间、发票及本次银行回单；核对预付或应付余额，避免重复确认费用。"),
    ("vehicle_rent_paid", "车辆租赁（已核实付款）", "车辆租赁", "buyer", "payment_confirmed",
     [_line("debit", "6602", "仅限管理用途；生产或销售车辆须改科目"), _line("credit", "1002", "核对本次银行付款与明细账户")],
     "历史账套有按月车辆租赁付款；关联方交易需额外核对合同与定价。", "租赁合同、实际使用、发票及本次银行回单；核对关联方、期间与押金。"),
    ("telecom_paid", "通讯服务（已核实付款）", "通讯服务", "buyer", "payment_confirmed",
     [_line("debit", "6602", "核对本期管理用途；代付员工费用须核对往来"), _line("credit", "1002", "核对本次银行付款与明细账户")],
     "历史账套存在按月通讯费及晚到发票补件；发票日期不能代替费用期间。", "账单、服务期间、使用部门及本次银行回单；核对是否曾挂其他应付款。"),
    ("office_rent_paid", "办公租赁（已核实付款）", "办公租赁", "buyer", "payment_confirmed",
     [_line("debit", "6602", "只计本期应负担费用"), _line("credit", "1002", "核对本次银行付款与明细账户")],
     "办公租金付款可参考费用与银行分录；预付、押金、跨期费用须另行处理。", "租赁合同、使用期间、发票、本次银行回单及预付款余额。"),
    ("technical_service_advance_fulfilled", "技术服务（预收后履约）", "技术服务", "seller", "advance_fulfilled",
     [_line("debit", "2203", "核对原预收款和已计税额"), _line("credit", "6001", "仅结转已满足确认条件的收入")],
     "历史账套存在开票/预收后才履约的独立凭证；不得在开票时提前确认收入。", "原预收凭证、合同、验收或履约证据、税务处理及核销关系；金额须与可结转余额一致。"),
    ("bank_interest_received", "银行存款利息（已核实到账）", "银行利息", "neutral", "bank_interest_received",
     [_line("debit", "1002", "核对本次银行入账及明细账户"), _line("credit", "6603", "本账套财务费用利息收入明细；核对借贷列报口径")],
     "历史账套有季度银行利息收款；银行回单与人工确认必须同时具备。", "银行结息通知及本次入账回单；核对本账套利息收入明细和税务处理。"),
)


def seed_financial_rule_presets(db) -> None:
    """只补缺失的目录项，避免启动时改写已经展示的示例。"""
    existing = set(db.scalars(select(FinancialRulePreset.code)).all())
    for code, name, signal, role, event, lines, rationale, evidence in PRESETS:
        if code in existing:
            continue
        db.add(FinancialRulePreset(code=code, name=name, signal=signal, role=role,
                                   event=event, lines=lines, rationale=rationale,
                                   required_evidence=evidence, source_note=SOURCE))
