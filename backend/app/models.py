"""SQLAlchemy ORM 模型。"""
from datetime import datetime, date
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import (
    String, Integer, Numeric, Date, DateTime, ForeignKey, Boolean, Text, LargeBinary, JSON, func,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base
from .tenant import TenantMixin

# 金额统一精度:18 位整数 + 2 位小数
MONEY = Numeric(18, 2)


class Tenant(Base):
    """租户(SaaS 多租户)。私有化模式下仅有默认租户 id=1。"""
    __tablename__ = "tenants"
    lifecycle_ref: Mapped[str | None] = mapped_column(String(32), default=lambda: uuid4().hex)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))                    # 租户/企业名称
    code: Mapped[str] = mapped_column(String(40), default="", index=True)  # 租户编码(可选)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # 订阅/计费:plan 套餐,status 状态(trial/active/expired/suspended),
    # expires_at 到期日(ISO 字符串,""=不限),max_users 用户数上限(0=不限)
    plan: Mapped[str] = mapped_column(String(20), default="trial", server_default="trial")
    status: Mapped[str] = mapped_column(String(20), default="trial", server_default="trial")
    expires_at: Mapped[str] = mapped_column(String(20), default="", server_default="")
    max_users: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    plan_limits: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    owner_email: Mapped[str | None] = mapped_column(String(254),nullable=True)
    notification_email: Mapped[str | None] = mapped_column(String(254),nullable=True)
    notification_email_verified_at: Mapped[datetime | None] = mapped_column(DateTime,nullable=True)
    notification_confirmed_by_user_id: Mapped[int | None] = mapped_column(Integer,nullable=True)


class PlatformPlan(Base):
    """全局套餐目录；租户保存配额快照，目录编辑不追溯改变既有订阅。"""
    __tablename__ = "platform_plans"
    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    max_users: Mapped[int] = mapped_column(Integer, default=0)
    price: Mapped[Decimal] = mapped_column(MONEY, default=0)
    billing_cycle: Mapped[str] = mapped_column(String(20), default="manual")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    note: Mapped[str] = mapped_column(Text, default="")
    plan_limits: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), nullable=True)


