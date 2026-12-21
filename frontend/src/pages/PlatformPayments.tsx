import {useEffect,useState} from 'react'
import {Alert,Button,Card,Collapse,Descriptions,Form,Input,List,message,Select,Space,Switch,Tabs,Tag,Upload,Typography} from 'antd'
import {http} from '../api'
import {useSearchParams} from 'react-router-dom'
import StripeSettings from './StripeSettings'
import AlipayInvoiceSettings from './AlipayInvoiceSettings'
import AlipayMessageSettings from './AlipayMessageSettings'
import AlipayRenewalSettings from './AlipayRenewalSettings'
import AlipayMerchantApplication from './AlipayMerchantApplication'

const names:Record<string,string>={alipay:'支付宝',wechat:'微信支付',apple:'Apple支付',stripe:'Stripe信用卡'}
export const paymentStates:Record<string,string>={pending:'待支付',paid:'已核验收款',closed:'交易已关闭'}
export const fulfillmentStates:Record<string,string>={awaiting_payment:'等待付款',applied:'套餐已生效',needs_review:'需平台人工核验',sandbox_verified:'仅沙箱核验',manual_resolved:'已记录人工处理',partially_refunded:'已部分退款',refunded:'已全额退款'}

export default function PlatformPayments(){
 const [channels,setChannels]=useState<any[]>([]),[busy,setBusy]=useState(false),[checkFailure,setCheckFailure]=useState('')
 const [query,setQuery]=useSearchParams()
 const provider=Object.keys(names).includes(query.get('channel') || '') ? query.get('channel')! : 'alipay'
 const setProvider=(value:string)=>setQuery(previous=>{const next=new URLSearchParams(previous);next.set('tab','payments');next.set('channel',value);return next})
 const sectionKeys=['config','merchant','invoice','messages','renewal']
 const section=sectionKeys.includes(query.get('alipayTab')||'')?query.get('alipayTab')!:'config'
 const setSection=(value:string)=>setQuery(previous=>{const next=new URLSearchParams(previous);next.set('tab','payments');next.set('channel','alipay');next.set('alipayTab',value);return next})
 const [form]=Form.useForm()
 const current=channels.find(c=>c.provider===provider),settings=current?.settings
 async function load(){const c=await http.get('/platform/payments');setChannels(c.data);return c.data}
 useEffect(()=>{void load()},[])
 useEffect(()=>{form.resetFields();form.setFieldsValue(settings || {environment:'production',signing_mode:provider==='alipay'?'certificate':'public_key',encryption_mode:provider==='alipay'?'AES':'AESGCM',enabled:false});
   form.setFieldValue('wechat_public_key_id',settings?.validation?.serials?.wechat_key?.startsWith('PUB_KEY_ID_') ? settings.validation.serials.wechat_key : undefined)
 },[provider,settings,form])
 async function save(enabled?:boolean){setBusy(true);try{const values=await form.validateFields();if(enabled!==undefined)values.enabled=enabled;const r=await http.put('/platform/payments/'+provider,{...values,expected_config_id:settings?.id || null});await load();message.success(r.data.enabled?'支付通道已启用':'配置已保存，请核对下方校验结果');return r.data}finally{setBusy(false)}}
 const materialNames:Record<string,string>={private_key:'签名私钥文件',aes_key:'AES密钥文件',app_cert:'应用公钥证书',alipay_cert:'支付宝公钥证书',root_cert:'支付宝根证书链',alipay_public_key:'支付宝RSA2公钥',merchant_cert:'微信商户API证书',wechat_public_key:'微信支付公钥/平台证书',api_v3_key:'APIv3密钥文件'}
 const signing=Form.useWatch('signing_mode',form)
 const materials=provider==='alipay' ? ['private_key',...(signing==='certificate'?['app_cert','alipay_cert','root_cert']:['alipay_public_key']),'aes_key'] : ['private_key','merchant_cert','wechat_public_key','api_v3_key']
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert type="info" showIcon message="平台统一收款，与各租户财务账分开" description="仅平台超级管理员配置收款主体及证书。租户管理员在“套餐与支付”购买；订单金额、配额和周期来自服务端快照。回调/查单均验签，套餐只生效一次；网页返回或截图不能确认到账。"/>
  <Tabs activeKey={provider} onChange={setProvider} items={Object.entries(names).map(([key,label])=>({key,label}))}/>
  {provider==='alipay'&&<Tabs activeKey={section} onChange={setSection} items={[{key:'config',label:'收款配置'},{key:'merchant',label:'企业扫码接入'},{key:'invoice',label:'订阅发票'},{key:'messages',label:'消息与通知'},{key:'renewal',label:'自动续费'}]}/>}
  {provider==='alipay'&&section!=='config'?null:!current?.implemented ? <Alert type="warning" showIcon message="已预留通道，暂未实现收款协议" description="本版本不显示可支付按钮；后续接入后再维护认证材料并验收。"/> : provider==='stripe' ? <StripeSettings settings={settings} reload={load}/> : <Card title={names[provider]+'配置'} extra={<Tag color={settings?.enabled?'green':'default'}>{settings?.enabled?'已启用':'未启用'}</Tag>}>
   {checkFailure&&<Alert showIcon type="error" message="本次连接核验未完成" description={checkFailure}/>}
   <Form form={form} name={'platformPayment-'+provider} layout="vertical">
    <Space align="start" wrap>
     <Form.Item name="environment" label="环境"><Select style={{width:150}} options={[{value:'production',label:'正式环境'},...(provider==='alipay'?[{value:'sandbox',label:'沙箱（不改正式权益）'}]:[])]}/></Form.Item>
     <Form.Item name="signing_mode" label="接口加签方式"><Select style={{width:180}} options={[{value:'certificate',label:provider==='alipay'?'RSA2证书模式':'平台证书验签'},{value:'public_key',label:provider==='alipay'?'RSA2公钥模式':'微信支付公钥验签'}]}/></Form.Item>
     <Form.Item name="encryption_mode" label="接口内容加密"><Select style={{width:170}} options={provider==='alipay'?[{value:'AES',label:'AES-CBC'},{value:'none',label:'不加密biz_content'}]:[{value:'AESGCM',label:'APIv3 AES-256-GCM'}]}/></Form.Item>
    </Space>
    <Form.Item name="app_id" label="应用 AppID"><Input autoComplete="off" placeholder={provider==='alipay'?'支付宝应用AppID':'微信已绑定的AppID（wx开头）'}/></Form.Item>
    <Form.Item name="merchant_id" label={provider==='alipay'?'收款支付宝PID（2088开头，非AppID）':'微信支付商户号 mchid'}><Input autoComplete="off"/></Form.Item>
    {settings?.validation?.merchant_candidate && <Button size="small" onClick={()=>form.setFieldValue('merchant_id',settings.validation.merchant_candidate)}>带入应用证书中的收款PID候选（保存后须网关验证）</Button>}
    <Form.Item name="public_origin" label="系统公网HTTPS地址" extra="例如 https://cw.example.com:15008；不带路径。系统生成通知和返回地址，不与OAuth授权回调混淆。"><Input placeholder="https://cw.example.com"/></Form.Item>
    {provider==='wechat' && signing==='public_key' && <Form.Item name="wechat_public_key_id" label="微信支付公钥ID"><Input placeholder="PUB_KEY_ID_..."/></Form.Item>}
    <Collapse items={[{key:'secret',label:'输入或更新密钥（已保存的内容不回显，留空保留原值）',children:<>
      <Form.Item name="private_key" label="应用/商户RSA签名私钥"><Input.Password autoComplete="new-password" placeholder="粘贴PEM/PKCS8，或在下方上传私钥文件"/></Form.Item>
      <Form.Item name={provider==='alipay'?'aes_key':'api_v3_key'} label={provider==='alipay'?'支付宝AES密钥':'微信APIv3密钥'}><Input.Password autoComplete="new-password"/></Form.Item>
    </>}]} />
    <Form.Item name="enabled" label="启用在线收款" valuePropName="checked" extra="须离线校验与官方网关连接验签均通过；更新材料或核心配置后须重新校验。"><Switch/></Form.Item>
    <Space wrap><Button type="primary" loading={busy} onClick={()=>void save()}>保存并校验</Button><Button loading={busy} onClick={()=>void save(false)}>保存为停用配置</Button>
      <Button disabled={!settings?.validation?.ready} loading={busy} onClick={async()=>{setBusy(true);setCheckFailure('');try{const r=await http.post('/platform/payments/'+provider+'/test',{}, {timeout:45000});await load();message[r.data.ok?'success':'warning'](r.data.message,8)}catch(e:any){setCheckFailure(e?.response?.data?.detail||'连接核验未取得结果。请刷新查看已保存的核验结果，或由管理员检查代理/后端日志；本次未付款。')}finally{setBusy(false)}}}>官方网关连接校验（不付款）</Button>
    </Space>
   </Form>
   <List header="上传证书与密钥材料（单份64KB，上传即保存停用版本）" dataSource={materials} renderItem={kind=><List.Item><Space wrap>
    <span>{materialNames[kind]}</span><Tag color={settings?.material_status?.[kind]?'green':'default'}>{settings?.material_status?.[kind]?'已保存':'待上传'}</Tag>
    <Upload accept=".crt,.pem,.key,.txt,*" showUploadList={false} beforeUpload={async file=>{if(file.size>64000){message.error('文件超过64KB');return false}setBusy(true);try{const saved=await save(false);const body=new FormData();body.append('file',file);body.append('expected_config_id',saved.id);await http.post('/platform/payments/'+provider+'/materials/'+kind,body);await load();message.success('材料已加密保存，请核对校验结果')}catch{message.error('材料未保存，请核对文件和配置')}finally{setBusy(false)}return false}}><Button disabled={busy}>上传/替换</Button></Upload>
   </Space></List.Item>}/>
   <List header="离线校验反馈" dataSource={settings?.validation?.checks || []} renderItem={(c:any)=><List.Item><Space><Tag color={c.ok?'green':c.required===false?'blue':'orange'}>{c.ok?'通过':c.required===false?'需在线核对':'待完善'}</Tag><span>{c.label}</span><Typography.Text type="secondary">{c.message}</Typography.Text></Space></List.Item>}/>
   {settings?.validation?.certificates && <Collapse items={[{key:'metadata',label:'证书序号、指纹与有效期',children:<Space direction="vertical" style={{width:'100%'}}>{Object.entries(settings.validation.certificates).map(([kind,certs]:any)=><Card key={kind} size="small" title={materialNames[kind]||kind}>{certs.map((cert:any,i:number)=><Descriptions key={i} size="small" column={{xs:1,md:2}}><Descriptions.Item label="有效状态"><Tag color={cert.valid_now===true?'green':cert.valid_now===false?'error':'default'}>{cert.valid_now===true?'有效':cert.valid_now===false?'已过期或尚未生效':'有效状态待核'}</Tag></Descriptions.Item><Descriptions.Item label="有效期至">{cert.expires_at?new Date(cert.expires_at).toLocaleString():'未提供'}</Descriptions.Item><Descriptions.Item label="证书序号"><Typography.Text copyable={{text:cert.serial}} ellipsis={{tooltip:cert.serial}} style={{maxWidth:260}}>{cert.serial}</Typography.Text></Descriptions.Item><Descriptions.Item label="SHA-256指纹"><Typography.Text copyable={{text:cert.fingerprint}} ellipsis={{tooltip:cert.fingerprint}} style={{maxWidth:260}}>{cert.fingerprint}</Typography.Text></Descriptions.Item></Descriptions>)}</Card>)}</Space>}]} />}
   {settings?.notify_url && <Descriptions column={1} style={{marginTop:12}}><Descriptions.Item label="支付通知地址"><Typography.Text copyable>{settings.notify_url}</Typography.Text></Descriptions.Item><Descriptions.Item label="连接校验">{settings.connection_test?.message || '尚未验证官方网关；本地证书校验不代表已完成真实付款'} {settings.connection_test?.at} {settings.connection_test?.diagnostic_id&&` · 核验编号 ${settings.connection_test.diagnostic_id} · ${settings.connection_test.elapsed_ms} 毫秒`}</Descriptions.Item><Descriptions.Item label="真实付款验收">需部署公网通知端点后，由本人完成实际支付并核对订单和权益；本页连接校验不会付款。</Descriptions.Item></Descriptions>}
   <Alert type="warning" showIcon message="安全保存与恢复" description="密钥加密存储并依赖服务器AUTH_SECRET；不回显、不写操作日志。保留AUTH_SECRET的安全备份。证书过期或轮换、换环境/收款主体后重新校验；旧订单绑定原配置版本，不能转给新商户。"/>
  </Card>}
  {provider==='alipay'&&section==='merchant'&&<AlipayMerchantApplication paymentConfig={settings}/>}
  {provider==='alipay'&&section==='invoice'&&<AlipayInvoiceSettings/>}
  {provider==='alipay'&&section==='renewal'&&<AlipayRenewalSettings/>}
  {provider==='alipay'&&section==='messages'&&<AlipayMessageSettings/>}
 </Space>
}
