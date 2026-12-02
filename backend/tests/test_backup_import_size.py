"""整站备份上传与普通附件采用不同上限，恢复时不整包读入内存。"""
import asyncio
import json
import tempfile
import zipfile

from fastapi import HTTPException, UploadFile

from app.config import settings
from app.routers import data_io


def test_backup_larger_than_attachment_limit_reaches_restore(monkeypatch):
    with tempfile.TemporaryFile() as file:
        with zipfile.ZipFile(file, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("data.json", json.dumps({"version": data_io.EXPORT_VERSION}))
            with zf.open("padding.bin", "w") as padding:
                chunk = bytes(1024 * 1024)
                for _ in range(26):
                    padding.write(chunk)
        assert file.tell() > 25 * 1024 * 1024
        monkeypatch.setattr(data_io, "_restore", lambda db, zf, payload: {"accounts": 1})
        result = asyncio.run(data_io.import_data(UploadFile(file=file, filename="backup.zip"), db=None))
        assert result == {"success": True, "accounts": 1}


def test_backup_has_separate_explicit_upper_limit(monkeypatch):
    monkeypatch.setattr(settings, "max_backup_upload_bytes", 1024)
    with tempfile.TemporaryFile() as file:
        file.seek(1024)
        file.write(b"x")
        file.seek(0)
        try:
            asyncio.run(data_io.import_data(UploadFile(file=file, filename="oversized.zip"), db=None))
            assert False, "oversized backup should be rejected"
        except HTTPException as exc:
            assert exc.status_code == 413
            assert "备份" in exc.detail
