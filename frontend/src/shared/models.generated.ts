/**
 * ⚠️ 本文件由 scripts/sync-shared.mjs 自动生成,请勿直接修改。
 * 源文件:shared/contract/models.generated.ts
 * 修改流程:改 shared/contract/models.generated.ts → 跑 node scripts/sync-shared.mjs
 */
/**
 * ⚠️ 本文件由 scripts/gen-contract.mjs 从后端 OpenAPI 自动生成,请勿手改。
 *
 * 来源:backend/app/schemas.py + schemas_read.py(经 FastAPI 反射)
 * 重新生成:node scripts/gen-contract.mjs
 *
 * 这里的名字沿用后端 schema 名;前端习惯用的短名见同目录 models.ts 的别名映射。
 * 共 338 个类型。
 */
/* eslint-disable */

/** 关于本系统:版本、开发、反馈、手册入口。 */
export interface AboutOut {
  name: string
  version: string
  build_commit: string
  released: string
  description: string
  developer: string
  operator: Record<string, string>
  repo_url: string
  feedback_url: string
  contact: string
  manual_url: string
  manual_download: string
  tech_stack: string[]
}

export interface AccountContext {
  business_context?: '未说明' | '已经付款' | '尚未付款' | '费用报销' | '采购全额预付未交付' | '办公用品本期已领用未付款不抵扣' | '单税种已计提并缴清' | '管理差旅报销' | '公务用车报销' | '业务招待报销' | '服务已经完成' | '预收服务已经完成' | '仅开票尚未履约' | '银行手续费' | '银行利息' | '银行利息已入账' | '材料已验收且已付款' | '材料已验收尚未付款' | '商品已验收且已付款' | '商品已验收尚未付款' | '退款或红冲' | '银行回单业务已核实'
}

export interface AccountCreate {
  code: string
  name: string
  category: string
  direction: string
}

export interface AccountMigrationIn {
  token: string
  account_ids: number[]
  sync_subaccounts?: boolean
}

export interface AccountOut {
  id: number
  code: string
  name: string
  category: string
  direction: string
  is_active: boolean
}

export interface AccountTreeNode {
  id: number
  code: string
  name: string
  category: string
  direction: string
  is_active: boolean
  sub_accounts: SubAccountOut[]
}

export interface AccountUpdate {
  name?: string | null
  category?: string | null
  direction?: string | null
  is_active?: boolean | null
}

export interface Acquisition {
  source_ref: string
  complete?: boolean
  key: string
  kind: 'non_common' | 'common'
  acquisition_on: string
  ownership_after: number | string
  consideration: number | string
  identifiable_assets_fair_value: number | string
  liabilities_fair_value: number | string
  deferred_tax_assets: number | string
  deferred_tax_liabilities: number | string
  tax_reviewed?: boolean
  bargain_reassessment_complete?: boolean
  previous_interest_fair_value?: number | string
  previous_interest_carrying?: number | string
  previous_reclassifiable_oci?: number | string
  previous_interest_measurement_reviewed?: boolean
  ultimate_controller_book_net_assets?: number | string | null
  common_control_not_temporary?: boolean
  available_capital_reserve?: number | string | null
  comparative_restatement_reviewed?: boolean
}

/** 某业务类型当前启用的流程;exists 为 false 时其余字段为空。 */
export interface ActiveWorkflowOut {
  exists: boolean
  id: number | null
  name: string | null
  steps: ActiveWorkflowStepOut[] | null
}

export interface ActiveWorkflowStepOut {
  step_no: number
  name: string
  approver_type: string
}

/** 向部门添加成员:选已有员工或新建。 */
export interface AddMemberIn {
  employee_id?: number | null
  name?: string
  role_type?: string
  position?: string
}

export interface AllocationPart {
  label: string
  weight: number | string
}

export interface AllocationPreview {
  total: number | string
  parts: AllocationPart[]
}

export interface AmendIn {
  reason: string
  confirmed?: boolean
}

export interface ApplicationIn {
  expected_revision?: string | null
  app_id: string
  merchant_id: string
  public_origin: string
  signing_mode?: 'certificate' | 'public_key'
  encryption_mode?: 'AES' | 'none'
  reference?: string | null
  application_type?: 'unconfirmed' | 'third_party'
  funds_bill_delegation_confirmed?: boolean
  enabled?: boolean
  secret_material?: Record<string, string>
}

export interface ApprovalIn {
  confirmed_accounting_policy: boolean
  approval_note: string
}

export interface ApproverCheckOut {
  approver_count: number
  has_approver: boolean
  ready: boolean
  problems: ApproverProblemOut[]
}

export interface ApproverProblemOut {
  id: number
  name: string
  biz_type: string
  biz_type_label: string
  missing_steps: MissingStepOut[]
}

export interface ArchiveFileRequest {
  ledger_type?: string
  report_type?: string
  year: number
  month?: number | null
  quarter?: number | null
  account_code?: string | null
  mode?: string
  folder_names?: Record<string, string>
  fonds_no?: string | null
  catalog_no?: string | null
  path: string
}

export interface ArchiveIn {
  hidden: boolean
}

export interface ArchiveRequest {
  ledger_type?: string
  report_type?: string
  year: number
  month?: number | null
  quarter?: number | null
  account_code?: string | null
  mode?: string
  folder_names?: Record<string, string>
  fonds_no?: string | null
  catalog_no?: string | null
}

export interface AttachClaimSelection {
  document_ids: number[]
  expense_claim_id: number
}

export interface AttachSelection {
  document_ids: number[]
  voucher_id: number
  draft_only?: boolean
}

export interface AttachmentOut {
  id: number
  voucher_id: number | null
  expense_application_id: number | null
  expense_claim_id: number | null
  contract_id: number | null
  tax_filing_id: number | null
  kind: string
  original_name: string
  mime_type: string
  size_bytes: number
  uploaded_at: string
}

export interface AuthPresetOut {
  position: string
  id: number
  org_unit_id: number | null
  org_unit_name: string
  emp_role_type: string
  emp_role_label: string
  role_id: number
  role_name: string
  note: string
}

export interface AuthUserOut {
  email: string | null
  email_verified: boolean
  id: number
  username: string
  display_name: string
  is_super_admin: boolean
  employee_id: number | null
  roles: string[]
  permissions: string[]
  tenant_id: number | null
  tenant_name: string | null
  is_tenant_admin: boolean
  is_saas: boolean
  billing_only: boolean
}

export interface AuthorizationDecision {
  decision: 'verify' | 'revoke'
  review_token: string
  signed_original_checked?: boolean
}

export interface BackupActionIn {
  expected_revision: number
}

export interface BackupSettingsIn {
  expected_revision: number
  enabled?: boolean
  time?: string
  timezone?: string
  weekdays?: number[]
  local_directory?: string
  keep_local?: boolean
  retention?: number
  max_megabytes?: number
  public_key_pem?: string
  recovery_key_confirmed?: boolean
  remote?: RemoteSettings
  remotes?: RemoteSettings[] | null
  credentials_by_mode?: Record<string, Record<string, string>>
  credentials?: Record<string, string>
  clear_credentials?: boolean
}

export interface BalanceSheetOut {
  assets: BalanceSheetRowOut[]
  rights: BalanceSheetRowOut[]
  asset_total: number
  right_total: number
  balanced: boolean
}

export interface BalanceSheetRowOut {
  label: string
  line: number | null
  style: string
  indent: number | null
  end: number | null
  begin: number | null
}

export interface BankIn {
  year: number
  report_on: string
  bank_class?: 'unconfirmed' | 'first' | 'second' | 'third'
  domestic_systemic?: boolean | null
  global_systemic?: boolean | null
  listed?: boolean | null
  advanced_method?: boolean | null
  classification_source_ref?: string
  classification?: ClassificationProfile
  established_on?: string | null
  first_new_rules_report_on?: string | null
  first_report_source_ref?: string
  first_report_exemption_source_ref?: string
  systemic_zero_exemption_source_ref?: string
  special_rules_reviewed?: boolean
  special_rules_source_ref?: string
  unit?: string
  periods?: BankPeriod[]
}

export interface BankPeriod {
  source_ref?: string
  complete?: boolean
  as_of: string
  cells?: Cell[]
  ledger_scope_equal?: boolean | null
  scope_source_ref?: string
  scope_entities?: string[]
  assets_scope_adjustment?: number | string | null
  liabilities_scope_adjustment?: number | string | null
  equity_scope_adjustment?: number | string | null
  minimum_eight_percent_standard?: boolean | null
  capital_requirement_source_ref?: string
  temporary_reserve_exemption?: boolean | null
  liquidity_averaging?: 'unconfirmed' | 'end' | 'daily'
  liquidity_basis_source_ref?: string
}

export interface BatchCreate {
  idempotency_key?: string | null
}

export interface BindIn {
  email: string
  current_password: string
}

export interface BundleProfitSegment {
  source_ref: string
  complete?: boolean
  period_from: string
  period_to: string
  net_profit: number | string
  other_net_asset_change?: number | string | null
  lines?: TrialLine[]
}

export interface BundleStage {
  source_ref: string
  complete?: boolean
  changed_on: string
  share_before: number | string
  share_after: number | string
  proceeds: number | string
  net_assets_at_change: number | string
  trial: TrialLine[]
  oci_movement_source_ref: string
  minority_movement_source_ref: string
  control_retained?: boolean
}

export interface BundledDisposal {
  source_ref: string
  complete?: boolean
  disposal_key: string
  owner_id: string
  entity_id: string
  bundle_judgement_source_ref: string
  stages: BundleStage[]
  profits: BundleProfitSegment[]
  other_reclassifiable_oci: number | string
  reclassification_source_ref: string
  original_common_control: boolean
  origin_source_ref: string
  historical_common_control_capital: number | string
  common_capital_to_profit: number | string
  common_capital_to_retained: number | string
}

