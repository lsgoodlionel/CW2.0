"""税务凭证、财务报表与税务申报记录联动审查。"""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from . import models
from .stamp_items import filing_item, infer_stamp_item, STAMP_ITEMS

ZERO = Decimal("0")
TAX_SUB_BY_TYPE = {
    "vat": "应交增值税",
    "stamp": "应交印花税",
    "cit": "应交企业所得税",
    "iit": "应交个人所得税",
}
TAX_TYPE_LABEL = {
    "vat": "增值税",
    "stamp": "印花税",
    "cit": "企业所得税",
    "iit": "个人所得税",
    "vat_surtax": "增值税及附加",
    "other": "其他",
}


def audit(db: Session, as_of: date | None = None) -> dict:
    """返回应交税费明细余额和税务申报记录联动审查结果。"""
    as_of = as_of or date.today()
    sub_rows = _tax_payable_subaccounts(db, as_of)
    issues = _subaccount_issues(sub_rows)
    records = list(db.scalars(select(models.TaxFiling).order_by(models.TaxFiling.id.desc())).all())
    groups = defaultdict(list)
    for filing in records:
        groups[(filing.tenant_id, filing.tax_type, filing.taxpayer_type, filing_item(filing),
                filing.period_start, filing.period_end)].append(filing)
    filings = []
    for group in groups.values():
        sample = group[0]
        overlaps = [other for other in records
                    if other.tenant_id == sample.tenant_id and other.tax_type == sample.tax_type
                    and other.taxpayer_type == sample.taxpayer_type
                    and (not filing_item(sample) or filing_item(other) == filing_item(sample))
                    and sample.period_start and sample.period_end and other.period_start and other.period_end
                    and sample.period_start <= sample.period_end and other.period_start <= other.period_end
                    and (sample.period_start, sample.period_end) != (other.period_start, other.period_end)
                    and sample.period_start <= other.period_end and other.period_start <= sample.period_end]
        for index, filing in enumerate(group):
            filings.append(_filing_row(db, filing, sub_rows, issues, group, index == 0, overlaps))
    return {
        "as_of": as_of.isoformat(),
        "tax_payable_total": float(sum((r["balance_decimal"] for r in sub_rows), ZERO)),
        "tax_payable_subaccounts": [
            {k: v for k, v in r.items() if k != "balance_decimal"} for r in sub_rows
        ],
        "issues": issues,
        "filings": filings,
    }


def _tax_payable_subaccounts(db: Session, as_of: date) -> list[dict]:
    rows = db.execute(
        select(
            models.VoucherEntry.sub_account,
            func.coalesce(func.sum(models.VoucherEntry.debit), 0),
            func.coalesce(func.sum(models.VoucherEntry.credit), 0),
        )
        .join(models.Account, models.Account.id == models.VoucherEntry.account_id)
        .join(models.Voucher, models.Voucher.id == models.VoucherEntry.voucher_id)
        .where(models.Account.code == "2221",
               models.Voucher.status == "posted",
               models.Voucher.voucher_date <= as_of)
        .group_by(models.VoucherEntry.sub_account)
        .order_by(models.VoucherEntry.sub_account)
    ).all()
    out = []
    for sub, debit, credit in rows:
        debit, credit = Decimal(debit), Decimal(credit)
        balance = credit - debit
        if balance == 0:
            continue
        out.append({
            "sub_account": sub or "(无明细)",
            "debit": float(debit),
            "credit": float(credit),
            "balance": float(balance),
            "balance_decimal": balance,
        })
    return out


def _subaccount_issues(sub_rows: list[dict]) -> list[dict]:
    issues: list[dict] = []
    total = sum((r["balance_decimal"] for r in sub_rows), ZERO)
    positives = [r for r in sub_rows if r["balance_decimal"] > 0]
    negatives = [r for r in sub_rows if r["balance_decimal"] < 0]
    if positives and negatives:
        level = "error" if total == 0 else "warning"
        issues.append({
            "code": "tax_subaccount_offset",
            "level": level,
            "title": "应交税费明细互抵",
            "message": "2221 应交税费存在明细科目一正一负互相抵消,请检查是否把某一税种余额结转到其他税种。",
            "amount": float(total),
            "related": [r["sub_account"] for r in positives + negatives],
        })
    for r in negatives:
        issues.append({
            "code": "tax_subaccount_negative",
            "level": "warning",
            "title": f"{r['sub_account']} 出现借方余额",
            "message": "应交税费明细出现负数,通常表示多缴、多冲或税种串户。",
            "amount": float(r["balance_decimal"]),
            "related": [r["sub_account"]],
        })
    return issues


