"""经办人报销汇总表，仅用作原件关联依据。"""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from io import BytesIO
import re
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from openpyxl import load_workbook

from .intake_grouping import field
from .intake_relation_candidates import _file_sequence, _money

KINDS = {"发票": "invoice", "订单明细": "order", "行程单": "travel_itinerary", "支付记录": "payment_proof"}


def checked_archive(archive):
    items = archive.infolist()
    names = [i.filename.lower() for i in items]
    if (len(items) > 200 or len(set(names)) != len(names) or "xl/workbook.xml" not in names
            or sum(i.file_size for i in items) > 20_000_000
            or any(i.file_size > 4_000_000 or i.flag_bits & 1 or i.compress_type not in (ZIP_STORED, ZIP_DEFLATED) for i in items)
            or any("vba" in n or n.startswith(("xl/externallinks/", "xl/embeddings/", "xl/activex/")) for n in names)):
        return False
    for item in items:
        if item.filename.endswith((".xml", ".rels")):
            content = archive.read(item).upper()
            if b"\x00" in content or b"<!DOCTYPE" in content or b"<!ENTITY" in content or b"MACROENABLED" in content:
                return False
    return True


def recognize_manifest(path):
    raw = path.read_bytes()
    with ZipFile(BytesIO(raw)) as archive:
        if not checked_archive(archive):
            raise ValueError("汇总表结构或大小超出支持范围")
    book = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    try:
        sheet = book.worksheets[0]
        if (sheet.max_row or 0) > 505 or (sheet.max_column or 0) > 32:
            raise ValueError("汇总表超出 500 笔业务或 32 列")
        columns, rows, seen = {}, [], set()
        for line, cells in enumerate(sheet.iter_rows(max_row=505, max_col=32, values_only=True), 1):
            if not columns:
                if line <= 5 and all(k in cells for k in ("序号", "金额", "发票号码", "附件清单")):
                    columns = {key: cells.index(key) for key in ("序号", "金额", "发票号码", "附件清单")}
                continue
            seq = str(cells[columns["序号"]] or "").strip()
            if not seq.isdigit():
                continue
            number = int(seq)
            kinds = [KINDS.get(k.strip()) for k in re.split("[、,，]", str(cells[columns["附件清单"]]))]
            if number in seen or not 1 <= number <= 999 or len(rows) >= 500:
                raise ValueError("汇总表序号重复或超限")
            seen.add(number)
            try:
                amount = Decimal(str(cells[columns["金额"]]))
            except InvalidOperation:
                continue
            if (not all(kinds) or len(set(kinds)) != len(kinds) or not amount.is_finite()
                    or not 0 < amount < 10**16 or amount.as_tuple().exponent < -2):
                continue
            invoice = str(cells[columns["发票号码"]] or "").strip()
            if invoice.startswith("="):
                continue
            rows.append(dict(line=line, sequence=number, kinds=kinds, amount=str(amount), invoice=invoice))
        if not rows:
            raise ValueError("未识别到含序号、金额、发票号码和附件清单的有效业务行")
        return {"manifest_rows": {"value": rows, "source": "xlsx:sheet1", "original_text": "经办人汇总表"}}, "expense_manifest", []
    finally:
        book.close()


def manifest_groups(sheets, docs):
    by_seq = defaultdict(lambda: defaultdict(list))
    for doc in docs:
        seq = _file_sequence(doc)
        if seq:
            by_seq[int(seq)][doc.document_type].append(doc)
    for sheet in sheets:
        for row in (sheet.extracted_fields or {}).get("manifest_rows", {}).get("value", []):
            kinds = row["kinds"]
            options = by_seq[row["sequence"]]
            if len(kinds) < 2 or any(len(options[k]) != 1 for k in kinds):
                continue
            members = [options[k][0] for k in kinds]
            anchors = [doc for doc in members if doc.document_type in {"invoice", "travel_itinerary", "payment_proof"}]
            if not anchors or any(_money(doc) != Decimal(row["amount"]) for doc in anchors):
                continue
            if "invoice" in kinds and (not row["invoice"] or field(options["invoice"][0], "invoice_no") != row["invoice"]):
                continue
            yield members, sheet, row["line"]
