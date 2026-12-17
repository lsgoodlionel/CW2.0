"""只读 / 计算类接口的响应模型。

`schemas.py` 覆盖的是 ORM 增删改查;本文件补齐那些直接返回 dict 的接口
(认证、用户角色、报表、账簿、日志、各类 meta),让 OpenAPI 能完整描述前端契约,
从而由 `scripts/gen-contract.mjs` 自动生成两端共用的 TypeScript 类型。

约定:
  · 形状封闭的响应用 `response_model=`,既进 OpenAPI 也做序列化校验;
  · 形状开放的响应(账簿的行随账簿种类变化)只用 `responses={200: {"model": ...}}`
    做文档标注,不参与序列化,避免动态字段被裁掉。
"""
from pydantic import BaseModel, Field


# ---------- 通用 ----------
class SuccessOut(BaseModel):
    success: bool


class HealthOut(BaseModel):
    status: str


class AboutOut(BaseModel):
    """关于本系统:版本、开发、反馈、手册入口。"""
    name: str
    version: str
    build_commit: str = ""
    released: str
    description: str
    developer: str
    operator: dict[str, str] = Field(default_factory=dict)
    repo_url: str
    feedback_url: str
    contact: str
    manual_url: str
    manual_download: str
    tech_stack: list[str]


# ---------- 导入结果 ----------
class SubAccountImportOut(BaseModel):
    """二级科目 Excel 导入结果。"""
    created: int
    skipped: int
    errors: int
    #: 最多前 50 条提示
    messages: list[str]


class DataImportOut(BaseModel):
    """备份 zip 恢复结果。"""
    success: bool
    accounts: int
    customers: int
    vouchers: int
    attachments: int
    links: int
    reporting_workspaces: int = 0


# ---------- 认证 ----------
class PermissionActionOut(BaseModel):
    action: str
    label: str


class PermissionModuleOut(BaseModel):
    module: str
    label: str
    actions: list[PermissionActionOut]


class AuthUserOut(BaseModel):
    email:str|None=None
    email_verified:bool=False
    id: int
    username: str
    display_name: str
    is_super_admin: bool
    employee_id: int | None
    roles: list[str]
    #: 超管为 ["*"]
    permissions: list[str]
    #: 当前会话所属租户(私有化恒为默认租户)
    tenant_id: int | None = None
    tenant_name: str | None = None
    #: 该会话是否为所属租户的管理员
    is_tenant_admin: bool = False
    #: 是否多租户 SaaS 部署(前端据此显隐平台管理界面;私有化为 false)
    is_saas: bool = False
    billing_only: bool = False


class TenantBriefOut(BaseModel):
    """登录选租户时供选择的租户条目。"""
    id: int
    name: str
    code: str
    is_tenant_admin: bool = False


class TenantOut(BaseModel):
    """平台管理:租户条目(含订阅)。"""
    id: int
    name: str
    code: str
    is_active: bool
    note: str
    created_at: str | None
    member_count: int = 0
    plan: str = "trial"
    status: str = "trial"
    expires_at: str = ""
    max_users: int = 0


class TenantMemberOut(BaseModel):
    """平台管理:租户成员条目。"""
    id: int                              # 成员关系(membership)id
    user_id: int
    username: str
    display_name: str
    is_tenant_admin: bool
    is_active:bool=True
    is_platform_operator:bool=False
    member_active:bool
    global_active:bool
    affected_tenants:list[str]


class PlatformUserOut(BaseModel):
    """平台管理:全局用户条目(跨租户)。"""
    id: int
    username: str
    display_name: str
    is_super_admin: bool
    is_active: bool
    tenants: list[str] = []              # 所属租户名称列表


class LoginOut(BaseModel):
    #: 已解析租户时返回令牌与用户;需选择租户时 token/user 为空、need_tenant=True
    token: str | None = None
    user: AuthUserOut | None = None
    need_tenant: bool = False
    tenants: list[TenantBriefOut] = []


# ---------- 用户 / 角色 / 授权预设 ----------
class UserOut(BaseModel):
    email:str|None=None
    email_verified:bool=False
    profile_locked: bool = False
    id: int
    username: str
    display_name: str
    employee_id: int | None
    is_super_admin: bool
    is_tenant_admin: bool = False        # 当前租户内是否为租户管理员(用户与权限页据此呈现)
    is_active: bool
    role_ids: list[int]
    role_names: list[str]
    created_at: str | None


