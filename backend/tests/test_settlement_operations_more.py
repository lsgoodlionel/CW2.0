"""只用合成原件，实际 ZIP 恢复后用两个独立数据库连接确认同一笔应付。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
from threading import Barrier
from time import monotonic, sleep
import zipfile

from fastapi import HTTPException
import pytest
from sqlalchemy import URL, create_engine, select
from sqlalchemy.orm import Session

from app import models
from app.config import settings
from app.database import Base
from app.intake_guard import ensure_postable, review_voucher
from app.intake_installment import build
from app.intake_models import IntakeDocument
from app.routers import data_io
from app.settlement_operations import MARKER, find_line, used
from tests.test_intake_reconcile import ledger  # noqa: F401
from app.settlement_operations_router import (
    SettlementConfirmation, SettlementRequest, settlement_confirm, settlement_plan,
)
from app.tenant import install_tenant_isolation, set_current_tenant
from tests.test_settlement_operations import prepare


def _confirmation(db, doc_id, origin_no):
    request = SettlementRequest(origin_no=origin_no, kind="分次付款", document_ids=[doc_id])
    result = settlement_plan(doc_id, request, db, None)
    assert result["proposal"]["ready_to_save"], result["proposal"]["missing"]
    return SettlementConfirmation(**request.model_dump(), token=result["token"])


@pytest.fixture
def source(ledger, tmp_path, monkeypatch):
    install_tenant_isolation()
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(settings, "deploy_mode", "saas")
    db = ledger[0]
    # 让源库的主键从较大的值开始，压实后旧 ID 在目标库不再有效。
    spacer = models.Voucher(id=501, tenant_id=1, voucher_no="占位", voucher_date=date(2026, 1, 1))
    db.add_all([models.Tenant(id=1, name="隔离测试", code="demo"), spacer])
    db.flush()
    db, _, origin, pay = prepare(ledger)
    db.delete(spacer)
    db.commit()
    assert origin.id > 501
    return db, origin, pay


def _restore(engine, snapshot):
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(models.Tenant(id=1, name="隔离测试", code="demo"))
        db.commit()
        with zipfile.ZipFile(io.BytesIO(snapshot)) as archive:
            assert archive.testzip() is None
            data_io._restore(db, archive, json.loads(archive.read("data.json")))


DATABASES = pytest.mark.parametrize("postgres", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.getenv("CW_SETTLEMENT_TEST_PG") != "1", reason="设置 CW_SETTLEMENT_TEST_PG=1 使用本机已缓存 PostgreSQL"))],
    ids=["sqlite", "postgres"])


@DATABASES
def test_zip_restore_relinks_and_preserves_reserved_and_posted(source, tmp_path, postgres):
    before, origin, pay = source
    old_id, number = origin.id, origin.voucher_no
    for i, value in enumerate(("30.00", "40.00"), 1):
        receipt = pay(i, value)
        result = settlement_confirm(receipt.id, _confirmation(before, receipt.id, number), before, None)
        draft = before.get(models.Voucher, result["voucher_id"])
        review_voucher(before, draft.id, None)
        ensure_postable(before, draft)
        if i == 1:
            draft.status = "posted"
            before.commit()
    pay(3, "30.01")
    pay(4, "30.00")
    before.commit()
    blob = data_io.build_backup_zip(before)
    with _isolated_engine(tmp_path, postgres) as engine:
        _restore(engine, blob)
        with Session(engine) as db:
            original, line = find_line(db, 1, number, 1)
            assert original.id != old_id and db.get(models.Voucher, old_id) is None
            assert used(db, 1, original, line) == (Decimal("30"), Decimal("40"))
            links = db.scalars(select(models.VoucherLink)).all()
            assert len(links) == 2 and all(link.target_id == original.id for link in links)
            drafts = db.query(models.Voucher).filter_by(status="draft").all()
            assert len(drafts) == 1
            draft = drafts[0]
            with pytest.raises(HTTPException, match="核对"):
                ensure_postable(db, draft)
            review_voucher(db, draft.id, None)
            ensure_postable(db, draft)
            payments = db.query(IntakeDocument).filter_by(document_type="payment").all()
            assert len(payments) == 4
            for doc in payments:
                assert Path(doc.stored_path).is_file()
                if doc.voucher_id:
                    assert doc.extracted_fields[MARKER][0]["origin_no"] == number
            pending = {d.extracted_fields["transaction_amount"]["value"]: d for d in payments if not d.voucher_id}
            with pytest.raises(HTTPException, match="剩余"):
                build(db, [pending["30.01"]], number, "分次付款")
            final = pending["30.00"]
            result = settlement_confirm(final.id, _confirmation(db, final.id, number), db, None)
            assert result["settlements"][0]["remaining"] == "0.00"
            assert used(db, 1, original, line) == (Decimal("30"), Decimal("70"))
            original.note = "修改后的来源"
            db.flush()
            with pytest.raises(HTTPException, match="变化"):
                used(db, 1, original, line)


@contextmanager
def _isolated_engine(tmp_path, postgres):
    if not postgres:
        engine = create_engine("sqlite:///" + str(tmp_path / "concurrent.sqlite"),
                               connect_args={"timeout": 15})
        try:
            yield engine
        finally:
            engine.dispose()
        return

    # 显式开启时也只允许本机缓存镜像和临时数据目录，不连接现有账套。
    password = secrets.token_urlsafe(32)
    cid = subprocess.check_output([
        "docker", "run", "--rm", "-d", "--pull=never", "--tmpfs", "/var/lib/postgresql/data",
        "-e", "POSTGRES_PASSWORD", "-p", "127.0.0.1::5432", "postgres:16-alpine",
    ], text=True, env={**os.environ, "POSTGRES_PASSWORD": password}).strip()
    try:
        deadline = monotonic() + 45
        while subprocess.run(["docker", "exec", cid, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                             capture_output=True, timeout=5).returncode:
            if monotonic() > deadline:
                pytest.fail("临时 PostgreSQL 未就绪")
            sleep(0.3)
        port = int(subprocess.check_output(["docker", "port", cid, "5432/tcp"], text=True).strip().split(":")[-1])
        engine = create_engine(URL.create("postgresql+psycopg", username="postgres", password=password,
                                          host="127.0.0.1", port=port, database="postgres"),
                               connect_args={"options": "-c statement_timeout=15000"})
        try:
            yield engine
        finally:
            engine.dispose()
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=True, timeout=20)


@DATABASES
def test_concurrent_seventy_against_one_hundred(source, tmp_path, postgres):
    db, origin, pay = source
    number = origin.voucher_no
    pay(1, "70.00")
    pay(2, "70.00")
    db.commit()
    with _isolated_engine(tmp_path, postgres) as engine:
        _restore(engine, data_io.build_backup_zip(db))
        with Session(engine) as plan_db:
            ids = plan_db.scalars(select(IntakeDocument.id).where(IntakeDocument.document_type == "payment")).all()
            assert len(ids) == 2
            confirmations = [_confirmation(plan_db, i, number) for i in ids]
        barrier = Barrier(2, timeout=10)

        def confirm(payload):
            set_current_tenant(1)
            try:
                with Session(engine, autoflush=False, expire_on_commit=False) as work:
                    work.connection()
                    barrier.wait()
                    try:
                        return settlement_confirm(payload.document_ids[0], payload, work, None)["status"]
                    except HTTPException as error:
                        work.rollback()
                        assert error.status_code == 409
                        assert "剩余" in error.detail or "余额" in error.detail
                        return "review"
            finally:
                set_current_tenant(None)

        with ThreadPoolExecutor(max_workers=2) as executor:
            assert sorted(executor.map(confirm, confirmations)) == ["draft", "review"]
        with Session(engine) as check:
            assert check.query(models.Voucher).filter_by(status="draft").count() == 1
            assert check.query(models.VoucherLink).count() == check.query(models.Attachment).count() == 1
            original, line = find_line(check, 1, number, 1)
            assert used(check, 1, original, line) == (Decimal(0), Decimal("70.00"))
            remaining = check.query(IntakeDocument).filter_by(document_type="payment", voucher_id=None).one()
            preview = settlement_plan(remaining.id, SettlementRequest(
                document_ids=[remaining.id], kind="分次付款", origin_no=number), check, None)
            assert not preview["token"] and not preview["proposal"]["ready_to_save"]
            assert "剩余" in preview["proposal"]["missing"][0]
