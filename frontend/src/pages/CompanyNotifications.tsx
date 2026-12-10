import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Form,Input,Space,Tabs,Tag,message} from 'antd'
import {useNavigate} from 'react-router-dom'
import {http} from '../api'
import {localTime} from '../time'
import PlatformNotifications from './PlatformNotifications'
export default function CompanyNotifications({localAdmin=false}:{localAdmin?:boolean}){
 const [data,setData]=useState<any>(null),[pending,setPending]=useState<any>(null),[form]=Form.useForm(),navigate=useNavigate()
 async function load(){const r=await http.get('/company/notifications');setData(r.data);form.setFieldsValue({email:r.data.email||r.data.suggested||''})}
 useEffect(()=>{void load()},[])
 if(!data)return <Card loading/>
 const receiver=<Space direction="vertical" style={{width:'100%',maxWidth:760}}>
  <Alert type="info" showIcon message="本企业的必要通知接收地址" description={data.fallback}/>
  {!data.suggested&&<Alert type="warning" message="当前管理员尚未绑定验证邮箱，建议先完成本人邮箱身份。人员档案中未验证的地址不会自动成为登录或通知凭据。" action={<Button onClick={()=>navigate('/identity')}>本人邮箱验证</Button>}/>}
  <Card title="企业通知接收地址" extra={<Button onClick={()=>void load()}>刷新状态</Button>}>
   <Descriptions column={1} size="small">
    <Descriptions.Item label="已保存地址">{data.email||'尚未设置'}</Descriptions.Item>
    <Descriptions.Item label="地址验证"><Tag color={data.address_verified?'green':'orange'}>{data.address_verified?'地址已验证':'待验证'}</Tag>{data.verified_at&&localTime(data.verified_at)}</Descriptions.Item>
    <Descriptions.Item label="通知使用状态"><Tag color={data.verified?'green':'orange'}>{data.verified?'可接收通知':'尚不可用'}</Tag>{data.status_reason}</Descriptions.Item>
   </Descriptions><Form form={form} layout="vertical" onFinish={async values=>{
   if(pending){await http.post('/company/notifications/confirm',{challenge_id:pending.challenge_id,code:values.code,consent:true});setPending(null);await load();message.success('地址所有权已验证；请同时核对上方通知使用状态')}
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
