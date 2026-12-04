"""一般企业单体核对表，财会〔2019〕6号附件2。"""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from io import BytesIO
from itertools import groupby

from openpyxl import Workbook
from sqlalchemy import select

from . import models

ZERO = Decimal(0)
# 财会〔2019〕6号附件2，非金融企业单体账面归集。重分类与结转需另核。
_ITEMS = {
    "asset": {"货币资金": "库存现金 库存资金 银行存款 其他货币资金",
              "固定资产": "固定资产 累计折旧 固定资产减值准备 固定资产清理",
              "在建工程": "在建工程 工程物资 在建工程减值准备 工程物资减值准备",
              "无形资产": "无形资产 无形资产减值准备 累计摊销",
              "存货": "原材料 库存商品 发出商品 周转材料 在途物资 存货跌价准备 委托加工物资",
              "使用权资产": "使用权资产 使用权资产累计折旧 使用权资产减值准备"},
    "liability": {"其他应付款": "其他应付款 应付利息 应付股利",
                  "长期应付款": "长期应付款 未确认融资费用 专项应付款"},
    "equity": {"实收资本（或股本）": "实收资本 股本"},
    "profit": {"营业收入": "主营业务收入 其他业务收入",
               "营业成本": "主营业务成本 其他业务成本 其他业务支出",
               "税金及附加": "营业税金及附加 税金及附加"},
}
for _category, _names in {
    "asset": "应收账款 应收票据 合同资产 债权投资 其他债权投资 其他权益工具投资 长期待摊费用 商誉",
    "liability": "短期借款 长期借款 应付账款 应付票据 应交税费 应付职工薪酬 合同负债 租赁负债 递延收益 预计负债",
    "equity": "资本公积 盈余公积 专项储备 其他综合收益",
    "profit": "销售费用 管理费用 财务费用 研发费用 其他收益 投资收益 信用减值损失 资产减值损失 营业外收入 营业外支出 所得税费用",
}.items():
    _ITEMS[_category].update({name: name for name in _names.split()})


GROUPS = {
    "流动资产": "货币资金 交易性金融资产 衍生金融资产 应收票据 应收账款 应收款项融资 预付款项 其他应收款 存货 合同资产 持有待售资产 一年内到期的非流动资产 其他流动资产",
    "非流动资产": "债权投资 其他债权投资 长期应收款 长期股权投资 其他权益工具投资 其他非流动金融资产 投资性房地产 固定资产 在建工程 生产性生物资产 油气资产 使用权资产 无形资产 开发支出 商誉 长期待摊费用 递延所得税资产 其他非流动资产",
    "流动负债": "短期借款 交易性金融负债 衍生金融负债 应付票据 应付账款 预收款项 合同负债 应付职工薪酬 应交税费 其他应付款 持有待售负债 一年内到期的非流动负债 其他流动负债",
    "非流动负债": "长期借款 应付债券 租赁负债 长期应付款 预计负债 递延收益 递延所得税负债 其他非流动负债",
    "所有者权益": "实收资本（或股本） 其他权益工具 资本公积 库存股 其他综合收益 专项储备 盈余公积 未分配利润",
}
PL = ("营业收入 营业成本 税金及附加 销售费用 管理费用 研发费用 财务费用 其中：利息费用 其中：利息收入 "
      "其他收益 投资收益 净敞口套期收益 公允价值变动收益 信用减值损失 资产减值损失 资产处置收益 "
      "营业利润 营业外收入 营业外支出 利润总额 所得税费用 净利润").split()
EXPENSES = set("营业成本 税金及附加 销售费用 管理费用 研发费用 财务费用 营业外支出 所得税费用".split())
for group, labels in GROUPS.items():
    category = "asset" if "资产" in group else "liability" if "负债" in group else "equity"
    for label in labels.split():
        _ITEMS[category].setdefault(label, label)
_ITEMS["asset"].update({"预付款项":"预付账款 预付款项", "其他应收款":"其他应收款 应收利息 应收股利",
                         "长期股权投资":"长期股权投资 长期股权投资减值准备",
                         "合同资产":"合同资产 合同资产减值准备", "长期应收款":"长期应收款 未实现融资收益"})
