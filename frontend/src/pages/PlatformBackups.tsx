import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Form,Input,InputNumber,Select,Space,Switch,Table,Tag,Upload,message,Collapse} from 'antd'
import {http} from '../api'
import PlatformBackupRecovery from './PlatformBackupRecovery'

const MODES=[{value:'none',label:'仅本地备份'},{value:'s3',label:'S3兼容对象存储'},{value:'webdav',label:'WebDAV'},{value:'sftp',label:'SFTP'}]
const STATES:Record<string,string>={queued:'排队',running:'进行中',completed:'已核验完成',partial:'本地已核验，远程或轮换待处理',failed:'失败',cancelled:'已取消',retained_history:'已按保留策略轮换',archived:'恢复前历史记录'}
const PHASES:Record<string,string>={queued:'等待执行',snapshot:'一致性数据及附件快照',encrypt:'加密与写后核验',remote:'远程传输及读回核验',verified:'完成'}

export default function PlatformBackups({active=true}:{active?:boolean}){
 const [form]=Form.useForm(),[state,setState]=useState<any>(null),[jobs,setJobs]=useState<any[]>([]),[busy,setBusy]=useState(false)
 const [downloading,setDownloading]=useState<string>()
 const modes:string[]=Form.useWatch('remote_modes',form)||[]
 async function loadJobs(){const {data}=await http.get('/platform/backups/jobs');setJobs(data)}
 function apply(data:any){setState(data);form.resetFields();const remotes=data.config.remotes??(data.config.remote?.mode!=='none'?[data.config.remote]:[]);form.setFieldsValue({...data.config,remote_modes:remotes.map((v:any)=>v.mode),destinations:Object.fromEntries(remotes.map((v:any)=>[v.mode,v])),credentials_by_mode:{}})}
 async function load(){const {data}=await http.get('/platform/backups');apply(data);await loadJobs()}
 useEffect(()=>{if(active)void load()},[active])
 useEffect(()=>{if(!active)return;const id=setInterval(()=>{void loadJobs()},5000);return()=>clearInterval(id)},[active])
 async function save(){setBusy(true);try{const values=await form.validateFields();const {remote_modes,destinations,...rest}=values;const {data}=await http.put('/platform/backups',{...rest,remote:{mode:'none'},remotes:(remote_modes||[]).map((mode:string)=>({...destinations?.[mode],mode})),expected_revision:state.revision});apply(data);message.success('备份设置已保存，认证资料不回显')}finally{setBusy(false)}}
 function downloadBlob(content:string,filename:string){const url=URL.createObjectURL(new Blob([content],{type:'application/x-pem-file'}));const link=document.createElement('a');link.href=url;link.download=filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
 async function downloadArchive(id:string,filename:string){
  setDownloading(id)
  try {
   const response=await http.get('/platform/backups/jobs/'+id+'/download',{responseType:'blob',timeout:15*60*1000})
   const url=URL.createObjectURL(response.data),link=document.createElement('a')
   link.href=url;link.download=filename;link.click()
   setTimeout(()=>URL.revokeObjectURL(url),30000)
  } catch {
   message.error('下载未完成，请刷新任务并重试下载同一已核验备份')
  } finally {
   setDownloading(undefined)
  }
 }
 async function generateRecovery(){
  const keys=await crypto.subtle.generateKey({name:'RSA-OAEP',modulusLength:3072,publicExponent:new Uint8Array([1,0,1]),hash:'SHA-256'},true,['encrypt','decrypt'])
  function pem(buffer:ArrayBuffer,type:string){const base=btoa(String.fromCharCode(...new Uint8Array(buffer)));return '-----BEGIN '+type+'-----\n'+(base.match(/.{1,64}/g)||[]).join('\n')+'\n-----END '+type+'-----\n'}
  const publicPem=pem(await crypto.subtle.exportKey('spki',keys.publicKey),'PUBLIC KEY')
  downloadBlob(pem(await crypto.subtle.exportKey('pkcs8',keys.privateKey),'PRIVATE KEY'),'CW平台备份恢复私钥.pem')
  form.setFieldsValue({public_key_pem:publicPem,recovery_key_confirmed:false});message.info('恢复私钥只在当前浏览器生成并下载，未上传服务器；请独立妥善保存')
 }
 async function action(path:string){if(!state?.revision){message.info('请先保存备份设置，再测试存储或建立备份任务');return}setBusy(true);try{const {data}=await http.post('/platform/backups/'+path,{expected_revision:state.revision});if(path==='test'){setState(data.settings);data.ok?message.success(data.message):message.warning(data.message)}else{message.success('已建立备份任务，不离开页面也可查看进度');await loadJobs()}}finally{setBusy(false)}}
 if(!state)return <Alert type="info" showIcon message="正在读取平台备份设置" description="读取完成前暂不提供恢复密钥、保存或备份操作。"/>
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert type="info" showIcon message="全平台加密备份，不是单租户导出" description={state?.scope+'。归档必须用独立恢复私钥解密；平台页面只显示任务、数量和摘要，不展示备份内企业凭证。恢复在新空环境中由运维验证后执行，不能覆盖运行中的SaaS。'}/>
  <Card size="small" title="一键备份与存储校验" extra={<Button onClick={()=>void loadJobs()}>刷新任务</Button>}>
   <Space wrap><Button type="primary" loading={busy} disabled={!state?.revision} onClick={()=>void action('run')}>立即备份整个平台</Button><Button loading={busy} disabled={!state?.revision} onClick={()=>void action('test')}>测试已保存的存储设置</Button><span>{state?.config?.verification?.message||'请先保存设置并完成存储读写校验'}</span>{state?.config?.verification?.targets?.map((v:any)=><Tag key={v.mode} color={v.ok?'success':'error'}>{MODES.find(x=>x.value===v.mode)?.label}：{v.message}</Tag>)}</Space>
  </Card>
  <PlatformBackupRecovery recoveryUrl={state?.recovery_url} />
  <Collapse defaultActiveKey={['settings']} items={[{key:'settings',label:'自动备份、保存位置与恢复公钥',children:<Form form={form} layout="vertical" onFinish={()=>void save()}>
   <Space wrap align="start"><Form.Item name="enabled" label="自动备份" valuePropName="checked"><Switch/></Form.Item><Form.Item name="time" label="每日触发时间"><Input type="time"/></Form.Item><Form.Item name="timezone" label="时区"><Select style={{width:180}} options={[{value:'Asia/Shanghai',label:'北京时间'},{value:'UTC',label:'UTC'}]}/></Form.Item><Form.Item name="weekdays" label="执行星期"><Select mode="multiple" style={{minWidth:320}} options={['一','二','三','四','五','六','日'].map((v,i)=>({value:i,label:'周'+v}))}/></Form.Item></Space>
   <Space wrap align="start"><Form.Item name="local_directory" label="本地保存目录（服务器根目录内的子目录）"><Input style={{width:310}} placeholder="例如 daily"/></Form.Item><Form.Item name="keep_local" valuePropName="checked" label="保留本地副本"><Switch/></Form.Item><Form.Item name="retention" label="本目标保留最近成功份数"><InputNumber min={1} max={30}/></Form.Item><Form.Item name="max_megabytes" label="单次原始数据上限（MB）"><InputNumber min={16} max={2048}/></Form.Item></Space>
   <Alert type="info" message={'服务器备份根目录：'+(state?.storage_root||'读取中')} description="可选择该根目录内的子目录。外接本地磁盘或挂载NAS由运维先维护授权根目录。只有当前备份完整核验成功后才轮换本目标旧文件，失败任务不会替换回退点。"/>
   <Form.Item name="remote_modes" label="远程存储方式（可同时多选；留空仅本地）"><Select mode="multiple" options={MODES.filter(v=>v.value!=='none')}/></Form.Item>
   {modes.map(mode=><Card size="small" key={mode} title={MODES.find(v=>v.value===mode)?.label} style={{marginBottom:12}}>

    {state?.capabilities?.[mode]===false&&<Alert type="warning" message="当前环境尚未具备该存储组件，配置可预留，须完成组件与实际连接验证后使用"/>}
    {mode!=='sftp'?<Form.Item name={['destinations',mode,'endpoint']} label="HTTPS服务地址"><Input placeholder={mode==='s3'?'https://对象存储服务':'https://NAS地址/授权WebDAV目录'}/></Form.Item>:<Space wrap><Form.Item name={['destinations',mode,'host']} label="SFTP主机"><Input/></Form.Item><Form.Item name={['destinations',mode,'port']} label="SFTP端口" initialValue={22}><InputNumber min={1} max={65535}/></Form.Item><Form.Item name={['destinations',mode,'host_key_sha256']} label="服务器主机公钥指纹"><Input placeholder="SHA256:..." style={{width:330}}/></Form.Item></Space>}
    {mode==='s3'&&<Space wrap><Form.Item name={['destinations',mode,'bucket']} label="存储桶"><Input/></Form.Item><Form.Item name={['destinations',mode,'region']} label="Region"><Input/></Form.Item><Form.Item name={['credentials_by_mode',mode,'access_key_id']} label="Access Key ID"><Input.Password placeholder="留空保留已保存值"/></Form.Item><Form.Item name={['credentials_by_mode',mode,'secret_access_key']} label="Secret Access Key"><Input.Password placeholder="留空保留已保存值"/></Form.Item></Space>}
    <Form.Item name={['destinations',mode,'directory']} label={mode==='sftp'?'已存在的SFTP目录':'本应用备份目录 / 对象前缀'}><Input/></Form.Item>
    {mode!=='s3'&&<Space wrap><Form.Item name={['credentials_by_mode',mode,'username']} label="连接账号"><Input placeholder="留空保留已保存值"/></Form.Item><Form.Item name={['credentials_by_mode',mode,'password']} label="连接密码"><Input.Password placeholder="留空保留已保存值"/></Form.Item></Space>}
    {mode==='sftp'&&<><Form.Item name={['credentials_by_mode',mode,'private_key']} label="SFTP私钥（与支付密钥分开，仅本方式使用）"><Input.TextArea rows={3} placeholder="支持密码认证，或在此维护独立SFTP私钥；留空保留已有值"/></Form.Item><Form.Item name={['credentials_by_mode',mode,'key_passphrase']} label="SFTP私钥口令"><Input.Password/></Form.Item></>}
    {mode!=='sftp'&&<Form.Item name={['destinations',mode,'ca_pem']} label="自有CA证书（可选，始终验证TLS）"><Input.TextArea rows={2}/></Form.Item>}
    <Form.Item name={['destinations',mode,'allow_private']} valuePropName="checked"><Checkbox>确认目标为本人授权的内网备份存储（访问私网地址时需要）</Checkbox></Form.Item>
   </Card>)}
   <Space wrap style={{marginTop:12}}>{!state?.require_owner_anchor&&<Button onClick={()=>void generateRecovery()}>在浏览器生成恢复密钥并下载私钥</Button>}<Upload beforeUpload={async file=>{try{const body=new FormData();body.append('file',file);const {data}=await http.post('/platform/backups/public-key',body);form.setFieldValue('public_key_pem',data.public_key_pem);form.setFieldValue('recovery_key_confirmed',false);message.success(data.message)}catch{/*统一API提示，不能把文件正文回显到错误*/}return false}} showUploadList={false} accept=".pem,.pub,.txt"><Button>上传TXT / PEM / PUB恢复公钥</Button></Upload></Space>
   {state?.require_owner_anchor&&<Alert type="info" message="SaaS恢复密钥由部署负责人独立保管" description={'平台账号不能自行指定解密接收方。部署负责人登记指纹：'+(state.owner_key_fingerprint||'尚未登记；请先完成部署侧恢复公钥登记')}/> }
   <Form.Item name="public_key_pem" label="备份恢复公钥（RSA 2048 位及以上）"><Input.TextArea rows={3}/></Form.Item>
   <Form.Item name="recovery_key_confirmed" valuePropName="checked"><Checkbox>已独立妥善保管对应恢复私钥，理解丢失私钥无法恢复本加密备份</Checkbox></Form.Item>
   <Alert type="warning" message="恢复私钥不要上传到此页面，也不要复用支付宝/微信的业务私钥" description={'当前已保存公钥指纹：'+(state?.key_fingerprint||'尚未设置')}/>
   <Button type="primary" htmlType="submit" loading={busy} style={{marginTop:12}}>保存备份设置</Button>
  </Form>}]} />
  <Table rowKey="id" size="small" dataSource={jobs} scroll={{x:1200}} pagination={{pageSize:10}} columns={[
   {title:'时间 / 任务',render:(_:unknown,r:any)=><><div>{r.created_at}</div><small>{r.id.slice(0,12)}</small></>},
   {title:'状态 / 进度',render:(_:unknown,r:any)=><><Tag color={r.state==='completed'?'success':r.state==='failed'?'error':'processing'}>{STATES[r.state]||'待核验'}</Tag><div>{PHASES[r.phase]||'请查看结果'}</div></>},
   {title:'范围',render:(_:unknown,r:any)=>r.summary?.tables?`${r.summary.tables}表 / ${r.summary.rows}行 / ${r.summary.files}文件`:'等待快照'},
   {title:'结果',dataIndex:'message',width:300},{title:'校验摘要',render:(_:unknown,r:any)=>r.sha256?<span title={r.sha256}>{r.sha256.slice(0,16)}…</span>:'—'},
   {title:'操作',render:(_:unknown,r:any)=><Button disabled={!r.local_available||Boolean(downloading)} loading={downloading===r.id} onClick={()=>void downloadArchive(r.id,r.filename)}>下载加密备份</Button>},
  ]}/>
 </Space>
}
