import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Form,Input,message,Select,Space,Switch,Tag} from 'antd'
import {http} from '../api'
export default function StripeSettings({settings,reload}:{settings:any;reload:()=>Promise<any>}){
 const [form]=Form.useForm(),[busy,setBusy]=useState(false)
 useEffect(()=>{form.resetFields();form.setFieldsValue(settings||{environment:'sandbox',enabled:false})},[settings,form])
 return <Card title="Stripe 国际银行卡 / 信用卡" extra={<Tag>{settings?.enabled?'已启用':'未启用'}</Tag>}>
 <Alert type="info" showIcon message="在Stripe官方托管收银台输入信用卡，不向CW提交卡号" description="按当前套餐人民币价格一次支付购买服务周期，不会开启信用卡自动续扣。实际可用币种、国际卡及结算地区须以运营方Stripe账户权限为准；本地验证不代表真实卡已验收。"/>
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
 <Descriptions size="small" column={1} style={{marginTop:12}}>{(settings?.validation?.checks||[]).map((v:any)=><Descriptions.Item key={v.label} label={v.label}><Tag color={v.ok?'green':'orange'}>{v.ok?'通过':'待完善'}</Tag>{v.message}</Descriptions.Item>)}<Descriptions.Item label="Webhook地址">{settings?.notify_url||'保存公网地址后生成'}</Descriptions.Item><Descriptions.Item label="在线验证">{settings?.connection_test?.message||'尚未验证'}</Descriptions.Item></Descriptions>
 </Card>
}