export interface CSM {
  source_ref?: string
  complete?: boolean
  group_id?: string
  opening?: number | string | null
  additions?: number | string | null
  additions_interest?: number | string | null
  locked_in_annual_rate?: number | string | null
  elapsed_years?: number | string | null
  future_service_adverse_change?: number | string | null
  fx?: number | string | null
  opening_loss_component?: number | string | null
  units?: CoverageUnit[]
  locked_rate_source_ref?: string
  service_change_source_ref?: string
  coverage_units_source_ref?: string
  measurement_scope_confirmed?: boolean
  contract_scope_source_ref?: string
}

export interface CalculationFacts {
  asset_type?: 'unconfirmed' | 'movable' | 'housing'
  confirmed?: boolean
  resident_confirmed?: boolean
  facts_source?: string
  cumulative_income?: number | string | null
  /**
   * 已核累计减除费用、专项、专项附加及其他扣除合计，不含另列免税收入
   */
  cumulative_deduction?: number | string | null
  cumulative_withheld?: number | string | null
  cumulative_exempt?: number | string
  cumulative_relief?: number | string
  tax_exclusive_income?: number | string | null
  deductible_taxes?: number | string
  repairs?: number | string
}

export interface CalculationIn {
  income_type: 'salary' | 'rental' | 'labor' | 'manuscript' | 'royalty' | 'interest' | 'transfer' | 'incidental'
  gross_income: number | string
  facts?: CalculationFacts
}

export interface Cash {
  basis: string
  complete?: boolean
  opening: number | string
  closing: number | string
  fx: number | string
  excluded_money: number | string
  other_equivalents: number | string
  lines?: app__sector_statements__CashLine[]
}

export interface CashElimination {
  source_ref: string
  complete?: boolean
  key: string
  lines: CashEliminationLine[]
}

export interface CashEliminationLine {
  entity_id: string
  item: string
  adjustment: number | string
}

export interface CashFlow {
  source_ref?: string
  complete?: boolean
  key: string
  years: number | string
  /**
   * 保险流出为正、流入为负；DCF资产回收流入为正。保留队列投影期望现金流的中间精度。
   */
  amount: number | string
}

export interface CashPeriod {
  source_ref: string
  complete?: boolean
  entities: EntityCash[]
  eliminations?: CashElimination[]
  excluded_money: number | string
  non_money_equivalents: number | string
  internal_flows_complete?: boolean
}

export interface Cell {
  source_ref?: string
  complete?: boolean
  table: 'CC1' | 'OV1' | 'KM1' | 'T3' | 'T4' | 'AUX'
  line: string
  column?: 'value' | 'rwa' | 'minimum'
  value?: number | string | null
}

export interface ChangePwIn {
  old_password: string
  new_password: string
}

export interface ClaimPayment {
  source_ref?: string
  complete?: boolean
  key: string
  paid_on: string
  amount: number | string
  recovery_cost?: number | string
  incurred_on?: string | null
  annual_spot_rate?: number | string | null
}

export interface ClassificationPoint {
  source_ref?: string
  complete?: boolean
  as_of?: string | null
  adjusted_exposure?: number | string | null
  foreign_claims?: number | string | null
  foreign_liabilities?: number | string | null
}

export interface ClassificationProfile {
  baseline?: ClassificationPoint
  baseline_kind?: 'unconfirmed' | 'initial_2022' | 'regulatory'
  baseline_regulatory_ref?: string
  monitoring?: ClassificationPoint[]
  continuity_source_ref?: string
  approved_class?: 'unconfirmed' | 'first' | 'second' | 'third'
  reported_on?: string | null
  effective_on?: string | null
  transition_source_ref?: string
}

export interface CommonRestatement {
  source_ref: string
  complete?: boolean
  event_key: string
  entity_id: string
  owner_id: string
  ultimate_controller: string
  common_control_from: string
  common_control_not_temporary?: boolean
  owner_before_event: TrialLine[]
  owner_after_event: TrialLine[]
  owner_posting_source_ref: string
  snapshots: RestatedSnapshot[]
}

export interface CompanyOut {
  name: string
  tax_number: string
  reg_address: string
  phone: string
  bank_name: string
  bank_account: string
  establish_date: string
  industry: string
  currency: string
  accounting_standard: string
  start_period: string
  legal_person: string
  accountant: string
  accountant_employee_id: number | null
  auditor_employee_id: number | null
  bookkeeper_employee_id: number | null
  recorder_employee_id: number | null
  intake_claimant_employee_id: number | null
  intake_employee_advance: boolean
  auditor: string
  bookkeeper: string
  recorder: string
  taxpayer_kind: string
  is_small_micro: boolean
  small_micro_auto: boolean
  restricted_industry: boolean
  large_voucher_threshold: string
  id: number
}

export interface CompanyUpdate {
  name?: string
  tax_number?: string
  reg_address?: string
  phone?: string
  bank_name?: string
  bank_account?: string
  establish_date?: string
  industry?: string
  currency?: string
  accounting_standard?: string
  start_period?: string
  legal_person?: string
  accountant?: string
  accountant_employee_id?: number | null
  auditor_employee_id?: number | null
  bookkeeper_employee_id?: number | null
  recorder_employee_id?: number | null
  intake_claimant_employee_id?: number | null
  intake_employee_advance?: boolean
  auditor?: string
  bookkeeper?: string
  recorder?: string
  taxpayer_kind?: string
  is_small_micro?: boolean
  small_micro_auto?: boolean
  restricted_industry?: boolean
  large_voucher_threshold?: number | string
}

export interface CompleteIn {
  challenge_id: string
  code?: string | null
  token?: string | null
  password?: string | null
  consent?: boolean
}

export interface ComplexCashPeriod {
  source_ref: string
  complete?: boolean
  entities: EntityCash[]
  eliminations?: CashElimination[]
  excluded_money: number | string
  non_money_equivalents: number | string
  internal_flows_complete?: boolean
  currency: string
}

export interface ComplexConsolidationIn {
  year: number
  reporting_currency?: string
  policy_id?: string
  parent_id?: string | null
  scope_complete?: boolean
  reciprocal_ordinary_rights_confirmed?: boolean
  reciprocal_rights_source_ref?: string
  entities?: GroupEntity[]
  ownership?: Ownership[]
  translations?: FXTranslation[]
  eliminations?: Elimination[]
  acquisitions?: Acquisition[]
  disposals?: Disposal[]
}

export interface ComplexStatementsIn {
  current: ComplexConsolidationIn
  comparative?: ComplexConsolidationIn | null
  bridges?: PeriodBridge[]
  departed_results?: DepartedResults[]
  cash_current?: ComplexCashPeriod | null
  cash_comparative?: ComplexCashPeriod | null
  equity_current?: EquityPeriod | null
  equity_comparative?: EquityPeriod | null
  profit_current?: ProfitFacts | null
  profit_comparative?: ProfitFacts | null
  ownership_periods?: OwnershipPeriod[]
  ownership_transactions?: OwnershipTransaction[]
  common_restatements?: CommonRestatement[]
  bundled_disposals?: BundledDisposal[]
  nonfinancial_group?: boolean
  listing_status?: 'unspecified' | 'cross_listed' | 'domestic_listed' | 'nonlisted' | 'early_adopter'
}

export interface ConfigIn {
  expected_revision: number
  enabled?: boolean
  sign_scene?: string
  product_code?: string
  personal_product_code?: string
  channel?: string
  reminder_days?: number
  contract_confirmed?: boolean
}

export interface ConfirmIn {
  sha256: string
  note: string
}

export interface ConfirmationIn {
  merchant_pid?: string
}

export interface ConsolidationIn {
  parent_id: string
  entities: Entity[]
  eliminations?: Elimination[]
  scope_complete?: boolean
  source_data_complete?: boolean
  complex_acquisition?: boolean
  foreign_currency_translation?: boolean
  scope_basis?: string
}

export interface ContractIn {
  contract_no: string
  name: string
  category?: string
  direction?: string
  customer_id?: number | null
  party_name?: string
  amount?: number | string
  tax_rate?: number | string
  sign_date?: string | null
  start_date?: string | null
  end_date?: string | null
  status?: string
  our_signatory?: string
  counterparty_contact?: string
  note?: string
}

export interface ContractOut {
  id: number
  contract_no: string
  name: string
  category: string
  direction: string
  customer_id: number | null
  customer_name: string
  party_name: string
  amount: string
  tax_rate: string
  tax_amount: string
  sign_date: string | null
  start_date: string | null
  end_date: string | null
  status: string
  our_signatory: string
  counterparty_contact: string
  note: string
  workflow_instance_id: number | null
  created_at: string
  attachments: AttachmentOut[]
  vouchers: ContractVoucherBrief[]
}

export interface ContractVoucherBrief {
  id: number
  voucher_id: number
  voucher_no: string
  voucher_date: string | null
  total_debit: string
  note: string
}

export interface Control {
  power: boolean
  variable_returns: boolean
  ability_to_affect_returns: boolean
  basis: string
}

export interface CounterpartyChangeIn {
  customer_id: number
  reason: string
}

export interface CoverageUnit {
  source_ref?: string
  complete?: boolean
  key: string
  period: 'current' | 'future'
  units: number | string
}

export interface CreatedOut {
  id: number
}

export interface Credit {
  source_ref?: string
  complete?: boolean
  instrument_id?: string
  original_on?: string | null
  opening_on?: string | null
  final_recovery_on?: string | null
  annual_rate?: number | string | null
  rate_basis_confirmed?: boolean
  rate_source_ref?: string
  credit_status_source_ref?: string
  initial_purchase_price?: number | string | null
  initial_expected?: Payment[]
  actual_receipts?: Payment[]
  actual_receipts_complete?: boolean
  opening_net_book?: number | string | null
  opening_cumulative_allowance?: number | string | null
  current_gross_book?: number | string | null
  expected_paths?: Path[]
  cashflow_modification?: boolean
  derecognition_not_required?: boolean
  modification_source_ref?: string
}