class TenantMembership(Base):
    """用户↔租户成员关系(登录选租户);is_tenant_admin 标识该租户管理员。"""
    __tablename__ = "tenant_memberships"
    __table_args__ = (UniqueConstraint("user_id", "tenant_id", name="uq_membership_user_tenant"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[int] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    is_tenant_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default='true')
    display_name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    employee_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CompanyInfo(Base, TenantMixin):
    """企业基本信息(单例,id 恒为 1)。"""
    __tablename__ = "company_info"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    # 常规工商/税务信息
    tax_number: Mapped[str] = mapped_column(String(40), default="")     # 纳税人识别号
    reg_address: Mapped[str] = mapped_column(String(200), default="")   # 注册地址
    phone: Mapped[str] = mapped_column(String(50), default="")          # 电话
    bank_name: Mapped[str] = mapped_column(String(120), default="")     # 开户银行
    bank_account: Mapped[str] = mapped_column(String(60), default="")   # 银行账号
    establish_date: Mapped[str] = mapped_column(String(20), default="") # 成立日期
    industry: Mapped[str] = mapped_column(String(60), default="")       # 所属行业
    currency: Mapped[str] = mapped_column(String(20), default="人民币")  # 记账本位币
    accounting_standard: Mapped[str] = mapped_column(
        String(40), default="小企业会计准则")                            # 执行会计准则
    start_period: Mapped[str] = mapped_column(String(20), default="")   # 启用期间
    # 人员
    legal_person: Mapped[str] = mapped_column(String(100), default="")
    accountant: Mapped[str] = mapped_column(String(100), default="")
    accountant_employee_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id', ondelete='SET NULL'), nullable=True)
    auditor_employee_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id', ondelete='SET NULL'), nullable=True)
    bookkeeper_employee_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id', ondelete='SET NULL'), nullable=True)
    recorder_employee_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id', ondelete='SET NULL'), nullable=True)
    intake_claimant_employee_id: Mapped[int | None] = mapped_column(ForeignKey('employees.id', ondelete='SET NULL'), nullable=True)
    intake_employee_advance: Mapped[bool] = mapped_column(Boolean, default=False)
    auditor: Mapped[str] = mapped_column(String(100), default="")
    bookkeeper: Mapped[str] = mapped_column(String(100), default="")
    recorder: Mapped[str] = mapped_column(String(100), default="")
    # 增值税纳税人身份:general 一般纳税人 / small 小规模纳税人
    taxpayer_kind: Mapped[str] = mapped_column(String(20), default="general")
    # 是否小型微利企业(手动值;自动判断开启时以判断结果为准)
    is_small_micro: Mapped[bool] = mapped_column(Boolean, default=False)
    # 小型微利自动判断:True 报表生成时按标准自动判断,False 用手动值
    small_micro_auto: Mapped[bool] = mapped_column(Boolean, default=True)
    # 是否从事国家限制或禁止行业(影响小型微利判断)
    restricted_industry: Mapped[bool] = mapped_column(Boolean, default=False)
    # 大额凭证审批阈值(0=不启用凭证审批;>0 且金额≥该值、无直录权限时需审批)
    large_voucher_threshold: Mapped[Decimal] = mapped_column(MONEY, default=0)


class CompanySeal(Base, TenantMixin):
    """租户专属电子印章；仅存处理后的透明 PNG，不把印章素材放进代码仓库。"""
    __tablename__ = "company_seals"
    __table_args__ = (UniqueConstraint("tenant_id", "kind", name="uq_company_seal_tenant_kind"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)  # finance / company
    image_data: Mapped[bytes] = mapped_column(LargeBinary)
    sha256: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class Account(Base, TenantMixin):
    """会计科目。"""
    __tablename__ = "accounts"

    # 科目编码按租户唯一(多租户下不同租户可各自使用同一编码)
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_account_tenant_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(20), index=True)
    name: Mapped[str] = mapped_column(String(100), index=True)
    # asset 资产 / liability 负债 / equity 权益 / cost 成本 / profit 损益
    category: Mapped[str] = mapped_column(String(20), index=True)
    # debit 借 / credit 贷:科目的余额方向
    direction: Mapped[str] = mapped_column(String(10))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    sub_accounts: Mapped[list["SubAccount"]] = relationship(
        back_populates="account", cascade="all, delete-orphan",
        order_by="SubAccount.code",
    )


class SubAccount(Base, TenantMixin):
    """二级明细科目(隶属于一级会计科目)。编码 = 一级编码(4位) + 顺序(2位)。"""
    __tablename__ = "sub_accounts"
    # 二级科目编码按租户唯一
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_subaccount_tenant_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    code: Mapped[str] = mapped_column(String(20), index=True)
    name: Mapped[str] = mapped_column(String(100), index=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_no: Mapped[int] = mapped_column(Integer, default=0)

    account: Mapped["Account"] = relationship(back_populates="sub_accounts")


class Customer(Base, TenantMixin):
    """往来单位:企业客户/个人客户/供应商/往来单位(银行、平台、租赁对象等)。"""
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # enterprise 企业客户 / individual 个人客户 / supplier 供应商 / partner 往来单位
    party_type: Mapped[str] = mapped_column(String(20), default="enterprise", index=True)
    name: Mapped[str] = mapped_column(String(200), index=True)          # 名称
    short_name: Mapped[str] = mapped_column(String(60), default="")     # 简称
    tax_number: Mapped[str] = mapped_column(String(40), default="", index=True)  # 税号
    address: Mapped[str] = mapped_column(String(200), default="")       # 开票地址
    phone: Mapped[str] = mapped_column(String(50), default="")          # 开票电话
    bank_name: Mapped[str] = mapped_column(String(120), default="")     # 开户行
    bank_account: Mapped[str] = mapped_column(String(60), default="")   # 银行账号
    contact_person: Mapped[str] = mapped_column(String(50), default="") # 联系人
    contact_phone: Mapped[str] = mapped_column(String(50), default="")  # 联系电话
    email: Mapped[str] = mapped_column(String(120), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Voucher(Base, TenantMixin):
    """记账凭证。"""
    __tablename__ = "vouchers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    voucher_no: Mapped[str] = mapped_column(String(40), index=True)
    voucher_date: Mapped[date] = mapped_column(Date, index=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    total_debit: Mapped[Decimal] = mapped_column(MONEY, default=0)
    total_credit: Mapped[Decimal] = mapped_column(MONEY, default=0)
    status: Mapped[str] = mapped_column(String(20), default="posted")  # draft / posted(审批中为 draft 不入账)
    required_attachment_kinds: Mapped[str] = mapped_column(String(200), default="", server_default="")
    workflow_instance_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_instances.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    customer: Mapped["Customer | None"] = relationship()
    entries: Mapped[list["VoucherEntry"]] = relationship(
        back_populates="voucher", cascade="all, delete-orphan",
        order_by="VoucherEntry.line_no",
    )
    attachments: Mapped[list["Attachment"]] = relationship(
        back_populates="voucher", cascade="all, delete-orphan",
    )


class VoucherEntry(Base, TenantMixin):
    """凭证分录(明细行)。一行只填借方或贷方。"""
    __tablename__ = "voucher_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    voucher_id: Mapped[int] = mapped_column(
        ForeignKey("vouchers.id", ondelete="CASCADE"), index=True
    )
    line_no: Mapped[int] = mapped_column(Integer, default=1)
    summary: Mapped[str] = mapped_column(String(200), default="")  # 摘要
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    sub_account: Mapped[str] = mapped_column(String(100), default="")  # 明细科目名称(与二级科目同步)
    sub_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("sub_accounts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    debit: Mapped[Decimal] = mapped_column(MONEY, default=0)
    credit: Mapped[Decimal] = mapped_column(MONEY, default=0)

    voucher: Mapped["Voucher"] = relationship(back_populates="entries")
    account: Mapped["Account"] = relationship()


class Attachment(Base, TenantMixin):
    """附件:发票/回单/合同等原始单据。可归属凭证/费用申请/费用报销(多归属)。"""
    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 归属凭证(可空:费用申请阶段尚无凭证;生成凭证时回填以实现附件同步)
    voucher_id: Mapped[int | None] = mapped_column(
        ForeignKey("vouchers.id", ondelete="CASCADE"), nullable=True, index=True
    )
    expense_application_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_applications.id", ondelete="CASCADE"), nullable=True, index=True
    )
    expense_claim_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_claims.id", ondelete="CASCADE"), nullable=True, index=True
    )
    contract_id: Mapped[int | None] = mapped_column(
        ForeignKey("contracts.id", ondelete="CASCADE"), nullable=True, index=True
    )
    tax_filing_id: Mapped[int | None] = mapped_column(
        ForeignKey("tax_filings.id", ondelete="CASCADE"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(20), default="other")  # invoice/receipt/contract/tax_payment/other
    original_name: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(Text)
    mime_type: Mapped[str] = mapped_column(String(120), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    voucher: Mapped["Voucher | None"] = relationship(back_populates="attachments")


class VoucherLink(Base, TenantMixin):
    """凭证关联:预收款/挂账/核销/应收款等人工关联,用于展示相关凭证。"""
    __tablename__ = "voucher_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("vouchers.id", ondelete="CASCADE"), index=True
    )
    target_id: Mapped[int] = mapped_column(
        ForeignKey("vouchers.id", ondelete="CASCADE"), index=True
    )
    # advance(预收款) / on_account(挂账) / write_off(核销) / receivable(应收款) / other
    relation_type: Mapped[str] = mapped_column(String(20), default="other")
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class OperationLog(Base, TenantMixin):
    """操作日志:记录全系统数据变更与导入导出/下载行为。"""
    __tablename__ = "operation_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), index=True
    )
    # voucher/account/attachment/company/report/ledger/data/other
    action_type: Mapped[str] = mapped_column(String(20), index=True)
    action: Mapped[str] = mapped_column(String(100))       # 中文行为描述
    method: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(300))
    entity_id: Mapped[str] = mapped_column(String(40), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    status_code: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    ip: Mapped[str] = mapped_column(String(50), default="")
    operator: Mapped[str] = mapped_column(String(50), default="")  # 操作人(登录用户名)
    detail: Mapped[str] = mapped_column(Text, default="")   # 变更详情(提交内容/差异 JSON)


class OrgUnit(Base, TenantMixin):
    """组织架构单元(可自引用形成多级组织树)。"""
    __tablename__ = "org_units"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("org_units.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(100), index=True)
    sort_no: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(String(200), default="")


class Employee(Base, TenantMixin):
    """员工档案(个人信息);部门与角色见 employee_positions(支持一人多岗兼职)。"""
    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_no: Mapped[str] = mapped_column(String(40), default="", index=True)  # 工号
    name: Mapped[str] = mapped_column(String(60), index=True)
    # 以下三列为历史遗留(旧版单部门),已迁移至 employee_positions,保留以兼容
    org_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("org_units.id", ondelete="SET NULL"), nullable=True, index=True
    )
    role_type: Mapped[str] = mapped_column(String(20), default="staff")
    position: Mapped[str] = mapped_column(String(60), default="")
    gender: Mapped[str] = mapped_column(String(10), default="")     # 性别
    phone: Mapped[str] = mapped_column(String(30), default="")
    id_number: Mapped[str] = mapped_column(String(40), default="")  # 身份证号
    email: Mapped[str] = mapped_column(String(120), default="")
    hire_date: Mapped[str] = mapped_column(String(20), default="")  # 入职日期
    leave_date: Mapped[str] = mapped_column(String(20), default="")  # 离职日期(用于历史季度人数精确计算)
    equity_ratio: Mapped[Decimal] = mapped_column(Numeric(7, 4), default=0)  # 持股比例%
    status: Mapped[str] = mapped_column(String(20), default="active")  # active 在职 / left 离职
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    positions: Mapped[list["EmployeePosition"]] = relationship(
        back_populates="employee", cascade="all, delete-orphan",
        order_by="EmployeePosition.sort_no",
    )


class User(Base):
    """系统用户(登录账号)。可关联员工;超管拥有全部权限。"""
    __tablename__ = "users"
    lifecycle_ref: Mapped[str | None] = mapped_column(String(32), default=lambda: uuid4().hex)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(254),nullable=True,unique=True,index=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime,nullable=True)
    auth_version: Mapped[int] = mapped_column(Integer,default=0,server_default='0')
    display_name: Mapped[str] = mapped_column(String(60), default="")
    employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True
    )
    is_super_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    roles: Mapped[list["Role"]] = relationship(secondary="user_roles", lazy="selectin")


