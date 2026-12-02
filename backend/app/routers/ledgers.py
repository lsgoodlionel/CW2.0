"""会计账簿 API:按种类/年月季生成与导出 Excel。"""
from urllib.parse import quote
import hashlib
import json
import os
from pathlib import Path

from fastapi import APIRouter, Depends, Query, HTTPException
from fastapi.responses import StreamingResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field

from ..database import get_db
from .. import ledgers, ledger_excel, ledger_pdf, ledger_archive, archive_preview as archive_view, reports_cn, auth_svc, models
from ..attach_svc import upload_root
from ..tenant import get_current_tenant
from ..config import DEFAULT_TENANT_ID, is_saas
from ..auth_mw import current_user
from ..schemas_read import LedgerOut, LedgerTypesOut

router = APIRouter(prefix="/api/ledgers", tags=["ledgers"])


class ArchiveRequest(BaseModel):
    ledger_type: str = "all"
    report_type: str = "year"
    year: int
    month: int | None = None
    quarter: int | None = None
    account_code: str | None = None
    mode: str = "subject"
    folder_names: dict[str, str] = Field(default_factory=dict)
    fonds_no: str | None = Field(default=None, max_length=60)
    catalog_no: str | None = Field(default=None, max_length=60)


class ArchiveFileRequest(ArchiveRequest):
    path: str = Field(min_length=1, max_length=500)


def _archive_params(payload: ArchiveRequest):
    if payload.ledger_type != "all" and payload.ledger_type not in ledgers.LEDGER_TYPES:
        raise HTTPException(status_code=400, detail="未知账簿种类")
    if payload.mode not in ("subject", "date"):
        raise HTTPException(status_code=400, detail="归档方式须为费用科目或日期")
    if len(payload.folder_names) > 200 or any(len(v) > 160 for v in payload.folder_names.values()):
        raise HTTPException(status_code=400, detail="目录设置过长")
    return _period(payload.report_type, payload.year, payload.month, payload.quarter)


def _guard_archive(user, items):
    if user is None or user.is_super_admin:
        return
    if not auth_svc.user_has(user, "voucher", "view"):
        raise HTTPException(status_code=403, detail="需要记账凭证查看权限")
    if any(i.get("source") == "关联合同" for i in items) and not auth_svc.user_has(user, "contract", "view"):
        raise HTTPException(status_code=403, detail="归档包含合同附件，需要合同查看权限")


def _archive_tenant_id():
    tid = get_current_tenant()
    if tid is None and is_saas():
        raise HTTPException(status_code=400, detail="请先选择租户")
    return tid or DEFAULT_TENANT_ID


def _period(report_type: str, year: int, month: int | None, quarter: int | None):
    if report_type not in ("month", "quarter", "year"):
        raise HTTPException(status_code=400, detail="report_type 必须是 month/quarter/year")
    if report_type == "month" and not (month and 1 <= month <= 12):
        raise HTTPException(status_code=400, detail="月度账需提供 1-12 的 month")
    if report_type == "quarter" and not (quarter and 1 <= quarter <= 4):
        raise HTTPException(status_code=400, detail="季度账需提供 1-4 的 quarter")
    return reports_cn.build_period(report_type, year, month, quarter)


@router.get("/types", responses={200: {"model": LedgerTypesOut}})
def ledger_types():
    return ledgers.LEDGER_TYPES


@router.get("", responses={200: {"model": LedgerOut}})
def get_ledger(
    ledger_type: str = Query("general"),
    report_type: str = Query("month"),
    year: int = Query(...),
    month: int | None = None,
    quarter: int | None = None,
    account_code: str | None = None,
    db: Session = Depends(get_db),
):
    if ledger_type not in ledgers.LEDGER_TYPES:
        raise HTTPException(status_code=400, detail="未知账簿种类")
    period = _period(report_type, year, month, quarter)
    return ledgers.attach_cells(ledgers.build_ledger(db, ledger_type, period, account_code))


