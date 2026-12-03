"""本地评估可信 CW 账簿归档或 CORD 标注与原图。只输出分类计数。"""
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.intake_service import detect_file_type, recognize


def archive_counts(path):
    counts = Counter()
    seen = set()
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory() as tmp:
        manifest, = [n for n in archive.namelist() if n.endswith(".json")]
        if sum(i.file_size for i in archive.infolist()) > 2 * 1024**3:
            raise ValueError("归档过大")
        for row in json.loads(archive.read(manifest)):
            if not row.get("attachment_id"):
                continue
            counts["引用"] += 1
            if archive.getinfo(row["path"]).file_size > 20 * 1024**2:
                counts["过大"] += 1
                continue
            data = archive.read(row["path"])
            digest = hashlib.sha256(data).digest()
            if digest in seen:
                continue
            seen.add(digest)
            kind = detect_file_type(data)
            predicted = "unsupported"
            if kind:
                sample = Path(tmp) / ("doc." + kind)
                sample.write_bytes(data)
                _, predicted, _ = recognize(sample, kind)
            label = row.get("kind")
            if label not in {"银行回单", "发票", "合同", "完税证明", "审批记录"}:
                label = "其他"
            counts[label + "/" + predicted] += 1
    return counts


def cord_counts(path):
    counts = Counter()
    for row in json.loads(path.read_text())["rows"]:
        sample = path.parent / f"cord-{int(row['row_idx'])}.png"
        fields, kind, _ = recognize(sample, detect_file_type(sample.read_bytes()))
        counts[kind] += 1
        total = json.loads(row["row"]["ground_truth"])["gt_parse"].get("total", {})
        if isinstance(total, dict) and total.get("total_price"):
            counts["合计标注"] += 1
            # 独立归一化标注，避免与识别器共享数值解析错误。
            expected = re.sub(r"(?i)^rp[. ]*", "", total["total_price"].strip())
            expected = re.sub(r"[,\.](?=\d{3}(?:\D|$))", "", expected).replace(",", ".")
            actual = fields.get("receipt_total", {})
            try:
                gold = Decimal(expected)
            except InvalidOperation:
                counts["合计标注格式待核"] += 1
                continue
            if actual.get("value") and not actual.get("conflicts"):
                counts["唯一合计候选"] += 1
                counts["合计匹配"] += gold == Decimal(actual["value"])
    return counts


if __name__ == "__main__":
    path = Path(sys.argv[1])
    print(json.dumps(archive_counts(path) if path.suffix == ".zip" else cord_counts(path), ensure_ascii=False))
