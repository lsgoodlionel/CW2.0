import {useEffect,useState} from 'react'
import {Alert,Button,Card,Form,Input,message,Row,Col} from 'antd'
import {http} from '../api'
export default function PlatformBusiness(){
 const [form]=Form.useForm(),[revision,setRevision]=useState(0),[busy,setBusy]=useState(false)
 useEffect(()=>{http.get('/platform/business').then(r=>{form.setFieldsValue(r.data.value);setRevision(r.data.revision)})},[form])
 const fields:Record<string,string>={company_name:'开发者 / 网站运营企业名称',website_name:'网站名称',website_url:'网站HTTPS地址',credit_code:'运营企业统一社会信用代码',registered_address:'运营企业注册地址',contact_email:'公开联系邮箱',contact_phone:'公开联系电话',icp_number:'ICP备案号',public_security_number:'公安联网备案号',public_security_url:'公安备案官方链接',copyright:'版权说明'}
 return <Card title="运营方与网站信息"><Alert type="info" showIcon message="仅维护平台运营企业的公开资料" description="系统信息页向登录用户展示；不读取或覆盖任何租户企业资料。请填写真实备案号，不把填入信息视作已完成主管机关备案。" style={{marginBottom:16}}/><Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{const r=await http.put('/platform/business',{...values,expected_revision:revision});setRevision(r.data.revision);message.success('运营方资料已保存，系统信息将使用企业名称')}finally{setBusy(false)}}}><Row gutter={16}>{Object.entries(fields).map(([name,label])=><Col xs={24} md={12} key={name}><Form.Item name={name} label={label}><Input placeholder={name==='public_security_url'?'https://beian.mps.gov.cn/':undefined} maxLength={['registered_address','website_url','public_security_url'].includes(name)?300:150}/></Form.Item></Col>)}</Row><Button type="primary" htmlType="submit" loading={busy}>保存公开资料</Button></Form></Card>
}
