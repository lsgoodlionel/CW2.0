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
 function decide(approved:boolean){let checked=false,confirmedSales=false,comment=''
  Modal.confirm({title:approved?'确认已核对本次保存的原账单与分录？':'退回交易来源核对',content:<Space direction="vertical">
   <span>仅处理交易来源核对，不自动过账。原单、退款限额、红票或分录变化仍受校验。</span>
   {approved&&<Checkbox onChange={e=>{checked=e.target.checked}}>已核原账单、资金方向、金额、科目、归期及附件</Checkbox>}
   {approved&&salesConfirmation&&<Checkbox onChange={e=>{confirmedSales=e.target.checked}}>已核本期履约、适用税率及免税事项</Checkbox>}
   <Input.TextArea placeholder={approved?'核对说明（可选）':'退回原因（至少8字）'} onChange={e=>{comment=e.target.value}}/>
  </Space>,onOk:async()=>{
   if(approved&&(!checked||(salesConfirmation&&!confirmedSales))){message.warning('请完成实际核对并勾选确认');throw new Error('尚未确认核对')}
   if(!approved&&comment.trim().length<8){message.warning('请填写具体退回原因');throw new Error('需要退回原因')}
   setBusy(true);try{await http.post('/vouchers/'+voucherId+'/transaction-review/decision',{instance_id:state.instance_id,approved,fingerprint:state.fingerprint,confirmed_sales_treatment:confirmedSales,comment});message.success(approved?'来源核对已通过，凭证仍是草稿；请另行提交业务审批或过账':'已退回核对，凭证保持草稿');await load();onChanged?.()}finally{setBusy(false)}
  }})
 }
 return <Card size="small" title="交易来源核对与指定审核人员" extra={<Button onClick={()=>void load()}>刷新核对状态</Button>}>
  <Alert type={state.reviewed?'success':'info'} message={state.reviewed?'当前保存版本已通过来源复核':state.instance_id?'待指定人员核对：'+state.assigned_name:'尚未完成交易来源复核'} description={state.guidance}/>
  {state.issues.map((s:string)=><Alert key={s} style={{marginTop:8}} type="warning" message={s}/>)}
  <Space wrap style={{marginTop:10}}>
   <Button onClick={()=>navigate(state.transaction_href)}>直接查看原账单与分录</Button>
   <Button onClick={()=>navigate('/vouchers/'+voucherId)}>返回凭证（先保存草稿）</Button>
   {!state.reviewed&&!state.instance_id&&state.can_request&&<>
    <Select style={{width:220}} placeholder="指定本企业审核人员" value={employee} onChange={setEmployee} options={state.reviewers.map((v:any)=>({value:v.id,label:v.name}))}/>
    <Button loading={busy} disabled={!employee} onClick={async()=>{setBusy(true);try{await http.post('/vouchers/'+voucherId+'/transaction-review/request',{employee_id:employee});await load();onChanged?.();message.success('已发到审批管理的指定人员核对待办')}finally{setBusy(false)}}}>申请指定人员核对</Button>
   </>}
   {state.can_decide&&<><Button type="primary" loading={busy} disabled={!state.fingerprint||!!state.issues.length} onClick={()=>decide(true)}>核对通过（不自动过账）</Button><Button danger loading={busy} onClick={()=>decide(false)}>退回补充</Button></>}
  </Space>
  {!state.reviewers.length&&<Alert style={{marginTop:8}} type="warning" message="未找到有效审核账号" description="请在企业信息→人员与审批设审核/会计主管，并在用户管理绑定在职员工，配置凭证查看、审批查看及审批审核权限。不能通过切换页面中的员工名字代替登录身份。" action={<Button onClick={()=>navigate('/settings')}>完善人员与审批</Button>}/>}
 </Card>
}

export function TransactionReviewQueue({onOpen,refreshKey=0}:{onOpen:(id:number)=>void;refreshKey?:number}){
 const [rows,setRows]=useState<any[]>([]),[error,setError]=useState(false)
 async function load(){try{setRows((await http.get('/transaction-review/tasks')).data);setError(false)}catch{setError(true)}}
 useEffect(()=>{void load()},[refreshKey])
 return <Card size="small" title="交易接口凭证核对待办" extra={<Button onClick={()=>void load()}>刷新</Button>} style={{marginBottom:16}}>
  <Alert type="info" message="这里使用当前登录账号绑定的本企业员工身份，不使用上方可选择的审批人名字。来源核对通过后，凭证仍需另行业务审批/过账。"/>
  {error?<Alert type="warning" message="无法读取交易核对待办；需要本企业凭证查看及审批查看权限"/>:<Table<any> rowKey="voucher_id" size="small" dataSource={rows} pagination={{pageSize:10}} columns={[{title:'凭证',dataIndex:'voucher_no'},{title:'指定审核人',dataIndex:'assigned_name'},{title:'待处理条件',render:(_,r)=>r.issues.join('；')||'待核原件与分录'},{title:'操作',render:(_,r)=><Button onClick={()=>onOpen(r.voucher_id)}>打开交易核对页</Button>}]}/>}
 </Card>
}
