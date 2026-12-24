"""鉴权中间件:全站强制登录 + 按路径的权限校验。超管放行一切。"""
from sqlalchemy import select
from sqlalchemy.orm import noload, selectinload
from sqlalchemy.orm.attributes import set_committed_value
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import auth_svc, models
from .config import settings, is_saas
from . import tenant as tenant_ctx
from .database import SessionLocal
import re

# 无需登录即可访问
_OPEN = {"/api/health", "/api/auth/login", "/api/auth/register", "/api/auth/register-open",
         "/api/auth/setup", "/api/auth/setup-state", "/api/payments/alipay/notify", "/api/payments/wechat/notify", "/api/payments/stripe/notify", "/api/payments/alipay/messages"}
_OPEN.add('/api/public/agreements')
_OPEN.update({'/api/auth/email/request','/api/auth/email/state','/api/auth/email/complete'})
_OPEN.add('/api/alipay/merchant-authorization/callback')
_OPEN.add('/api/alipay/merchant-authorization/messages')


def _token_from_request(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    # 附件预览/下载等由浏览器直接发起(img/iframe/a),无法带 Authorization 头,
    # 允许通过 ?token= 传令牌;令牌仍经同一校验。
    return request.query_params.get("token", "")


def _load_user(uid: int):
    """在当前租户上下文内加载用户及其角色/权限(角色按租户过滤)。"""
    db = SessionLocal()
    try:
        user = db.scalar(select(models.User).where(models.User.id==uid).options(noload(models.User.roles)))
        if user is None or not user.is_active:
            return None
        # 触发加载 roles/permissions(lazy selectin)后 expunge,供中间件与下游使用
        if not auth_svc.platform_operator(user):
            # 初次平台身份判别使用noload；必须显式覆盖该加载策略，refresh仍会保留noload。
            user=db.scalar(select(models.User).where(models.User.id==uid)
                .options(selectinload(models.User.roles).selectinload(models.Role.permissions))
                .execution_options(populate_existing=True))
            _ = [(r.id, [p.perm for p in r.permissions]) for r in user.roles]
            if is_saas() and (tid:=tenant_ctx.get_current_tenant()) is not None:
                member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.user_id==uid,models.TenantMembership.tenant_id==tid,models.TenantMembership.is_active.is_(True)))
                if member:
                    employee_id=member.employee_id if member.employee_id is not None else user.employee_id
                    employee=db.get(models.Employee,employee_id) if employee_id else None
                    set_committed_value(user,'employee_id',employee_id if employee and employee.tenant_id==tid else None)
                    if member.display_name is not None:set_committed_value(user,'display_name',member.display_name)
        db.expunge(user)
        return user
    finally:
        db.close()


def _membership_role(uid: int, tid: int) -> bool | None:
    """返回该用户在租户的成员身份:None=非成员;True/False=成员且是否租户管理员。"""
    db = SessionLocal()
    try:
        return db.scalar(select(models.TenantMembership.is_tenant_admin).where(
            models.TenantMembership.user_id == uid,
            models.TenantMembership.tenant_id == tid,
            models.TenantMembership.is_active.is_(True)))
    finally:
        db.close()


def _tenant_access(tid: int, module: str | None):
    """租户到期/停用时返回拦截原因(可用返回 None)。"""
    from . import subscription
    from .plan_limits import module_allowed
    db = SessionLocal()
    try:
        tenant = db.get(models.Tenant, tid)
        return subscription.usable_reason(tenant), module_allowed(tenant, module)
    finally:
        db.close()


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        method = request.method
        transaction_notify=method=='POST' and re.fullmatch(r'/api/transaction-feed/alipay/notify/[a-f0-9]{32}',path)
        if method == "OPTIONS" or not path.startswith("/api") or path in _OPEN or transaction_notify:
            return await call_next(request)

        from .config import is_saas, DEFAULT_TENANT_ID
        from . import tenant as tenant_ctx

        # 1) 先解析令牌得到 uid 与令牌内选定租户 tid
        raw = _token_from_request(request)
        payload = auth_svc.parse_token_payload(raw) if raw else None
        uid = int(payload["uid"]) if payload else None
        token_tid = payload.get("tid") if payload else None

        # 2) 确定并设置当前租户上下文(须在加载角色之前,使角色/权限按租户过滤)
        if not is_saas():
            tid = DEFAULT_TENANT_ID
        else:
            tid = token_tid                # SaaS 恒以令牌携带的租户为准(缺失→None→未授权)
        request.state.tenant_id = tid
        tenant_ctx.set_current_tenant(tid)

        # 3) 加载用户(角色已按租户过滤),并在 SaaS 下校验成员关系与租户管理员身份
        user = _load_user(uid) if uid is not None else None
        if user is not None and payload.get('av',0)!=(user.auth_version or 0):user=None
        if auth_svc.platform_operator(user):
            # 包括升级前携带tid的旧超管令牌；不能靠旧会话或改URL继续访问账务。
            tid=None;request.state.tenant_id=None;tenant_ctx.set_current_tenant(None)
            safe=path.startswith('/api/platform/') or path in {
                '/api/about','/api/notifications','/api/auth/me','/api/auth/change-password',
                '/api/auth/tenants','/api/auth/switch-tenant','/api/auth/permission-catalog',
            } or path.startswith('/api/auth/email/') or path.startswith('/api/notifications/')
            if not safe:return JSONResponse({'detail':'平台管理员仅管理运营平台，不能访问企业资料、账务、原件或租户支付账户；请使用独立的企业账号'},status_code=403)
        if user is not None and is_saas() and not user.is_super_admin:
            role = _membership_role(uid, tid) if tid is not None else None
            if role is None:
                user = None                # 令牌未选租户或非该租户成员 → 视为未授权
            else:
                # 账套管理员:本租户内全权(user_has 据此豁免);请求级实例属性,不入库
                user._is_tenant_admin = bool(role)
        request.state.user = user

        if (settings.require_auth or is_saas()) and user is None:
            return JSONResponse({"detail": "未登录或登录已过期"}, status_code=401)

        # 3b) SaaS 订阅管控:租户到期/停用则拦截(超管豁免)
        if user is not None and is_saas() and not user.is_super_admin and tid is not None:
            needed = auth_svc.classify_perm(method, path)
            module = needed[0] if needed and needed[1] in {'create','edit','delete','approve'} else None
            reason, module_open = _tenant_access(tid, module)
            if reason is not None and not (path == '/api/billing' or path.startswith('/api/billing/') or path.startswith('/api/auth/email/') or path.startswith('/api/notifications') or path.startswith('/api/privacy/')) and path not in {"/api/auth/me", "/api/auth/tenants", "/api/auth/switch-tenant", "/api/auth/change-password",'/api/company/notifications','/api/company/notifications/confirm'}:
                return JSONResponse({"detail": reason}, status_code=403)
            if not module_open:
                return JSONResponse({"detail":f"当前套餐未开通{auth_svc.MODULES[module]}录入和处理"},status_code=403)

        if user is not None and not user.is_super_admin:
            need = auth_svc.classify_perm(method, path)
            if need is not None:
                module, action = need
                if not auth_svc.user_has(user, module, action):
                    return JSONResponse(
                        {"detail": f"无权限:{auth_svc.MODULES.get(module, module)}·"
                                   f"{auth_svc.ACTIONS.get(action, action)}"},
                        status_code=403)
        return await call_next(request)


def current_user(request: Request):
    """FastAPI 依赖:取当前登录用户(中间件已解析)。"""
    return getattr(request.state, "user", None)