_ITEMS["asset"]["存货"] += " 材料采购 材料成本差异 商品进销差价 包装物及低值易耗品 消耗性生物资产"
_ITEMS["asset"]["存货"] += " 消耗性生物资产跌价准备"
_ITEMS["asset"]["生产性生物资产"] = "生产性生物资产 生产性生物资产累计折旧 生产性生物资产减值准备"
_ITEMS["asset"]["投资性房地产"] = "投资性房地产 投资性房地产累计折旧 投资性房地产累计摊销 投资性房地产减值准备"
_ITEMS["asset"]["油气资产"] = "油气资产 累计折耗 油气资产累计折耗 油气资产减值准备"
_ITEMS["asset"]["持有待售资产"] = "持有待售资产 持有待售资产减值准备"
_ITEMS["liability"].update({"预收款项":"预收款项 预收账款", "应付债券":"应付债券 长期债券"})
_ITEMS["equity"]["未分配利润"] = "本年利润 利润分配 未分配利润"
_ITEMS["cost"] = {"存货":"生产成本 制造费用 劳务成本"}
_ITEMS["profit"].update({"公允价值变动收益":"公允价值变动损益", "资产处置收益":"资产处置损益 资产处置收益",
                          "净敞口套期收益":"净敞口套期损益"})
INDEX = {(category, name): label for category, mapping in _ITEMS.items()
         for label, names in mapping.items() for name in names.split()}

# 一笔回单有多个不同现金用途时不猜分摊。金额待分类并列凭证 ID。
FLOW = {
    "经营": {
        "销售商品、提供劳务收到的现金": (1, "营业收入 应收账款 应收票据 合同负债 预收款项"),
        "收到的税费返还": (1, ""),
        "收到其他与经营活动有关的现金": (1, ""),
        "购买商品、接受劳务支付的现金": (-1, "存货 营业成本"),
        "支付给职工以及为职工支付的现金": (-1, "应付职工薪酬"),
        "支付的各项税费": (-1, "应交税费 税金及附加"),
        "支付其他与经营活动有关的现金": (-1, "销售费用 管理费用"),
    },
    "投资": {
        "收回投资收到的现金": (1, "债权投资 长期股权投资"),
        "取得投资收益收到的现金": (1, "投资收益"),
        "处置固定资产、无形资产和其他长期资产收回的现金净额": (1, "固定资产 无形资产 生产性生物资产 投资性房地产 油气资产"),
        "处置子公司及其他营业单位收到的现金净额": (1, ""),
        "收到其他与投资活动有关的现金": (1, ""),
        "购建固定资产、无形资产和其他长期资产支付的现金": (-1, "固定资产 无形资产 在建工程 生产性生物资产 投资性房地产 油气资产"),
        "投资支付的现金": (-1, "长期股权投资 债权投资"),
        "取得子公司及其他营业单位支付的现金净额": (-1, ""),
        "支付其他与投资活动有关的现金": (-1, ""),
    },
    "筹资": {
        "吸收投资收到的现金": (1, "实收资本（或股本）"),
        "取得借款收到的现金": (1, "短期借款 长期借款"),
        "收到其他与筹资活动有关的现金": (1, ""),
        "偿还债务支付的现金": (-1, "短期借款 长期借款"),
        "分配股利、利润或偿付利息支付的现金": (-1, ""),
        "支付其他与筹资活动有关的现金": (-1, ""),
    },
}
CASH_INDEX = {(side, label): key for group in FLOW.values() for key, (side, names) in group.items()
              for label in names.split()}


def _balance(balances):
    table = {}
    for group, labels in GROUPS.items():
        for label in labels.split():
            table[label] = balances[label] * (1 if "资产" in group or label == "库存股" else -1)
        table[group+"合计"] = sum(table[k] * (-1 if k == "库存股" else 1) for k in labels.split())
    table["资产总计"] = table["流动资产合计"] + table["非流动资产合计"]
    table["负债合计"] = table["流动负债合计"] + table["非流动负债合计"]
    table["负债和所有者权益总计"] = table["负债合计"] + table["所有者权益合计"]
    return table