export interface CreditLoss {
  basis?: string
  complete?: boolean
  stages?: CreditStage[]
  opening?: number | string | null
  provision?: number | string | null
  other_change?: number | string | null
  writeoffs?: number | string | null
  recoveries?: number | string | null
  closing?: number | string | null
}

export interface CreditStage {
  stage: 1 | 2 | 3
  gross?: number | string | null
  allowance?: number | string | null
}

export interface Curve {
  source_ref?: string
  complete?: boolean
  as_of?: string | null
  currency?: string
  points?: CurvePoint[]
  convention?: string
}

export interface CurvePoint {
  years: number | string
  annual_rate: number | string
}

export interface CustomerBrief {
  id: number
  name: string
  short_name: string
}

export interface CustomerCreate {
  party_type?: string
  name: string
  short_name?: string
  tax_number?: string
  address?: string
  phone?: string
  bank_name?: string
  bank_account?: string
  contact_person?: string
  contact_phone?: string
  email?: string
  note?: string
}

export interface CustomerOut {
  party_type: string
  name: string
  short_name: string
  tax_number: string
  address: string
  phone: string
  bank_name: string
  bank_account: string
  contact_person: string
  contact_phone: string
  email: string
  note: string
  id: number
  is_active: boolean
  created_at: string
}

export interface CustomerUpdate {
  party_type?: string
  name: string
  short_name?: string
  tax_number?: string
  address?: string
  phone?: string
  bank_name?: string
  bank_account?: string
  contact_person?: string
  contact_phone?: string
  email?: string
  note?: string
  is_active?: boolean | null
}

export interface CustomerVoucherItemOut {
  id: number
  voucher_no: string
  voucher_date: string
  note: string
  total_debit: number
}

export interface CustomerVouchersOut {
  items: CustomerVoucherItemOut[]
  total: number
  page: number
  page_size: number
  sum_debit: number
}

export interface DCF {
  source_ref?: string
  complete?: boolean
  asset_id?: string
  flows?: CashFlow[]
  curve?: Curve | null
  terminal_years?: number | string | null
  terminal_value?: number | string | null
  terminal_source_ref?: string
  terminal_excludes_explicit_flows?: boolean
  measurement_unit_source_ref?: string
  market_participant_assumptions_confirmed?: boolean
  cashflow_currency_basis_consistent?: boolean
}

export interface DashboardOut {
  period: DashboardPeriodOut
  money: MoneyOut
  receivable: number
  payable: number
  tax_payable: number
  revenue: number
  expense: number
  net_profit: number
  voucher_count: number
  expense_breakdown: ExpenseBreakdownOut[]
  trend: TrendPointOut[]
  ops: OpsSummaryOut
  finance: FinanceOut
  tax_audit: TaxAuditOut | null
}

export interface DashboardPeriodOut {
  type: string
  label: string
  start: string
  end: string
}

/** 备份 zip 恢复结果。 */
export interface DataImportOut {
  success: boolean
  accounts: number
  customers: number
  vouchers: number
  attachments: number
  links: number
  reporting_workspaces: number
}

export interface DayIn {
  day: string
}

export interface DecisionIn {
  expected_revision: number
  fingerprint: string
  decision: 'submit' | 'accept' | 'reject' | 'refresh'
  basis: string
}

export interface DepartedResults {
  source_ref: string
  complete?: boolean
  entity_id: string
  period_from: string
  period_to: string
  net_profit: number | string
  internal_returns_eliminated?: boolean
  lines?: TrialLine[]
}

export interface DetailsIn {
  year: number
  as_of?: string | null
  mode?: 'official_grid' | 'risk_rollup' | 'stress'
  unit?: string
  table_ids?: string[]
  cells?: GridCell[]
  insurance_source?: InsuranceSource | null
  risks?: RiskLine[]
  expected_risk_totals?: Record<string, number | string>
  risk_totals_source_ref?: string
  stress_frequency?: 'quarterly' | 'annual'
  required_stress_keys?: string[]
  risk_totals_as_of?: string | null
  risk_totals_scope?: 'unconfirmed' | 'company' | 'group'
  scenarios?: StressScenario[]
  reverse?: ReverseStress | null
  import_sha256?: string | null
  scope?: 'unconfirmed' | 'company' | 'group'
  scope_source_ref?: string
  scope_complete?: boolean
  current_rules_source_ref?: string
  group_net_assets?: number | string | null
  group_prudential_adjustment?: number | string | null
  group_statement_source_ref?: string
}

export interface Disposal {
  source_ref: string
  complete?: boolean
  key: string
  disposal_on: string
  kind: 'loss_of_control' | 'retained_control'
  prior_interest: number | string
  disposed_interest: number | string
  proceeds: number | string
  net_assets_excluding_goodwill: number | string
  goodwill: number | string
  retained_interest_fair_value: number | string
  retained_interest_carrying: number | string
  reclassifiable_oci_to_profit: number | string
  control_conclusion_reviewed?: boolean
  valuation_reviewed?: boolean
  oci_treatment_reviewed?: boolean
  is_bundled_transaction?: boolean
  bundle_accounting_reviewed?: boolean
  original_common_control?: boolean | null
  original_common_origin_source_ref?: string
  original_common_capital_to_profit?: number | string | null
  original_common_capital_to_retained?: number | string | null
}

export interface DocumentPreviewIn {
  document_id: number
  business_context?: '未说明' | '已经付款' | '尚未付款' | '费用报销' | '采购全额预付未交付' | '办公用品本期已领用未付款不抵扣' | '单税种已计提并缴清' | '管理差旅报销' | '公务用车报销' | '业务招待报销' | '服务已经完成' | '预收服务已经完成' | '仅开票尚未履约' | '银行手续费' | '银行利息' | '银行利息已入账' | '材料已验收且已付款' | '材料已验收尚未付款' | '商品已验收且已付款' | '商品已验收尚未付款' | '银行回单业务已核实' | '退款或红冲'
}

export interface DocumentSelection {
  document_ids: number[]
}

export interface DraftSelection {
  document_ids: number[]
  voucher: VoucherCreate
}

export interface ECL {
  source_ref?: string
  complete?: boolean
  instrument_id?: string
  stage?: 1 | 2 | 3
  pd_basis?: string
  original_effective_annual_rate?: number | string | null
  expected_life_years?: number | string | null
  scenarios?: ECLScenario[]
  stage_source_ref?: string
  rate_source_ref?: string
  calibrated_pd_lgd_ead_source_ref?: string
  lgd_is_undiscounted?: boolean
  purchased_credit_impaired?: boolean
}

export interface ECLBucket {
  source_ref?: string
  complete?: boolean
  key: string
  default_years: number | string
  loss_years: number | string
  marginal_pd: number | string
  lgd: number | string
  ead: number | string
}

export interface ECLScenario {
  source_ref?: string
  complete?: boolean
  key: string
  probability: number | string
  buckets?: ECLBucket[]
}

export interface Elimination {
  key: string
  kind: 'internal_balance' | 'internal_sales' | 'investment_equity' | 'other'
  basis: string
  evidence_refs: string[]
  lines: EliminationLine[]
  tax_reviewed?: boolean
}

export interface EliminationLine {
  entity_id: string
  account_name: string
  category: 'asset' | 'liability' | 'equity' | 'profit' | 'cost'
  debit?: number | string
  credit?: number | string
}

export interface EmailIn {
  email: string
}

export interface EmployeeCreate {
  name: string
  employee_no?: string
  gender?: string
  phone?: string
  id_number?: string
  email?: string
  hire_date?: string
  leave_date?: string
  equity_ratio?: number
  status?: string
  note?: string
  positions?: PositionIn[]
}

export interface EmployeeOut {
  name: string
  employee_no: string
  gender: string
  phone: string
  id_number: string
  email: string
  hire_date: string
  leave_date: string
  equity_ratio: number
  status: string
  note: string
  id: number
  positions: PositionOut[]
  created_at: string
}

export interface EmployeeUpdate {
  name?: string | null
  employee_no?: string
  gender?: string
  phone?: string
  id_number?: string
  email?: string
  hire_date?: string
  leave_date?: string
  equity_ratio?: number
  status?: string
  note?: string
  positions?: PositionIn[]
}

export interface Entity {
  entity_id: string
  name: string
  year: number
  currency: string
  standard: string
  policy_id: string
  ownership: number | string
  control?: Control | null
  balances: TrialLine[]
  acquisition_reviewed?: boolean
  profit_movement_excludes_closing?: boolean
  current_net_profit?: number | string | null
  net_profit_source?: string
}

export interface EntityCash {
  source_ref: string
  complete?: boolean
  entity_id: string
  opening: number | string
  closing: number | string
  fx: number | string
  lines?: app__consolidated_statements__CashLine[]
}

/** 凭证分录。允许负数金额(红字冲销):一行仍只填借方或贷方。 */
export interface EntryIn {
  summary?: string
  account_id: number
  sub_account?: string
  debit?: number | string
  credit?: number | string
}

export interface EntryOut {
  id: number
  line_no: number
  summary: string
  account_id: number
  account_code: string
  account_name: string
  sub_account: string
  sub_account_id: number | null
  debit: string
  credit: string
}

export interface Equity {
  basis: string
  complete?: boolean
  opening: Record<string, number | string>
  changes?: EquityChange[]
  other_equity_split?: Record<string, number | string>
}

