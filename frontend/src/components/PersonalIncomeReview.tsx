import {useEffect, useMemo, useRef, useState} from 'react'
import {Alert, Button, Card, Collapse, DatePicker, Empty, Select, Space, Spin, Table, Tabs, Tag, Tooltip, Typography, Form, Input, InputNumber, Checkbox} from 'antd'
import {Link} from 'react-router-dom'
import dayjs from 'dayjs'
import {http, formatYuan} from '../api'

type ReviewIssue = {code: string; level: string; message: string}
type SourceVoucher = {id: number; voucher_no: string; date: string}
export type PersonalIncomeDraft = {
  tax_type: string; taxpayer_type: string; tax_item?: string; period: string
  period_start: string; period_end: string; tax_basis: number | string
  tax_amount: number | string; paid_amount?: number | string; status?: string; note?: string
}
type IncomeGroup = {
  key: string; period: string; person_key: string; person_name: string
  income_type: string; income_label: string; gross_income: number; cash_paid: number; company_tax_cash?: number
  withheld_book: number; estimated_tax: number | null; taxable_income: number | null
  formula: string; basis: string; source_vouchers: SourceVoucher[]
  issues: ReviewIssue[]; ready: boolean
}
type IncomePayment = Partial<IncomeGroup> & {id: string; voucher_id: number; voucher_no: string; payment_date: string; excluded?: boolean; company_tax_cash?: number}
type IncomeMonth = {
  period: string; income: number; estimated_tax: number | null; withheld_book: number
  filing_ids: number[]; missing_income_types?: string[]; base_due_date: string; issues: ReviewIssue[]
  has_wages: boolean; zero_wage_candidate: boolean; zero_wage_draft?: PersonalIncomeDraft | null; draft: PersonalIncomeDraft | null
}
export type ReviewData = {
  version: string; year: number; as_of: string; scope: string
  summary: {gross_income: number; estimated_tax: number | null; unresolved_count: number; wage_income: number; zero_wage_months: number}
  groups: IncomeGroup[]; payments?: IncomePayment[]; months: IncomeMonth[]
  sources: {title: string; url: string; articles?: string | string[]}[]; limitations: string[]
}

const amount = (value: number | null | undefined) => value == null ? '待核实' : formatYuan(value)
const Issues = ({issues}: {issues?: ReviewIssue[]}) => <Space direction="vertical" size={2}>
  {(issues || []).map((issue, index) => <div key={`${issue.code}-${index}`}><Tag color={issue.level === 'error' ? 'error' : issue.level === 'warning' ? 'warning' : 'blue'}>{issue.level === 'error' ? '差异' : issue.level === 'warning' ? '需核实' : '说明'}</Tag>{issue.message}</div>)}
</Space>