def _profit(income):
    values = {k: income[k] * (1 if k in EXPENSES or k == "其中：利息费用" else -1) for k in PL}
    values["营业利润"] = -sum(income[k] for k in PL[:PL.index("营业利润")] if not k.startswith("其中"))
    values["利润总额"] = values["营业利润"] + values["营业外收入"] - values["营业外支出"]
    values["净利润"] = values["利润总额"] - values["所得税费用"]
    return values


def _flow(flows, start, end):
    values = {}
    net = ZERO
    for group, labels in FLOW.items():
        for sign, direction in ((1, "流入"), (-1, "流出")):
            items = {key: flows[key] for key, (side, _) in labels.items() if side == sign}
            values.update(items)
            values[group+"活动"+direction+"小计"] = sum(items.values())
        total = sum(values[key]*side for key, (side, _) in labels.items())
        values[group+"活动产生的现金流量净额"] = total
        net += total
    values.update({"已分类净增加额": net, "期初货币资金": start, "期末货币资金": end,
                   "未分类净额（含汇率等影响）": end-start-net})
    return values


def _period(db, tenant, end, issues):
    start = date(end.year, 1, 1)
    opening, closing, income, flows, equity = [defaultdict(Decimal) for _ in range(5)]
    ap_open, ap_close = defaultdict(Decimal), defaultdict(Decimal)
    contract_open, contract_close = defaultdict(Decimal), defaultdict(Decimal)
    sources = defaultdict(set)
    v, e, a = models.Voucher, models.VoucherEntry, models.Account
    query = (select(v.id, v.voucher_date, v.customer_id, e.sub_account_id, e.sub_account, e.debit, e.credit, a.code, a.name, a.category)
             .select_from(v).join(e, v.id == e.voucher_id).join(a, a.id == e.account_id)
             .where(v.tenant_id == tenant, e.tenant_id == tenant, a.tenant_id == tenant,
                    v.status == "posted", v.voucher_date <= end).order_by(v.id))
    for ident, batch in groupby(db.execute(query), lambda row: row.id):
        rows = list(batch)
        current = rows[0].voucher_date >= start
        # 仅剔除全部由损益科目与本年利润组成的结转凭证。
        has_transfer = any(r.name == "本年利润" and r.category == "equity" for r in rows)
        transfer = has_transfer and all(r.name == "本年利润" or r.category == "profit" for r in rows)
        if current and has_transfer and not transfer and any(r.category == "profit" for r in rows):
            issues.add(f"凭证 #{ident} 含混合损益结转，未从利润表剔除")
        money, others = [], []
        if sum(r.debit-r.credit for r in rows):
            issues.add(f"凭证 #{ident} 借贷不平")
        for row in rows:
            delta = row.debit - row.credit
            item = INDEX.get((row.category, row.name))
            contract_settlement=row.category=='asset' and row.name=='合同结算'
            if contract_settlement:item='合同资产'
            if row.category in {'asset','cost'} and row.name=='合同履约成本':
                item='其他非流动资产' if row.sub_account=='一年以上且超过正常营业周期' else '存货'
                if row.sub_account not in {'一年内','正常营业周期内','一年以上且超过正常营业周期'}:
                    issues.add(f'{row.code} 合同履约成本回收周期待核对，暂列存货工作底稿，不作为已完成流动性判断')
            if row.category == "cost" and row.name == "研发支出" and row.sub_account == "资本化支出":
                item = "开发支出"
            if not item:
                issues.add(f"未分配科目 {row.code} {row.name}")
            if item:
                sources[item].add(row.code+' '+row.name)
            if item == "货币资金":
                money.append(delta)
            else:
                # 合同结算/履约成本的余额项目不能唯一说明收付款性质，保留现金流例外。
                others.append((None if contract_settlement or row.name=='合同履约成本' else item, delta))
            if row.category == "profit" and item:
                if current and not transfer:
                    if item == "管理费用" and row.sub_account == "研发费用":
                        item = "研发费用"
                    income[item] += delta
                    if item == "财务费用" and row.sub_account in {"利息收入", "利息支出"}:
                        income["其中：利息收入" if row.sub_account == "利息收入" else "其中：利息费用"] += delta
                item = "未分配利润"
            elif row.category == "equity" and current and not transfer and item:
                equity[item] -= delta
            if contract_settlement:
                detail=(row.code,row.sub_account_id or row.sub_account,row.customer_id)
                if not detail[1]:
                    issues.add(f'{row.code} 合同结算缺合同明细，禁止不同合同净额抵销')
                    detail=(row.code,'unknown-voucher-'+str(ident),row.customer_id)
                contract_close[detail]+=delta
                if not current:contract_open[detail]+=delta
                sources['合同资产'].add(row.code+' '+row.name);sources['合同负债'].add(row.code+' '+row.name)
            elif item in {"应付账款", "预付款项"}:
                detail = (row.code, row.sub_account_id or row.sub_account, row.customer_id)
                if not detail[1] and not detail[2]:
                    issues.add(f"{row.code} 存在无往来单位及明细的分录，核对应付预付重分类")
                ap_close[detail] += delta
                if not current:
                    ap_open[detail] += delta
            elif item:
                closing[item] += delta
                if not current:
                    opening[item] += delta
        if current and money and others:
            amount = sum(money)
            sign = 1 if amount > 0 else -1
            labels = {CASH_INDEX.get((sign, key)) for key, _ in others}
            if (len(labels) == 1 and None not in labels and all(x*sign > 0 for x in money)
                    and all(x*sign < 0 for _, x in others)):
                flow_item=labels.pop()
                flows[flow_item] += abs(amount)
                sources[flow_item].update(r.code+' '+r.name for r in rows)
            else:
                issues.add(f"凭证 #{ident} 现金流待分类，净额 {amount:.2f}")
    for details, balances in ((ap_open, opening), (ap_close, closing)):
        for amount in details.values():
            balances["应付账款" if amount < 0 else "预付款项"] += amount
    for details, balances in ((contract_open,opening),(contract_close,closing)):
        for amount in details.values():balances['合同负债' if amount<0 else '合同资产']+=amount
    before, after = _balance(opening), _balance(closing)
    profit = _profit(income)
    cf = _flow(flows, before["货币资金"], after["货币资金"])
    movement = {"上年末所有者权益": before["所有者权益合计"], "净利润": profit["净利润"]}
    for item in GROUPS["所有者权益"].split():
        movement[item+"变动（除损益结转）"] = equity[item]
    expected = sum(movement.values())
    movement["本期变动合计"] = expected - before["所有者权益合计"]
    movement["期末所有者权益"] = after["所有者权益合计"]
    checks = {
        "期初资产与负债权益差额": before["资产总计"]-before["负债和所有者权益总计"],
        "期末资产与负债权益差额": after["资产总计"]-after["负债和所有者权益总计"],
        "现金变动与已分类现金流差额": after["货币资金"]-before["货币资金"]-cf["已分类净增加额"],
        "权益变动与净利润及其他权益变动差额": after["所有者权益合计"]-expected,
    }
    return before, after, profit, cf, movement, checks, sources


