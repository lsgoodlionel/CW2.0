import {useEffect,useState} from 'react'
import {Alert,Button,Card,Form,Input,Space,Tabs,message} from 'antd'
import {useNavigate} from 'react-router-dom'
import {http} from '../api'
import PlatformNotifications from './PlatformNotifications'
export default function CompanyNotifications({localAdmin=false}:{localAdmin?:boolean}){
 const [data,setData]=useState<any>(null),[pending,setPending]=useState<any>(null),[form]=Form.useForm(),navigate=useNavigate()
 async function load(){const r=await http.get('/company/notifications');setData(r.data);form.setFieldsValue({email:r.data.email||r.data.suggested||''})}
 useEffect(()=>{void load()},[])
 if(!data)return <Card loading/>
 const receiver=<Space direction="vertical" style={{width:'100%',maxWidth:760}}>
  <Alert type="info" showIcon message="本企业的必要通知接收地址" description={data.fallback}/>
  {!data.suggested&&<Alert type="warning" message="当前管理员尚未绑定验证邮箱，建议先完成本人邮箱身份。人员档案中未验证的地址不会自动成为登录或通知凭据。" action={<Button onClick={()=>navigate('/identity')}>本人邮箱验证</Button>}/>}
  <Card title={data.verified?'企业通知地址已确认':'确认默认接收地址'}><Form form={form} layout="vertical" onFinish={async values=>{
   if(pending){await http.post('/company/notifications/confirm',{challenge_id:pending.challenge_id,code:values.code,consent:true});setPending(null);await load();message.success('已确认本企业通知接收地址')}
   else{const r=await http.post('/company/notifications',{email:values.email});if(r.data.confirmed){await load();message.success('已使用本人验证邮箱作为默认接收地址')}else{setPending(r.data);message.success(r.data.message)}}
  }}>
   <Form.Item name="email" label="接收必要订阅/缴费/到期通知的邮箱" rules={[{required:true,type:'email'}]}><Input disabled={!!pending} autoComplete="email"/></Form.Item>
   {pending&&<Form.Item name="code" label="该地址收到的验证码" rules={[{required:true}]}><Input autoComplete="one-time-code" maxLength={6}/></Form.Item>}
   <Space><Button type="primary" htmlType="submit">{pending?'验证并设为本企业默认地址':'保存并核验地址'}</Button>{pending&&<Button onClick={()=>setPending(null)}>改地址/重新申请</Button>}</Space>
  </Form></Card>
  {!data.mail_available&&<Alert type="warning" message="平台发件暂未就绪，通知不会冒充已发送；请联系运营方完善发件配置。"/>}
 </Space>
 return localAdmin?<Tabs items={[{key:'receiver',label:'本企业接收地址',children:receiver},{key:'sender',label:'本地发件设置',children:<PlatformNotifications/>}]}/>:receiver
}
