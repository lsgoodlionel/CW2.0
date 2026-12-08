"""财务报表 API:科目汇总表、利润表、资产负债表、首页概览。

均为基于凭证分录的实时聚合,不做月末结转。
"""
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import quote
from typing import Literal

from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from ..database import get_db
from .. import enterprise_reports
from .. import models, reports_cn, report_excel, report_pdf, tax_reconcile
from ..schemas_read import DashboardOut, OfficialReportsOut, TrialBalanceOut
from ..voucher_attachments import count_missing_attachment_vouchers
from ..tenant import get_current_tenant

router = APIRouter(prefix="/api/reports", tags=["reports"])

ZERO = Decimal("0")
REPORT_TYPES = {"month", "quarter", "year"}


def _require_small_enterprise_report(db: Session) -> None:
    """会小企 01/02/03 不能作为企业准则正式报表交付。"""
    tenant_id = get_current_tenant() or 1
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant_id).limit(1))
    if company and company.accounting_standard == "企业会计准则":
        raise HTTPException(409, "当前企业执行企业会计准则；会小企报表模板尚未适配，不能按小企业格式生成正式报表")


def _resolve_period(report_type: str, year: int, month: int | None,
                    quarter: int | None) -> reports_cn.Period:
    if report_type not in REPORT_TYPES:
        raise HTTPException(status_code=400, detail="report_type 必须是 month/quarter/year")
    if report_type == "month" and not (month and 1 <= month <= 12):
        raise HTTPException(status_code=400, detail="月报需提供 1-12 的 month")
    if report_type == "quarter" and not (quarter and 1 <= quarter <= 4):
        raise HTTPException(status_code=400, detail="季报需提供 1-4 的 quarter")
    return reports_cn.build_period(report_type, year, month, quarter)


@router.get("/official", response_model=OfficialReportsOut)
def official_reports(
    report_type: str = Query("month"),
    year: int = Query(...),
    month: int | None = None,
    quarter: int | None = None,
    db: Session = Depends(get_db),
):
    """三张官方报表(会小企01/02/03)的结构化数据,供页面展示。"""
    _require_small_enterprise_report(db)
    period = _resolve_period(report_type, year, month, quarter)
    reports_cn.require_mapping(db, period.cur_end)
    return {
        "period": {"label": period.label, "report_type": period.report_type,
                   "start": period.cur_start.isoformat(),
                   "end": period.cur_end.isoformat()},
        "balance_sheet": reports_cn.balance_sheet(db, period),
        "income": reports_cn.income_statement(db, period),
        "cashflow": reports_cn.cashflow_statement(db, period),
    }


