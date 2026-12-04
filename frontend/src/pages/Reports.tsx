import { useEffect, useState, useMemo } from 'react'
import { Alert, Card, Tabs, Table, Tag, Segmented, Select, Button, Space, DatePicker } from 'antd'
import { DownloadOutlined, FilePdfOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import axios from 'axios'
import ReportDisclosures from '../components/ReportDisclosures'
import ReportWorkbench from '../components/ReportWorkbench'
import {
  http, withToken,
  BalanceSheet, BalanceSheetRow, OfficialReports, Statement, TrialBalance, formatAmount,
} from '../api'

// 报表里的空值(分组标题行)要留白,不能显示 0.00
const yuan = (n: number | null) => (n === null || n === undefined ? '' : formatAmount(n))

type EnterpriseForms = { company: string; period: string; notes: string[]; issues: string[];
  applicability?: {industry_label:string; required_disclosures:string[]; sources:{title:string;url:string}[]};
  sheets: {title: string; labels: string[]; rows: {item:string; current:string; previous:string;source_accounts?:string[];formula?:string;basis?:string}[]}[] }
type ReportType = 'month' | 'quarter' | 'year'

export default function Reports() {
  const now = dayjs()
  const [reportType, setReportType] = useState<ReportType>('month')
  const [year, setYear] = useState(now.year())
  const [month, setMonth] = useState(now.month() + 1)
  const [quarter, setQuarter] = useState(Math.floor(now.month() / 3) + 1)
  const [listingStatus, setListingStatus] = useState('unspecified')
  const [data, setData] = useState<OfficialReports | null>(null)
  const [worksheet, setWorksheet] = useState<{item:string; accounts:string[]; current:number; previous:number}[]>([])
  const [enterprise, setEnterprise] = useState(false)
  const [forms, setForms] = useState<EnterpriseForms | null>(null)
  const [reportBlocked, setReportBlocked] = useState(false)
  const [reportError, setReportError] = useState('')
  const [trial, setTrial] = useState<TrialBalance | null>(null)
  const [orientation, setOrientation] = useState<'auto' | 'portrait' | 'landscape'>(() =>
    (localStorage.getItem('report_pdf_orientation') as 'auto' | 'portrait' | 'landscape') || 'auto')

  const params = useMemo(() => {
    const p: Record<string, string | number> = { report_type: reportType, year, listing_status:listingStatus }
    if (reportType === 'month') p.month = month
    if (reportType === 'quarter') p.quarter = quarter
    return p
  }, [reportType, year, month, quarter, listingStatus])

  useEffect(() => {
    let active = true
    setForms(null)
    setData(null)
    setReportError('')
    http.get<{enterprise:boolean}>('/reports/profile', {params}).then(async ({data: profile}) => {
      if (!active) return
      setEnterprise(profile.enterprise)
      setReportBlocked(profile.enterprise)
      if (profile.enterprise) {
        const response = await http.get<EnterpriseForms>('/reports/enterprise', {params})
        if (active) setForms(response.data)
      } else {
        const response = await http.get<OfficialReports>('/reports/official', {params})
        if (active) setData(response.data)
      }
    }).catch((error: unknown) => {
      if (!active) return
      setReportBlocked(true)
      setReportError(axios.isAxiosError(error) && typeof error.response?.data?.detail === 'string'
        ? error.response.data.detail : '报表加载失败，请稍后重试。')
    })
    return () => { active = false }
  }, [params])

  useEffect(() => {
    let active = true
    setTrial(null)
    // 科目汇总表:与官方报表相同的本期时间口径
    const s =
      reportType === 'year' ? `${year}-01-01`
        : reportType === 'quarter' ? `${year}-${String((quarter - 1) * 3 + 1).padStart(2, '0')}-01`
          : `${year}-${String(month).padStart(2, '0')}-01`
    const eMonth = reportType === 'year' ? 12 : reportType === 'quarter' ? quarter * 3 : month
    const e = dayjs(`${year}-${String(eMonth).padStart(2, '0')}-01`).endOf('month').format('YYYY-MM-DD')
    http.get<TrialBalance>('/reports/trial-balance', { params: { start: s, end: e } }).then((r) => { if (active) setTrial(r.data) })
    return () => { active = false }
  }, [reportType, year, month, quarter])

  useEffect(() => {
    let active = true
    setWorksheet([])
    if (enterprise) http.get('/reports/enterprise-worksheet', {params}).then(r => { if (active) setWorksheet(r.data) })
    return () => { active = false }
  }, [params, enterprise])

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
        {enterprise && year>=2027 && <Select aria-label="报表准则执行类别" value={listingStatus} style={{width:250}} onChange={setListingStatus}
          options={[{value:'unspecified',label:'请选择法定报表执行类别'},{value:'nonlisted',label:'非上市企业'},
            {value:'domestic_listed',label:'境内上市企业'},{value:'cross_listed',label:'境内外同时上市及适用境外上市企业'},
            {value:'early_adopter',label:'已提前执行新列报准则'}]}/>}
        {reportType === 'month' && (
          <Select value={month} style={{ width: 90 }} onChange={setMonth}
            options={Array.from({ length: 12 }, (_, i) => ({ value: i + 1, label: `${i + 1}月` }))} />
        )}
        {reportType === 'quarter' && (
          <Select value={quarter} style={{ width: 110 }} onChange={setQuarter}
            options={[1, 2, 3, 4].map((q) => ({ value: q, label: `第${q}季度` }))} />
        )}
        {enterprise ? <Button type="primary" disabled={!forms} icon={<DownloadOutlined />} onClick={() => {
          const qs = new URLSearchParams(params as Record<string,string>)
          window.open(withToken('/api/reports/enterprise?download=true&' + qs.toString()), '_blank')
        }}>下载四表与核对说明</Button> : <>
        <Button type="primary" icon={<DownloadOutlined />} onClick={exportExcel} disabled={!data}>
          一键导出 Excel
        </Button>
        <Select value={orientation} style={{ width: 125 }} onChange={(v) => {
          setOrientation(v); localStorage.setItem('report_pdf_orientation', v)
        }} options={[{ value: 'auto', label: 'A4 自动横向' },
          { value: 'landscape', label: 'A4 横向' }, { value: 'portrait', label: 'A4 纵向' }]} />
        <Button icon={<FilePdfOutlined />} onClick={() => reportPdf(true)} disabled={!data}>预览 PDF</Button>
        <Button icon={<FilePdfOutlined />} onClick={() => reportPdf(false)} disabled={!data}>保存 PDF</Button></>}
        {data && <Tag color="blue">{data.period.label}</Tag>}
      </Space>

      {reportError && <Alert type="warning" showIcon message="当前报表模板不可用" description={reportError} />}
      {reportBlocked && !enterprise && <TrialView data={trial}/>}
      {!enterprise&&!data&&reportError&&<Tabs items={[
        {key:'disclosures',label:'数值附注与例外',children:<ReportDisclosures year={year}/>},
        {key:'workbench',label:'附注与专用核验',children:<ReportWorkbench year={year}/>},
      ]}/>}
      {forms && <Alert type="warning" showIcon
        message={forms.company + ' · ' + forms.period + ' · 单体核对版，不能直接报送'}
        description={<>{forms.notes[0]} 待核对 {forms.issues.length} 项，勾稽差额
          {forms.sheets[4].rows.some(row => Number(row.current) || Number(row.previous)) ? '非零' : '为零'}。
          <a href="/regulations/enterprise-reports-2019-current.pdf" target="_blank" rel="noreferrer">财政部格式原文</a></>} />}
      {enterprise && <Tabs key={forms ? 'forms' : 'base'} items={[
        ...(forms?.sheets.map(sheet => ({key:sheet.title, label:sheet.title, children:
          <Table rowKey="item" size="small" dataSource={sheet.rows} pagination={false} columns={[
            {title:'项目（元）', dataIndex:'item'},
            {title:sheet.labels[0], dataIndex:'current', align:'right', render:(v:string) => yuan(Number(v))},
            {title:sheet.labels[1], dataIndex:'previous', align:'right', render:(v:string) => yuan(Number(v))},
            {title:'取数依据',render:(_,r:any)=>r.formula?<details><summary>计算与来源</summary><p>{r.formula}</p><p>{r.source_accounts?.join('、')}</p><p>{r.basis}</p></details>:'—'},
          ]}/> })) || []),
        ...(forms ? [{key:'notes', label:'附注与待核对', children:<>
          {forms.notes.map(n => <p key={n}>{n}</p>)}
          {forms.applicability && <><p>{forms.applicability.industry_label}应核对披露项目</p>
            <ul>{forms.applicability.required_disclosures.map(n=><li key={n}>{n}</li>)}</ul>
            {forms.applicability.sources.map(s=><p key={s.url}><a href={s.url} target="_blank" rel="noreferrer">{s.title}</a></p>)}</>}
          <Table rowKey="item" size="small" dataSource={forms.issues.map(item => ({item}))}
            columns={[{title:'待核对事项', dataIndex:'item'}]}/>
        </>}] : []),
        {key:'disclosures',label:'数值附注与例外',children:<ReportDisclosures year={year}/>},
        {key:'workbench',label:'附注与专用核验',children:<ReportWorkbench year={year} listingStatus={listingStatus}/>},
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
            { key: 'disclosures', label: '数值附注与例外', children: <ReportDisclosures year={year}/> },
            { key: 'workbench', label: '附注与专用核验', children: <ReportWorkbench year={year}/> },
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
