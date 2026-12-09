"""认证 API:登录、当前用户信息、修改密码。"""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from .. import models, auth_svc, subscription
from ..config import is_saas, DEFAULT_TENANT_ID, settings
from ..tenant import set_current_tenant
from ..schemas_read import (
    AuthUserOut, LoginOut, PermissionModuleOut, SuccessOut,
)
from ..auth_mw import current_user

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str
    password: str
    tenant_id: int | None = None        # 多租户:会话选定的租户(私有化忽略)


class ChangePwIn(BaseModel):
    old_password: str
    new_password: str


def _memberships(db: Session, user: models.User) -> list[tuple[models.Tenant, bool]]:
    """返回用户可登录的(启用中)租户列表及其是否为该租户管理员。"""
    rows = db.execute(
        select(models.Tenant, models.TenantMembership.is_tenant_admin)
        .join(models.TenantMembership,
              models.TenantMembership.tenant_id == models.Tenant.id)
        .where(models.TenantMembership.user_id == user.id,
               models.TenantMembership.is_active.is_(True),
               models.Tenant.is_active.is_(True))
        .order_by(models.Tenant.id)
    ).all()
    return [(t, bool(admin)) for t, admin in rows]


def _user_info(db: Session, user: models.User, tenant_id: int | None,
               is_tenant_admin: bool = False) -> dict:
    # 权限依赖 user.roles,后者按当前租户过滤——调用前须已 set_current_tenant(tenant_id)
    # 超管与账套(租户)管理员均为全权 ["*"],与后端 user_has 豁免保持一致
    platform=auth_svc.platform_operator(user)
    if platform:tenant_id=None;is_tenant_admin=False
    perms = ['platform:*'] if platform else ["*"] if (user.is_super_admin or is_tenant_admin) else sorted(auth_svc.user_perms(user))
    tenant = db.get(models.Tenant, tenant_id) if tenant_id else None
    membership=db.scalar(select(models.TenantMembership).where(models.TenantMembership.tenant_id==tenant_id,models.TenantMembership.user_id==user.id)) if tenant_id and is_saas() else None
    employee_id=membership.employee_id if membership and membership.employee_id is not None else user.employee_id
    if tenant_id and employee_id:
        employee=db.get(models.Employee,employee_id)
        if not employee or employee.tenant_id!=tenant_id:employee_id=None
    return {
        "id": user.id, "username": user.username, "display_name": membership.display_name if membership and membership.display_name is not None else user.display_name,
        'email':user.email,'email_verified':bool(user.email_verified_at),
        "is_super_admin": user.is_super_admin,
        "employee_id": None if platform else employee_id,
        "roles": ['平台超级管理员'] if platform else [r.name for r in user.roles],
        "permissions": perms,
        "tenant_id": tenant_id,
        "tenant_name": tenant.name if tenant else None,
        "is_tenant_admin": is_tenant_admin,
        "is_saas": is_saas(),
        "billing_only": bool(is_saas() and not user.is_super_admin and is_tenant_admin and subscription.usable_reason(tenant)),
    }


def _issue(db: Session, user: models.User, tenant_id: int | None, is_tenant_admin: bool) -> dict:
    """在指定租户上下文内签发令牌并返回用户信息。"""
    if auth_svc.platform_operator(user):tenant_id=None;is_tenant_admin=False
    # SaaS 订阅管控:非超管登录到期/停用租户直接拒绝(超管仅平台后台)
    if is_saas() and not user.is_super_admin:
        reason = subscription.usable_reason(db.get(models.Tenant, tenant_id))
        tenant=db.get(models.Tenant,tenant_id)
        renewal_only=bool(is_tenant_admin and tenant and tenant.is_active and tenant.status!='suspended')
        if reason is not None and not renewal_only:
            raise HTTPException(status_code=403, detail=reason)
    set_current_tenant(tenant_id)        # 使 user.roles/权限按该租户过滤
    db.refresh(user)                     # 重新加载 roles(应用租户过滤)
    token = auth_svc.make_token(user.id, tenant_id,user.auth_version or 0)
    return {"token": token, "user": _user_info(db, user, tenant_id, is_tenant_admin),
            "need_tenant": False, "tenants": []}


