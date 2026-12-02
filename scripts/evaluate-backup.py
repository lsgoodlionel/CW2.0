"""本地单账套备份对照。历史凭证只作弱标签，输出不含原文。"""

import collections, hashlib, tempfile, zipfile, runpy, sys, io
from types import SimpleNamespace
from pathlib import Path
from decimal import Decimal

helper = SimpleNamespace(
    **runpy.run_path(str(Path(__file__).with_name("rehearse-migration.py")))
)
backup = Path(sys.argv[1])
if backup.stat().st_size > helper.MAX_ARCHIVE_BYTES:
    raise SystemExit("文件过大")
raw = backup.read_bytes()
d, _ = helper.inspect_backup(raw)
from app.intake_service import extract_pdf_fields

z = zipfile.ZipFile(io.BytesIO(raw))
c = collections.Counter()
seen = set()
with tempfile.TemporaryDirectory() as t:
    for a in d["attachments"]:
        k = a["kind"]
        if k not in ("invoice", "receipt"):
            continue
        member = helper._find_member(set(z.namelist()), a.get("archive_name", ""))
        if not member or z.getinfo(member).file_size > 20 * 1024 * 1024:
            continue
        b = z.read(member)
        h = hashlib.sha256(b).digest()
        if h in seen or not b.startswith(b"%PDF"):
            continue
        seen.add(h)
        p = Path(t) / "a.pdf"
        p.write_bytes(b)
        f = extract_pdf_fields(p)
        c[k] += 1
        for i in f:
            c[k + i] += 1
            if f[i].get("conflicts"):
                c[i + "conflict"] += 1
        for role in ("buyer", "seller"):
            if (
                d["company"].get("tax_number")
                and f.get(role + "_tax_id", {}).get("value")
                == d["company"]["tax_number"]
            ):
                c[role] += 1
        v = next((x for x in d["vouchers"] if x["ref"] == a["voucher_ref"]), None)
        if (
            v
            and v.get("status") == "posted"
            and len(v["entries"]) == 2
            and sum(
                x["kind"] == k and x["voucher_ref"] == a["voucher_ref"]
                for x in d["attachments"]
            )
            == 1
        ):
            c[k + "check"] += 1
            x = f.get(
                "total_amount" if k == "invoice" else "transaction_amount", {}
            ).get("value")
            if x and Decimal(str(x)) == sum(
                Decimal(str(l["debit"])) for l in v["entries"]
            ):
                c[k + "match"] += 1
print(c)