class Role(Base, TenantMixin):
    """角色(权限集合),可授予多个用户。"""
    __tablename__ = "roles"
    # 角色名按租户唯一(各租户可有同名角色)
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_role_tenant_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(50), index=True)
    note: Mapped[str] = mapped_column(String(200), default="")
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)

    permissions: Mapped[list["RolePermission"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin",
    )


class RolePermission(Base, TenantMixin):
    """角色权限点:perm 形如 'voucher:create'。"""
    __tablename__ = "role_permissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    role_id: Mapped[int] = mapped_column(
        ForeignKey("roles.id", ondelete="CASCADE"), index=True
    )
    perm: Mapped[str] = mapped_column(String(50))


class AuthPreset(Base, TenantMixin):
    """授权预设:某部门 + 某员工角色 → 授予某系统角色。用于按部门/职位预设权限。"""
    __tablename__ = "auth_presets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("org_units.id", ondelete="CASCADE"), nullable=True, index=True
    )  # 空 = 任意部门
    position: Mapped[str] = mapped_column(String(60), default="", server_default="")
    starter_key: Mapped[str] = mapped_column(String(50), default="", server_default="")
    emp_role_type: Mapped[str] = mapped_column(String(20), default="")  # 空 = 任意职位角色
    role_id: Mapped[int] = mapped_column(
        ForeignKey("roles.id", ondelete="CASCADE"), index=True
    )
    note: Mapped[str] = mapped_column(String(200), default="")


