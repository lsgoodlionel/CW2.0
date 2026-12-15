import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Input,Modal,Space,Tag,message} from 'antd'
import {http} from '../api'
import {localTime} from '../time'
import {useLocation} from 'react-router-dom'
import type {MerchantAuthorizationOut,MerchantAuthorizationStartOut} from '../shared/models.generated'

const endpoint='/company/transaction-connections/alipay/authorization'
const labels={unlinked:'未授权',active:'已授权',reauthorize:'需重新授权',revoked:'已撤销'}
const callbackMessages:Record<string,string>={
 legacy_return:'已到达授权回跳页，但旧版回跳未提供处理阶段。若刷新后仍未授权，请从本企业重新开始授权。',
 browser_missing:'回跳未携带发起浏览器的安全关联信息，请在原发起浏览器重新开始授权。不要复制授权码或令牌。',
 state_mismatch:'回跳状态与当前浏览器的授权尝试不一致，请从当前企业重新开始授权。',
 code_invalid:'回跳未提供有效的应用授权码，请从当前企业重新开始授权。',
 attempt_missing:'未找到当前浏览器发起的授权尝试，请从当前企业重新开始授权。',
 attempt_expired:'本次授权窗口已过期，请重新开始，并在十分钟内完成授权及企业归属确认。',
 attempt_used:'本次回跳已处理或被后续尝试替代，请查看当前授权状态，不要重复提交旧回跳。',
 application_changed:'扫码期间平台应用配置已变化，请刷新后重新开始授权。',
 application_mismatch:'回跳应用与平台第三方应用不匹配，已拒绝关联，请联系平台核对。',
 code_replayed:'该授权码已被处理，已拒绝重复使用，请查看当前授权状态。',
 invalid_parameters:'回跳参数格式或唯一性校验未通过，已拒绝关联。',
 verification_failed:'已接收回跳，但授权验签、令牌或接口范围核验未完成，请查看下方原因。',
}

export default function AlipayMerchantAuthorization({reload}:{reload:()=>Promise<unknown>}){
 const location=useLocation(),params=new URLSearchParams(location.search)
 const callbackResult=params.get('alipay_result')||(params.get('alipay_authorization')==='return'?'legacy_return':''),diagnostic=params.get('alipay_diagnostic')||''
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
   {callbackMessages[callbackResult]&&<Alert type="warning" showIcon message={callbackMessages[callbackResult]}
    description={/^[0-9a-f]{12}$/.test(diagnostic)?'回跳诊断编号 '+diagnostic:undefined}/>}
   {status&&<>
    <Descriptions size="small" column={1}>
     <Descriptions.Item label="企业">{status.company}</Descriptions.Item>
     <Descriptions.Item label="授权状态"><Tag color={status.status==='active'?'green':pending?'orange':'default'}>{pending?'待确认企业归属':status.attempt==='waiting'?'等待本人授权返回':status.attempt==='processing'?'正在核验授权':status.attempt==='failed'?'授权核验未完成':labels[status.status]}</Tag></Descriptions.Item>
     {status.merchant_tail&&<Descriptions.Item label="已绑定商户">PID 尾号 {status.merchant_tail}</Descriptions.Item>}
     {!!status.products.length&&<Descriptions.Item label="授权范围">{status.products.join('、')}</Descriptions.Item>}
     <Descriptions.Item label="最近同步">{status.last_sync_at?localTime(status.last_sync_at):'暂无'}</Descriptions.Item>
    </Descriptions>
    {status.message&&<Alert type={status.attempt==='failed'||status.status==='reauthorize'?'warning':'info'} message={status.message}/>}
    {status.status==='active'&&<Alert type="info" message="资金账单按T+1提供，不含当日实时流水" description="通常次日生成，系统在北京时间09:30后同步，特殊情况可能延迟。账单待生成不代表授权失效；运营企业自身平台的已核验付款/退款会先在交易页显示待对账提示，不直接作为资金流水或收入。"/>}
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
       const check=(await http.get<MerchantAuthorizationOut>(endpoint)).data
       if(check.attempt!=='waiting')throw {response:{data:{detail:'浏览器未保存本次授权关联信息，请允许本站安全Cookie后重试；尚未跳转支付宝。'}}}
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
