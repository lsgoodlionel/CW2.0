import { useEffect, useState, useMemo } from 'react'
import { Card, Table, Tag, Select, Segmented, Button, Space, DatePicker, Descriptions, Typography } from 'antd'
import { FilePdfOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { http, withToken, LogItem } from '../api'

type ReportType = 'month' | 'quarter' | 'year'

const TYPE_COLOR: Record<string, string> = {
  voucher: 'blue', account: 'geekblue', attachment: 'cyan', company: 'purple',
  customer: 'gold', personnel: 'magenta',
  report: 'green', ledger: 'lime', data: 'volcano', other: 'default',
}
const FIELD_LABEL: Record<string, string> = {
  voucher_no: '凭证号', voucher_date: '凭证日期', note: '备注', status: '状态',
  amount: '金额', total_debit: '借方合计', total_credit: '贷方合计',
  summary: '摘要', account_id: '会计科目', sub_account: '明细科目',
  debit: '借方金额', credit: '贷方金额', kind: '附件类型',
  name: '名称', category: '类别', reason: '事由', period: '所属期',
  tax_type: '税种', tax_amount: '应纳税额', paid_amount: '已缴税额',
  customer_id: '往来单位', contract_id: '关联合同',
  comment: '审批意见', entries: '凭证分录', items: '费用明细',
  applicant_employee_id: '申请人', org_unit_id: '部门',
  required_attachment_kinds: '所需附件', bank_receipt_waived: '取消本次银行回单要求', attachments: '当前附件', customer_name: '往来单位名称',
  apply_type: '申请类型', estimated_amount: '预计金额', total_amount: '合计金额',
  account_code: '科目编码', account_name: '科目名称', tax_basis: '计税依据',
  period_start: '所属期起', period_end: '所属期止', filed_date: '申报日期',
  taxpayer_type: '纳税人类型',
  application_id: '关联费用申请', voucher_id: '关联凭证',
  id: '编号', tenant_id: '账套编号', claim_no: '报销单号', line_no: '行号',
  employee_id: '员工', username: '用户名', phone: '电话', email: '邮箱',
  bank_name: '开户银行', bank_account: '银行账户', address: '地址',
  description: '说明', title: '标题', apply_date: '申请日期',
}
const fieldLabel = (key: string) => FIELD_LABEL[key] || '其他业务信息'
const ATTACHMENT_LABEL: Record<string, string> = {
  invoice: '发票', receipt: '银行回单', payment_record: '交易记录（非银行）', contract: '合同',
  tax_payment: '完税证明', approval: '审批记录', other: '其他',
}
const attachmentKinds = (value: unknown) => (Array.isArray(value) ? value : String(value || '').split(','))
  .map((v) => String(v).trim()).filter(Boolean)
const sameLogValue = (before: unknown, after: unknown, key: string) =>
  key === 'required_attachment_kinds'
    ? JSON.stringify(attachmentKinds(before).sort()) === JSON.stringify(attachmentKinds(after).sort())
    : JSON.stringify(before) === JSON.stringify(after)
const meaningful = (value: unknown): boolean => value !== null && value !== undefined &&
  value !== '' && (!Array.isArray(value) || value.length > 0) &&
  (typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length > 0)
const visibleDetail = (detail: string, method: string) => {
  if (!detail) return false
  try {
    const obj = JSON.parse(detail) as Record<string, unknown>
    const changes = obj['变更'] as Record<string, { 改前: unknown; 改后: unknown }> | undefined
    if (changes) return Object.entries(changes).some(([key, values]) =>
      !sameLogValue(values['改前'], values['改后'], key))
    if (obj['删除前']) return true
    if (method === 'POST') {
      const content = (obj['新建'] || obj['提交内容']) as Record<string, unknown> | undefined
      return Boolean(content && Object.values(content).some(meaningful))
    }
    return false
  } catch { return false }
}
const displaySummary = (value: string) => {
  const match = value?.match(/^([a-z_]+)=(.*)$/s)
  return match ? `${fieldLabel(match[1])}：${match[2]}` : (value || '-')
}

function DetailView({ detail, method }: { detail: string; method: string }) {
  let obj: unknown
  try { obj = JSON.parse(detail) } catch { obj = detail }
  const renderValue = (value: unknown, key = ''): React.ReactNode => {
    if (value === null || value === undefined || value === '') return '—'
    if (key === 'required_attachment_kinds') return attachmentKinds(value)
      .map((item) => ATTACHMENT_LABEL[item] || '其他附件').join('、') || '无'
    if (typeof value === 'boolean') return value ? '是' : '否'
    if (Array.isArray(value)) return value.map((item, index) =>
      <div key={index} style={{ marginBottom: 4 }}>{index + 1}. {renderValue(item)}</div>)
    if (typeof value === 'object') return <Descriptions size="small" bordered column={1}
      items={Object.entries(value as Record<string, unknown>).filter(([, item]) => meaningful(item)).map(([key, item]) => ({
        key, label: fieldLabel(key), children: renderValue(item, key),
      }))} />
    const statuses: Record<string, string> = {
      posted: '已入账', draft: '草稿', pending: '待审批/待申报',
      approved: '已通过', rejected: '已驳回', filed: '已申报', paid: '已缴纳',
    }
    const shown = key === 'status' ? (statuses[String(value)] || String(value)) : String(value)
    return <Typography.Text style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{shown}</Typography.Text>
  }
  if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
    const sections = obj as Record<string, unknown>
    const changes = sections['变更'] as Record<string, { 改前: unknown; 改后: unknown }> | undefined
    if (changes && typeof changes === 'object') {
      const changed = Object.entries(changes).filter(([key, values]) =>
        !sameLogValue(values['改前'], values['改后'], key))
      if (!changed.length) return <Typography.Text type="secondary">没有实际字段变化</Typography.Text>
      return <div style={{ padding: 12, background: '#fafafa', borderRadius: 6 }}>
        <Typography.Text strong>修改内容</Typography.Text>
        <Table rowKey="key" size="small" pagination={false} style={{ marginTop: 8 }}
          dataSource={changed.map(([key, values]) => ({ key, ...values }))}
          columns={[{ title: '字段', dataIndex: 'key', width: 180, render: fieldLabel },
            { title: '修改前', dataIndex: '改前', render: (value: unknown, row: { key: string }) => renderValue(value, row.key) },
            { title: '修改后', dataIndex: '改后', render: (value: unknown, row: { key: string }) => renderValue(value, row.key) }]} />
      </div>
    }
    if (sections['删除前'] || (method === 'POST' && (sections['新建'] || sections['提交内容']))) {
      return <div style={{ padding: 12, background: '#fafafa', borderRadius: 6 }}>
        <Typography.Text strong>{sections['删除前'] ? '删除的内容' : '新增的内容'}</Typography.Text>
        <div style={{ marginTop: 8 }}>{renderValue(sections['删除前'] || sections['新建'] || sections['提交内容'])}</div>
      </div>
    }
  }
  return <Typography.Text type="secondary">这条历史日志未保存可核对的字段变化</Typography.Text>
}