class UserRole(Base, TenantMixin):
    __tablename__ = "user_roles"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[int] = mapped_column(
        ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
    )


class ExpenseApplication(Base, TenantMixin):
    """费用申请单(事前审批)。审批通过后可据此发起费用报销(事后管理)。"""
    __tablename__ = "expense_applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    apply_no: Mapped[str] = mapped_column(String(40), index=True)
    applicant_employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True
    )
    org_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("org_units.id", ondelete="SET NULL"), nullable=True
    )
    # general 一般申请 / contract 合同 / routine 常规费用
    apply_type: Mapped[str] = mapped_column(String(20), default="general", index=True)
    reason: Mapped[str] = mapped_column(String(200), default="")   # 申请事由
    estimated_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)  # 预计金额
    # draft 草稿 / pending 审批中 / approved 已通过 / rejected 已驳回 / closed 已报销关联
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    workflow_instance_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_instances.id", ondelete="SET NULL"), nullable=True
    )
    contract_id: Mapped[int | None] = mapped_column(
        ForeignKey("contracts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    items: Mapped[list["ExpenseApplicationItem"]] = relationship(
        back_populates="application", cascade="all, delete-orphan",
        order_by="ExpenseApplicationItem.id",
    )
    attachments: Mapped[list["Attachment"]] = relationship(
        foreign_keys="Attachment.expense_application_id", cascade="all, delete-orphan",
    )


class ExpenseApplicationItem(Base, TenantMixin):
    """费用申请明细行(预算/预计费用),字段与报销明细一致以便带出。"""
    __tablename__ = "expense_application_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    application_id: Mapped[int] = mapped_column(
        ForeignKey("expense_applications.id", ondelete="CASCADE"), index=True
    )
    category: Mapped[str] = mapped_column(String(60), default="")
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id"), nullable=True
    )
    sub_account: Mapped[str] = mapped_column(String(100), default="")
    amount: Mapped[Decimal] = mapped_column(MONEY, default=0)
    note: Mapped[str] = mapped_column(String(200), default="")

    application: Mapped["ExpenseApplication"] = relationship(back_populates="items")


