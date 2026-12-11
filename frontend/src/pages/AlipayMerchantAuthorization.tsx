import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Input,Modal,Space,Tag,message} from 'antd'
import {http} from '../api'
import {localTime} from '../time'
import type {MerchantAuthorizationOut,MerchantAuthorizationStartOut} from '../shared/models.generated'

const endpoint='/company/transaction-connections/alipay/authorization'
const labels={unlinked:'未授权',active:'已授权',reauthorize:'需重新授权',revoked:'已撤销'}

export default function AlipayMerchantAuthorization({reload}:{reload:()=>Promise<unknown>}){
 const [status,setStatus]=useState<MerchantAuthorizationOut>(),[pid,setPid]=useState('')
 const [busy,setBusy]=useState(false),[error,setError]=useState('')
 async function load(){setStatus((await http.get<MerchantAuthorizationOut>(endpoint)).data)}
 useEffect(()=>{void load().catch(()=>setError('暂时无法读取支付宝商家授权状态'))},[])
 async function action(work:()=>Promise<void>){
  setBusy(true);setError('')
  try{await work()}catch(e:unknown){
   const response=(e as {response?:{data?:{detail?:unknown}}})?.response
   const detail=response?.data?.detail
   setError(typeof detail==='string'?detail:'操作未完成，请刷新授权状态后重试')
  }finally{setBusy(false)}
 }
 const pending=status?.attempt==='pending'
 return <Card title="支付宝企业商家授权">
  <Space direction="vertical" style={{width:'100%'}}>
   <Alert type="info" showIcon message="企业支付宝 → 授权服务商第三方应用 → 确认本企业商户 → 同步资金账单 → 待复核草稿" description="无需提供个人手机号或在租户页面重复上传应用证书。若支付宝提示应用不能作为被授权方授权，请联系平台核对应用类型；自研收款应用不具备第三方应用授权身份。"/>
   {error&&<Alert type="error" showIcon message={error}/>}
   {status&&<>
    <Descriptions size="small" column={1}>
     <Descriptions.Item label="企业">{status.company}</Descriptions.Item>
     <Descriptions.Item label="授权状态"><Tag color={status.status==='active'?'green':pending?'orange':'default'}>{pending?'待确认企业归属':labels[status.status]}</Tag></Descriptions.Item>
     {status.merchant_tail&&<Descriptions.Item label="已绑定商户">PID 尾号 {status.merchant_tail}</Descriptions.Item>}
     {!!status.products.length&&<Descriptions.Item label="授权范围">{status.products.join('、')}</Descriptions.Item>}
     <Descriptions.Item label="最近同步">{status.last_sync_at?localTime(status.last_sync_at):'暂无'}</Descriptions.Item>
    </Descriptions>
    {status.message&&<Alert type={status.attempt==='failed'||status.status==='reauthorize'?'warning':'info'} message={status.message}/>}
    {!status.available&&<Alert type="warning" showIcon message="平台服务商应用尚未开放，请联系平台管理员。"/>}
    {pending&&<Space direction="vertical">
     <span>扫码返回的商户 PID 尾号 {status.attempt_merchant_tail}。请确认它属于 {status.company}。</span>
     {status.ownership_required&&<Input value={pid} maxLength={16} inputMode="numeric" autoComplete="off"
      aria-label="本企业完整支付宝商户PID" placeholder="输入在支付宝商家平台核对的完整商户 PID"
      onChange={e=>setPid(e.target.value)}/>}
     <Button type="primary" loading={busy} disabled={!!status.ownership_required&&!/^2088\d{12}$/.test(pid)}
      onClick={()=>void action(async()=>{
       const r=await http.post<MerchantAuthorizationOut>(endpoint+'/confirm',{merchant_pid:pid})
       setPid('');setStatus(r.data);await reload();message.success('企业商家授权已启用，昨日账单已排队')
      })}>确认企业归属并启用</Button>
    </Space>}
    <Space wrap>
     <Button type={pending?'default':'primary'} loading={busy} disabled={!status.available}
      onClick={()=>void action(async()=>{
       const r=await http.post<MerchantAuthorizationStartOut>(endpoint+'/start')
       window.location.assign(r.data.authorization_url)
      })}>{status.status==='unlinked'&&!pending?'前往支付宝扫码授权':'重新扫码授权'}</Button>
     <Button onClick={()=>void action(load)}>刷新授权状态</Button>
     {status.merchant_tail&&status.status!=='revoked'&&<Button danger onClick={()=>Modal.confirm({
      title:'停止本系统的支付宝商家同步？',content:'已保存的账单和凭证会保留。可在支付宝商家平台解除服务商授权。',
      okText:'停止同步',cancelText:'返回',
      onOk:()=>action(async()=>{await http.delete(endpoint);await load();await reload()}),
     })}>停止同步</Button>}
    </Space>
   </>}
  </Space>
 </Card>
}
