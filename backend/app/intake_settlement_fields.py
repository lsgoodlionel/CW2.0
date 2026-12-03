"""从费用审批打印单与代开租赁票的文本层提取可交叉核验的信息。"""
from decimal import Decimal
import re


def settlement_fields(fields, text, source):
    from .intake_service import _append_candidate, _period

    compact = "".join(text.split())

    def add(key, value, origin):
        _append_candidate(fields, key, value, source, origin)

    if "普通发票" in compact and "专用发票" not in compact:
        add("invoice_type", "普通发票", "普通发票")
    if all(t in compact for t in ("代开发票", "普通发票", "有形动产经营租赁", "免税")):
        for label in ("车辆租赁", "服务器租赁"):
            if label in compact:
                add("billing_type", label, label)
                for m in re.finditer(r"(20\d\d年\d{1,2}月)(?!\d{1,2}日)[^年月]{0,20}" + label, compact):
                    if period := _period(m[1]):
                        add("service_period", period, m[0])
    if not ("费用审批" in compact[:40] and all(tag in compact for tag in
            ("报销单号", "申请人", "报销金额", "报销事由", "报销明细", "报销审批"))):
        return
    add("attachment_type", "费用报销单", "费用审批")
    for m in re.finditer(r"申请人\s*[:：]?\s*([^\r\n]{2,50})\s*部门", text):
        add("claimant_name", m[1].strip(), m[0])
    for m in re.finditer(r"报销金额[:：]?[¥￥]([\d,]+\.\d{2})(?!\d)", compact):
        add("total_amount", m[1].replace(",", ""), m[0])
    reason = compact.partition("报销事由")[2].partition("报销明细")[0]
    if reason:
        add("description", reason[:200], reason)
        for m in re.finditer(r"20\d\d年\d{1,2}月", reason):
            if period := _period(m[0]):
                add("service_period", period, m[0])
    # 仅接受逐行列明科目并有两级审批结论的费用单。明细必须与合计独立相符。
    table = text.partition("报销明细")[2].partition("报销审批")[0]
    footer = compact.partition("报销审批")[2]
    items = re.findall(r"管理费用\s+车辆费用\s+[¥￥]?([\d,]+\.\d{2})(?!\d)", table)
    total = re.search(r"合计\s+[¥￥]?([\d,]+\.\d{2})(?!\d)", table)
    if (items and total and len(items) == table.count("管理费用") == table.count("车辆费用")
            and sum(Decimal(x.replace(",", "")) for x in items) == Decimal(total[1].replace(",", ""))
            and table.count("合计") == 1):
        add("claim_items", "|".join(x.replace(",", "") for x in items), table)
        add("total_amount", total[1].replace(",", ""), total[0])
    if (footer.count("通过") == 2 and "部门" in footer and "财务" in footer
            and not re.search(r"驳回|撤销|拒绝|作废|退回|未通过|不通过|待审|审批中|不同意", compact)):
        add("claim_approved", "已通过", "部门、财务审批通过")


def lease_columns(fields, blocks, page):
    """代开数电票的币种符号与金额常为独立块，合计、价税合计须分别取数。"""
    from .intake_service import _append_candidate

    compact = "".join("".join(b[2].split()) for b in blocks)
    if not all(w in compact for w in ("代开发票", "普通发票", "有形动产经营租赁", "免税")):
        return
    small = [y for _, y, s in blocks if "小写" in s]
    if len(small) != 1 or re.search(r"征收率[:：]?\d+%|\d+%|红字|负数", compact):
        return
    rows = []
    for x, y, label in blocks:
        if label not in ("¥", "￥") or not -3 <= y-small[0] <= 30:
            continue
        values = ["".join(v.split()) for u, w, v in blocks if 0 < u-x < 14 and abs(w-y) < 3]
        if len(values) == 1 and re.fullmatch(r"\d+(?:,\d{3})*\.\d{2}", values[0]):
            rows.append((y, values[0].replace(",", "")))
    if len(rows) != 2:
        return
    (lower, gross), (upper, net) = sorted(rows)
    if (abs(lower-small[0]) > 3 or upper-lower < 8 or net != gross or not any(
            abs(y-upper) < 3 and "".join(label.split()) == "***" for _, y, label in blocks)):
        return
    for key, val in (("tax_display", "免税"), ("total_amount", gross), ("net_amount", net)):
        _append_candidate(fields, key, val, f"pdf:columns:page{page}", val, {"page": page})