@router.get("/export-excel")
def export_excel(
    ledger_type: str = Query("general"),
    report_type: str = Query("month"),
    year: int = Query(...),
    month: int | None = None,
    quarter: int | None = None,
    account_code: str | None = None,
    db: Session = Depends(get_db),
):
    if ledger_type != "all" and ledger_type not in ledgers.LEDGER_TYPES:
        raise HTTPException(status_code=400, detail="未知账簿种类")
    period = _period(report_type, year, month, quarter)
    content = ledger_excel.build_ledger_workbook(db, ledger_type, period, account_code)
    tname = "全套账簿" if ledger_type == "all" else ledgers.LEDGER_TYPES[ledger_type]
    fname = f"{tname}-{period.label}.xlsx"
    return StreamingResponse(
        iter([content]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.get("/export-pdf")
def export_pdf(ledger_type: str = Query("general"), report_type: str = Query("month"),
               year: int = Query(...), month: int | None = None, quarter: int | None = None,
               account_code: str | None = None, preview: bool = False,
               db: Session = Depends(get_db)):
    if ledger_type != "all" and ledger_type not in ledgers.LEDGER_TYPES:
        raise HTTPException(status_code=400, detail="未知账簿种类")
    period = _period(report_type, year, month, quarter)
    content = ledger_pdf.build_ledger_pdf(db, ledger_type, period, account_code)
    title = "全套账簿" if ledger_type == "all" else ledgers.LEDGER_TYPES[ledger_type]
    disposition = "inline" if preview else "attachment"
    return StreamingResponse(iter([content]), media_type="application/pdf",
        headers={"Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(f'{title}-{period.label}.pdf')}"})


@router.post("/archive-preview")
def archive_preview(payload: ArchiveRequest, db: Session = Depends(get_db), user=Depends(current_user)):
    period = _archive_params(payload)
    vouchers, items = ledger_archive.make_manifest(
        db, period, payload.mode, payload.account_code, payload.folder_names)
    _guard_archive(user, items)
    public = [{k: v for k, v in item.items() if k != "stored_path"} for item in items]
    return {"period": period.label, "voucher_count": len(vouchers),
            "attachment_count": sum(i["type"] == "附件" for i in items),
            "fonds_no": payload.fonds_no or f"CW-{get_current_tenant() or DEFAULT_TENANT_ID}",
            "catalog_no": payload.catalog_no or f"{payload.year}-{'KM' if payload.mode == 'subject' else 'RQ'}",
            "items": public}


@router.post("/archive-export")
def archive_export(payload: ArchiveRequest, db: Session = Depends(get_db), user=Depends(current_user)):
    period = _archive_params(payload)
    vouchers, items = ledger_archive.make_manifest(db, period, payload.mode, payload.account_code,
                                             payload.folder_names)
    _guard_archive(user, items)
    tid = _archive_tenant_id()
    record = models.ArchiveExportRecord(
        tenant_id=tid, fonds_no=(payload.fonds_no or f"CW-{tid}").strip(),
        catalog_no=(payload.catalog_no or f"{payload.year}-{'KM' if payload.mode == 'subject' else 'RQ'}").strip(),
        case_no="待分配", archive_no="", period=period.label, mode=payload.mode,
        ledger_type=payload.ledger_type, voucher_count=len(vouchers),
        attachment_count=sum(i["type"] == "附件" for i in items),
        manifest_json=json.dumps(ledger_archive._public_items(items), ensure_ascii=False),
        stored_path="", sha256="", size_bytes=0)
    db.add(record)
    db.flush()
    record.case_no = f"{record.id:06d}"
    record.archive_no = f"CW-{tid}-{payload.year}-{record.case_no}"
    archive_meta = {"fonds_no": record.fonds_no, "catalog_no": record.catalog_no,
                    "case_no": record.case_no, "archive_no": record.archive_no}
    try:
        content = ledger_archive.build_archive(db, period, payload.ledger_type, payload.mode,
                                               payload.account_code, payload.folder_names,
                                               archive_meta=archive_meta, manifest=(vouchers, items))
    except FileNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    archive_dir = upload_root() / "archives" / str(tid)
    archive_dir.mkdir(parents=True, exist_ok=True)
    target = archive_dir / f"{record.archive_no}.zip"
    temporary = archive_dir / f".{record.archive_no}.tmp"
    try:
        temporary.write_bytes(content)
        os.replace(temporary, target)
        record.stored_path = str(target)
        record.sha256 = hashlib.sha256(content).hexdigest()
        record.size_bytes = len(content)
        db.commit()
    except Exception:
        temporary.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        db.rollback()
        raise
    fname = f"账簿凭证附件-{record.archive_no}.zip"
    return Response(content, media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}",
                 "X-Archive-No": record.archive_no, "Access-Control-Expose-Headers": "X-Archive-No"})


