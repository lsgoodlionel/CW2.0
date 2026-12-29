"""读取数电票合计及正负税额明细，所有金额必须与明确的价税合计勾稽。"""
from decimal import Decimal, ROUND_HALF_UP
import re
from unicodedata import normalize

CENTS = Decimal("0.01")
MONEY = r"-?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}"
AMOUNT = rf"(?:[¥￥]\s*)?({MONEY})(?![\d.,])"
TOTAL = re.compile(rf"(?<![价税])合\s*计\s*[:：]?\s*{AMOUNT}\s+{AMOUNT}")


def match_totals(values, gross):
    if len(values) != 2:
        return None
    net, tax = (Decimal(value.replace(",", "")) for value in values)
    if net and (not tax or (net > 0) == (tax > 0)) and net + tax == gross:
        return net, tax


def layout_totals(blocks, buyer_y, gross_y, gross):
    anchors = [(x, y) for x, y, raw in blocks if "".join(raw.split()) == "合计"]
    # 发票模板可能横向拉开“合”和“计”，pypdf 会把它们拆成两个文本对象。
    for x, y, raw in blocks:
        if raw.strip() == "合" and any(t.strip() == "计" and x < x2 < x + 150
                                    and abs(y-y2) < 3 for x2, y2, t in blocks):
            anchors.append((x, y))
    results = {}
    for x, y in anchors:
        if not gross_y < y < buyer_y-45:
            continue
        row = sorted(b for b in blocks if b[0] > x and abs(b[1]-y) < 5
                     and re.fullmatch(rf"(?:[¥￥]|{MONEY}|\s)+", b[2]))
        raw = " ".join(b[2] for b in row)
        amounts = re.findall(rf"(?<![\d.]){MONEY}(?![\d.])", raw)
        if matched := match_totals(amounts, gross):
            results[matched] = raw, y
    if len(results) == 1:
        (net, tax), (raw, y) = next(iter(results.items()))
        return net, tax, raw, y


def text_totals(text, gross):
    text = normalize("NFKC", text)
    anchor = re.search(r"价\s*税\s*合\s*计", text)
    if not anchor:
        return None
    detail = text[:anchor.start()]
    rows = list(TOTAL.finditer(detail))
    totals = {value: ("subtotal", row[0]) for row in rows
              if (value := match_totals(list(row.groups()), gross))}
    if len(totals) == 1:
        (net, tax), (basis, raw) = next(iter(totals.items()))
        return net, tax, basis, raw
    # 全部价税明细明确标注免税时，允许用明细和价税合计交叉核对零税额。
    header = re.search(r"金\s*额\s*税\s*率(?:\s*/\s*征\s*收\s*率)?\s*税\s*额", detail)
    if rows or not header:
        return None
    lines = [line.strip() for line in detail[header.end():].splitlines() if line.strip()]
    exempt_pattern = re.compile(rf"(?<![\d.]){AMOUNT}\s+(?:\*{{0,3}}\s*)?免税(?:\s*(?:\*{{3}}|0\.00))?\s*$")
    if lines and len(lines) <= 100:
        values = [exempt_pattern.search(line) for line in lines]
        if all(values):
            nets = [Decimal(match[1].replace(",", "")) for match in values]
            if all(value > 0 for value in nets) and sum(nets) == gross:
                return gross, Decimal(0), "explicit-exempt-lines", " | ".join(match[0] for match in values)[:400]

    # 带税率的明细须按行核对，负数折扣须成对且税率一致。
    item_pattern = re.compile(rf"(?<![\d.]){AMOUNT}\s+(\d{{1,2}}(?:\.\d+)?)\s*%\s*{AMOUNT}\s*$")
    items = []
    for line in detail[header.end():].splitlines():
        if m := item_pattern.search(line):
            net, rate, tax = (Decimal(value.replace(",", "")) for value in m.groups())
            if (not net or not 0 < rate <= 30 or
                    abs(tax - (net * rate / 100).quantize(CENTS, rounding=ROUND_HALF_UP)) > CENTS
                    or (tax and (net > 0) != (tax > 0))):
                return None
            items.append((net, rate, tax, m[0]))
        elif "%" in line or re.search(MONEY, line):
            return None
    if not items or len(items) > 100:
        return None
    if any(net < 0 and not any(positive > 0 and other_rate == rate for positive, other_rate, _, _ in items)
           for net, rate, _, _ in items):
        return None
    net, tax = (sum(item[i] for item in items) for i in (0, 2))
    if net > 0 and tax >= 0 and net + tax == gross:
        return net, tax, "signed-lines", " | ".join(item[3] for item in items)[:400]
