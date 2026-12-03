"""已过账预付服务的只读月度分摊底稿。"""
from decimal import Decimal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import models


class ServiceSchedule(BaseModel):
    voucher_no: str = Field(min_length=1, max_length=40)
    expense_id: int
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    first: str = Field(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")
    last: str = Field(pattern=r"^20[0-9]{2}-(0[1-9]|1[0-2])$")


def _month(value):
    year, month = map(int, value.split("-"))
    return year * 12 + month - 1


def schedule(db, tenant, payload: ServiceSchedule):
    start = _month(payload.first)
    count = _month(payload.last) - start + 1
    cents = int(payload.amount * 100)
    if not 1 <= count <= 120 or cents < count:
        raise HTTPException(422, "请选择连续 1–120 个月，每月分摊至少一分")
    vouchers = db.scalars(select(models.Voucher).where(
        models.Voucher.tenant_id == tenant, models.Voucher.status == "posted",
        models.Voucher.voucher_no == payload.voucher_no.strip())).all()
    if len(vouchers) != 1:
        raise HTTPException(422, "未找到唯一的本账套已过账预付凭证")
    voucher = vouchers[0]
    if voucher.voucher_date.strftime("%Y-%m") > payload.first:
        raise HTTPException(422, "预付款晚于服务起始月，请另行核对")
    rows = db.execute(select(models.VoucherEntry, models.Account).join(
        models.Account, models.Account.id == models.VoucherEntry.account_id).where(
        models.VoucherEntry.tenant_id == tenant, models.Account.tenant_id == tenant,
        models.VoucherEntry.voucher_id == voucher.id, models.Account.name == "预付账款")).all()
    if len(rows) != 1:
        raise HTTPException(422, "原凭证须有唯一的预付账款分录")
    entry, prepaid = rows[0]
    if (not prepaid.is_active or prepaid.category != "asset" or prepaid.direction != "debit"
            or entry.credit or entry.debit < payload.amount):
        raise HTTPException(422, "预付科目不可用或待摊金额超过原预付借方金额")
    expense = db.scalar(select(models.Account).where(
        models.Account.tenant_id == tenant, models.Account.id == payload.expense_id,
        models.Account.category == "profit", models.Account.direction == "debit",
        models.Account.name.in_(["管理费用", "销售费用"]), models.Account.is_active.is_(True)))
    if not expense:
        raise HTTPException(422, "请选择本账套启用的管理费用或销售费用")
    # 累计目标就近取整，再差分。每期最多相差一分，最后一期恰好分完。
    lines = []
    previous = 0
    for i in range(count):
        cumulative = (2 * cents * (i + 1) + count) // (2 * count)
        year, month = divmod(start + i, 12)
        lines.append(dict(month=f"{year:04d}-{month+1:02d}",
                          amount=f"{Decimal(cumulative-previous)/100:.2f}",
                          remaining=f"{Decimal(cents-cumulative)/100:.2f}"))
        previous = cumulative
    return dict(voucher_no=voucher.voucher_no, voucher_id=voucher.id,
                debit=f"{expense.code} {expense.name}",
                credit=f"{prepaid.code} {prepaid.name} {entry.sub_account}".strip(),
                amount=f"{payload.amount:.2f}", lines=lines)