def _filing_row(db: Session, filing: models.TaxFiling, sub_rows: list[dict],
                issues: list[dict], group: list[models.TaxFiling], first: bool, overlaps: list[models.TaxFiling]) -> dict:
    expected_sub = TAX_SUB_BY_TYPE.get(filing.tax_type)
    tax_item = filing_item(filing)
    movement = _period_tax_accrual(db, expected_sub, filing.period_start, filing.period_end, tax_item) \
        if expected_sub and filing.taxpayer_type == "enterprise" else None
    account_balance = movement["amount"] if movement is not None else None
    current_balance = next((r["balance_decimal"] for r in sub_rows
                            if r["sub_account"] == expected_sub), None)
    filing_issues: list[dict] = []
    group_amount = sum((Decimal(row.tax_amount) for row in group), ZERO)
    comparison_status = "unavailable" if account_balance is None else "matched"
    if overlaps:
        comparison_status = "unavailable"
        periods = "、".join(sorted({f"{row.period_start}至{row.period_end}" for row in overlaps}))
        filing_issues.append({
            "code": "filing_period_overlap", "level": "warning",
            "message": f"本记录所属期{filing.period_start}至{filing.period_end}与{periods}重叠。"
                       "不能把年度与月度记录直接相加，也不能将单项税源与全税种余额比较。"
                       "请核对申报回执的税目、原始凭证和真实所属期；若为不同税目请分别核实范围。"
                       "当前仅列示期间贷方发生额与累计余额，不按相近金额自动绑定凭证或改写记录。",
        })
    elif tax_item and tax_item not in STAMP_ITEMS:
        comparison_status = "unavailable"
        filing_issues.append({"code":"filing_tax_item_unknown", "level":"warning",
                              "message":"历史服务合同不是明确的法定印花税税目，请按应税凭证及申报回执核实；系统不自行归为技术合同。"})
    elif tax_item and movement is not None and movement["unclassified_count"]:
        comparison_status = "unavailable"
        filing_issues.append({
            "code": "filing_tax_item_unknown", "level": "warning",
            "message": f"本次仅核对{tax_item}，但期间另有{movement['unclassified_count']}条非零贷方分录"
                       f"（合计{movement['unclassified_credit']}）缺少明确税目。请核对原始凭证并补充税目摘要；"
                       "不能静默忽略或按金额归属，当前暂不认定一致。",
        })
    elif account_balance is None:
        filing_issues.append({
            "code": "filing_comparison_unavailable", "level": "info",
            "message": "尚不能与本企业账务自动比较：请补齐有效所属期起止日期，并核对税种和纳税人类型。",
        })
    elif abs(account_balance - group_amount) >= Decimal("0.01"):
        comparison_status = "mismatch"
        filing_issues.append({
            "code": "filing_amount_mismatch", "level": "warning",
            "message": f"同税种、同纳税人、同起止期间共{len(group)}条申报合计 {group_amount}，"
                       f"与账务期间贷方计提额 {account_balance} 不一致；差额 {group_amount-account_balance}。"
                       "请核对税目、分项是否齐全、是否重复或更正申报，以及所属期和计提调整。",
        })
    if filing.status == "pending" and current_balance and current_balance > 0:
        filing_issues.append({
            "code": "filing_pending_with_balance",
            "level": "info",
            "message": "该税种仍有应交余额且申报记录为待申报。",
        })
    if filing_issues:
        issues.extend({
            "code": it["code"],
            "level": it["level"],
            "title": f"{TAX_TYPE_LABEL.get(filing.tax_type, filing.tax_type)} {filing.period}",
            "message": it["message"],
            "amount": float(current_balance or ZERO),
            "related": [expected_sub] if expected_sub else [],
        } for it in filing_issues if first or it["code"] not in {"filing_amount_mismatch", "filing_period_overlap"})
    return {
        "filing_id": filing.id,
        "tax_item": tax_item,
        "other_tax_item_credits": {key:float(value) for key,value in movement["other_items"].items()} if movement else {},
        "unclassified_credit": float(movement["unclassified_credit"]) if movement else 0,
        "comparison_status": comparison_status,
        "group_tax_amount": float(group_amount),
        "group_filing_ids": [row.id for row in group],
        "comparison_basis": "同账套、同税种及明确税目、同纳税人类型、相同所属期起止日期的应纳税额合计，"
                            "对比已过账应交税费对应明细的期间贷方发生额（含红字调整）；缴税借方不冲减计提。"
                            "分项合计一致不证明单项分配正确；更正申报不能与原记录重复保留为有效金额。",
        "tax_type": filing.tax_type,
        "tax_type_label": TAX_TYPE_LABEL.get(filing.tax_type, filing.tax_type),
        "period": filing.period,
        "status": filing.status,
        "tax_amount": float(filing.tax_amount),
        "paid_amount": float(filing.paid_amount),
        "expected_sub_account": expected_sub,
        "account_balance": float(account_balance) if account_balance is not None else None,
        "current_balance": float(current_balance) if current_balance is not None else 0.0,
        "issues": filing_issues,
    }


def _period_tax_accrual(db: Session, sub_account: str | None,
                        start: date | None, end: date | None, tax_item: str = "") -> dict | None:
    if not sub_account or not start or not end or start > end:
        return None
    rows = db.execute(
        select(models.VoucherEntry.credit, models.VoucherEntry.summary,
               models.VoucherEntry.voucher_id, models.Voucher.note)
        .join(models.Account, models.Account.id == models.VoucherEntry.account_id)
        .join(models.Voucher, models.Voucher.id == models.VoucherEntry.voucher_id)
        .where(models.Account.code == "2221", models.VoucherEntry.sub_account == sub_account,
               models.Voucher.status == "posted", models.Voucher.voucher_date >= start,
               models.Voucher.voucher_date <= end)
    ).all()
    amount=ZERO;unknown=ZERO;unknown_count=0;voucher_items={};other_items=defaultdict(lambda: ZERO)
    for credit, summary, voucher_id, note in rows:
        credit=Decimal(credit)
        if not tax_item:
            amount+=credit;continue
        if not credit:continue
        item=infer_stamp_item(summary)
        if not item:
            if voucher_id not in voucher_items:
                texts=list(db.scalars(select(models.VoucherEntry.summary).where(models.VoucherEntry.voucher_id==voucher_id)))
                voucher_items[voucher_id]=infer_stamp_item(" ".join([note or "",*texts]))
            item=voucher_items[voucher_id]
        if item==tax_item:amount+=credit
        elif not item:unknown+=credit;unknown_count+=1
        else:other_items[item]+=credit
    return dict(amount=amount, unclassified_credit=unknown, unclassified_count=unknown_count, other_items=other_items)