export default function PersonalIncomeReview({revision, onDraft, initialData}: {revision: number; initialData?:ReviewData; onDraft: (draft: PersonalIncomeDraft) => void}) {
  const [year, setYear] = useState(dayjs().year())
  const [data, setData] = useState<ReviewData | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [period, setPeriod] = useState<string>()
  const [person, setPerson] = useState<string>()
  const [incomeType, setIncomeType] = useState<string>()
  useEffect(() => {
    let current = true
    if(initialData?.year === year && refresh === 0) {setData(initialData);setError('');setLoading(false);return}
    setLoading(true); setError(''); setData(null)
    http.get<ReviewData>('/tax/personal-income', {params: {year}}).then(response => {
      if (current) setData(response.data)
    }).catch(e => {
      if (current) setError(e?.response?.data?.detail || '个人所得核对暂未加载成功，请刷新重试。')
    }).finally(() => {if (current) setLoading(false)})
    return () => {current = false}
  }, [year, revision, refresh, initialData])
  const groups = data?.groups || []
  const periods = useMemo(() => [...new Set([...groups.map(row => row.period), ...(data?.months || []).map(row => row.period)])].sort(), [groups, data?.months])
  const people = useMemo(() => [...new Map(groups.map(row => [row.person_key, row.person_name])).entries()], [groups])
  const types = useMemo(() => [...new Map(groups.map(row => [row.income_type, row.income_label])).entries()], [groups])
  const payments = (data?.payments || []).filter(row => (!period || (row.period || row.payment_date?.slice(0, 7)) === period) && (!person || row.person_key === person) && (!incomeType || row.income_type === incomeType))
  const visibleGroups = groups.filter(row => (!period || row.period === period) && (!person || row.person_key === person) && (!incomeType || row.income_type === incomeType))
  const monthRows = (data?.months || []).filter(row => !period || row.period === period)
  const controls = <Space wrap>
    <DatePicker aria-label="个人所得核对年度" picker="year" allowClear={false} value={dayjs(`${year}-01-01`)} onChange={value => {if (value) {setYear(value.year()); setPeriod(undefined); setPerson(undefined); setIncomeType(undefined)}}}/>
    <Button loading={loading} onClick={() => setRefresh(value => value + 1)}>刷新核对</Button>
  </Space>
  return <Card size="small" title="个人支付与个税自动核对" extra={controls} style={{marginBottom: 12}}>
    <Alert showIcon type="info" message="未发工资只说明工资项候选为零；支付给个人的租金、劳务等所得仍需分别核对" description="按已过账付款凭证识别收款个人及所得类别，再按适用月份和有依据的聚合范围测算。不同个人分别核对；零税款不等于零收入，候选与账内一致均不代替正式申报审核。"/>
    {error && <Alert style={{marginTop: 8}} showIcon type="warning" message={error}/>}
    {loading && <Spin style={{display: 'block', margin: 16}}/>}
    {data && <>
      <Space wrap style={{margin: '12px 0'}}>
        <Tag>账内个人收入 {amount(data.summary?.gross_income)}</Tag>
        <Tag>标准测算税额 {amount(data.summary?.estimated_tax)}</Tag>
        <Tag>工资收入 {amount(data.summary?.wage_income)}</Tag>
        <Tooltip title="这是已过账账务范围内的工资项候选，不代表这些月份没有租金、劳务等其他所得。"><Tag>未识别工资支付 {data.summary?.zero_wage_months || 0} 个月</Tag></Tooltip>
        <Tag color={data.summary?.unresolved_count ? 'warning' : 'blue'}>{data.summary?.unresolved_count || 0} 项需补证／核实</Tag>
        <Typography.Text type="secondary">核对截至 {data.as_of} · 规则 {data.version}</Typography.Text>
      </Space>
      <Space wrap style={{display: 'flex', marginBottom: 12}}>
        <Select aria-label="核对月份" allowClear placeholder="全部月份" value={period} style={{minWidth: 140}} options={periods.map(value => ({value, label: value}))} onChange={setPeriod}/>
        <Select aria-label="收款个人" showSearch optionFilterProp="label" allowClear placeholder="全部收款个人" value={person} style={{minWidth: 160}} options={people.map(([value, label]) => ({value, label}))} onChange={setPerson}/>
        <Select aria-label="所得类别" allowClear placeholder="全部所得类别" value={incomeType} style={{minWidth: 160}} options={types.map(([value, label]) => ({value, label}))} onChange={setIncomeType}/>
      </Space>
      <Tabs items={[
        {key: 'months', label: '按月核对申报', children: <>
          <Typography.Paragraph type="secondary">月份按扣缴资料核对；基础申报日不包含节假日顺延判断。已有记录与未覆盖所得分别列示；只补充后端明确未覆盖的所得候选，避免重复申报。“带入未保存申报”只填写编辑框，不自动保存或提交。</Typography.Paragraph>
          <Table size="small" rowKey="period" dataSource={monthRows} pagination={{pageSize: 6}} scroll={{x: 900}} columns={[
            {title: '所得月份', dataIndex: 'period', width: 110},
            {title: '识别收入额', dataIndex: 'income', align: 'right', render: amount},
            {title: '标准测算税额', dataIndex: 'estimated_tax', align: 'right', render: value => <Tooltip title="按不同收款个人及所得类别分别测算后汇总，不按月总收入统一减一次费用。缺参数时保留待核实。"><span>{amount(value)}</span></Tooltip>},
            {title: '账内已扣', dataIndex: 'withheld_book', align: 'right', render: amount},
            {title: '工资项', render: (_, row) => row.has_wages ? <Tag>有工资证据</Tag> : row.zero_wage_candidate ? <Space direction="vertical" size={4}>
              <Tooltip title="仅在当前已过账账务范围未识别出工资支付；须核对人员登记及工资册，不代表租赁等其他所得无须申报。"><Tag color="blue">未发现工资支付</Tag></Tooltip>
              {row.zero_wage_draft && <Tooltip title="只带入未保存的工资零收入候选，须核对人员登记和工资册；不覆盖租赁等其他所得，不自动保存或申报。"><Button size="small" onClick={() => onDraft(row.zero_wage_draft!)}>带入工资零收入候选</Button></Tooltip>}
            </Space> : '待核实'},
            {title: '基础申报日', dataIndex: 'base_due_date', render: value => value || '待核实'},
            {title: '申报衔接', render: (_, row) => <Space direction="vertical" size={4}>
              {Boolean(row.filing_ids?.length) && <Tag color="blue">已有 {row.filing_ids.length} 条记录</Tag>}
              {row.missing_income_types?.map(income => <Tag key={income} color="warning">未覆盖：{income}</Tag>)}
              {row.draft ? <Button size="small" onClick={() => onDraft(row.draft!)}>{row.filing_ids?.length ? '补充未覆盖所得候选' : '带入未保存申报'}</Button> : !row.filing_ids?.length || row.missing_income_types?.length ? <Typography.Text type="secondary">先处理缺证</Typography.Text> : null}
            </Space>},
          ]} expandable={{expandedRowRender: row => <Issues issues={row.issues}/>, rowExpandable: row => Boolean(row.issues?.length)}}/>
        </>},
        {key: 'payments', label: '逐笔付款与排除依据', children: <Table size="small" rowKey="id" dataSource={payments} pagination={{pageSize: 8}} scroll={{x: 850}} columns={[
          {title: '支付日期', dataIndex: 'payment_date', width: 110},
          {title: '收款个人', dataIndex: 'person_name', render: value => value || '收款人待核实'},
          {title: '判定类型', dataIndex: 'income_label', render: value => value || '待识别'},
          {title: '个人实付候选', dataIndex: 'cash_paid', align: 'right', render: (value, row) => <><div>{amount(value)}</div>{Boolean(row.company_tax_cash) && <Typography.Text type="secondary">另列企业税费 {amount(row.company_tax_cash)}</Typography.Text>}</>},
          {title: '识别收入', dataIndex: 'gross_income', align: 'right', render: amount},
          {title: '处理', render: (_, row) => <Tag color={row.excluded ? 'blue' : row.ready ? 'default' : 'warning'}>{row.excluded ? '非所得／暂不计入' : row.ready ? '已识别候选' : '需复核'}</Tag>},
          {title: '来源', render: (_, row) => row.voucher_id ? <Link to={`/vouchers/${row.voucher_id}`}>{row.voucher_no || '查看凭证'}</Link> : '来源待补'},
        ]} expandable={{expandedRowRender: row => <Space direction="vertical"><div>{row.basis || '请核对实际支付性质与原始凭证。'}</div><div>{row.formula}</div><Issues issues={row.issues}/></Space>}}/>},
        {key: 'people', label: '按个人／所得查看依据', children: <>
          {(person || incomeType) && <Typography.Paragraph type="secondary">个人与所得筛选用于下表查看来源；上方月度合计始终保留完整月度范围，避免误把筛选结果当申报总额。</Typography.Paragraph>}
          <Table size="small" rowKey="key" dataSource={visibleGroups} pagination={{pageSize: 8}} scroll={{x: 900}} columns={[
            {title: '月份', dataIndex: 'period', width: 100},
            {title: '收款个人', dataIndex: 'person_name'},
            {title: '所得类别', dataIndex: 'income_label'},
            {title: '税前收入', dataIndex: 'gross_income', align: 'right', render: amount},
            {title: '个人实付候选', dataIndex: 'cash_paid', align: 'right', render: (value, row) => <><div>{amount(value)}</div>{Boolean(row.company_tax_cash) && <Typography.Text type="secondary">另列企业税费 {amount(row.company_tax_cash)}</Typography.Text>}</>},
            {title: '账内已扣', dataIndex: 'withheld_book', align: 'right', render: amount},
            {title: '标准测算', dataIndex: 'estimated_tax', align: 'right', render: (value, row) => <Tooltip title={<div>{row.formula}<div>{row.basis}</div></div>}><span>{amount(value)}</span></Tooltip>},
            {title: '核验状态', render: (_, row) => <Tag color={row.ready ? 'blue' : 'warning'}>{row.ready ? '可查看测算依据' : '需补证／复核'}</Tag>},
          ]} expandable={{expandedRowRender: row => <Space direction="vertical" style={{width: '100%'}}>
            <div><b>计算：</b>{row.formula || '缺少必要参数，暂不计算'}</div>
            <div><b>应纳所得额：</b>{amount(row.taxable_income)}</div>
            <div><b>判断依据：</b>{row.basis || '请核对原始凭证与实际收款性质'}</div>
            <Space wrap><b>来源凭证：</b>{row.source_vouchers?.map(source => <Link key={source.id} to={`/vouchers/${source.id}`}>{source.voucher_no}（{source.date}）</Link>)}</Space>
            <Issues issues={row.issues}/>
          </Space>}} locale={{emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选下没有已识别的个人付款；不据此推断账外没有支付。"/>}}/>
        </>},
      ]}/>
      <Collapse ghost items={[{key: 'basis', label: '查看适用依据与核对边界', children: <Space direction="vertical">
        {typeof data.scope === 'string' && data.scope && <Typography.Text>{data.scope}</Typography.Text>}
        {data.sources?.map(source => <div key={source.url}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a>{source.articles && <span> · {Array.isArray(source.articles) ? source.articles.join('、') : source.articles}</span>}</div>)}
        {data.limitations?.map((text, index) => <Typography.Text key={index} type="secondary">{text}</Typography.Text>)}
      </Space>}]}/>
    </>}
    <Collapse ghost items={[{key: 'given-facts-preview', label: '给定已核事实测算（不改历史记录）', children: <GivenFactsPreview/>}]}/>
  </Card>
}


type GivenFactsResult = {
  estimated_tax: number | null; taxable_income: number | null; ready: boolean
  formula: string; pending: string[]; sources?: {title: string; url: string; articles?: string | string[]}[]
}
const INCOME_OPTIONS = [
  ['rental', '财产租赁所得'], ['salary', '工资薪金所得'], ['labor', '劳务报酬所得'],
  ['manuscript', '稿酬所得'], ['royalty', '特许权使用费所得'], ['interest', '利息、股息、红利所得'],
  ['transfer', '财产转让所得'], ['incidental', '偶然所得'],
].map(([value, label]) => ({value, label}))
const SALARY_FACTS = [
  ['cumulative_income', '累计收入'], ['cumulative_deduction', '累计减除费用及专项等扣除（不含免税收入）'],
  ['cumulative_withheld', '累计已预扣税额'], ['cumulative_exempt', '累计免税收入（可选）'],
  ['cumulative_relief', '累计减免税额（可选）'],
]
const RENTAL_FACTS = [
  ['tax_exclusive_income', '已核不含增值税收入'], ['deductible_taxes', '准予扣除的相关税费（可选）'],
  ['repairs', '已核本次修缮扣除额（可选）'],
]

function GivenFactsPreview() {
  const [form] = Form.useForm()
  const kind = Form.useWatch('income_type', form)
  const assetType = Form.useWatch(['facts', 'asset_type'], form)
  const [result, setResult] = useState<GivenFactsResult | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const requestVersion = useRef(0)
  useEffect(() => () => {requestVersion.current += 1}, [])
  const residentNeeded = ['salary', 'labor', 'manuscript', 'royalty'].includes(kind)
  const changed = () => {requestVersion.current += 1; setResult(null); setError(''); setLoading(false)}
  const preview = async () => {
    const values = await form.validateFields().catch(() => null)
    if (!values) return
    const facts: Record<string, string | boolean> = {
      confirmed: values.facts?.confirmed === true,
      facts_source: values.facts?.facts_source?.trim() || '',
    }
    if (residentNeeded) facts.resident_confirmed = values.facts?.resident_confirmed === true
    const fields = kind === 'salary' ? SALARY_FACTS : kind === 'rental' ? RENTAL_FACTS : []
    for (const [key] of fields) {
      const value = values.facts?.[key]
      if (value !== undefined && value !== null && value !== '') facts[key] = String(value)
    }
    if (kind === 'rental') facts.asset_type = values.facts?.asset_type || 'unconfirmed'
    const version = ++requestVersion.current
    setLoading(true); setError(''); setResult(null)
    try {
      const response = await http.post<GivenFactsResult>('/tax/personal-income/preview', {
        income_type: kind, gross_income: String(values.gross_income), facts,
      })
      if (requestVersion.current === version) setResult(response.data)
    } catch (e: any) {
      if (requestVersion.current === version) {
        const detail = e?.response?.data?.detail
        setError(typeof detail === 'string' ? detail : '测算资料未通过校验或暂时无法计算，请检查金额与来源后重试。')
      }
    } finally {if (requestVersion.current === version) setLoading(false)}
  }
  return <Space direction="vertical" style={{width: '100%'}}>
    <Alert type="info" showIcon message="仅按给定事实做临时测算，不改历史记录" description="参数不会保存，不会修改来源凭证、申报记录或税务状态，也不会自动让现有联审通过。测算不是正式报送或专业签收；税率与法定阈值由后台版本化规则提供，不在此改写。"/>
    <Form form={form} layout="vertical" onValuesChange={changed} initialValues={{income_type: 'rental', facts: {asset_type: 'unconfirmed', confirmed: false, resident_confirmed: false}}}>
      <Space align="start" wrap>
        <Form.Item name="income_type" label="所得类别" rules={[{required: true, message: '请选择所得类别'}]}>
          <Select aria-label="给定事实所得类别" style={{width: 200}} options={INCOME_OPTIONS}/>
        </Form.Item>
        <Form.Item name="gross_income" label="本月／本次完整税前收入（元）" rules={[{required: true, message: '请填写已核税前收入，未知时暂不测算'}]}>
          <InputNumber aria-label="给定事实税前收入" stringMode min="0" precision={2} style={{width: 240}} placeholder="已核实际金额；未知留空"/>
        </Form.Item>
        {kind === 'rental' && <Form.Item name={['facts', 'asset_type']} label="出租财产类型">
          <Select aria-label="出租财产类型" style={{width: 220}} options={[{value: 'unconfirmed', label: '尚未核实'}, {value: 'movable', label: '动产（汽车、实体设备等）'}, {value: 'housing', label: '住房（当前不计算）'}]}/>
        </Form.Item>}
      </Space>
      {kind === 'rental' && assetType === 'housing' && <Alert showIcon type="warning" message="住房目前不在此入口自动计算，请核对住房优惠、地区口径及允许扣除资料。" style={{marginBottom: 12}}/>}
      {(kind === 'salary' || kind === 'rental') && <Space wrap align="start">{(kind === 'salary' ? SALARY_FACTS : RENTAL_FACTS).map(([key, label]) => <Form.Item key={key} name={['facts', key]} label={`${label}（元）`}>
        <InputNumber aria-label={label} stringMode min="0" precision={2} style={{width: 230}} placeholder="未知留空；已核为零才填0"/>
      </Form.Item>)}</Space>}
      <Form.Item name={['facts', 'facts_source']} label="事实及参数来源" extra="填写工资册／合同／回单／扣除凭证的可追溯依据；不要填密码、密钥等认证资料。">
        <Input.TextArea aria-label="给定事实来源" rows={2} maxLength={1000} placeholder="来源编号、所属月份、对象与项目归集，以及扣除的核验依据"/>
      </Form.Item>
      {residentNeeded && <Form.Item name={['facts', 'resident_confirmed']} valuePropName="checked">
        <Checkbox>已核实适用居民个人算法</Checkbox>
      </Form.Item>}
      <Form.Item name={['facts', 'confirmed']} valuePropName="checked">
        <Checkbox>已核本月／本次完整税前收入及不含增值税口径、对象／项目归集、扣除与来源</Checkbox>
      </Form.Item>
      <Button loading={loading} onClick={() => void preview()}>按给定事实测算</Button>
    </Form>
    {error && <Alert type="warning" showIcon message={error}/>}
    {result && <Card size="small" title={<Space wrap><span>给定事实测算结果</span><Tag color={result.ready ? 'blue' : 'warning'}>{result.ready ? '仅此输入满足测算条件' : '仍有资料待补'}</Tag></Space>}>
      <Space direction="vertical" style={{width: '100%'}}>
        <div>应纳税所得额：{amount(result.taxable_income)}；测算税额：{amount(result.estimated_tax)}</div>
        <div><b>公式：</b>{result.formula || '资料不足，暂不计算'}</div>
        {result.pending?.map((text, index) => <Alert key={index} showIcon type="warning" message={text}/>)}
        {result.sources?.map(source => <div key={source.url}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a>{source.articles && <span> · {Array.isArray(source.articles) ? source.articles.join('、') : source.articles}</span>}</div>)}
        <Typography.Text type="secondary">本结果不保存参数，不更新历史联审状态，也不代替正式申报核验。</Typography.Text>
      </Space>
    </Card>}
  </Space>
}
