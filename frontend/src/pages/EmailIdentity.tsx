import AgreementConsent from '../components/AgreementConsent'
import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Descriptions,Form,Input,Space,message} from 'antd'
import {useLocation,useNavigate,useSearchParams} from 'react-router-dom'
import {http,setToken,AuthUser} from '../api'

function acceptLogin(data:any,onSuccess?:(user:AuthUser)=>void){
 if(!data.token){message.success(data.message||'验证完成，请重新登录');return false}
 setToken(data.token)
 if(onSuccess)onSuccess(data.user)
 else window.location.assign(data.user.is_saas&&data.user.is_super_admin?'/platform':'/')
 return true
}
const ownershipRule={validator:(_:unknown,value:boolean)=>value?Promise.resolve():Promise.reject(new Error('请确认本人邮箱及本次操作'))}

export function EmailAccount(){
 const [data,setData]=useState<any>(null),[pending,setPending]=useState<any>(null),[busy,setBusy]=useState(false),[form]=Form.useForm()
 async function load(){setData((await http.get('/auth/email/profile')).data)}
 useEffect(()=>{void load()},[])
 if(!data)return <Card loading/>
 return <Space direction="vertical" style={{width:'100%',maxWidth:760}}>
  <Alert showIcon type="info" message="唯一邮箱身份与账号安全" description={data.message}/>
  <Descriptions bordered column={1} items={[{key:'email',label:'验证邮箱',children:data.email||'尚未绑定'},{key:'status',label:'状态',children:data.email_verified?'已验证':'既有账号过渡登录'},{key:'legacy',label:'原账号',children:data.legacy_username||'绑定后SaaS使用邮箱登录'},{key:'scope',label:'身份边界',children:data.platform_only?'平台运营账号，不能查看企业账务':'企业账号，可按成员关系切换账套'}]}/>
  {!data.mail_available&&<Alert type="warning" message="平台尚未启用邮件验证，请联系运营方配置；既有账号不会在此时被自动停用或强制改名。"/>}
  <Card title={pending?'验证新邮箱':'绑定或变更本人邮箱'}>
   <Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{
    if(!pending){const r=await http.post('/auth/email/bind/request',{email:values.email,current_password:values.current_password});setPending(r.data);form.setFieldsValue({current_password:''});message.success(r.data.message)}
    else{const r=await http.post('/auth/email/bind/complete',{challenge_id:pending.challenge_id,code:values.code,consent:values.consent});acceptLogin(r.data)}
   }finally{setBusy(false)}}}>
    {!pending?<><Form.Item name="email" label="本人邮箱" rules={[{required:true,type:'email'}]}><Input autoComplete="email"/></Form.Item><Form.Item name="current_password" label="当前登录密码（只用于验证本人，不改密码）" rules={[{required:true}]}><Input.Password autoComplete="current-password"/></Form.Item></>:<><Alert message={'邮件已排队至 '+pending.recipient+'；请核收件及垃圾邮箱，不向他人提供验证码。'}/><Form.Item name="code" label="邮箱验证码" rules={[{required:true}]}><Input autoComplete="one-time-code" maxLength={6}/></Form.Item><Form.Item name="consent" valuePropName="checked" rules={[ownershipRule]}><Checkbox>确认这是本人邮箱，并确认本次账号身份变更</Checkbox></Form.Item></>}
    <Space><Button htmlType="submit" type="primary" loading={busy} disabled={!data.mail_available}>{pending?'验证并更新登录身份':'发送验证邮件'}</Button>{pending&&<Button onClick={()=>{setPending(null);form.resetFields()}}>重新申请/改地址</Button>}</Space>
   </Form>
  </Card>
  <Alert type="warning" message="邮箱变更后旧登录会话失效，SaaS需用验证邮箱登录；各企业独立设置的账单通知地址不会被静默改写，请按账套检查。"/>
 </Space>
}

export function EmailRegistration({onSuccess,onBackToLogin}:{onSuccess:(user:AuthUser)=>void;onBackToLogin?:()=>void}){
 const [agreements,setAgreements]=useState<Record<string,string>>({})
 const [params,setParams]=useSearchParams(),[pending,setPending]=useState<string|undefined>(params.get('challenge')||undefined),[recipient,setRecipient]=useState('已申请的邮箱'),[busy,setBusy]=useState(false),[form]=Form.useForm()
 return <div style={{maxWidth:520,margin:'8vh auto'}}><Card title="邮箱验证注册企业账套"><Space direction="vertical" style={{width:'100%'}}>
  <Alert type="info" message="先验证邮箱，再开通账套；已有邮箱账号使用当前密码，不重复创建身份。平台运营账号须另用独立企业邮箱。"/>
  <Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{
   if(!pending){const r=await http.post('/auth/email/request',{purpose:'register',email:values.email,tenant_name:values.tenant_name,display_name:values.display_name||'',agreements});setPending(r.data.challenge_id);setRecipient(r.data.recipient);setParams({challenge:r.data.challenge_id});message.success(r.data.message)}
   else{const r=await http.post('/auth/email/complete',{challenge_id:pending,code:values.code,password:values.password,consent:values.consent});acceptLogin(r.data,onSuccess)}
  }finally{setBusy(false)}}}>
   {!pending?<><Form.Item name="email" label="本人邮箱（唯一账号身份）" rules={[{required:true,type:'email'}]}><Input autoComplete="email"/></Form.Item><Form.Item name="tenant_name" label="企业/账套名称" rules={[{required:true,max:200}]}><Input/></Form.Item><Form.Item name="display_name" label="本人显示名"><Input/></Form.Item></>:<><Alert message={'请核对 '+recipient+' 的验证码；也可重新打开验证邮件中的链接查看本次申请。'}/><Form.Item name="code" label="邮箱验证码" rules={[{required:true}]}><Input autoComplete="one-time-code" maxLength={6}/></Form.Item><Form.Item name="password" label="新账号至少8位；已有邮箱账号填写当前密码" rules={[{required:true,min:1,max:200}]}><Input.Password autoComplete="new-password"/></Form.Item><Form.Item name="consent" valuePropName="checked" rules={[ownershipRule]}><Checkbox>确认使用本人邮箱开通本次账套，并接收必要身份与订阅通知</Checkbox></Form.Item></>}
   {!pending&&<AgreementConsent value={agreements} onChange={setAgreements}/>}
   <Space><Button type="primary" htmlType="submit" disabled={!pending&&Object.keys(agreements).length!==2} loading={busy}>{pending?'验证并开通账套':'发送验证邮件'}</Button>{pending&&<Button onClick={()=>{setPending(undefined);setParams({});form.resetFields()}}>重新申请</Button>}<Button onClick={onBackToLogin}>返回登录</Button></Space>
  </Form>
 </Space></Card></div>
}

