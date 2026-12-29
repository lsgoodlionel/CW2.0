"""只生成初审预凭证。原件归属、分录和账簿由后续独立流程处理。"""
import hashlib
import json
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from .intake_grouping import field, is_red
from .intake_relation_candidates import _money, _file_sequence, _identifiers_disagree

SNAPSHOT = "_pre_vouchers"
REVIEW = "_pre_voucher_review"


@lru_cache(maxsize=128)
def _pdf_numbers(path, digest, size, modified):
    from pypdf import PdfReader
    try:
        with open(path, "rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                return {}
            stream.seek(0)
            numbers = {}
            for page_number, page in enumerate(PdfReader(stream).pages[:5], 1):
                for match in re.finditer(r"(?<![A-Za-z0-9])[A-Za-z0-9-]{8,40}(?![A-Za-z0-9])",
                                         page.extract_text() or ""):
                    if any(c.isdigit() for c in match[0]):
                        numbers.setdefault(match[0], (page_number, match.start(), match.end()))
            return numbers
    except Exception:
        return {}


def reverse_orders(docs):
    orders = defaultdict(list)
    for doc in docs:
        if doc.document_type == "order" and field(doc, "order_no"):
            orders[field(doc, "order_no")].append(doc)
    if not orders:
        return
    for bill in docs:
        if bill.document_type != "invoice" or field(bill, "order_no") or bill.mime_type != "application/pdf":
            continue
        try:
            stat = Path(bill.stored_path).stat()
        except OSError:
            continue
        if not 0 < stat.st_size == bill.size_bytes <= 2_000_000:
            continue
        numbers = _pdf_numbers(bill.stored_path, bill.sha256, stat.st_size, stat.st_mtime_ns)
        excluded = {field(bill, key) for key in ("invoice_no", "seller_tax_id", "buyer_tax_id")}
        for number in (numbers.keys() - excluded) & orders.keys():
            for order in orders[number]:
                if _money(bill) and _money(bill) == _money(order):
                    page, start, end = numbers[number]
                    yield [bill, order], f"同额订单的完整编号位于发票第 {page} 页文本第 {start + 1}–{end} 字符"


def _days(doc):
    raw = [field(doc, key) for key in ("order_date", "order_paid_on", "transaction_on")]
    raw.extend(field(doc, "platform_dates").split("|"))
    days = set()
    for value in raw:
        try:
            days.add(date.fromisoformat(value))
        except ValueError:
            pass
    return days


def platform_payments(docs):
    banks = defaultdict(list)
    for bank in docs:
        if bank.document_type not in {"payment_proof", "payment"} or not _money(bank):
            continue
        descriptor = field(bank, "statement_descriptor").upper()
        if "PAYPAL" in descriptor or re.search(r"\bPP\s*\*", descriptor):
            for day in _days(bank):
                banks[day.toordinal()].append((bank, descriptor))
    for order in docs:
        if (order.document_type != "order" or not field(order, "order_no")
                or not (field(order, "payment_provider") == "PayPal" or field(order, "merchant_receipt"))):
            continue
        seen = set()
        for day in _days(order):
            for ordinal in range(day.toordinal()-3, day.toordinal()+4):
                for bank, descriptor in banks.get(ordinal, []):
                    if bank.id in seen or (field(order, "merchant_receipt") and "APPLE" not in descriptor):
                        continue
                    if _identifiers_disagree([order, bank]):
                        continue
                    same_seq = _file_sequence(order) and _file_sequence(order) == _file_sequence(bank)
                    if not field(order, "payment_provider") and not same_seq:
                        continue
                    currency = field(order, "receipt_currency") or field(order, "currency")
                    price = field(order, "receipt_total") or field(order, "total_amount")
                    same_currency = currency in {"USD", "CNY", "EUR"} and currency == field(bank, "original_currency")
                    if same_currency and price and field(bank, "original_amount"):
                        try:
                            if Decimal(price) != Decimal(field(bank, "original_amount")):
                                continue
                        except InvalidOperation:
                            continue
                    seen.add(bank.id)
                    yield [order, bank], "支付渠道与日期窗口相符，请逐项核对日期含义、原币、结算金额及付款人"


def trip_pairs(docs):
    bills = defaultdict(list)
    for bill in docs:
        if bill.document_type == "invoice" and _money(bill) and _file_sequence(bill):
            if re.search("客运|交通运输|网约车|出租车", field(bill, "description")):
                bills[_file_sequence(bill), _money(bill)].append(bill)
    for trip in docs:
        if trip.document_type != "travel_itinerary":
            continue
        for bill in bills.get((_file_sequence(trip), _money(trip)), []):
            try:
                first = date.fromisoformat(field(trip, "service_from"))
                last = date.fromisoformat(field(trip, "service_until"))
                issued = date.fromisoformat(field(bill, "issued_on"))
            except ValueError:
                continue
            ref = field(trip, "reference_invoice_no") or field(trip, "invoice_no")
            if first <= last <= issued and (not ref or ref == field(bill, "invoice_no")):
                operator = field(trip, "travel_operator")
                identity = "行程运营方与销方全称一致；" if operator and operator == field(bill, "seller_name") else ""
                yield [bill, trip], identity + "行程日期、运输项目、整理序号及金额相符，请初审平台与开票主体、商品行冲突及公务用途"


def lodging_pairs(docs):
    orders = defaultdict(list)
    bills = []
    for doc in docs:
        if doc.document_type not in {"order", "invoice"}:
            continue
        fields = doc.extracted_fields or {}
        keys = ("lodging_name", "check_in", "check_out")
        if any(isinstance(fields.get(k), dict) and fields[k].get("conflicts")
               for k in (*keys, "currency", "total_amount", "order_total", "transaction_amount")):
            continue
        name, start, end = (field(doc, k) for k in keys)
        amount = _money(doc)
        if not (name and start and end and start < end and amount):
            continue
        key = (name, start, end, amount)
        if doc.document_type == "order":
            orders[key].append(doc)
        elif "住宿" in field(doc, "description"):
            bills.append((key, doc))
    for key, bill in bills:
        for order in orders[key]:
            currencies = {field(d, "currency") for d in (bill, order)} - {""}
            if len(currencies) <= 1:
                yield [bill, order], "酒店全称、入住日、离店日和金额相符，请初审入住人、公务用途、币种和付款归属"


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def preliminary_rows(pool, tenant, selected, rows):
    from .intake_manifest import manifest_groups

    by_id = {d.id: d for d in pool if d.tenant_id == tenant}
    selected = set(selected)
    reserved = {k for r in rows if r.get("action") or r.get("manual_group_id") or r.get("prior_voucher_ids")
                for k in r["document_ids"]}
    docs = [d for d in by_id.values() if d.id not in reserved and not (d.voucher_id or d.expense_claim_id)
            and d.status in (None, "needs_review", "recognized", "unassigned") and not is_red(d)
            and not (d.extracted_fields or {}).get("_manual_relation")]
    eligible = {d.id for d in docs}
    choices = {}
    covered = set()
    for row in rows:
        ids = tuple(sorted(row["document_ids"]))
        if len(ids) > 1 and set(ids) <= eligible and row["evidence"]:
            choices[ids] = (row, [])
            covered.update(ids)

    def add(members, reason, source=None):
        ids = tuple(sorted(d.id for d in members))
        if (_identifiers_disagree(members) or set(ids).intersection(covered) and ids not in choices):
            return
        if len(choices) >= 5000 and ids not in choices:
            from fastapi import HTTPException
            raise HTTPException(409, "关联组合过多，请用明确的业务编号或汇总表核对")
        if ids not in choices:
            choices[ids] = (dict(action=None, invoice_id=None, claim_id=None, document_ids=list(ids),
                                 open_prefill=False, context="未说明", evidence=[], issues=[]), [])
        row, refs = choices[ids]
        if reason not in row["evidence"]:
            row["evidence"].append(reason)
        if source and source not in refs:
            refs.append(source)

    sheets = [d for d in docs if d.document_type == "expense_manifest"]
    for members, sheet, line in manifest_groups(sheets, list(by_id.values())):
        if not all(d.id in eligible for d in members):
            continue
        add(members, f"经办人汇总表 #{sheet.id} 第 {line} 行与附件清单、序号及金额相符", (sheet.id, line))
    for rule in (reverse_orders, platform_payments, trip_pairs, lodging_pairs):
        for members, reason in rule(docs):
            add(members, reason)

    by_member = defaultdict(set)
    ranks = {}
    for ids, (_, refs) in choices.items():
        sequences = {_file_sequence(by_id[k]) for k in ids}
        ranks[ids] = 2 if refs else int(len(sequences) == 1 and "" not in sequences)
        for key in ids:
            by_member[key].add(ids)
    built = []
    shown = set()
    for ids, (row, refs) in choices.items():
        if not (selected.intersection(ids) or any(i in selected for i, _ in refs)):
            continue
        rivals = sorted(set().union(*(by_member[k] for k in ids)) - {ids})
        if any(ranks[other] > ranks[ids] for other in rivals):
            continue
        members = [by_id[k] for k in ids]
        scope = [*members, *(by_id[i] for i in sorted({i for i, _ in refs}))]
        identity = _fingerprint([tenant, sorted(d.sha256 for d in members)])[:20]
        facts = [{k: field(d, k) for k in ("order_no", "invoice_no", "order_date", "order_paid_on",
                  "transaction_on", "payer_name", "payee_name", "transaction_no", "payment_provider", "service_from", "service_until", "lodging_name", "check_in", "check_out", "platform_dates", "total_amount",
                  "receipt_total", "receipt_currency", "tax_amount", "net_amount", "description", "transaction_amount", "original_amount",
                  "currency", "original_currency", "merchant", "travel_platform", "travel_operator", "seller_name", "statement_descriptor") if field(d, k)}
                 for d in members]
        if row["context"] == "未说明":
            types = {d.document_type for d in members}
            if all(field(d, "lodging_name") for d in members):
                row["context"] = "住宿费用待核对"
            elif "travel_itinerary" in types:
                row["context"] = "出行费用待核对"
            elif any(field(d, "merchant_receipt") or field(d, "payment_provider") == "PayPal" for d in members):
                row["context"] = "平台消费待核对"
            elif {"invoice", "order"} <= types:
                row["context"] = "订单采购待核对"
        version = _fingerprint([identity, row["context"], row["issues"], row["evidence"], refs, rivals, [(d.id, d.sha256, d.warnings,
                     {k: v for k, v in (d.extracted_fields or {}).items() if not k.startswith("_pre_voucher")})
                     for d in scope]])
        if (members[0].extracted_fields or {}).get(REVIEW, {}).get(identity) == version:
            for member in members:
                if member.id in selected and not any(r["document_ids"] == [member.id] for r in rows):
                    built.append(dict(action=None, invoice_id=None, claim_id=None, document_ids=[member.id],
                                      open_prefill=False, context="未说明", evidence=[], issues=["此前匹配已排除，请核对其他关联依据"]))
            continue
        row["document_ids"] = list(ids)
        row["pre_voucher"] = dict(number="预-"+identity, token=version, facts=facts, sources=refs, context=row["context"],
                                  alternatives=[list(keys) for keys in rivals], status="pending")
        if rivals:
            row["issues"] = list(dict.fromkeys([*row["issues"], "有竞争候选，请核实实际对应原件"]))
        built.append(row)
        shown.update(ids)
    return [r for r in rows if tuple(sorted(r["document_ids"])) not in choices
            and not (len(r["document_ids"]) == 1 and r["document_ids"][0] in shown)] + built
