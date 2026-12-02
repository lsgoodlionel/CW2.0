"""迁移预检与隔离恢复的安全边界。"""

import hashlib
import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).with_name("rehearse-migration.py")
SPEC = importlib.util.spec_from_file_location("rehearse_migration", MODULE_PATH)
migration = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(migration)


def archive(payload, files=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as output:
        output.writestr("data.json", json.dumps(payload))
        for name, data in (files or {}).items():
            output.writestr(name, data)
    return buffer.getvalue()


def test_legacy_backup_preflight_and_isolated_restore():
    payload = {"version": 26, "accounts": [], "vouchers": [], "attachments": [],
               "intake_documents": [], "archive_exports": []}
    original = archive(payload)
    assert migration.inspect_backup(original)[1]["vouchers"] == 0
    assert migration.rehearse(original)["vouchers"] == 0


def test_intake_hash_mismatch_blocks_before_restore():
    payload = {"version": 27, "intake_documents": [{
        "archive_name": "intake/1.xml", "sha256": hashlib.sha256(b"real").hexdigest()}]}
    with pytest.raises(migration.MigrationError, match="哈希"):
        migration.inspect_backup(archive(payload, {"intake/1.xml": b"altered"}))


def test_unsafe_path_and_unknown_version_rejected():
    with pytest.raises(migration.MigrationError, match="不安全"):
        migration.inspect_backup(archive({"version": 27}, {"../outside": b"x"}))
    with pytest.raises(migration.MigrationError, match="不兼容"):
        migration.inspect_backup(archive({"version": 999}))


def test_v27_financial_rule_survives_isolated_rehearsal():
    payload = {"version": 27, "tenants": [{"ref": 1, "name": "测试", "code": "default"}],
        "accounts": [
            {"code": "6602", "name": "管理费用", "category": "profit", "direction": "debit"},
            {"code": "2202", "name": "应付账款", "category": "liability", "direction": "credit"}],
        "financial_rules": [{"tenant_ref": 1, "name": "租赁未付款", "version": 1,
            "status": "approved", "signal": "服务器租赁", "role": "buyer", "event": "unpaid",
            "lines": [{"side": "debit", "account_code": "6602", "amount_basis": "manual"},
                      {"side": "credit", "account_code": "2202", "amount_basis": "manual"}],
            "rationale": "测试", "created_at": "2026-12-02T00:00:00",
            "approved_at": "2026-12-02T00:00:00"}]}
    assert migration.rehearse(archive(payload))["financial_rules"] == 1