@router.post("/login", response_model=LoginOut)
def login(payload: LoginIn, db: Session = Depends(get_db)):
    user=None
    if '@' in payload.username:
        from ..mail_service import email
        try:address=email(payload.username)
        except HTTPException:address=None
        if address:user=db.scalar(select(models.User).where(models.User.email==address,models.User.email_verified_at.is_not(None)))
    if user is None:
        user = db.scalar(select(models.User).where(models.User.username == payload.username))
        if user and is_saas() and user.email_verified_at:user=None
    if user is None or not user.is_active or not auth_svc.verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    # 私有化:恒为默认租户,前端无需选择
    if not is_saas():
        return _issue(db, user, DEFAULT_TENANT_ID, bool(user.is_super_admin))

    # SaaS:按成员关系解析/选择租户
    members = _memberships(db, user)
    admin_map = {t.id: adm for t, adm in members}

    # 平台超管不签发任何租户业务身份，即便保留历史成员记录。
    if user.is_super_admin:
        return _issue(db, user, None, False)

    if not members:
        raise HTTPException(status_code=403, detail="该账号未分配任何租户,请联系管理员")

    if payload.tenant_id is not None:
        if payload.tenant_id not in admin_map:
            raise HTTPException(status_code=403, detail="无权登录所选租户")
        return _issue(db, user, payload.tenant_id, admin_map[payload.tenant_id])

    if len(members) == 1:
        t, adm = members[0]
        return _issue(db, user, t.id, adm)

    # 多个可选租户:返回列表,前端选择后携带 tenant_id 重新登录
    return {
        "token": None, "user": None, "need_tenant": True,
        "tenants": [{"id": t.id, "name": t.name, "code": t.code,
                     "is_tenant_admin": adm} for t, adm in members],
    }


class RegisterIn(BaseModel):
    tenant_name: str
    username: str
    password: str
    display_name: str = ""


@router.get("/register-open", response_model=SuccessOut)
def register_open(db:Session=Depends(get_db)):
    """前端探测:当前是否开放自助注册(saas 且开关开启)。"""
    from ..mail_service import registration_open
    return {'success':registration_open(db)}


@router.post("/register", response_model=LoginOut)
def register(payload: RegisterIn, db: Session = Depends(get_db)):
    """自助注册:开通新租户 + 管理员账号,进入试用期并自动登录。仅 saas 且开关开启。"""
    from datetime import date, timedelta
    from ..tenant_provision import provision_tenant
    if not (is_saas() and settings.allow_self_registration):
        raise HTTPException(status_code=403, detail="当前未开放自助注册")
    raise HTTPException(409,'新注册必须先验证邮箱，请使用邮箱注册入口')
    tenant_name = payload.tenant_name.strip()
    uname = payload.username.strip()
    if not tenant_name:
        raise HTTPException(status_code=400, detail="企业/租户名称不能为空")
    if len(uname) < 2:
        raise HTTPException(status_code=400, detail="用户名至少 2 位")
    if len(payload.password) < 6:
        raise HTTPException(status_code=400, detail="密码至少 6 位")
    if db.scalar(select(models.User).where(models.User.username == uname)):
        raise HTTPException(status_code=409, detail="用户名已存在")

    set_current_tenant(None)
    expires = (date.today() + timedelta(days=settings.trial_days)).isoformat()
    tenant = models.Tenant(name=tenant_name, code="", is_active=True,
                           plan="trial", status="trial", expires_at=expires, max_users=0)
    db.add(tenant)
    db.flush()
    from ..tenant_codes import assign
    assign(db,tenant)
    admin = models.User(
        username=uname, display_name=(payload.display_name or uname).strip(),
        password_hash=auth_svc.hash_password(payload.password),
        is_super_admin=False, is_active=True)
    db.add(admin)
    db.flush()
    db.add(models.TenantMembership(user_id=admin.id, tenant_id=tenant.id, is_tenant_admin=True))
    db.commit()
    provision_tenant(db, tenant.id)      # 预置科目/明细/角色/流程/企业信息
    set_current_tenant(None)
    db.refresh(admin)
    return _issue(db, admin, tenant.id, True)


class SetupIn(BaseModel):
    username: str
    password: str
    display_name: str = ""


def _needs_setup(db: Session) -> bool:
    """系统尚无任何用户 → 需首次设置超级管理员。"""
    return db.scalar(select(models.User.id).limit(1)) is None


@router.get("/setup-state", response_model=SuccessOut)
def setup_state(db: Session = Depends(get_db)):
    """前端探测:是否需要首次设置(尚无任何用户)。"""
    return {"success": _needs_setup(db)}


