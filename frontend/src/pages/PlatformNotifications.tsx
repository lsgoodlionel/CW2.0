import {useEffect,useState} from 'react'
import {Alert,Button,Card,Form,Input,Modal,Select,Space,Switch,Table,Tabs,Tag,message} from 'antd'
import {http} from '../api'
const states:Record<string,string>={queued:'排队待发',sending:'发送中',sent:'SMTP已受理',failed:'发送失败',canceled:'已过期/取消'}
export default function PlatformNotifications(){
 const [data,setData]=useState<any>(null),[form]=Form.useForm(),[busy,setBusy]=useState(false),[tab,setTab]=useState('smtp'),[templates,setTemplates]=useState<any>({}),[template,setTemplate]=useState('verify'),[rows,setRows]=useState<any[]>([]),[mode,setMode]=useState('inherit')
 async function load(){const r=await http.get('/platform/notifications');setData(r.data);form.setFieldsValue({...r.data.settings,public_origin:r.data.settings.public_origin||location.origin,secret:'',enabled:r.data.enabled});setTemplates(r.data.templates);setMode(r.data.settings.public_registration)}
 async function outbox(){setRows((await http.get('/platform/notifications/outbox')).data)}
 useEffect(()=>{void load()},[])
 useEffect(()=>{if(tab!=='outbox')return;void outbox();const timer=setInterval(()=>void outbox(),10000);return()=>clearInterval(timer)},[tab])
 async function save(disable=false){setBusy(true);try{const {secret,enabled,...settings}=await form.validateFields();await http.put('/platform/notifications',{expected_revision:data.revision,settings,secret:secret||undefined,enabled:disable?false:!!enabled});await load();message.success('已保存；材料或发件账号变化后须重新验证')}finally{setBusy(false)}}
 if(!data)return <Card loading/>
 const selected=templates[template]
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert type="info" showIcon message="运营事务邮件与验证身份" description="平台只发送验证、邀请、安全和订阅账单必要通知，不发送企业凭证/原件。收件人须为本人验证邮箱或企业确认的通知地址。验证链接一次有效，发件箱不显示验证码、令牌或正文。"/>
  <Tabs activeKey={tab} onChange={setTab} items={[
   {key:'smtp',label:'发件配置',children:<Card title={<Space>默认事务发件箱<Tag color={data.ready?'green':'default'}>{data.ready?'已启用':data.test.ok?'已验证，待启用':'待配置/验证'}</Tag></Space>}>
    <Space wrap>{Object.entries(data.providers).map(([key,p]:any)=><Button key={key} onClick={()=>{const {label,...preset}=p;form.setFieldsValue({...preset,provider:key,username:'',sender_email:'',secret:''})}}>{p.label}</Button>)}</Space>
    <Form form={form} layout="vertical">
     <Form.Item name="provider" label="邮箱提供方"><Select onChange={key=>{const {label,...preset}=data.providers[key];form.setFieldsValue({...preset,provider:key,username:'',sender_email:'',secret:''})}} options={Object.entries(data.providers).map(([value,p]:any)=>({value,label:p.label}))}/></Form.Item>
     <Form.Item name="host" label="官方SMTP主机"><Input/></Form.Item>
     <Form.Item name="port" label="SMTP端口"><Select options={[465,994,587].map(value=>({value,label:String(value)}))}/></Form.Item>
     <Form.Item name="tls" label="传输加密"><Select options={[{value:'ssl',label:'直接TLS/SSL（465/994）'},{value:'starttls',label:'STARTTLS（587）'}]}/></Form.Item>
     <Form.Item name="auth_mode" label="认证方式"><Select options={[{value:'password',label:'邮箱SMTP授权码/应用专用密码'},{value:'oauth2',label:'OAuth2访问令牌（须另行申请，未含自动刷新）'}]}/></Form.Item>
     <Form.Item name="username" label="认证邮箱"><Input autoComplete="off"/></Form.Item>
     <Form.Item name="sender_email" label="发件邮箱（须与认证邮箱一致）"><Input autoComplete="off"/></Form.Item>
     <Form.Item name="sender_name" label="发件显示名称"><Input/></Form.Item>
     <Form.Item name="public_origin" label="系统公网HTTPS地址"><Input/></Form.Item>
     <Form.Item name="secret" label={`SMTP授权码/访问令牌（${data.secret_saved?'已有密文，留空保留':'尚未保存'}）`} extra="不用邮箱网页登录密码；换提供方或认证邮箱须重新填写材料。已保存值不回显。"><Input.Password autoComplete="new-password"/></Form.Item>
     <Form.Item name="enabled" label="启用事务邮件" valuePropName="checked"><Switch/></Form.Item>
     <Space wrap><Button type="primary" loading={busy} onClick={()=>void save()}>保存配置</Button><Button loading={busy} onClick={()=>void save(true)}>先保存为停用</Button><Button loading={busy} disabled={!data.configured} onClick={async()=>{setBusy(true);try{const r=await http.post('/platform/notifications/test');await load();message[r.data.ok?'success':'warning'](r.data.message)}finally{setBusy(false)}}}>验证TLS/SMTP（不发邮件）</Button><Button disabled={!data.ready} onClick={()=>Modal.confirm({title:'发送一封测试邮件到本配置的发件邮箱本人？',content:'仅测试投递，不含验证码或企业账务；请本人确认实际收件。',onOk:async()=>{await http.post('/platform/notifications/test-message');setTab('outbox');message.success('已排队，请核收件和投递状态')}})}>发送测试到发件邮箱本人</Button></Space>
    </Form>
    {data.test.message&&<Alert type={data.test.ok?'success':'warning'} message={data.test.message} style={{marginTop:12}}/>}
    <Alert style={{marginTop:12}} type="warning" message="当前先验收163。Gmail需应用专用密码/OAuth，Hotmail须OAuth；访问令牌到期需更新，其他邮箱只预留配置。SMTP已受理不等于收到或阅读，请核垃圾邮箱；自有域名按提供方完善SPF/DKIM/DMARC。"/>
   </Card>},
   {key:'registration',label:'公开注册策略',children:<Card title="邮箱唯一身份与公开注册">
    <Alert type="info" message="新账号必须先验证唯一邮箱；已有账号可过渡登录并由本人绑定，绑定后SaaS按邮箱登录。邀请不会提前创建可登录的已知口令企业账号。"/>
    <Space style={{marginTop:16}}><Select style={{width:260}} value={mode} onChange={setMode} options={[{value:'inherit',label:'沿用部署环境注册开关'},{value:'enabled',label:'开放邮箱验证注册'},{value:'disabled',label:'关闭公开注册，仅受邀加入'}]}/><Button onClick={async()=>{await http.put('/platform/notifications',{expected_revision:data.revision,settings:{public_registration:mode}});await load();message.success('注册策略已保存；仅发件配置就绪时才开放')}}>保存注册策略</Button></Space>
    <p>每个验证邮件一次有效；普通验证15分钟，邀请24小时，错误尝试最多5次，重发有60秒间隔和小时限流。密码重设或邮箱变更后旧会话失效。必要身份验证邮件不可关闭。</p>
   </Card>},
   {key:'templates',label:'默认通知模板',children:<Space direction="vertical" style={{width:'100%'}}>
    <Select style={{width:320}} value={template} onChange={setTemplate} options={Object.entries(templates).map(([value,t]:any)=>({value,label:t.label}))}/>
    {selected&&<Card title={selected.label}><Space direction="vertical" style={{width:'100%'}}><Switch disabled={template==='verify'} checked={selected.enabled} onChange={enabled=>setTemplates({...templates,[template]:{...selected,enabled}})}/><Input value={selected.subject} onChange={e=>setTemplates({...templates,[template]:{...selected,subject:e.target.value}})} placeholder="邮件标题"/><Input.TextArea rows={8} value={selected.body} onChange={e=>setTemplates({...templates,[template]:{...selected,body:e.target.value}})}/><Space wrap>{data.placeholders.map((v:string)=><Tag key={v}>{'{'+v+'}'}</Tag>)}</Space><Button onClick={async()=>{const clean=Object.fromEntries(Object.entries(templates).map(([key,t]:any)=>[key,{subject:t.subject,body:t.body,enabled:t.enabled}]));await http.put('/platform/notifications',{expected_revision:data.revision,templates:clean});await load();message.success('通知模板已保存')}}>保存模板</Button></Space></Card>}
    <Alert type="info" message="只替换列出的简单变量，不执行脚本；退款通知模板预设不代表已开通自动退款或代扣。"/>
   </Space>},
   {key:'outbox',label:'投递队列',children:<><Button onClick={()=>void outbox()}>刷新投递状态</Button><Table<any> rowKey="id" dataSource={rows} pagination={{pageSize:20}} columns={[{title:'通知',dataIndex:'type',render:v=>templates[v]?.label||v},{title:'收件地址',dataIndex:'recipient'},{title:'租户编号',dataIndex:'tenant_id'},{title:'状态',dataIndex:'state',render:v=>states[v]||v},{title:'次数',dataIndex:'attempts'},{title:'反馈',dataIndex:'error'},{title:'时间',dataIndex:'created_at'},{title:'操作',render:(_,r)=>r.state==='failed'&&r.type!=='verify'?<Button onClick={()=>Modal.confirm({title:'核对是否已收到，确认再次投递？',content:'网络中断有可能发生在SMTP受理之后，重试可能重复。',onOk:async()=>{await http.post('/platform/notifications/outbox/'+r.id+'/retry');await outbox()}})}>核对后重试</Button>:null}]}/></>},
  ]}/>
 </Space>
}
