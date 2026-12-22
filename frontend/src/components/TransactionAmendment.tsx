import {useEffect,useState} from 'react'
import {Alert,Button,Checkbox,Input,Modal,Space,message} from 'antd'
import {useNavigate} from 'react-router-dom'
import {http} from '../api'

export default function TransactionAmendment({voucherId,onChanged,onState}:{voucherId:number;onChanged:()=>void;onState:(value:any)=>void}){
 const [state,setState]=useState<any>(null),[busy,setBusy]=useState(false)
 const navigate=useNavigate()
 async function load(){const {data}=await http.get('/vouchers/'+voucherId+'/amend-state');setState(data);onState(data)}
 useEffect(()=>{void load()},[voucherId])
 if(!state)return null
 const customer=state.customer
 return <Space direction="vertical" style={{width:'100%',marginBottom:16}}>
  <Alert type={state.status==='posted'?'warning':'info'} message={state.status==='posted'?'已入账：可在原凭证提交更正':state.needs_withdrawal?'审批关联尚在：先撤回再修改':state.is_transaction?'可修改草稿：保存后重新核对来源':'草稿未入账：保存后提交审批'} description={state.explanation}
   action={state.can_amend?<Button loading={busy} onClick={()=>{let checked=false,reason='';Modal.confirm({title:'撤回本凭证修改',content:<Space direction="vertical"><span>旧来源核对和业务审批记录会保留，未完成任务撤销。当前尚未保存的页面输入不会自动保存，请撤回后再修改；保存后重新提交审核。</span><Checkbox onChange={e=>checked=e.target.checked}>确认撤回修改并重新履行核对审批</Checkbox><Input.TextArea placeholder="填写修改原因（至少8字）" onChange={e=>reason=e.target.value}/></Space>,onOk:async()=>{if(!checked||reason.trim().length<8){message.warning('请勾选确认并填写具体修改原因');throw new Error('未确认撤回')};setBusy(true);try{const {data}=await http.post('/vouchers/'+voucherId+'/withdraw-for-edit',{reason,confirmed:checked});message.success(data.message);await load();onChanged()}finally{setBusy(false)}}})}}>撤回并更正</Button>:state.status==='posted'?<a href="#correction-actions">查看更正与冲销入口</a>:undefined}/>
  {state.workflow_status==='pending'&&state.workflow_id&&<Button type="link" onClick={()=>navigate('/approvals?instance_id='+state.workflow_id)}>查看当前审批</Button>}
  {customer?.buyer_name&&<Alert type={customer.status==='current'?'success':'warning'} message={'订单企业客户：'+customer.buyer_name} description={<>{customer.message}。依据：{customer.basis}。{!customer.legal_name_available&&'该名称仅为平台目录标签，审核人须核实完整企业抬头，不等于支付宝已认证法定名称。'}</>}
   action={state.status==='draft'&&<Button onClick={()=>navigate('/approvals?review_voucher_id='+voucherId)}>前往客户与来源核对</Button>}/>}
 </Space>
}
