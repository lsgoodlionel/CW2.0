"""授权预设 API:按部门 + 员工角色预设系统角色,并可单个填充/批量应用。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from .. import models
from ..tenant import tenant_get, get_current_tenant
from ..config import is_saas
from .users import require_workspace, _set_roles, _check_employee
from .personnel import ROLE_TYPES
from ..schemas_read import (
    AuthPresetOut, CreatedOut, PresetApplyOut, PresetResolveOut, SuccessOut,
)

router = APIRouter(prefix="/api/auth-presets", tags=["auth-presets"], dependencies=[Depends(require_workspace)])


class PresetIn(BaseModel):
    org_unit_id: int | None = None
    emp_role_type: str = ""
    role_id: int
    note: str = ""


def _resolve_role_ids(db: Session, employee_id: int) -> list[int]:
    """按员工的任职(部门+职位角色)匹配预设,返回应授予的系统角色 id(去重)。"""
    positions = db.execute(
        select(models.EmployeePosition.org_unit_id, models.EmployeePosition.role_type)
        .where(models.EmployeePosition.employee_id == employee_id)).all()
    presets = db.scalars(select(models.AuthPreset)).all()
    role_ids: set[int] = set()
    for unit_id, role_type in positions:
        for p in presets:
            if p.org_unit_id is not None and p.org_unit_id != unit_id:
                continue
            if p.emp_role_type and p.emp_role_type != role_type:
                continue
            role_ids.add(p.role_id)
    return sorted(role_ids)


@router.get("", response_model=list[AuthPresetOut])
def list_presets(db: Session = Depends(get_db)):
    units = {u.id: u.name for u in db.scalars(select(models.OrgUnit)).all()}
    roles = {r.id: r.name for r in db.scalars(select(models.Role)).all()}
    out = []
    for p in db.scalars(select(models.AuthPreset).order_by(models.AuthPreset.id)).all():
        out.append({
            "id": p.id, "org_unit_id": p.org_unit_id,
            "org_unit_name": units.get(p.org_unit_id, "全部部门") if p.org_unit_id else "全部部门",
            "emp_role_type": p.emp_role_type,
            "emp_role_label": ROLE_TYPES.get(p.emp_role_type, "全部职位") if p.emp_role_type else "全部职位",
            "role_id": p.role_id, "role_name": roles.get(p.role_id, ""), "note": p.note,
        })
    return out


def _validate(db, payload):
    if payload.org_unit_id is not None and tenant_get(db, models.OrgUnit, payload.org_unit_id) is None:
        raise HTTPException(400, "部门不属于当前账套或已删除")
    if payload.emp_role_type and payload.emp_role_type not in ROLE_TYPES:
        raise HTTPException(400, "职位不存在")
    if tenant_get(db, models.Role, payload.role_id) is None:
        raise HTTPException(status_code=400, detail="系统角色不存在")


@router.post("", status_code=201, response_model=CreatedOut)
def create_preset(payload: PresetIn, db: Session = Depends(get_db)):
    _validate(db, payload)
    p = models.AuthPreset(**payload.model_dump())
    db.add(p)
    db.commit()
    return {"id": p.id}


@router.put("/{preset_id}", response_model=SuccessOut)
def update_preset(preset_id: int, payload: PresetIn, db: Session = Depends(get_db)):
    p = tenant_get(db, models.AuthPreset, preset_id)
    if p is None:
        raise HTTPException(status_code=404, detail="预设不存在")
    _validate(db, payload)
    for f, v in payload.model_dump().items():
        setattr(p, f, v)
    db.commit()
    return {"success": True}


@router.delete("/{preset_id}", status_code=204)
def delete_preset(preset_id: int, db: Session = Depends(get_db)):
    p = tenant_get(db, models.AuthPreset, preset_id)
    if p is None:
        raise HTTPException(status_code=404, detail="预设不存在")
    db.delete(p)
    db.commit()


@router.get("/resolve", response_model=PresetResolveOut)
def resolve(employee_id: int = Query(...), db: Session = Depends(get_db)):
    """按预设计算某员工应授予的系统角色(供用户表单一键填充)。"""
    _check_employee(db, employee_id)
    return {"role_ids": _resolve_role_ids(db, employee_id)}


@router.post("/apply", response_model=PresetApplyOut)
def apply_presets(db: Session = Depends(get_db)):
    """批量应用:对所有关联了员工的非超管用户,按预设覆盖其角色(无匹配则跳过)。"""
    stmt = select(models.User).where(
        models.User.employee_id.in_(select(models.Employee.id)),
        models.User.is_active.is_(True),
        models.User.is_super_admin.is_(False))
    if is_saas():
        stmt = stmt.where(models.User.id.in_(select(models.TenantMembership.user_id).where(
            models.TenantMembership.tenant_id == get_current_tenant(),
            models.TenantMembership.is_tenant_admin.is_(False))))
    users = db.scalars(stmt).all()
    updated = 0
    for u in users:
        role_ids = _resolve_role_ids(db, u.employee_id)
        if not role_ids:
            continue
        _set_roles(db, u, role_ids)
        updated += 1
    db.commit()
    return {"updated": updated, "total": len(users)}
