import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Input,Modal,Select,Space,Table,message} from 'antd'
import {useNavigate} from 'react-router-dom'
import {http} from '../api'

export default function TransactionReviewWorkflow({voucherId,onChanged,salesConfirmation=false}:{voucherId:number;onChanged?:()=>void;salesConfirmation?:boolean}){
 const [state,setState]=useState<any>(null),[employee,setEmployee]=useState<number>(),[busy,setBusy]=useState(false),[error,setError]=useState('')
 const navigate=useNavigate()
 async function load(){try{const {data}=await http.get('/vouchers/'+voucherId+'/transaction-review');setState(data);setEmployee(v=>v??data.default_reviewer_id);setError('')}catch{setError('交易来源状态读取失败，请刷新；请确认本企业凭证查看权限')}}
 useEffect(()=>{setState(null);setEmployee(undefined);void load()},[voucherId])
 if(error)return <Alert type="warning" message={error} action={<Button onClick={()=>void load()}>刷新</Button>}/>
 if(!state?.is_transaction_voucher)return null
 function decide(approved:boolean){let checked=false,confirmedSales=false,comment='',continueEntry=true,confirmedPosting=false,confirmedCustomer=false
  Modal.confirm({title:approved?state.voucher_no+' 核对原账单、分录与后续处理':'退回交易来源核对',content:<Space direction="vertical">
   <span>{state.voucher_no} · 金额{state.voucher_total}元。{state.entry_processing?.explanation}</span>
   {approved&&<Checkbox onChange={e=>{checked=e.target.checked}}>已核原账单、资金方向、金额、科目、归期及附件</Checkbox>}
   {approved&&salesConfirmation&&<Checkbox onChange={e=>{confirmedSales=e.target.checked}}>已核本期履约、适用税率及免税事项</Checkbox>}
   {approved&&state.customer_resolution?.status==='missing'&&<Checkbox onChange={e=>{confirmedCustomer=e.target.checked}}>已核实企业抬头，同意新建企业客户“{state.customer_resolution.buyer_name}”并关联本凭证</Checkbox>}
   {approved&&<Checkbox defaultChecked onChange={e=>{continueEntry=e.target.checked}}>核对通过后自动继续入账审批流程</Checkbox>}
   {approved&&state.entry_processing?.can_confirm_posting_on_review&&<Checkbox onChange={e=>{confirmedPosting=e.target.checked}}>本人同意本凭证财务入账；符合预设同人审核时复用本次核对，仍保留后续大额授权</Checkbox>}
   <Input.TextArea placeholder={approved?'核对说明（可选）':'退回原因（至少8字）'} onChange={e=>{comment=e.target.value}}/>
  </Space>,onOk:async()=>{
   if(approved&&(!checked||(salesConfirmation&&!confirmedSales))){message.warning('请完成实际核对并勾选确认');throw new Error('尚未确认核对')}
   if(approved&&state.customer_resolution?.status==='missing'&&!confirmedCustomer){message.warning('请核实企业客户并勾选新建确认，或先在往来单位维护');throw new Error('企业客户尚未核实')}
   if(approved&&confirmedPosting&&!continueEntry){message.warning('如需本次入账请勾选连续办理；仅核对请取消入账同意');throw new Error('连续办理选项未确认')}
   if(!approved&&comment.trim().length<8){message.warning('请填写具体退回原因');throw new Error('需要退回原因')}
   setBusy(true);try{const {data}=await http.post('/vouchers/'+voucherId+'/transaction-review/decision',{instance_id:state.instance_id,approved,fingerprint:state.fingerprint,confirmed_sales_treatment:confirmedSales,comment,continue_after_review:approved&&continueEntry,confirmed_posting:approved&&confirmedPosting,confirmed_customer:approved&&confirmedCustomer,customer_stamp:state.customer_resolution?.stamp||''});if(approved&&!data.reviewed)message.warning('当前保存版本尚未通过核对，请刷新重新处理');else if(data.continuation?.status==='needs_attention')message.warning('来源核对已留存；'+data.continuation.message);else message.success(data.continuation?.message||(approved?'来源核对已通过，凭证保留草稿':'已退回核对，凭证保持草稿'));await load();onChanged?.()}finally{setBusy(false)}
  }})
 }
 return <Card size="small" title="交易来源核对与指定审核人员" extra={<Button onClick={()=>void load()}>刷新核对状态</Button>}>
  <Alert type={state.reviewed?'success':'info'} message={state.reviewed?'当前保存版本已通过来源复核':state.instance_id?'待指定人员核对：'+state.assigned_name:'尚未完成交易来源复核'} description={state.guidance}/>
  <Alert style={{marginTop:8}} type="info" message={'入账流程：'+state.entry_processing?.definition_name+' · 审核人：'+state.entry_processing?.approver_name+(state.entry_processing?.status==='posted'?' · 已入账':state.entry_processing?.status==='pending_approval'?' · 审批中':'')} description={state.entry_processing?.explanation}/>
  {state.customer_resolution?.buyer_name&&<Alert style={{marginTop:8}} type={state.customer_resolution.status==='current'?'success':'warning'} message={'企业客户：'+state.customer_resolution.buyer_name} description={state.customer_resolution.message+'；来源：'+state.customer_resolution.basis+(!state.customer_resolution.legal_name_available?'。当前仅为平台标签，须核实完整企业抬头。':'')}/>}
  {state.issues.map((s:string)=><Alert key={s} style={{marginTop:8}} type="warning" message={s}/>)}
  <Space wrap style={{marginTop:10}}>
   <Button onClick={()=>navigate(state.transaction_href)}>直接查看原账单与分录</Button>
   <Button onClick={()=>navigate('/vouchers/'+voucherId)}>返回凭证（先保存草稿）</Button>
   {!state.reviewed&&!state.instance_id&&state.can_request&&<>
    <Select style={{width:220}} placeholder="指定本企业审核人员" value={employee} onChange={setEmployee} options={state.reviewers.map((v:any)=>({value:v.id,label:v.name}))}/>
    <Button loading={busy} disabled={!employee} onClick={async()=>{setBusy(true);try{await http.post('/vouchers/'+voucherId+'/transaction-review/request',{employee_id:employee});await load();onChanged?.();message.success('已发到审批管理的指定人员核对待办')}finally{setBusy(false)}}}>{state.customer_resolution?.status==='missing'?'申请核对并确认新建客户':'申请指定人员核对'}</Button>
   </>}
   {state.can_decide&&<><Button type="primary" loading={busy} disabled={!state.fingerprint||!!state.issues.length} onClick={()=>decide(true)}>核对通过 / 连续处理</Button><Button danger loading={busy} onClick={()=>decide(false)}>退回补充</Button></>}
   {state.reviewed&&<Button type="primary" disabled={state.entry_processing?.status==='posted'} loading={busy} onClick={()=>{let agree=false;Modal.confirm({title:'继续本凭证入账流程',content:<Space direction="vertical"><span>{state.voucher_no} · 金额{state.voucher_total}元。{state.entry_processing?.explanation}</span>{state.entry_processing?.can_confirm_posting&&<Checkbox onChange={e=>{agree=e.target.checked}}>本人已核当前原件/分录并现明确同意财务入账，复用当前有效核对；符合预设且无后续步骤时将入账</Checkbox>}</Space>,onOk:async()=>{setBusy(true);try{const {data}=await http.post('/vouchers/'+voucherId+'/transaction-review/continue',{fingerprint:state.fingerprint,confirmed_posting:agree});message.success(data.message);await load();onChanged?.()}finally{setBusy(false)}}})}}>{state.entry_processing?.status==='posted'?'凭证已入账':'继续入账流程'}</Button>}
  </Space>
  {!state.reviewers.length&&<Alert style={{marginTop:8}} type="warning" message="未找到有效审核账号" description="请在企业信息→人员与审批设审核/会计主管，并在用户管理绑定在职员工，配置凭证查看、审批查看及审批审核权限。不能通过切换页面中的员工名字代替登录身份。" action={<Button onClick={()=>navigate('/settings')}>完善人员与审批</Button>}/>}
 </Card>
}

