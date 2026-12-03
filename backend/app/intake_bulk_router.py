"""批量接收原件。逐件识别并提交，待调用方取得完整清单后统一归组。"""
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from .auth_mw import current_user
from .config import settings
from .database import get_db
from .intake_batch import create_batch
from .intake_models import IntakeBatch
from .intake_service import ingest
from .tenant import tenant_get

router = APIRouter()


@router.post("/documents/bulk")
def bulk_upload(files: list[UploadFile] = File(...), batch_id: int | None = None,
                db: Session = Depends(get_db), user=Depends(current_user)):
    # 同步路由在线程池内串行使用本次请求的 Session，OCR 引擎有独立进程内锁。
    from .intake_router import _guard, _out, _tenant_id

    _guard(user, "create")
    tenant = _tenant_id()
    if not 1 <= len(files) <= 100:
        raise HTTPException(422, "一次请选择 1 至 100 份原件")
    batch = create_batch(db) if batch_id is None else tenant_get(db, IntakeBatch, batch_id)
    if batch is None or batch.tenant_id != tenant:
        raise HTTPException(404, "收集批次不存在")
    if batch.status != "open":
        raise HTTPException(409, "收集批次已结束")
    batch_id = batch.id
    results = []
    for index, upload in enumerate(files):
        try:
            content = upload.file.read(settings.max_upload_bytes + 1)
            if len(content) > settings.max_upload_bytes:
                raise HTTPException(413, "文件超过大小上限")
            if not content:
                raise HTTPException(400, "空文件")
            document, duplicate = ingest(db, content, upload.filename or "document", batch_id=batch_id)
            results.append(dict(index=index, status="duplicate" if duplicate else "created",
                                document=_out(document, duplicate), error=None, status_code=200 if duplicate else 201))
            continue
        except HTTPException as exc:
            code, message = exc.status_code, exc.detail
        except ValueError:
            code, message = 400, "暂不支持该文件格式或原件内容有误，请核对文件"
        except Exception:
            code, message = 500, "该原件处理失败，请单独重试，其他文件不受影响"
        db.rollback()
        results.append(dict(index=index, status="error", document=None, error=message, status_code=code))
    return {"batch_id": batch_id, "results": results}
