"""企业信息 API。"""
from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session
from pydantic import BaseModel

from sqlalchemy import select

from ..database import get_db
from .. import models, schemas, seals

router = APIRouter(prefix="/api/company", tags=["company"])


class SealMeta(BaseModel):
    configured: bool
    updated_at: str | None = None


class SealUpdateOut(BaseModel):
    configured: bool
    kind: str


def _get_or_create(db: Session) -> models.CompanyInfo:
    # 按当前租户定位企业信息(经租户 SELECT 过滤);缺失则新建,tenant_id 由 before_flush 回填。
    company = db.scalar(select(models.CompanyInfo).order_by(models.CompanyInfo.id).limit(1))
    if company is None:
        company = models.CompanyInfo(name="")
        db.add(company)
        db.commit()
        db.refresh(company)
    return company


@router.get("", response_model=schemas.CompanyOut)
def read_company(db: Session = Depends(get_db)):
    company=_get_or_create(db)
    from ..company_staff import resolve, STAFF
    names={}
    for role in STAFF:
        if employee:=resolve(db,company,role):
            names[role]=employee.name;names[role+'_employee_id']=employee.id
    return schemas.CompanyOut.model_validate(company).model_copy(update=names)


@router.put("", response_model=schemas.CompanyOut)
def update_company(payload: schemas.CompanyUpdate, db: Session = Depends(get_db)):
    company = _get_or_create(db)
    from ..financial_automation import prepare_defaults, overview
    before = overview(db)['version']
    from ..company_staff import apply_staff
    for field, value in apply_staff(db,company,payload.model_dump()).items():
        setattr(company, field, value)
    db.flush()
    prepare_defaults(db, company.tenant_id, '/api/company')
    after = overview(db)['version']
    if before != after:
        db.add(models.OperationLog(tenant_id=company.tenant_id, action_type='account', action='企业自动财务方案更新',
            method='PUT', path='/api/company', summary=f'默认方案 {before} → {after}；企业例外和人工停用保留', status_code=200))
    db.commit()
    db.refresh(company)
    return company


@router.get('/staff-options')
def staff_options(db:Session=Depends(get_db)):
    from ..company_staff import options
    company=db.scalar(select(models.CompanyInfo).order_by(models.CompanyInfo.id).limit(1))
    if company is None:raise HTTPException(409,'请先保存企业基本信息')
    return options(db,company)


def _kind(kind: str):
    if kind not in seals.SEAL_KINDS:
        raise HTTPException(status_code=404, detail="未知印章类型")


@router.get("/seals", response_model=dict[str, SealMeta])
def list_seals(db: Session = Depends(get_db)):
    result = {}
    for kind in seals.SEAL_KINDS:
        seal = seals.get_seal(db, kind)
        result[kind] = {"configured": seal is not None,
                        "updated_at": seal.updated_at.isoformat() if seal else None}
    return result


@router.get("/seals/{kind}", response_class=Response,
            responses={200: {"content": {"image/png": {}}}})
def view_seal(kind: str, db: Session = Depends(get_db)):
    _kind(kind)
    seal = seals.get_seal(db, kind)
    if seal is None:
        raise HTTPException(status_code=404, detail="尚未配置印章")
    return Response(seal.image_data, media_type="image/png",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/seals/{kind}", response_model=SealUpdateOut)
async def upload_seal(kind: str, file: UploadFile = File(...), crop: str = Form("full"),
                      db: Session = Depends(get_db)):
    _kind(kind)
    if file.content_type not in ("image/jpeg", "image/png", "image/webp"):
        raise HTTPException(status_code=400, detail="请选择 JPEG、PNG 或 WebP 图片")
    content = await file.read(seals.MAX_UPLOAD + 1)
    try:
        png = seals.prepare_seal(content, crop)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    seal = seals.get_seal(db, kind)
    if seal is None:
        seal = models.CompanySeal(kind=kind, image_data=png, sha256=seals.digest(png))
        db.add(seal)
    else:
        seal.image_data, seal.sha256 = png, seals.digest(png)
    db.commit()
    return {"configured": True, "kind": kind}


@router.put("/seals/{kind}/clear", response_model=SealUpdateOut)
def clear_seal(kind: str, db: Session = Depends(get_db)):
    _kind(kind)
    seal = seals.get_seal(db, kind)
    if seal:
        db.delete(seal)
        db.commit()
    return {"configured": False, "kind": kind}
