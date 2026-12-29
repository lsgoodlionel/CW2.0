"""Pydantic 模式:请求/响应数据校验。"""
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


# ---------- 通用响应信封 ----------
class Envelope(BaseModel):
    success: bool = True
    data: object | None = None
    error: str | None = None


# ---------- 企业信息 ----------
class CompanyFields(BaseModel):
    name: str = ""
    tax_number: str = ""
    reg_address: str = ""
    phone: str = ""
    bank_name: str = ""
    bank_account: str = ""
    establish_date: str = ""
    industry: str = ""
    currency: str = "人民币"
    accounting_standard: str = "小企业会计准则"
    start_period: str = ""
    legal_person: str = ""
    accountant: str = ""
    accountant_employee_id: int | None = Field(default=None,gt=0,strict=True)
    auditor_employee_id: int | None = Field(default=None,gt=0,strict=True)
    bookkeeper_employee_id: int | None = Field(default=None,gt=0,strict=True)
    recorder_employee_id: int | None = Field(default=None,gt=0,strict=True)
    intake_claimant_employee_id: int | None = Field(default=None,gt=0,strict=True)
    intake_employee_advance: bool = Field(default=False,strict=True)
    auditor: str = ""
    bookkeeper: str = ""
    recorder: str = ""
    taxpayer_kind: str = "general"     # general 一般纳税人 / small 小规模纳税人
    is_small_micro: bool = False       # 是否小型微利企业(手动值)
    small_micro_auto: bool = True      # 小型微利自动判断开关
    restricted_industry: bool = False  # 是否从事国家限制或禁止行业
    large_voucher_threshold: Decimal = Decimal("0")   # 大额凭证审批阈值(0=不启用)


class CompanyOut(CompanyFields):
    model_config = ConfigDict(from_attributes=True)
    id: int


class CompanyUpdate(CompanyFields):
    @field_validator("accounting_standard")
    @classmethod
    def supported_accounting_standard(cls, value: str) -> str:
        if value not in {"小企业会计准则", "企业会计准则"}:
            raise ValueError("执行会计准则须选择小企业会计准则或企业会计准则")
        return value


# ---------- 二级科目 ----------
class SubAccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_id: int
    code: str
    name: str
    note: str
    is_active: bool
    sort_no: int


class SubAccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    note: str = ""
    code: str = ""  # 留空自动按一级编码延续生成


class SubAccountUpdate(BaseModel):
    name: str | None = None
    note: str | None = None
    is_active: bool | None = None


# ---------- 科目 ----------
class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    name: str
    category: str
    direction: str
    is_active: bool


class AccountTreeNode(AccountOut):
    sub_accounts: list[SubAccountOut] = []


class AccountCreate(BaseModel):
    code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=100)
    category: str
    direction: str

    @field_validator("category")
    @classmethod
    def _check_category(cls, v: str) -> str:
        allowed = {"asset", "liability", "equity", "cost", "profit"}
        if v not in allowed:
            raise ValueError(f"category 必须是 {allowed} 之一")
        return v

    @field_validator("direction")
    @classmethod
    def _check_direction(cls, v: str) -> str:
        if v not in {"debit", "credit"}:
            raise ValueError("direction 必须是 debit 或 credit")
        return v


class AccountUpdate(BaseModel):
    name: str | None = None
    category: str | None = None
    direction: str | None = None
    is_active: bool | None = None


# ---------- 凭证分录 ----------
class EntryIn(BaseModel):
    """凭证分录。允许负数金额(红字冲销):一行仍只填借方或贷方。"""
    summary: str = ""
    account_id: int
    sub_account: str = ""
    debit: Decimal = Decimal("0")
    credit: Decimal = Decimal("0")


class EntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    line_no: int
    summary: str
    account_id: int
    account_code: str = ""
    account_name: str = ""
    sub_account: str
    sub_account_id: int | None = None
    debit: Decimal
    credit: Decimal


# ---------- 附件 ----------
class AttachmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    voucher_id: int | None = None
    expense_application_id: int | None = None
    expense_claim_id: int | None = None
    contract_id: int | None = None
    tax_filing_id: int | None = None
    kind: str
    original_name: str
    mime_type: str
    size_bytes: int
    uploaded_at: datetime


class RelatedAttachmentOut(AttachmentOut):
    source: str
    source_label: str


ATTACHMENT_KINDS = {"invoice", "receipt", "payment_record", "contract", "tax_payment", "approval", "other"}


# ---------- 往来单位 ----------
PARTY_TYPES = {"enterprise", "individual", "supplier", "partner"}