class RoleOut(BaseModel):
    id: int
    name: str
    note: str
    is_system: bool
    perms: list[str]


class CreatedOut(BaseModel):
    id: int


class AuthPresetOut(BaseModel):
    position: str = ""
    id: int
    org_unit_id: int | None
    org_unit_name: str
    emp_role_type: str
    emp_role_label: str
    role_id: int
    role_name: str
    note: str


class PresetResolveOut(BaseModel):
    role_ids: list[int]


class PresetApplyOut(BaseModel):
    updated: int
    total: int


# ---------- 仪表盘 ----------
class DashboardPeriodOut(BaseModel):
    type: str
    label: str
    start: str
    end: str


class MoneyOut(BaseModel):
    cash: float
    bank: float
    other: float
    total: float


class ExpenseBreakdownOut(BaseModel):
    code: str
    name: str
    amount: float


class TrendPointOut(BaseModel):
    month: str
    revenue: float
    net_profit: float


class OpsSummaryOut(BaseModel):
    workflow_pending: int
    apply_pending: int
    apply_approved: int
    claim_pending: int
    claim_approved: int
    claim_paid: int
    customers: int
    employees: int
    attachments: int
    vouchers_missing_attachments: int = 0
    contracts_active: int = 0
    contracts_total: int = 0
    tax_pending: int = 0
    vouchers_total: int = 0


class FinanceOut(BaseModel):
    """财务状况分析(期末时点 + 本期比率)。"""
    assets: float = 0
    liabilities: float = 0
    equity: float = 0
    debt_ratio: float = 0          # 资产负债率 = 负债/资产
    gross_margin: float = 0        # 毛利率 = (收入-成本)/收入
    net_margin: float = 0          # 净利率 = 净利润/收入


class TaxAuditIssueOut(BaseModel):
    code: str
    level: str
    title: str
    message: str
    amount: float = 0
    related: list[str] = []


class TaxPayableSubaccountOut(BaseModel):
    sub_account: str
    debit: float
    credit: float
    balance: float


class TaxFilingAuditOut(BaseModel):
    income_comparison: dict | None = None
    tax_item: str = ""
    unclassified_credit: float = 0
    other_tax_item_credits: dict[str, float] = {}
    filing_id: int
    tax_type: str
    tax_type_label: str
    period: str
    status: str
    tax_amount: float
    paid_amount: float
    payment_evidence: list[dict] = Field(default_factory=list)
    comparison_status: str = "unavailable"
    group_tax_amount: float = 0
    group_filing_ids: list[int] = []
    comparison_basis: str = ""
    expected_sub_account: str | None = None
    account_balance: float | None = None
    current_balance: float = 0
    issues: list[dict] = []


class TaxAuditOut(BaseModel):
    personal_income: dict = {}
    contract_stamp: dict = {}
    as_of: str
    tax_payable_total: float
    tax_payable_subaccounts: list[TaxPayableSubaccountOut]
    issues: list[TaxAuditIssueOut]
    filings: list[TaxFilingAuditOut] = []


class DashboardOut(BaseModel):
    period: DashboardPeriodOut
    money: MoneyOut
    receivable: float
    payable: float
    tax_payable: float
    revenue: float
    expense: float
    net_profit: float
    voucher_count: int
    expense_breakdown: list[ExpenseBreakdownOut]
    trend: list[TrendPointOut]
    ops: OpsSummaryOut
    finance: FinanceOut = FinanceOut()
    tax_audit: TaxAuditOut | None = None


# ---------- 官方三表 ----------
class ReportPeriodOut(BaseModel):
    label: str
    report_type: str
    start: str
    end: str


class StatementRowOut(BaseModel):
    """利润表 / 现金流量表的行。line 为空表示分组标题行。"""
    label: str
    line: int | None = None
    style: str
    indent: int | None = None
    col1: float | None = None
    col2: float | None = None


class StatementOut(BaseModel):
    rows: list[StatementRowOut]
    col1_label: str
    col2_label: str


class BalanceSheetRowOut(BaseModel):
    label: str
    line: int | None = None
    style: str
    indent: int | None = None
    end: float | None = None
    begin: float | None = None