export interface EquityChange {
  basis: string
  complete?: boolean
  kind: 'net_profit' | 'oci' | 'capital' | 'distribution' | 'reserve' | 'transfer' | 'policy_change' | 'prior_error' | 'other'
  cells: Record<string, number | string>
}

export interface EquityMovement {
  source_ref: string
  complete?: boolean
  kind: string
  cells: Record<string, number | string>
}

export interface EquityPeriod {
  source_ref: string
  complete?: boolean
  opening: Record<string, number | string>
  movements?: EquityMovement[]
  other_equity_split?: Record<string, number | string> | null
}

export interface ExpenseApplicationIn {
  applicant_employee_id?: number | null
  org_unit_id?: number | null
  apply_type?: string
  contract_id?: number | null
  reason?: string
  note?: string
  items: ExpenseApplicationItemIn[]
}

export interface ExpenseApplicationItemIn {
  category?: string
  account_id?: number | null
  sub_account?: string
  amount?: number | string
  note?: string
}

export interface ExpenseApplicationItemOut {
  category: string
  account_id: number | null
  sub_account: string
  amount: string
  note: string
  id: number
  account_name: string
}

export interface ExpenseApplicationOut {
  id: number
  apply_no: string
  applicant_employee_id: number | null
  applicant_name: string
  org_unit_id: number | null
  org_unit_name: string
  apply_type: string
  contract_id: number | null
  contract_no: string
  reason: string
  estimated_amount: string
  status: string
  workflow_instance_id: number | null
  note: string
  created_at: string
  items: ExpenseApplicationItemOut[]
  attachments: AttachmentOut[]
  claim_ids: number[]
  workflow: InstanceOut | null
}

export interface ExpenseApplyMetaOut {
  categories: string[]
  status: Record<string, string>
  apply_types: Record<string, string>
}

export interface ExpenseBreakdownOut {
  code: string
  name: string
  amount: number
}

export interface ExpenseClaimIn {
  applicant_employee_id?: number | null
  org_unit_id?: number | null
  application_id?: number | null
  contract_id?: number | null
  reason?: string
  note?: string
  items: ExpenseItemIn[]
}

export interface ExpenseClaimOut {
  id: number
  claim_no: string
  applicant_employee_id: number | null
  applicant_name: string
  org_unit_id: number | null
  org_unit_name: string
  application_id: number | null
  application_no: string
  contract_id: number | null
  contract_no: string
  reason: string
  total_amount: string
  status: string
  workflow_instance_id: number | null
  voucher_id: number | null
  voucher_no: string
  voucher_status: string | null
  note: string
  created_at: string
  items: ExpenseItemOut[]
  attachments: AttachmentOut[]
  workflow: InstanceOut | null
}

export interface ExpenseItemIn {
  category?: string
  account_id?: number | null
  sub_account?: string
  amount?: number | string
  note?: string
}

export interface ExpenseItemOut {
  category: string
  account_id: number | null
  sub_account: string
  amount: string
  note: string
  id: number
  account_name: string
}

export interface ExpenseMetaOut {
  categories: string[]
  status: Record<string, string>
}

export interface FXLine {
  account_name: string
  category: 'asset' | 'liability' | 'equity' | 'profit' | 'cost'
  closing: number | string
  movement?: number | string
  basis: 'closing' | 'historical' | 'transaction' | 'average' | 'retained'
  rate?: number | string | null
  source_ref: string
  retained_opening_local?: number | string | null
  retained_opening_translated?: number | string | null
  retained_changes?: RetainedChange[]
}

export interface FXTranslation {
  source_ref: string
  complete?: boolean
  entity_id: string
  source_currency: string
  target_currency: string
  closing_rate: number | string
  average_rate_representative?: boolean
  cta_tax_effect: number | string
  tax_treatment_reviewed?: boolean
  tax_effect_already_in_trial?: boolean
  lines: FXLine[]
}

export interface Fact {
  key: string
  value?: number | string | null
  source_ref?: string
  complete?: boolean
}

export interface FactIn {
  key: string
  value?: unknown
  status: 'confirmed' | 'not_applicable'
  basis: string
}

export interface FactsIn {
  facts: FactIn[]
}

export interface FeedbackReviewIn {
  decision: 'accepted' | 'corrected' | 'rejected'
  final_account_code?: string | null
  note: string
}

export interface FilingFromReport {
  preview_token?: string | null
  report_type: string
  year: number
  quarter?: number | null
  rate?: number | string | null
}

/** 财务状况分析(期末时点 + 本期比率)。 */
export interface FinanceOut {
  assets: number
  liabilities: number
  equity: number
  debt_ratio: number
  gross_margin: number
  net_margin: number
}

export interface GenerateIn {
  ids: string[]
}

export interface GridCell {
  source_ref?: string
  complete?: boolean
  table: string
  cell: string
  value?: number | string | null
  text_value?: string | null
}

export interface GroupEntity {
  source_ref: string
  complete?: boolean
  entity_id: string
  name: string
  year: number
  currency: string
  policy_id: string
  standard?: string
  control?: Control | null
  balances: TrialLine[]
  profit_excludes_closing_and_internal_returns?: boolean
  oci_excludes_internal_returns?: boolean
}

export interface HealthOut {
  status: string
}

export interface InstanceOut {
  id: number
  definition_id: number
  biz_type: string
  biz_id: number | null
  title: string
  applicant_employee_id: number | null
  applicant_name: string
  status: string
  current_step_no: number
  created_at: string
  tasks: TaskOut[]
  steps: InstanceStepOut[]
  counterparty_change: Record<string, unknown> | null
  correction_origin_id: number | null
  correction_fingerprint: string
  correction_review_issue: string
  paid_order_review: string
}

/** 完整流程链的一步(合并流程定义步骤 + 实际审批任务)。 */
export interface InstanceStepOut {
  step_no: number
  name: string
  approver_type: string
  approver_name: string
  state: string
  comment: string
  acted_at: string | null
  is_current: boolean
}

export interface InstanceSubmit {
  definition_id: number
  biz_type?: string
  biz_id?: number | null
  title?: string
  applicant_employee_id?: number | null
}

export interface InsuranceCell {
  table: 'S01' | 'S02' | 'S03' | 'S04' | 'S05'
  line: string
  column?: 'value' | 'book' | 'adjustment' | 'recognized'
  value?: number | string | null
  source_ref?: string
  complete?: boolean
}

export interface InsuranceGroup {
  basis?: string
  complete?: boolean
  group_id?: string
  portfolio?: string
  kind?: 'issued' | 'reinsurance' | null
  method?: 'GMM' | 'PAA' | null
  fulfilment_future?: number | string | null
  risk_adjustment?: number | string | null
  incurred_claims?: number | string | null
  reported_liability?: number | string | null
  csm_opening?: number | string | null
  csm_new?: number | string | null
  csm_interest?: number | string | null
  csm_future_change?: number | string | null
  csm_fx?: number | string | null
  csm_release?: number | string | null
  csm_closing?: number | string | null
  loss_opening?: number | string | null
  loss_added?: number | string | null
  loss_released?: number | string | null
  loss_closing?: number | string | null
  paa_remaining_liability?: number | string | null
  coverage_months?: number | null
  paa_approximation_basis?: string
  underlying_group?: string | null
  ceded_share?: number | string | null
  loss_recovery?: number | string | null
}

export interface InsuranceInitial {
  source_ref?: string
  complete?: boolean
  group_id?: string
  model?: string
  scenarios?: Scenario[]
  curve?: Curve | null
  nonfinancial_risk_adjustment?: number | string | null
  risk_adjustment_method?: 'given_amount' | 'confidence_level'
  risk_distribution?: RiskOutcome[]
  confidence_level?: number | string | null
  nonfinancial_only_confirmed?: boolean
  risk_adjustment_source_ref?: string
  cashflow_boundary_confirmed?: boolean
  grouping_confirmed?: boolean
  contract_scope_source_ref?: string
  ra_excluded_from_scenario_flows?: boolean
  initial_day_cashflows_complete?: boolean
}

export interface InsurancePeriod {
  as_of?: string | null
  cells?: InsuranceCell[]
  ledger_scope_confirmed?: boolean
  source_ref?: string
  risk_rating?: 'A' | 'B' | 'C' | 'D' | null
  rating_as_of?: string | null
  rating_source_ref?: string
  size_factor_override?: '0.90' | '0.95' | '1.00' | null
  size_factor_source_ref?: string
}

export interface InsuranceRegulatoryIn {
  year: number
  insurance_type?: 'unconfirmed' | 'property' | 'life' | 'reinsurance'
  organization_type?: 'unconfirmed' | 'company' | 'mutual'
  organization_source_ref?: string
  company_type_source_ref?: string
  unit?: string
  scope?: 'unconfirmed' | 'company' | 'group'
  scope_source_ref?: string
  current?: InsurancePeriod
  previous?: InsurancePeriod
  latest_rules_reviewed?: boolean
  latest_rules_source_ref?: string
}

export interface InsuranceSource {
  workspace_id: number
  revision: number
  fingerprint: string
  lines?: Record<string, string[]>
}

export interface InviteIn {
  email: string
  is_tenant_admin?: boolean
  role_ids?: number[]
  job_name?: string | null
}

export interface InvoiceAction {
  action: string
  reason?: string
  confirmed?: boolean
}

export interface InvoiceIn {
  name: string
  tax_no: string
  email: string
  confirmed: boolean
}

export interface InvoiceSettingsIn {
  expected_revision: number
  enabled?: boolean
  auto_submit?: boolean
  seller_name?: string
  tax_no?: string
  product_id?: string
  invoice_kind?: string
  use_default_item?: boolean
}

export interface LedgerGroupOut {
  title: string
  code: string
  name: string
  sub: string
  opening: number
  closing: number
  rows: LedgerRowOut[]
  columns: string[] | null
}