class ExpenseClaim(Base, TenantMixin):
    """费用报销申请单(复用审批流程,通过后可生成记账凭证)。"""
    __tablename__ = "expense_claims"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_no: Mapped[str] = mapped_column(String(40), index=True)
    applicant_employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True
    )
    org_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("org_units.id", ondelete="SET NULL"), nullable=True
    )
    # 关联的事前费用申请(可空)
    application_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_applications.id", ondelete="SET NULL"), nullable=True, index=True
    )
    reason: Mapped[str] = mapped_column(String(200), default="")   # 报销事由
    total_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)
    # draft 草稿 / pending 审批中 / approved 已通过 / rejected 已驳回
    # voucher_draft 凭证待复核/过账 / paid 凭证已过账 / voucher_missing 关联凭证缺失
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    workflow_instance_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_instances.id", ondelete="SET NULL"), nullable=True
    )
    voucher_id: Mapped[int | None] = mapped_column(
        ForeignKey("vouchers.id", ondelete="SET NULL"), nullable=True
    )
    contract_id: Mapped[int | None] = mapped_column(
        ForeignKey("contracts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    items: Mapped[list["ExpenseItem"]] = relationship(
        back_populates="claim", cascade="all, delete-orphan", order_by="ExpenseItem.id",
    )
    attachments: Mapped[list["Attachment"]] = relationship(
        foreign_keys="Attachment.expense_claim_id", cascade="all, delete-orphan",
    )
    application: Mapped["ExpenseApplication | None"] = relationship()


class ExpenseItem(Base, TenantMixin):
    """报销明细行。account_id/sub_account 用于生成凭证的费用科目。"""
    __tablename__ = "expense_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    claim_id: Mapped[int] = mapped_column(
        ForeignKey("expense_claims.id", ondelete="CASCADE"), index=True
    )
    category: Mapped[str] = mapped_column(String(60), default="")   # 费用类别
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id"), nullable=True
    )
    sub_account: Mapped[str] = mapped_column(String(100), default="")  # 明细科目
    amount: Mapped[Decimal] = mapped_column(MONEY, default=0)
    note: Mapped[str] = mapped_column(String(200), default="")

    claim: Mapped["ExpenseClaim"] = relationship(back_populates="items")


class WorkflowDefinition(Base, TenantMixin):
    """审批流程定义(可复用于报销等业务单据)。"""
    __tablename__ = "workflow_definitions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), index=True)
    biz_type: Mapped[str] = mapped_column(String(30), default="general", index=True)  # expense/general...
    note: Mapped[str] = mapped_column(String(200), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    steps: Mapped[list["WorkflowStep"]] = relationship(
        back_populates="definition", cascade="all, delete-orphan",
        order_by="WorkflowStep.step_no",
    )


class WorkflowStep(Base, TenantMixin):
    """流程步骤:第 N 步由谁审批。"""
    __tablename__ = "workflow_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    definition_id: Mapped[int] = mapped_column(
        ForeignKey("workflow_definitions.id", ondelete="CASCADE"), index=True
    )
    step_no: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(60), default="")
    # employee 指定员工 / role 按角色 / department_head 部门负责人 / any 任意管理层
    approver_type: Mapped[str] = mapped_column(String(20), default="employee")
    approver_employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True
    )
    approver_role: Mapped[str] = mapped_column(String(20), default="")  # role 时用

    definition: Mapped["WorkflowDefinition"] = relationship(back_populates="steps")


