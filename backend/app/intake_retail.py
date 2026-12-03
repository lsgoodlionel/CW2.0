"""外文零售小票。原币合计独立于发票和银行交易金额。"""
import re
from decimal import Decimal

_CURRENCY = r"(?<![a-z])(?:rp\.?|idr|usd|eur|gbp|jpy|sgd|hkd|aud|cad|thb|myr|cny|rmb|€)(?![a-z])"
_HINT = re.compile(r"\b(?:cash(?:idr)?|change[d]?|tunai|kembalian|sub[ _-]?total|subttl|card payment|receipt|items?|qty)\b", re.I)
_TOTAL = re.compile(
    rf"^[ \t]*(?:grand[ \t]*total|total(?:[ \t]+(?:sa[li]e'?s|due|amount|bayar|\(\d+[ \t]*items?\)|\(qty[ \t]+\d+(?:[.,]\d+)?\)?[ \t]+))?)[ \t]{{0,10}}[:=]?\s{{0,10}}"
    rf"(?:{_CURRENCY}|[$£¥])?\s{{0,10}}(-?\d[\d.,]{{0,23}})[ \t]*(?:{_CURRENCY})?[ \t]*\r?$",
    re.I | re.M,
)


def _number(value):
    # Both comma and period occur as thousands separators on retail slips.
    for group, decimal in ((",", "."), (".", ",")):
        pattern = rf"-?(?:\d+|\d{{1,3}}(?:{re.escape(group)}\d{{3}})+)(?:{re.escape(decimal)}\d{{1,2}})?"
        if re.fullmatch(pattern, value):
            return format(Decimal(value.replace(group, "").replace(decimal, ".")), ".2f")
    return None


def _reversed_total(text):
    """OCR occasionally returns the right column before TOTAL. Require independent cash/change agreement."""
    number = r"([0-9][0-9.,]{0,23})"
    anchors = (rf"^{number}\s{{1,8}}TOTAL[ \t]*$",
               rf"^(?:CASH|TUNAI)\s{{1,8}}{number}$",
               rf"^(?:CHANGE[D]?|KEMBALIAN)\s{{1,8}}{number}$")
    hits = [list(re.finditer(pattern, text, re.I | re.M)) for pattern in anchors]
    if any(len(group) != 1 for group in hits):
        return []
    total, cash, change = [_number(group[0][1]) for group in hits]
    if total and cash and change and Decimal(total) == Decimal(cash) - Decimal(change):
        return hits[0]
    return []


def retail_candidates(text):
    hint = _HINT.search(text)
    if not hint:
        return
    totals = list(_TOTAL.finditer(text)) or _reversed_total(text)
    if not totals and not (re.search(r"\b(?:cash|tunai)\b", text, re.I)
                           and re.search(r"\b(?:change|kembalian)\b", text, re.I)):
        return
    yield "attachment_type", "零售小票", hint
    for match in totals[:20]:
        # Split OCR labels such as SUB\nTOTAL must not become grand totals.
        if re.search(r"\bsub\s*$", text[max(0, match.start()-30):match.start()], re.I):
            continue
        value = _number(match[1])
        if value:
            yield "receipt_total", value, match
    for match in re.finditer(_CURRENCY, text, re.I):
        code = match[0].upper().rstrip(".")
        yield "receipt_currency", {"RP": "IDR", "€": "EUR", "RMB": "CNY"}.get(code, code), match