export interface LedgerOut {
  ledger_type: string
  title: string
  period_label: string
  columns: string[]
  groups: LedgerGroupOut[]
  note: string | null
}

export interface LedgerRowOut {
  voucher_id: number | null
  voucher_no: string | null
  cells: (string | number | null)[]
  is_summary: boolean | null
}

/** 账簿种类:值 → 中文名。接口直接返回该映射本身。 */
export interface LedgerTypesOut {
  general: string
  detail_three: string
  detail_multi: string
  qty_amount: string
  cash_journal: string
  bank_journal: string
}

export interface LifeCohort {
  source_ref?: string
  complete?: boolean
  group_id?: string
  initial_policies?: number | null
  population_unit?: string
  periods?: LifeYear[]
  maturity_benefit_per_survivor?: number | string | null
  curve?: Curve | null
  mortality_source_ref?: string
  lapse_source_ref?: string
  expense_source_ref?: string
  contract_scope_source_ref?: string
  homogeneous_closed_cohort_confirmed?: boolean
  annual_exclusive_probabilities_confirmed?: boolean
  start_premiums_expenses_end_benefits_confirmed?: boolean
  final_maturity_exits_all_survivors?: boolean
}

export interface LifeYear {
  source_ref?: string
  complete?: boolean
  year_index: number
  death_probability?: number | string | null
  lapse_probability?: number | string | null
  premium_per_opening_policy?: number | string | null
  expense_per_opening_policy?: number | string | null
  death_benefit_per_death?: number | string | null
  surrender_benefit_per_lapse?: number | string | null
}

export interface LineFact {
  basis: string
  complete?: boolean
  item: string
  value?: number | string | null
  status?: 'confirmed' | 'not_applicable'
}

export interface LinkedVoucher {
  link_id: number
  relation_type: string
  note: string
  direction: string
  voucher_id: number
  voucher_no: string
  voucher_date: string
  voucher_note: string
  total_debit: string
}

export interface LlmSettingsIn {
  base_url?: string
  model?: string
  api_key?: string | null
  enabled?: boolean
  timeout_seconds?: number
}

export interface LlmSettingsOut {
  base_url: string
  model: string
  has_api_key: boolean
  enabled: boolean
  timeout_seconds: number
}

export interface LogItemOut {
  id: number
  created_at: string
  action_type: string
  action_type_label: string
  action: string
  method: string
  path: string
  entity_id: string
  summary: string
  operator: string
  detail: string
  status_code: number
  duration_ms: number
  ip: string
}

export interface LogPageOut {
  items: LogItemOut[]
  total: number
  page: number
  page_size: number
  types: Record<string, string>
}

export interface LoginIn {
  username: string
  password: string
  tenant_id?: number | null
}

export interface LoginOut {
  token: string | null
  user: AuthUserOut | null
  need_tenant: boolean
  tenants: TenantBriefOut[]
}

export interface ManualConfirmation {
  document_ids: number[]
  reason: string
  token: string
}

export interface ManualReportIn {
  note?: string
}

export interface ManualResolution {
  reason: string
  expected_subscription: Record<string, unknown>
}

export interface ManualSelection {
  document_ids: number[]
  reason: string
}

export interface MeasurementIn {
  year: number
  measurement_date: string
  currency?: string
  unit?: 'yuan' | 'ten_thousand_yuan'
  kind: 'paa' | 'vfa' | 'poci' | 'stage3'
  paa?: PAA | null
  vfa?: VFA | null
  poci?: Credit | null
  stage3?: Credit | null
}

export interface MemberAddIn {
  username: string
  is_tenant_admin?: boolean
  password?: string | null
  display_name?: string | null
}

export interface MemberUpdateIn {
  is_tenant_admin: boolean
}

export interface MerchantAuthorizationOut {
  available: boolean
  enabled: boolean
  status: 'unlinked' | 'active' | 'reauthorize' | 'revoked'
  company: string
  merchant_tail: string
  products: string[]
  message: string
  attempt: string
  last_sync_at: string | null
  attempt_merchant_tail: string | null
  ownership_required: boolean | null
}

export interface MerchantAuthorizationStartOut {
  authorization_url: string
}

export interface MissingStepOut {
  step_no: number
  name: string
  approver_type: string
  approver_type_label: string
}

export interface MoneyOut {
  cash: number
  bank: number
  other: number
  total: number
}

export interface NoteEvidence {
  rule_id: string
  source_ref: string
  narrative?: string
  rows?: Record<string, unknown>[]
  complete?: boolean
}

export interface NotesInput {
  year: number
  listing_status?: 'unspecified' | 'nonlisted' | 'domestic_listed' | 'cross_listed' | 'early_adopter'
  consolidated?: boolean
  scope_complete?: boolean
  evidence?: NoteEvidence[]
}

export interface OfficialReportsOut {
  period: ReportPeriodOut
  balance_sheet: BalanceSheetOut
  income: StatementOut
  cashflow: StatementOut
}

export interface OperatorIn {
  expected_revision: number
  company_name?: string
  website_name?: string
  website_url?: string
  credit_code?: string
  registered_address?: string
  contact_email?: string
  contact_phone?: string
  icp_number?: string
  public_security_number?: string
  public_security_url?: string
  copyright?: string
}

export interface OpsSummaryOut {
  workflow_pending: number
  apply_pending: number
  apply_approved: number
  claim_pending: number
  claim_approved: number
  claim_paid: number
  customers: number
  employees: number
  attachments: number
  vouchers_missing_attachments: number
  contracts_active: number
  contracts_total: number
  tax_pending: number
  vouchers_total: number
}

export interface OrderIn {
  plan_code: string
  agreements?: Record<string, string>
  replacement_for?: string | null
  provider: 'alipay' | 'wechat' | 'stripe'
  idempotency_key: string
  accept_replace_period?: boolean
  quote_token: string
}

export interface OrgUnitCreate {
  name: string
  parent_id?: number | null
  note?: string
}

export interface OrgUnitOut {
  id: number
  parent_id: number | null
  name: string
  sort_no: number
  note: string
  employee_count: number
}

export interface OrgUnitUpdate {
  name?: string | null
  parent_id?: number | null
  note?: string | null
}

export interface Ownership {
  source_ref: string
  complete?: boolean
  owner_id: string
  child_id: string
  share: number | string
  investment_account: string
  investment_carrying: number | string
  recognized_goodwill?: number | string
  measurement_adjusted?: boolean
}

export interface OwnershipPeriod {
  source_ref: string
  complete?: boolean
  year: number
  period_from: string
  period_to: string
  ownership?: PeriodShare[]
  results: PeriodProfit[]
  profits_after_internal_eliminations?: boolean
  control_scope_reviewed?: boolean
}

export interface OwnershipTransaction {
  source_ref: string
  complete?: boolean
  key: string
  changed_on: string
  owner_id: string
  child_id: string
  share_before: number | string
  share_after: number | string
  consideration: number | string
  net_assets_at_change: number | string
  capital_reserve_available: number | string
  net_assets_trial: TrialLine[]
  counterparty_scope?: 'external' | 'within_group'
  control_retained?: boolean
  bundled_transaction?: boolean
  equity_movement_source_ref: string
  owner_equity_before?: TrialLine[]
  intraday_order?: number | null
  intraday_order_source_ref?: string
}

export interface PAA {
  source_ref?: string
  complete?: boolean
  group_id?: string
  coverage_start?: string | null
  coverage_end?: string | null
  period_start?: string | null
  period_end?: string | null
  longest_contract_months?: number | null
  approximation_basis?: string
  cashflow_volatility_not_significant?: boolean
  contract_scope_source_ref?: string
  opening_lrc_excluding_loss?: number | string | null
  opening_loss_component?: number | string | null
  premiums_received?: number | string | null
  acquisition_cash?: number | string | null
  opening_acquisition_asset?: number | string | null
  acquisition_policy?: 'capitalize' | 'expense'
  acquisition_amortization?: number | string | null
  financing_adjustment?: number | string | null
  financing_source_ref?: string
  investment_component?: number | string | null
  adjusted_premiums_total?: number | string | null
  revenue_method?: 'time' | 'expected_service'
  risk_periods?: RiskPeriod[]
  revenue_pattern_source_ref?: string
  loss_indicator?: boolean | null
  fulfilment_remaining?: number | string | null
  loss_assessment_source_ref?: string
  incurred_claims?: ClaimPayment[]
  claims_complete?: boolean
  claims_discount_exemption?: boolean
  claims_annual_rate?: number | string | null
  claims_rate_source_ref?: string
  claims_risk_adjustment?: number | string | null
  claims_ra_source_ref?: string
}

export interface PackSwitchIn {
  disabled: boolean
}

export interface Path {
  source_ref?: string
  complete?: boolean
  key: string
  probability: number | string
  payments?: Payment[]
}

export interface Payment {
  source_ref?: string
  complete?: boolean
  key: string
  paid_on: string
  amount: number | string
  recovery_cost?: number | string
}

export interface PeriodBridge {
  source_ref: string
  complete?: boolean
  event_key: string
  kind: 'acquisition' | 'disposal'
  entity_id: string
  owner_id: string
  period_from: string
  period_to: string
  adjusted_trial_source_ref: string
  opening_net_assets: number | string
  change_to_event: number | string
  event_net_assets: number | string
  change_after_event?: number | string | null
  ending_net_assets?: number | string | null
  asset_change_after_event?: number | string | null
  liability_change_after_event?: number | string | null
  deferred_tax_asset_change?: number | string | null
  deferred_tax_liability_change?: number | string | null
  cash_at_change: number | string
  goodwill_impairment?: number | string
  adjustments_source_ref: string
  gain_account?: string
  other_gain_in_same_account?: number | string
  comparative_restatement_source_ref?: string
}

