import AnnualEntries from './AnnualEntries'
import { AnnualAmount, EditorAmount, type AnnualEvidence } from './AnnualAmount'
import VatReview from './VatReview'
import { useEffect, useState, useCallback, useRef } from 'react'
import {
  Table, Tag, Button, Space, Modal, Form, Input, Select, InputNumber, DatePicker,
  Tooltip, Popconfirm, message, Tabs, Card, Divider, Alert, Segmented, Collapse, Checkbox,
} from 'antd'
import { PlusOutlined, DownloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { http, Attachment, formatYuan, withToken } from '../api'
import AttachmentEditor from '../components/AttachmentEditor'
import AttachmentPreview from '../components/AttachmentPreview'
import PersonalIncomeReview, {type PersonalIncomeDraft, type ReviewData} from '../components/PersonalIncomeReview'

interface TaxFiling {
  id: number; tax_item: string; tax_type: string; taxpayer_type: string; period: string
  period_start: string | null; period_end: string | null
  tax_basis: number | string; tax_amount: number | string; paid_amount: number | string
  filed_date: string | null; status: string; note: string; attachments: Attachment[]
  workflow_instance_id: number | null
}
interface TaxAuditIssue { code: string; level: string; title: string; message: string; amount: number; related: string[] }
interface TaxSubBalance { sub_account: string; debit: number; credit: number; balance: number }
interface TaxFilingAudit {
  tax_item: string; other_tax_item_credits: Record<string,number>; unclassified_credit: number
  filing_id: number; tax_type: string; tax_type_label: string; period: string; status: string
  tax_amount: number; paid_amount: number; expected_sub_account: string | null
  payment_evidence?: {voucher_id:number;voucher_no:string;date:string;tax_amount:number;late_fee_amount:number;bank_amount:number;basis:string}[]; comparison_status: string; group_tax_amount: number; group_filing_ids: number[]; comparison_basis: string
  account_balance: number | null; current_balance: number
  income_comparison?: {expected_income?: number | null; expected_tax?: number | null; formula?: string; scope?: string}
  issues: { code: string; level: string; message: string }[]
}
interface ContractStampRow {
  contract_id:number;contract_no:string;name:string;sign_date:string|null;tax_item:string
  estimated_tax:number|null;book_tax:number|null;calculation_ready:boolean;formula:string;relief:string
  filing_ids:number[];filing_scope:string;link_method:string;vouchers:{voucher_id:number;voucher_no:string;amount:number}[]
  issues:{code:string;level:string;message:string}[]
}
interface TaxAudit {
  personal_income: ReviewData
  contract_stamp: {contracts:ContractStampRow[];filing_comparisons?:{tax_item:string;period_start:string;period_end:string;expected_tax:number;filed_tax:number;status:string;basis:string}[]}
  as_of: string; tax_payable_total: number
  tax_payable_subaccounts: TaxSubBalance[]
  issues: TaxAuditIssue[]
  filings: TaxFilingAudit[]
}
interface Meta { stamp_items?: string[]; iit_items?: string[]; tax_type: Record<string, string>; taxpayer_type: Record<string, string>; status: Record<string, string>; approval_enabled?: boolean }
interface CitRow extends AnnualEvidence { line_no: string; label: string; amount: number; level: number; category?: string }
interface A104Row { line_no: string; label: string; sell: number; admin: number; fin: number }
interface A105Row extends OverrideRow {
  line_no: string; label: string; level: number; editable: boolean
  book: number; tax: number; add: number; reduce: number
}
interface A106Row {
  line_no: string; item: string; occur_year: number | null
  loss: number; pending: number; offset: number; carry: number; editable: boolean
}
interface A105080Row {
  line_no: string; item: string; level: number; editable: boolean
  orig: number; book_dep: number; tax_basis: number; tax_dep: number; adjust: number
}
interface A107Row {
  line_no: string; item: string; amount: number; level: number; editable: boolean
}
interface A105050Row extends OverrideRow {
  line_no: string; item: string; level: number; editable: boolean
  book: number; actual: number; prev: number; tax: number; adjust: number; carry: number
}
interface A105060Row extends OverrideRow { line_no: string; item: string; amount: number; editable: boolean }
interface A201020Row {
  line_no: string; item: string; level: number; editable: boolean
  orig: number; book: number; normal: number; accel: number; reduce: number; benefit: number
}
interface PrefRow {
  category: string; category_label: string; code: string; name: string
  amount: number; editable: boolean
}
interface SmCheckItem { name: string; value: number | string; limit: number | string; unit: string; ok: boolean }
interface SmallMicroCheck { mode: string; effective: boolean; qualified: boolean; checks: SmCheckItem[]; reasons: string[] }
interface TaxpayerCheck { sales_12m: number; limit: number; should_be: string; current: string; mismatch: boolean; reason: string }
interface Reconcile { annual_taxable: number; q4_prepay_profit: number; diff: number; note: string }
interface ReportChecks { small_micro: SmallMicroCheck; taxpayer: TaxpayerCheck; reconcile?: Reconcile }
interface AnnualPreview {
  rows: CitRow[]; schedules: Schedules; checks: ReportChecks
  warnings: string[]; source_url: string; preview_token: string
}
interface Schedules { A101010: CitRow[]; A102010: CitRow[]; A104000: A104Row[] }

const STATUS_COLOR: Record<string, string> = { pending: 'default', filed: 'processing', paid: 'success' }
const D = (v: string | null | undefined) => (v ? dayjs(v) : undefined)
const opts = (m: Record<string, string>) => Object.entries(m).map(([value, label]) => ({ value, label }))

export default function Tax() {
  const [meta, setMeta] = useState<Meta | null>(null)
  const [activeTab, setActiveTab] = useState('filings')
  const [filingsRevision, setFilingsRevision] = useState(0)
  useEffect(() => { http.get<Meta>('/tax/meta').then((r) => setMeta(r.data)) }, [])
  if (!meta) return null
  return (
    <div className="content-card">
      <Tabs activeKey={activeTab} onChange={setActiveTab} items={[
        { key: 'filings', label: '税务申报记录', children: <Filings meta={meta} revision={filingsRevision} /> },
        { key: 'vat-review', label: '一般纳税人增值税核对', children: <VatReview /> },
        { key: 'report', label: '应纳税报表', children: <TaxReports onCreated={() => {
          setFilingsRevision((value) => value + 1); setActiveTab('filings')
        }} /> },
      ]} />
    </div>
  )
}

function Filings({ meta, revision }: { meta: Meta; revision: number }) {
  const [rows, setRows] = useState<TaxFiling[]>([])
  const [statusFilter, setStatusFilter] = useState(new URLSearchParams(window.location.search).get('status') || 'all')
  const [loading, setLoading] = useState(false)
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState<TaxFiling | null>(null)
  const [draftId, setDraftId] = useState<number | null>(null)
  const [existingAtt, setExistingAtt] = useState<Attachment[]>([])
  const [attView, setAttView] = useState<TaxFiling | null>(null)   // 查看某记录附件列表
  const [previewing, setPreviewing] = useState<Attachment | null>(null)
  const [audit, setAudit] = useState<TaxAudit | null>(null)
  const [auditError, setAuditError] = useState('')
  const [personalRevision, setPersonalRevision] = useState(0)
  const [form] = Form.useForm()
  const selectedTaxType = Form.useWatch('tax_type', form)

  const load = useCallback(() => {
    setLoading(true)
    http.get<TaxFiling[]>('/tax/filings').then((r) => setRows(r.data)).finally(() => setLoading(false))
    setAuditError('')
    http.get<TaxAudit>('/tax/audit').then((r) => setAudit(r.data)).catch(() => {setAudit(null); setAuditError('联动审查暂未加载成功，请刷新页面重试；当前不能视为核对通过。')})
  }, [])
  useEffect(() => { load() }, [load, revision])

  const openEdit = (f: TaxFiling | null) => {
    setEditing(f); setDraftId(null); form.resetFields()
    setExistingAtt(f ? f.attachments : [])
    if (f) form.setFieldsValue({
      ...f, tax_basis: Number(f.tax_basis), tax_amount: Number(f.tax_amount), paid_amount: Number(f.paid_amount),
      period_start: D(f.period_start), period_end: D(f.period_end), filed_date: D(f.filed_date),
    })
    else form.setFieldsValue({ tax_type: 'stamp', taxpayer_type: 'enterprise', status: 'pending', tax_basis: 0, tax_amount: 0, paid_amount: 0 })
    setOpen(true)
  }
  const copyNew = (f: TaxFiling) => {
    openEdit(null)
    form.setFieldsValue({
      tax_type: f.tax_type, tax_item: f.tax_item, taxpayer_type: f.taxpayer_type,
      period: f.period, tax_basis: Number(f.tax_basis), tax_amount: Number(f.tax_amount),
      paid_amount: 0, status: 'pending', note: f.note,
    })
  }
  const bringIncomeDraft = (candidate: PersonalIncomeDraft) => {
    openEdit(null)
    form.setFieldsValue({...candidate, tax_type: 'iit', taxpayer_type: 'individual', status: 'pending',
      tax_basis: Number(candidate.tax_basis), tax_amount: Number(candidate.tax_amount), paid_amount: 0,
      period_start: D(candidate.period_start), period_end: D(candidate.period_end), filed_date: undefined})
    message.info('已带入未保存申报，请核对个人、所得项目、收入与所属期后再保存。')
  }
  const _payload = (v: Record<string, unknown>) => ({
    ...v, tax_item: v.tax_type === 'stamp' || v.tax_type === 'iit' ? v.tax_item || '' : '',
    period_start: v.period_start ? (v.period_start as dayjs.Dayjs).format('YYYY-MM-DD') : null,
    period_end: v.period_end ? (v.period_end as dayjs.Dayjs).format('YYYY-MM-DD') : null,
    filed_date: v.filed_date ? (v.filed_date as dayjs.Dayjs).format('YYYY-MM-DD') : null,
  })
  const ensureOwner = async (): Promise<number | null> => {
    if (editing) return editing.id
    if (draftId) return draftId
    try {
      const v = await form.validateFields()
      const r = await http.post<TaxFiling>('/tax/filings', _payload(v))
      setDraftId(r.data.id); load(); setPersonalRevision(value => value + 1); return r.data.id
    } catch { return null }
  }
  const save = async () => {
    const v = await form.validateFields()
    const id = editing?.id ?? draftId
    if (id) await http.put(`/tax/filings/${id}`, _payload(v))
    else await http.post('/tax/filings', _payload(v))
    message.success('已保存'); setOpen(false); load(); setPersonalRevision(value => value + 1)
  }
  const remove = (id: number) => http.delete(`/tax/filings/${id}`).then(() => { message.success('已删除'); load(); setPersonalRevision(value => value + 1) })
  const submitApproval = (id: number) =>
    http.post(`/tax/filings/${id}/submit`).then(() => { message.success('已提交审批'); load(); setPersonalRevision(value => value + 1) })
      .catch((e) => message.error(e?.response?.data?.detail || '提交失败'))

  const columns = [
    { title: '税种', dataIndex: 'tax_type', width: 120, render: (v: string) => <Tag color="blue">{meta.tax_type[v] || v}</Tag> },
    { title: '纳税人', dataIndex: 'taxpayer_type', width: 100, render: (v: string) => meta.taxpayer_type[v] || v },
    { title: '所属期', dataIndex: 'period', width: 190, render: (value:string,r:TaxFiling)=><div>{value}<div style={{fontSize:11,color:'#666'}}>{r.period_start || '起日待填'} 至 {r.period_end || '止日待填'}</div>{r.tax_item && <Tag>{r.tax_item}</Tag>}</div> },
    { title: '计税依据／收入', dataIndex: 'tax_basis', width: 130, align: 'right' as const, render: (value: number | string, row: TaxFiling) => <Tooltip title={row.tax_type === 'iit' ? '本系统个税记录用于核对申报收入额，不是扣除后的应纳税所得额；旧记录口径请以回执复核。' : '申报记录的计税依据'}>{formatYuan(value)}</Tooltip> },
    { title: '应纳税额', dataIndex: 'tax_amount', width: 120, align: 'right' as const, render: (v: number | string) => formatYuan(v) },
    { title: '已缴', dataIndex: 'paid_amount', width: 110, align: 'right' as const, render: (v: number | string) => formatYuan(v) },
    { title: '申报日期', dataIndex: 'filed_date', width: 110, render: (v: string) => v || '-' },
    { title: '状态', dataIndex: 'status', width: 90, render: (s: string, r: TaxFiling) => (
      r.workflow_instance_id && s === 'pending'
        ? <Tag color="processing">审批中</Tag>
        : <Tag color={STATUS_COLOR[s]}>{meta.status[s] || s}</Tag>) },
    { title: '联动审查', width: 120, render: (_: unknown, r: TaxFiling) => {
      const a = audit?.filings.find((x) => x.filing_id === r.id)
      if (!a) return '-'
      const detail = <div>{a.payment_evidence?.map(p=><div key={p.voucher_id}>账务依据：{p.voucher_no} · {p.date}，税款{p.tax_amount}，滞纳金{p.late_fee_amount}，银行合计{p.bank_amount}。{p.basis}</div>)}<div>{a.tax_item && `本次核对项目：${a.tax_item}。`}{a.comparison_basis}</div>
        {r.tax_type === 'iit' ? <div>申报收入 {formatYuan(r.tax_basis)}；识别收入 {a.income_comparison?.expected_income == null ? '待核实' : formatYuan(a.income_comparison.expected_income)}；申报税额 {formatYuan(a.tax_amount)}；标准测算 {a.income_comparison?.expected_tax == null ? '待核实' : formatYuan(a.income_comparison.expected_tax)}。{a.income_comparison?.formula}</div> : <><div>本期间其他税目或历史分类：{Object.entries(a.other_tax_item_credits || {}).map(([key,value])=>`${key} ${formatYuan(value)}`).join('；') || '无'}；未明确税目：{formatYuan(a.unclassified_credit || 0)}</div><div>本条 {formatYuan(a.tax_amount)}；同组 {a.group_filing_ids?.length || 0} 条合计 {formatYuan(a.group_tax_amount)}；期间计提 {a.account_balance == null ? '未核验' : formatYuan(a.account_balance)}</div></>}
        {a.issues.map((issue, index)=><div key={`${issue.code}-${index}`}>{issue.message}</div>)}</div>
      const label = a.issues.some(issue => issue.code === 'filing_period_overlap') ? '期间重叠待核验' : a.comparison_status === 'payment_matched' ? '账内缴款已匹配' : a.comparison_status === 'review' ? '需复核依据' : a.comparison_status === 'matched' ? r.tax_type === 'iit' ? '账内收入／税额一致' : '期间合计一致' : a.comparison_status === 'mismatch' ? '存在核对差异' : '待核验'
      return <Tooltip title={detail}><Tag color={a.comparison_status === 'mismatch' || a.comparison_status === 'review' ? 'warning' : a.comparison_status === 'matched' ? 'success' : 'default'}>{label}</Tag></Tooltip>
    } },
    { title: '备注', dataIndex: 'note', ellipsis: true, render: (v: string) => v || '-' },
    { title: '附件', dataIndex: 'attachments', width: 70, align: 'center' as const,
      render: (a: Attachment[], r: TaxFiling) => (a && a.length
        ? <a onClick={() => setAttView(r)}>{a.length} 个</a> : '-') },
    {
      title: '操作', width: 170, render: (_: unknown, r: TaxFiling) => (
        <Space>
          <a onClick={() => openEdit(r)}>编辑</a>
          <a onClick={() => copyNew(r)}>复制新建</a>
          {meta.approval_enabled && r.status === 'pending' && !r.workflow_instance_id && (
            <a onClick={() => submitApproval(r.id)}>提交审批</a>
          )}
          <Popconfirm title="删除该记录?" onConfirm={() => remove(r.id)}>
            <a style={{ color: '#cf1322' }}>删除</a>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <>
      <Space style={{ marginBottom: 12 }}>
        <Button type="primary" icon={<PlusOutlined />} onClick={() => openEdit(null)}>新增申报记录</Button>
        <Select value={statusFilter} style={{ width: 140 }} onChange={setStatusFilter}
          options={[{ value: 'all', label: '全部申报状态' },
            ...Object.entries(meta.status).map(([value, label]) => ({ value, label }))]} />
      </Space>
      <Collapse style={{marginBottom:12}} items={[{key:'tax-audit', label:<Space wrap>
        <b>税务联动审查</b>
        {auditError ? <Tag color="warning">加载失败，尚未核对</Tag> : !audit ? <Tag>正在核对</Tag> : <>
          <Tag color={audit.issues.some(i=>i.level!=='info')?'warning':'success'}>{audit.issues.filter(i=>i.level!=='info').length} 项需核验</Tag>
          <span>{audit.issues.filter(i=>i.level==='info').length} 项说明 · 个人支付、合同印花税、账务与申报统一核对</span>
        </>}
      </Space>, children:<>
        {auditError && <Alert showIcon type="warning" message={auditError} action={<Button onClick={load}>重新核对</Button>}/>}
        {audit && <Tabs items={[
          {key:'overview',label:'联动结果与税费明细',children:<>
      {audit && (
        <div>
          {audit.issues.length === 0 ? (
            <Alert type="success" showIcon message="暂未发现应交税费明细串户或申报记录联动异常" />
          ) : (
            <>
              <Alert type={audit.issues.some(issue => issue.level === 'error') ? 'error' : audit.issues.some(issue => issue.level === 'warning') ? 'warning' : 'info'} showIcon
                message={`${audit.issues.filter(issue => issue.level !== 'info').length} 项需核验，${audit.issues.filter(issue => issue.level === 'info').length} 项状态／说明提示`}
                description="待申报等状态提示与金额差异分别列示；账内一致也不等于已完成正式申报。"/>
              <Collapse ghost items={[{key: 'all-tax-issues', label: `查看全部 ${audit.issues.length} 项联动提示及处理依据`, children: <Space direction="vertical" style={{width: '100%'}}>{audit.issues.map((issue, index) => <div key={`${issue.code}-${issue.title}-${index}`}><Tag color={issue.level === 'error' ? 'error' : issue.level === 'warning' ? 'warning' : 'blue'}>{issue.level === 'error' ? '差异' : issue.level === 'warning' ? '需核实' : '说明'}</Tag><b>{issue.title}：</b>{issue.message}</div>)}</Space>}]} />
            </>
          )}
          <Table rowKey="sub_account" size="small" pagination={false} style={{ marginTop: 8 }}
            dataSource={audit.tax_payable_subaccounts}
            columns={[
              { title: '应交税费明细', dataIndex: 'sub_account' },
              { title: '借方累计', dataIndex: 'debit', width: 120, align: 'right' as const, render: formatYuan },
              { title: '贷方累计', dataIndex: 'credit', width: 120, align: 'right' as const, render: formatYuan },
              { title: '余额(贷方为正)', dataIndex: 'balance', width: 140, align: 'right' as const,
                render: (v: number) => <span style={{ color: v < 0 ? '#cf1322' : undefined }}>{formatYuan(v)}</span> },
            ]} />
        </div>
      )}

          </>},
          {key:'personal',label:'个人支付与个税',children:<PersonalIncomeReview revision={revision + personalRevision} initialData={audit.personal_income} onDraft={bringIncomeDraft}/>},
          {key:'contract-stamp',label:'合同印花税交叉核验',children:<>
            <Alert type="info" showIcon message="按合同书立日期、法定税目及本企业计税金额核税源；收付款日不能代替书立日，合同管理自动计算的增值税不证明原合同已单独列明。"/>
            {audit.contract_stamp?.filing_comparisons?.map((r,i)=><Tooltip key={i} title={r.basis}><Tag style={{margin:'8px 4px 8px 0'}} color={r.status==='候选合计一致'?'blue':'warning'}>{r.tax_item} {r.period_start} 至 {r.period_end}：合同候选 {formatYuan(r.expected_tax)}／申报 {formatYuan(r.filed_tax)} · {r.status}</Tag></Tooltip>)}
            <Table rowKey="contract_id" size="small" pagination={{pageSize:8}} dataSource={audit.contract_stamp?.contracts || []} scroll={{x:800}} columns={[
              {title:'合同／书立日',render:(_,r)=><><a href={`/contracts?focus=${r.contract_id}`}>{r.contract_no} · {r.name}</a><div>{r.sign_date || '日期待补'}</div></>},
              {title:'税目',dataIndex:'tax_item',render:v=>v||'待核定'},
              {title:'候选税额',render:(_,r)=><Tooltip title={`${r.formula}。${r.relief}`}><span>{r.estimated_tax==null?'待核实':formatYuan(r.estimated_tax)}{!r.calculation_ready&&'（缺证）'}</span></Tooltip>},
              {title:'独占关联账内税额',render:(_,r)=>r.book_tax==null?'未确定':formatYuan(r.book_tax)},
              {title:'申报期间候选',render:(_,r)=><Tooltip title={r.filing_scope}>{r.filing_ids.length?`${r.filing_ids.length} 条，须核税源明细`:'未找到'}</Tooltip>},
              {title:'结果',render:(_,r)=><Tag color={r.issues.some(i=>i.level!=='info')?'warning':'blue'}>{r.issues.length?`${r.issues.length} 项提示`:'未发现候选差异'}</Tag>},
            ]} expandable={{expandedRowRender:r=><Space direction="vertical"><div>{r.link_method}；{r.formula}。{r.relief}</div><Space wrap>{r.vouchers.map(v=><a key={`${v.voucher_id}-${v.amount}`} href={`/vouchers/${v.voucher_id}`}>{v.voucher_no}：{formatYuan(v.amount)}</a>)}</Space>{r.issues.map((i,n)=><div key={n}><Tag color={i.level==='info'?'blue':'warning'}>{i.level==='info'?'说明':'需核实'}</Tag>{i.message}</div>)}</Space>}}/>
          </>},
        ]}/>}
      </>}]} />
      <Table rowKey="id" size="small" loading={loading} columns={columns}
        dataSource={statusFilter === 'all' ? rows : rows.filter((r) => r.status === statusFilter)}
        pagination={{ pageSize: 15, showTotal: (t) => `共 ${t} 条` }} />

      <Modal title={editing ? '编辑申报记录' : '新增申报记录'} open={open} onOk={save}
        onCancel={() => setOpen(false)} okText="保存" width={640}>
        <Form form={form} layout="vertical">
          <Space wrap>
            <Form.Item name="tax_type" label="税种" rules={[{ required: true }]}>
              <Select style={{ width: 150 }} options={opts(meta.tax_type)} onChange={() => form.setFieldValue('tax_item', '')} />
            </Form.Item>
            {selectedTaxType === 'stamp' && <Form.Item name="tax_item" label="印花税税目" extra="按应税凭证及申报回执选择；未知可留空">
              <Select allowClear style={{width:180}} options={(meta.stamp_items || []).map(value=>({value,label:value}))}/>
            </Form.Item>}
            {selectedTaxType === 'iit' && <Form.Item name="tax_item" label="个税所得项目" extra="按实际收入性质选择；员工身份不代表所有付款都属于工资">
              <Select allowClear style={{width:180}} options={(meta.iit_items || []).map(value=>({value,label:value}))}/>
            </Form.Item>}
            <Form.Item name="taxpayer_type" label="纳税人类型">
              <Select style={{ width: 140 }} options={opts(meta.taxpayer_type)} />
            </Form.Item>
            <Form.Item name="period" label="所属期" rules={[{ required: true }]}>
              <Input placeholder="如 2026Q2 / 2026-06 / 2026" style={{ width: 180 }} />
            </Form.Item>
          </Space>
          <Space wrap>
            <Form.Item name="period_start" label="所属期起"><DatePicker /></Form.Item>
            <Form.Item name="period_end" label="所属期止"><DatePicker /></Form.Item>
            <Form.Item name="filed_date" label="申报日期"><DatePicker /></Form.Item>
            <Form.Item name="status" label="状态">
              <Select style={{ width: 120 }} options={opts(meta.status)} />
            </Form.Item>
          </Space>
          <Space wrap>
            <Form.Item name="tax_basis" label={selectedTaxType === 'iit' ? '申报收入额(元)' : '计税依据(元)'} extra={selectedTaxType === 'iit' ? '不是扣除费用后的应纳税所得额；税额为零时，实际收入也应如实填写。' : undefined}><InputNumber min={0} precision={2} style={{ width: 160 }} /></Form.Item>
            <Form.Item name="tax_amount" label="应纳税额(元)"><InputNumber precision={2} style={{ width: 160 }} /></Form.Item>
            <Form.Item name="paid_amount" label="已缴税额(元)"><InputNumber precision={2} style={{ width: 160 }} /></Form.Item>
          </Space>
          <Form.Item name="note" label="备注"><Input.TextArea rows={2} /></Form.Item>
          <Divider orientation="left" plain>申报/完税凭证附件</Divider>
          <AttachmentEditor ownerId={editing?.id ?? draftId} basePath="/tax/filings"
            ensureOwner={ensureOwner} existing={existingAtt} onChange={setExistingAtt} defaultKind="tax_payment" />
        </Form>
      </Modal>

      <Modal title={`附件 · ${attView?.tax_type ? (meta.tax_type[attView.tax_type] || '') : ''} ${attView?.period || ''}`}
        open={Boolean(attView)} footer={null} onCancel={() => setAttView(null)} width={560}>
        <Table rowKey="id" size="small" pagination={false} dataSource={attView?.attachments || []}
          locale={{ emptyText: '暂无附件' }}
          columns={[
            { title: '文件名', dataIndex: 'original_name',
              render: (name: string, a: Attachment) => <a onClick={() => setPreviewing(a)}>{name}</a> },
            { title: '大小', dataIndex: 'size_bytes', width: 100, render: (b: number) => `${(b / 1024).toFixed(1)} KB` },
            { title: '操作', width: 80, render: (_: unknown, a: Attachment) => <a onClick={() => setPreviewing(a)}>预览</a> },
          ]} />
      </Modal>
      <AttachmentPreview attachment={previewing} open={Boolean(previewing)} onClose={() => setPreviewing(null)} />
    </>
  )
}

// 项目列按行次层级缩进;税率行显示百分比
const renderLabel = (label: string, r: { level: number }) => {
  const isSection = /^[一二三四五六七八九十]、/.test(label)
  return (
    <span style={{ paddingLeft: r.level * 22, fontWeight: isSection ? 600 : 400 }}>{label}</span>
  )
}
const renderAmount = (v: number, r: CitRow) => (r.label.startsWith('税率') ? '25%' : formatYuan(v))

// 小型微利 / 增值税身份 / 年度季度核对 复核提示面板
function ReportCheckPanel({ checks, isAnnual }: { checks: ReportChecks; isAnnual: boolean }) {
  const sm = checks.small_micro
  const tk = checks.taxpayer
  const fmtVal = (c: SmCheckItem) => (typeof c.value === 'number' ? formatYuan(c.value) : c.value)
  const fmtLimit = (c: SmCheckItem) => (typeof c.limit === 'number' ? formatYuan(c.limit) : c.limit)

  const smType = sm.effective ? 'success' : 'warning'
  const smTitle = sm.mode === 'auto'
    ? `自动复核:${sm.qualified ? '符合' : '不符合'}小型微利企业,本期按${sm.effective ? '小型微利优惠(实际税负5%)' : '法定25%'}计算`
    : `手动模式:按手动值${sm.effective ? '(是)' : '(否)'}计算;自动复核结果为${sm.qualified ? '符合' : '不符合'}`

  const hasIssue = !sm.qualified || tk.mismatch
  // 折叠头:仅显示简要结果,点击展开全部
  const summary = (
    <Space size={6} wrap>
      <Tag color={hasIssue ? 'warning' : 'success'}>复核</Tag>
      <span>小型微利:<b>{sm.qualified ? '符合' : '不符合'}</b>(本期按{sm.effective ? '优惠5%' : '25%'})</span>
      <span>· 增值税身份:{tk.mismatch ? <b style={{ color: '#cf1322' }}>需转一般纳税人</b> : '正常'}</span>
      {isAnnual && <span>· 年度/季度核对</span>}
      <span style={{ color: '#8c8c8c' }}>(点击展开明细)</span>
    </Space>
  )

  const detail = (
    <>
      <Alert type={smType} showIcon style={{ marginBottom: 8 }}
        message={smTitle}
        description={
          <>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 16px', margin: '6px 0' }}>
              {sm.checks.map((c) => (
                <span key={c.name} style={{ color: c.ok ? '#389e0d' : '#cf1322' }}>
                  {c.ok ? '✓' : '✗'} {c.name}:{fmtVal(c)}{c.unit}
                  {c.limit !== '-' && ` (标准 ≤ ${fmtLimit(c)}${c.unit})`}
                </span>
              ))}
            </div>
            {!sm.qualified && sm.reasons.length > 0 && (
              <div style={{ color: '#cf1322' }}>
                不满足原因:{sm.reasons.join(';')}。
                本期未套用小微优惠，请核对企业信息和当期适用政策。
              </div>
            )}
            <div style={{ color: '#888', marginTop: 4 }}>
              判断依据:同时满足 应纳税所得额≤300万、从业人数≤300、资产总额≤5000万、非国家限制或禁止行业。
              数据口径:销售额取自账套(6001/6051),资产总额取自资产负债表(各季初末平均),
              从业人数按人员档案各季初末在职数平均，须另核对派遣人数、档案完整性及实际经营期;年报「本年累计已预缴」自动汇总「税务申报记录」中企业所得税(cit)的已缴税额。
            </div>
          </>
        } />
      {tk.mismatch ? (
        <Alert type="warning" showIcon style={{ marginBottom: 8 }}
          message="增值税纳税人身份复核:已超过小规模标准" description={tk.reason} />
      ) : (
        <Alert type="info" showIcon style={{ marginBottom: 8 }}
          message={`增值税身份复核:近12个月销售额 ${formatYuan(tk.sales_12m)} 元,当前为${tk.current === 'general' ? '一般纳税人' : '小规模纳税人'},符合标准(小规模 ≤ ${formatYuan(tk.limit)} 元)。`} />
      )}
      {isAnnual && checks.reconcile && (
        <Alert type="info" showIcon
          message={`年度与季度核对:年报应纳税所得额 ${formatYuan(checks.reconcile.annual_taxable)} 元,第四季度预缴口径实际利润额 ${formatYuan(checks.reconcile.q4_prepay_profit)} 元,差异 ${formatYuan(checks.reconcile.diff)} 元。`}
          description={checks.reconcile.note} />
      )}
    </>
  )

  return (
    <Collapse ghost size="small" style={{ marginBottom: 12 }}
      items={[{ key: 'chk', label: summary, children: detail }]} />
  )
}

interface VatRow { item: string; amount: number; note: string }

function TaxReports({ onCreated }: { onCreated: () => void }) {
  const now = dayjs()
  const [reportType, setReportType] = useState<'quarterly' | 'annual' | 'vat'>('quarterly')
  const [year, setYear] = useState<number>(now.year())
  const [quarter, setQuarter] = useState<number>(Math.floor((now.month()) / 3) + 1)
  const [preview, setPreview] = useState<CitRow[]>([])
  const [annual, setAnnual] = useState<(AnnualPreview & {year: number}) | null>(null)
  const [verified, setVerified] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [sched, setSched] = useState<Schedules | null>(null)
  const [checks, setChecks] = useState<ReportChecks | null>(null)
  const [vatRate, setVatRate] = useState<number>(0.01)
  const [vatRows, setVatRows] = useState<VatRow[]>([])

  const isAnnual = reportType === 'annual'
  const isVat = reportType === 'vat'
  const request = useRef(0)
  const [failure, setFailure] = useState('')
  const [small, setSmall] = useState(false)
  useEffect(() => { http.get('/company').then(r => setSmall(r.data.taxpayer_kind === 'small')).catch(() => setSmall(false)) }, [])
  const unavailable = exporting || !(isVat ? vatRows : preview)?.length ||
    (isAnnual && (!verified || !annual?.preview_token || annual.year !== year))
  const loadPreview = useCallback(() => {
    const id = ++request.current
    setAnnual(null); setVerified(false)
    setPreview([]); setSched(null); setChecks(null); setVatRows([]); setFailure('')
    const fail = (err: {response?: {data?: {detail?: unknown}}}) => {
      const detail = err.response?.data?.detail
      if (request.current === id) setFailure(typeof detail === 'string' ? detail : '测算失败，请检查企业信息与科目覆盖')
    }
    if (reportType === 'annual') {
      http.get<AnnualPreview>('/tax/report/cit-annual/preview', { params: { year } })
        .then((r) => { if (id !== request.current) return; setPreview(r.data.rows); setAnnual({...r.data, year}); setSched(r.data.schedules); setChecks(r.data.checks) }).catch(fail)
    } else if (reportType === 'vat') {
      http.get<{ rows: VatRow[] }>('/tax/report/vat-small/preview', { params: { year, quarter, rate: vatRate } })
        .then((r) => { if (id === request.current) setVatRows(r.data.rows) }).catch(fail)
    } else {
      http.get<{ rows: CitRow[]; checks: ReportChecks }>('/tax/report/cit-quarterly/preview', { params: { year, quarter } })
        .then((r) => { if (id !== request.current) return; setPreview(r.data.rows); setSched(null); setChecks(r.data.checks) }).catch(fail)
    }
  }, [reportType, year, quarter, vatRate])
  useEffect(() => { loadPreview() }, [loadPreview])

  const download = async () => {
    if (unavailable) return
    if (isAnnual && annual) {
      const version = request.current
      setExporting(true)
      try {
        const { data } = await http.get<Blob>('/tax/report/cit-annual', {
          params: {year, preview_token: annual.preview_token}, responseType: 'blob',
        })
        if (version !== request.current) return
        const href = URL.createObjectURL(data)
        const link = document.createElement('a')
        link.href = href
        link.download = year + '年度企业所得税汇算核对底稿.xlsx'
        link.click()
        setTimeout(() => URL.revokeObjectURL(href), 30000)
      } catch {
        if (version === request.current) {
          message.warning('年度底稿未导出，请重新核对刷新后的结果')
          loadPreview()
        }
      } finally { setExporting(false) }
      return
    }
    let url = ''
    if (reportType === 'vat') url = `/api/tax/report/vat-small?year=${year}&quarter=${quarter}&rate=${vatRate}`
    else url = `/api/tax/report/cit-quarterly?year=${year}&quarter=${quarter}`
    window.open(withToken(url), '_blank')
  }
  const createPending = async () => {
    if (unavailable) return
    const version = request.current
    try {
      const r = await http.post<TaxFiling>('/tax/filings/from-report', {
        report_type: reportType, year, quarter: isAnnual ? null : quarter,
        rate: isVat ? vatRate : null,
        ...(isAnnual && annual ? {preview_token: annual.preview_token} : {}),
      })
      message.success(`已生成 ${r.data.period} 待申报记录，请核对后申报`)
      onCreated()
    } catch (error: unknown) {
      const detail = (error as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      if (typeof detail === "string") message.warning(detail)
      if (isAnnual && version === request.current) loadPreview()
    }
  }

  const quarterlyCols = [
    { title: '行次', dataIndex: 'line_no', width: 60 },
    { title: '项目', dataIndex: 'label', render: renderLabel },
    { title: '本年累计金额', dataIndex: 'amount', width: 160, align: 'right' as const, render: renderAmount },
  ]
  const annualCols = [
    { title: '行次', dataIndex: 'line_no', width: 60 },
    { title: '类别', dataIndex: 'category', width: 120 },
    { title: '项目', dataIndex: 'label', render: renderLabel },
    { title: '本年金额', dataIndex: 'amount', width: 160, align: 'right' as const,
      render: (v: number, row: CitRow) => <AnnualAmount table="A100000" row={row} value={v} /> },
  ]
  const scheduleCols = (table: 'A101010' | 'A102010') => [
    { title: '行次', dataIndex: 'line_no', width: 60 },
    { title: '项目', dataIndex: 'label', render: renderLabel },
    { title: '本年金额', dataIndex: 'amount', width: 160, align: 'right' as const,
      render: (v: number, row: CitRow) => <AnnualAmount table={table} row={row} value={v} /> },
  ]

  const title = isVat
    ? '增值税及附加税费申报表(小规模纳税人适用)'
    : isAnnual
      ? '企业所得税年度纳税申报表(A类)· A100000'
      : '企业所得税月(季)度预缴纳税申报表(A类)· A200000'

  return (
    <Card size="small" title={title}
      extra={<Space>
        <Button disabled={unavailable} onClick={createPending}>生成所属期待申报记录</Button>
        <Button type="primary" icon={<DownloadOutlined />} disabled={unavailable} onClick={download}>导出 Excel</Button>
      </Space>}>
      <Space style={{ marginBottom: 12 }} wrap>
        <Segmented value={reportType} onChange={(v) => setReportType(v as 'quarterly' | 'annual' | 'vat')}
          options={[{ label: '企税季度预缴(A200000)', value: 'quarterly' },
            { label: '企税年度汇算(A100000)', value: 'annual' },
            { label: '增值税及附加(小规模)', value: 'vat', disabled: !small }]} />
        <span>年度</span>
        <InputNumber value={year} min={2000} max={2100} onChange={(v) => v && setYear(v)} style={{ width: 100 }} />
        {!isAnnual && <>
          <span>季度</span>
          <Select value={quarter} style={{ width: 90 }} onChange={setQuarter}
            options={[1, 2, 3, 4].map((q) => ({ value: q, label: `第${q}季度` }))} />
        </>}
        {isVat && <>
          <span>征收率</span>
          <Select value={vatRate} style={{ width: 90 }} onChange={setVatRate}
            options={[{ value: 0.01, label: '1%' }, { value: 0.03, label: '3%' }]} />
        </>}
      </Space>
      {failure && <Alert type="error" showIcon message={failure} />}
      {!small && <p>小规模季度测算仅对企业信息中登记为小规模纳税人的账套开放。</p>}
      <Alert type="info" showIcon style={{ marginBottom: 12 }}
        message={isVat
          ? '以已记账主营及其他业务收入估算，假定按季、单一征收率。2023–2025 年含 30 万元，2026–2027 年须低于 30 万元才按门槛免税。请核对当期身份、计税销售额、专票、差额、免税、城建税率与附加减免资格，不能直接申报。'
          : isAnnual
            ? '悬停或点开带下划线的数字，可看取数来源、公式及核验方法。底稿只使用已保存资料，暂列零的项目仍需核对。'
            : '本表按账套数据自动计算本年累计(年初→季末);优惠、预缴、纳税调整等行次默认 0,导出后可在 Excel 中按实际手工调整再报送。'} />
      {isAnnual && annual && <Card size="small" title={year+' 年度核对事项'}
        extra={annual.source_url && <a href={annual.source_url} target="_blank" rel="noreferrer">核对官方填报说明</a>}
        style={{ marginBottom: 12 }}>
        {annual.warnings?.length > 0 && <Alert type="warning" showIcon message="本年度测算提示"
          description={<ul style={{margin:0, paddingLeft:18}}>{annual.warnings.map((w,i) => <li key={i}>{w}</li>)}</ul>} />}
        <Collapse ghost size="small" items={[{key:'entries',label:'查看当年损益来源凭证（需凭证查看权限）',
          children:<AnnualEntries year={year} key={annual.preview_token}/>}, { key:'review', label:'按主表行次查看风险与核验方法',
          children:<div style={{maxHeight:300, overflowY:'auto'}}>{annual.rows.filter(r=>r.review).map(r=>
            <p key={r.line_no}><b>第 {r.line_no} 行 {r.label}</b>　{r.review}</p>)}</div>,
        }]} />
        <Space wrap>
          <Checkbox checked={verified} disabled={!annual.preview_token} onChange={e=>setVerified(e.target.checked)}>
            我已保存附表，核对本年度取数及风险提示，同意导出底稿或生成待申报记录
          </Checkbox>
          <Button size="small" onClick={loadPreview}>重新测算</Button>
        </Space>
      </Card>}
      {checks && !isVat && <ReportCheckPanel checks={checks} isAnnual={isAnnual} />}
      {isVat && (
        <Table rowKey="item" size="small" pagination={false} dataSource={vatRows}
          columns={[
            { title: '项目', dataIndex: 'item' },
            { title: '金额/比率', dataIndex: 'amount', width: 150, align: 'right' as const,
              render: (v: number, r: VatRow) => (r.item.startsWith('二、征收率') ? `${(v * 100).toFixed(0)}%` : formatYuan(v)) },
            { title: '说明', dataIndex: 'note', width: 220, render: (v: string) => <span style={{ color: '#888' }}>{v}</span> },
          ]} />
      )}
      {reportType === 'quarterly' && (
        <Tabs size="small" items={[
          { key: 'main', label: 'A200000 主表', children: (
            <Table rowKey="line_no" size="small" pagination={false} dataSource={preview} columns={quarterlyCols} />
          ) },
          { key: 'a201020', label: 'A201020 加速折旧', children: (
            <A201020Editor year={year} onSaved={loadPreview} />
          ) },
          { key: 'pref', label: '税收优惠', children: (
            <PrefEditor year={year} onSaved={loadPreview} />
          ) },
        ]} />
      )}
      {isAnnual && (
        <div key={year} onChangeCapture={() => setVerified(false)}><Tabs size="small" items={[
          { key: 'main', label: 'A100000 主表', children: (
            <Table rowKey="line_no" size="small" pagination={false} dataSource={preview} columns={annualCols} />
          ) },
          { key: 'a101', label: 'A101010 收入', children: (
            <Table rowKey="line_no" size="small" pagination={false} dataSource={sched?.A101010 || []}
              columns={scheduleCols('A101010')} />
          ) },
          { key: 'a102', label: 'A102010 成本', children: (
            <Table rowKey="line_no" size="small" pagination={false} dataSource={sched?.A102010 || []}
              columns={scheduleCols('A102010')} />
          ) },
          { key: 'a104', label: 'A104000 期间费用', children: (
            <Table rowKey="line_no" size="small" pagination={false} dataSource={sched?.A104000 || []}
              columns={[
                { title: '行次', dataIndex: 'line_no', width: 60 },
                { title: '项目', dataIndex: 'label' },
                { title: '销售费用', dataIndex: 'sell', width: 120, align: 'right' as const, render: (v: number, row: A104Row) => <AnnualAmount table="A104000" row={row} value={v} code="6601" /> },
                { title: '管理费用', dataIndex: 'admin', width: 120, align: 'right' as const, render: (v: number, row: A104Row) => <AnnualAmount table="A104000" row={row} value={v} code="6602" /> },
                { title: '财务费用', dataIndex: 'fin', width: 120, align: 'right' as const, render: (v: number, row: A104Row) => <AnnualAmount table="A104000" row={row} value={v} code="6603" /> },
              ]} />
          ) },
          { key: 'a105', label: 'A105000 纳税调整', children: (
            <A105Editor token={annual?.preview_token} key={year} year={year} onSaved={loadPreview} />
          ) },
          { key: 'a106', label: 'A106000 弥补亏损', children: (
            <A106Editor year={year} onSaved={loadPreview} />
          ) },
          { key: 'a105080', label: 'A105080 折旧摊销', children: (
            <A105080Editor year={year} onSaved={loadPreview} />
          ) },
          { key: 'a107012', label: 'A107012 研发加计', children: (
            <A107Editor year={year} onSaved={loadPreview} />
          ) },
          { key: 'a105050', label: 'A105050 职工薪酬', children: (
            <A105050Editor token={annual?.preview_token} key={year} year={year} onSaved={loadPreview} />
          ) },
          { key: 'a105060', label: 'A105060 广宣费', children: (
            <A105060Editor token={annual?.preview_token} key={year} year={year} onSaved={loadPreview} />
          ) },
          { key: 'pref', label: '税收优惠', children: (
            <PrefEditor year={year} onSaved={loadPreview} />
          ) },
        ]} /></div>
      )}
    </Card>
  )
}

interface OverrideRow {
  line_no: string
  editable: boolean
  override: boolean
  level?: number
  change?: 'manual' | 'reset'
}
type PrefillTable = 'A105000' | 'A105050' | 'A105060'

function keepOverride(r: OverrideRow) {
  return r.editable && (r.change ? r.change === 'manual' : r.override)
}

function fromBook(table: PrefillTable, ln: string) {
  return table === 'A105000' ? ['15','20'].includes(ln) : table === 'A105060' ? ln === '1'
    : ['1', '3', '4', '7', '8', '9', '10', '11'].includes(ln)
}

function inputHelp(table: PrefillTable, r: OverrideRow) {
  const origin = keepOverride(r) ? '手工整行覆盖。恢复默认并保存可重新取数。' : ''
  if (r.change === 'reset') return '保存后重新取数。'
  if (!fromBook(table, r.line_no)) return origin + (table === 'A105060' && r.line_no === '2'
    ? '默认 0.15，按所属年度及行业核对资格和比例。' : '默认零，核对明细账及上年度申报记录。')
  if(table === 'A105000' && r.line_no === '20') return origin + '按本年已过账营业外支出中税收滞纳金明细正净额取数，剔除结转。税收滞纳金不得税前扣除，全额调增。加收利息、退款及其他口径请另核。'
  return origin + '默认按本年已过账销售、管理费用中可匹配明细名称的借贷净额取正数。检查其他科目和未分类明细。' + {
    A105000: '扣除额暂取账载的60%与收入基数的5‰中较小值，差额调增。基数取营业收入加本表第2行调增，最低为零。核对业务用途、视同销售及重复计入。',
    A105050: '仅预填账载，其他栏默认零，暂全额调增。按工资表、支付凭证、结转台账及适用限额填写实际发生与税收金额。',
    A105060: '核实广告合同、发票、结转及适用比例。基数取营业收入加A105000第2行调增，最低为零，检查重复计入。',
  }[table]
}

function OverrideLabel({label, table, row, saving, onChange}: {
  label: string; table: PrefillTable; row: OverrideRow; saving: boolean
  onChange: (v: 'reset' | 'manual') => void
}) {
  const title = renderLabel(label, {level: row.level ?? 0})
  if (!row.editable) return title
  const manual = keepOverride(row)
  const book = fromBook(table, row.line_no)
  const reset = row.change === 'reset'
  return <>{title}
    <div>
      <Tooltip title={inputHelp(table, row)} trigger={['hover','click']}>
        <Tag color={row.change ? 'orange' : manual ? 'purple' : book ? 'blue' : undefined}>
          {reset ? '待恢复' : row.change ? '手工待保存' : manual ? '手工' : book ? '账载预填' : '默认'}
        </Tag>
      </Tooltip>
      {(manual || reset || book) && <Button type="link" size="small" disabled={saving}
        onClick={() => onChange(manual ? 'reset' : 'manual')}>
        {reset ? '保留手工数' : manual ? '恢复默认' : '固定此行'}
      </Button>}
    </div>
  </>
}

// A105000 纳税调整明细录入:明细行可编辑账载/税收/调增/调减,小计合计自动汇总并联动主表
function A105Editor({ year, onSaved, token }: { token?: string; year: number; onSaved: () => void }) {
  const [rows, setRows] = useState<A105Row[]>([])
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    let current = true
    http.get<{ rows: A105Row[] }>('/tax/adjustments', { params: { year } })
      .then((r) => {
        if (current) setRows(rs => rs.some(x => x.change) ? rs : r.data.rows)
      })
    return () => { current = false }
  }, [year, token])
  const setCell = (lineNo: string, key: 'book' | 'tax' | 'add' | 'reduce', v: number | null) =>
    setRows((rs) => rs.map((r) => (r.line_no === lineNo ? { ...r, change: 'manual', [key]: v ?? 0 } : r)))

  const save = async () => {
    setSaving(true)
    try {
      const items = rows.filter(keepOverride).map((r) => ({
        line_no: r.line_no, book_amount: r.book, tax_amount: r.tax,
        add_amount: r.add, reduce_amount: r.reduce,
      }))
      const res = await http.put<{ rows: A105Row[] }>('/tax/adjustments', { year, items })
      setRows(res.data.rows); message.success('纳税调整已保存'); onSaved()
    } finally { setSaving(false) }
  }

  const numCell = (key: 'book' | 'tax' | 'add' | 'reduce') =>
    (v: number, r: A105Row) => (r.editable
      ? <Tooltip trigger={['hover', 'focus']} title={inputHelp('A105000', r)}><InputNumber disabled={saving || r.change === 'reset'} size="small" value={r.change === 'reset' ? null : v} controls={false} precision={2} style={{ width: 118 }}
          onChange={(nv) => setCell(r.line_no, key, nv as number | null)} /></Tooltip>
      : <EditorAmount table="A105000" row={r} value={v} column={key} />)

  return (
    <>
      <Space style={{ marginBottom: 8 }} wrap>
        <Button type="primary" loading={saving} disabled={!rows.some(r => r.change) || rows.some(r => r.editable && typeof r.override !== "boolean")} onClick={save}>保存纳税调整</Button>
        <span style={{ color: '#888' }}>明细行可录入账载/税收/调增/调减;小计、合计自动汇总,并联动主表行20/21。</span>
      </Space>
      <p>悬停金额查看依据。修改任一栏后，整行按手工数保存。恢复默认在保存后生效。</p>
      <Table rowKey="line_no" size="small" pagination={false} dataSource={rows} scroll={{ x: 720 }}
        columns={[
          { title: '行次', dataIndex: 'line_no', width: 56 },
          { title: '项目', dataIndex: 'label', render: (label: string, r: A105Row) =>
            <OverrideLabel label={label} table="A105000" row={r} saving={saving} onChange={(change) =>
              setRows((rs) => rs.map((x) => x.line_no === r.line_no ? { ...x, change } : x))} /> },
          { title: '账载金额', dataIndex: 'book', width: 130, align: 'right' as const, render: numCell('book') },
          { title: '税收金额', dataIndex: 'tax', width: 130, align: 'right' as const, render: numCell('tax') },
          { title: '调增金额', dataIndex: 'add', width: 130, align: 'right' as const, render: numCell('add') },
          { title: '调减金额', dataIndex: 'reduce', width: 130, align: 'right' as const, render: numCell('reduce') },
        ]} />
    </>
  )
}

// A106000 弥补亏损明细录入:行1..11 可录入亏损额/待弥补额/本年弥补额,合计自动汇总并联动主表行26
function A106Editor({ year, onSaved }: { year: number; onSaved: () => void }) {
  const [rows, setRows] = useState<A106Row[]>([])
  const [saving, setSaving] = useState(false)

  const load = useCallback(() => {
    http.get<{ rows: A106Row[] }>('/tax/losses', { params: { year } })
      .then((r) => setRows(r.data.rows))
  }, [year])
  useEffect(() => { load() }, [load])

  const setCell = (lineNo: string, key: 'loss' | 'pending' | 'offset', v: number | null) =>
    setRows((rs) => rs.map((r) => (r.line_no === lineNo ? { ...r, [key]: v ?? 0 } : r)))

  const save = async () => {
    setSaving(true)
    try {
      const items = rows.filter((r) => r.editable).map((r) => ({
        line_no: r.line_no, loss_amount: r.loss, pending_amount: r.pending, offset_amount: r.offset,
      }))
      const res = await http.put<{ rows: A106Row[] }>('/tax/losses', { report_year: year, items })
      setRows(res.data.rows); message.success('弥补亏损已保存'); onSaved()
    } finally { setSaving(false) }
  }

  const numCell = (key: 'loss' | 'pending' | 'offset') =>
    (v: number, r: A106Row) => (r.editable
      ? <InputNumber size="small" value={v} controls={false} precision={2} style={{ width: 118 }}
          onChange={(nv) => setCell(r.line_no, key, nv as number | null)} />
      : <EditorAmount table="A106000" row={r} value={v} column={key} />)

  return (
    <>
      <Space style={{ marginBottom: 8 }} wrap>
        <Button type="primary" loading={saving} onClick={save}>保存弥补亏损</Button>
        <span style={{ color: '#888' }}>录入各以前年度亏损额、待弥补额及用本年度所得弥补额;合计自动汇总,并联动主表行26(弥补以前年度亏损)。</span>
      </Space>
      <Table rowKey="line_no" size="small" pagination={false} dataSource={rows} scroll={{ x: 820 }}
        columns={[
          { title: '行次', dataIndex: 'line_no', width: 56 },
          { title: '项目', dataIndex: 'item', width: 110 },
          { title: '所属年度', dataIndex: 'occur_year', width: 90, render: (v: number | null) => v ?? '' },
          { title: '当年亏损额', dataIndex: 'loss', width: 130, align: 'right' as const, render: numCell('loss') },
          { title: '当年待弥补的亏损额', dataIndex: 'pending', width: 150, align: 'right' as const, render: numCell('pending') },
          { title: '用本年度所得额弥补的以前年度亏损额', dataIndex: 'offset', width: 180, align: 'right' as const, render: numCell('offset') },
          { title: '可结转以后年度弥补的亏损额', dataIndex: 'carry', width: 160, align: 'right' as const, render: (v: number, r: A106Row) => <EditorAmount table="A106000" row={r} value={v} column="carry" /> },
        ]} />
    </>
  )
}

// A105080 资产折旧摊销录入:明细行录入资产原值/账载折旧/计税基础/税收折旧,纳税调整=账载−税收,联动 A105000 行32
function A105080Editor({ year, onSaved }: { year: number; onSaved: () => void }) {
  const [rows, setRows] = useState<A105080Row[]>([])
  const [saving, setSaving] = useState(false)

  const load = useCallback(() => {
    http.get<{ rows: A105080Row[] }>('/tax/depreciations', { params: { year } })
      .then((r) => setRows(r.data.rows))
  }, [year])
  useEffect(() => { load() }, [load])

  const setCell = (lineNo: string, key: 'orig' | 'book_dep' | 'tax_basis' | 'tax_dep', v: number | null) =>
    setRows((rs) => rs.map((r) => (r.line_no === lineNo ? { ...r, [key]: v ?? 0 } : r)))

  const save = async () => {
    setSaving(true)
    try {
      const items = rows.filter((r) => r.editable).map((r) => ({
        line_no: r.line_no, orig_value: r.orig, book_dep: r.book_dep,
        tax_basis: r.tax_basis, tax_dep: r.tax_dep,
      }))
      const res = await http.put<{ rows: A105080Row[] }>('/tax/depreciations', { report_year: year, items })
      setRows(res.data.rows); message.success('资产折旧摊销已保存'); onSaved()
    } finally { setSaving(false) }
  }

  const numCell = (key: 'orig' | 'book_dep' | 'tax_basis' | 'tax_dep') =>
    (v: number, r: A105080Row) => (r.editable
      ? <InputNumber size="small" value={v} controls={false} precision={2} style={{ width: 110 }}
          onChange={(nv) => setCell(r.line_no, key, nv as number | null)} />
      : <EditorAmount table="A105080" row={r} value={v} column={key} />)

  return (
    <>
      <Space style={{ marginBottom: 8 }} wrap>
        <Button type="primary" loading={saving} onClick={save}>保存折旧摊销</Button>
        <span style={{ color: '#888' }}>录入各资产类别的账载/税收折旧;纳税调整金额=账载−税收,自动汇总并联动 A105000 行32、主表纳税调整。</span>
      </Space>
      <Table rowKey="line_no" size="small" pagination={false} dataSource={rows} scroll={{ x: 880 }}
        columns={[
          { title: '行次', dataIndex: 'line_no', width: 56 },
          { title: '项目', dataIndex: 'item', render: renderLabel },
          { title: '资产原值', dataIndex: 'orig', width: 120, align: 'right' as const, render: numCell('orig') },
          { title: '账载本年折旧摊销额', dataIndex: 'book_dep', width: 140, align: 'right' as const, render: numCell('book_dep') },
          { title: '资产计税基础', dataIndex: 'tax_basis', width: 120, align: 'right' as const, render: numCell('tax_basis') },
          { title: '税收折旧摊销额', dataIndex: 'tax_dep', width: 130, align: 'right' as const, render: numCell('tax_dep') },
          { title: '纳税调整金额', dataIndex: 'adjust', width: 120, align: 'right' as const, render: (v: number, r: A105080Row) => <EditorAmount table="A105080" row={r} value={v} column="adjust" /> },
        ]} />
    </>
  )
}

// A107012 研发费用加计扣除录入:明细行录入研发费用,行50填加计比例,行51加计扣除总额联动主表行22
function A107Editor({ year, onSaved }: { year: number; onSaved: () => void }) {
  const [rows, setRows] = useState<A107Row[]>([])
  type Audit = {rule:string; status:string; finding:string; method:string; document_id:string; page:number}
  type Review = {rows:A107Row[]; overrides:string[]; audit:Audit[]}
  const [audit,setAudit] = useState<Audit[]>([])
  const [overrides,setOverrides] = useState<string[]>([])
  const files:Record<string,string> = {rd_guide:'rd-guide-2023', rd_finance:'rd-194',rd_special:'rd-44'}
  const apply = (result:Review) => {
    setRows(result.rows)
    setAudit(result.audit)
    setOverrides(result.overrides)
  }
  const [saving, setSaving] = useState(false)

  const load = useCallback(() => {
    http.get<Review>('/tax/rd-deductions', { params: { year } })
      .then((r) => apply(r.data))
  }, [year])
  useEffect(() => { load() }, [load])

  const setAmount = (lineNo: string, v: number | null) => {
    setOverrides(ids => [...ids.filter(id=>id!==lineNo),lineNo])
    setRows((rs) => rs.map((r) => (r.line_no === lineNo ? { ...r, amount: v ?? 0 } : r)))
  }

  const save = async () => {
    setSaving(true)
    try {
      const items = rows.filter((r) => r.editable && overrides.includes(r.line_no)).map((r) => ({ line_no: r.line_no, amount: r.amount }))
      const res = await http.put<Review>('/tax/rd-deductions', { report_year: year, items })
      apply(res.data); message.success('研发加计扣除已保存'); onSaved()
    } finally { setSaving(false) }
  }

  return (
    <>
      <Space style={{ marginBottom: 8 }} wrap>
        <Button type="primary" loading={saving} onClick={save}>保存研发加计</Button>
        <span style={{ color: '#888' }}>录入各研发费用明细,行50填加计比例(1.00=100%);行51加计扣除总额自动计算并联动主表行22。</span>
      </Space>
      <p>第34、38行按已保存的合格支出测算限额。修改金额后保存即可重新核对。</p>
      {audit.length > 0 && <Table size="small" rowKey="rule" pagination={false} dataSource={audit}
        columns={[{title:'交叉核验',dataIndex:'rule'},{title:'结果',render:(_,r)=><Tag color={r.status==='通过'?'green':'orange'}>{r.status}</Tag>},
          {title:'取数与核验方法',render:(_,r)=><>{r.finding}<br/>{r.method} <a target="_blank" rel="noreferrer" href={'/regulations/'+files[r.document_id]+'.pdf#page='+r.page}>原文第{r.page}页</a></>}]} />}
      <Table rowKey="line_no" size="small" pagination={false} dataSource={rows} scroll={{ x: 620 }}
        columns={[
          { title: '行次', dataIndex: 'line_no', width: 56 },
          { title: '项目', dataIndex: 'item', render: renderLabel },
          { title: '金额(数量)', dataIndex: 'amount', width: 150, align: 'right' as const,
            render: (v: number, r: A107Row) => (r.editable
              ? <><InputNumber size="small" value={v} controls={false} precision={2} style={{ width: 130 }}
                  onChange={(nv) => setAmount(r.line_no, nv as number | null)} />
                  {['34','38'].includes(r.line_no) && (overrides.includes(r.line_no)
                    ? <Button size="small" type="link" onClick={()=>setOverrides(ids=>ids.filter(id=>id!==r.line_no))}>恢复测算</Button>
                    : <small>按限额测算</small>)}</>
              : <EditorAmount table="A107012" row={r} value={v} />) },
        ]} />
    </>
  )
}

// A201020 资产加速折旧优惠录入(季报,本年累计):明细行录入,纳税调减合计联动季报主表行21
function A201020Editor({ year, onSaved }: { year: number; onSaved: () => void }) {
  const [rows, setRows] = useState<A201020Row[]>([])
  const [saving, setSaving] = useState(false)

  const load = useCallback(() => {
    http.get<{ rows: A201020Row[] }>('/tax/accel-deprs', { params: { year } })
      .then((r) => setRows(r.data.rows))
  }, [year])
  useEffect(() => { load() }, [load])

  const setCell = (lineNo: string, key: 'orig' | 'book' | 'normal' | 'accel' | 'reduce', v: number | null) =>
    setRows((rs) => rs.map((r) => (r.line_no === lineNo ? { ...r, [key]: v ?? 0 } : r)))

  const save = async () => {
    setSaving(true)
    try {
      const items = rows.filter((r) => r.editable).map((r) => ({
        line_no: r.line_no, orig_value: r.orig, book_dep: r.book,
        tax_normal: r.normal, accel_dep: r.accel, reduce_amount: r.reduce,
      }))
      const res = await http.put<{ rows: A201020Row[] }>('/tax/accel-deprs', { year, items })
      setRows(res.data.rows); message.success('加速折旧优惠已保存'); onSaved()
    } finally { setSaving(false) }
  }

  const numCell = (key: 'orig' | 'book' | 'normal' | 'accel' | 'reduce') =>
    (v: number, r: A201020Row) => (r.editable
      ? <InputNumber size="small" value={v} controls={false} precision={2} style={{ width: 104 }}
          onChange={(nv) => setCell(r.line_no, key, nv as number | null)} />
      : formatYuan(v))

  return (
    <>
      <Space style={{ marginBottom: 8 }} wrap>
        <Button type="primary" loading={saving} onClick={save}>保存加速折旧</Button>
        <span style={{ color: '#888' }}>按本年累计口径录入加速折旧/一次性扣除明细;纳税调减金额合计联动季报主表行21。</span>
      </Space>
      <Table rowKey="line_no" size="small" pagination={false} dataSource={rows} scroll={{ x: 900 }}
        columns={[
          { title: '行次', dataIndex: 'line_no', width: 50 },
          { title: '项目', dataIndex: 'item', render: renderLabel },
          { title: '资产原值', dataIndex: 'orig', width: 116, align: 'right' as const, render: numCell('orig') },
          { title: '账载折旧', dataIndex: 'book', width: 116, align: 'right' as const, render: numCell('book') },
          { title: '税收一般折旧', dataIndex: 'normal', width: 116, align: 'right' as const, render: numCell('normal') },
          { title: '加速折旧', dataIndex: 'accel', width: 116, align: 'right' as const, render: numCell('accel') },
          { title: '纳税调减金额', dataIndex: 'reduce', width: 116, align: 'right' as const, render: numCell('reduce') },
          { title: '加速优惠金额', dataIndex: 'benefit', width: 116, align: 'right' as const, render: (v: number) => formatYuan(v) },
        ]} />
    </>
  )
}

// 税收优惠事项录入(免税/减计/所得减免/减免所得税):按国税码表固定行填金额,汇总联动主表行22/25/31(季报22/23/28)
function PrefEditor({ year, onSaved }: { year: number; onSaved: () => void }) {
  const [rows, setRows] = useState<PrefRow[]>([])
  const [saving, setSaving] = useState(false)

  const load = useCallback(() => {
    http.get<{ rows: PrefRow[] }>('/tax/preferences', { params: { year } })
      .then((r) => setRows(r.data.rows))
  }, [year])
  useEffect(() => { load() }, [load])

  const setAmount = (code: string, v: number | null) =>
    setRows((rs) => rs.map((r) => (r.code === code ? { ...r, amount: v ?? 0 } : r)))

  const save = async () => {
    setSaving(true)
    try {
      const items = rows.map((r) => ({ code: r.code, amount: r.amount }))
      const res = await http.put<{ rows: PrefRow[] }>('/tax/preferences', { report_year: year, items })
      setRows(res.data.rows); message.success('税收优惠已保存'); onSaved()
    } finally { setSaving(false) }
  }

  return (
    <>
      <Space style={{ marginBottom: 8 }} wrap>
        <Button type="primary" loading={saving} onClick={save}>保存税收优惠</Button>
        <span style={{ color: '#888' }}>按优惠事项填金额:免税/减计/加计→行22,所得减免→行25(季报23),减免所得税额→行31(季报28)。小型微利请用企业信息开关。</span>
      </Space>
      <Table rowKey="code" size="small" pagination={false} dataSource={rows} scroll={{ x: 620 }}
        columns={[
          { title: '类别', dataIndex: 'category_label', width: 170,
            render: (v: string, _r: PrefRow, i: number) =>
              (i === 0 || rows[i - 1].category_label !== v ? v : '') },
          { title: '优惠事项', dataIndex: 'name' },
          { title: '代码', dataIndex: 'code', width: 110 },
          { title: '金额', dataIndex: 'amount', width: 150, align: 'right' as const,
            render: (v: number, r: PrefRow) => (
              <InputNumber size="small" value={v} controls={false} precision={2} style={{ width: 130 }}
                onChange={(nv) => setAmount(r.code, nv as number | null)} />
            ) },
        ]} />
    </>
  )
}

// A105050 职工薪酬录入:明细行录入账载/实际发生/以前结转/税收金额,纳税调整=账载−税收,联动 A105000 行14
function A105050Editor({ year, onSaved, token }: { token?: string; year: number; onSaved: () => void }) {
  const [rows, setRows] = useState<A105050Row[]>([])
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    let current = true
    http.get<{ rows: A105050Row[] }>('/tax/salary-adjusts', { params: { year } })
      .then((r) => {
        if (current) setRows(rs => rs.some(x => x.change) ? rs : r.data.rows)
      })
    return () => { current = false }
  }, [year, token])
  const setCell = (ln: string, key: 'book' | 'actual' | 'prev' | 'tax', v: number | null) =>
    setRows((rs) => rs.map((r) => (r.line_no === ln ? { ...r, change: 'manual', [key]: v ?? 0 } : r)))
  const save = async () => {
    setSaving(true)
    try {
      const items = rows.filter(keepOverride).map((r) => ({
        line_no: r.line_no, book_amount: r.book, actual_amount: r.actual,
        prev_carry: r.prev, tax_amount: r.tax,
      }))
      const res = await http.put<{ rows: A105050Row[] }>('/tax/salary-adjusts', { report_year: year, items })
      setRows(res.data.rows); message.success('职工薪酬已保存'); onSaved()
    } finally { setSaving(false) }
  }
  const numCell = (key: 'book' | 'actual' | 'prev' | 'tax') =>
    (v: number, r: A105050Row) => (r.editable
      ? <Tooltip trigger={['hover', 'focus']} title={inputHelp('A105050', r)}><InputNumber disabled={saving || r.change === 'reset'} size="small" value={r.change === 'reset' ? null : v} controls={false} precision={2} style={{ width: 100 }}
          onChange={(nv) => setCell(r.line_no, key, nv as number | null)} /></Tooltip>
      : <EditorAmount table="A105050" row={r} value={v} column={key} />)
  return (
    <>
      <Space style={{ marginBottom: 8 }} wrap>
        <Button type="primary" loading={saving} disabled={!rows.some(r => r.change) || rows.some(r => r.editable && typeof r.override !== "boolean")} onClick={save}>保存职工薪酬</Button>
        <span style={{ color: '#888' }}>录入各项账载/实际发生/税收金额;纳税调整=账载−税收,合计联动 A105000 行14、主表纳税调整。</span>
      </Space>
      <p>悬停金额查看依据。修改任一栏后，整行按手工数保存。恢复默认在保存后生效。</p>
      <Table rowKey="line_no" size="small" pagination={false} dataSource={rows} scroll={{ x: 880 }}
        columns={[
          { title: '行次', dataIndex: 'line_no', width: 50 },
          { title: '项目', dataIndex: 'item', render: (label: string, r: A105050Row) =>
            <OverrideLabel label={label} table="A105050" row={r} saving={saving} onChange={(change) =>
              setRows((rs) => rs.map((x) => x.line_no === r.line_no ? { ...x, change } : x))} /> },
          { title: '账载金额', dataIndex: 'book', width: 104, align: 'right' as const, render: numCell('book') },
          { title: '实际发生额', dataIndex: 'actual', width: 104, align: 'right' as const, render: numCell('actual') },
          { title: '以前年度结转', dataIndex: 'prev', width: 110, align: 'right' as const, render: numCell('prev') },
          { title: '税收金额', dataIndex: 'tax', width: 104, align: 'right' as const, render: numCell('tax') },
          { title: '纳税调整', dataIndex: 'adjust', width: 104, align: 'right' as const, render: (v: number, r: A105050Row) => <EditorAmount table="A105050" row={r} value={v} column="adjust" /> },
          { title: '结转以后', dataIndex: 'carry', width: 104, align: 'right' as const, render: (v: number, r: A105050Row) => <EditorAmount table="A105050" row={r} value={v} column="carry" /> },
        ]} />
    </>
  )
}