@router.get("/export-excel")
def export_excel(
    report_type: str = Query("month"),
    year: int = Query(...),
    month: int | None = None,
    quarter: int | None = None,
    db: Session = Depends(get_db),
):
    """按会小企模板一键导出年报/季报/月报 Excel。"""
    _require_small_enterprise_report(db)
    period = _resolve_period(report_type, year, month, quarter)
    reports_cn.require_mapping(db, period.cur_end)
    content = report_excel.build_report_workbook(db, period)
    fname = f"财务报表-{period.label}.xls"
    return StreamingResponse(
        iter([content]),
        media_type="application/vnd.ms-excel",
        headers={"Content-Disposition":
                 f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.get("/export-pdf")
def export_report_pdf(
    report_type: str = Query("month"), year: int = Query(...),
    month: int | None = None, quarter: int | None = None,
    orientation: str = Query("auto"), preview: bool = False,
    db: Session = Depends(get_db),
):
    if orientation not in ("auto", "portrait", "landscape"):
        raise HTTPException(status_code=400, detail="纸张方向须为自动、纵向或横向")
    _require_small_enterprise_report(db)
    period = _resolve_period(report_type, year, month, quarter)
    reports_cn.require_mapping(db, period.cur_end)
    content = report_pdf.build_report_pdf(db, period, orientation)
    disposition = "inline" if preview else "attachment"
    fname = f"财务报表-{period.label}.pdf"
    return StreamingResponse(iter([content]), media_type="application/pdf",
        headers={"Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(fname)}"})


def _sum_by_account(db: Session, start: date | None, end: date | None):
    """返回 {account_id: (debit_sum, credit_sum)},按日期区间过滤。"""
    stmt = (
        select(
            models.VoucherEntry.account_id,
            func.coalesce(func.sum(models.VoucherEntry.debit), 0),
            func.coalesce(func.sum(models.VoucherEntry.credit), 0),
        )
        .join(models.Voucher, models.Voucher.id == models.VoucherEntry.voucher_id)
        .where(models.Voucher.status == "posted")   # 科目汇总仅统计已过账凭证
        .group_by(models.VoucherEntry.account_id)
    )
    if start:
        stmt = stmt.where(models.Voucher.voucher_date >= start)
    if end:
        stmt = stmt.where(models.Voucher.voucher_date <= end)
    return {
        acc_id: (Decimal(d), Decimal(c))
        for acc_id, d, c in db.execute(stmt).all()
    }


@router.get("/trial-balance", response_model=TrialBalanceOut)
def trial_balance(
    start: date | None = None,
    end: date | None = None,
    db: Session = Depends(get_db),
):
    """科目汇总表:每个发生过业务的科目的借/贷方发生额与净额。"""
    sums = _sum_by_account(db, start, end)
    accounts = {a.id: a for a in db.scalars(select(models.Account)).all()}
    rows = []
    total_debit = total_credit = ZERO
    for acc_id, (debit, credit) in sums.items():
        acc = accounts.get(acc_id)
        if acc is None:
            continue
        balance = debit - credit if acc.direction == "debit" else credit - debit
        rows.append({
            "code": acc.code, "name": acc.name, "category": acc.category,
            "direction": acc.direction,
            "debit": float(debit), "credit": float(credit),
            "balance": float(balance),
        })
        total_debit += debit
        total_credit += credit
    rows.sort(key=lambda r: r["code"])
    return {
        "rows": rows,
        "total_debit": float(total_debit),
        "total_credit": float(total_credit),
        "balanced": total_debit == total_credit,
    }


# 利润表科目映射(损益类)
_INCOME_LINES = [
    ("main_revenue", "一、营业收入", ["6001", "6051"], "credit"),
    ("main_cost", "减:营业成本", ["6401", "6402"], "debit"),
    ("tax_surcharge", "税金及附加", ["6403"], "debit"),
    ("sell_expense", "销售费用", ["6601"], "debit"),
    ("admin_expense", "管理费用", ["6602"], "debit"),
    ("fin_expense", "财务费用", ["6603"], "debit"),
    ("impairment", "资产减值损失", ["6701"], "debit"),
    ("fair_value", "加:公允价值变动收益", ["6101"], "credit"),
    ("invest_income", "投资收益", ["6111"], "credit"),
    ("non_op_income", "加:营业外收入", ["6301"], "credit"),
    ("non_op_expense", "减:营业外支出", ["6711"], "debit"),
    ("income_tax", "减:所得税费用", ["6801"], "debit"),
]


@router.get("/income")
def income_statement(
    start: date | None = None,
    end: date | None = None,
    db: Session = Depends(get_db),
):
    """利润表(会企02 简版)。"""
    reports_cn.require_mapping(db, end or date.max)
    balances = reports_cn.Balances(reports_cn._movement(db, start or date.min, end or date.max))

    def amount(codes: list[str], direction: str) -> Decimal:
        return balances.net_credit(*codes) if direction == "credit" else balances.net_debit(*codes)

    vals = {key: amount(codes, d) for key, _, codes, d in _INCOME_LINES}
    lines = [
        {"key": key, "label": label, "amount": float(vals[key])}
        for key, label, _, _ in _INCOME_LINES
    ]

    operating_profit = (
        vals["main_revenue"] - vals["main_cost"] - vals["tax_surcharge"]
        - vals["sell_expense"] - vals["admin_expense"] - vals["fin_expense"]
        - vals["impairment"] + vals["fair_value"] + vals["invest_income"]
    )
    total_profit = operating_profit + vals["non_op_income"] - vals["non_op_expense"]
    net_profit = total_profit - vals["income_tax"]

    return {
        "lines": lines,
        "operating_profit": float(operating_profit),
        "total_profit": float(total_profit),
        "net_profit": float(net_profit),
    }


@router.get("/balance-sheet")
def balance_sheet(
    as_of: date | None = None,
    db: Session = Depends(get_db),
):
    """资产负债表(简版):按大类汇总余额 + 本期净利润计入未分配利润。"""
    sums = _sum_by_account(db, None, as_of)
    accounts = {a.id: a for a in db.scalars(select(models.Account)).all()}

    asset_total = liability_total = equity_total = profit_net = ZERO
    asset_rows, liability_rows, equity_rows = [], [], []

    for acc_id, (debit, credit) in sums.items():
        acc = accounts.get(acc_id)
        if acc is None:
            continue
        if acc.category == "asset":
            bal = debit - credit
            asset_total += bal
            if bal != ZERO:
                asset_rows.append({"name": acc.name, "amount": float(bal)})
        elif acc.category == "liability":
            bal = credit - debit
            liability_total += bal
            if bal != ZERO:
                liability_rows.append({"name": acc.name, "amount": float(bal)})
        elif acc.category == "equity":
            bal = credit - debit
            equity_total += bal
            if bal != ZERO:
                equity_rows.append({"name": acc.name, "amount": float(bal)})
        elif acc.category == "profit":
            # 损益类净额累计为未分配利润(收入为贷、费用为借)
            profit_net += credit - debit

    equity_total += profit_net
    if profit_net != ZERO:
        equity_rows.append({"name": "未分配利润(本期损益)", "amount": float(profit_net)})

    for rows in (asset_rows, liability_rows, equity_rows):
        rows.sort(key=lambda r: -abs(r["amount"]))

    return {
        "as_of": as_of.isoformat() if as_of else None,
        "assets": asset_rows,
        "liabilities": liability_rows,
        "equity": equity_rows,
        "asset_total": float(asset_total),
        "liability_total": float(liability_total),
        "equity_total": float(equity_total),
        "balanced": asset_total == liability_total + equity_total,
    }


@router.get("/summary")
def dashboard_summary(
    start: date | None = None,
    end: date | None = None,
    db: Session = Depends(get_db),
):
    """首页概览:凭证数、收入、支出、净利润、近 6 月趋势。"""
    income = income_statement(start, end, db)
    revenue = income["lines"][0]["amount"]  # 营业收入
    voucher_stmt = select(func.count(models.Voucher.id)).where(models.Voucher.status == "posted")
    if start:
        voucher_stmt = voucher_stmt.where(models.Voucher.voucher_date >= start)
    if end:
        voucher_stmt = voucher_stmt.where(models.Voucher.voucher_date <= end)
    voucher_count = db.scalar(voucher_stmt) or 0

    # 成本费用逐科目净发生额；营业外收入、投资收益不能冲减“总支出”。
    expense = float(_expense_total(reports_cn.Balances(reports_cn._movement(db, start, end))))

    # 近 6 个月营业收入/净利润趋势
    trend = _monthly_trend(db, months=6)

    return {
        "voucher_count": voucher_count,
        "revenue": revenue,
        "expense": expense,
        "net_profit": income["net_profit"],
        "trend": trend,
    }


def _monthly_trend(db: Session, months: int = 6):
    """按月聚合营业收入(6001/6051)与净利润(全部损益净额)。

    月份在 Python 端归并,避免数据库方言差异(Postgres/SQLite)。
    """
    rows = db.execute(
        select(
            models.Voucher.voucher_date,
            models.Account.name, models.Account.category,
            func.coalesce(func.sum(models.VoucherEntry.debit), 0),
            func.coalesce(func.sum(models.VoucherEntry.credit), 0),
        )
        .join(models.Voucher, models.Voucher.id == models.VoucherEntry.voucher_id)
        .join(models.Account, models.Account.id == models.VoucherEntry.account_id)
        .where(models.Account.category == "profit",
               models.Voucher.status == "posted")
        .group_by(models.Voucher.voucher_date, models.Account.name, models.Account.category)
    ).all()

    bucket: dict[str, dict[str, Decimal]] = {}
    revenue_codes = {"6001", "6051"}
    for vdate, name, category, debit, credit in rows:
        code = reports_cn.report_key(name, category)
        if code not in reports_cn.PERIOD_PROFIT_CODES:
            continue
        ym = f"{vdate:%Y-%m}"
        b = bucket.setdefault(ym, {"revenue": ZERO, "profit": ZERO})
        debit, credit = Decimal(debit), Decimal(credit)
        b["profit"] += credit - debit
        if code in revenue_codes:
            b["revenue"] += credit - debit

    ordered = sorted(bucket.items())[-months:]
    return [
        {"month": ym, "revenue": float(v["revenue"]), "net_profit": float(v["profit"])}
        for ym, v in ordered
    ]


# 支出科目及其中文名(利润表口径)
_EXPENSE_CODES = {
    "6401": "营业成本", "6402": "其他业务成本", "6403": "税金及附加",
    "6601": "销售费用", "6602": "管理费用", "6603": "财务费用",
    "6701": "资产减值损失", "6711": "营业外支出", "6801": "所得税费用",
}


def _expense_total(b: reports_cn.Balances) -> Decimal:
    """已过账成本费用净额，红字在原科目内抵减。"""
    return sum((b.net_debit(code) for code in _EXPENSE_CODES), ZERO)


def _period_range(period_type: str, ref: date) -> tuple[date, date, str]:
    """按 day/month/quarter/year 计算区间与标签。"""
    if period_type == "day":
        return ref, ref, f"{ref:%Y-%m-%d}"
    if period_type == "quarter":
        q = (ref.month - 1) // 3 + 1
        sm = (q - 1) * 3 + 1
        return (date(ref.year, sm, 1),
                date(ref.year, sm + 2, monthrange(ref.year, sm + 2)[1]),
                f"{ref.year}年第{q}季度")
    if period_type == "year":
        return date(ref.year, 1, 1), date(ref.year, 12, 31), f"{ref.year}年度"
    # month(默认)
    return (date(ref.year, ref.month, 1),
            date(ref.year, ref.month, monthrange(ref.year, ref.month)[1]),
            f"{ref.year}年{ref.month:02d}月")


@router.get("/dashboard", response_model=DashboardOut)
def dashboard(
    period_type: str = Query("month"),
    ref_date: date | None = None,
    db: Session = Depends(get_db),
):
    """仪表盘:货币资金余额、往来款、周期收支利润、支出构成、趋势。"""
    ref = ref_date or date.today()
    start, end, label = _period_range(period_type, ref)

    end_bal = reports_cn.balances_asof(db, end)
    cash = end_bal.net_debit("1001")
    bank = end_bal.net_debit("1002")
    other_money = end_bal.net_debit("1012")
    receivable = end_bal.net_debit("1122")
    payable = end_bal.net_credit("2202")
    tax_payable = end_bal.net_credit("2221")

    # 周期发生额
    mv = reports_cn._movement(db, start, end)
    b = reports_cn.Balances(mv)
    revenue = b.net_credit("6001", "6051")
    profit_net = reports_cn._profit_net(b)
    expense = _expense_total(b)

    voucher_count = db.scalar(
        select(func.count(models.Voucher.id)).where(
            models.Voucher.status == "posted",
            models.Voucher.voucher_date >= start,
            models.Voucher.voucher_date <= end)) or 0

    expense_breakdown = sorted(
        ({"code": c, "name": n, "amount": float(b.net_debit(c))}
         for c, n in _EXPENSE_CODES.items() if b.net_debit(c) != 0),
        key=lambda x: -abs(x["amount"]))

    ops = _ops_summary(db)

    # 财务状况分析(期末时点资产负债 + 本期盈利比率)
    asset_lines = reports_cn._asset_lines(end_bal)
    right_lines = reports_cn._right_lines(end_bal, reports_cn._profit_net(end_bal))
    assets = asset_lines[30]
    liabilities = right_lines[47]
    equity = right_lines[52]
    cost = b.net_debit("6401", "6402")
    finance = {
        "assets": float(assets), "liabilities": float(liabilities), "equity": float(equity),
        "debt_ratio": float(liabilities / assets) if assets else 0.0,
        "gross_margin": float((revenue - cost) / revenue) if revenue else 0.0,
        "net_margin": float(profit_net / revenue) if revenue else 0.0,
    }

    return {
        "period": {"type": period_type, "label": label,
                   "start": start.isoformat(), "end": end.isoformat()},
        "money": {
            "cash": float(cash), "bank": float(bank), "other": float(other_money),
            "total": float(cash + bank + other_money),
        },
        "receivable": float(receivable),
        "payable": float(payable),
        "tax_payable": float(tax_payable),
        "revenue": float(revenue),
        "expense": float(expense),
        "net_profit": float(profit_net),
        "voucher_count": voucher_count,
        "expense_breakdown": expense_breakdown,
        "trend": _monthly_trend(db, months=6),
        "ops": ops,
        "finance": finance,
        "tax_audit": tax_reconcile.audit(db, end, include_personal_details=False),
    }


def _ops_summary(db: Session) -> dict:
    """运营/待办概览:审批、费用申请与报销、基础档案数量,反映最新功能状态。"""
    def _count(model, *conds) -> int:
        stmt = select(func.count(model.id))
        for c in conds:
            stmt = stmt.where(c)
        return db.scalar(stmt) or 0

    return {
        "workflow_pending": _count(models.WorkflowInstance,
                                   models.WorkflowInstance.status == "pending"),
        "apply_pending": _count(models.ExpenseApplication,
                                models.ExpenseApplication.status == "pending"),
        "apply_approved": _count(models.ExpenseApplication,
                                 models.ExpenseApplication.status == "approved"),
        "claim_pending": _count(models.ExpenseClaim,
                                models.ExpenseClaim.status == "pending"),
        "claim_approved": _count(models.ExpenseClaim,
                                 models.ExpenseClaim.status == "approved",
                                 models.ExpenseClaim.voucher_id.is_(None)),
        "claim_paid": db.scalar(select(func.count(models.ExpenseClaim.id))
                                .join(models.Voucher, models.ExpenseClaim.voucher_id == models.Voucher.id)
                                .where(models.Voucher.status == "posted")) or 0,
        "customers": _count(models.Customer),
        "employees": _count(models.Employee),
        "attachments": _count(models.Attachment),
        "vouchers_missing_attachments": count_missing_attachment_vouchers(db),
        "contracts_active": _count(models.Contract, models.Contract.status == "active"),
        "contracts_total": _count(models.Contract),
        "tax_pending": _count(models.TaxFiling, models.TaxFiling.status == "pending"),
        "vouchers_total": _count(models.Voucher),
    }



@router.get("/enterprise-worksheet")
def enterprise_worksheet(year: int, report_type: str = "year", month: int | None = None,
                         quarter: int | None = None, db: Session = Depends(get_db)):
    period = _resolve_period(report_type, year, month, quarter)
    balances = [_sum_by_account(db, None, end) for end in
                (period.cur_end, period.year_begin - timedelta(days=1))]
    movements = [_sum_by_account(db, start, end) for start, end in
                 ((period.cur_start, period.cur_end), (period.prev_start, period.prev_end))]
    rows = {}
    for account in db.scalars(select(models.Account).where(
            models.Account.tenant_id == (get_current_tenant() or 1)).order_by(models.Account.code)):
        profit = account.category == "profit"
        series = movements if profit else balances
        if not any(account.id in values for values in series):
            continue
        item = next((label for label, names in enterprise_reports._ITEMS.get(account.category, {}).items()
                     if account.name in names.split()), "待分配 " + account.code)
        key = ("损益" if profit else "余额") + " · " + item
        row = rows.setdefault(key, dict(item=key, accounts=[], current=ZERO, previous=ZERO))
        row["accounts"].append(account.code+" "+account.name)
        for column, values in zip(("current", "previous"), series):
            debit, credit = values.get(account.id, (ZERO, ZERO))
            row[column] += debit-credit
    return list(rows.values())


@router.get("/enterprise")
def enterprise_forms(year: int, report_type: str = "year", month: int | None = None,
                     quarter: int | None = None, download: bool = False, db: Session = Depends(get_db),
                     listing_status: Literal['unspecified','nonlisted','domestic_listed','cross_listed','early_adopter'] = 'unspecified'):
    company = db.scalar(select(models.CompanyInfo).where(
        models.CompanyInfo.tenant_id == (get_current_tenant() or 1)))
    if not company or company.accounting_standard != "企业会计准则":
        raise HTTPException(409, "当前账套未选择企业会计准则")
    from ..report_applicability import require_profile
    applicability = require_profile(company, year, listing_status)
    period = _resolve_period(report_type, year, month, quarter)
    data = enterprise_reports.build(db, company, period, applicability)
    if not download:
        return data
    return StreamingResponse(iter([enterprise_reports.workbook(data)]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="enterprise-review-{period.cur_end}.xlsx"'})


@router.get("/profile")
def report_profile(db: Session = Depends(get_db), year: int | None = None,
                   listing_status: Literal['unspecified','nonlisted','domestic_listed','cross_listed','early_adopter'] = 'unspecified'):
    company = db.scalar(select(models.CompanyInfo).where(
        models.CompanyInfo.tenant_id == (get_current_tenant() or 1)))
    from ..report_applicability import profile
    return {"enterprise": bool(company and company.accounting_standard == "企业会计准则"),
            "applicability": profile(company,year or date.today().year,listing_status) if company else None}
