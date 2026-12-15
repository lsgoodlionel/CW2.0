"""财务规则初始目录：参考历史业务类别和公开准则，绝不预批准账套口径。"""
from sqlalchemy import select

from .financial_rules import FinancialRulePreset, PACK_VERSION

SOURCE = "财政部《小企业会计准则》及科目附录、增值税会计处理规定；科目编码仅对应 CW 初始科目表，须按本账套复核。"
SOURCE_ENTERPRISE = "财政部《企业会计准则》及应用指南；本系统现有科目表并非完整企业准则科目表，建议仅作常见业务草案。"


def _line(side: str, code: str, note: str, sub_account_name: str = "") -> dict:
    return {"side": side, "account_code": code, "amount_basis": "manual",
            "sub_account_name": sub_account_name, "note": note}


# 历史凭证仅支持选取业务类别，不能证明所有企业适用同一科目或税务处理。
PRESETS = (
    ("overseas_admin_trip", "境外管理差旅垫付（人工核定本币）", "差旅服务", "buyer", "reimbursement",
     [_line("debit", "6602", "仅限已核定本期管理差旅费用", "差旅费"),
      _line("credit", "2241", "按实际垫付员工核对未付报销款")],
     "仅作手工建模参考。外文小票不能证明管理用途、员工垫付或可抵扣税额。",
     "核对出差审批、行程、原始凭据、员工支付记录、本币折算依据和报销审批。排除企业直接付款及已报销事项。"),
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


# 自动匹配只给出分录草案；账套自定义已批准规则优先，金额与业务事实仍由录入人确认。
# 对于未证明的用途、资本化、税额、跨期与金融工具，不生成自动规则。
_COMMON_EXPENSES = (
    ("software_subscription", "软件订阅", "软件服务", "6602", ("technology", "service", "trade", "manufacturing")),
    ("office_supplies", "办公用品", "办公用品", "6602", ()),
    ("audit_admin", "年度审计费", "审计服务", "6602", ()),
    ("accounting_admin", "代理记账费", "财务代理", "6602", ()),
    ("vehicle_admin", "公务车辆通行停车费", "公务用车", "6602", ()),
    ("hospitality_admin", "管理业务招待费", "业务招待", "6602", ()),
    ("property_fee", "物业管理费", "物业服务", "6602", ()),
    ("electricity_admin", "办公电费", "办公电费", "6602", ()),
    ("water_admin", "办公水费", "办公水费", "6602", ()),
    ("travel_admin", "管理差旅费", "差旅服务", "6602", ()),
    ("repair_admin", "办公维修费", "办公维修", "6602", ()),
    ("advertising_sales", "广告推广费", "广告推广", "6601", ()),
    ("logistics_sales", "销售运费", "销售运输", "6601", ("trade", "manufacturing")),
    ("bank_loan_interest", "借款利息", "借款利息", "6603", ()),
)
_COMMON_SUBACCOUNTS = {
    "审计服务": "审计费", "财务代理": "咨询费", "公务用车": "车辆费用",
    "业务招待": "业务招待费", "通讯服务": "邮电通讯费",
    "软件服务": "办公费", "办公用品": "办公费", "办公电费": "水电费",
    "办公水费": "水电费", "差旅服务": "差旅费", "广告推广": "广告宣传费",
    "销售运输": "运输费", "借款利息": "利息支出",
}


def _expense_packs():
    for slug, title, signal, account, industries in _COMMON_EXPENSES:
        for event, suffix, settlement in (("payment_confirmed", "已付款", "1002"),
                                          ("unpaid", "未付款", "2202")):
            # 已发生而未付款的利息属于应付利息，不能笼统挂应付账款。
            payable = "2232" if signal == "借款利息" and event == "unpaid" else settlement
            yield (f"pack_{slug}_{event}", f"{title}（{suffix}）", signal,
                   "buyer", event,
                   [_line("debit", account, "仅限已明确的本期用途和费用归属",
                          _COMMON_SUBACCOUNTS.get(signal, "")),
                    _line("credit", payable, "核对本次结算或应付明细")],
                   f"{title}在用途、期间及结算状态已证实时的常规起始分录。",
                   "核对发票、合同或账单、实际用途、所属期间及本次付款或应付证据。",
                   industries)


def _claim_packs():
    for slug, title, signal, account, industries in (
            *_COMMON_EXPENSES, ("telecom", "通讯费", "通讯服务", "6602", ())):
        if account != "6602":
            continue
        yield (f"pack_claim_{slug}", f"{title}（员工垫付）", signal, "buyer", "reimbursement",
               [_line("debit", account, "仅限本期管理用途", _COMMON_SUBACCOUNTS.get(signal, "")),
                _line("credit", "2241", "按员工核对待付余额")],
               "员工已垫付且尚未获偿的管理费用，付款核销另记。",
               "核对用途、期间、审批和员工垫付记录；排除已入账报销单，税额和税前扣除另核。",
               industries)


def _inventory_packs():
    for slug, title, signal, account, industries in (
        ("manufacturing_material", "生产原材料采购", "生产材料", "1403", ("manufacturing",)),
        ("sector_material", "行业原材料采购", "生产材料", "1403", ("construction", "agriculture", "hospitality", "energy")),
        ("sector_goods", "外购转售商品", "库存商品采购", "1405", ("hospitality", "manufacturing", "agriculture")),
        ("trade_merchandise", "外购库存商品", "库存商品采购", "1405", ("trade",)),
    ):
        for event, suffix, settlement in (
            ("inventory_received_paid", "验收入库且已付款", "1002"),
            ("inventory_received_unpaid", "验收入库尚未付款", "2202"),
        ):
            yield (f"pack_{slug}_{event}", f"{title}（{suffix}）", signal,
                   "buyer", event,
                   [_line("debit", account, "只含已验收入库的存货成本；进项税需单独核定"),
                    _line("credit", settlement, "核对付款或供应商往来")],
                   "采购发票、验收与结算状态均已核实时的存货主线草案。",
                   "核对采购合同、入库单、数量单价、发票税额、付款或应付记录；不含税额及运杂费分摊。",
                   industries)


def _bank_packs():
    for slug, title, signal, debit, credit, sub in (
        ("account_fee", "银行账户管理扣费", "银行账户管理费", "6603", "1002", "银行手续费"),
        ("transfer_fee", "银行转账扣费", "银行手续费", "6603", "1002", "银行手续费"),
        ("deposit_out", "支付可退押金", "支付可退押金", "1221", "1002", "押金及保证金"),
        ("deposit_in", "收取可退押金", "收取可退押金", "1002", "2241", "押金及保证金"),
        ("staff_return", "员工归还备用金", "员工归还备用金", "1002", "1221", "备用金"),
        ("capital", "股东实缴出资到账", "股东出资", "1002", "4001", ""),
        ("short_loan_in", "短期借款本金到账", "短期借款到账", "1002", "2001", ""),
        ("short_loan_out", "归还短期借款本金", "短期借款归还", "2001", "1002", ""),
        ("receivable_in", "客户应收账款回款", "客户回款", "1002", "1122", ""),
        ("payable_out", "供应商应付账款付款", "供应商付款", "2202", "1002", ""),
        ("payroll_out", "已计提工资发放", "工资发放", "2211", "1002", "工资"),
        ("tax_out", "已计提税费缴纳", "税费缴纳", "2221", "1002", ""),
        ("advance_out", "员工备用金借支", "备用金借支", "1221", "1002", "备用金"),
        ("claim_out", "已批准报销款支付", "报销款支付", "2241", "1002", ""),
    ):
        yield (f"pack_bank_{slug}", title, signal, "neutral", "bank_transaction_confirmed",
               [_line("debit", debit, "核对本次回单、合同或既有往来余额", sub if debit != "1002" else ""),
                _line("credit", credit, "核对本次银行流水和对方明细", sub if debit == "1002" else "")],
               "银行回单用途已核实且相关往来已存在时的主线分录草案。",
               "本次银行回单、银行流水、相关合同或决议及原往来凭证；税费和薪酬须核对明细。",
               ())


_SUPPORT = (
    ("pack_purchase_advance", "采购全额预付未交付", "采购预付", "buyer", "payment_confirmed",
     [_line("debit", "1123", "按供应商核对预付款"), _line("credit", "1002", "本次全额预付")],
     "以全额付款、尚未交付的采购合同或订单为基础，不确认费用。",
     "合同或订单、银行回单及未交付证明。部分付款、押金、既有应付不适用。", ()),
    ("pack_office_accrual", "办公用品领用暂估", "办公用品暂估", "buyer", "unpaid",
     [_line("debit", "6602", "本期办公用途", "办公费"), _line("credit", "2202", "应付供应商")],
     "本期办公耗材全部领用且确认不抵扣，按合同或订单暂估应付款。",
     "核对领用记录、期间及全额未付事实，发票到达后核对暂估，防止重复入账。", ()),
)

_TRANSACTION_CLEARING = (
    ('pack_channel_receipt_pending', '交易收款待核归属（暂记草稿）', '交易收款待核', 'neutral', 'bank_transaction_confirmed',
     [_line('debit', '1002', '按交易账户绑定实际资金科目'),
      _line('credit', '2241', '仅暂记，复核前核实实际客户/业务及会计归属', '暂收款项')],
     '资金到账证据不等同收入或履约证据。暂记草稿不确认收入和税额；归属未核实禁止复核过账。',
     '同企业验签资金流水、明确方向和唯一资金编号；复核前核实合同、订单、往来及应收/预收性质。', ()),
    ('pack_channel_payment_pending', '交易付款待核归属（暂记草稿）', '交易付款待核', 'neutral', 'bank_transaction_confirmed',
     [_line('debit', '1221', '仅暂记，复核前核实实际收款方/业务及会计归属', '代垫款项'),
      _line('credit', '1002', '按交易账户绑定实际资金科目')],
     '付款证据不等同费用、存货或可抵扣税额。暂记草稿不确认成本税额；归属未核实禁止复核过账。',
     '同企业验签资金流水、明确方向和唯一资金编号；复核前核实采购、预付、应付、报销及互转性质。', ()),
)
def _alipay_packs():
    def line(side,code,basis,sub=''):
        return dict(side=side,account_code=code,amount_basis=basis,sub_account_name=sub,note='仅支付宝已核企业资金；按实际纳税人身份、履约及原单税额生成待复核草稿')
    for slug,title,signal,role,event,lines,basis in (
      ('subscription_monthly','软件订阅分月履约收入','支付宝订阅分月收入','seller','service_fulfilled',[line('debit','2203','net'),line('credit','6001','net')],'收入准则第九、十一、十二、四十一条：SaaS持续使用权按服务进度按月确认，收款/开票不等于全部履约；原预收净额按实际服务天数直线分配并按自然月汇总，累计分币取整，已核税额不重复计入收入；未来月份禁止提前过账'),
      ('fee','支付服务费','支付宝手续费','neutral','payment_transaction_confirmed',[line('debit','6603','gross','手续费'),line('credit','1012','gross','支付宝')],'明确手续费支出，费用归属与票据税额另核；不混同银行账户手续费'),
      ('fee_refund','原订单手续费退回','支付宝手续费退回','neutral','payment_transaction_confirmed',[line('debit','1012','gross','支付宝'),line('credit','6603','gross','手续费')],'手续费退回按唯一原扣费及累计限额逆向，不当作销售收入'),
      ('interest','支付账户结息','支付宝利息','neutral','payment_transaction_confirmed',[line('debit','1012','gross','支付宝'),line('credit','6603','gross','利息收入')],'明确支付账户结息收入，不把其他收款当利息'),
      ('sale','本期销售收款待复核','支付宝销售','seller','service_fulfilled',[line('debit','1012','gross','支付宝'),line('credit','6001','net'),line('credit','2221','tax','应交增值税')],'含税价拆分净收入及增值税；1%仅在适用期间和小规模适用业务预填，实际发票优先，履约与免税事项需复核'),
      ('advance','订阅预收待履约','支付宝订阅预收','seller','payment_confirmed',[line('debit','1012','gross','支付宝'),line('credit','2203','gross')],'订阅期间尚未履约先记预收；企业准则按实际合同负债科目核对，不因到账确认全部收入'),
      ('advance_invoice','已开票订阅预收','支付宝开票预收','seller','invoice_only',[line('debit','1012','gross','支付宝'),line('credit','2203','net'),line('credit','2221','tax','应交增值税')],'有正式发票纳税事实但服务尚未履约，按已核税额与剩余义务分开，不提前确认收入'),
      ('refund','原订单销售退款','支付宝退款','neutral','payment_transaction_confirmed',[line('debit','6001','net'),line('debit','2221','tax','应交增值税'),line('credit','1012','gross','支付宝')],'按唯一已过账原交易的原收入和税额、累计未冲余额分摊；已开票须核红字依据，不按当前税率重算原退款'),
      ('advance_refund','原订单预收退款','支付宝预收退款','neutral','payment_transaction_confirmed',[line('debit','2203','gross'),line('credit','1012','gross','支付宝')],'按唯一已过账原交易预收余额反冲，后续履约/其他核销须先核剩余义务'),
    ):
        yield ('pack_alipay_'+slug,title+'（支付宝）',signal,role,event,lines,basis,'本企业完整交易号/商户订单号、原始账务响应及官方账单；销售/税额/退款另核履约、发票和原单余额。',())


PACK_PRESETS = _SUPPORT + tuple(_expense_packs()) + tuple(_inventory_packs()) + tuple(_bank_packs()) + tuple(_claim_packs()) + _TRANSACTION_CLEARING + tuple(_alipay_packs())
AUTO_LEGACY = {
    "bank_account_fee", "bank_transfer_fee", "server_rent_paid", "server_rent_unpaid",
    "telecom_paid", "telecom_unpaid", "office_rent_paid", "office_rent_unpaid",
    "fuel_reimbursement", "bank_interest_received",
}


def seed_financial_rule_presets(db) -> None:
    """系统目录幂等补齐；现有 13 条历史示例不改内容。"""
    existing = {row.code: row for row in db.scalars(select(FinancialRulePreset)).all()}
    for code, name, signal, role, event, lines, rationale, evidence in PRESETS:
        if code in existing:
            continue
        db.add(FinancialRulePreset(code=code, name=name, signal=signal, role=role,
                                   event=event, lines=lines, rationale=rationale,
                                   required_evidence=evidence, source_note=SOURCE,
                                   standard="small", industries=[], pack_version=PACK_VERSION,
                                   auto_apply=code in AUTO_LEGACY))
    # 企业准则仅复用常规费用、结息等场景，租赁须先确认费用化条件。
    for code, name, signal, role, event, lines, rationale, evidence in PRESETS:
        key = "e_" + code
        if code not in AUTO_LEGACY or key in existing:
            continue
        if "租赁" in signal:
            # 企业租赁可能涉及使用权资产，作为手选模板，禁止自动费用化。
            evidence += "核实是否符合短期或低价值租赁简化处理及企业政策。"
        sub = {"通讯服务": "邮电通讯费", "银行手续费": "银行手续费",
               "银行账户管理费": "银行手续费", "银行利息": "利息收入",
               "车辆燃油": "车辆费用"}.get(signal, "")
        mapped = [dict(line, sub_account_name=sub) if line["account_code"] in {"6602", "6603"}
                  else line for line in lines]
        db.add(FinancialRulePreset(code=key, name=name, signal=signal, role=role, event=event,
                                   lines=mapped, rationale=rationale, required_evidence=evidence,
                                   source_note=SOURCE_ENTERPRISE, standard="enterprise", industries=[],
                                   pack_version=PACK_VERSION, auto_apply="租赁" not in signal))
    # 旧安装已有历史模板时只补系统元数据，不覆盖展示过的分录文本。
    for code in AUTO_LEGACY:
        if code in existing and existing[code].pack_version in {"2026.12.1", PACK_VERSION}:
            existing[code].auto_apply = True
    for code, name, signal, role, event, lines, rationale, evidence, industries in PACK_PRESETS:
        for standard in ("small", "enterprise"):
            key = f"{'s' if standard == 'small' else 'e'}_{code}"
            if key in existing:
                continue
            db.add(FinancialRulePreset(code=key, name=name, signal=signal, role=role,
                                       event=event, lines=[dict(line,account_code='2205') if standard=='enterprise' and code.startswith('pack_alipay_') and line['account_code']=='2203' else line for line in lines], rationale=rationale,
                                       required_evidence=evidence,
                                       source_note=SOURCE if standard == "small" else SOURCE_ENTERPRISE,
                                       standard=standard, industries=list(industries),
                                       pack_version=PACK_VERSION, auto_apply=True))