class WorkflowInstance(Base, TenantMixin):
    """流程实例:一张业务单据走一次审批。"""
    __tablename__ = "workflow_instances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    definition_id: Mapped[int] = mapped_column(ForeignKey("workflow_definitions.id"))
    biz_type: Mapped[str] = mapped_column(String(30), default="general", index=True)
    biz_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    applicant_employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)  # pending/approved/rejected/cancelled
    current_step_no: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    counterparty_change: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    tasks: Mapped[list["WorkflowTask"]] = relationship(
        back_populates="instance", cascade="all, delete-orphan",
        order_by="WorkflowTask.id",
    )


class WorkflowTask(Base, TenantMixin):
    """审批任务/轨迹:某实例某步骤指派给某审批人的处理记录。"""
    __tablename__ = "workflow_tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instance_id: Mapped[int] = mapped_column(
        ForeignKey("workflow_instances.id", ondelete="CASCADE"), index=True
    )
    step_no: Mapped[int] = mapped_column(Integer, default=1)
    step_name: Mapped[str] = mapped_column(String(60), default="")
    approver_employee_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True
    )
    result: Mapped[str] = mapped_column(String(20), default="pending")  # pending/approved/rejected
    comment: Mapped[str] = mapped_column(String(300), default="")
    acted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    instance: Mapped["WorkflowInstance"] = relationship(back_populates="tasks")


class EmployeePosition(Base, TenantMixin):
    """员工任职:一名员工在某部门担任某角色/职位(支持跨多部门兼职)。"""
    __tablename__ = "employee_positions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"), index=True
    )
    org_unit_id: Mapped[int | None] = mapped_column(
        ForeignKey("org_units.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # shareholder 股东 / management 管理层 / staff 普通员工 / other 其他
    role_type: Mapped[str] = mapped_column(String(20), default="staff", index=True)
    position: Mapped[str] = mapped_column(String(60), default="")   # 职位
    sort_no: Mapped[int] = mapped_column(Integer, default=0)

    employee: Mapped["Employee"] = relationship(back_populates="positions")
    org_unit: Mapped["OrgUnit | None"] = relationship()


class Contract(Base, TenantMixin):
    """合同:录入合同信息,可关联往来单位与多张记账凭证。"""
    __tablename__ = "contracts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    contract_no: Mapped[str] = mapped_column(String(60), index=True)   # 合同编号
    name: Mapped[str] = mapped_column(String(200))                     # 合同名称
    # sales 销售 / purchase 采购 / service 服务 / lease 租赁 / labor 劳务 / loan 借款 / other 其他
    category: Mapped[str] = mapped_column(String(20), default="other", index=True)
    # 收支方向:income 收入类(我方提供/收款)/ expense 支出类(我方接受/付款)
    direction: Mapped[str] = mapped_column(String(10), default="income", index=True)
    workflow_instance_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_instances.id", ondelete="SET NULL"), nullable=True
    )
    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    party_name: Mapped[str] = mapped_column(String(200), default="")   # 对方单位(未选往来单位时手填)
    amount: Mapped[Decimal] = mapped_column(MONEY, default=0)          # 合同金额(含税)
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=0)   # 税率(百分数,如 13 表示 13%)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)      # 税金(价税分离,按税率自动计算)
    sign_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # active 履行中 / completed 已完成 / terminated 已终止 / draft 草稿
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    our_signatory: Mapped[str] = mapped_column(String(60), default="")     # 我方签署人
    counterparty_contact: Mapped[str] = mapped_column(String(120), default="")  # 对方联系人/电话
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    customer: Mapped["Customer | None"] = relationship()
    attachments: Mapped[list["Attachment"]] = relationship(
        foreign_keys="Attachment.contract_id", cascade="all, delete-orphan",
    )
    voucher_links: Mapped[list["ContractVoucherLink"]] = relationship(
        back_populates="contract", cascade="all, delete-orphan",
    )


