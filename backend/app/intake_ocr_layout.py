"""OCR 双栏及标注金额行，坐标为原图像素；缺少明确标签不补值。"""
import re
from copy import deepcopy
from decimal import Decimal


_AMOUNT_LOCATIONS = {
    "transaction_amount": (":consumption-row",),
    "total_amount": (":tender-row",),
    "currency": (":consumption-row", ":tender-row"),
}


def _has_amount_location(item, name):
    return bool((item.get("position") or {}).get("box")
                and (item.get("source") or "").endswith(_AMOUNT_LOCATIONS.get(name, ())))


def merge_located_amount(name, old, incoming):
    """Promote a uniquely located amount over weak OCR, retaining distinct candidates."""
    if not _has_amount_location(incoming, name):
        return None
    existing = [old, *old.get("conflicts", [])]
    current = [incoming, *incoming.get("conflicts", [])]
    located = [item for item in [*existing, *current] if _has_amount_location(item, name)]
    primary = incoming if len({item["value"] for item in located}) == 1 else old
    result = {key: deepcopy(value) for key, value in primary.items()
              if key not in {"conflicts", "non_total_candidates"}}
    differences = []
    for item in [*existing, *current]:
        if item["value"] == primary["value"]:
            continue
        evidence = {key: deepcopy(value) for key, value in item.items()
                    if key not in {"conflicts", "non_total_candidates"}}
        if evidence not in differences:
            differences.append(evidence)
    if differences:
        result["conflicts"] = differences
    components = []
    for item in [*old.get("non_total_candidates", []), *incoming.get("non_total_candidates", [])]:
        if item not in components:
            components.append(deepcopy(item))
    if components:
        result["non_total_candidates"] = components
    return result


def _record_located_amount(fields, name, value, source, raw, box):
    from .intake_service import _field

    incoming = {**_field(value, source, raw[:300]), "position": {"box": box}}
    fields[name] = merge_located_amount(name, fields[name], incoming) if name in fields else incoming


def supplement(fields, blocks, source):
    from .intake_service import _append_candidate, _money

    def add(name, value, block):
        raw, box = block
        _append_candidate(fields, name, value, source + ":columns", raw, {"box": box})

    def xy(block):
        return block[1][0]

    if "order_no" in fields and "invoice_no" not in fields:
        _order_paid_total(fields, blocks, source)
        _foreign_order_payment_row(fields, blocks, source)
    if ("card_last4" in fields and fields.get("original_currency", {}).get("value") not in {None, "CNY"}
            and not fields["original_currency"].get("conflicts")):
        _card_local_amount(fields, blocks, source)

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



def _order_paid_total(fields, blocks, source):
    """Match the explicitly labelled paid row, not the adjacent discount or item price."""
    from .intake_service import _append_candidate, _money

    labels = [block for block in blocks if "".join(block[0].split()).rstrip(":：") in {"实付款", "实付金额"}]
    if len(labels) != 1:
        return
    _, anchor = labels[0]

    def middle(box):
        return sum(point[1] for point in box) / len(box)

    height = max(point[1] for point in anchor) - min(point[1] for point in anchor)
    if height <= 0:
        return
    right = max(point[0] for point in anchor)
    row = sorted((block for block in blocks if min(p[0] for p in block[1]) >= right
                  and abs(middle(block[1]) - middle(anchor)) <= height * .6),
                 key=lambda block: min(p[0] for p in block[1]))
    text = " ".join(raw for raw, _ in row)
    totals = re.findall(r"合计\s*[:：]?\s*[￥¥]\s*([0-9,]+\.\d{2})(?![\d.])", text)
    if len(totals) == 1 and (value := _money(totals[0])) is not None:
        _append_candidate(fields, "total_amount", value, source + ":paid-row", text, {"box": anchor})



def _foreign_order_payment_row(fields, blocks, source):
    """On an order receipt, a single PayPal tender row directly before the order number gives its total."""
    from .intake_service import _append_candidate, _money

    anchors = [box for raw, box in blocks if raw.strip().casefold() == "paypal"]
    keys = [box for raw, box in blocks if re.match(r"^订单(?:号码|编号|号)", "".join(raw.split()))]
    if len(anchors) != 1 or len(keys) != 1:
        return
    anchor, key = anchors[0], keys[0]
    size = _height(anchor)
    gap = _middle(key) - _middle(anchor)
    if size <= 0 or not 0 < gap <= size * 7:
        return
    marker = r"(US\s*\$|USD|HKD|EUR|€)\s*(\d+(?:,\d{3})*\.\d{2})"
    totals = [(raw,box,match) for raw,box in blocks if (match:=re.fullmatch(marker,raw.strip()))
              and min(x for x,_ in box) > max(x for x,_ in anchor)
              and abs(_middle(box)-_middle(anchor)) <= size * .65]
    if len(totals)!=1:
        return
    raw,box,match=totals[0]
    value=_money(match[2])
    currency={"US$":"USD","€":"EUR"}.get("".join(match[1].split()), match[1])
    existing=fields.get("total_amount",{})
    candidates=[existing,*existing.get("conflicts",[])] if existing else []
    if not value or (fields.get("currency",{}).get("value") not in {None,currency}
                      or fields.get("currency",{}).get("conflicts")):
        return
    if candidates and all(re.fullmatch(marker, i["original_text"].strip()) for i in candidates):
        # Preserve visually distinct line prices/tax as provenance, not as total conflicts.
        fields.pop("total_amount")
        _append_candidate(fields,"total_amount",value,source+":tender-row",raw,{"box":box})
        fields["total_amount"]["non_total_candidates"]=candidates
    else:
        _append_candidate(fields,"total_amount",value,source+":tender-row",raw,{"box":box})
    _record_located_amount(fields, "currency", currency, source+":tender-row", raw, box)


def _middle(box):
    return sum(y for _,y in box) / len(box)


def _height(box):
    return max(y for _,y in box)-min(y for _,y in box)


def _card_local_amount(fields, blocks, source):
    """Find the currency-marked consumption amount below the consumption heading."""
    from .intake_service import _money

    anchors=[box for raw,box in blocks if "".join(raw.split())=="消费"]
    if len(anchors)!=1 or (size:=_height(anchors[0]))<=0:
        return
    anchor=anchors[0]
    candidates=[(raw,box,m) for raw,box in blocks if (m:=re.fullmatch(r"[￥¥]\s*([0-9,]+\.\d{2})",raw.strip()))
                and abs(box[0][0]-anchor[0][0]) <= size*2 and 0 < _middle(box)-_middle(anchor) <= size*4]
    if len(candidates)==1:
        raw,box,m=candidates[0]
        if (value:=_money(m[1])) is not None:
            _record_located_amount(fields, "transaction_amount", value, source+":consumption-row", raw, box)
            _record_located_amount(fields, "currency", "CNY", source+":consumption-row", raw, box)