def build(db, company, period, applicability=None):
    issues = set()
    current = _period(db, company.tenant_id, period.cur_end, issues)
    previous = _period(db, company.tenant_id, period.prev_end, issues)
    sheets = []
    def explain(index, item):
        if index==1:
            if item in {'生产性生物资产','投资性房地产','油气资产','固定资产','无形资产','存货'}:
                return '原值＋其他组成项目借方净额－累计折旧/摊销/折耗－减值/跌价准备'
            return '按科目借贷净额归集并转换列报方向，分组合计为组成项目之和'
        if index==2:
            return {'营业利润':'营业收入－营业成本－税金及附加－期间费用＋其他收益及各项净损益',
                    '利润总额':'营业利润＋营业外收入－营业外支出',
                    '净利润':'利润总额－所得税费用'}.get(item,'本年已过账损益发生额，剔除独立本年利润结转，按项目列报方向折算')
        if index==3:return '按已过账现金分录与唯一对方用途分类，流入减流出；未唯一分类金额另列差额'
        if index==4:return '期初权益＋净利润＋除损益结转外的权益科目净变动，与期末权益核对'
        return '按项目名称所示两侧金额作差，零值仅表示该项勾稽一致'
    def account_sources(index,item):
        keys=[item]
        if index==1:
            if item.endswith('合计') and item[:-2] in GROUPS:keys=GROUPS[item[:-2]].split()
            elif item in {'资产总计','负债合计','负债和所有者权益总计'}:
                keys=[label for group,labels in GROUPS.items() for label in labels.split()
                      if (item=='资产总计' and '资产' in group) or (item=='负债合计' and '负债' in group)
                      or (item=='负债和所有者权益总计' and '资产' not in group)]
            elif item=='未分配利润':keys=[item,*PL]
        elif index==2 and item in {'营业利润','利润总额','净利润'}:keys=list(PL)
        elif index>=4:keys=list(PL)+GROUPS['所有者权益'].split()
        elif index==3 and ('小计' in item or '净额' in item or '净增加额' in item):
            keys=[label for group in FLOW.values() for label in group]
        return sorted(set().union(*(current[6].get(k,set())|previous[6].get(k,set()) for k in keys)))
    for i, title in enumerate(("资产负债表", "利润表", "现金流量表", "所有者权益变动表", "勾稽差额"), 1):
        other = current[0] if i == 1 else previous[i]
        sheets.append(dict(title=title, labels=["期末", "上年末"] if i == 1 else ["本年累计", "上年同期累计"],
                           rows=[dict(item=k, current=str(v), previous=str(other[k]),
                                      source_accounts=account_sources(i,k), formula=explain(i,k),
                                      basis='财会〔2019〕6号附件2')
                                 for k, v in current[i].items()]))
    notes = [
        "财会〔2019〕6号附件2，一般非金融企业单体核对表。仅适用于已执行新金融、收入及租赁准则且尚未执行财会〔2026〕11号的企业。",
        "仅累计已过账凭证，期初须已在账内体现。金额单位元。未分配科目不计入，零值可能表示缺少账务数据。",
        "应付与预付按科目、明细及往来单位拆借贷余额。其余按总账净额，库存股列正数扣减。请核对往来明细重分类、流动性、同合同抵销、减值及成本结转。",
        "损益排除与本年利润的独立结转凭证。现金流按对方科目建议，须核对受限资金、现金等价物、汇率及未分类流水。",
        "权益变动按科目净变动汇总。会计政策、追溯调整、综合收益、利润分配、每股收益、关联方与承诺事项须另补披露。",
        "附注为编制说明。勾稽差额为零不代表财务签收，不可直接对外报送。",
    ]
    if period.year >= 2027:
        notes.insert(0, "新列报准则已分批生效，请先核对企业上市状态、执行年度和比较期调整。")
    return dict(company=company.name, period=period.label, sheets=sheets, notes=notes, issues=sorted(issues),
                applicability=applicability)