export interface PeriodEvidence {
  basis: string
  complete?: boolean
  line_facts?: LineFact[]
  cash?: Cash | null
  equity?: Equity | null
  oci?: app__sector_statements__OCI | null
  eps?: app__sector_statements__EPS | null
  risks?: Risk[]
  credit_loss?: CreditLoss | null
  insurance_groups?: InsuranceGroup[]
  insurance_scope_complete?: boolean
}

export interface PeriodProfit {
  source_ref: string
  complete?: boolean
  entity_id: string
  net_profit: number | string
  oci: number | string
}

export interface PeriodShare {
  source_ref: string
  complete?: boolean
  owner_id: string
  child_id: string
  share: number | string
}

export interface PermissionActionOut {
  action: string
  label: string
}

export interface PermissionModuleOut {
  module: string
  label: string
  actions: PermissionActionOut[]
}

export interface PersonnelMetaOut {
  role_types: Record<string, string>
  party_types: Record<string, string>
}

export interface PlanIn {
  name: string
  max_users?: number
  price?: number | string
  billing_cycle?: string
  is_active?: boolean
  note?: string
  plan_limits?: PlanLimits | null
}

export interface PlanLimits {
  max_members?: number
  monthly_manual_vouchers?: number
  modules?: ('expense_apply' | 'expense' | 'contract' | 'tax')[] | null
}

export interface PlatformUserCreateIn {
  username: string
  password: string
  display_name?: string
  is_super_admin?: boolean
}

/** 平台管理:全局用户条目(跨租户)。 */
export interface PlatformUserOut {
  id: number
  username: string
  display_name: string
  is_super_admin: boolean
  is_active: boolean
  tenants: string[]
}

export interface PlatformUserUpdateIn {
  display_name?: string | null
  is_active?: boolean | null
  password?: string | null
}

export interface PositionIn {
  org_unit_id?: number | null
  role_type?: string
  position?: string
}

export interface PositionOut {
  id: number
  org_unit_id: number | null
  org_unit_name: string
  role_type: string
  position: string
}

export interface PresetApplyOut {
  updated: number
  total: number
}

export interface PresetIn {
  org_unit_id?: number | null
  position?: string
  emp_role_type?: string
  role_id: number
  note?: string
}

export interface PresetResolveOut {
  role_ids: number[]
}

export interface PrivacyDecisionIn {
  action: string
  reason: string
  identity_verified?: boolean
  archive_return_confirmed?: boolean
  no_legal_hold?: boolean
  confirmed?: boolean
}

export interface PrivacyRequestIn {
  scope: string
  reason: string
  confirmed?: boolean
}

export interface ProbeIn {
  expected_revision: number
}

export interface ProfitFacts {
  source_ref: string
  complete?: boolean
  discontinued_profit: number | string
  line_details?: Record<string, number | string>
  oci?: app__consolidated_statements__OCI | null
  eps?: app__consolidated_statements__EPS | null
}

export interface ProposalSelection {
  document_ids: number[]
  tax_choices?: Record<string, 'gross' | 'deduct'>
  confirmed_date?: string | null
  gross_expense_confirmed?: boolean
  business_context?: string
}

export interface PublishIn {
  expected_revision: number
  title: string
  content: string
  publish?: boolean
  confirmed_review?: boolean
}

export interface QuoteIn {
  plan_code: string
}

export interface RankItem {
  ident: string
  amount?: number | string | null
  denominator?: number | string | null
  opening_amount?: number | string | null
  opening_denominator?: number | string | null
  source_ref?: string
}

export interface RankedGroup {
  key: 'equity_cost' | 'equity_market' | 'nonequity_scale' | 'managed_plan' | 'single_client' | 'collateral_stock'
  items?: RankItem[]
  complete?: boolean
  source_ref?: string
}

export interface ReconcileApply {
  document_ids: number[]
  token: string
  claim_id?: number | null
  expected_prepare_advance?: boolean | null
}

export interface RecoveryIn {
  tenant_id: number
  reason: string
  display_name?: string | null
  member_active?: boolean | null
  is_tenant_admin?: boolean | null
  global_active?: boolean | null
  acknowledge_all_tenants?: boolean
  send_reset?: boolean
}

export interface RedInvoiceRequest {
  outer_apply_id: string
}

export interface RefundDecision {
  action: string
  reason?: string
  confirm_full_refund?: boolean
}

export interface RefundIn {
  reason: string
  termination_date?: string | null
  quote_digest: string
  request_key: string
}

export interface RegenerateIn {
  deletion_event_id: string
  reason: string
  confirmed: boolean
}

export interface RegisterIn {
  tenant_name: string
  username: string
  password: string
  display_name?: string
}

export interface RegulatoryIn {
  year: number
  sector: 'bank' | 'securities' | 'insurance'
  unit?: string
  current?: RegulatoryPeriod
  previous?: RegulatoryPeriod
  ranked_groups?: RankedGroup[]
  scope?: 'unconfirmed' | 'solo' | 'parent' | 'approved_consolidated'
  scope_source_ref?: string
  securities_businesses?: ('brokerage' | 'underwriting' | 'proprietary' | 'asset_management' | 'other')[]
  securities_businesses_source_ref?: string
  bank_class?: 'unconfirmed' | 'first' | 'second' | 'third'
  bank_class_source_ref?: string
  special_rules_reviewed?: boolean
  special_rules_source_ref?: string
}

export interface RegulatoryPeriod {
  as_of?: string | null
  facts?: Fact[]
  risk_rating?: 'A' | 'B' | 'C' | 'D' | null
  rating_source_ref?: string
  rating_as_of?: string | null
  ledger_scope_confirmed?: boolean
  source_ref?: string
}

export interface RelatedAttachmentOut {
  id: number
  voucher_id: number | null
  expense_application_id: number | null
  expense_claim_id: number | null
  contract_id: number | null
  tax_filing_id: number | null
  kind: string
  original_name: string
  mime_type: string
  size_bytes: number
  uploaded_at: string
  source: string
  source_label: string
}

export interface RelationsSelection {
  document_ids: number[]
}

export interface RemoteSettings {
  mode?: string
  endpoint?: string
  directory?: string
  region?: string
  bucket?: string
  host?: string
  port?: number
  host_key_sha256?: string
  ca_pem?: string
  allow_private?: boolean
}

export interface ReportPeriodOut {
  label: string
  report_type: string
  start: string
  end: string
}

export interface RequestIn {
  email: string
  purpose: string
  tenant_name?: string
  display_name?: string
  agreements?: Record<string, string>
}

export interface ResetPwIn {
  new_password: string
}

export interface RestatedSnapshot {
  source_ref: string
  complete?: boolean
  point: 'comparative_opening' | 'comparative_closing' | 'current_closing'
  income_included_from: string
  income_included_to: string
  original: ComplexConsolidationIn
  restated: ComplexConsolidationIn
  ultimate_controller_entities?: GroupEntity[]
  ultimate_controller_group?: ComplexConsolidationIn | null
  capital_reserve_available: number | string
}

export interface RetainedChange {
  source_ref: string
  complete?: boolean
  local_change: number | string
  transaction_rate: number | string
}

export interface RetentionPolicyIn {
  enabled: boolean
  confirmed?: boolean
  expected_revision?: number | null
  reason?: string | null
  business_days?: number | null
  backup_days?: number | null
  security_log_days?: number | null
  email_challenge_days?: number | null
  response_workdays?: number | null
}

export interface RetireLegacyIn {
  expected_revision: number
}

export interface ReversalConfirmation {
  preview_token: string
  confirmed_full_reversal: boolean
}

export interface ReverseStress {
  source_ref?: string
  complete?: boolean
  actual_loss_per_unit?: number | string | null
  core_loss_per_unit?: number | string | null
  minimum_increase_per_unit?: number | string | null
  linear_valid_to?: number | string | null
}

export interface ReviewContinueIn {
  fingerprint: string
  confirmed_posting?: boolean
}

export interface ReviewDecisionIn {
  instance_id: number
  approved: boolean
  fingerprint?: string
  confirmed_sales_treatment?: boolean
  confirmed_customer?: boolean
  customer_stamp?: string
  comment?: string
  continue_after_review?: boolean
  confirmed_posting?: boolean
}

export interface ReviewIn {
  fingerprint: string
  decision: 'submit' | 'accept' | 'reject'
  responsibility: string
  evidence: string
  listing_status?: 'unspecified' | 'nonlisted' | 'domestic_listed' | 'cross_listed' | 'early_adopter'
  notes_workspace_id?: number | null
}

export interface ReviewRequestIn {
  employee_id?: number | null
}

export interface Risk {
  basis: string
  complete?: boolean
  key: 'credit' | 'liquidity' | 'market' | 'fair_value' | 'impairment'
  conclusion: string
}

export interface RiskLine {
  source_ref?: string
  complete?: boolean
  s05_line?: string
  factor_mode?: 'catalog' | 'verified_custom'
  asset_category?: string
  bank_type?: 'unconfirmed' | 'large_state' | 'policy' | 'joint_stock' | 'city' | 'rural' | 'foreign_A_or_above' | 'other'
  bank_capital_ratio?: number | string | null
  rating?: string
  modified_duration?: number | string | null
  characteristic_sum?: number | string | null
  characteristic_source_ref?: string
  default_rule_applicability_confirmed?: boolean
  ident: string
  risk: 'market' | 'credit' | 'insurance'
  exposure?: number | string | null
  factor?: number | string | null
  factor_effective_from?: string | null
  factor_source_ref?: string
}

export interface RiskOutcome {
  source_ref?: string
  complete?: boolean
  key: string
  probability: number | string
  loss_present_value: number | string
}

export interface RiskPeriod {
  source_ref?: string
  complete?: boolean
  starts_on: string
  ends_on: string
  weight: number | string
}