class ContractVoucherLink(Base, TenantMixin):
    """合同↔凭证 关联(一份合同可对应多张凭证,如分期收付款)。"""
    __tablename__ = "contract_voucher_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    contract_id: Mapped[int] = mapped_column(
        ForeignKey("contracts.id", ondelete="CASCADE"), index=True
    )
    voucher_id: Mapped[int] = mapped_column(
        ForeignKey("vouchers.id", ondelete="CASCADE"), index=True
    )
    note: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    contract: Mapped["Contract"] = relationship(back_populates="voucher_links")
    voucher: Mapped["Voucher"] = relationship()


class ArchiveExportRecord(Base, TenantMixin):
    """不可变的账簿归档导出记录，可凭档案编号检索和重新下载。"""
    __tablename__ = "archive_export_records"
    __table_args__ = (UniqueConstraint("tenant_id", "archive_no", name="uq_archive_tenant_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    archive_no: Mapped[str] = mapped_column(String(60), index=True, default="")
    fonds_no: Mapped[str] = mapped_column(String(60))
    catalog_no: Mapped[str] = mapped_column(String(60))
    case_no: Mapped[str] = mapped_column(String(60))
    period: Mapped[str] = mapped_column(String(100))
    mode: Mapped[str] = mapped_column(String(20))
    ledger_type: Mapped[str] = mapped_column(String(40))
    voucher_count: Mapped[int] = mapped_column(Integer, default=0)
    attachment_count: Mapped[int] = mapped_column(Integer, default=0)
    manifest_json: Mapped[str] = mapped_column(Text, default="[]")
    stored_path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TaxFiling(Base, TenantMixin):
    """税务申报记录:记录各税种(国税/自然人)申报结果与缴纳情况。"""
    __tablename__ = "tax_filings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # stamp 印花税 / vat 增值税 / vat_surtax 增值税及附加 / cit 企业所得税 / iit 个人所得税 / other 其他
    tax_type: Mapped[str] = mapped_column(String(20), index=True)
    # enterprise 国税(企业) / individual 自然人
    tax_item: Mapped[str] = mapped_column(String(40), default="", server_default="")
    taxpayer_type: Mapped[str] = mapped_column(String(20), default="enterprise", index=True)
    period: Mapped[str] = mapped_column(String(20), index=True)        # 所属期,如 2026Q2 / 2026-06 / 2026
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    tax_basis: Mapped[Decimal] = mapped_column(MONEY, default=0)       # 计税依据
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)      # 应纳税额
    paid_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)     # 已缴税额
    filed_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # 申报日期
    # pending 待申报 / filed 已申报 / paid 已缴纳
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    workflow_instance_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_instances.id", ondelete="SET NULL"), nullable=True
    )
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    attachments: Mapped[list["Attachment"]] = relationship(
        foreign_keys="Attachment.tax_filing_id", cascade="all, delete-orphan",
    )