@router.post("/setup", response_model=LoginOut)
def setup(payload: SetupIn, db: Session = Depends(get_db)):
    """首次设置平台超级管理员(仅当系统尚无任何用户时可用),完成后自动登录。"""
    if not _needs_setup(db):
        raise HTTPException(status_code=409, detail="系统已初始化,无法重复设置")
    uname = payload.username.strip()
    if len(uname) < 2:
        raise HTTPException(status_code=400, detail="用户名至少 2 位")
    if len(payload.password) < 6:
        raise HTTPException(status_code=400, detail="密码至少 6 位")
    set_current_tenant(None)
    admin = models.User(
        username=uname, display_name=(payload.display_name or uname).strip(),
        password_hash=auth_svc.hash_password(payload.password),
        is_super_admin=True, is_active=True)
    db.add(admin)
    db.flush()
    # 关联默认租户(便于超管直接进入使用;平台管理不依赖成员关系)
    default = db.get(models.Tenant, DEFAULT_TENANT_ID)
    if default is not None and not is_saas():
        db.add(models.TenantMembership(
            user_id=admin.id, tenant_id=DEFAULT_TENANT_ID, is_tenant_admin=True))
    db.commit()
    db.refresh(admin)
    return _issue(db, admin, DEFAULT_TENANT_ID, True)


@router.get("/me", response_model=AuthUserOut)
def me(request: Request, db: Session = Depends(get_db)):
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    fresh = db.get(models.User, user.id)
    tid = getattr(request.state, "tenant_id", None)
    is_admin = False
    if tid is not None and not fresh.is_super_admin:
        m = db.scalar(select(models.TenantMembership.is_tenant_admin).where(
            models.TenantMembership.user_id == fresh.id,
            models.TenantMembership.tenant_id == tid,models.TenantMembership.is_active.is_(True)))
        is_admin = bool(m)
    elif fresh.is_super_admin:
        is_admin = True
    return _user_info(db, fresh, tid, is_admin)


@router.post("/change-password", response_model=SuccessOut)
def change_password(payload: ChangePwIn, request: Request, db: Session = Depends(get_db)):
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    fresh = db.get(models.User, user.id)
    if not auth_svc.verify_password(payload.old_password, fresh.password_hash):
        raise HTTPException(status_code=400, detail="原密码错误")
    if len(payload.new_password) < 6:
        raise HTTPException(status_code=400, detail="新密码至少 6 位")
    fresh.password_hash = auth_svc.hash_password(payload.new_password)
    fresh.auth_version=(fresh.auth_version or 0)+1
    db.commit()
    return {"success": True}


@router.get("/permission-catalog", response_model=list[PermissionModuleOut])
def permission_catalog():
    return auth_svc.catalog()


class SwitchTenantIn(BaseModel):
    tenant_id: int


@router.get("/tenants")
def available_tenants(request: Request, db: Session = Depends(get_db)):
    actor = current_user(request)
    if actor is None:
        raise HTTPException(401, "未登录")
    user = db.get(models.User, actor.id)
    if auth_svc.platform_operator(user):return []
    if user.is_super_admin:
        rows = [(t, True) for t in db.scalars(select(models.Tenant).order_by(models.Tenant.id))]
    else:
        rows = _memberships(db, user)
    return [{"id": t.id, "name": t.name, "is_tenant_admin": admin,
             "unavailable_reason": None if user.is_super_admin else subscription.usable_reason(t),
             "renewal_available":bool(admin and t.is_active and t.status!='suspended')}
            for t, admin in rows]


@router.post("/switch-tenant", response_model=LoginOut)
def switch_tenant(payload: SwitchTenantIn, request: Request, db: Session = Depends(get_db)):
    if not is_saas():
        raise HTTPException(409, "私有化模式不支持切换租户")
    actor = current_user(request)
    if actor is None:
        raise HTTPException(401, "未登录")
    user = db.get(models.User, actor.id)
    if auth_svc.platform_operator(user):raise HTTPException(403,'平台管理员不能切换为租户业务身份，请使用独立企业账号')
    tenant = db.get(models.Tenant, payload.tenant_id)
    if tenant is None:
        raise HTTPException(404, "租户不存在")
    admin = db.scalar(select(models.TenantMembership.is_tenant_admin).where(
        models.TenantMembership.user_id == user.id,
        models.TenantMembership.tenant_id == tenant.id,models.TenantMembership.is_active.is_(True)))
    if not user.is_super_admin and admin is None:
        raise HTTPException(403, "不是目标租户成员")
    return _issue(db, user, tenant.id, bool(user.is_super_admin or admin))
