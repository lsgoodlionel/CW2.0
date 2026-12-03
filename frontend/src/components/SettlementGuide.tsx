import { useEffect, useState } from 'react'
import { Alert, Button, Collapse, Empty, Input, Segmented, Space, Spin, Tag, Typography } from 'antd'
import { http } from '../api'

type Rule = {
  id: string
  title: string
  industries: string[]
  required: string
  exceptions: string
  automation: string
  sources: { title: string; url: string; section: string }[]
}
type Catalog = { industry: string; standard: string | null; rules: Rule[] }
type Part = { label: string; weight: string }
type Allocation = { rows: (Part & { amount: string })[]; total: string; basis: string; tax_note: string }

const industries: Record<string, string> = {
  all: '各行业', general: '通用', technology: '科技信息', manufacturing: '制造', trade: '商贸',
  construction: '建筑施工', agriculture: '农林牧渔', logistics: '物流运输', hospitality: '住宿餐饮',
  energy: '能源', leasing: '租赁', insurance: '保险', finance: '金融', service: '商务服务',
}

function AllocationCalculator() {
  const [total, setTotal] = useState('')
  const [parts, setParts] = useState<Part[]>([{ label: '', weight: '' }, { label: '', weight: '' }])
  const [result, setResult] = useState<Allocation>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  function change(next: Part[], nextTotal = total) {
    setParts(next)
    setTotal(nextTotal)
    setResult(undefined)
    setError('')
  }

  async function calculate() {
    const rows = parts.map(p => ({ label: p.label.trim(), weight: p.weight.trim() }))
    if (!/^\d{1,16}(?:\.\d{1,2})?$/.test(total.trim()) || !/[1-9]/.test(total)) {
      setError('请输入大于零的总金额，最多保留两位小数。')
      return
    }
    if (rows.some(p => !p.label || !/^\d{1,10}(?:\.\d{1,6})?$/.test(p.weight) || !/[1-9]/.test(p.weight))) {
      setError('请填写每行的受益对象和正数权重，权重最多保留六位小数。')
      return
    }
    setBusy(true)
    setError('')
    try {
      const { data } = await http.post<Allocation>('/intake/allocation-preview', { total: total.trim(), parts: rows })
      setResult(data)
    } catch {
      setResult(undefined)
      setError('试算失败，请核对金额和各行权重后重试。')
    } finally { setBusy(false) }
  }

  return <Space direction="vertical" style={{ width: '100%' }}>
    <Typography.Text type="secondary">同一企业内按已核实的用量、面积、人数或受益比例填写相对权重，例如 3 和 2。试算不保存、不生成分录。</Typography.Text>
    <Input style={{ maxWidth: 360 }} addonBefore="待分摊金额" suffix="元" inputMode="decimal" aria-label="待分摊金额"
      disabled={busy} value={total} onChange={e => change(parts, e.target.value)} />
    {parts.map((p, i) => <Space key={i} wrap size={6}>
      <Input aria-label={`第${i + 1}行受益对象`} placeholder={`部门或成本中心 ${i + 1}`} maxLength={80} disabled={busy}
        value={p.label} onChange={e => change(parts.map((row, j) => i === j ? { ...row, label: e.target.value } : row))} />
      <Input aria-label={`第${i + 1}行权重`} placeholder="相对权重" inputMode="decimal" style={{ width: 120 }} disabled={busy}
        value={p.weight} onChange={e => change(parts.map((row, j) => i === j ? { ...row, weight: e.target.value } : row))} />
      <Button type="text" disabled={busy || parts.length <= 1} onClick={() => change(parts.filter((_, j) => i !== j))}>移除</Button>
      {result && <Typography.Text strong>{result.rows[i].amount} 元</Typography.Text>}
    </Space>)}
    <Space wrap>
      <Button disabled={busy || parts.length >= 100} onClick={() => change([...parts, { label: '', weight: '' }])}>增加一行</Button>
      <Button type="primary" loading={busy} onClick={() => void calculate()}>试算分摊</Button>
    </Space>
    {error && <Alert type="warning" showIcon message={error} />}
    {result && <Alert type="info" showIcon message={`分摊合计 ${result.total} 元`}
      description={<>{result.basis}。<br />{result.tax_note}</>} />}
  </Space>
}

function CatalogBrowser() {
  const [data, setData] = useState<Catalog>()
  const [all, setAll] = useState(false)
  const [query, setQuery] = useState('')
  const [retry, setRetry] = useState(0)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    setFailed(false)
    http.get<Catalog>('/intake/settlement-catalog', { signal: controller.signal })
      .then(response => { if (!controller.signal.aborted) setData(response.data) })
      .catch(() => { if (!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [retry])

  if (failed) return <Alert type="warning" message="结算指南加载失败，不影响上传。"
    action={<Button size="small" onClick={() => setRetry(v => v + 1)}>重新加载</Button>} />
  if (!data) return <Spin size="small" />
  const standard = data.standard === 'small' ? '小企业会计准则' : data.standard === 'enterprise' ? '企业会计准则' : '会计准则待确认'
  const rows = data.rules.filter(r => (all || r.industries.includes('all') || r.industries.includes(data.industry))
    && [r.title, r.required, r.exceptions, r.automation, ...r.sources.map(s => s.title),
      ...r.industries.map(key => industries[key] || '')].join(' ').includes(query.trim()))
  return <Space direction="vertical" style={{ width: '100%' }}>
    <Space wrap>
      <Segmented value={all ? '全部行业' : '本企业适用'} options={['本企业适用', '全部行业']}
        onChange={value => setAll(value === '全部行业')} />
      <Input allowClear aria-label="搜索结算场景或资料" placeholder="搜索场景、所需原件或文件" style={{ maxWidth: 250 }}
        value={query} onChange={e => setQuery(e.target.value)} />
      <Typography.Text type="secondary">{industries[data.industry] || '通用'} · {standard} · {rows.length} 项</Typography.Text>
    </Space>
    <Typography.Text type="secondary">按企业信息筛选。以下是产品整理的证据清单，具体处理以本账套已批准规则及适用规定为准。</Typography.Text>
    {rows.length ? <Collapse accordion size="small" items={rows.map(rule => ({
      key: rule.id,
      label: <Space wrap>{rule.title}{rule.industries.map(key => <Tag key={key}>{industries[key] || '其他行业'}</Tag>)}</Space>,
      children: <Space direction="vertical" size={4}>
        <span><strong>请准备　</strong>{rule.required}</span>
        <span><strong>系统处理　</strong>{rule.automation}</span>
        <span><strong>需要复核　</strong>{rule.exceptions}</span>
        {rule.sources.map(src => <Typography.Link key={src.url + src.section} href={src.url}
          target="_blank" rel="noopener noreferrer">{src.title} · {src.section} ↗</Typography.Link>)}
      </Space>,
    }))} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="未找到匹配场景，可切换全部行业或更换关键词。" />}
  </Space>
}

export default function SettlementGuide() {
  return <Collapse size="small" items={[
    { key: 'guide', label: '结算指南 · 所需原件、例外及法规原文', children: <CatalogBrowser /> },
    { key: 'allocation', label: '同一企业费用分摊试算', children: <AllocationCalculator /> },
  ]} />
}
