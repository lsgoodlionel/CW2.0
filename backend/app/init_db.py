"""初始化:建表、轻量迁移、预置科目与企业信息单例。幂等。"""
from sqlalchemy import inspect, text, select

from .database import Base, engine, SessionLocal
from . import models
from . import intake_models, intake_group_models, intake_guard, intake_feedback, llm_settings, financial_rules  # Register CW2.0 tables before create_all.
from .seed_accounts import ACCOUNTS
from . import identity_models
from .seed_subaccounts import SUB_ACCOUNTS
from .seed_financial_rules import seed_financial_rule_presets
from .seed_financial_accounts import seed_financial_account_presets
from . import subaccounts_svc
from . import report_disclosures  # Register persistent annual disclosure facts before create_all.
from . import report_workspace  # Saved report inputs and immutable review history.
from . import billing_models  # Platform subscription aftercare storage.
from . import payment_models  # Global platform payment ledger; no startup payment or entitlement mutation.
from . import transaction_models  # Tenant-owned source ledger; no startup sync without explicit enable.
from . import alipay_merchant_models  # Register authorization tables for standalone bootstrap.


# 全平台备份表在create_all前注册，不归属租户。
from . import platform_backup_models

def init_db() -> None:
    from .tenant import set_current_tenant
    from .config import DEFAULT_TENANT_ID
    Base.metadata.create_all(bind=engine)
    _migrate(engine)
    db = SessionLocal()
    # 种子/回填全程置于默认租户上下文:新建对象经 before_flush 自动回填 tenant_id=1,
    # 存在性检查经 SELECT 过滤仅针对默认租户,行为与单机版一致。
    set_current_tenant(DEFAULT_TENANT_ID)
    try:
        _seed_tenant(db)                 # 默认租户须先于其它种子(存量数据归属租户1)
        _seed_accounts(db)
        _seed_company(db)
        seed_financial_rule_presets(db)
        seed_financial_account_presets(db)
        db.commit()
        _seed_subaccounts(db)
        _backfill_entry_sub_account_id(db)
        _backfill_employee_positions(db)
        _seed_super_admin(db)            # 平台超管(全局用户,仅首次)
        _seed_roles(db)                  # 默认租户的系统角色
        _backfill_approval_perms(db)
        _seed_workflow(db)
        _seed_membership(db)             # 为已有用户补齐默认租户成员关系
        from .workflow_presets import ensure_defaults
        for tenant_id in db.scalars(select(models.Tenant.id)).all():
            set_current_tenant(tenant_id)
            ensure_defaults(db)
        db.commit()
    finally:
        set_current_tenant(None)
        db.close()


def _seed_tenant(db) -> None:
    """缺失时创建长期有效默认租户；已有租户配置保持不变。"""
    default = db.get(models.Tenant, 1)
    if default is None:
        company = db.get(models.CompanyInfo, 1)
        name = (company.name if company else None) or "默认企业"
        db.add(models.Tenant(
            id=1, name=name, code="default", is_active=True,
            plan="enterprise", status="active", expires_at="", max_users=0))
        db.commit()
    from .tenant_codes import backfill
    backfill(db);db.commit()
    # 已存在的试用/停用/到期及套餐、期限属于平台配置，重启不得重置。
    if db.get_bind().dialect.name == 'postgresql':
        # 显式插入默认id=1不会推进PostgreSQL序列；仅落后时推进，绝不回退已用序列。
        db.execute(text("""SELECT setval(pg_get_serial_sequence('tenants','id'),
            (SELECT MAX(id) FROM tenants), true)
            WHERE COALESCE(pg_sequence_last_value(pg_get_serial_sequence('tenants','id')::regclass),0)
                < (SELECT MAX(id) FROM tenants)"""))
        db.commit()


