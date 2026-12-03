"""授权预设 API:按部门 + 员工角色预设系统角色,并可单个填充/批量应用。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from .. import models
from ..tenant import tenant_get, get_current_tenant
from ..config import is_saas
from .users import require_workspace, _set_roles, _check_employee, JOB_TEMPLATES, _job_ids
from ..auth_mw import current_user
from .. import auth_svc
from ..financial_rules import _industry, INDUSTRIES
import hashlib
import json
from .personnel import ROLE_TYPES
from ..schemas_read import (
    AuthPresetOut, CreatedOut, PresetApplyOut, PresetResolveOut, SuccessOut,
)

router = APIRouter(prefix="/api/auth-presets", tags=["auth-presets"], dependencies=[Depends(require_workspace)])


class PresetIn(BaseModel):
    org_unit_id: int | None = None
    position: str = Field(default="", max_length=60)
    emp_role_type: str = ""
    role_id: int
    note: str = ""


def _resolve_role_ids(db: Session, employee_id: int) -> list[int]:
    """按员工的任职(部门+职位角色)匹配预设,返回应授予的系统角色 id(去重)。"""
    positions = db.execute(
        select(models.EmployeePosition.org_unit_id, models.EmployeePosition.role_type,
               models.EmployeePosition.position)
        .where(models.EmployeePosition.employee_id == employee_id)).all()
    presets = db.scalars(select(models.AuthPreset)).all()
    role_ids: set[int] = set()
    for unit_id, role_type, title in positions:
        for p in presets:
            if p.org_unit_id is not None and p.org_unit_id != unit_id:
                continue
            if p.emp_role_type and p.emp_role_type != role_type:
                continue
            if p.position and p.position != (title or "").strip():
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
            "position": p.position, "emp_role_type": p.emp_role_type,
            "emp_role_label": ROLE_TYPES.get(p.emp_role_type, "全部职位") if p.emp_role_type else "全部职位",
            "role_id": p.role_id, "role_name": roles.get(p.role_id, ""), "note": p.note,
        })
    return out


def _validate(db, payload):
    payload.position = payload.position.strip()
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

# 建议源自岗位职责分工，仅建立组织及授权条件，不创建员工任职或用户授权。
_BUSINESS_UNITS = {
    "manufacturing": "生产运营部", "trade": "销售运营部", "technology": "技术服务部",
    "construction": "工程项目部", "agriculture": "生产经营部", "logistics": "运输运营部",
    "hospitality": "门店运营部", "leasing": "租赁业务部", "insurance": "保险业务部",
    "energy": "生产运营部", "finance": "业务运营部", "service": "项目服务部",
}
_MANAGEMENT = {"业务审批", "经营查看"}
_RECOMMENDED = {"记账会计", "出纳对账", "报销经办", "费用申请", "经营查看"}


class StarterIn(BaseModel):
    revision: str
    jobs: list[str] = Field(min_length=1, max_length=16)


def _organization_plan(db, lock=False):
    company_q = select(models.CompanyInfo).order_by(models.CompanyInfo.id)
    company = db.scalar(company_q.with_for_update() if lock else company_q)
    industry = _industry(company)
    small = not company or company.accounting_standard == "小企业会计准则"
    roles = {r.name: r for r in db.scalars(select(models.Role))}
    presets = db.scalars(select(models.AuthPreset).order_by(models.AuthPreset.id)).all()
    units = db.scalars(select(models.OrgUnit).order_by(models.OrgUnit.id)).all()
    rows = []
    for j in JOB_TEMPLATES:
        name = j.name
        if name in _MANAGEMENT:
            dept = "管理层" if small else "经营管理部"
        elif name in {"费用申请", "报销经办", "合同经办", "合同查看"}:
            dept = _BUSINESS_UNITS.get(industry, "业务部")
        elif name == "审计查账":
            dept = "审计部"
        elif name in {"税务专员", "税务查看"} and not small:
            dept = "税务部"
        else:
            dept = "财务部"
        rt = "management" if name in _MANAGEMENT else "staff"
        units_found = [u for u in units if u.name == dept]
        unit = units_found[0] if len(units_found) == 1 else None
        role = roles.get(name)
        match = [p for p in presets if unit and p.org_unit_id == unit.id and
                 p.emp_role_type == rt and p.position == name]
        prior = next((p for p in presets if p.starter_key == name), None)
        if prior:
            state = "已套用（保留现有设置）"
        elif len(units_found) > 1:
            state = "部门名称重复，请先确认组织架构"
        elif role and set(p.perm for p in role.permissions) != set(j.perms):
            state = "同名角色权限已调整，保留现有设置"
        elif match:
            state = "已有对应预设" if all(role and p.role_id == role.id for p in match) else "已有其他授权，请手动核对"
        else:
            state = "可套用"
        rows.append({"job": name, "department": dept, "position": name, "role_type": rt,
                     "note": j.note, "state": state,
                     "recommended": name in _RECOMMENDED or (not small and name in {"税务专员", "财务复核"})})
    data = {"industry": INDUSTRIES[industry][0], "standard": company.accounting_standard if company else "",
            "configured": bool(company and company.industry), "rows": rows}
    data["revision"] = hashlib.sha256(json.dumps([get_current_tenant(), data], sort_keys=True).encode()).hexdigest()
    return data


@router.get("/organization-plan")
def organization_plan(db: Session = Depends(get_db)):
    return _organization_plan(db)


@router.post("/organization-plan")
def apply_organization(payload: StarterIn, db: Session = Depends(get_db), actor=Depends(current_user)):
    # 本操作横跨用户授权和人员管理两个模块。写入前须有两类权限。
    if actor is None or not all(auth_svc.user_has(actor, mod, "create") for mod in ("user", "personnel")):
        raise HTTPException(403, "套用方案需要用户与权限、人员管理的新建权限")
    plan = _organization_plan(db, lock=True)
    if payload.revision != plan["revision"]:
        raise HTTPException(409, "企业信息或组织预设已变化，请刷新方案")
    if not plan["configured"]:
        raise HTTPException(400, "请先在企业信息中保存所属行业")
    chosen = set(payload.jobs)
    if chosen - {r["job"] for r in plan["rows"]}:
        raise HTTPException(400, "未知岗位")
    created = 0
    for row in plan["rows"]:
        if row["job"] not in chosen:
            continue
        if row["state"].startswith("已套用") or row["state"] == "已有对应预设":
            continue
        if row["state"] != "可套用":
            raise HTTPException(409, row["state"])
        role_id = _job_ids(db, row["job"])[0]
        dept = db.scalar(select(models.OrgUnit).where(models.OrgUnit.name == row["department"]))
        if not dept:
            dept = models.OrgUnit(name=row["department"])
            db.add(dept)
            db.flush()
        db.add(models.AuthPreset(org_unit_id=dept.id, position=row["position"], emp_role_type=row["role_type"],
                                 role_id=role_id, starter_key=row["job"], note="企业组织方案；可按本单位分工修改"))
        created += 1
    db.commit()
    return {"created": created}