export function EmailAction(){
 const location=useLocation(),navigate=useNavigate(),[info,setInfo]=useState<any>(null),[error,setError]=useState(false),[busy,setBusy]=useState(false),[form]=Form.useForm()
 const hash=new URLSearchParams(location.hash.slice(1)),number=hash.get('challenge'),token=hash.get('token')
 useEffect(()=>{if(!number||!token){setError(true);return}http.post('/auth/email/state',{challenge_id:number,token}).then(r=>setInfo(r.data)).catch(()=>setError(true))},[number,token])
 return <div style={{maxWidth:560,margin:'8vh auto'}}><Card title="邮箱验证与邀请确认">
  {error?<Alert type="warning" message="链接缺失、失效或已使用，请重新申请；不要把验证码或链接交给他人。"/>:!info?<Card loading/>:<Space direction="vertical" style={{width:'100%'}}>
   <Descriptions column={1} items={[{key:'email',label:'邮箱',children:info.recipient},{key:'tenant',label:'目标身份',children:info.purpose==='platform_invite'?'平台运营账号（无企业账务权）':info.tenant_name||'本人账号'},{key:'type',label:'操作',children:({register:'开通企业账套',reset:'重设本人密码',invite:'接受企业成员邀请',owner_invite:'激活企业负责人',platform_invite:'接受平台运营邀请'} as any)[info.purpose]||'邮箱验证'},{key:'role',label:'权限',children:info.is_tenant_admin?'目标企业管理员':'以当前申请为准'}]}/>
   <Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{const r=await http.post('/auth/email/complete',{challenge_id:number,token,password:values.password,consent:values.consent});if(!acceptLogin(r.data))navigate('/login')}finally{setBusy(false)}}}>
    <Form.Item name="password" label={info.purpose==='reset'?'新的登录密码':info.existing_account?'当前邮箱账号密码':'设置新账号密码'} rules={[{required:true,min:info.existing_account&&info.purpose!=='reset'?1:8}]}><Input.Password autoComplete={info.existing_account&&info.purpose!=='reset'?'current-password':'new-password'}/></Form.Item>
    <Form.Item name="consent" valuePropName="checked" rules={[ownershipRule]}><Checkbox>确认本人邮箱及上述目标身份，接受本次操作和必要服务通知</Checkbox></Form.Item>
    <Button type="primary" htmlType="submit" loading={busy}>验证并继续</Button>
   </Form>
  </Space>}
 </Card></div>
}

export function EmailReset(){
 const [pending,setPending]=useState<any>(null),[busy,setBusy]=useState(false),[form]=Form.useForm(),navigate=useNavigate()
 return <div style={{maxWidth:520,margin:'8vh auto'}}><Card title="通过本人验证邮箱重设密码"><Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{if(!pending){const r=await http.post('/auth/email/request',{email:values.email,purpose:'reset'});setPending(r.data);message.success(r.data.message)}else{const r=await http.post('/auth/email/complete',{challenge_id:pending.challenge_id,code:values.code,password:values.password,consent:values.consent});message.success(r.data.message);navigate('/login')}}finally{setBusy(false)}}}>
  {!pending?<Form.Item name="email" label="已验证的本人邮箱" rules={[{required:true,type:'email'}]}><Input autoComplete="email"/></Form.Item>:<><Alert message="请查收验证邮件。未绑定邮箱的既有账号须先登录绑定，不能冒用人员档案中的未验证地址。"/><Form.Item name="code" label="邮箱验证码" rules={[{required:true}]}><Input autoComplete="one-time-code" maxLength={6}/></Form.Item><Form.Item name="password" label="新密码（至少8位）" rules={[{required:true,min:8}]}><Input.Password autoComplete="new-password"/></Form.Item><Form.Item name="consent" valuePropName="checked" rules={[ownershipRule]}><Checkbox>确认本人申请重设密码，并使旧会话失效</Checkbox></Form.Item></>}
  <Space><Button type="primary" htmlType="submit" loading={busy}>{pending?'验证并重设':'发送验证邮件'}</Button><Button onClick={()=>navigate('/login')}>返回登录</Button></Space>
 </Form></Card></div>
}
