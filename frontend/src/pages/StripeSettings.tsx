import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Form,Input,message,Select,Space,Switch,Tag,Typography} from 'antd'
import {http} from '../api'
import StripeProductSetup from './StripeProductSetup'

type ProductCheck = { status: 'present'|'missing'|'readable'|'unavailable'; message: string }
type StripeReadiness = {
 account: { message: string }
 products: Record<'billing'|'invoicing'|'tax',ProductCheck>
}
const products = { billing: 'Billing 周期价格', invoicing: 'Invoicing 商业账单', tax: 'Tax 设置和登记' } as const
const statusLabels = { present: '已发现', missing: '待配置', readable: '可读取', unavailable: '待核对' } as const

export default function StripeSettings({settings,reload}:{settings:any;reload:()=>Promise<any>}){
 const [form]=Form.useForm(),[busy,setBusy]=useState(false)
 const [readiness,setReadiness]=useState<StripeReadiness>()
 const origin=Form.useWatch('public_origin',form)
 const checked=settings?.connection_test
 let notifyPreview=''
 try {
  const url=new URL(typeof origin==='string'?origin.trim():'')
  if(url.protocol==='https:'&&!url.username&&!url.password&&url.pathname==='/'&&!url.search&&!url.hash)
   notifyPreview=url.origin+'/api/payments/stripe/notify'
 } catch { /* Show the instruction until the entered origin is valid. */ }
 useEffect(()=>{setReadiness(undefined);form.resetFields();form.setFieldsValue(settings||{
  environment:'sandbox',enabled:false,public_origin:window.location.protocol==='https:'?window.location.origin:'',
 })},[settings,form])
 return <Card title="Stripe 国际银行卡 / 信用卡" extra={<Tag>{settings?.enabled?'已启用':'未启用'}</Tag>}>
 <Alert type="info" showIcon message="在Stripe官方托管收银台输入信用卡，不向CW提交卡号" description="按当前套餐人民币价格一次支付购买服务周期，不会开启信用卡自动续扣。实际可用币种、国际卡及结算地区须以运营方 Stripe 账户权限为准。Stripe 插件登录和本站收款设置各自授权。"/>
 <Alert type="info" showIcon style={{marginTop:12}} message="在对应 Stripe 环境创建 Webhook，再保存并核对账户"
  description={<Space direction="vertical"><span>把下方地址复制到 Stripe 的同一测试或生产环境，订阅 checkout.session.completed、checkout.session.async_payment_succeeded、checkout.session.expired。</span><span>Webhook 地址预览：{notifyPreview?<Typography.Text copyable>{notifyPreview}</Typography.Text>:'填写有效 HTTPS 源站后显示'}</span></Space>}/>
 <Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{await http.put('/platform/payments/stripe',{...values,signing_mode:'public_key',encryption_mode:'none',expected_config_id:settings?.id||null});await reload();message.success('Stripe配置已加密保存，请核对反馈并验证连接')}finally{setBusy(false)}}}>
 <Form.Item name="environment" label="环境"><Select options={[{value:'sandbox',label:'测试环境（不发正式权益）'},{value:'production',label:'生产环境'}]}/></Form.Item>
 <Form.Item name="app_id" label="Stripe公开密钥 Publishable key" rules={[{required:true}]}><Input placeholder="pk_test_... / pk_live_..."/></Form.Item>
 <Form.Item name="merchant_id" label="收款账户ID" rules={[{required:true}]}><Input placeholder="acct_..."/></Form.Item>
 <Form.Item name="public_origin" label="系统公网HTTPS地址" rules={[{required:true}]}><Input placeholder="https://cw.example.com"/></Form.Item>
 <Form.Item name="stripe_secret_key" label="Secret key / 受限API密钥" extra="留空保留原值，必须有账户读取、Checkout创建及支付查询权限；平台运营加密保存。"><Input.Password autoComplete="new-password" placeholder={settings?.material_status?.stripe_secret_key?'已保存，留空保留':'sk_test_... / sk_live_...'}/></Form.Item>
 <Form.Item name="stripe_webhook_secret" label="Webhook签名密钥" extra="在Stripe事件端点配置下方通知地址，订阅checkout.session.completed、async_payment_succeeded、expired。"><Input.Password autoComplete="new-password" placeholder={settings?.material_status?.stripe_webhook_secret?'已保存，留空保留':'whsec_...'}/></Form.Item>
 <Form.Item name="enabled" label="启用收款" valuePropName="checked"><Switch/></Form.Item>
 <Space wrap><Button htmlType="submit" type="primary" loading={busy}>保存并校验</Button><Button loading={busy} disabled={!settings?.validation?.ready} onClick={async()=>{setBusy(true);try{const r=await http.post('/platform/payments/stripe/test');await reload();message[r.data.ok?'success':'warning'](r.data.message,8)}finally{setBusy(false)}}}>验证官方网关（不付款）</Button></Space>
 </Form>
 <Descriptions size="small" column={1} style={{marginTop:12}}>{(settings?.validation?.checks||[]).map((v:any)=><Descriptions.Item key={v.label} label={v.label}><Tag color={v.ok?'green':'orange'}>{v.ok?'通过':'待完善'}</Tag>{v.message}</Descriptions.Item>)}<Descriptions.Item label="Webhook地址">{settings?.notify_url||'保存公网地址后生成'}</Descriptions.Item><Descriptions.Item label="在线账户核对">{checked?.message||'尚未验证'}</Descriptions.Item>
 {checked?.account_country&&<Descriptions.Item label="Stripe 账户地区代码">{checked.account_country}</Descriptions.Item>}
 {checked?.account_connected&&<Descriptions.Item label="收款资格">
  <Tag color={checked.charges_enabled?'green':'orange'}>{checked.charges_enabled?'Stripe 已启用':'Stripe 尚未启用'}</Tag>
  {checked.card_payments&&<span>卡支付能力：{({active:'可用',inactive:'未启用',pending:'待验证'} as Record<string,string>)[checked.card_payments]}</span>}
 </Descriptions.Item>}
 {checked?.account_default_currency&&<Descriptions.Item label="Stripe 账户默认币种">{checked.account_default_currency}</Descriptions.Item>}
 {checked?.diagnostic_id&&<Descriptions.Item label="核对诊断">{checked.diagnostic_id} · {checked.elapsed_ms} 毫秒</Descriptions.Item>}
 </Descriptions>
 <Card size="small" title="Stripe 产品接入检查" style={{marginTop:16}}>
  <Space direction="vertical" style={{width:'100%'}}>
   <Typography.Text>检查使用已保存的沙盒密钥，仅查看周期价格、商业账单读取权限和税务登记。现有收银台仍使用一次性 Checkout。</Typography.Text>
   <Button loading={busy} disabled={settings?.environment!=='sandbox'||!settings?.validation?.ready} onClick={async()=>{
    setBusy(true);setReadiness(undefined)
    try {const {data}=await http.post<StripeReadiness>('/platform/payments/stripe/product-readiness');setReadiness(data)}
    finally {setBusy(false)}
   }}>只读检查沙盒产品</Button>
   {readiness&&<Descriptions size="small" column={1} title={readiness.account.message}>
    {Object.entries(products).map(([key,label])=>{
     const item=readiness.products[key as keyof typeof products]
     return <Descriptions.Item key={key} label={label}><Tag color={item.status==='readable'||item.status==='present'?'green':'orange'}>{statusLabels[item.status]}</Tag>{item.message}</Descriptions.Item>
    })}
   </Descriptions>}
  </Space>
 </Card>
 <StripeProductSetup sandbox={settings?.environment==='sandbox'&&settings?.validation?.ready===true} configId={settings?.id}/>
 </Card>
}