// A105060 广宣费录入:行1本年支出、行2扣除率、行4以前结转 可录入;限额/扣除/调整/结转自动,纳税调整联动 A105000 行16
function A105060Editor({ year, onSaved, token }: { token?: string; year: number; onSaved: () => void }) {
  const [rows, setRows] = useState<A105060Row[]>([])
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    let current = true
    http.get<{ rows: A105060Row[] }>('/tax/ad-medias', { params: { year } })
      .then((r) => {
        if (current) setRows(rs => rs.some(x => x.change) ? rs : r.data.rows)
      })
    return () => { current = false }
  }, [year, token])
  const setAmount = (ln: string, v: number | null) =>
    setRows((rs) => rs.map((r) => (r.line_no === ln ? { ...r, change: 'manual', amount: v ?? 0 } : r)))
  const save = async () => {
    setSaving(true)
    try {
      const items = rows.filter(keepOverride).map((r) => ({ line_no: r.line_no, amount: r.amount }))
      const res = await http.put<{ rows: A105060Row[] }>('/tax/ad-medias', { report_year: year, items })
      setRows(res.data.rows); message.success('广宣费已保存'); onSaved()
    } finally { setSaving(false) }
  }
  return (
    <>
      <Space style={{ marginBottom: 8 }} wrap>
        <Button type="primary" loading={saving} disabled={!rows.some(r => r.change) || rows.some(r => r.editable && typeof r.override !== "boolean")} onClick={save}>保存广宣费</Button>
        <span style={{ color: '#888' }}>录入本年支出、扣除率(默认0.15)、以前年度结转;扣除限额按营业收入与视同销售调增额合计（最低为零）乘扣除率,纳税调整联动 A105000 行16。</span>
      </Space>
      <p>悬停金额查看依据。修改任一栏后，整行按手工数保存。恢复默认在保存后生效。</p>
      <Table rowKey="line_no" size="small" pagination={false} dataSource={rows} scroll={{ x: 560 }}
        columns={[
          { title: '行次', dataIndex: 'line_no', width: 56 },
          { title: '项目', dataIndex: 'item', render: (label: string, r: A105060Row) =>
            <OverrideLabel label={label} table="A105060" row={r} saving={saving} onChange={(change) =>
              setRows((rs) => rs.map((x) => x.line_no === r.line_no ? { ...x, change } : x))} /> },
          { title: '金额', dataIndex: 'amount', width: 160, align: 'right' as const,
            render: (v: number, r: A105060Row) => (r.editable
              ? <Tooltip trigger={['hover', 'focus']} title={inputHelp('A105060', r)}><InputNumber disabled={saving || r.change === 'reset'} size="small" value={r.change === 'reset' ? null : v} controls={false} precision={r.line_no === '2' ? 4 : 2}
                  style={{ width: 130 }} onChange={(nv) => setAmount(r.line_no, nv as number | null)} /></Tooltip>
              : <EditorAmount table="A105060" row={r} value={v} />) },
        ]} />
    </>
  )
}
