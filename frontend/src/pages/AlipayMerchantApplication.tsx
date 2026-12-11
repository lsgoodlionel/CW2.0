import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Collapse,Form,Input,Select,Space,Switch,Tag,Typography,message} from 'antd'
import {http} from '../api'

const endpoint='/platform/alipay-merchant-application'
const fields:Record<string,string>={private_key:'第三方应用 RSA 私钥',app_cert:'第三方应用公钥证书',
 alipay_cert:'支付宝公钥证书',root_cert:'支付宝根证书链',alipay_public_key:'支付宝 RSA2 公钥',aes_key:'AES 密钥'}

export default function AlipayMerchantApplication({paymentConfig}:{paymentConfig?:{id:string;app_id:string;merchant_id:string;environment:string}}){
 const [form]=Form.useForm(),[saved,setSaved]=useState<any>(),[busy,setBusy]=useState(false),[error,setError]=useState('')
 const signing=Form.useWatch('signing_mode',form),encryption=Form.useWatch('encryption_mode',form)
 const reference=Form.useWatch('reference',form)
 const materials=['private_key',...(signing==='public_key'?['alipay_public_key']:['app_cert','alipay_cert','root_cert']),...(encryption==='AES'?['aes_key']:[])]
 function show(value:any){setSaved(value);form.resetFields();form.setFieldsValue(value||{signing_mode:'certificate',encryption_mode:'none',enabled:false,public_origin:window.location.origin,application_type:'unconfirmed',funds_bill_delegation_confirmed:false})}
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
  <Form form={form} name="alipayMerchantApplication" layout="vertical" style={{marginTop:12}} onFinish={()=>void save()}>
   <Form.Item name="application_type" label="开放平台实际应用类型"><Select options={[{value:'unconfirmed',label:'待核对 / 当前是自研应用'},{value:'third_party',label:'已核对为第三方应用（服务商代开发）'}]}/></Form.Item>
   <Form.Item name="funds_bill_delegation_confirmed" valuePropName="checked"><Checkbox>已在该第三方应用确认上线状态、资金账单产品代调用权限及商家授权范围（本项是管理员声明，最终以支付宝授权验签为准）</Checkbox></Form.Item>
   <Form.Item name="app_id" label="服务商第三方应用 AppID" rules={[{required:true}]}><Input maxLength={32}/></Form.Item>
   <Form.Item name="merchant_id" label="平台运营方 PID" rules={[{required:true}]}><Input maxLength={16}/></Form.Item>
   <Form.Item name="public_origin" label="企业访问的公网 HTTPS 地址" rules={[{required:true}]}><Input/></Form.Item>
   {paymentConfig?.environment==='production'&&<Form.Item name="reference" label="引用既有运营方材料版本"
    extra="仅在支付宝确认两处是同一个已核实的第三方应用时选用。后续套餐配置轮换仍需在此显式选择新版本。">
    <Select allowClear options={[{value:paymentConfig.id,label:'当前运营方配置 · '+paymentConfig.app_id},...(saved?.reference&&saved.reference!==paymentConfig.id?[{value:saved.reference,label:'已引用的历史版本'}]:[])]}/>
   </Form.Item>}
   {!reference&&<>
    <Space wrap>
     <Form.Item name="signing_mode" label="加签方式"><Select style={{width:180}} options={[{value:'certificate',label:'RSA2 证书'},{value:'public_key',label:'RSA2 公钥'}]}/></Form.Item>
     <Form.Item name="encryption_mode" label="业务报文加密"><Select style={{width:205}} options={[{value:'none',label:'HTTPS 与 RSA2 验签'},{value:'AES',label:'另启用 AES 加密'}]}/></Form.Item>
    </Space>
    <Collapse items={[{key:'credentials',label:'维护第三方应用材料',children:materials.map(key=><Form.Item key={key} name={['secret_material',key]} label={fields[key]}
     extra={saved?.material_status?.[key]?'已加密保存，留空保留':'最多 64KB'}>
     <Input.TextArea autoComplete="off" maxLength={64000} autoSize={{minRows:2,maxRows:4}}/>
    </Form.Item>)}]}/>
   </>}
   {saved?.callback_url&&<p>在支付宝配置授权回跳地址 <Typography.Text copyable>{saved.callback_url}</Typography.Text></p>}
   {saved?.message_gateway_url&&<p>第三方应用专用 HTTP 应用网关 <Typography.Text copyable>{saved.message_gateway_url}</Typography.Text><br/><Typography.Text type="secondary">仅接收本应用的授权取消通知，按商家应用与当前令牌核验后暂停查询；请订阅 alipay.open.auth.appauth.cancelled。不要改动原收款应用的网关。</Typography.Text></p>}
   {saved?.validation&&!saved.validation.ready&&<p>{saved.validation.checks.filter((v:any)=>v.required!==false&&!v.ok).map((v:any)=>v.label).join('、')}</p>}
   <Form.Item name="enabled" valuePropName="checked" label="已核对第三方应用、资金账单产品和公网回跳配置，开放租户扫码"><Switch/></Form.Item>
   <Button type="primary" htmlType="submit" loading={busy}>保存应用配置</Button>
  </Form>
 </Card>
}
