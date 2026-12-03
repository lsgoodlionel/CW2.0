"""A107012 账表核对。阈值只针对已按研发辅助账归集的合格支出。"""
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")


def other_limit(values):
    base = sum(values[line] for line in ("3", "7", "16", "19", "23"))
    return max(Decimal(0), min(values["28"], (base / 9).quantize(CENT, rounding=ROUND_HALF_UP)))


def overseas_limit(values):
    domestic = values["2"] + values["36"] * Decimal("0.8")
    cap = min(values["37"] * Decimal("0.8"), domestic * 2 / 3)
    return max(Decimal(0), cap.quantize(CENT, rounding=ROUND_HALF_UP))


def evaluate(year, values, book, industry=""):
    def value(line):
        return values.get(line, Decimal(0))

    if not book and not any(amount for line, amount in values.items() if line != "50"):
        return []
    findings = []

    def check(name, passed, finding, method, page, doc="rd_guide", failure="有差异"):
        findings.append(dict(rule=name, status="通过" if passed else failure, finding=finding,
                             method=method, document_id=doc, page=page))

    if year >= 2021:
        allowed = other_limit(values)
        check("其他相关费用年度限额", 0 <= value("34") <= allowed,
              f"第34行 {value('34'):.2f}，以归集明细测算上限 {allowed:.2f}",
              "年度全部项目五类合格支出×10%÷90%，与其他费用实际发生额取小。核对项目辅助账。", 24)
    if value("37") or value("38"):
        cap = overseas_limit(values)
        check("委托境外机构研发", 0 <= value("38") <= cap,
              f"第38行 {value('38'):.2f}，按已填境内及委托金额估算上限 {cap:.2f}",
              "境外机构实付×80%与境内合格研发额×2/3取小。核实境内合格基数、合同登记和支付记录。", 25)
    if value("39"):
        check("境外个人委托", False, f"境外个人费用 {value('39'):.2f} 已单列",
              "第39行不进入第40行，核实受托方身份及其费用未混入境外机构。", 25, failure="待核验")
    check("费用化和资本化分配", value("40") == value("41") + value("42"),
          f"年度小计 {value('40'):.2f}，费用化与资本化合计 {value('41')+value('42'):.2f}",
          "用项目辅助账逐项分配第40行，核对资本化时点、资产台账及摊销起始月份。", 31)
    if book or value("41"):
        check("费用化支出账表对照", book == value("41"),
              f"账簿明确研发费用净额 {book:.2f}，第41行 {value('41'):.2f}",
              "按已过账研发费用、管理费用明确研发明细对照。差异可能来自非合格支出、委托折算或自定义明细，核对项目台账。", 1,
              "rd_finance", "待解释")
    check("研发项目辅助账", value("1") > 0 and value("1") == value("1").to_integral_value(),
          f"申报项目数量 {value('1')}", "按项目清单核对年度、项目数和费用分配依据。", 35)
    ratio = value("50")
    sectors = ("烟草制造", "住宿", "餐饮", "批发", "零售", "房地产", "租赁", "商务服务", "娱乐")
    if any(sector in industry for sector in sectors):
        check("行业适用范围", False, f"登记行业“{industry}”涉及负面清单用语",
              "按实际主营业务分类，核对相关主营业务收入是否超过收入总额减除不征税收入及投资收益后余额的50%。",
              17, failure="待核验")
    check("适用比例与企业资格", False, f"本年采用加计比例 {ratio:.0%}",
          "核对所属年度、主营行业与活动资格。2023至2027年符合专门条件的集成电路或工业母机企业可采用120%。",
          1 if ratio == Decimal("1.2") else 4,
          "rd_special" if ratio == Decimal("1.2") else "rd_guide",
          "比例异常" if year >= 2023 and ratio not in (0,1,Decimal("1.2")) else "待核验")
    return findings