class TaxAdjustment(Base, TenantMixin):
    """企业所得税年度纳税调整明细(A105000)按年录入:各行次的账载/税收/调增/调减金额。"""
    __tablename__ = "tax_adjustments"
    __table_args__ = (UniqueConstraint("tenant_id", "year", "line_no", name="uq_tax_adj_year_line"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    year: Mapped[int] = mapped_column(Integer, index=True)             # 所属年度
    line_no: Mapped[str] = mapped_column(String(10), index=True)       # A105000 行次,如 2 / 15 / 39.1
    book_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)     # 账载金额
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)      # 税收金额
    add_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)      # 调增金额
    reduce_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)   # 调减金额
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TaxLossCarryover(Base, TenantMixin):
    """企业所得税弥补亏损明细(A106000)按年录入:各年度亏损额、待弥补额、本年弥补额。"""
    __tablename__ = "tax_loss_carryovers"
    __table_args__ = (UniqueConstraint("tenant_id", "report_year", "line_no", name="uq_tax_loss_year_line"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_year: Mapped[int] = mapped_column(Integer, index=True)      # 申报年度
    line_no: Mapped[str] = mapped_column(String(10), index=True)       # A106000 行次 1..11
    loss_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)     # 当年亏损额
    pending_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)  # 当年待弥补的亏损额
    offset_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)   # 用本年度所得额弥补的以前年度亏损额
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TaxAssetDepreciation(Base, TenantMixin):
    """企业所得税资产折旧摊销及纳税调整(A105080)按年录入:各资产类别的账载/税收折旧。"""
    __tablename__ = "tax_asset_depreciations"
    __table_args__ = (UniqueConstraint("tenant_id", "report_year", "line_no", name="uq_tax_dep_year_line"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_year: Mapped[int] = mapped_column(Integer, index=True)      # 申报年度
    line_no: Mapped[str] = mapped_column(String(10), index=True)       # A105080 行次
    orig_value: Mapped[Decimal] = mapped_column(MONEY, default=0)      # 资产原值
    book_dep: Mapped[Decimal] = mapped_column(MONEY, default=0)        # 账载本年折旧、摊销额
    tax_basis: Mapped[Decimal] = mapped_column(MONEY, default=0)       # 资产计税基础
    tax_dep: Mapped[Decimal] = mapped_column(MONEY, default=0)         # 税收折旧、摊销额
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TaxRdDeduction(Base, TenantMixin):
    """研发费用加计扣除优惠(A107012)按年录入:各研发费用归集行的金额(行50存加计比例)。"""
    __tablename__ = "tax_rd_deductions"
    __table_args__ = (UniqueConstraint("tenant_id", "report_year", "line_no", name="uq_tax_rd_year_line"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_year: Mapped[int] = mapped_column(Integer, index=True)      # 申报年度
    line_no: Mapped[str] = mapped_column(String(10), index=True)       # A107012 行次
    amount: Mapped[Decimal] = mapped_column(MONEY, default=0)          # 金额(行50为加计比例,如1.00=100%)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TaxAccelDepr(Base, TenantMixin):
    """季报资产加速折旧摊销(扣除)优惠(A201020)按年录入:本年累计口径。"""
    __tablename__ = "tax_accel_deprs"
    __table_args__ = (UniqueConstraint("tenant_id", "year", "line_no", name="uq_tax_accel_year_line"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    year: Mapped[int] = mapped_column(Integer, index=True)             # 所属年度(本年累计)
    line_no: Mapped[str] = mapped_column(String(10), index=True)       # A201020 行次,如 1.1 / 2.1
    orig_value: Mapped[Decimal] = mapped_column(MONEY, default=0)      # 本年享受优惠的资产原值
    book_dep: Mapped[Decimal] = mapped_column(MONEY, default=0)        # 账载折旧摊销金额
    tax_normal: Mapped[Decimal] = mapped_column(MONEY, default=0)      # 按税收一般规定计算的折旧摊销
    accel_dep: Mapped[Decimal] = mapped_column(MONEY, default=0)       # 享受加速政策计算的折旧摊销
    reduce_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)   # 纳税调减金额
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TaxPreference(Base, TenantMixin):
    """企业所得税税收优惠事项(免税/减计/所得减免/减免所得税)按年+事项代码录入金额。"""
    __tablename__ = "tax_preferences"
    __table_args__ = (UniqueConstraint("tenant_id", "report_year", "code", name="uq_tax_pref_year_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_year: Mapped[int] = mapped_column(Integer, index=True)      # 所属年度(本年累计)
    code: Mapped[str] = mapped_column(String(20), index=True)          # 优惠事项代码(国税码表)
    amount: Mapped[Decimal] = mapped_column(MONEY, default=0)          # 优惠金额
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TaxSalaryAdjust(Base, TenantMixin):
    """职工薪酬支出及纳税调整(A105050)按年录入。纳税调整=账载金额−税收金额。"""
    __tablename__ = "tax_salary_adjusts"
    __table_args__ = (UniqueConstraint("tenant_id", "report_year", "line_no", name="uq_tax_salary_year_line"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_year: Mapped[int] = mapped_column(Integer, index=True)
    line_no: Mapped[str] = mapped_column(String(10), index=True)       # A105050 行次
    book_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)     # 账载金额
    actual_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)   # 实际发生额
    prev_carry: Mapped[Decimal] = mapped_column(MONEY, default=0)      # 以前年度累计结转扣除额
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)      # 税收金额(准予税前扣除)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class TaxAdMedia(Base, TenantMixin):
    """广告费和业务宣传费跨年度纳税调整(A105060)按年+行次录入金额(行2为扣除率)。"""
    __tablename__ = "tax_ad_medias"
    __table_args__ = (UniqueConstraint("tenant_id", "report_year", "line_no", name="uq_tax_ad_year_line"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_year: Mapped[int] = mapped_column(Integer, index=True)
    line_no: Mapped[str] = mapped_column(String(10), index=True)       # A105060 行次
    amount: Mapped[Decimal] = mapped_column(MONEY, default=0)          # 金额(行2为扣除率,如0.15)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
