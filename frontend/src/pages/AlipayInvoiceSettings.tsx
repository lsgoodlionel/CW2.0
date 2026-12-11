import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Form,message,Select,Space,Switch,Tag,Typography} from 'antd'
import {http} from '../api'
export default function AlipayInvoiceSettings(){
 const [form]=Form.useForm(),[data,setData]=useState<any>(),[busy,setBusy]=useState(false),[failure,setFailure]=useState(''),[dirty,setDirty]=useState(false)
 async function load(){const r=await http.get('/platform/payments/alipay/invoicing');setData(r.data);form.setFieldsValue(r.data.settings)}
 useEffect(()=>{void load()},[])
 async function verify(){if(dirty){message.warning('请先保存修改后的产品与开票设置，再核验已保存配置');return}setBusy(true);setFailure('');try{const r=await http.post('/platform/payments/alipay/invoicing/test',{}, {timeout:45000});setData(r.data);form.setFieldsValue(r.data.settings);message[r.data.settings.verification?.ok?'success':'warning'](r.data.settings.verification?.message,10)}catch(e:any){setFailure(e?.response?.data?.detail||'核验未取得有效结果。请检查服务器网关连接及代理日志；未申请开票，也未确认产品已开通。')}finally{setBusy(false)}}
 const products=data?.settings.verification?.products||[]
 const options=products.map((p:any)=>({value:p.product_id,label:`${p.product_name||'企业发票产品'} · ${p.product_id}`}))
 if(data?.settings.product_id&&!options.some((p:any)=>p.value===data.settings.product_id))options.push({value:data.settings.product_id,label:`已保存产品 · ${data.settings.product_id}`})
 return <Card title="订阅发票 · 支付宝乐企正向开票" size="small" extra={<Tag color={data?.ready?'green':'orange'}>{data?.ready?'已核验启用':'待配置 / 未启用'}</Tag>}>
 <Alert showIcon type="info" message="由平台运营企业向租户企业开具订阅费用发票" description="复用平台收款应用的证书，不继承租户交易授权。开通乐企与正向开票是不同权限集；还需企业产品、默认商品、真实税收分类/税率和开票员授权。"/>
 <Descriptions column={1} size="small" style={{marginTop:12}}><Descriptions.Item label="销售企业全称">{data?.settings.seller_name||'尚未填写运营方企业名称'}</Descriptions.Item><Descriptions.Item label="销售方税号">{data?.settings.tax_no||'尚未填写运营企业统一社会信用代码'}</Descriptions.Item><Descriptions.Item label="资料来源"><Typography.Link href="/platform?tab=business">平台管理 → 运营方信息</Typography.Link>；修改后原核验自动失效，须重新只读核验。</Descriptions.Item></Descriptions>
 {failure&&<Alert type="error" showIcon message="本次核验未完成" description={failure} style={{marginBottom:12}}/>}
 {data?.settings.verification?.ok&&!data?.verification_current&&<Alert type="warning" showIcon message="原开票核验已失效，实际开票暂停" description="运营方主体或支付配置已变化。下方成功信息是历史核验，请重新只读核验后再启用。"/>}
 <Form form={form} name="alipayInvoice" layout="vertical" onValuesChange={()=>setDirty(true)} onFinish={async values=>{setBusy(true);try{const {seller_name,tax_no,verification,...fields}=values;const r=await http.put('/platform/payments/alipay/invoicing',{enabled:!!fields.enabled,auto_submit:fields.auto_submit!==false,invoice_kind:fields.invoice_kind,product_id:fields.product_id||'',expected_revision:data?.revision||0,use_default_item:true});setData(r.data);form.setFieldsValue(r.data.settings);setDirty(false);message.success('乐企开票配置已保存，请核对验证状态')}finally{setBusy(false)}}}>
 <Form.Item name="product_id" label="正向开票产品（非应用 AppID）" extra="首次可留空并点击只读核验。系统先查询正向产品目录，再核企业实际已开通产品；唯一匹配自动带入，多个产品请选用。没有产品时先在支付宝完成开通，不重复创建应用或证书。"><Select allowClear options={options} placeholder="点击下方只读核验，获取企业正向产品"/></Form.Item>
 <Form.Item name="invoice_kind" label="默认票种"><Select options={[{value:'ALL_ELECTRONIC_GENERAL',label:'数电普通发票'},{value:'ALL_ELECTRONIC_SPECIAL',label:'数电专用发票（须主体及产品具备资格）'}]}/></Form.Item>
 <Form.Item name="auto_submit" label="租户确认后自动提交唯一开票申请" valuePropName="checked" extra="关闭时先进入平台订单管理审核；提交成功不等于正式开票成功。"><Switch/></Form.Item>
 <Form.Item name="enabled" label="启用租户订阅开票" extra="资料或证书变化后，即使保存开关仍开启，实际开票也暂停，重新核验通过后才可使用。" valuePropName="checked"><Switch/></Form.Item>
 <Space wrap><Button type="primary" htmlType="submit" loading={busy}>保存开票配置</Button><Button loading={busy} onClick={()=>void verify()}>只读核验已保存企业 / 产品 / 默认商品</Button><Button href="https://piao.alipay.com/" target="_blank" rel="noreferrer">打开支付宝发票平台</Button><Button href="https://opendocs.alipay.com/open/0h6pzu?pathHash=f524887e" target="_blank" rel="noreferrer">官方接入准备</Button></Space>
 </Form>
 <Descriptions size="small" column={1} style={{marginTop:12}}><Descriptions.Item label="验证结果">{data?.settings.verification?.message||'尚未验证；请先维护运营方信息，再只读核验'} {data?.settings.verification?.diagnostic_id&&` · 核验编号 ${data.settings.verification.diagnostic_id} · ${data.settings.verification.elapsed_ms} 毫秒`}</Descriptions.Item><Descriptions.Item label="核验时间">{data?.settings.verification?.at?new Date(data.settings.verification.at+'Z').toLocaleString():'尚未核验'}</Descriptions.Item><Descriptions.Item label="默认商品">{data?.settings.verification?.default_item_configured?'官方默认商品已配置，开票金额使用原订单实付金额':'须在发票平台维护，CW不猜税收分类和税率'}</Descriptions.Item></Descriptions>
 </Card>
}
