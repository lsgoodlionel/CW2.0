import { useState } from 'react'
import { Alert, Button, Input, Modal, Select, Space, Table, Typography } from 'antd'
import { http } from '../api'
import type { UploadResult } from '../pages/Intake'

type Preview = {
  target_voucher_id?:number
  token?: string
  action?: 'related' | 'draft' | 'attach'
  evidence?: string[]
  issues?: string[]
  proposal?: {
    note?: string
    ready_to_save?: boolean
    ready?: boolean
    missing?: string[]
    entries?: { account_name: string; sub_account: string; debit: string; credit: string }[]
  }
}

export default function ManualGroupReview({ids, names, references, close, complete, initialReason=""}: {
  initialReason?:string
  ids: number[]
  names: string[]
  references: {value:number;label:string}[]
  close: () => void
  complete: (data: UploadResult) => Promise<void>
}) {
  const [reference,setReference] = useState<number>()
  const [reason,setReason] = useState(initialReason)
  const [busy,setBusy] = useState(false)
  const [error,setError] = useState('')
  const [preview,setPreview] = useState<Preview>()
  const body = {document_ids:reference ? [...ids,reference] : ids, reason:reason.trim()}
  const incomplete = body.document_ids.length<2 || body.reason.length<5
  const proposal = preview?.proposal
  const issues = [...new Set([...(preview?.issues ?? []), ...(proposal?.missing ?? [])])]
  const draftReady = preview?.action==='draft' && (proposal?.ready_to_save ?? proposal?.ready) && proposal?.entries?.length && !issues.length
  const ready = !!(preview?.token && (draftReady || preview.action==='related' || ((reference || preview.target_voucher_id) && preview.action==='attach')))
  const confirmLabel = preview?.action==='related' ? '只保存关联，待补证' : preview?.action==='attach' ? '确认补到原凭证' : '确认关联并生成草稿'

  async function submit(confirm: boolean) {
    if (busy || incomplete || (confirm && !ready)) return
    setBusy(true)
    setError('')
    try {
      if (confirm) {
        const {data} = await http.post<UploadResult>('/intake/manual-groups/confirm', {...body,token:preview?.token})
        await complete(data)
      } else {
        const {data} = await http.post<Preview>('/intake/manual-groups/preview',body)
        setPreview(data)
      }
    } catch (err:any) {
      setPreview(undefined)
      const detail = err.response?.data?.detail
      setError(typeof detail === 'string' ? detail : '请检查所选原件和关联依据后重新预览。')
    } finally { setBusy(false) }
  }

  return <Modal open title="手动关联同一笔业务" onCancel={close} closable={!busy} maskClosable={!busy} keyboard={!busy}
    footer={<Space wrap>
      <Button disabled={busy} onClick={close}>关闭</Button>
      <Button disabled={busy || incomplete} loading={busy} onClick={()=>void submit(false)}>预览关联</Button>
      {ready && <Button type="primary" disabled={busy} onClick={()=>void submit(true)}>{confirmLabel}</Button>}
    </Space>}>
    <Space direction="vertical" style={{width:'100%'}}>
      <Typography.Text>请核对以下 {ids.length} 份原件并说明依据。关联说明不能代替缺失的付款或审批证据。</Typography.Text>
      <div style={{maxHeight:150,overflowY:'auto',overflowWrap:'anywhere'}}>
        {ids.map((id,i)=><div key={id}>#{id} · {names[i]}</div>)}
      </div>
      {ids.length<100 && !!references.length && <Select allowClear showSearch optionFilterProp="label"
        style={{width:'100%'}} disabled={busy} placeholder="给已有凭证补附件时，选择该凭证的一份原件"
        value={reference} options={references} onChange={value=>{setReference(value);setPreview(undefined);setError('')}}/>}
      {reference && <Typography.Text>仅给原凭证补附件，不修改分录。请核对所选凭证编号。</Typography.Text>}
      {!reference && ids.length===1 && <Typography.Text type="warning">请勾选至少两份原件，或选择一份已关联凭证的参考原件。</Typography.Text>}
      <Input.TextArea value={reason} disabled={busy} maxLength={500} showCount rows={3}
        placeholder="关联依据（至少 5 字），例如相同订单号、付款流水与发票金额的对应关系"
        onChange={e=>{setReason(e.target.value);setPreview(undefined);setError('')}}/>
      {error && <Alert type="warning" message={error}/>}
       {!!preview?.evidence?.length && <Typography.Text>{preview.evidence.join('；')}</Typography.Text>}
      {preview?.action==='attach' && <Alert type="info" message={"仅补充原凭证附件，不修改原分录。"+(preview.target_voucher_id ? " 原凭证 #"+preview.target_voucher_id : "")}/>}
      {preview && (!ready || preview.action==='related') && <Alert type="warning" message="证据不足，暂不生成草稿"
        description={issues.join('；') || '请核对所选原件，补充缺失资料后重新匹配。'}/>}
      {proposal?.note && <Typography.Text>{proposal.note}</Typography.Text>}
      {!!proposal?.entries?.length && <Table size="small" pagination={false} rowKey="index"
        dataSource={proposal.entries.map((e,index)=>({...e,index}))}
        columns={[{title:'科目 / 明细',render:(_,r)=>[r.account_name,r.sub_account].filter(Boolean).join(' / ')},
          {title:'借方',dataIndex:'debit'},{title:'贷方',dataIndex:'credit'}]}/>}
    </Space>
  </Modal>
}