def _seed_membership(db) -> None:
    """仅在旧单租户尚无成员记录时迁移；SaaS 已启用后不自动扩大成员范围。"""
    from .config import is_saas
    if is_saas() and (
        db.scalar(select(models.TenantMembership.id).limit(1)) is not None
        or db.scalar(select(models.Tenant.id).where(models.Tenant.id != 1).limit(1)) is not None
    ):
        return
    existing = {uid for (uid,) in db.execute(
        select(models.TenantMembership.user_id).where(
            models.TenantMembership.tenant_id == 1)).all()}
    changed = False
    for u in db.scalars(select(models.User)).all():
        if u.id in existing:
            continue
        db.add(models.TenantMembership(
            user_id=u.id, tenant_id=1, is_tenant_admin=bool(u.is_super_admin)))
        changed = True
    if changed:
        db.commit()


# 已存在的表在版本迭代中新增的列:{表名: [(列名, 建列 DDL 片段), ...]}
_ADDED_COLUMNS = {
    'platform_audit':[('reason',"VARCHAR(500) NOT NULL DEFAULT ''"),('target_user_id','INTEGER'),('tenant_id','INTEGER')],
    'tenant_memberships':[('is_active','BOOLEAN NOT NULL DEFAULT TRUE'),('display_name','VARCHAR(60)'),('employee_id','INTEGER')],
    'payment_orders':[('tenant_hidden','BOOLEAN NOT NULL DEFAULT FALSE'),('replaces_order_no','VARCHAR(64)')],
    "auth_presets": [
        ("position", "VARCHAR(60) NOT NULL DEFAULT ''"),
        ("starter_key", "VARCHAR(50) NOT NULL DEFAULT ''"),
    ],
    "intake_batches": [
        ("grouping_status", "VARCHAR(20) NOT NULL DEFAULT 'queued'"),
        ("grouping_attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("grouping_started_at", "TIMESTAMP"),
        ("grouping_completed_at", "TIMESTAMP"),
        ("grouping_error", "VARCHAR(200) NOT NULL DEFAULT ''"),
    ],
    "llm_settings": [("timeout_seconds", "INTEGER NOT NULL DEFAULT 20")],
    "financial_rules": [
        ("company_tax_id", "VARCHAR(40) DEFAULT ''"),
        ("approval_note", "VARCHAR(500) DEFAULT ''"),
    ],
    "financial_rule_presets": [
        ("standard", "VARCHAR(30) NOT NULL DEFAULT 'small'"),
        ("industries", "JSON NOT NULL DEFAULT '[]'"),
        ("pack_version", "VARCHAR(30) NOT NULL DEFAULT '2026.12.1'"),
        ("auto_apply", "BOOLEAN NOT NULL DEFAULT FALSE"),
    ],
    "intake_documents": [
        ("batch_id", "INTEGER"),
        ("expense_claim_id", "INTEGER"),
    ],
    "vouchers": [
        ("customer_id", "INTEGER"),
        ("workflow_instance_id", "INTEGER"),
        ("required_attachment_kinds", "VARCHAR(200) DEFAULT ''"),
    ],
    "voucher_entries": [
        ("sub_account_id", "INTEGER"),
    ],
    "attachments": [
        ("expense_application_id", "INTEGER"),
        ("expense_claim_id", "INTEGER"),
        ("contract_id", "INTEGER"),
        ("tax_filing_id", "INTEGER"),
    ],
    "expense_claims": [
        ("application_id", "INTEGER"),
        ("contract_id", "INTEGER"),
    ],
    "expense_applications": [
        ("contract_id", "INTEGER"),
    ],
    "employees": [
        ("leave_date", "VARCHAR(20) DEFAULT ''"),
    ],
    "customers": [
        ("party_type", "VARCHAR(20) DEFAULT 'enterprise'"),
    ],
    "contracts": [
        ("tax_rate", "NUMERIC(6,2) DEFAULT 0"),
        ("tax_amount", "NUMERIC(18,2) DEFAULT 0"),
        ("direction", "VARCHAR(10) DEFAULT 'income'"),
        ("workflow_instance_id", "INTEGER"),
    ],
    "tax_filings": [
        ("tax_item", "VARCHAR(40) DEFAULT ''"),
        ("workflow_instance_id", "INTEGER"),
    ],
    "tenants": [
        ('owner_email','VARCHAR(254)'),
        ('notification_email','VARCHAR(254)'),
        ('notification_email_verified_at','TIMESTAMP'),
        ('notification_confirmed_by_user_id','INTEGER'),
        ("plan", "VARCHAR(20) DEFAULT 'trial'"),
        ("status", "VARCHAR(20) DEFAULT 'trial'"),
        ("expires_at", "VARCHAR(20) DEFAULT ''"),
        ("max_users", "INTEGER DEFAULT 0"),
    ],
    "users": [('email','VARCHAR(254)'),('email_verified_at','TIMESTAMP'),('auth_version','INTEGER NOT NULL DEFAULT 0')],
    "operation_logs": [
        ("detail", "TEXT DEFAULT ''"),
        ("operator", "VARCHAR(50) DEFAULT ''"),
    ],
    "company_info": [
        ("accountant_employee_id", "INTEGER"),
        ("auditor_employee_id", "INTEGER"),
        ("bookkeeper_employee_id", "INTEGER"),
        ("recorder_employee_id", "INTEGER"),
        ("intake_claimant_employee_id", "INTEGER"),
        ("intake_employee_advance", "BOOLEAN DEFAULT FALSE"),
        ("tax_number", "VARCHAR(40) DEFAULT ''"),
        ("reg_address", "VARCHAR(200) DEFAULT ''"),
        ("phone", "VARCHAR(50) DEFAULT ''"),
        ("bank_name", "VARCHAR(120) DEFAULT ''"),
        ("bank_account", "VARCHAR(60) DEFAULT ''"),
        ("establish_date", "VARCHAR(20) DEFAULT ''"),
        ("industry", "VARCHAR(60) DEFAULT ''"),
        ("currency", "VARCHAR(20) DEFAULT '人民币'"),
        ("accounting_standard", "VARCHAR(40) DEFAULT '小企业会计准则'"),
        ("start_period", "VARCHAR(20) DEFAULT ''"),
        ("taxpayer_kind", "VARCHAR(20) DEFAULT 'general'"),
        ("is_small_micro", "BOOLEAN DEFAULT FALSE"),
        ("small_micro_auto", "BOOLEAN DEFAULT TRUE"),
        ("restricted_industry", "BOOLEAN DEFAULT FALSE"),
        ("large_voucher_threshold", "NUMERIC(18,2) DEFAULT 0"),
    ],
}


def _migrate(bind) -> None:
    """为已存在的表补充新增列(create_all 不会 ALTER 现有表)。幂等。"""
    inspector = inspect(bind)
    existing_tables = set(inspector.get_table_names())
    for table, cols in _ADDED_COLUMNS.items():
        if table not in existing_tables:
            continue
        have = {c["name"] for c in inspector.get_columns(table)}
        for name, ddl in cols:
            if name not in have:
                with bind.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
    _migrate_tenant_id(bind, inspector, existing_tables)
    _relax_attachment_voucher(bind, inspector)
    _migrate_unique_constraints(bind, inspector)
    if 'users' in existing_tables:
        with bind.begin() as conn:
            conn.execute(text('CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email)'))


def _migrate_tenant_id(bind, inspector, existing_tables) -> None:
    """为所有租户业务表补充 tenant_id 列并回填默认租户(存量数据归属租户 1)。幂等。"""
    from .tenant import TenantMixin
    from .config import DEFAULT_TENANT_ID
    # 取所有继承 TenantMixin 的映射表名
    tenant_tables = {
        m.local_table.name for m in Base.registry.mappers
        if issubclass(m.class_, TenantMixin)
    }
    for table in tenant_tables:
        if table not in existing_tables:
            continue
        have = {c["name"] for c in inspector.get_columns(table)}
        if "tenant_id" not in have:
            with bind.begin() as conn:
                conn.execute(text(
                    f"ALTER TABLE {table} ADD COLUMN tenant_id INTEGER "
                    f"NOT NULL DEFAULT {DEFAULT_TENANT_ID}"))


def _migrate_unique_constraints(bind, inspector) -> None:
    """将科目/二级科目/角色的全局唯一(code/name)迁移为按租户复合唯一。仅 Postgres,幂等。

    存量库用唯一索引 ix_*_code / ix_*_name 强制全局唯一,多租户下会阻止不同租户使用
    相同编码/角色名。此处删除旧单列唯一索引/约束,改建 (tenant_id, 列) 复合唯一约束。
    动态发现旧对象名,不依赖硬编码命名。
    """
    if bind.dialect.name != "postgresql":
        return
    # (表名, 目标单列, 新复合唯一约束名, 复合列 DDL)
    specs = [
        ("accounts", "code", "uq_account_tenant_code", "(tenant_id, code)"),
        ("sub_accounts", "code", "uq_subaccount_tenant_code", "(tenant_id, code)"),
        ("roles", "name", "uq_role_tenant_name", "(tenant_id, name)"),
    ]
    tables = set(inspector.get_table_names())
    for table, col, new_name, cols in specs:
        if table not in tables:
            continue
        ucs = inspector.get_unique_constraints(table)
        if any(uc.get("name") == new_name for uc in ucs):
            continue                      # 已迁移
        idxs = inspector.get_indexes(table)
        with bind.begin() as conn:
            # 删除旧单列唯一约束(如有)
            for uc in ucs:
                if uc.get("column_names") == [col]:
                    conn.execute(text(f'ALTER TABLE {table} DROP CONSTRAINT IF EXISTS "{uc["name"]}"'))
            # 删除旧单列唯一索引(存量库实际以此强制全局唯一)
            for ix in idxs:
                if ix.get("unique") and ix.get("column_names") == [col]:
                    conn.execute(text(f'DROP INDEX IF EXISTS "{ix["name"]}"'))
            # 新建按租户复合唯一约束
            conn.execute(text(f"ALTER TABLE {table} ADD CONSTRAINT {new_name} UNIQUE {cols}"))
            # 保留单列普通索引以加速按编码/名称查找
            conn.execute(text(f'CREATE INDEX IF NOT EXISTS ix_{table}_{col} ON {table} ({col})'))


def _relax_attachment_voucher(bind, inspector) -> None:
    """附件支持多归属:voucher_id 由 NOT NULL 放宽为可空(仅 Postgres 需要 ALTER)。"""
    if "attachments" not in set(inspector.get_table_names()):
        return
    col = next((c for c in inspector.get_columns("attachments")
                if c["name"] == "voucher_id"), None)
    if col is None or col.get("nullable", True):
        return
    if bind.dialect.name != "postgresql":
        return
    with bind.begin() as conn:
        conn.execute(text("ALTER TABLE attachments ALTER COLUMN voucher_id DROP NOT NULL"))


def _seed_accounts(db) -> None:
    """只初始化当前租户的空科目表，已有账套的科目由显式迁移/设置维护。

    不能将旧种子差集当成升级迁移：用户可能已改名、按准则改号、停用或删除。
    例如6402“其他业务支出”迁移后，按旧code/name补差会把旧科目重新加入。
    """
    from .tenant import get_current_tenant
    from .config import DEFAULT_TENANT_ID
    tenant = get_current_tenant() or DEFAULT_TENANT_ID
    if db.scalar(select(models.Account.id).where(models.Account.tenant_id == tenant).limit(1)) is not None:
        return
    for code, name, category, direction in ACCOUNTS:
        db.add(models.Account(
            tenant_id=tenant, code=code, name=name, category=category,
            direction=direction, is_active=True,
        ))


def _seed_company(db, name: str = "我的小微企业") -> None:
    """按当前租户上下文确保存在一条企业信息(经租户过滤判断)。tenant_id 由 before_flush 回填。"""
    if db.scalar(select(models.CompanyInfo).limit(1)) is None:
        db.add(models.CompanyInfo(name=name))


def _seed_super_admin(db) -> None:
    """首次创建平台超级管理员(全局用户,不隶属任何租户)。幂等。

    当 ADMIN_PASSWORD 为空时,不预置任何管理员——系统进入「首次设置」状态,
    由运维在首登页面自行设置超管账号(SaaS 一键部署默认走此流程)。
    """
    from . import auth_svc
    from .config import settings
    if db.scalar(select(models.User.id).limit(1)) is not None:
        return
    if not (settings.admin_password or "").strip():
        print("[init] 未预置管理员(ADMIN_PASSWORD 为空):请在首登页面设置超级管理员。",
              flush=True)
        return
    admin = models.User(
        username="admin", display_name="超级管理员",
        password_hash=auth_svc.hash_password(settings.admin_password),
        is_super_admin=True, is_active=True)
    db.add(admin)
    print("[init] 已创建超级管理员 admin(初始密码来自 ADMIN_PASSWORD),"
          "请登录后立即修改。", flush=True)
    db.commit()


def _seed_roles(db) -> None:
    """为当前租户上下文创建 3 个系统角色。幂等(按当前租户判空)。

    依赖调用方已通过 set_current_tenant 设置租户:新建角色/权限经 before_flush
    自动回填 tenant_id,存在性检查经 SELECT 过滤仅针对当前租户。供 init_db 与
    tenant_provision 复用,是「按租户初始化角色」的单一实现。
    """
    from . import auth_svc
    if db.scalar(select(models.Role.id).limit(1)) is not None:
        return
    readonly = models.Role(name="只读查看", note="所有模块仅查看", is_system=True)
    for m in auth_svc.MODULES:
        readonly.permissions.append(models.RolePermission(perm=f"{m}:view"))
    db.add(readonly)
    finance = models.Role(name="财务操作", note="凭证/科目/往来/合同/税务/报表/账簿/申请/报销 常规操作", is_system=True)
    for m in ("voucher", "account", "customer", "expense_apply", "expense", "contract", "tax"):
        for a in ("view", "create", "edit", "delete"):
            finance.permissions.append(models.RolePermission(perm=f"{m}:{a}"))
    # 财务操作默认可直录(免审批)合同/税务/凭证
    for m in ("voucher", "contract", "tax"):
        finance.permissions.append(models.RolePermission(perm=f"{m}:direct"))
    for m in ("report", "ledger", "company", "approval"):
        finance.permissions.append(models.RolePermission(perm=f"{m}:view"))
    db.add(finance)
    approver = models.Role(name="审批人", note="审批中心:申请/报销审批", is_system=True)
    for m in ("approval", "expense_apply", "expense"):
        approver.permissions.append(models.RolePermission(perm=f"{m}:view"))
        approver.permissions.append(models.RolePermission(perm=f"{m}:approve"))
    db.add(approver)
    db.commit()


def _seed_subaccounts(db) -> None:
    """预置二级科目(仅当该二级表为空时);按一级科目名称归属并生成编码。"""
    if db.scalar(select(models.SubAccount.id).limit(1)) is not None:
        return
    accounts = db.scalars(select(models.Account)).all()
    definitions = {name: (category, direction) for _, name, category, direction in ACCOUNTS}
    for parent_name, subs in SUB_ACCOUNTS.items():
        category, direction = definitions[parent_name]
        matches = [a for a in accounts if a.name == parent_name and a.category == category]
        if len(matches) != 1 or not matches[0].is_active or matches[0].direction != direction:
            continue
        account = matches[0]
        for idx, (sub_name, note) in enumerate(subs, start=1):
            db.add(models.SubAccount(
                account_id=account.id,
                code=f"{account.code}{idx:02d}",
                name=sub_name, note=note, sort_no=idx, is_active=True,
            ))
    db.flush()
    plan = financial_rules.detail_preview(db)
    if plan["standard"]:
        for row in plan["rows"]:
            if row["status"] == "可补齐":
                subaccounts_svc.get_or_create(db, row["parent_id"], row["name"])
    db.commit()


def _backfill_approval_perms(db) -> None:
    """审批中心从流程设计拆分后,为已有角色补齐 approval:* 权限(依据其 workflow:* 权限)。幂等。

    映射:workflow:view→approval:view,workflow:approve→approval:approve,
    workflow:create/edit→approval:edit,workflow:delete→approval:delete。
    确保旧「审批人/只读」等角色在权限拆分后仍能进入审批中心并审批。
    """
    mapping = {"view": "view", "approve": "approve",
               "create": "edit", "edit": "edit", "delete": "delete"}
    roles = db.scalars(select(models.Role)).all()
    changed = False
    for role in roles:
        perms = {p.perm for p in role.permissions}
        for p in list(perms):
            if not p.startswith("workflow:"):
                continue
            action = p.split(":", 1)[1]
            target = f"approval:{mapping.get(action, action)}"
            if target not in perms:
                role.permissions.append(models.RolePermission(perm=target))
                perms.add(target)
                changed = True
    if changed:
        db.commit()


def _seed_workflow(db) -> None:
    """预置默认「费用申请」「费用报销」审批流程,使其可在审批流程设计页查看/修改。幂等。"""
    changed = False
    if db.scalar(select(models.WorkflowDefinition.id).where(
            models.WorkflowDefinition.biz_type == "expense").limit(1)) is None:
        d = models.WorkflowDefinition(
            name="费用报销审批流程", biz_type="expense",
            note="系统预置,可在审批流程页修改审批人与步骤", is_active=True)
        d.steps.append(models.WorkflowStep(
            step_no=1, name="部门负责人审批", approver_type="department_head"))
        d.steps.append(models.WorkflowStep(
            step_no=2, name="财务/管理层审批", approver_type="any"))
        db.add(d)
        changed = True
    if db.scalar(select(models.WorkflowDefinition.id).where(
            models.WorkflowDefinition.biz_type == "expense_apply").limit(1)) is None:
        d = models.WorkflowDefinition(
            name="费用申请审批流程", biz_type="expense_apply",
            note="系统预置事前审批,可在审批流程页修改审批人与步骤", is_active=True)
        d.steps.append(models.WorkflowStep(
            step_no=1, name="部门负责人审批", approver_type="department_head"))
        d.steps.append(models.WorkflowStep(
            step_no=2, name="分管/管理层审批", approver_type="any"))
        db.add(d)
        changed = True
    if changed:
        db.commit()
    from .workflow_presets import ensure_defaults
    ensure_defaults(db)
    db.commit()


def _backfill_employee_positions(db) -> None:
    """把旧版单部门员工(org_unit_id/role_type/position)迁移为一条任职记录。"""
    employees = db.scalars(select(models.Employee)).all()
    if not employees:
        return
    existing = {pid for (pid,) in db.execute(
        select(models.EmployeePosition.employee_id)).all()}
    changed = False
    for e in employees:
        if e.id in existing:
            continue
        if e.org_unit_id or (e.role_type and e.role_type != "staff") or e.position:
            db.add(models.EmployeePosition(
                employee_id=e.id, org_unit_id=e.org_unit_id,
                role_type=e.role_type or "staff", position=e.position, sort_no=1))
            changed = True
    if changed:
        db.commit()


def _backfill_entry_sub_account_id(db) -> None:
    """为历史凭证分录按(科目, 明细科目名)回填 sub_account_id,缺失的二级自动补建。"""
    entries = db.scalars(
        select(models.VoucherEntry).where(
            models.VoucherEntry.sub_account != "",
            models.VoucherEntry.sub_account_id.is_(None))
    ).all()
    if not entries:
        return
    for e in entries:
        sub = subaccounts_svc.get_or_create(db, e.account_id, e.sub_account)
        if sub:
            e.sub_account_id = sub.id
    db.commit()