export interface RoleIn {
  name: string
  note?: string
  perms?: string[]
}

export interface RoleOut {
  id: number
  name: string
  note: string
  is_system: boolean
  perms: string[]
}

export interface RuleIn {
  name: string
  signal: string
  role: 'buyer' | 'seller' | 'neutral'
  event: string
  lines: TemplateLine[]
  rationale: string
}

export interface Scenario {
  source_ref?: string
  complete?: boolean
  key: string
  probability: number | string
  flows?: CashFlow[]
}

export interface SealMeta {
  configured: boolean
  updated_at: string | null
}

export interface SealUpdateOut {
  configured: boolean
  kind: string
}

export interface SectorStatementsIn {
  year: number
  sector?: 'bank' | 'securities' | 'insurance' | null
  current: PeriodEvidence
  comparative: PeriodEvidence
}

export interface ServiceSchedule {
  voucher_no: string
  expense_id: number
  amount: number | string
  first: string
  last: string
}

export interface SettlementConfirmation {
  origin_no: string
  line_no?: number | null
  kind: '分次付款' | '分次收款' | '预付退款' | '预收退款' | '预付结转' | '差额结算'
  document_ids: number[]
  token: string
}

export interface SettlementRequest {
  origin_no: string
  line_no?: number | null
  kind: '分次付款' | '分次收款' | '预付退款' | '预收退款' | '预付结转' | '差额结算'
  document_ids: number[]
}

export interface SetupIn {
  username: string
  password: string
  display_name?: string
}

export interface SplitReview {
  decision: 'verify' | 'revoke'
  review_token: string
  evidence_checked?: boolean
}

export interface StartIn {
  plan_code: string
  quote_token: string
  agreements: Record<string, string>
  confirmed?: boolean
}

export interface StarterIn {
  revision: string
  jobs: string[]
}

export interface StatementOut {
  rows: StatementRowOut[]
  col1_label: string
  col2_label: string
}

/** 利润表 / 现金流量表的行。line 为空表示分组标题行。 */
export interface StatementRowOut {
  label: string
  line: number | null
  style: string
  indent: number | null
  col1: number | null
  col2: number | null
}

export interface StatementsIn {
  current: ConsolidationIn
  comparative?: ConsolidationIn | null
  cash_current?: CashPeriod | null
  cash_comparative?: CashPeriod | null
  equity_current?: EquityPeriod | null
  equity_comparative?: EquityPeriod | null
  profit_current?: ProfitFacts | null
  profit_comparative?: ProfitFacts | null
  nonfinancial_group?: boolean
  listing_status?: 'unspecified' | 'cross_listed' | 'domestic_listed' | 'nonlisted' | 'early_adopter'
}

export interface StepIn {
  name?: string
  approver_type?: string
  approver_employee_id?: number | null
  approver_role?: string
}

export interface StepOut {
  name: string
  approver_type: string
  approver_employee_id: number | null
  approver_role: string
  id: number
  step_no: number
  approver_name: string
}

export interface StressScenario {
  source_ref?: string
  complete?: boolean
  forecast_date?: string | null
  key: string
  kind: 'base' | 'required' | 'own'
  actual_capital?: number | string | null
  core_capital?: number | string | null
  minimum_capital?: number | string | null
  actual_delta?: number | string | null
  core_delta?: number | string | null
  minimum_delta?: number | string | null
  shock_description?: string
  management_action?: boolean
  management_action_source_ref?: string
}

export interface StripeCheckoutDocumentsIn {
  invoice_creation: boolean
  expected_revision: number
  confirmed: boolean
}

export interface StripeHeadOfficeIn {
  country: string
  line1: string
  city: string
  state?: string
  postal_code?: string
  use_operator_address?: boolean
  confirmed: boolean
}

export interface StripeInvoicePreviewIn {
  price_id: string
  customer_id: string
  subscription_id?: string | null
}

export interface StripeManagedPriceIn {
  plan_code: string
  expected_revision: number
  confirmed: boolean
}

export interface StripePriceMappingIn {
  plan_code: string
  price_id?: string | null
  expected_revision: number
}

export interface StripeTaxCheckIn {
  seller_country: string
  registration_country: string
  registration_id: string
  tax_code: string
  tax_behavior: 'inclusive' | 'exclusive'
  registration_state?: string | null
  registration_type?: 'state_sales_tax' | 'home_rule_tax' | null
  city_jurisdiction?: string | null
}

export interface SubAccountCreate {
  name: string
  note?: string
  code?: string
}

/** 二级科目 Excel 导入结果。 */
export interface SubAccountImportOut {
  created: number
  skipped: number
  errors: number
  messages: string[]
}

export interface SubAccountOut {
  id: number
  account_id: number
  code: string
  name: string
  note: string
  is_active: boolean
  sort_no: number
}

export interface SubAccountUpdate {
  name?: string | null
  note?: string | null
  is_active?: boolean | null
}

export interface SubscriptionTaxIn {
  basis: string
  confirmed: boolean
}

export interface SuccessOut {
  success: boolean
}

export interface SuperAdminIn {
  is_super_admin: boolean
}

export interface SwitchTenantIn {
  tenant_id: number
}

export interface TaskAction {
  comment?: string
  confirmed_correction?: boolean
  confirmed_paid_order?: boolean
  correction_fingerprint?: string
}

export interface TaskOut {
  id: number
  instance_id: number
  step_no: number
  step_name: string
  approver_employee_id: number | null
  approver_name: string
  result: string
  comment: string
  acted_at: string | null
}

export interface TaskReassign {
  employee_id?: number | null
}

export interface TaxAccelItem {
  line_no: string
  orig_value?: number | string
  book_dep?: number | string
  tax_normal?: number | string
  accel_dep?: number | string
  reduce_amount?: number | string
}

/** 按年批量保存资产加速折旧优惠录入(本年累计)。 */
export interface TaxAccelSave {
  year: number
  items?: TaxAccelItem[]
}

export interface TaxAdMediaItem {
  line_no: string
  amount?: number | string
}

export interface TaxAdMediaSave {
  report_year: number
  items?: TaxAdMediaItem[]
}

export interface TaxAdjustmentItem {
  line_no: string
  book_amount?: number | string
  tax_amount?: number | string
  add_amount?: number | string
  reduce_amount?: number | string
  note?: string
}

/** 按年批量保存纳税调整明细录入(仅保存明细行,小计/合计由系统计算)。 */
export interface TaxAdjustmentSave {
  year: number
  items?: TaxAdjustmentItem[]
}

export interface TaxAuditIssueOut {
  code: string
  level: string
  title: string
  message: string
  amount: number
  related: string[]
}

export interface TaxAuditOut {
  personal_income: Record<string, unknown>
  contract_stamp: Record<string, unknown>
  as_of: string
  tax_payable_total: number
  tax_payable_subaccounts: TaxPayableSubaccountOut[]
  issues: TaxAuditIssueOut[]
  filings: TaxFilingAuditOut[]
}

export interface TaxDepreciationItem {
  line_no: string
  orig_value?: number | string
  book_dep?: number | string
  tax_basis?: number | string
  tax_dep?: number | string
}

/** 按年批量保存资产折旧摊销明细录入。 */
export interface TaxDepreciationSave {
  report_year: number
  items?: TaxDepreciationItem[]
}

export interface TaxFilingAuditOut {
  income_comparison: Record<string, unknown> | null
  tax_item: string
  unclassified_credit: number
  other_tax_item_credits: Record<string, number>
  filing_id: number
  tax_type: string
  tax_type_label: string
  period: string
  status: string
  tax_amount: number
  paid_amount: number
  payment_evidence: Record<string, unknown>[]
  comparison_status: string
  group_tax_amount: number
  group_filing_ids: number[]
  comparison_basis: string
  expected_sub_account: string | null
  account_balance: number | null
  current_balance: number
  issues: Record<string, unknown>[]
}

export interface TaxFilingIn {
  tax_type: string
  tax_item?: string
  taxpayer_type?: string
  period: string
  period_start?: string | null
  period_end?: string | null
  tax_basis?: number | string
  tax_amount?: number | string
  paid_amount?: number | string
  filed_date?: string | null
  status?: string
  note?: string
}

export interface TaxFilingOut {
  tax_item: string
  id: number
  tax_type: string
  taxpayer_type: string
  period: string
  period_start: string | null
  period_end: string | null
  tax_basis: string
  tax_amount: string
  paid_amount: string
  filed_date: string | null
  status: string
  workflow_instance_id: number | null
  note: string
  created_at: string
  attachments: AttachmentOut[]
}

export interface TaxLossItem {
  line_no: string
  loss_amount?: number | string
  pending_amount?: number | string
  offset_amount?: number | string
}

/** 按年批量保存弥补亏损明细录入(行1..11)。 */
export interface TaxLossSave {
  report_year: number
  items?: TaxLossItem[]
}

export interface TaxPayableSubaccountOut {
  sub_account: string
  debit: number
  credit: number
  balance: number
}

export interface TaxPreferenceItem {
  code: string
  amount?: number | string
}

/** 按年批量保存税收优惠事项金额。 */
export interface TaxPreferenceSave {
  report_year: number
  items?: TaxPreferenceItem[]
}

export interface TaxRdItem {
  line_no: string
  amount?: number | string
}

/** 按年批量保存研发费用加计扣除录入(行50为加计比例)。 */
export interface TaxRdSave {
  report_year: number
  items?: TaxRdItem[]
}

export interface TaxSalaryItem {
  line_no: string
  book_amount?: number | string
  actual_amount?: number | string
  prev_carry?: number | string
  tax_amount?: number | string
}

export interface TaxSalarySave {
  report_year: number
  items?: TaxSalaryItem[]
}

