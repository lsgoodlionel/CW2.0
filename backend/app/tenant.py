"""多租户隔离机制:租户上下文 + SQLAlchemy 全局自动过滤/回填。

设计要点:
- 业务模型继承 TenantMixin(附带 tenant_id 列),即自动纳入隔离,无需逐查询手加 where。
- do_orm_execute 事件:对 SELECT 统一注入 tenant_id 过滤(with_loader_criteria 覆盖所有 TenantMixin 子类)。
- before_flush 事件:对新建对象自动回填当前租户 tenant_id。
- 平台超管跨租户 / 系统初始化:将当前租户置空(None)即不过滤;或用 skip_tenant 执行选项。
- 私有化(private)模式:当前租户恒为默认租户,单租户下过滤对结果无影响,行为与单机版一致。
"""
from contextvars import ContextVar
from threading import Lock

from sqlalchemy import Integer, event
from sqlalchemy.orm import Mapped, mapped_column, Session, with_loader_criteria

from .config import DEFAULT_TENANT_ID, is_saas

# 当前请求的租户;None 表示不做租户过滤(平台超管跨租户 / 系统初始化)
_current_tenant: ContextVar[int | None] = ContextVar("current_tenant", default=None)
_install_lock = Lock()


def set_current_tenant(tenant_id: int | None) -> None:
    _current_tenant.set(tenant_id)


def get_current_tenant() -> int | None:
    return _current_tenant.get()


def tenant_get(db, model, ident):
    """按主键取对象,并强制校验其归属当前租户(防跨租户越权)。

    `db.get()` 走主键 / identity map,不触发 do_orm_execute 的 SELECT 级租户过滤,
    因此 A 租户可传入 B 租户对象 id 直接读到并 update/delete。此辅助在取出后断言
    对象 tenant_id 与当前租户一致,不一致视为「不存在」返回 None(等价 404,不泄露)。
    当前租户为 None(平台超管跨租户 / 系统初始化)时不校验。非 TenantMixin 对象直接返回。
    """
    obj = db.get(model, ident)
    if obj is None:
        return None
    tid = _current_tenant.get()
    if tid is not None and isinstance(obj, TenantMixin) and getattr(obj, "tenant_id", None) != tid:
        return None
    return obj


class TenantMixin:
    """业务模型混入:附带 tenant_id 列,自动参与租户隔离。"""
    tenant_id: Mapped[int] = mapped_column(
        Integer, index=True, nullable=False,
        default=DEFAULT_TENANT_ID, server_default=str(DEFAULT_TENANT_ID),
    )


def _apply_tenant_filter(orm_execute_state):  # noqa: ANN001
    # SELECT / UPDATE / DELETE 均保留租户过滤，包括关系读取。
    if not (orm_execute_state.is_select or orm_execute_state.is_update or orm_execute_state.is_delete):
        return
    if orm_execute_state.execution_options.get("skip_tenant"):
        return
    tid = _current_tenant.get()
    if tid is None:
        return
    orm_execute_state.statement = orm_execute_state.statement.options(
        with_loader_criteria(
            TenantMixin,
            lambda cls: cls.tenant_id == tid,
            include_aliases=True,
        )
    )


def _fill_tenant_id(session, flush_context, instances):  # noqa: ANN001
    tid = _current_tenant.get()
    new_tenant_objs = [o for o in session.new if isinstance(o, TenantMixin)]
    if tid is None:
        if is_saas():
            offending = [o for o in new_tenant_objs if getattr(o, "tenant_id", None) in (None, 0)]
            if offending:
                raise RuntimeError("多租户模式下未选定租户,禁止写入租户数据")
        return
    for obj in new_tenant_objs:
        if getattr(obj, "tenant_id", None) in (None, 0):
            obj.tenant_id = tid


def install_tenant_isolation() -> None:
    """线程安全幂等注册；重复生命周期/测试不叠加过滤监听，隔离逻辑保持。"""
    with _install_lock:
        if not event.contains(Session, "do_orm_execute", _apply_tenant_filter):
            event.listen(Session, "do_orm_execute", _apply_tenant_filter)
        if not event.contains(Session, "before_flush", _fill_tenant_id):
            event.listen(Session, "before_flush", _fill_tenant_id)
