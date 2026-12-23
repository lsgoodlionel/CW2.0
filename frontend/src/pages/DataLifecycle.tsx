import {useEffect,useState} from 'react'
import {Alert,Button,Checkbox,Form,Input,Modal,Select,Space,Table,Tag,message} from 'antd'
import {http} from '../api'
import DataRetentionRules, { type RetentionPeriods } from './DataRetentionRules'
const states:Record<string,string>={requested:'待核实',verified:'已核实待清理',held:'依法限制留存',failed:'清理未完成',files_pending:'附件待清除',completed:'在线资料已清理'}
function replyTarget(row:any){
 const status=row.reply_calendar?.status
 const local=(row.reply_local_at || row.review_local_at || '').slice(0,16).replace('T',' ')
 if(status==='needs_review')return `年度安排待核，最迟于 ${local} 跟进`
 return `${local}${status==='legacy'?'（沿用原期限）':''}`
}
export default function DataLifecycle({platform=false}:{platform?:boolean}){
 const [data,setData]=useState<any>({requests:[]}),[item,setItem]=useState<any>(null),[form]=Form.useForm(),[busy,setBusy]=useState(false)
 async function load(){
  if(platform){setData((await http.get('/platform/data-lifecycle')).data);return}
  const [{data:requests},{data:periods}]=await Promise.all([
   http.get('/privacy/requests'),http.get<RetentionPeriods>('/privacy/retention-periods'),
  ])
  setData({requests,periods})
 }
 useEffect(()=>{void load()},[platform])
 const periods:RetentionPeriods|undefined=platform?data.policy:data.periods
 const periodText=periods ? `当前规则：权利请求 ${periods.response_workdays} 个工作日答复；核实后 ${periods.business_days} 天处理在线资料；受管备份 ${periods.backup_days} 天；一般登录安全记录 ${periods.security_log_days} 天；过期邮箱验证记录 ${periods.email_challenge_days} 天。` : ''
 return <Space direction="vertical" style={{width:'100%'}}><Alert type="info" showIcon message="数据权利与分类留存" description={periodText+' 已受理申请以各自已登记的期限为准。付款、开票、协议及法定会计档案须分类判断，存在法定留存或争议时限制处理。'}/>
 {platform?<><Alert type={data.journal_ready?'info':'warning'} message={data.journal_ready?'独立删除指令目录已就绪':'须由部署负责人配置CW_DELETION_JOURNAL_DIR独立持久卷，未就绪不能启用或清理'} description="删除指令不得随旧备份回退；恢复后首HTTP前必须重放，无法核对时停止开放。生产启用和不可逆清理由负责人核实执行。"/>
 {data.policy&&<DataRetentionRules policy={data.policy} revision={data.policy_revision} journalReady={data.journal_ready} onSaved={load}/>}</>:<Button onClick={()=>{form.resetFields();setItem({})}}>申请账号注销 / 企业资料退出</Button>}
 <Table rowKey="id" dataSource={data.requests} scroll={{x:900}} columns={[{title:'请求编号',dataIndex:'id'},{title:'范围',render:(_:any,r:any)=>r.scope==='account'?'本人账号（所有企业）':'本企业业务资料'},{title:'状态',render:(_:any,r:any)=><Tag>{states[r.state]||'待核验'}</Tag>},{title:'答复期限（北京时间）',render:(_:any,r:any)=>replyTarget(r)},{title:'在线清理期限',dataIndex:'delete_due_at'},{title:'备份清除期限',dataIndex:'backup_due_at'},{title:'处理说明',dataIndex:'message'},...(platform?[{title:'操作',render:(_:any,r:any)=><Button disabled={r.state==='completed'} onClick={()=>{form.resetFields();setItem(r)}}>核验 / 答复 / 清理</Button>}]:[])]}/>
 <Modal title={platform?'处理数据权利请求':'提交数据权利请求'} open={!!item} onCancel={()=>setItem(null)} footer={null}>
 <Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{await http.post(platform?'/platform/data-lifecycle/'+item.id:'/privacy/requests',values);await load();setItem(null);message.info('处理结果已记录，请核对状态；限制留存或失败不表示已经删除')}finally{setBusy(false)}}}>
 <Form.Item name={platform?'action':'scope'} label={platform?'处理动作':'申请范围'} rules={[{required:true}]}><Select options={platform?[{value:'reply',label:'记录已答复与处理计划'},{value:'verify',label:'核实身份并登记在线资料处理期限'},{value:'hold',label:'法定留存/争议限制处理'},{value:'execute',label:'不可逆清理主库与在线附件'}]:[{value:'account',label:'本人账号注销，不删除企业账套'},{value:'business',label:'本企业退出与业务资料清理（管理员）'}]}/></Form.Item>
 <Form.Item name="reason" label="依据与说明（不填密码或密钥）" rules={[{required:true,min:8}]}><Input.TextArea maxLength={500}/></Form.Item>
 {platform&&<><Form.Item name="identity_verified" valuePropName="checked"><Checkbox>已核实本人/企业代表身份与具体范围</Checkbox></Form.Item><Form.Item name="archive_return_confirmed" valuePropName="checked"><Checkbox>已完成资料返还与依法归档，不以平台清理替代会计档案保管</Checkbox></Form.Item><Form.Item name="no_legal_hold" valuePropName="checked"><Checkbox>已核实不存在未解除法定留存或争议限制</Checkbox></Form.Item></>}
 <Form.Item name="confirmed" valuePropName="checked"><Checkbox>{platform?'确认所选动作；执行清理不可撤回':'本人确认申请范围，提交仅登记不立即删除'}</Checkbox></Form.Item><Button type="primary" htmlType="submit" loading={busy}>提交并查看结果</Button>
 </Form></Modal></Space>
}