export function TransactionReviewQueue({onOpen,refreshKey=0}:{onOpen:(id:number)=>void;refreshKey?:number}){
 const [rows,setRows]=useState<any[]>([]),[error,setError]=useState(false)
 async function load(){try{setRows((await http.get('/transaction-review/tasks')).data);setError(false)}catch{setError(true)}}
 useEffect(()=>{void load()},[refreshKey])
 return <Card size="small" title="交易接口凭证核对待办" extra={<Button onClick={()=>void load()}>刷新</Button>} style={{marginBottom:16}}>
  <Alert type="info" message="使用当前登录账号实际绑定的员工身份。来源核对可连续提交入账；明确同意入账且匹配预设同一财务审核人时复用本次核对，其他授权步骤继续流转。"/>
  {error?<Alert type="warning" message="无法读取交易核对待办；需要本企业凭证查看及审批查看权限"/>:<Table<any> rowKey="voucher_id" size="small" dataSource={rows} pagination={{pageSize:10}} columns={[{title:'凭证',dataIndex:'voucher_no'},{title:'指定审核人',dataIndex:'assigned_name'},{title:'待处理条件',render:(_,r)=>r.issues.join('；')||'待核原件与分录'},{title:'操作',render:(_,r)=><Button onClick={()=>onOpen(r.voucher_id)}>打开交易核对页</Button>}]}/>}
 </Card>
}
