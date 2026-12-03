import { useEffect, useState, useMemo } from 'react'
import { Alert, Card, Tabs, Table, Tag, Segmented, Select, Button, Space, DatePicker } from 'antd'
import { DownloadOutlined, FilePdfOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import axios from 'axios'
import {
  http, withToken,
  BalanceSheet, BalanceSheetRow, OfficialReports, Statement, TrialBalance, formatAmount,
} from '../api'

// 报表里的空值(分组标题行)要留白,不能显示 0.00
const yuan = (n: number | null) => (n === null || n === undefined ? '' : formatAmount(n))

type ReportType = 'month' | 'quarter' | 'year'

export default function Reports() {
  const now = dayjs()
  const [reportType, setReportType] = useState<ReportType>('month')
  const [year, setYear] = useState(now.year())
  const [month, setMonth] = useState(now.month() + 1)
  const [quarter, setQuarter] = useState(Math.floor(now.month() / 3) + 1)
  const [data, setData] = useState<OfficialReports | null>(null)
  const [worksheet, setWorksheet] = useState<{item:string; accounts:string[]; current:number; previous:number}[]>([])
  const [reportBlocked, setReportBlocked] = useState(false)
  const [reportError, setReportError] = useState('')
  const [trial, setTrial] = useState<TrialBalance | null>(null)
  const [orientation, setOrientation] = useState<'auto' | 'portrait' | 'landscape'>(() =>
    (localStorage.getItem('report_pdf_orientation') as 'auto' | 'portrait' | 'landscape') || 'auto')

  const params = useMemo(() => {
    const p: Record<string, string | number> = { report_type: reportType, year }
    if (reportType === 'month') p.month = month
    if (reportType === 'quarter') p.quarter = quarter
    return p
  }, [reportType, year, month, quarter])

  useEffect(() => {
    http.get<OfficialReports>('/reports/official', { params }).then((r) => { setData(r.data); setReportBlocked(false); setReportError('') })
      .catch((error: unknown) => {
        setData(null)
        const blocked = axios.isAxiosError(error) && error.response?.status === 409
        setReportBlocked(blocked)
        setReportError(blocked ? error.response?.data?.detail || '会小企 01/02/03 模板不能用于企业会计准则账套。请在财务规则页面查看科目对照与迁移预览。' : '报表加载失败，请稍后重试。')
      })
  }, [params])

  useEffect(() => {
    // 科目汇总表:与官方报表相同的本期时间口径
    const s =
      reportType === 'year' ? `${year}-01-01`
        : reportType === 'quarter' ? `${year}-${String((quarter - 1) * 3 + 1).padStart(2, '0')}-01`
          : `${year}-${String(month).padStart(2, '0')}-01`
    const eMonth = reportType === 'year' ? 12 : reportType === 'quarter' ? quarter * 3 : month
    const e = dayjs(`${year}-${String(eMonth).padStart(2, '0')}-01`).endOf('month').format('YYYY-MM-DD')
    http.get<TrialBalance>('/reports/trial-balance', { params: { start: s, end: e } }).then((r) => setTrial(r.data))
  }, [reportType, year, month, quarter])

  useEffect(() => {
    let active = true
    setWorksheet([])
    if (reportBlocked) http.get('/reports/enterprise-worksheet', {params}).then(r => { if (active) setWorksheet(r.data) })
    return () => { active = false }
  }, [params, reportBlocked])

  const exportExcel = () => {
    const qs = new URLSearchParams(params as Record<string, string>).toString()
    window.open(withToken(`/api/reports/export-excel?${qs}`), '_blank')
  }
  const reportPdf = (preview: boolean) => {
    const qs = new URLSearchParams({ ...params, orientation, preview: String(preview) } as Record<string, string>).toString()
    window.open(withToken(`/api/reports/export-pdf?${qs}`), '_blank')
  }

  return (
    <Card>
      <Space wrap style={{ marginBottom: 16 }}>
        <Segmented value={reportType} onChange={(v) => setReportType(v as ReportType)}
          options={[{ label: '月报', value: 'month' }, { label: '季报', value: 'quarter' }, { label: '年报', value: 'year' }]} />
        <DatePicker picker="year" value={dayjs().year(year)} allowClear={false}
          onChange={(v) => v && setYear(v.year())} />
        {reportType === 'month' && (
          <Select value={month} style={{ width: 90 }} onChange={setMonth}
            options={Array.from({ length: 12 }, (_, i) => ({ value: i + 1, label: `${i + 1}月` }))} />
        )}
        {reportType === 'quarter' && (
          <Select value={quarter} style={{ width: 110 }} onChange={setQuarter}
            options={[1, 2, 3, 4].map((q) => ({ value: q, label: `第${q}季度` }))} />
        )}
        <Button type="primary" icon={<DownloadOutlined />} onClick={exportExcel} disabled={reportBlocked}>
          一键导出 Excel
        </Button>
        <Select value={orientation} style={{ width: 125 }} onChange={(v) => {
          setOrientation(v); localStorage.setItem('report_pdf_orientation', v)
        }} options={[{ value: 'auto', label: 'A4 自动横向' },
          { value: 'landscape', label: 'A4 横向' }, { value: 'portrait', label: 'A4 纵向' }]} />
        <Button icon={<FilePdfOutlined />} onClick={() => reportPdf(true)} disabled={reportBlocked}>预览 PDF</Button>
        <Button icon={<FilePdfOutlined />} onClick={() => reportPdf(false)} disabled={reportBlocked}>保存 PDF</Button>
        {data && <Tag color="blue">{data.period.label}</Tag>}
      </Space>

      {reportError && <Alert type="warning" showIcon message="当前报表模板不可用" description={reportError} />}
      {reportBlocked && <Tabs items={[
        {key:'worksheet', label:'一般企业归集底稿', children:<>
          <p>参考财会〔2019〕6号附件2，仅供非金融企业核对。借正贷负，余额比较上年末，损益比较上年同期。含结转分录，未作重分类或减值分摊，不能直接报送。</p>
          <Table rowKey="item" dataSource={worksheet} columns={[
            {title:'项目', dataIndex:'item'}, {title:'来源', dataIndex:'accounts', render:(v:string[]) => v.join('、')},
            {title:'期末 / 本期', dataIndex:'current', render:yuan}, {title:'比较期', dataIndex:'previous', render:yuan},
          ]}/>
        </>}, {key:'trial', label:'科目汇总', children:<TrialView data={trial}/>},
      ]} />}
      {data && (
        <Tabs
          items={[
            { key: 'bs', label: '资产负债表', children: <BalanceSheetView data={data.balance_sheet} /> },
            { key: 'is', label: '利润表', children: <StatementView data={data.income} /> },
            { key: 'cf', label: '现金流量表', children: <StatementView data={data.cashflow} /> },
            { key: 'tb', label: '科目汇总表', children: <TrialView data={trial} /> },
          ]}
        />
      )}
    </Card>
  )
}

const styleFont = (s: string) =>
  ['total', 'grand', 'header', 'head'].includes(s) ? { fontWeight: 600 as const } : {}

// 按层级缩进显示项目名称(还原模板上下级隶属关系)
function LabelCell({ label, style, indent }: { label?: string; style?: string; indent?: number | null }) {
  return (
    <span style={{ ...styleFont(style || ''), paddingLeft: (indent || 0) * 18, display: 'inline-block' }}>
      {label}
    </span>
  )
}

function BalanceSheetView({ data }: { data: BalanceSheet }) {
  const n = Math.max(data.assets.length, data.rights.length)
  const merged = Array.from({ length: n }, (_, i) => ({
    key: i, a: data.assets[i], r: data.rights[i],
  }))
  const cell = (row: BalanceSheetRow | undefined, field: 'end' | 'begin') =>
    row && row[field] !== null ? yuan(row[field]) : ''
  return (
    <>
      <Tag color={data.balanced ? 'green' : 'red'} style={{ marginBottom: 12 }}>
        {data.balanced ? `资产 = 负债 + 所有者权益 ✓（${yuan(data.asset_total)} 元）` : '未平衡 ✗'}
      </Tag>
      <Table rowKey="key" size="small" pagination={false} dataSource={merged} bordered
        columns={[
          { title: '资产', dataIndex: ['a', 'label'], render: (_, r) => <LabelCell label={r.a?.label} style={r.a?.style} indent={r.a?.indent} /> },
          { title: '行次', width: 46, align: 'center', render: (_, r) => r.a?.line ?? '' },
          { title: '期末余额', width: 120, align: 'right', render: (_, r) => cell(r.a, 'end') },
          { title: '年初余额', width: 120, align: 'right', render: (_, r) => cell(r.a, 'begin') },
          { title: '负债和所有者权益', dataIndex: ['r', 'label'], render: (_, r) => <LabelCell label={r.r?.label} style={r.r?.style} indent={r.r?.indent} /> },
          { title: '行次', width: 46, align: 'center', render: (_, r) => r.r?.line ?? '' },
          { title: '期末余额', width: 120, align: 'right', render: (_, r) => cell(r.r, 'end') },
          { title: '年初余额', width: 120, align: 'right', render: (_, r) => cell(r.r, 'begin') },
        ]} />
    </>
  )
}

function StatementView({ data }: { data: Statement }) {
  return (
    <Table rowKey="line" size="small" pagination={false} dataSource={data.rows} bordered
      rowClassName={(r) => (r.line === null ? 'report-header-row' : '')}
      columns={[
        { title: '项目', dataIndex: 'label', render: (v, r) => <LabelCell label={v} style={r.style} indent={r.indent} /> },
        { title: '行次', dataIndex: 'line', width: 56, align: 'center', render: (v) => v ?? '' },
        { title: data.col1_label, dataIndex: 'col1', width: 150, align: 'right', render: (v, r) => <span style={styleFont(r.style)}>{yuan(v)}</span> },
        { title: data.col2_label, dataIndex: 'col2', width: 150, align: 'right', render: (v, r) => <span style={styleFont(r.style)}>{yuan(v)}</span> },
      ]} />
  )
}

function TrialView({ data }: { data: TrialBalance | null }) {
  if (!data) return null
  return (
    <>
      <Tag color={data.balanced ? 'green' : 'red'} style={{ marginBottom: 12 }}>
        {data.balanced ? `试算平衡 ✓ 借贷各 ${yuan(data.total_debit)}` : '试算不平衡 ✗'}
      </Tag>
      <Table rowKey="code" size="small" pagination={false} dataSource={data.rows} bordered
        columns={[
          { title: '科目', render: (_, r) => `${r.code} ${r.name}` },
          { title: '借方发生额', dataIndex: 'debit', align: 'right', render: yuan },
          { title: '贷方发生额', dataIndex: 'credit', align: 'right', render: yuan },
          { title: '余额', dataIndex: 'balance', align: 'right', render: yuan },
        ]} />
    </>
  )
}
