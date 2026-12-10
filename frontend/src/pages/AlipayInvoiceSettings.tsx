import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Form,Input,message,Select,Space,Switch,Tag} from 'antd'
import {http} from '../api'
export default function AlipayInvoiceSettings(){
 const [form]=Form.useForm(),[data,setData]=useState<any>(),[busy,setBusy]=useState(false)
 async function load(){const r=await http.get('/platform/payments/alipay/invoicing');setData(r.data);form.setFieldsValue(r.data.settings)}
 useEffect(()=>{void load()},[])
 return <Card title="订阅发票 · 支付宝乐企正向开票" size="small" extra={<Tag color={data?.ready?'green':'orange'}>{data?.ready?'已核验启用':'待配置 / 未启用'}</Tag>}>
 <Alert showIcon type="info" message="由平台运营企业向租户企业开具订阅费用发票" description="复用本页平台收款应用的证书及同一收款主体，不继承任何租户的交易授权。只支持支付宝原交易和正式环境；请在发票平台开通正向产品、默认订阅商品、真实税收分类/税率及开票员授权。"/>
 <Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{const r=await http.put('/platform/payments/alipay/invoicing',{...values,expected_revision:data?.revision||0,use_default_item:true});setData(r.data);form.setFieldsValue(r.data.settings);message.success('乐企开票配置已保存，请核对下方验证状态')}finally{setBusy(false)}}}>
 <Form.Item name="seller_name" label="销售方企业全称" rules={[{required:true}]}><Input maxLength={128}/></Form.Item>
 <Form.Item name="tax_no" label="销售方税号" rules={[{required:true}]}><Input maxLength={20}/></Form.Item>
 <Form.Item name="product_id" label="正向发票产品ID（16位）" rules={[{required:true}]} extra="填写发票平台实际已开通产品ID；应用可调用‘开通乐企’接口不等于企业正向产品已激活。"><Input maxLength={16}/></Form.Item>
 <Form.Item name="invoice_kind" label="默认票种"><Select options={[{value:'ALL_ELECTRONIC_GENERAL',label:'数电普通发票'},{value:'ALL_ELECTRONIC_SPECIAL',label:'数电专用发票（须主体及产品具备资格）'}]}/></Form.Item>
 <Form.Item name="auto_submit" label="租户确认后自动提交唯一开票申请" valuePropName="checked" extra="关闭时先进入平台订单管理审核；开启也不把提交成功当成开票成功。"><Switch/></Form.Item>
 <Form.Item name="enabled" label="启用租户订阅开票" valuePropName="checked"><Switch/></Form.Item>
 <Space wrap><Button type="primary" htmlType="submit" loading={busy}>保存开票配置</Button><Button disabled={!data?.revision} loading={busy} onClick={async()=>{setBusy(true);try{const r=await http.post('/platform/payments/alipay/invoicing/test');setData(r.data);form.setFieldsValue(r.data.settings);message[r.data.settings.verification?.ok?'success':'warning'](r.data.settings.verification?.message,10)}finally{setBusy(false)}}}>只读核验企业 / 产品 / 默认商品</Button><Button href="https://piao.alipay.com/" target="_blank" rel="noreferrer">打开支付宝发票平台</Button></Space>
 </Form>
 <Descriptions size="small" column={1} style={{marginTop:12}}><Descriptions.Item label="验证结果">{data?.settings.verification?.message||'尚未验证；请先停用保存再核验'}</Descriptions.Item><Descriptions.Item label="核验时间">{data?.settings.verification?.at?new Date(data.settings.verification.at+'Z').toLocaleString():'尚未核验'}</Descriptions.Item><Descriptions.Item label="默认商品">{data?.settings.verification?.default_item_configured?'官方默认商品已配置，开票金额使用原订单实付金额':'须在发票平台维护，CW不猜税收分类和税率'}</Descriptions.Item></Descriptions>
 </Card>
}