def workbook(data):
    book = Workbook()
    guide = book.active
    guide.title = "附注与待核对"
    applicability=data.get('applicability') or {}
    disclosures=['须补充披露 '+s for s in applicability.get('required_disclosures',[])]
    sources=[s['title']+' '+s['url'] for s in applicability.get('sources',[])]
    for text in [data["company"], data["period"], *data["notes"], *data["issues"],*disclosures,*sources]:
        guide.append([text])
        guide.cell(guide.max_row, 1).data_type = "s"
    guide.column_dimensions["A"].width = 150
    for sheet in data["sheets"]:
        ws = book.create_sheet(sheet["title"])
        ws.append([sheet["title"]+" · 核对版", data["period"], "元"])
        ws.append(["项目", *sheet["labels"], "来源科目", "计算说明", "依据"])
        for row in sheet["rows"]:
            ws.append([row["item"], Decimal(row["current"]), Decimal(row["previous"]),
                       '、'.join(row.get('source_accounts',[])), row.get('formula',''),row.get('basis','')])
            for cell in ws[ws.max_row][1:3]:
                cell.number_format = "#,##0.00"
            for cell in ws[ws.max_row][3:]:cell.data_type='s'
        ws.freeze_panes = "B3"
        for col, width in (("A", 62), ("B", 26), ("C", 26), ("D",65), ("E",55), ("F",30)):
            ws.column_dimensions[col].width = width
    out = BytesIO()
    book.save(out)
    return out.getvalue()
