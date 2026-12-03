import { useState } from 'react'
import { Alert, Button, Collapse, Descriptions, Input, InputNumber, Select, Space, Table, Typography } from 'antd'
import { useNavigate } from 'react-router-dom'
import { http } from '../api'

const kinds = ['分次付款','分次收款','预付退款','预收退款','预付结转','差额结算']
type Balance = { origin_no: string; line_no: number; original: string; posted: string; reserved: string; current: string; remaining: string }
type Plan = {
  token: string
  balances: Balance[]
  proposal: {
    note: string
    entries: { account_name: string; sub_account: string; debit: string; credit: string }[]
    ready_to_save: boolean
    missing: string[]
  }
}

export default function SettlementOperationsReview({id, invoice, selectedIds, disabled}: {
  id: number; invoice: boolean; selectedIds: number[]; disabled: boolean
}) {
  const navigate = useNavigate()
  const [kind, setKind] = useState(invoice ? '预付结转' : kinds[0])
  const [origin, setOrigin] = useState('')
  const [line, setLine] = useState<number|null>(null)
  const [preview, setPreview] = useState<{key: string; data: Plan}>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const ids = Array.from(new Set([id,...selectedIds]))
  const body = {origin_no: origin.trim(), line_no: line ?? undefined, kind, document_ids: ids}
  const key = JSON.stringify(body)
  const plan = preview?.key === key ? preview.data : undefined
  const p = plan?.proposal
  const ready = plan?.token && plan.balances.length && p?.ready_to_save && p.entries.length && !p.missing?.length
  const locked = disabled || busy
  const endpoint = '/intake/documents/'+id+'/settlement-'
  async function run(confirm: boolean) {
    if (locked || (confirm && !ready)) return
    setBusy(true)
    setError('')
    try {
      if (confirm) {
        const {data} = await http.post(endpoint+'confirm', {...body, token: plan!.token})
        navigate('/vouchers/'+data.voucher_id)
      } else {
        const {data} = await http.post<Plan>(endpoint+'plan', body)
        setPreview({key, data})
      }
    } catch (e: any) {
      setPreview(undefined)
      const detail = e.response?.data?.detail
      setError(typeof detail === 'string' ? detail : '结算处理失败，请核对原凭证及附件后重新预览。')
    } finally { setBusy(false) }
  }
  return <Collapse size="small" items={[{key:'review', label:'关联原凭证办理分次结算、退款或结转', children:
    <Space direction="vertical" style={{width:'100%'}}>
      <Typography.Text>本次包含当前原件及勾选的附件，共 {ids.length} 份（编号 {ids.join('、')}）。系统从原件读取金额，请取消勾选无关附件。</Typography.Text>
      <Space wrap>
        <Select aria-label="结算方式" disabled={locked} value={kind} onChange={setKind} style={{width:128}}
          options={(invoice ? ['预付结转'] : kinds).map(value=>({value,label:value}))}/>
        <Input aria-label="原凭证号" placeholder="原凭证号" disabled={locked} value={origin} onChange={e=>setOrigin(e.target.value)}/>
        <InputNumber aria-label="原分录行号" placeholder="行号留空自动匹配唯一行" min={1} precision={0} disabled={locked}
          style={{width:210}} value={line} onChange={setLine}/>
        <Button loading={busy} disabled={locked || !body.origin_no || ids.length>100} onClick={()=>void run(false)}>预览结算</Button>
      </Space>
      {ids.length>100 && <Alert type="warning" message="一次最多选择 100 份原件。"/>}
      {error && <Alert type="warning" message={error}/>}
      {plan && p && <>
        {plan.balances.map(b=><Descriptions key={b.origin_no+'-'+b.line_no} bordered size="small" column={{xs:1,sm:2,md:2,lg:2,xl:2,xxl:2}}
          title={b.origin_no+' 第 '+b.line_no+' 行（元）'} items={[
            {key:'original',label:'原金额',children:b.original},{key:'posted',label:'已过账',children:b.posted},
            {key:'reserved',label:'其他草稿占用',children:b.reserved},{key:'current',label:'本次',children:b.current},
            {key:'remaining',label:'本次后可用',children:b.remaining},
          ]}/>)}
        <Typography.Text>{p.note}</Typography.Text>
        <Table size="small" pagination={false} rowKey="index" dataSource={p.entries.map((entry,index)=>({...entry,index}))}
          columns={[{title:'科目 / 明细',render:(_,r)=>[r.account_name,r.sub_account].filter(Boolean).join(' / ')},
            {title:'借方',dataIndex:'debit'},{title:'贷方',dataIndex:'credit'}]}/>
        {ready ? <>
          <Typography.Text type="secondary">生成草稿后占用本次额度，仍需复核与过账。</Typography.Text>
          <Button type="primary" disabled={locked} onClick={()=>void run(true)}>确认生成结算草稿</Button>
        </> : <Alert type="warning" message={p.missing?.join('；') || '证据或分录不完整，请核对后再预览。'}/>}
      </>}
    </Space>
  }]}/>
}
