#!/usr/bin/env python3
"""只在临时 SQLite 与上传目录中预检、恢复并回导 CW 备份。

用法: python scripts/rehearse-migration.py /path/to/finance-backup.zip
不会连接运行中的 CW/CW2 服务，不输出业务字段或密钥。
"""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import hashlib
import io
import json
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_EXPANDED_BYTES = 2 * 1024 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 50_000
COUNT_KEYS = ("accounts", "customers", "vouchers", "attachments",
              "expense_claims", "intake_documents", "intake_batch_groups",
              "financial_rules", "archive_exports")


class MigrationError(ValueError):
    pass


def _find_member(names: set[str], name: str) -> str | None:
    if not name or name.startswith("/") or ".." in PurePosixPath(name).parts:
        return None
    if name in names:
        return name
    matches = [part for part in names if part.endswith("/" + name)]
    return min(matches, key=len) if matches else None


def _hash_member(archive: zipfile.ZipFile, name: str) -> str:
    digest = hashlib.sha256()
    with archive.open(name) as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_backup(raw: bytes) -> tuple[dict, dict[str, int]]:
    """校验结构、版本和已有的原件哈希；不信任 zip 成员路径。"""
    if len(raw) > MAX_ARCHIVE_BYTES:
        raise MigrationError("备份包超过本地演练大小上限")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise MigrationError("无效 ZIP 备份") from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_MEMBERS or sum(item.file_size for item in entries) > MAX_EXPANDED_BYTES:
            raise MigrationError("备份包展开规模超过本地演练上限")
        names = [item.filename for item in entries if not item.is_dir()]
        if len(names) != len(set(names)):
            raise MigrationError("ZIP 成员名称重复")
        for item in entries:
            path = PurePosixPath(item.filename)
            if (item.filename.startswith("/") or ".." in path.parts or
                    (item.external_attr >> 16) & 0o170000 == 0o120000):
                raise MigrationError("ZIP 含不安全成员路径或符号链接")
        available = set(names)
        data_member = _find_member(available, "data.json")
        if data_member is None:
            raise MigrationError("备份缺少 data.json")
        if archive.getinfo(data_member).file_size > MAX_JSON_BYTES:
            raise MigrationError("备份清单超过上限")
        try:
            payload = json.loads(archive.read(data_member))
        except (ValueError, UnicodeDecodeError) as exc:
            raise MigrationError("备份清单无法解析") from exc
        if not isinstance(payload, dict):
            raise MigrationError("备份清单格式错误")
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
        from app.routers.data_io import SUPPORTED_VERSIONS
        if payload.get("version") not in SUPPORTED_VERSIONS:
            raise MigrationError("备份版本不兼容")
        for key in COUNT_KEYS:
            if not isinstance(payload.get(key, []), list):
                raise MigrationError("备份清单列表格式错误")
        for key in ("intake_documents", "archive_exports"):
            for entry in payload.get(key, []):
                if not isinstance(entry, dict):
                    raise MigrationError("备份原件索引格式错误")
                member = _find_member(available, entry.get("archive_name", ""))
                if member is None:
                    raise MigrationError("备份中有原件缺失")
                if _hash_member(archive, member) != entry.get("sha256"):
                    raise MigrationError("备份中有原件哈希不符")
        for entry in payload.get("attachments", []):
            if not isinstance(entry, dict):
                raise MigrationError("备份附件索引格式错误")
            if entry.get("archive_name") and not _find_member(available, entry["archive_name"]):
                raise MigrationError("备份中有附件缺失")
        return payload, {key: len(payload.get(key, [])) for key in COUNT_KEYS}


