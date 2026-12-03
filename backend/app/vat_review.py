"""一般纳税人月度增值税账税核对。只取已过账税额，不从收入反推税率。"""
import calendar
import re
from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import models as m

Money = Annotated[Decimal, Field(max_digits=18, decimal_places=2, ge=0)]
LABELS = {"output": "销项税额", "input": "进项税额", "transfer": "进项税额转出", "simple": "简易计税"}
OTHER = {"应交企业所得税", "应交个人所得税", "应交城市维护建设税", "应交教育费附加",
         "应交地方教育附加", "应交印花税", "应交房产税", "应交消费税", "应交土地使用税"}
EXCLUDED = {"待认证进项税额", "待抵扣进项税额", "待转销项税额", "未交增值税",
            "转出未交增值税", "转出多交增值税"}


class VatReview(BaseModel):
    year: int = Field(ge=2026, le=2027)
    month: int = Field(ge=1, le=12)
    output: Money | None = None
    input: Money | None = None
    transfer: Money | None = None
    simple: Money | None = None
    opening: Money | None = None


def review(db, payload: VatReview):
    company = db.scalar(select(m.CompanyInfo).limit(1))
    if not company or company.taxpayer_kind != "general":
        raise HTTPException(409, "本核对表仅适用一般纳税人，请核对企业信息与当月身份")
    year, month = payload.year, payload.month
    start = date(year, month, 1)
    end = date(year, month, calendar.monthrange(year, month)[1])
    a, v, e = m.Account, m.Voucher, m.VoucherEntry
    rows = db.execute(select(v.voucher_no, v.voucher_date, e.line_no, e.sub_account, e.debit, e.credit)
        .select_from(e).join(v, v.id == e.voucher_id).join(a, a.id == e.account_id)
        .where(v.status == "posted", v.voucher_date.between(start, end),
               a.category == "liability", a.name.in_(["应交税费", "应交税金"]))
        .order_by(v.voucher_date, v.id, e.line_no))
    totals = dict.fromkeys(LABELS, Decimal("0.00"))
    lines, issues = [], set()
    counted = False
    for no, day, index, sub, dr, cr in rows:
        label = re.sub(r"^应交增值税[（(—－\-/· ]+", "", sub or "").rstrip("）)")
        if label in OTHER:
            continue
        key = next((k for k, name in LABELS.items() if name == label), None)
        action = "单列，不参与当期税额"
        if key:
            counted = True
            value = dr-cr if key == "input" else cr-dr
            totals[key] += value
            action = LABELS[key] + (" · 反向，核对红冲或结转" if value < 0 else "")
            if key == "simple" and value < 0:
                issues.add("简易计税存在借方冲减，须区分已缴税款、红冲或减免")
        elif label not in EXCLUDED:
            issues.add("有未归集明细、预缴或特殊计税事项，请逐笔核对")
            action = "待核对"
        lines.append(dict(no=no, date=str(day), index=index, sub=sub or "未填明细",
                          debit=str(dr), credit=str(cr), action=action))
    if not counted:
        issues.add("未找到可归集的税额分录，不能据此判定零申报")
    checks = []
    for key, value in totals.items():
        external = getattr(payload, key)
        delta = value-external if external is not None else None
        if delta is None or delta:
            issues.add(LABELS[key] + ("缺税务核对数" if delta is None else "账税差异"))
        checks.append(dict(key=key, label=LABELS[key], book=str(value),
                           delta=str(delta) if delta is not None else None))
    if payload.opening is None:
        issues.add("请填写上期申报表留抵，核对退税及其他调整")
    result = None
    if not issues:
        net = totals["output"] + totals["transfer"] - totals["input"] - payload.opening
        result = dict(general=str(max(net, 0)), carry=str(max(-net, 0)),
                      simple=str(totals["simple"]), total=str(max(net, 0) + totals["simple"]))
    return dict(lines=lines, checks=checks, issues=sorted(issues), estimate=result)