class BalanceSheetOut(BaseModel):
    assets: list[BalanceSheetRowOut]
    rights: list[BalanceSheetRowOut]
    asset_total: float
    right_total: float
    balanced: bool


class OfficialReportsOut(BaseModel):
    period: ReportPeriodOut
    balance_sheet: BalanceSheetOut
    income: StatementOut
    cashflow: StatementOut


# ---------- 科目汇总表 ----------
class TrialBalanceRowOut(BaseModel):
    code: str
    name: str
    category: str
    direction: str
    debit: float
    credit: float
    balance: float


class TrialBalanceOut(BaseModel):
    rows: list[TrialBalanceRowOut]
    total_debit: float
    total_credit: float
    balanced: bool


# ---------- 会计账簿 ----------
# 账簿行的字段随账簿种类变化(日记账有对方科目、多栏式有明细科目列…),
# 这里只描述前端通用渲染依赖的稳定部分,仅作 OpenAPI 文档,不参与序列化。
class LedgerRowOut(BaseModel):
    voucher_id: int | None = None
    voucher_no: str | None = None
    #: 扁平化后的单元格,顺序与所在分组的 columns 对应
    cells: list[str | float | None]
    #: 合计 / 期初期末等强调行
    is_summary: bool | None = None


class LedgerGroupOut(BaseModel):
    title: str
    code: str
    name: str
    sub: str
    opening: float
    closing: float
    rows: list[LedgerRowOut]
    #: 多栏式明细账每组有各自的列头,缺省时用顶层 columns
    columns: list[str] | None = None


class LedgerOut(BaseModel):
    ledger_type: str
    title: str
    period_label: str
    columns: list[str]
    groups: list[LedgerGroupOut]
    note: str | None = None


# ---------- 操作日志 ----------
class LogItemOut(BaseModel):
    id: int
    created_at: str
    action_type: str
    action_type_label: str
    action: str
    method: str
    path: str
    entity_id: str
    summary: str
    operator: str
    detail: str
    status_code: int
    duration_ms: int
    ip: str


class LogPageOut(BaseModel):
    items: list[LogItemOut]
    total: int
    page: int
    page_size: int
    #: 操作类型枚举:值 → 中文名
    types: dict[str, str]


# ---------- 往来单位业务历史 ----------
class CustomerVoucherItemOut(BaseModel):
    id: int
    voucher_no: str
    voucher_date: str
    note: str
    total_debit: float


class CustomerVouchersOut(BaseModel):
    items: list[CustomerVoucherItemOut]
    total: int
    page: int
    page_size: int
    sum_debit: float


# ---------- 审批流程 ----------
class ActiveWorkflowStepOut(BaseModel):
    step_no: int
    name: str
    approver_type: str


class ActiveWorkflowOut(BaseModel):
    """某业务类型当前启用的流程;exists 为 false 时其余字段为空。"""
    exists: bool
    id: int | None = None
    name: str | None = None
    steps: list[ActiveWorkflowStepOut] | None = None


class MissingStepOut(BaseModel):
    step_no: int
    name: str
    approver_type: str
    approver_type_label: str


class ApproverProblemOut(BaseModel):
    id: int
    name: str
    biz_type: str
    biz_type_label: str
    missing_steps: list[MissingStepOut]


class ApproverCheckOut(BaseModel):
    approver_count: int
    has_approver: bool
    ready: bool
    problems: list[ApproverProblemOut]


# ---------- 各类枚举 meta ----------
class WorkflowMetaOut(BaseModel):
    approver_types: dict[str, str]
    biz_types: dict[str, str]
    status: dict[str, str]


class ExpenseMetaOut(BaseModel):
    categories: list[str]
    status: dict[str, str]


class ExpenseApplyMetaOut(BaseModel):
    categories: list[str]
    status: dict[str, str]
    apply_types: dict[str, str]


class PersonnelMetaOut(BaseModel):
    role_types: dict[str, str]
    party_types: dict[str, str]


class LedgerTypesOut(BaseModel):
    """账簿种类:值 → 中文名。接口直接返回该映射本身。"""
    general: str
    detail_three: str
    detail_multi: str
    qty_amount: str
    cash_journal: str
    bank_journal: str
