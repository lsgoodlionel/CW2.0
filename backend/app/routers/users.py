"""用户与角色权限管理 API(用户模块 + RBAC + 超管授权)。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, delete
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from types import SimpleNamespace

from ..database import get_db
from ..auth_mw import current_user
from .. import models, auth_svc
from ..tenant import tenant_get, get_current_tenant
from ..config import is_saas
from ..schemas_read import CreatedOut, RoleOut, SuccessOut, UserOut


# ---------- 用户 ----------
class UserCreate(BaseModel):
    username: str = Field(min_length=2, max_length=50)
    password: str = Field(min_length=6)
    display_name: str = ""
    employee_id: int | None = None
    job_name: str | None = None
    preset_role_ids: list[int] | None = None
    role_ids: list[int] = []


class UserUpdate(BaseModel):
    display_name: str | None = None
    employee_id: int | None = None
    is_active: bool | None = None
    job_name: str | None = None
    preset_role_ids: list[int] | None = None
    role_ids: list[int] | None = None


class ResetPwIn(BaseModel):
    new_password: str = Field(min_length=6)


def _user_out(u: models.User, is_tenant_admin: bool = False) -> dict:
    return {
        "id": u.id, "username": u.username, "display_name": u.display_name,
        'email':u.email,'email_verified':bool(u.email_verified_at),
        "employee_id": u.employee_id, "is_super_admin": u.is_super_admin,
        "is_tenant_admin": is_tenant_admin,
        "is_active": u.is_active, "role_ids": [r.id for r in u.roles],
        "role_names": [r.name for r in u.roles],
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }


def _set_roles(db: Session, user: models.User, role_ids: list[int]) -> None:
    tid = get_current_tenant()
    ids = sorted(set(role_ids))
    if any(tenant_get(db, models.Role, rid) is None for rid in ids):
        raise HTTPException(400, "所选角色不属于当前账套或已删除")
    stmt = delete(models.UserRole).where(models.UserRole.user_id == user.id)
    if tid is not None:
        stmt = stmt.where(models.UserRole.tenant_id == tid)
    db.execute(stmt)
    for rid in ids:
        db.add(models.UserRole(user_id=user.id, role_id=rid))


def _check_employee(db, employee_id):
    if employee_id is not None and tenant_get(db, models.Employee, employee_id) is None:
        raise HTTPException(400, "员工不属于当前账套或已删除")


def _check_global_change(db, user, actor):
    if is_saas():
        memberships = db.scalars(select(models.TenantMembership).where(
            models.TenantMembership.user_id == user.id)).all()
        if user.is_super_admin or any(m.is_tenant_admin or m.tenant_id != get_current_tenant()
                                      for m in memberships):
            raise HTTPException(403, "管理员或跨账套共享身份由本人在邮箱与账号安全维护；岗位权限由各企业分别配置")
    elif user.is_super_admin and not getattr(actor, "is_super_admin", False):
        raise HTTPException(403, "只有管理员可以维护管理员账号")


def require_workspace():
    if is_saas() and get_current_tenant() is None:
        raise HTTPException(403, "请先选择账套")


def _tenant_user_get(db: Session, user_id: int) -> models.User | None:
    """取用户;SaaS 下要求其为当前租户成员(防跨租户操作)。私有化/无上下文不限制。"""
    user = db.get(models.User, user_id)
    if user is None:
        return None
    if is_saas() and user.is_super_admin:return None
    tid = get_current_tenant()
    if is_saas() and tid is not None:
        member = db.scalar(select(models.TenantMembership.id).where(
            models.TenantMembership.user_id == user_id,
            models.TenantMembership.tenant_id == tid))
        if member is None:
            return None
    return user

def _managed_member(db, actor, user):
    if not actor or actor.is_super_admin or not getattr(actor,'_is_tenant_admin',False):
        raise HTTPException(403,'仅本企业管理员可维护下级成员')
    member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.user_id==user.id,models.TenantMembership.tenant_id==get_current_tenant()).with_for_update())
    if not member or member.is_tenant_admin or user.id==actor.id:
        raise HTTPException(403,'只能维护本企业普通下级成员，管理员身份须走特殊恢复流程')
    return member


router = APIRouter(tags=["users"], dependencies=[Depends(require_workspace)])


@router.get("/api/users", response_model=list[UserOut])
def list_users(db: Session = Depends(get_db)):
    stmt = select(models.User).order_by(models.User.id)
    tid = get_current_tenant()
    if is_saas() and tid is not None:
        # 仅列出当前租户成员(User 为全局表,不受租户 SELECT 过滤)
        stmt = (stmt.join(models.TenantMembership,
                          models.TenantMembership.user_id == models.User.id)
                .where(models.TenantMembership.tenant_id == tid,models.User.is_super_admin.is_(False)))
    return _user_rows(db, db.scalars(stmt).all())


def _user_rows(db, users):
    tid = get_current_tenant()
    members = db.scalars(select(models.TenantMembership).where(
        models.TenantMembership.user_id.in_([u.id for u in users]))).all()
    own={m.user_id:m for m in members if m.tenant_id==tid}
    admins = {m.user_id for m in members if m.tenant_id == tid and m.is_tenant_admin}
    shared = {m.user_id for m in members if m.tenant_id != tid}
    employee_ids={u.employee_id for u in users if u.employee_id}
    employee_ids.update(m.employee_id for m in own.values() if m.employee_id)
    employees = set(db.scalars(select(models.Employee.id).where(
        models.Employee.id.in_(employee_ids))))
    rows = []
    for u in users:
        row = _user_out(u, u.id in admins)
        row["profile_locked"] = is_saas() and (u.is_super_admin or u.id in admins)
        if is_saas() and u.id in own:
            m=own[u.id]
            row['display_name']=m.display_name if m.display_name is not None else u.display_name
            row['employee_id']=m.employee_id if m.employee_id is not None else u.employee_id
            row['is_active']=m.is_active and u.is_active
        if row["employee_id"] not in employees:
            row["employee_id"] = None
        rows.append(row)
    return rows


@router.post("/api/users", status_code=201, response_model=UserOut)
def create_user(payload: UserCreate, db: Session = Depends(get_db)):
    if is_saas():raise HTTPException(409,'SaaS新成员须由企业管理员按邮箱邀请，验证后形成唯一账号；不代设登录口令')
    if db.scalar(select(models.User).where(models.User.username == payload.username)):
        raise HTTPException(status_code=409, detail="用户名已存在")
    # 用户与权限页只创建本租户普通用户;平台超管由「平台管理」维护,此处一律非超管
    _check_employee(db, payload.employee_id)
    user = models.User(
        username=payload.username, display_name=payload.display_name,
        password_hash=auth_svc.hash_password(payload.password),
        employee_id=payload.employee_id, is_super_admin=False,
        is_active=True)
    # SaaS:受租户用户数配额限制
    tid = get_current_tenant()
    if is_saas() and tid is not None:
        from .. import subscription
        tenant = db.get(models.Tenant, tid)
        if tenant is not None and subscription.quota_exceeded(db, tenant):
            raise HTTPException(status_code=409,
                                detail=f"已达租户用户数上限({tenant.max_users}),请升级套餐")
    db.add(user)
    db.flush()
    _set_roles(db, user, payload.role_ids + _suggested_roles(db, user, payload))
    # SaaS:新建用户自动加入当前租户,否则无成员关系将无法登录且不在租户用户列表中
    if is_saas() and tid is not None:
        db.add(models.TenantMembership(user_id=user.id, tenant_id=tid, is_tenant_admin=False))
    db.commit()
    db.refresh(user)
    return _user_rows(db, [user])[0]


@router.put("/api/users/{user_id}", response_model=UserOut)
def update_user(user_id: int, payload: UserUpdate, db: Session = Depends(get_db), actor=Depends(current_user)):
    user = _tenant_user_get(db, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    data = payload.model_dump(exclude_unset=True)
    if is_saas():
        member=_managed_member(db,actor,user)
        if 'display_name' in data and data['display_name'] is not None:
            name=data['display_name'].strip()
            if len(name)>60:raise HTTPException(422,'本企业成员姓名不得超过60字')
            member.display_name=name
        if 'employee_id' in data:
            _check_employee(db,data['employee_id']);member.employee_id=data['employee_id']
        if 'is_active' in data and data['is_active'] is not None:
            if data['is_active'] and not member.is_active:
                from .. import subscription
                from ..payment_service import lock
                lock(db)
                tenant = db.scalar(select(models.Tenant).where(models.Tenant.id == member.tenant_id).with_for_update())
                if tenant and subscription.quota_exceeded(db, tenant):
                    raise HTTPException(409,'账套已达启用人数上限，请先停用其他成员或升级套餐')
            member.is_active=data['is_active']  # JWT每请求重查本租户成员状态，不撤其他租户会话。
        if payload.role_ids is not None or payload.job_name or payload.preset_role_ids:
            ids=payload.role_ids if payload.role_ids is not None else [r.id for r in user.roles]
            employee_id = member.employee_id
            if employee_id is None and 'employee_id' not in data:
                legacy_employee = tenant_get(db, models.Employee, user.employee_id) if user.employee_id else None
                employee_id = legacy_employee.id if legacy_employee else None
            _set_roles(db,user,ids+_suggested_roles(db,SimpleNamespace(employee_id=employee_id),payload))
        db.commit();db.refresh(user)
        return _user_rows(db,[user])[0]
    # 超管身份不在此页管理(仅「平台管理」可设),此处仅改本租户用户资料/角色
    changes = {k: v for k, v in data.items() if k not in ("role_ids", "job_name", "preset_role_ids") and
               (v is not None or k == "employee_id") and getattr(user, k) != v}
    if changes:
        _check_global_change(db, user, actor)
        if user.username == "admin" and changes.get("is_active") is False:
            raise HTTPException(400, "内置管理员不可停用")
        _check_employee(db, changes.get("employee_id"))
        for k, v in changes.items():
            setattr(user, k, v)
    if payload.role_ids is not None or payload.job_name or payload.preset_role_ids:
        ids = payload.role_ids if payload.role_ids is not None else [r.id for r in user.roles]
        _set_roles(db, user, ids + _suggested_roles(db, user, payload))
    db.commit()
    db.refresh(user)
    return _user_rows(db, [user])[0]


@router.post("/api/users/{user_id}/reset-password", response_model=SuccessOut)
def reset_password(user_id: int, payload: ResetPwIn, db: Session = Depends(get_db), actor=Depends(current_user)):
    if is_saas():raise HTTPException(403,'SaaS账号口令由本人通过验证邮箱重设，企业管理员不能代设共享账号口令')
    user = _tenant_user_get(db, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    _check_global_change(db, user, actor)
    user.password_hash = auth_svc.hash_password(payload.new_password)
    user.auth_version=(user.auth_version or 0)+1
    db.commit()
    return {"success": True}


@router.delete("/api/users/{user_id}", status_code=204)
def delete_user(user_id: int, db: Session = Depends(get_db), actor=Depends(current_user)):
    user = _tenant_user_get(db, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if is_saas():
        membership=_managed_member(db,actor,user)
        from ..membership_svc import remove
        remove(db,membership);db.commit();return
    if user.username == "admin":
        raise HTTPException(status_code=400, detail="内置超管 admin 不可删除")
    _check_global_change(db, user, actor)
    db.delete(user)
    db.commit()


# ---------- 角色 ----------
class RoleIn(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    note: str = Field(default="", max_length=200)
    perms: list[str] = []


@router.get("/api/roles", response_model=list[RoleOut])
def list_roles(db: Session = Depends(get_db)):
    out = []
    for r in db.scalars(select(models.Role).order_by(models.Role.id)).all():
        out.append({"id": r.id, "name": r.name, "note": r.note, "is_system": r.is_system,
                    "perms": sorted(p.perm for p in r.permissions)})
    return out


def _job(name, note, view="", edit="", approve=""):
    perms = {f"{m}:view" for m in (view + " " + edit + " " + approve).split()}
    perms.update(f"{m}:{a}" for m in edit.split() for a in ("create", "edit"))
    perms.update(f"{m}:approve" for m in approve.split())
    return RoleIn(name=name, note=note, perms=sorted(perms))


JOB_TEMPLATES = [
    _job("记账会计", "凭证录入与查账，查看科目和往来", "account customer company ledger report", "voucher"),
    _job("出纳对账", "核对凭证、账簿和报销，仅读取", "voucher account customer company ledger expense"),
    _job("报销经办", "费用申请与报销录入，可查看员工及往来资料", "personnel customer company", "expense_apply expense"),
    _job("业务审批", "通过审批中心处理任务，查看申请和报销", "expense_apply expense", approve="approval"),
    _job("合同经办", "合同录入与维护", "customer company", "contract"),
    _job("税务专员", "税务录入及核对报表、凭证", "report voucher account company ledger customer", "tax"),
    _job("财务复核", "查阅凭证、账簿、报表和基础资料，无审批权限", "voucher account customer company ledger report"),
    _job("费用申请", "填写及提交费用申请，可查看员工和往来", "personnel customer company", "expense_apply"),
    _job("往来维护", "新增、维护客户和供应商资料", "company", "customer"),
    _job("报销复核", "核对费用申请与报销，无审批权限", "expense_apply expense company customer"),
    _job("税务查看", "查看税务资料与财务报表", "tax company report"),
    _job("审计查账", "查阅账表、凭证、合同、税务及报销资料", "ledger report voucher account company customer contract tax expense expense_apply"),
    _job("合同查看", "查阅合同与往来单位", "contract customer company"),
    _job("科目维护", "维护总账和明细科目，可查看企业信息", "company", "account"),
    _job("往来对账", "查看往来单位、账簿、科目和凭证", "customer account ledger voucher company"),
    _job("经营查看", "查看企业信息和财务报表", "report company"),
]


@router.get("/api/roles/templates", response_model=list[RoleIn])
def role_templates():
    return JOB_TEMPLATES


def _suggested_roles(db, user, payload):
    ids = payload.preset_role_ids or []
    if ids:
        from .presets import _resolve_role_ids
        _check_employee(db, user.employee_id)
        if user.employee_id is None or sorted(set(ids)) != _resolve_role_ids(db, user.employee_id):
            raise HTTPException(409, "部门或职位授权预设已变化，请刷新并核对建议")
    return ids + _job_ids(db, payload.job_name)


def _job_ids(db: Session, name: str | None):
    if not name:
        return []
    job = next((j for j in JOB_TEMPLATES if j.name == name), None)
    if job is None:
        raise HTTPException(400, "岗位模板不存在")
    role = db.scalar(select(models.Role).where(models.Role.name == name))
    if role is not None:
        if set(p.perm for p in role.permissions) != set(job.perms):
            raise HTTPException(409, "同名角色的权限已调整，请核对后选择已有角色，或另存模板")
        return [role.id]
    role = models.Role(name=name, note=job.note)
    role.permissions = [models.RolePermission(perm=p) for p in job.perms]
    db.add(role)
    try:
        db.flush()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(409, "角色无法创建，请刷新后核对是否已存在") from error
    return [role.id]


def _permissions(payload):
    allowed = {f"{m}:{a}" for m, actions in auth_svc.MODULE_ACTIONS.items() for a in [*actions, "*"]}
    if set(payload.perms) - allowed:
        raise HTTPException(400, "含未知权限，请刷新权限目录")
    return sorted(set(payload.perms))


@router.post("/api/roles", status_code=201, response_model=CreatedOut)
def create_role(payload: RoleIn, db: Session = Depends(get_db)):
    if db.scalar(select(models.Role).where(models.Role.name == payload.name)):
        raise HTTPException(status_code=409, detail="角色名已存在")
    role = models.Role(name=payload.name, note=payload.note)
    for p in _permissions(payload):
        role.permissions.append(models.RolePermission(perm=p))
    db.add(role)
    db.commit()
    return {"id": role.id}


@router.put("/api/roles/{role_id}", response_model=SuccessOut)
def update_role(role_id: int, payload: RoleIn, db: Session = Depends(get_db)):
    role = tenant_get(db, models.Role, role_id)
    if role is None:
        raise HTTPException(status_code=404, detail="角色不存在")
    if db.scalar(select(models.Role.id).where(models.Role.name == payload.name, models.Role.id != role_id)):
        raise HTTPException(409, "角色名已存在")
    role.name, role.note = payload.name, payload.note
    role.permissions.clear()
    for p in _permissions(payload):
        role.permissions.append(models.RolePermission(perm=p))
    db.commit()
    return {"success": True}


@router.delete("/api/roles/{role_id}", status_code=204)
def delete_role(role_id: int, db: Session = Depends(get_db)):
    role = db.scalar(select(models.Role).where(models.Role.id == role_id).with_for_update())
    if role is None:
        raise HTTPException(status_code=404, detail="角色不存在")
    if db.scalar(select(models.UserRole.user_id).where(models.UserRole.role_id == role_id).limit(1)) is not None:
        raise HTTPException(409, "该角色仍分配给用户，请先调整用户角色")
    if db.scalar(select(models.AuthPreset.id).where(models.AuthPreset.role_id == role_id).limit(1)) is not None:
        raise HTTPException(409, "该角色仍被授权预设引用，请先修改或删除对应预设")
    db.delete(role)
    db.commit()
