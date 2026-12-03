"""数电票 OCR 双栏与合计行，坐标为原图像素，遇模糊或缺列不补值。"""
import re
from decimal import Decimal


def supplement(fields, blocks, source):
    from .intake_service import _append_candidate, _money

    def add(name, value, block):
        raw, box = block
        _append_candidate(fields, name, value, source + ":columns", raw, {"box": box})

    def xy(block):
        return block[1][0]

    headings = [[b for b in blocks if b[0] == label] for label in ("购买方信息", "销售方信息")]
    if any(len(items) != 1 for items in headings):
        return
    left, right = (items[0] for items in headings)
    width = xy(right)[0] - xy(left)[0]
    if width < 100 or abs(xy(right)[1]-xy(left)[1]) > width*.06:
        return
    for b in blocks:
        match = re.search(r"增值税专用发票|普通发票", b[0])
        if match and xy(b)[1] < xy(left)[1]:
            add("invoice_type", match[0], b)
    for key, anchor in (("buyer", left), ("seller", right)):
        x, y = xy(anchor)
        column = [b for b in blocks if x < xy(b)[0] < x+width
                  and y-width*.03 <= xy(b)[1] < y+width*.18]
        for suffix, pattern in (("_name", r"名称[:：](.{2,100})"),
                                ("_tax_id", r".*(?:纳税人识别号|统一社会信用代码)[:：]([A-Z0-9]{15,20})")):
            matches = [(b, m[1]) for b in column if (m := re.fullmatch(pattern, b[0]))]
            if len(matches) == 1:
                b, value = matches[0]
                add(key+suffix, value, b)
    gross = fields.get("total_amount")
    totals = [b for b in blocks if "价税合计" in b[0]]
    if not gross or gross.get("conflicts") or len(totals) != 1:
        return
    y = xy(totals[0])[1]
    prices = sorted((b for b in blocks if xy(b)[0] > xy(right)[0] and
                     width*.02 < y-xy(b)[1] < width*.12 and
                     re.fullmatch(r"[￥¥]-?\d{1,13}(?:,\d{3})*\.\d{2}", b[0])), key=xy)
    if (len(prices) != 2 or abs(xy(prices[0])[1]-xy(prices[1])[1]) > width*.02
            or xy(prices[1])[0]-xy(prices[0])[0] < width*.1):
        return
    row = sorted((b for b in blocks if xy(b)[0] < xy(right)[0]
                  and abs(xy(b)[1]-xy(prices[0])[1]) < width*.025), key=xy)
    if "".join("".join(b[0].split()) for b in row) != "合计":
        return
    amounts = [_money(b[0][1:]) for b in prices]
    if all(amounts) and sum(map(Decimal, amounts)) == Decimal(gross["value"]):
        for name, value, block in zip(("net_amount", "tax_amount"), amounts, prices):
            add(name, value, block)