def _replay(db, archive, payload):
    """单账套历史关联仅用于选组。禁止调用模型、保存凭证和输出业务字段。"""
    from collections import Counter, defaultdict
    from unittest.mock import patch
    from app.intake_service import ingest
    from app.intake_draft_proposal import draft_proposal
    from app.seed_financial_rules import seed_financial_rule_presets
    from app.tenant import set_current_tenant

    set_current_tenant(1)
    seed_financial_rule_presets(db)
    db.commit()
    groups = defaultdict(list)
    counts = Counter()
    names = set(archive.namelist())
    for attachment in payload.get("attachments", []):
        expected = {"receipt": "payment", "invoice": "invoice"}.get(attachment.get("kind"))
        member = _find_member(names, attachment.get("archive_name") or "")
        if not expected or not member or archive.getinfo(member).file_size > 20 * 1024 * 1024:
            continue
        content = archive.read(member)
        if not content.startswith(b"%PDF"):
            continue
        doc, duplicate = ingest(db, content, "sample.pdf")
        if duplicate:
            counts["重复或已有收集记录"] += 1
            continue
        counts[expected] += 1
        counts["分类与历史一致"] += doc.document_type == expected
        if attachment.get("voucher_ref") is not None:
            groups[attachment["voucher_ref"]].append(doc.id)
    with patch("app.intake_draft_proposal.suggest_account", return_value=None):
        from app.intake_reconcile import reconcile
        from fastapi import HTTPException
        historical = {i: ref for ref, items in groups.items() for i in items}
        if 0 < len(historical) <= 100:
            try:
                matched = reconcile(db, 1, list(historical), True)
                pairs = [r["document_ids"] for r in matched if len(r["document_ids"]) == 2]
                counts["双件关联候选"] = len(pairs)
                counts["双件同历史凭证"] = sum(a in historical and b in historical
                    and historical[a] == historical[b] for a, b in pairs)
                counts["可批量处理"] = sum(bool(r["action"]) for r in matched)
            except HTTPException:
                counts["跨批次匹配未完成"] += 1
        for ids in groups.values():
            proposal = draft_proposal(db, ids)
            counts["历史组"] += 1
            counts["命中历史附件"] += any(w.startswith("相同原件") for w in proposal["warnings"])
            counts["摘要"] += bool(proposal["note"])
            counts["匹配往来档案"] += bool(proposal.get("customer_id"))
            counts["分录候选"] += bool(proposal["entries"])
            counts["可保存草稿"] += proposal["ready_to_save"]
    print(json.dumps(counts, ensure_ascii=False))


def rehearse(raw: bytes, replay=False) -> dict[str, int]:
    """只向临时路径恢复并回导；原备份及已有数据库保持不变。"""
    _, before = inspect_backup(raw)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app import models, intake_models, intake_group_models, intake_guard, llm_settings, financial_rules  # noqa: F401
    from app.config import settings
    from app.database import Base
    from app.routers import data_io
    from app.tenant import install_tenant_isolation, set_current_tenant

    install_tenant_isolation()
    with tempfile.TemporaryDirectory(prefix="cw2-migration-") as directory:
        root = Path(directory)
        engine = create_engine(f"sqlite:///{root / 'rehearsal.db'}")
        Base.metadata.create_all(engine)
        old_upload_dir, old_mode = settings.upload_dir, settings.deploy_mode
        settings.upload_dir = str(root / "uploads")
        settings.deploy_mode = "private"
        try:
            set_current_tenant(None)
            with Session(engine) as db, zipfile.ZipFile(io.BytesIO(raw)) as archive:
                data_member = data_io._find_member(archive, "data.json")
                payload = json.loads(archive.read(data_member))
                # 恢复例程会打印初始管理员提示；演练不向终端回显配置或业务内容。
                with redirect_stdout(io.StringIO()):
                    data_io._restore(db, archive, payload)
                exported = data_io.build_backup_zip(db)
                if replay:
                    _replay(db, archive, payload)
            _, after = inspect_backup(exported)
            if before != after:
                raise MigrationError("隔离恢复后的对象计数与原备份不一致")
            return after
        finally:
            set_current_tenant(None)
            settings.upload_dir, settings.deploy_mode = old_upload_dir, old_mode
            engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path, help="应用导出的 ZIP 备份路径")
    parser.add_argument("--replay", action="store_true", help="隔离回放单账套发票及回单 PDF")
    args = parser.parse_args()
    try:
        if args.backup.stat().st_size > MAX_ARCHIVE_BYTES:
            raise MigrationError("备份包超过本地演练大小上限")
        counts = rehearse(args.backup.read_bytes(), args.replay)
    except (MigrationError, OSError, zipfile.BadZipFile, KeyError) as exc:
        print(f"迁移演练失败：{exc}", file=sys.stderr)
        return 1
    print("隔离迁移演练通过；恢复并回导后的对象计数：" +
          "、".join(f"{key}={value}" for key, value in counts.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