class CustomerBase(BaseModel):
    party_type: str = "enterprise"
    name: str = Field(min_length=1, max_length=200)
    short_name: str = ""
    tax_number: str = ""
    address: str = ""
    phone: str = ""
    bank_name: str = ""
    bank_account: str = ""
    contact_person: str = ""
    contact_phone: str = ""
    email: str = ""
    note: str = ""


class CustomerCreate(CustomerBase):
    pass


class CustomerUpdate(CustomerBase):
    is_active: bool | None = None


class CustomerOut(CustomerBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    is_active: bool
    created_at: datetime


class CustomerBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    short_name: str


# ---------- 组织架构 ----------
class OrgUnitCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    parent_id: int | None = None
    note: str = ""


class OrgUnitUpdate(BaseModel):
    name: str | None = None
    parent_id: int | None = None
    note: str | None = None


class OrgUnitOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    parent_id: int | None
    name: str
    sort_no: int
    note: str
    employee_count: int = 0


# ---------- 员工任职(一人多岗)----------
class PositionIn(BaseModel):
    org_unit_id: int | None = None
    role_type: str = "staff"
    position: str = ""


class PositionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    org_unit_id: int | None
    org_unit_name: str = ""
    role_type: str
    position: str


# ---------- 员工档案 ----------
class EmployeeBase(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    employee_no: str = ""
    gender: str = ""
    phone: str = ""
    id_number: str = ""
    email: str = ""
    hire_date: str = ""
    leave_date: str = ""
    equity_ratio: float = 0
    status: str = "active"
    note: str = ""


class EmployeeCreate(EmployeeBase):
    positions: list[PositionIn] = []


class EmployeeUpdate(EmployeeCreate):
    name: str | None = None


class EmployeeOut(EmployeeBase):
    model_config = ConfigDict(from_attributes=True)
    id: int
    positions: list[PositionOut] = []
    created_at: datetime


class AddMemberIn(BaseModel):
    """向部门添加成员:选已有员工或新建。"""
    employee_id: int | None = None      # 选已有员工
    name: str = ""                       # 或新建员工姓名
    role_type: str = "staff"
    position: str = ""


# ---------- 审批流程 ----------
class StepIn(BaseModel):
    name: str = ""
    approver_type: str = "employee"   # employee/role/department_head/any
    approver_employee_id: int | None = None
    approver_role: str = ""


class StepOut(StepIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    step_no: int
    approver_name: str = ""


class WorkflowDefIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    biz_type: str = "general"
    note: str = ""
    is_active: bool = True
    steps: list[StepIn] = Field(min_length=1)


class WorkflowDefOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    biz_type: str
    note: str
    is_active: bool
    steps: list[StepOut] = []
    source_label: str = "企业自定义/历史流程"
    instance_ids: list[int] = []
    pending_instances: int = 0
    redundant_system_of: int | None = None


class InstanceSubmit(BaseModel):
    definition_id: int
    biz_type: str = "general"
    biz_id: int | None = None
    title: str = ""
    applicant_employee_id: int | None = None


class TaskAction(BaseModel):
    comment: str = ""
    confirmed_correction: bool = Field(default=False, strict=True)
    confirmed_paid_order: bool = Field(default=False, strict=True)
    correction_fingerprint: str = Field(default="", max_length=64)


class TaskReassign(BaseModel):
    # 指定新处理人;为空则按流程步骤配置自动重新匹配
    employee_id: int | None = None


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    instance_id: int
    step_no: int
    step_name: str
    approver_employee_id: int | None
    approver_name: str = ""
    result: str
    comment: str
    acted_at: datetime | None


class InstanceStepOut(BaseModel):
    """完整流程链的一步(合并流程定义步骤 + 实际审批任务)。"""
    step_no: int
    name: str
    approver_type: str = ""
    approver_name: str = ""     # 已办为实际审批人;未到步骤为预计审批人
    # state: approved 已通过 / rejected 已驳回 / current 审批中 / upcoming 待审批 / skipped 未进行
    state: str
    comment: str = ""
    acted_at: datetime | None = None
    is_current: bool = False


class InstanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    definition_id: int
    biz_type: str
    biz_id: int | None
    title: str
    applicant_employee_id: int | None
    applicant_name: str = ""
    status: str
    current_step_no: int
    created_at: datetime
    tasks: list[TaskOut] = []
    steps: list[InstanceStepOut] = []
    counterparty_change: dict | None = None
    correction_origin_id: int | None = None
    correction_fingerprint: str = ""
    correction_review_issue: str = ""
    paid_order_review: str = ""


# ---------- 费用报销 ----------
class ExpenseItemIn(BaseModel):
    category: str = ""
    account_id: int | None = None
    sub_account: str = ""
    amount: Decimal = Decimal("0")
    note: str = ""


class ExpenseItemOut(ExpenseItemIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_name: str = ""


class ExpenseClaimIn(BaseModel):
    applicant_employee_id: int | None = None
    org_unit_id: int | None = None
    application_id: int | None = None
    contract_id: int | None = None
    reason: str = ""
    note: str = ""
    items: list[ExpenseItemIn] = Field(min_length=1)


class ExpenseClaimOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    claim_no: str
    applicant_employee_id: int | None
    applicant_name: str = ""
    org_unit_id: int | None
    org_unit_name: str = ""
    application_id: int | None = None
    application_no: str = ""
    contract_id: int | None = None
    contract_no: str = ""
    reason: str
    total_amount: Decimal
    status: str
    workflow_instance_id: int | None
    voucher_id: int | None
    voucher_no: str = ""
    voucher_status: str | None = None
    note: str
    created_at: datetime
    items: list[ExpenseItemOut] = []
    attachments: list[AttachmentOut] = []
    workflow: InstanceOut | None = None


# ---------- 费用申请(事前审批) ----------
APPLY_TYPES = {"general", "contract", "routine"}


class ExpenseApplicationItemIn(BaseModel):
    category: str = ""
    account_id: int | None = None
    sub_account: str = ""
    amount: Decimal = Decimal("0")
    note: str = ""


class ExpenseApplicationItemOut(ExpenseApplicationItemIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    account_name: str = ""


class ExpenseApplicationIn(BaseModel):
    applicant_employee_id: int | None = None
    org_unit_id: int | None = None
    apply_type: str = "general"
    contract_id: int | None = None
    reason: str = ""
    note: str = ""
    items: list[ExpenseApplicationItemIn] = Field(min_length=1)


class ExpenseApplicationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    apply_no: str
    applicant_employee_id: int | None
    applicant_name: str = ""
    org_unit_id: int | None
    org_unit_name: str = ""
    apply_type: str
    contract_id: int | None = None
    contract_no: str = ""
    reason: str
    estimated_amount: Decimal
    status: str
    workflow_instance_id: int | None
    note: str
    created_at: datetime
    items: list[ExpenseApplicationItemOut] = []
    attachments: list[AttachmentOut] = []
    claim_ids: list[int] = []
    workflow: InstanceOut | None = None


# ---------- 凭证关联 ----------
RELATION_TYPES = {"payment_order","advance", "on_account", "write_off", "receivable", "reversal", "other"}


class VoucherLinkCreate(BaseModel):
    target_id: int
    relation_type: str = "other"
    note: str = ""

    @field_validator("relation_type")
    @classmethod
    def _check_type(cls, v: str) -> str:
        if v not in RELATION_TYPES:
            raise ValueError(f"relation_type 必须是 {RELATION_TYPES} 之一")
        return v


class LinkedVoucher(BaseModel):
    link_id: int
    relation_type: str
    note: str
    direction: str  # out(本凭证指向对方) / in(对方指向本凭证)
    voucher_id: int
    voucher_no: str
    voucher_date: date
    voucher_note: str
    total_debit: Decimal


# ---------- 凭证 ----------
class VoucherCreate(BaseModel):
    voucher_no: str = ""
    voucher_date: date
    note: str = ""
    customer_id: int | None = None
    status: str = "posted"
    required_attachment_kinds: list[str] = []
    bank_receipt_waived: bool = False
    entries: list[EntryIn] = Field(min_length=1)

    @field_validator("required_attachment_kinds")
    @classmethod
    def _check_required_attachment_kinds(cls, kinds: list[str]) -> list[str]:
        out: list[str] = []
        for kind in kinds:
            if kind not in ATTACHMENT_KINDS:
                raise ValueError(f"required_attachment_kinds 必须是 {ATTACHMENT_KINDS} 之一")
            if kind not in out:
                out.append(kind)
        return out

    @field_validator("entries")
    @classmethod
    def _check_entries(cls, entries: list[EntryIn]) -> list[EntryIn]:
        # 允许红字(负数)冲销:判定用「非零」而非「大于零」
        for e in entries:
            has_debit = e.debit != 0
            has_credit = e.credit != 0
            if has_debit and has_credit:
                raise ValueError("同一分录不能同时填借方和贷方")
            if not has_debit and not has_credit:
                raise ValueError("每条分录必须填借方或贷方金额")
        total_debit = sum((e.debit for e in entries), Decimal("0"))
        total_credit = sum((e.credit for e in entries), Decimal("0"))
        if total_debit != total_credit:
            raise ValueError(
                f"借贷不平衡:借方合计 {total_debit} ≠ 贷方合计 {total_credit}"
            )
        return entries


class VoucherListItem(BaseModel):
    transaction_review_href: str | None = None
    model_config = ConfigDict(from_attributes=True)
    id: int
    voucher_no: str
    voucher_date: date
    note: str
    customer_id: int | None = None
    customer_name: str = ""
    total_debit: Decimal
    total_credit: Decimal
    status: str
    bank_transaction: bool = False
    required_attachment_kinds: list[str] = []
    missing_attachment_kinds: list[str] = []
    workflow_instance_id: int | None = None
    entry_count: int = 0
    attachment_count: int = 0
    attachment_kind_counts: dict[str, int] = {}
    attachment_source_counts: dict[str, int] = {}
    attachment_kind_source_counts: dict[str, dict[str, int]] = {}
    link_count: int = 0
    contract_link_count: int = 0

    @field_validator("required_attachment_kinds", mode="before")
    @classmethod
    def _parse_required_attachment_kinds(cls, v):
        if isinstance(v, str):
            return [k for k in v.split(",") if k in ATTACHMENT_KINDS]
        return v or []


class VoucherDetail(BaseModel):
    transaction_review_href: str | None = None
    model_config = ConfigDict(from_attributes=True)
    id: int
    voucher_no: str
    voucher_date: date
    note: str
    customer_id: int | None = None
    customer: CustomerBrief | None = None
    total_debit: Decimal
    total_credit: Decimal
    status: str
    bank_transaction: bool = False
    required_attachment_kinds: list[str] = []
    configured_required_attachment_kinds: list[str] = []
    bank_receipt_waived: bool = False
    missing_attachment_kinds: list[str] = []
    workflow_instance_id: int | None = None
    created_at: datetime
    entries: list[EntryOut]
    attachments: list[AttachmentOut]
    related_attachments: list[RelatedAttachmentOut] = []
    attachment_kind_counts: dict[str, int] = {}
    attachment_source_counts: dict[str, int] = {}
    attachment_kind_source_counts: dict[str, dict[str, int]] = {}
    links: list[LinkedVoucher] = []

    @field_validator("required_attachment_kinds", mode="before")
    @classmethod
    def _parse_required_attachment_kinds(cls, v):
        if isinstance(v, str):
            return [k for k in v.split(",") if k in ATTACHMENT_KINDS]
        return v or []


class VoucherPage(BaseModel):
    items: list[VoucherListItem]
    total: int
    page: int
    page_size: int


# ---------- 合同管理 ----------
CONTRACT_CATEGORIES = {"sales", "purchase", "service", "lease", "labor", "loan", "other"}
CONTRACT_STATUSES = {"draft", "active", "completed", "terminated"}
CONTRACT_DIRECTIONS = {"income", "expense"}   # income 收入类(我方提供/收款) / expense 支出类(我方接受/付款)


class ContractIn(BaseModel):
    contract_no: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=200)
    category: str = "other"
    direction: str = "income"
    customer_id: int | None = None
    party_name: str = ""
    amount: Decimal = Decimal("0")
    tax_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100)   # 税率(百分数)
    sign_date: date | None = None
    start_date: date | None = None
    end_date: date | None = None
    status: str = "active"
    our_signatory: str = ""
    counterparty_contact: str = ""
    note: str = ""


class ContractVoucherBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    voucher_id: int
    voucher_no: str = ""
    voucher_date: date | None = None
    total_debit: Decimal = Decimal("0")
    note: str = ""


class VoucherContractBrief(BaseModel):
    """凭证侧反查:该凭证关联的合同简要。link_id 用于解除关联。"""
    link_id: int
    contract_id: int
    contract_no: str = ""
    name: str = ""
    amount: Decimal = Decimal("0")
    note: str = ""


class ContractOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    contract_no: str
    name: str
    category: str
    direction: str = "income"
    customer_id: int | None
    customer_name: str = ""
    party_name: str
    amount: Decimal
    tax_rate: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0")
    sign_date: date | None
    start_date: date | None
    end_date: date | None
    status: str
    our_signatory: str
    counterparty_contact: str
    note: str
    workflow_instance_id: int | None = None
    created_at: datetime
    attachments: list[AttachmentOut] = []
    vouchers: list[ContractVoucherBrief] = []


# ---------- 税务管理 ----------
TAX_TYPES = {"stamp", "vat", "vat_surtax", "cit", "iit", "other"}
TAXPAYER_TYPES = {"enterprise", "individual"}
TAX_FILING_STATUSES = {"pending", "filed", "paid"}


class TaxFilingIn(BaseModel):
    tax_type: str
    tax_item: str = Field(default="", max_length=40)
    taxpayer_type: str = "enterprise"
    period: str = Field(min_length=1, max_length=20)
    period_start: date | None = None
    period_end: date | None = None
    tax_basis: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0")
    paid_amount: Decimal = Decimal("0")
    filed_date: date | None = None
    status: str = "pending"
    note: str = ""


class TaxFilingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    tax_item: str = ""
    id: int
    tax_type: str
    taxpayer_type: str
    period: str
    period_start: date | None
    period_end: date | None
    tax_basis: Decimal
    tax_amount: Decimal
    paid_amount: Decimal
    filed_date: date | None
    status: str
    workflow_instance_id: int | None = None
    note: str
    created_at: datetime
    attachments: list[AttachmentOut] = []


# ---------- 纳税调整明细(A105000)录入 ----------
class TaxAdjustmentItem(BaseModel):
    line_no: str
    book_amount: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0")
    add_amount: Decimal = Decimal("0")
    reduce_amount: Decimal = Decimal("0")
    note: str = ""


class TaxAdjustmentSave(BaseModel):
    """按年批量保存纳税调整明细录入(仅保存明细行,小计/合计由系统计算)。"""
    year: int = Field(ge=2000, le=2100)
    items: list[TaxAdjustmentItem] = []


# ---------- 弥补亏损明细(A106000)录入 ----------
class TaxLossItem(BaseModel):
    line_no: str
    loss_amount: Decimal = Decimal("0")
    pending_amount: Decimal = Decimal("0")
    offset_amount: Decimal = Decimal("0")


class TaxLossSave(BaseModel):
    """按年批量保存弥补亏损明细录入(行1..11)。"""
    report_year: int = Field(ge=2000, le=2100)
    items: list[TaxLossItem] = []


# ---------- 资产折旧摊销明细(A105080)录入 ----------
class TaxDepreciationItem(BaseModel):
    line_no: str
    orig_value: Decimal = Decimal("0")
    book_dep: Decimal = Decimal("0")
    tax_basis: Decimal = Decimal("0")
    tax_dep: Decimal = Decimal("0")


class TaxDepreciationSave(BaseModel):
    """按年批量保存资产折旧摊销明细录入。"""
    report_year: int = Field(ge=2000, le=2100)
    items: list[TaxDepreciationItem] = []


# ---------- 研发费用加计扣除(A107012)录入 ----------
class TaxRdItem(BaseModel):
    line_no: str
    amount: Decimal = Decimal("0")


class TaxRdSave(BaseModel):
    """按年批量保存研发费用加计扣除录入(行50为加计比例)。"""
    report_year: int = Field(ge=2000, le=2100)
    items: list[TaxRdItem] = []


# ---------- 资产加速折旧优惠(A201020)录入 ----------
class TaxAccelItem(BaseModel):
    line_no: str
    orig_value: Decimal = Decimal("0")
    book_dep: Decimal = Decimal("0")
    tax_normal: Decimal = Decimal("0")
    accel_dep: Decimal = Decimal("0")
    reduce_amount: Decimal = Decimal("0")


class TaxAccelSave(BaseModel):
    """按年批量保存资产加速折旧优惠录入(本年累计)。"""
    year: int = Field(ge=2000, le=2100)
    items: list[TaxAccelItem] = []


# ---------- 税收优惠事项录入 ----------
class TaxPreferenceItem(BaseModel):
    code: str
    amount: Decimal = Decimal("0")


class TaxPreferenceSave(BaseModel):
    """按年批量保存税收优惠事项金额。"""
    report_year: int = Field(ge=2000, le=2100)
    items: list[TaxPreferenceItem] = []


# ---------- 职工薪酬(A105050)录入 ----------
class TaxSalaryItem(BaseModel):
    line_no: str
    book_amount: Decimal = Decimal("0")
    actual_amount: Decimal = Decimal("0")
    prev_carry: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0")


class TaxSalarySave(BaseModel):
    report_year: int = Field(ge=2000, le=2100)
    items: list[TaxSalaryItem] = []


# ---------- 广宣费(A105060)录入 ----------
class TaxAdMediaItem(BaseModel):
    line_no: str
    amount: Decimal = Decimal("0")


class TaxAdMediaSave(BaseModel):
    report_year: int = Field(ge=2000, le=2100)
    items: list[TaxAdMediaItem] = []