export interface TemplateLine {
  side: 'debit' | 'credit'
  account_code: string
  amount_basis?: 'net' | 'tax' | 'gross' | 'manual'
  sub_account_name?: string
  note?: string
}

/** 登录选租户时供选择的租户条目。 */
export interface TenantBriefOut {
  id: number
  name: string
  code: string
  is_tenant_admin: boolean
}

export interface TenantCreateIn {
  name: string
  code?: string
  note?: string
  plan?: string
  admin_username?: string | null
  admin_password?: string | null
  admin_display_name?: string | null
}

/** 平台管理:租户成员条目。 */
export interface TenantMemberOut {
  id: number
  user_id: number
  username: string
  display_name: string
  is_tenant_admin: boolean
  is_active: boolean
  is_platform_operator: boolean
  member_active: boolean
  global_active: boolean
  affected_tenants: string[]
}

/** 平台管理:租户条目(含订阅)。 */
export interface TenantOut {
  id: number
  name: string
  code: string
  is_active: boolean
  note: string
  created_at: string | null
  member_count: number
  plan: string
  status: string
  expires_at: string
  max_users: number
}

export interface TenantUpdateIn {
  name?: string | null
  note?: string | null
  is_active?: boolean | null
  plan?: string | null
  status?: string | null
  expires_at?: string | null
  max_users?: number | null
}

export interface TestResult {
  ok: boolean
  message: string
}

export interface TransactionReviewIn {
  confirmed_sales_treatment?: boolean
  confirmed_customer?: boolean
  customer_stamp?: string
}

export interface TrendPointOut {
  month: string
  revenue: number
  net_profit: number
}

export interface TrialBalanceOut {
  rows: TrialBalanceRowOut[]
  total_debit: number
  total_credit: number
  balanced: boolean
}

export interface TrialBalanceRowOut {
  code: string
  name: string
  category: string
  direction: string
  debit: number
  credit: number
  balance: number
}

export interface TrialLine {
  account_name: string
  category: 'asset' | 'liability' | 'equity' | 'profit' | 'cost'
  closing: number | string
  movement?: number | string
  source_ref: string
}

export interface Unit {
  source_ref?: string
  complete?: boolean
  key: string
  period: 'current' | 'future'
  units: number | string
}

export interface UploadSelection {
  document_ids: number[]
  include_related?: boolean
}

export interface UserCreate {
  username: string
  password: string
  display_name?: string
  employee_id?: number | null
  job_name?: string | null
  preset_role_ids?: number[] | null
  role_ids?: number[]
}

export interface UserOut {
  email: string | null
  email_verified: boolean
  profile_locked: boolean
  id: number
  username: string
  display_name: string
  employee_id: number | null
  is_super_admin: boolean
  is_tenant_admin: boolean
  is_active: boolean
  role_ids: number[]
  role_names: string[]
  created_at: string | null
}

export interface UserUpdate {
  display_name?: string | null
  employee_id?: number | null
  is_active?: boolean | null
  job_name?: string | null
  preset_role_ids?: number[] | null
  role_ids?: number[] | null
}

export interface VFA {
  source_ref?: string
  complete?: boolean
  group_id?: string
  underlying_identified?: boolean
  policyholder_substantial_returns?: boolean
  benefits_substantially_vary?: boolean
  scope_source_ref?: string
  is_reinsurance?: boolean
  opening_csm?: number | string | null
  opening_loss?: number | string | null
  additions?: number | string | null
  fx?: number | string | null
  underlying_opening?: number | string | null
  underlying_closing?: number | string | null
  entity_share_opening?: number | string | null
  entity_share_closing?: number | string | null
  share_change_source_ref?: string
  entity_distributions?: number | string | null
  entity_injections?: number | string | null
  future_service_adverse_change?: number | string | null
  future_service_source_ref?: string
  closing_nonunderlying_fulfilment?: number | string | null
  risk_mitigation_elected?: boolean
  eligible_financial_change?: number | string | null
  mitigation_to_profit?: number | string | null
  written_risk_strategy?: boolean
  economic_offset?: boolean
  credit_risk_not_dominant?: boolean
  mitigation_source_ref?: string
  loss_service_allocation?: number | string | null
  loss_risk_release?: number | string | null
  loss_finance_allocation?: number | string | null
  loss_allocation_source_ref?: string
  units?: Unit[]
}

export interface ValuationIn {
  year: number
  measurement_date: string
  assumptions_as_of?: string | null
  currency?: string
  unit?: 'yuan' | 'ten_thousand_yuan'
  kind: 'insurance_initial' | 'insurance_csm' | 'ecl' | 'dcf' | 'life_cohort'
  insurance_initial?: InsuranceInitial | null
  insurance_csm?: CSM | null
  ecl?: ECL | null
  dcf?: DCF | null
  life_cohort?: LifeCohort | null
}

export interface VatReview {
  year: number
  month: number
  output?: number | string | null
  input?: number | string | null
  transfer?: number | string | null
  simple?: number | string | null
  opening?: number | string | null
}

/** 凭证侧反查:该凭证关联的合同简要。link_id 用于解除关联。 */
export interface VoucherContractBrief {
  link_id: number
  contract_id: number
  contract_no: string
  name: string
  amount: string
  note: string
}

export interface VoucherCreate {
  voucher_no?: string
  voucher_date: string
  note?: string
  customer_id?: number | null
  status?: string
  required_attachment_kinds?: string[]
  bank_receipt_waived?: boolean
  entries: EntryIn[]
}

export interface VoucherDetail {
  transaction_review_href: string | null
  id: number
  voucher_no: string
  voucher_date: string
  note: string
  customer_id: number | null
  customer: CustomerBrief | null
  total_debit: string
  total_credit: string
  status: string
  bank_transaction: boolean
  required_attachment_kinds: string[]
  configured_required_attachment_kinds: string[]
  bank_receipt_waived: boolean
  missing_attachment_kinds: string[]
  workflow_instance_id: number | null
  created_at: string
  entries: EntryOut[]
  attachments: AttachmentOut[]
  related_attachments: RelatedAttachmentOut[]
  attachment_kind_counts: Record<string, number>
  attachment_source_counts: Record<string, number>
  attachment_kind_source_counts: Record<string, Record<string, number>>
  links: LinkedVoucher[]
}

export interface VoucherLinkCreate {
  target_id: number
  relation_type?: string
  note?: string
}

export interface VoucherListItem {
  transaction_review_href: string | null
  id: number
  voucher_no: string
  voucher_date: string
  note: string
  customer_id: number | null
  customer_name: string
  total_debit: string
  total_credit: string
  status: string
  bank_transaction: boolean
  required_attachment_kinds: string[]
  missing_attachment_kinds: string[]
  workflow_instance_id: number | null
  entry_count: number
  attachment_count: number
  attachment_kind_counts: Record<string, number>
  attachment_source_counts: Record<string, number>
  attachment_kind_source_counts: Record<string, Record<string, number>>
  link_count: number
  contract_link_count: number
}

export interface VoucherPage {
  items: VoucherListItem[]
  total: number
  page: number
  page_size: number
}

export interface VoucherRevisionIn {
  target: VoucherCreate
  attachment_ids?: number[] | null
  staged_file_ids?: string[]
  reason: string
}

export interface WorkflowDefIn {
  name: string
  biz_type?: string
  note?: string
  is_active?: boolean
  steps: StepIn[]
}

export interface WorkflowDefOut {
  id: number
  name: string
  biz_type: string
  note: string
  is_active: boolean
  steps: StepOut[]
  source_label: string
  instance_ids: number[]
  pending_instances: number
  redundant_system_of: number | null
}

export interface WorkflowMetaOut {
  approver_types: Record<string, string>
  biz_types: Record<string, string>
  status: Record<string, string>
}

export interface WorkspaceIn {
  title: string
  kind: 'statutory_notes' | 'sector_statements' | 'complex_consolidation' | 'complex_statements' | 'valuation' | 'regulatory' | 'insurance_regulatory' | 'advanced_measurement' | 'regulatory_details' | 'bank_disclosures'
  year: number
  payload: Record<string, unknown>
  synthetic?: boolean
}

export interface WorkspaceUpdate {
  title: string
  kind: 'statutory_notes' | 'sector_statements' | 'complex_consolidation' | 'complex_statements' | 'valuation' | 'regulatory' | 'insurance_regulatory' | 'advanced_measurement' | 'regulatory_details' | 'bank_disclosures'
  year: number
  payload: Record<string, unknown>
  synthetic?: boolean
  expected_revision: number
}

export interface app__consolidated_statements__CashLine {
  item: string
  amount: number | string
  source_ref: string
}

export interface app__consolidated_statements__EPS {
  source_ref: string
  complete?: boolean
  applicable: boolean
  ordinary_weighted_shares?: number | string | null
  preferred_dividends?: number | string | null
  potential_dilution?: boolean | null
  diluted_weighted_shares?: number | string | null
  dilution_profit_adjustment?: number | string | null
}

export interface app__consolidated_statements__OCI {
  source_ref: string
  complete?: boolean
  parent_nonreclassifiable?: Record<string, number | string>
  parent_reclassifiable?: Record<string, number | string>
  minority: number | string
}

export interface app__sector_statements__CashLine {
  basis: string
  complete?: boolean
  item: string
  amount: number | string
}

export interface app__sector_statements__EPS {
  basis: string
  complete?: boolean
  applicable: boolean
  ordinary_weighted_shares?: number | string | null
  preferred_dividends?: number | string | null
  dilution_applicable?: boolean | null
  diluted_weighted_shares?: number | string | null
  dilution_profit_adjustment?: number | string | null
}

export interface app__sector_statements__OCI {
  basis: string
  complete?: boolean
  nonreclassifiable: number | string
  reclassifiable: number | string
  tax_effect: number | string
  reclassification: number | string
}
