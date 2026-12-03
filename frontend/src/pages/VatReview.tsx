import { useEffect, useRef, useState } from 'react'
import { Alert, Button, Collapse, DatePicker, InputNumber, Space, Table } from 'antd'
import dayjs from 'dayjs'
import { http } from '../api'

type Check = {key:string; label:string; book:string; delta:string|null}
type Data = {checks:Check[]; lines:Record<string,string>[]; issues:string[];
  estimate:null | {general:string; carry:string; simple:string; total:string}}

export default function VatReview() {
  const [period, setPeriod] = useState(dayjs())
  const [values, setValues] = useState<Record<string,string|null>>({})
  const [data, setData] = useState<Data>()
  const [dirty, setDirty] = useState(false)
  const [error, setError] = useState('')
  const seq = useRef(0)
  async function load(numbers: typeof values) {
    const id = ++seq.current
    setDirty(true)
    setError('')
    try {
      const r = await http.post<Data>('/tax/report/vat-general/review',
        {year:period.year(), month:period.month()+1, ...numbers})
      if (seq.current === id) { setData(r.data); setDirty(false) }
    } catch (e) {
      const detail = (e as {response?:{data?:{detail?:unknown}}}).response?.data?.detail
      if (seq.current === id) setError(typeof detail === 'string' ? detail : '请核对年度、金额及账套身份')
    }
  }
  useEffect(() => { setData(undefined); setValues({}); void load({}) }, [period])
  const amount = (key:string, label:string) => <InputNumber<string> stringMode aria-label={label}
    value={values[key] ?? null} min="0" precision={2} style={{width:160}} placeholder="无发生填 0"
    onChange={v => { ++seq.current; setDirty(true); setValues(old => ({...old,[key]:v})) }} />
  const result = data?.estimate
  return <Space direction="vertical" style={{width:'100%'}}>
    <Alert showIcon type="info" message="一般纳税人月度账税核对 · 2026–2027 · 金额单位元"
      description="取已过账应交税费或应交税金明细，混合税率按税额汇总。对照税务平台填写销项、已确认可抵扣进项（转出前）、转出及简易计税应纳额。跨期、红冲、退税、预缴、差额和其他调整须另核。仅临时测算，不写申报记录。"/>
    <Space wrap>
      <DatePicker picker="month" value={period} allowClear={false} onChange={v => v && setPeriod(v)}/>
      上期留抵 {amount('opening','上期留抵')}
      <Button type="primary" onClick={() => load(values)}>刷新账簿并核对</Button>
      <a href="https://www.mof.gov.cn/zcsjtsgb/gfxwj/201612/t20161203_3583467.htm" target="_blank" rel="noreferrer">税额明细依据</a>
    </Space>
    {error && <Alert type="error" message={error}/>}
    {data && <>
      <Table size="small" scroll={{x:560}} pagination={false} dataSource={data.checks} columns={[
        {title:'项目',dataIndex:'label'}, {title:'账面净额',dataIndex:'book'},
        {title:'税务核对数',render:(_,row) => amount(row.key,row.label)},
        {title:'账面减税务',render:(_,row) => dirty ? '待刷新' : row.delta ?? '待填写'},
      ]}/>
      {!dirty && (result ? <Alert type="success" message={`一般计税 ${result.general}，结转留抵 ${result.carry}，简易计税 ${result.simple}，合计应纳估算 ${result.total}（未扣预缴）`}/>
        : <Alert type="warning" message={data.issues.join('、')}/>)}
      <Collapse items={[{key:'details',label:'查看归集分录与例外',children:
        <Table size="small" scroll={{x:720}} rowKey={r => [r.date,r.no,r.index].join('/')} dataSource={data.lines}
          columns={Object.entries({date:'日期',no:'凭证',index:'行',sub:'明细',debit:'借方',credit:'贷方',action:'处理'}).map(([dataIndex,title])=>({dataIndex,title}))}/>
      }]}/>
    </>}
  </Space>
}