export default function Logs() {
  const now = dayjs()
  const [types, setTypes] = useState<Record<string, string>>({})
  const [actionType, setActionType] = useState<string | undefined>()
  const [reportType, setReportType] = useState<ReportType>('month')
  const [year, setYear] = useState(now.year())
  const [month, setMonth] = useState(now.month() + 1)
  const [quarter, setQuarter] = useState(Math.floor(now.month() / 3) + 1)
  const [items, setItems] = useState<LogItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(false)

  const params = useMemo(() => {
    const p: Record<string, string | number> = { year, page, page_size: 30 }
    if (actionType) p.action_type = actionType
    if (reportType === 'month') p.month = month
    if (reportType === 'quarter') p.quarter = quarter
    return p
  }, [actionType, reportType, year, month, quarter, page])

  useEffect(() => {
    setLoading(true)
    http.get('/logs', { params })
      .then((r) => { setItems(r.data.items); setTotal(r.data.total); setTypes(r.data.types) })
      .finally(() => setLoading(false))
  }, [params])

  const exportPdf = () => {
    const p: Record<string, string | number> = { year }
    if (actionType) p.action_type = actionType
    if (reportType === 'month') p.month = month
    if (reportType === 'quarter') p.quarter = quarter
    const qs = new URLSearchParams(p as Record<string, string>).toString()
    window.open(withToken(`/api/logs/export-pdf?${qs}`), '_blank')
  }

  const columns = [
    { title: '时间', dataIndex: 'created_at', width: 170,
      render: (v: string) => v.slice(0, 19).replace('T', ' ') },
    { title: '类型', dataIndex: 'action_type', width: 90,
      render: (v: string, r: LogItem) => <Tag color={TYPE_COLOR[v] || 'default'}>{r.action_type_label}</Tag> },
    { title: '操作', dataIndex: 'action', width: 170, render: (label: string, row: LogItem) => {
      const match = /^\/api\/workflow\/instances\/(\d+)$/.exec(row.path)
      return label === '审核通过交易凭证更正' && match ? <a href={`/approvals?instance_id=${match[1]}`}>{label}</a> : label
    } },
    { title: '操作人', dataIndex: 'operator', width: 90, render: (v: string) => v || '-' },
    { title: '摘要', dataIndex: 'summary', ellipsis: true, render: displaySummary },
    { title: '状态', dataIndex: 'status_code', width: 70,
      render: (v: number) => <Tag color={v < 400 ? 'green' : 'red'}>{v}</Tag> },
    { title: '耗时', dataIndex: 'duration_ms', width: 80, render: (v: number) => `${v}ms` },
    { title: '来源IP', dataIndex: 'ip', width: 120, render: (v: string) => v || '-' },
  ]

  return (
    <Card>
      <Space wrap style={{ marginBottom: 16 }}>
        <Select allowClear placeholder="全部类型" style={{ width: 130 }} value={actionType}
          onChange={(v) => { setPage(1); setActionType(v) }}
          options={Object.entries(types).map(([value, label]) => ({ value, label }))} />
        <Segmented value={reportType} onChange={(v) => { setPage(1); setReportType(v as ReportType) }}
          options={[{ label: '月', value: 'month' }, { label: '季', value: 'quarter' }, { label: '年', value: 'year' }]} />
        <DatePicker picker="year" value={dayjs().year(year)} allowClear={false}
          onChange={(v) => { if (v) { setPage(1); setYear(v.year()) } }} />
        {reportType === 'month' && (
          <Select value={month} style={{ width: 80 }} onChange={(v) => { setPage(1); setMonth(v) }}
            options={Array.from({ length: 12 }, (_, i) => ({ value: i + 1, label: `${i + 1}月` }))} />
        )}
        {reportType === 'quarter' && (
          <Select value={quarter} style={{ width: 100 }} onChange={(v) => { setPage(1); setQuarter(v) }}
            options={[1, 2, 3, 4].map((q) => ({ value: q, label: `第${q}季度` }))} />
        )}
        <Button type="primary" icon={<FilePdfOutlined />} onClick={exportPdf}>导出 PDF</Button>
      </Space>

      <Table rowKey="id" size="small" loading={loading} columns={columns} dataSource={items}
        expandable={{
          expandedRowRender: (r) => <DetailView detail={r.detail} method={r.method} />,
          rowExpandable: (r) => visibleDetail(r.detail, r.method),
        }}
        pagination={{ current: page, total, pageSize: 30, showTotal: (t) => `共 ${t} 条`, onChange: setPage }} />
    </Card>
  )
}
