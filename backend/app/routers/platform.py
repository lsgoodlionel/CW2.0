"""平台管理 API(仅平台超级管理员):跨租户开通/停用/改名租户、管理租户成员。

- 全部端点要求 request.state.user.is_super_admin,否则 403。
- 租户与成员关系(Tenant/TenantMembership/User)均非 TenantMixin,不受租户 SELECT 过滤,
  故超管在此可跨租户操作;新建租户后调用 tenant_provision 预置基础数据。
- 企业信息由 provision_tenant 按租户初始化；主键不作为租户归属依据。
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from datetime import date
from decimal import Decimal
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session

from ..database import get_db
from .. import models, auth_svc
from ..schemas_read import TenantOut, TenantMemberOut, PlatformUserOut, SuccessOut
from ..tenant import set_current_tenant
from ..tenant_provision import provision_tenant
from .. import subscription
from ..plan_limits import PlanLimits, member_count
from ..config import is_saas

router = APIRouter(prefix="/api/platform", tags=["platform"])


def require_super_admin(request: Request) -> models.User:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    if not user.is_super_admin:
        raise HTTPException(status_code=403, detail="仅平台超级管理员可访问")
    return user


class TenantCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(default="", max_length=40)
    note: str = ""
    plan: str = "standard"
    admin_username: str | None = None
    admin_password: str | None = None
    admin_display_name: str | None = None


class TenantUpdateIn(BaseModel):
    name: str | None = None
    note: str | None = None
    is_active: bool | None = None
    plan: str | None = None
    status: str | None = None          # trial/active/expired/suspended
    expires_at: str | None = None      # ISO 日期字符串,""=不限
    max_users: int | None = Field(default=None, ge=0)       # 0=不限


class MemberAddIn(BaseModel):
    username: str
    is_tenant_admin: bool = False
    password: str | None = None          # 新建全局用户时使用
    display_name: str | None = None


class MemberUpdateIn(BaseModel):
    is_tenant_admin: bool


class SuperAdminIn(BaseModel):
    is_super_admin: bool


def _member_count(db: Session, tenant_id: int) -> int:
    return subscription.user_count(db,tenant_id)


def _tenant_out(db: Session, t: models.Tenant) -> dict:
    return {
        "id": t.id, "name": t.name, "code": t.code, "is_active": t.is_active,
        "note": t.note or "", "created_at": t.created_at.isoformat() if t.created_at else None,
        "member_count": _member_count(db, t.id),
        "plan": t.plan or "trial", "status": t.status or "trial",
        "expires_at": t.expires_at or "", "max_users": t.max_users or 0,
    }


def _member_out(m: models.TenantMembership, u: models.User, db: Session) -> dict:
    return {
        "id": m.id, "user_id": u.id, "username": u.username,
        "display_name": m.display_name if m.display_name is not None else u.display_name, "is_tenant_admin": m.is_tenant_admin,
        "is_active":m.is_active and u.is_active,
        "member_active": m.is_active, "global_active": u.is_active,
        "affected_tenants": list(db.scalars(select(models.Tenant.name).join(models.TenantMembership, models.TenantMembership.tenant_id==models.Tenant.id).where(models.TenantMembership.user_id==u.id).order_by(models.Tenant.id))),
        "is_platform_operator": is_saas() and u.is_super_admin,
    }


def _platform_user_out(db: Session, u: models.User) -> dict:
    names = db.scalars(
        select(models.Tenant.name)
        .join(models.TenantMembership, models.TenantMembership.tenant_id == models.Tenant.id)
        .where(models.TenantMembership.user_id == u.id)
        .order_by(models.Tenant.id)
    ).all()
    return {
        "id": u.id, "username": u.username, "display_name": u.display_name,
        "is_super_admin": u.is_super_admin, "is_active": u.is_active,
        "tenants": [] if is_saas() and u.is_super_admin else list(names),
    }


# ---------- 租户 ----------
@router.get("/tenants", response_model=list[TenantOut])
def list_tenants(db: Session = Depends(get_db), _: models.User = Depends(require_super_admin)):
    set_current_tenant(None)             # 跨租户视图,不过滤
    tenants = db.scalars(select(models.Tenant).order_by(models.Tenant.id)).all()
    return [_tenant_out(db, t) for t in tenants]


@router.post("/tenants", response_model=TenantOut, status_code=201)
def create_tenant(payload: TenantCreateIn, db: Session = Depends(get_db),
                  _: models.User = Depends(require_super_admin)):
    if is_saas() and payload.admin_username:
        raise HTTPException(409,'平台不能设置企业账号口令；请使用企业负责人邮箱邀请流程开通管理员')
    set_current_tenant(None)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="租户名称不能为空")
    code = payload.code.strip()
    if code and db.scalar(select(models.Tenant).where(models.Tenant.code == code)):
        raise HTTPException(status_code=409, detail=f"租户编码 {code} 已存在")
    plan = next((p for p in plan_catalog(db) if p["code"] == payload.plan and p["is_active"]), None)
    if plan is None:
        raise HTTPException(400, "请选择启用中的套餐")
    tenant = models.Tenant(name=name, code=code, note=payload.note or "", is_active=True,
                           plan=payload.plan, status="trial" if payload.plan == "trial" else "active", expires_at="",
                           max_users=plan["max_users"], plan_limits=plan.get("plan_limits"))
    db.add(tenant)
    db.flush()                           # 取得 tenant.id
    from ..tenant_codes import assign
    assign(db,tenant)

    # 可选:创建/关联租户管理员
    if payload.admin_username:
        uname = payload.admin_username.strip()
        user = db.scalar(select(models.User).where(models.User.username == uname))
        if user is None:
            if not payload.admin_password or len(payload.admin_password) < 6:
                raise HTTPException(status_code=400, detail="新建租户管理员需提供至少 6 位密码")
            user = models.User(
                username=uname,
                display_name=(payload.admin_display_name or uname).strip(),
                password_hash=auth_svc.hash_password(payload.admin_password),
                is_super_admin=False, is_active=True)
            db.add(user)
            db.flush()
        db.add(models.TenantMembership(
            user_id=user.id, tenant_id=tenant.id, is_tenant_admin=True))
    db.commit()

    provision_tenant(db, tenant.id)      # 预置科目/明细/角色/审批流程(自管理租户上下文)
    set_current_tenant(None)
    db.refresh(tenant)
    return _tenant_out(db, tenant)


@router.post("/tenants/{tenant_id}/reprovision", response_model=SuccessOut)
def reprovision_tenant(tenant_id: int, db: Session = Depends(get_db),
                       _: models.User = Depends(require_super_admin)):
    """幂等补齐租户基础数据(科目/明细/角色/流程/企业信息)。用于开通中途失败的补救。"""
    set_current_tenant(None)
    if db.get(models.Tenant, tenant_id) is None:
        raise HTTPException(status_code=404, detail="租户不存在")
    provision_tenant(db, tenant_id)
    set_current_tenant(None)
    return {"success": True}


@router.put("/tenants/{tenant_id}", response_model=TenantOut)
def update_tenant(tenant_id: int, payload: TenantUpdateIn, db: Session = Depends(get_db),
                  _: models.User = Depends(require_super_admin)):
    set_current_tenant(None)
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="租户不存在")
    data = payload.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        if not data["name"].strip():
            raise HTTPException(status_code=400, detail="租户名称不能为空")
        tenant.name = data["name"].strip()
    if "note" in data and data["note"] is not None:
        tenant.note = data["note"]
    if "is_active" in data and data["is_active"] is not None:
        tenant.is_active = data["is_active"]
    if data.get("status") is not None and data["status"] not in {"trial", "active", "expired", "suspended"}:
        raise HTTPException(400, "订阅状态无效")
    if data.get("expires_at"):
        try:
            date.fromisoformat(data["expires_at"])
        except ValueError:
            raise HTTPException(400, "到期日期必须为 YYYY-MM-DD")
    if data.get("plan") and data["plan"] != tenant.plan:
        plan = next((p for p in plan_catalog(db) if p["code"] == data["plan"] and p["is_active"]), None)
        if plan is None:
            raise HTTPException(400, "请选择启用中的套餐")
        limits = plan.get("plan_limits")
        limit = (limits or {}).get("max_members", 0)
        if limit and member_count(db, tenant.id) > limit:
            raise HTTPException(409, "目标套餐账号总数上限低于本企业现有账号数")
        tenant.plan_limits = limits
        if data["plan"] != tenant.plan and "max_users" not in data:
            data["max_users"] = plan["max_users"]
    if data.get("max_users", 0) and data["max_users"] < _member_count(db, tenant.id):
        raise HTTPException(409, "用户上限不能低于当前成员数")
    for f in ("plan", "status", "expires_at", "max_users"):
        if f in data and data[f] is not None:
            setattr(tenant, f, data[f])
    db.commit()
    db.refresh(tenant)
    return _tenant_out(db, tenant)


# ---------- 成员 ----------
@router.get("/tenants/{tenant_id}/members", response_model=list[TenantMemberOut])
def list_members(tenant_id: int, db: Session = Depends(get_db),
                 _: models.User = Depends(require_super_admin)):
    set_current_tenant(None)
    if db.get(models.Tenant, tenant_id) is None:
        raise HTTPException(status_code=404, detail="租户不存在")
    rows = db.execute(
        select(models.TenantMembership, models.User)
        .join(models.User, models.User.id == models.TenantMembership.user_id)
        .where(models.TenantMembership.tenant_id == tenant_id)
        .order_by(models.TenantMembership.id)
    ).all()
    return [_member_out(m, u, db) for m, u in rows]


@router.post("/tenants/{tenant_id}/members", response_model=TenantMemberOut, status_code=201)
def add_member(tenant_id: int, payload: MemberAddIn, db: Session = Depends(get_db),
               _: models.User = Depends(require_super_admin)):
    if is_saas():raise HTTPException(403,'企业成员及账务授权由企业管理员维护；平台不可创建已知口令的企业账号或直接授予账务身份')
    set_current_tenant(None)
    tenant = db.get(models.Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="租户不存在")
    if subscription.quota_exceeded(db, tenant):
        raise HTTPException(status_code=409,
                            detail=f"已达该租户用户数上限({tenant.max_users}),请升级套餐")
    uname = payload.username.strip()
    if not uname:
        raise HTTPException(status_code=400, detail="用户名不能为空")
    user = db.scalar(select(models.User).where(models.User.username == uname))
    if user is None:
        if not payload.password or len(payload.password) < 6:
            raise HTTPException(status_code=400, detail="新建用户需提供至少 6 位密码")
        user = models.User(
            username=uname, display_name=(payload.display_name or uname).strip(),
            password_hash=auth_svc.hash_password(payload.password),
            is_super_admin=False, is_active=True)
        db.add(user)
        db.flush()
    existing = db.scalar(select(models.TenantMembership).where(
        models.TenantMembership.user_id == user.id,
        models.TenantMembership.tenant_id == tenant_id))
    if existing:
        raise HTTPException(status_code=409, detail="该用户已是此租户成员")
    m = models.TenantMembership(
        user_id=user.id, tenant_id=tenant_id, is_tenant_admin=payload.is_tenant_admin)
    db.add(m)
    db.commit()
    db.refresh(m)
    return _member_out(m, user, db)


@router.put("/members/{membership_id}", response_model=TenantMemberOut)
def update_member(membership_id: int, payload: MemberUpdateIn, db: Session = Depends(get_db),
                  _: models.User = Depends(require_super_admin)):
    if is_saas():raise HTTPException(403,'企业成员权限由企业管理员维护，平台仅查看运营成员数量和账号状态')
    set_current_tenant(None)
    m = db.get(models.TenantMembership, membership_id)
    if m is None:
        raise HTTPException(status_code=404, detail="成员关系不存在")
    m.is_tenant_admin = payload.is_tenant_admin
    db.commit()
    db.refresh(m)
    user = db.get(models.User, m.user_id)
    return _member_out(m, user, db)


@router.delete("/members/{membership_id}", status_code=204)
def remove_member(membership_id: int, db: Session = Depends(get_db),
                  _: models.User = Depends(require_super_admin)):
    set_current_tenant(None)
    m = db.get(models.TenantMembership, membership_id)
    if m is None:
        raise HTTPException(status_code=404, detail="成员关系不存在")
    from ..membership_svc import remove
    remove(db,m)
    db.commit()


# ---------- 平台超级管理员(跨租户全局用户)----------
@router.get("/users", response_model=list[PlatformUserOut])
def list_all_users(keyword: str = "", db: Session = Depends(get_db),
                   _: models.User = Depends(require_super_admin)):
    """跨租户列出全局用户(含平台超管标记与所属租户)。"""
    set_current_tenant(None)
    stmt = select(models.User).order_by(models.User.id)
    kw = keyword.strip()
    if kw:
        like = f"%{kw}%"
        stmt = stmt.where(or_(models.User.username.ilike(like),
                              models.User.display_name.ilike(like)))
    return [_platform_user_out(db, u) for u in db.scalars(stmt).all()]


@router.put("/users/{user_id}/super-admin", response_model=PlatformUserOut)
def set_super_admin(user_id: int, payload: SuperAdminIn, db: Session = Depends(get_db),
                    _: models.User = Depends(require_super_admin)):
    """设置/取消某用户的平台超级管理员身份。取消时须保留至少一个超管。"""
    set_current_tenant(None)
    user = db.get(models.User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if payload.is_super_admin and not user.is_active:
        raise HTTPException(409, "请先启用用户再授予平台超级管理员")
    if is_saas() and payload.is_super_admin and not user.is_super_admin:
        raise HTTPException(409,'新运营授权须通过独立邮箱邀请、本人验证及确认，不直接切换企业账号权限')
    if not payload.is_super_admin and user.is_super_admin and user.is_active:
        remaining = db.scalar(select(func.count()).select_from(models.User)
                              .where(models.User.is_super_admin.is_(True), models.User.is_active.is_(True)))
        if (remaining or 0) <= 1:
            raise HTTPException(status_code=400, detail="至少保留一个平台超级管理员")
    if is_saas() and user.is_super_admin and not payload.is_super_admin:
        from sqlalchemy import delete
        db.execute(delete(models.TenantMembership).where(models.TenantMembership.user_id==user.id))
        db.execute(delete(models.UserRole).where(models.UserRole.user_id==user.id).execution_options(skip_tenant=True))
    user.is_super_admin = payload.is_super_admin
    db.commit()
    db.refresh(user)
    return _platform_user_out(db, user)


DEFAULT_PLANS = [
    dict(code="trial", name="试用套餐", max_users=3, price="0", billing_cycle="manual", is_active=True, note="默认参考配额，可修改；到期日由租户订阅单独维护"),
    dict(code="standard", name="标准套餐", max_users=0, price="0", billing_cycle="manual", is_active=True, note="默认不限人数，价格待平台维护"),
    dict(code="pro", name="专业套餐", max_users=0, price="0", billing_cycle="manual", is_active=True, note="价格待平台维护"),
    dict(code="enterprise", name="企业套餐", max_users=0, price="0", billing_cycle="manual", is_active=True, note="价格待平台维护"),
]


class PlanIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    max_users: int = Field(default=0, ge=0)
    price: Decimal = Field(default=0, ge=0, max_digits=18, decimal_places=2)
    billing_cycle: str = "manual"
    is_active: bool = True
    note: str = ""
    plan_limits: PlanLimits | None = None


def plan_catalog(db):
    result = {p["code"]: dict(p) for p in DEFAULT_PLANS}
    for p in db.scalars(select(models.PlatformPlan)):
        result[p.code] = {c.name: getattr(p, c.name) for c in p.__table__.columns}
    return list(result.values())


@router.get("/plans")
def list_plans(db: Session = Depends(get_db), _: models.User = Depends(require_super_admin)):
    return plan_catalog(db)


@router.post("/plans", status_code=201)
def create_plan(payload: PlanIn, db: Session = Depends(get_db), actor: models.User = Depends(require_super_admin)):
    from uuid import uuid4
    # 服务端分配稳定编号，不受客户端名称/列表顺序影响。
    code = "p" + uuid4().hex[:19]
    while any(p["code"] == code for p in plan_catalog(db)):
        code = "p" + uuid4().hex[:19]
    return save_plan(code, payload, db, actor)


@router.put("/plans/{code}")
def save_plan(code: str, payload: PlanIn, db: Session = Depends(get_db), actor: models.User = Depends(require_super_admin)):
    import re
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,19}", code):
        raise HTTPException(400, "套餐编码须为小写字母开头的20位以内字母数字、横线或下划线")
    if payload.billing_cycle not in {"manual", "month", "year"}:
        raise HTTPException(400, "计费周期无效")
    row = db.get(models.PlatformPlan, code)
    total = payload.plan_limits.max_members if payload.plan_limits else 0
    if total and (not payload.max_users or payload.max_users > total):
        raise HTTPException(422, "有限的账号总数要求设置不超过总数的启用人数上限")
    if row is None:
        row = models.PlatformPlan(code=code)
        db.add(row)
    for k, v in payload.model_dump().items():
        if k == 'plan_limits' and k not in payload.model_fields_set:
            continue
        setattr(row, k, v.strip() if isinstance(v, str) else v)
    if not row.name:
        raise HTTPException(400, "套餐名称不能为空")
    db.commit()
    from ..stripe_product_setup import sync_after_plan_change
    message = sync_after_plan_change(db, row, actor)
    result = next(p for p in plan_catalog(db) if p["code"] == code)
    return {**result, "stripe_price_sync": message} if message else result


class PlatformUserCreateIn(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=6)
    display_name: str = ""
    is_super_admin: bool = False


@router.post("/users", response_model=PlatformUserOut, status_code=201)
def create_platform_user(payload: PlatformUserCreateIn, db: Session = Depends(get_db), _: models.User = Depends(require_super_admin)):
    if is_saas():raise HTTPException(409,'SaaS新账号须验证邮箱：平台人员使用运营邀请，企业成员由企业管理员邀请')
    username = payload.username.strip()
    if not username:
        raise HTTPException(400, "用户名不能为空")
    if db.scalar(select(models.User).where(models.User.username == username)):
        raise HTTPException(409, "用户名已存在，请在列表调整身份或在成员管理关联")
    row = models.User(username=username, display_name=payload.display_name.strip() or username,
                      password_hash=auth_svc.hash_password(payload.password),
                      is_active=True, is_super_admin=payload.is_super_admin)
    db.add(row); db.commit(); db.refresh(row)
    return _platform_user_out(db, row)


class PlatformUserUpdateIn(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=6)


@router.put("/users/{user_id}", response_model=PlatformUserOut)
def update_platform_user(user_id: int, payload: PlatformUserUpdateIn, db: Session = Depends(get_db), _: models.User = Depends(require_super_admin)):
    row = db.get(models.User, user_id)
    if row is None:
        raise HTTPException(404, "用户不存在")
    if is_saas() and not row.is_super_admin:
        raise HTTPException(403,'企业账号特殊维护须指定目标企业、异常原因并走审计恢复入口；不直接代设登录口令')
    if row.is_super_admin and row.is_active and payload.is_active is False:
        others = db.scalar(select(func.count()).select_from(models.User).where(
            models.User.is_super_admin.is_(True), models.User.is_active.is_(True), models.User.id != row.id))
        if not others:
            raise HTTPException(409, "至少保留一个启用的平台超级管理员")
    if payload.display_name is not None:
        row.display_name = payload.display_name.strip()
    if payload.is_active is not None:
        row.is_active = payload.is_active
    if payload.password is not None:
        row.password_hash = auth_svc.hash_password(payload.password)
        row.auth_version=(row.auth_version or 0)+1
    db.commit(); db.refresh(row)
    return _platform_user_out(db, row)
