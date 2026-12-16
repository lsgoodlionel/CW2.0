import {useState} from 'react'
import {Alert,Button,Card,Checkbox,Descriptions,Input,Modal,Space,Table,Tag,message} from 'antd'
import {http} from '../api'
import {localTime} from '../time'

export default function TransactionHistory({detail,onDone}:{detail:any,onDone:()=>Promise<void>}){
 const [open,setOpen]=useState(false),[reason,setReason]=useState(''),[confirmed,setConfirmed]=useState(false),[busy,setBusy]=useState(false)
 const state:Record<string,string>={draft:'草稿',posted:'已过账'}
 return <Card size="small" title="凭证操作历史（删除前快照保留，不继承旧审核）">
  {detail.lifecycle?.message&&<Alert type="warning" showIcon message={detail.lifecycle.message}/>}
  <Table<any> rowKey="id" size="small" dataSource={[...(detail.history||[])].reverse()} pagination={{pageSize:5}} columns={[
   {title:'时间',dataIndex:'at',render:v=>localTime(v)},
   {title:'操作',render:(_,r)=><>{r.label}{r.month&&<Tag>{r.month}</Tag>}</>},
   {title:'操作人',dataIndex:'operator'},
   {title:'凭证 / 删除前状态',render:(_,r)=><>{r.voucher?.number} · {state[r.voucher?.status]||'状态待核'}</>},
   {title:'原因',dataIndex:'reason'}
  ]} expandable={{expandedRowRender:(r:any)=><Space direction="vertical" style={{width:'100%'}}>
   <Descriptions size="small" column={1} items={[
    {key:'id',label:'历史凭证编号',children:r.voucher?.id},
    {key:'date',label:'凭证日期',children:r.voucher?.date},
    {key:'review',label:r.month?'当时分月复核':'当时交易来源复核',children:(r.month?r.monthly_review?.reviewed_at:r.voucher?.reviewed_at)?'已复核 · '+localTime(r.month?r.monthly_review.reviewed_at:r.voucher.reviewed_at):'未复核 / 旧记录未提供'},
    {key:'note',label:'当时备注',children:r.voucher?.note||'—'},
    {key:'proof',label:'操作归档 SHA-256',children:r.sha256||'旧版操作日志；无独立归档哈希'}]}/>
   <Table<any> rowKey={(_,i)=>String(i)} size="small" pagination={false} dataSource={r.voucher?.entries||[]} columns={[
    {title:'科目',render:(_,e)=>[e.account_code,e.account_name||e.account_id].filter(Boolean).join(' ')},
    {title:'明细',dataIndex:'sub_account'},{title:'摘要',dataIndex:'summary'},{title:'借方',dataIndex:'debit'},{title:'贷方',dataIndex:'credit'}]}/>
   {!!r.voucher?.attachments?.length&&<span>当时附件：{r.voucher.attachments.map((a:any)=>a.name).join('；')}</span>}
   {r.previous_voucher&&<span>由已删除凭证 {r.previous_voucher.number} 重新生成；旧审核未沿用。</span>}
  </Space>}}/>
  {detail.lifecycle?.can_regenerate&&<Button type="primary" onClick={()=>{setReason('');setConfirmed(false);setOpen(true)}}>核对历史并重新生成草稿</Button>}
  <Alert type="info" style={{marginTop:12}} message="已过账凭证须冲销/调整；原单已有退款或分月收入时受关联保护。订阅分月草稿删除保留取消标记，不会因同步或普通重建恢复。"/>
  <Modal title="确认按当前依据重新生成草稿" open={open} confirmLoading={busy} onCancel={()=>setOpen(false)} okText="重新核验并生成草稿" okButtonProps={{disabled:!confirmed||reason.trim().length<8}} onOk={async()=>{
   setBusy(true)
   try{
    const r=await http.post('/transaction-feed/'+detail.id+'/regenerate',{deletion_event_id:detail.lifecycle.deletion_event_id,reason:reason.trim(),confirmed})
    if(r.data.status==='needs_review'){message.warning((r.data.issues||[r.data.message]).join('；'));return}
    message.success(r.data.message);setOpen(false);await onDone()
   }finally{setBusy(false)}
  }}>
   <Alert type="warning" showIcon message="保留旧凭证删除记录，新草稿重新核来源、规则及重复入账；旧复核与审批结论不沿用，不自动过账。"/>
   <Input.TextArea style={{marginTop:12}} aria-label="重新生成依据" value={reason} onChange={e=>setReason(e.target.value)} placeholder="说明删除及重新生成原因，至少8个字" maxLength={300}/>
   <Checkbox style={{marginTop:12}} checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}>已核对旧凭证、原账单与当前实际业务，需要重新生成待复核草稿</Checkbox>
  </Modal>
 </Card>
}
