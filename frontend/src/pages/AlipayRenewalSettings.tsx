import {useEffect,useState} from 'react'
import {Alert,Button,Checkbox,Form,Input,InputNumber,message,Select,Space,Switch} from 'antd'
import {http} from '../api'
export default function AlipayRenewalSettings(){
 const [form]=Form.useForm(),[data,setData]=useState<any>(null),[busy,setBusy]=useState(false)
 async function load(){const {data}=await http.get('/platform/payments/alipay/renewal');setData(data);form.setFieldsValue(data.config)}
 useEffect(()=>{void load()},[])
 return <Space direction="vertical" style={{width:'100%'}}><Alert type="info" message="支付宝自动续费 / 商家扣款" description={data?.help}/><Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{await http.put('/platform/payments/alipay/renewal',{...values,expected_revision:data.revision});await load();message.success('已保存；开通只在租户本人签约并验签查证后生效')}finally{setBusy(false)}}}>
 <Form.Item name="enabled" valuePropName="checked" label="允许租户申请签约"><Switch/></Form.Item><Form.Item name="sign_scene" label="签约场景码（按支付宝商家扣款合同维护）"><Input placeholder="例如合同提供的行业|场景码，不能直接照填示例"/></Form.Item><Form.Item name="channel" label="签约入口（须符合商家扣款合同授权场景）"><Select options={[{value:'QRCODE',label:'电脑网页扫码签约'},{value:'ALIPAYAPP',label:'支付宝钱包H5签约'}]}/></Form.Item><Form.Item name="product_code" label="销售产品码"><Input readOnly/></Form.Item><Form.Item name="personal_product_code" label="签约产品码"><Input readOnly/></Form.Item><Form.Item name="reminder_days" label="每期提前提醒天数（平台策略至少5天）"><InputNumber min={5} max={30}/></Form.Item><Form.Item name="contract_confirmed" valuePropName="checked"><Checkbox>确认当前收款应用和商户已开通商家扣款及网页签约场景；普通收款校验不代替此资格</Checkbox></Form.Item><Button htmlType="submit" type="primary" loading={busy}>保存自动续费设置</Button>
 </Form><Alert type="warning" message="关闭此开关停止新签约和新扣款，已有取消入口仍可使用" description="本人授权与真实扣款不能由配置测试代替；正式验证须本人签约，金额变化须重新确认。恢复副本始终暂停自动扣款。"/></Space>
}
