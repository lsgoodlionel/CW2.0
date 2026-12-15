import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Form,Input,Select,Space,Switch,Tag,Typography,List,message} from 'antd'
import {http} from '../api'

const endpoint='/platform/alipay-merchant-application'
const fields:Record<string,string>={private_key:'第三方应用 RSA 私钥',app_cert:'第三方应用公钥证书',
 alipay_cert:'支付宝公钥证书',root_cert:'支付宝根证书链',alipay_public_key:'支付宝 RSA2 公钥',aes_key:'AES 密钥'}

export default function AlipayMerchantApplication({paymentConfig}:{paymentConfig?:{id:string;app_id:string;merchant_id:string;environment:string}}){
 const [form]=Form.useForm(),[saved,setSaved]=useState<any>(),[busy,setBusy]=useState(false),[error,setError]=useState('')
 const [dirty,setDirty]=useState(false),[probe,setProbe]=useState<any>()
 function changed(){setDirty(true);setProbe(undefined);setDetected([])}
 const signing=Form.useWatch('signing_mode',form),encryption=Form.useWatch('encryption_mode',form)
 const reference=Form.useWatch('reference',form)
 const appId=Form.useWatch('app_id',form)
 const [files,setFiles]=useState<File[]>([]),[detected,setDetected]=useState<string[]>([])
 const materials=['private_key',...(signing==='public_key'?['alipay_public_key']:['app_cert','alipay_cert','root_cert']),...(encryption==='AES'?['aes_key']:[])]
 function show(value:any){setDirty(false);setProbe(undefined);setSaved(value);form.resetFields();form.setFieldsValue(value||{signing_mode:'certificate',encryption_mode:'none',enabled:false,public_origin:window.location.origin,application_type:'unconfirmed',funds_bill_delegation_confirmed:false})}
 useEffect(()=>{http.get(endpoint).then(r=>show(r.data)).catch(()=>setError('暂时无法读取第三方应用配置'))},[])
 async function save(){
  setBusy(true);setError('')
  try{
   const value=await form.validateFields()
   const secret_material=Object.fromEntries(Object.entries(value.secret_material||{}).filter(([k,v])=>materials.includes(k)&&typeof v==='string'&&v.trim()))
   const r=await http.put(endpoint,{...value,expected_revision:saved?.revision??null,secret_material:reference?{}:secret_material})
   show(r.data);message.success('平台第三方应用配置已保存')
  }catch(e:any){if(!e?.errorFields)setError(e?.response?.data?.detail||'配置未保存，请核对字段及材料')}
  finally{setBusy(false)}
 }
 return <Card title="支付宝服务商应用 · 企业交易接入" extra={<Tag color={saved?.enabled&&!saved?.authorization_issue?'green':'orange'}>{saved?.enabled&&!saved?.authorization_issue?'可发起授权':saved?.enabled?'待核对第三方应用资格':'未开放'}</Tag>}>
  <Alert type="info" showIcon message="请在支付宝开放平台核对该 AppID 属于服务商第三方应用，且应用和商户具备资金账单产品权限。"
   description="自研应用用于运营方自身收款与开票；其他企业授权必须使用已上线的第三方应用。不能仅引用自研应用材料来获得服务商资格；不申请或调用个人手机号接口。每次变更生成新版本，已接入企业需重新扫码。"/>
  {saved?.authorization_issue&&<Alert type="warning" showIcon message={saved.authorization_issue}/>}
  {error&&<Alert style={{marginTop:12}} type="error" showIcon message={typeof error==='string'?error:'配置字段校验未通过'}/>}
  <Form form={form} name="alipayMerchantApplication" layout="vertical" disabled={busy} onValuesChange={changed} style={{marginTop:12}} onFinish={()=>void save()}>
   <Form.Item name="application_type" label="开放平台实际应用类型"><Select options={[{value:'unconfirmed',label:'待核对 / 当前是自研应用'},{value:'third_party',label:'已核对为第三方应用（服务商代开发）'}]}/></Form.Item>
   <Form.Item name="funds_bill_delegation_confirmed" valuePropName="checked"><Checkbox>已在该第三方应用确认上线状态、资金账单产品代调用权限及商家授权范围（本项是管理员声明，最终以支付宝授权验签为准）</Checkbox></Form.Item>
   <Form.Item name="app_id" label="服务商第三方应用 AppID" rules={[{required:true}]}><Input maxLength={32}/></Form.Item>
   <Form.Item name="merchant_id" label="平台运营方 PID" rules={[{required:true}]}><Input maxLength={16}/></Form.Item>
   <Form.Item name="public_origin" label="企业访问的公网 HTTPS 地址" rules={[{required:true}]}><Input/></Form.Item>
   {paymentConfig?.environment==='production'&&<Form.Item name="reference" label="引用既有运营方材料版本"
    extra="仅在支付宝确认两处是同一个已核实的第三方应用时选用。后续套餐配置轮换仍需在此显式选择新版本。">
    <Select allowClear options={[{value:paymentConfig.id,label:'当前运营方配置 · '+paymentConfig.app_id},...(saved?.reference&&saved.reference!==paymentConfig.id?[{value:saved.reference,label:'已引用的历史版本'}]:[])]}/>
   </Form.Item>}
   {reference&&<Alert type="warning" message="引用其他配置时独立材料入口隐藏。新第三方应用须上传自己的材料。" action={<Button onClick={()=>{form.setFieldValue('reference',undefined);changed()}}>改用本应用独立文件</Button>}/>}
   {!reference&&<>
    <Space wrap>
     <Form.Item name="signing_mode" label="加签方式"><Select style={{width:180}} options={[{value:'certificate',label:'RSA2 证书'},{value:'public_key',label:'RSA2 公钥'}]}/></Form.Item>
     <Form.Item name="encryption_mode" label="业务报文加密"><Select style={{width:205}} options={[{value:'none',label:'HTTPS 与 RSA2 验签'},{value:'AES',label:'另启用 AES 加密'}]}/></Form.Item>
    </Space>
    <Alert type="info" message="上传文件自动识别，无需复制密钥正文" description="可多选私钥、应用证书、支付宝证书、根证书链及AES文本。每份最多64KB；不选CSR、ZIP或说明文件。上传保存后保持未开放。"/>
    <input key={saved?.revision||'new'} aria-label="选择第三方应用材料文件" type="file" multiple disabled={busy} onChange={e=>{setFiles(Array.from(e.target.files||[]));e.target.value='';changed()}}/>
    <p>{files.length?files.map(f=>f.name).join('、'):'尚未选择文件'}</p>
    <Button loading={busy} disabled={!files.length} onClick={async()=>{
     setBusy(true);setError('');setDetected([])
     try{
      const value=await form.validateFields()
      if(files.length>6||files.some(f=>!f.size||f.size>64000))throw new Error('请选择1至6份非空文件，每份最多64KB')
      const body=new FormData()
      body.append('configuration',JSON.stringify({...value,enabled:false,reference:null,expected_revision:saved?.revision??null,secret_material:{}}))
      files.forEach(f=>body.append('files',f))
      const r=await http.post(endpoint+'/materials',body)
      show(r.data.configuration);setFiles([]);setDetected(r.data.detected);message.success(r.data.message)
     }catch(e:any){setError(typeof e?.response?.data?.detail==='string'?e.response.data.detail:e?.message||'上传未保存，请核对文件与配置')}
     finally{setBusy(false)}
    }}>识别文件并加密保存（不开放扫码）</Button>
    {!!detected.length&&<Alert type="success" message={'已识别并保存：'+detected.join('、')}/>}
    <List size="small" header="服务器材料状态" dataSource={materials} renderItem={key=><List.Item>{fields[key]} <Tag color={saved?.app_id===appId&&!saved?.reference&&saved?.material_status?.[key]?'green':'default'}>{saved?.app_id===appId&&!saved?.reference&&saved?.material_status?.[key]?'已加密保存':'待上传'}</Tag></List.Item>}/>
   </>}
   {saved?.callback_url&&<p>在支付宝配置授权回跳地址 <Typography.Text copyable>{saved.callback_url}</Typography.Text></p>}
   {saved?.message_gateway_url&&<p>第三方应用专用 HTTP 应用网关 <Typography.Text copyable>{saved.message_gateway_url}</Typography.Text><br/><Typography.Text type="secondary">支持同AppID已验签的开发设置网关握手；业务通知仅接收 alipay.open.auth.appauth.cancelled，按商家应用与当前令牌核验后暂停查询。网关握手不代替本人授权或账单权限。不要改动原收款应用的网关。</Typography.Text></p>}
   {saved?.validation&&!dirty&&<List size="small" header="已保存配置的离线校验（不等于商家已授权）" dataSource={saved.validation.checks} renderItem={(v:any)=><List.Item><Space><Tag color={v.ok?'green':v.required===false?'orange':'error'}>{v.ok?'通过':v.required===false?'待在线确认':'待补齐'}</Tag>{v.label} {v.message}</Space></List.Item>}/>}
   {!dirty&&Object.entries(saved?.validation?.certificates||{}).map(([kind,entries])=><List key={kind} size="small" header={fields[kind]} dataSource={entries as any[]} renderItem={(c:any)=><List.Item>{c.valid_now?'有效期内':'已过期或尚未生效'} · 到期 {c.expires_at} · 序号末八位 {c.serial.slice(-8)} · SHA-256 前十六位 {c.fingerprint.slice(0,16)}</List.Item>}/>)}
   {dirty&&<Alert type="info" message="配置有改动，请先保存并重新验证"/>}
   <Form.Item name="enabled" valuePropName="checked" label="已核对第三方应用、资金账单产品和公网回跳配置，开放租户扫码"><Switch/></Form.Item>
   <Button type="primary" htmlType="submit" loading={busy} disabled={!!files.length}>保存并离线校验</Button>
   <Button loading={busy} disabled={dirty||!saved?.revision||!!files.length} onClick={async()=>{
    setBusy(true);setProbe(undefined);setError('')
    try{const r=await http.post(endpoint+'/verify',null,{params:{revision:saved.revision}});setProbe(r.data)}
    catch(e:any){setError(e?.response?.data?.detail||'验证请求失败，请刷新后重试')}
    finally{setBusy(false)}
   }}>只读官方网关证书查询（不付款）</Button>
   {probe&&<><Alert type={probe.certificate_trusted?'info':'warning'} message={probe.message} description={probe.scope+' 耗时 '+probe.elapsed_ms+' 毫秒 · 诊断编号 '+probe.diagnostic_id}/>
    <List size="small" header="本次查询分阶段结果（不代替商家授权）" dataSource={probe.checks||[]} renderItem={(c:any)=><List.Item><Space><Tag color={c.ok===true?'green':c.ok===false?'error':'orange'}>{c.ok===true?'通过':c.ok===false?'未通过':'不作为通过依据'}</Tag>{c.label}</Space></List.Item>}/></>}
  </Form>
 </Card>
}