@router.get("/archive-records")
def archive_records(archive_no: str = Query("", max_length=60), db: Session = Depends(get_db),
                    user=Depends(current_user)):
    _guard_archive(user, [])
    stmt = select(models.ArchiveExportRecord).where(models.ArchiveExportRecord.tenant_id == _archive_tenant_id())
    if archive_no:
        stmt = stmt.where(models.ArchiveExportRecord.archive_no.contains(archive_no.strip()))
    rows = db.scalars(stmt.order_by(models.ArchiveExportRecord.id.desc()).limit(100)).all()
    return [{"archive_no": r.archive_no, "fonds_no": r.fonds_no,
             "catalog_no": r.catalog_no, "case_no": r.case_no,
             "period": r.period, "mode": r.mode, "ledger_type": r.ledger_type,
             "voucher_count": r.voucher_count, "attachment_count": r.attachment_count,
             "created_at": r.created_at.isoformat() if r.created_at else "",
             "items": json.loads(r.manifest_json)} for r in rows
            if user is None or user.is_super_admin or
            auth_svc.user_has(user, "contract", "view") or
            not any(i.get("source") == "关联合同" for i in json.loads(r.manifest_json))]


@router.get("/archive-records/{archive_no}/download")
def archive_record_download(archive_no: str, db: Session = Depends(get_db),
                            user=Depends(current_user)):
    r, content = _read_archive_record(archive_no, db, user)
    return Response(content, media_type="application/zip",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(archive_no + '.zip')}"})


def _read_archive_record(archive_no: str, db: Session, user):
    _guard_archive(user, [])
    r = db.scalar(select(models.ArchiveExportRecord).where(
        models.ArchiveExportRecord.archive_no == archive_no,
        models.ArchiveExportRecord.tenant_id == _archive_tenant_id()))
    if not r:
        raise HTTPException(status_code=404, detail="未找到归档记录")
    _guard_archive(user, json.loads(r.manifest_json))
    path = Path(r.stored_path).resolve()
    if not path.is_relative_to(upload_root().resolve()) or not path.is_file():
        raise HTTPException(status_code=409, detail="归档包文件缺失，请检查备份")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != r.sha256:
        raise HTTPException(status_code=409, detail="归档包校验失败")
    return r, content


@router.get("/archive-records/{archive_no}/file-preview")
def archive_record_file_preview(archive_no: str, path: str = Query(..., max_length=500),
                                db: Session = Depends(get_db), user=Depends(current_user)):
    import io
    import zipfile
    record, content = _read_archive_record(archive_no, db, user)
    if path not in {item["path"] for item in json.loads(record.manifest_json)}:
        raise HTTPException(status_code=404, detail="归档文件不存在")
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        raw = zf.read(path)
    rendered, media_type = archive_view.render_file(path, raw)
    return Response(rendered, media_type=media_type,
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


@router.post("/archive-file-preview")
def archive_file_preview(payload: ArchiveFileRequest, db: Session = Depends(get_db), user=Depends(current_user)):
    period = _archive_params(payload)
    vouchers, items = ledger_archive.make_manifest(db, period, payload.mode,
                                                    payload.account_code, payload.folder_names)
    _guard_archive(user, items)
    item = next((item for item in items if item["path"] == payload.path), None)
    if item is None:
        raise HTTPException(status_code=404, detail="文件不在当前归档清单中，请重新预览目录")
    try:
        raw = ledger_archive.item_content(db, period, payload.ledger_type, vouchers, items,
                                          item, payload.account_code)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    content, media_type = archive_view.render_file(item["path"], raw)
    return StreamingResponse(iter([content]), media_type=media_type,
                             headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})
