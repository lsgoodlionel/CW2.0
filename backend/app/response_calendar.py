"""Mainland China response targets. Persist the decision at submission time."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
VERSION = "CN-2026-2027-v1"

# Official State Council notices, as reproduced by Beijing and China Employment.
# https://www.beijing.gov.cn/zhengce/zhengcefagui/202511/t20251104_4258873.html
# https://chinajob.mohrss.gov.cn/h5/c/2026-11-09/635850.shtml
SCHEDULE = {
    2026: (
        ((101, 103), (215, 223), (404, 406), (501, 505), (619, 621), (925, 927), (1001, 1007)),
        {104, 214, 228, 509, 920, 1010},
    ),
    2027: (
        ((101, 103), (205, 213), (403, 405), (501, 505), (609, 609), (915, 915), (1001, 1007)),
        {131, 214, 508, 926, 1009},
    ),
}


def is_workday(day: date) -> bool:
    holidays, extra_workdays = SCHEDULE[day.year]
    code = day.month * 100 + day.day
    if code in extra_workdays:
        return True
    return day.weekday() < 5 and not any(start <= code <= end for start, end in holidays)


def response_target(at: datetime, workdays: int = 15):
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    local = at.astimezone(SHANGHAI)
    cursor = local
    remaining = workdays
    decision = {"version": VERSION, "submitted_local": local.isoformat(), "status": "confirmed"}
    while remaining:
        cursor += timedelta(days=1)
        if cursor.year not in SCHEDULE:
            # Earliest possible due date if every remaining day were a working day.
            # Use it only as the internal follow-up date, never as a confirmed target.
            decision.update(status="needs_review", missing_year=cursor.year)
            cursor += timedelta(days=remaining - 1)
            break
        if is_workday(cursor.date()):
            remaining -= 1
    return cursor.astimezone(timezone.utc).replace(tzinfo=None), decision
