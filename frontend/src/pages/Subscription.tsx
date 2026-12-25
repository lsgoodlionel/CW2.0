import DataLifecycle from './DataLifecycle'
import {useEffect,useRef,useState} from 'react'
import {Alert,Button,Card,Checkbox,Descriptions,message,Modal,QRCode,Select,Space,Switch,Table,Tag,Typography} from 'antd'
import {useSearchParams} from 'react-router-dom'
import {http} from '../api'
import {paymentStates,fulfillmentStates} from './PlatformPayments'
import BillingAftercare from './BillingAftercare'
import AgreementConsent from '../components/AgreementConsent'
import SubscriptionRenewal from './SubscriptionRenewal'
import SubscriptionOrderDetail from './SubscriptionOrderDetail'
import SubscriptionPlanComparison,{describePlanModules,type ComparablePlan,type PlanLimits} from './SubscriptionPlanComparison'

export default function Subscription(){
 const [data,setData]=useState<any>(null),[plan,setPlan]=useState<string>(),[provider,setProvider]=useState<string>(),[quote,setQuote]=useState<any>(null),[replace,setReplace]=useState(false),[busy,setBusy]=useState(false),[checkout,setCheckout]=useState<any>(null),[selected,setSelected]=useState<any>(null)
 const [agreements,setAgreements]=useState<Record<string,string>>({})
 const [archived,setArchived]=useState(false),[parent,setParent]=useState<string>()
 const purchase=useRef<HTMLDivElement>(null)
 const [quoteRevision,refreshQuote]=useState(0)
 const retry=useRef(crypto.randomUUID()),[params,setParams]=useSearchParams()
 async function load(){const r=await http.get('/billing',{params:{include_archived:archived}});setData(r.data);return r.data}
 useEffect(()=>{void load()},[archived])
 useEffect(()=>{if(!selected){const waiting=data?.orders.find((o:any)=>o.awaiting_payment_time);if(waiting)setSelected(waiting)}},[data,selected])
 useEffect(()=>{let ignore=false;setQuote(null);setReplace(false);retry.current=crypto.randomUUID();if(plan)http.post('/billing/quote',{plan_code:plan}).then(r=>{if(!ignore)setQuote(r.data)}).catch(()=>undefined);return()=>{ignore=true}},[plan,quoteRevision])
 useEffect(()=>{const number=params.get('order');if(number && /^CW[a-z0-9]{32}$/.test(number))http.post('/billing/orders/'+number+'/refresh',{}, {timeout:15000}).then(r=>{setSelected(r.data);void load()}).catch(()=>undefined)},[params])
 useEffect(()=>{
   if(!selected || (!selected.awaiting_payment_time && (selected.state!=='pending' || selected.checkout_expired)))return
   let active=true
   let attempts=0,inFlight=false
   const timer=setInterval(()=>{if(inFlight)return;if(++attempts>12){clearInterval(timer);return}inFlight=true;http.post('/billing/orders/'+selected.order_no+'/refresh',{}, {timeout:15000}).then(r=>{if(active){setSelected(r.data);if(r.data.state!=='pending' || r.data.checkout_expired){setCheckout(null);void load()}}}).catch(()=>undefined).finally(()=>{inFlight=false})},10000)
   return()=>{active=false;clearInterval(timer)}
 },[selected?.order_no,selected?.state,selected?.checkout_expired,selected?.awaiting_payment_time])
 async function pay(order:any){setBusy(true);try{const r=await http.post('/billing/orders/'+order.order_no+'/checkout');setSelected(order);setCheckout(r.data)}finally{setBusy(false)}}
 async function create(){if(!quote || !provider)return;setBusy(true);try{const r=await http.post('/billing/orders',{plan_code:plan,provider,idempotency_key:retry.current,accept_replace_period:replace,quote_token:quote.quote_token,replacement_for:parent,agreements});setParent(undefined);await load();await pay(r.data)}finally{setBusy(false)}}
 async function restart(o:any){setParent(o.order_no);setPlan(o.plan_code);setProvider(o.provider);retry.current=crypto.randomUUID();const r=await http.post('/billing/quote',{plan_code:o.plan_code});setQuote(r.data);setReplace(false);message.info('已带入当前报价，请核对后创建新订单')}
 function archive(o:any){Modal.confirm({title:o.tenant_hidden?'恢复订单显示？':'隐藏过期订单？',content:'保留到账核对和审计记录；隐藏不会关闭第三方交易，延迟到账仍正常处理。',onOk:async()=>{await http.post('/billing/orders/'+o.order_no+'/archive',{hidden:!o.tenant_hidden});await load()}})}
 const currentLimits:PlanLimits|null|undefined=data?.current.plan_limits
 const currentModules=describePlanModules(currentLimits)
 const manualVoucherLimit=currentLimits?.monthly_manual_vouchers
 const days=data?.expiry_reminder?.days_to_expiry
 const currentPlan=data?.plans.find((p:any)=>p.code===data.current.plan&&p.is_active&&['month','year'].includes(p.billing_cycle)&&Number(p.price)>0)
 const pending=data?.pending_manual_order
 const paused=data&&(!data.current.is_active||data.current.status==='suspended')
 function manualRenew(){
   if(!data||paused)return
   if(pending){setParams({order_detail:pending.order_no});return}
   setParent(undefined);setAgreements({});setReplace(false);setQuote(null)
   setPlan(currentPlan&&data.current.expires_at?currentPlan.code:undefined)
   setProvider(data.channels.find((c:any)=>c.provider==='alipay')?.provider)
   refreshQuote(n=>n+1)
   purchase.current?.scrollIntoView({block:'start',behavior:'smooth'})
 }
 if(params.get('order_detail'))return <SubscriptionOrderDetail number={params.get('order_detail')!} onPay={o=>{setParams(previous=>{const next=new URLSearchParams(previous);next.delete('order_detail');return next});void pay(o)}} onBack={()=>setParams(previous=>{const next=new URLSearchParams(previous);next.delete('order_detail');return next})}/>
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert type="info" showIcon message="当前租户的套餐与支付" description="仅本租户管理员可操作。价格、配额和周期由服务端核定，支付完成后由验签回调或主动查单确认；收银台返回页面、付款截图不能作为已到账依据。"/>
  <Card title="当前订阅" extra={<Button onClick={()=>void load()}>刷新</Button>}>
   <Typography.Paragraph type="secondary">以下权益按本企业当前订阅记录显示。下方可购套餐使用最新目录。</Typography.Paragraph>
   <Descriptions column={{xs:1,sm:2}}>
    <Descriptions.Item label="套餐">{data?.plans.find((p:any)=>p.code===data.current.plan)?.name || data?.current.plan}</Descriptions.Item>
    <Descriptions.Item label="有效期至">{data?.current.expires_at || (data?'人工不限期':'加载中')}</Descriptions.Item>
    <Descriptions.Item label="剩余服务期">{days==null?'无固定期限或待核实':days===0?'今天到期，当日仍有效':days<0?'已到期 '+(-days)+' 天':'距到期日 '+days+' 天'}</Descriptions.Item>
    <Descriptions.Item label="到期提醒邮件">{data?.expiry_reminder?.email_status||'正在核对'}</Descriptions.Item>
    <Descriptions.Item label="启用人数上限">{data ? data.current.max_users || '不限' : '—'}</Descriptions.Item>
    <Descriptions.Item label="账号总数上限（含停用）">{data ? currentLimits?.max_members || '不限' : '—'}</Descriptions.Item>
    <Descriptions.Item label="每月手工凭证">{data ? manualVoucherLimit ? `当月凭证达到 ${manualVoucherLimit} 张后停增` : '不限' : '—'}</Descriptions.Item>
    <Descriptions.Item label="已开通的扩展功能" span="filled">{data ? currentModules.available.join('、') || '仅基础账务' : '—'}</Descriptions.Item>
    <Descriptions.Item label="未开通的扩展功能" span="filled">{data ? currentModules.unavailable.join('、') || '无' : '—'}</Descriptions.Item>
    <Descriptions.Item label="状态">{paused?'已停用':days!=null&&days<0?'已到期':({trial:'试用',active:'有效',expired:'已到期',suspended:'已停用'} as any)[data?.current.status]}</Descriptions.Item>
  </Descriptions>
  {data&&<Space direction="vertical">
    {params.has('expires')&&params.get('expires')!==data.current.expires_at&&<Alert type="info" message="这条提醒对应的服务期已变化，请按上方当前有效期核对。"/>}
    <Button disabled={paused} onClick={manualRenew}>{pending?'查看原待付款订单':currentPlan&&data.current.expires_at?'手动续费当前套餐':'查看可售套餐'}</Button>
    {paused?'租户已停用，请联系平台核验。':pending?'已有待付款订单，请先核对原单，避免重复下单。':!data.current.expires_at?'当前为人工不限期，改为付费周期须核对替换规则。':!currentPlan?'原套餐不在当前可售目录中，请自行选择。':'此入口仅预选套餐和普通支付方式，核对报价与协议后再下单。'}
  </Space>}</Card>
  {selected?.awaiting_payment_time&&<Alert type="info" showIcon message="正在从官方网关重新核对支付时间与套餐生效结果" description="请勿重复付款。页面每10秒核对，最多12次；取得有效支付时间后按订单快照自动续办，已经生效的订单不会重复发放。仍未解决时可点击订单的核对到账，或联系平台检查具体例外。"/>}
  <div ref={purchase}><Card title="可购套餐 · 购买或续费">
   {parent && <Alert type="info" closable onClose={()=>setParent(undefined)} message={'重新发起订单：'+parent} description="按当前价格重新报价。若旧单和新单均到账，重复权益转平台人工处理，不重复延长订阅。"/>}
   <Space direction="vertical" style={{width:'100%'}}>
    <SubscriptionPlanComparison plans={(data?.plans || []).filter((p:ComparablePlan)=>p.is_active && ['month','year'].includes(p.billing_cycle) && Number(p.price)>0)}
      selected={plan} onSelect={code=>{setParent(undefined);setPlan(code)}}/>
    <Select style={{width:350,maxWidth:'100%'}} placeholder="选择已开通支付方式" value={provider} onChange={v=>{setProvider(v);retry.current=crypto.randomUUID()}} options={(data?.channels || []).map((c:any)=>({value:c.provider,label:c.label+(c.environment==='sandbox'?'（沙箱，不改正式权益）':'')}))}/>
    {provider==='stripe'&&<Typography.Text type="secondary">套餐以人民币报价。Stripe 收银台在符合条件时提供当地币种及最终应付金额，请按收银台价和费用核对。</Typography.Text>}
    {provider==='alipay'||provider==='wechat'?<Typography.Text type="secondary">本通道按人民币订单收款，付款工具涉及的换汇以支付页面为准。</Typography.Text>:null}
    {!data?.channels.length && <Alert type="warning" message="尚无已启用且验证通过的支付通道，请联系平台管理员配置支付管理。"/>}
    {quote && <><Descriptions column={1}><Descriptions.Item label="本次应付"><Typography.Text strong>¥{(quote.amount_fen/100).toFixed(2)}（人民币）</Typography.Text></Descriptions.Item><Descriptions.Item label="按今日付款预计服务期">{quote.estimated_start} 至 {quote.estimated_end}（以实际到账为准）</Descriptions.Item><Descriptions.Item label="服务期规则">{quote.policy}</Descriptions.Item></Descriptions>
     {quote.requires_replace_confirmation && <Alert type="warning" showIcon message="本次会替换现有套餐或人工不限期订阅" description={<Checkbox checked={replace} onChange={e=>setReplace(e.target.checked)}>我已核对旧有效期，确认本次从实际付款日起按新周期计费，不折算旧剩余时长，不自动退款。</Checkbox>}/>}</>}
    <AgreementConsent value={agreements} onChange={setAgreements}/>
    <Button type="primary" loading={busy} disabled={Object.keys(agreements).length!==2 || !quote || !provider || quote.requires_replace_confirmation && !replace} onClick={()=>void create()}>创建订单并打开收银台</Button>
   </Space>
  </Card></div>
  <SubscriptionRenewal current={data?.current}/>
  {selected?.state==='paid' && <Alert type={selected.fulfillment==='applied'?'success':'warning'} showIcon message={fulfillmentStates[selected.fulfillment]} description={<Space><span>{selected.issue || '付款已验签核对，套餐已按订单快照处理。'}</span>{selected.fulfillment==='applied' && <Button onClick={()=>window.location.assign('/')}>重新载入系统权益</Button>}</Space>}/>}
  <Card title="本租户支付订单" extra={<Space>显示隐藏订单<Switch checked={archived} onChange={setArchived}/></Space>}><Table<any> rowKey="order_no" size="small" dataSource={data?.orders || []} pagination={{pageSize:10}} scroll={{x:800}} columns={[
    {title:'订单号',render:(_,o)=><Button type="link" onClick={()=>setParams(previous=>{const next=new URLSearchParams(previous);next.set('order_detail',o.order_no);return next})}>{o.order_no}</Button>},{title:'套餐',render:(_,o)=>o.plan_snapshot.name},{title:'应付金额（元）',dataIndex:'amount_fen',render:v=>(v/100).toFixed(2)},
    {title:'支付状态',dataIndex:'state',render:(v,o)=>o.checkout_expired?'收银台已过期，到账待核':paymentStates[v]||v},{title:'套餐处理',dataIndex:'fulfillment',render:v=><Tag color={v==='needs_review'?'orange':v==='applied'?'green':'default'}>{fulfillmentStates[v]||v}</Tag>},
    {title:'说明',dataIndex:'issue'},{title:'操作',render:(_,o)=><Space>{o.state==='pending' && !o.checkout_expired && !o.plan_snapshot.automatic_renewal && <Button size="small" loading={busy} onClick={()=>void pay(o)}>继续付款</Button>}{(o.checkout_expired || o.state==='closed') && o.state!=='paid' && <><Button size="small" onClick={()=>void restart(o)}>重新发起</Button><Button size="small" onClick={()=>archive(o)}>{o.tenant_hidden?'恢复显示':'删除／隐藏'}</Button></>}<Button size="small" onClick={async()=>{const r=await http.post('/billing/orders/'+o.order_no+'/refresh',{}, {timeout:15000});setSelected(r.data);await load();message.info('已按官方网关结果核对')}}>核对到账</Button></Space>}
  ]}/></Card>
  <DataLifecycle/><BillingAftercare orders={data?.orders||[]} onChanged={load}/>
  <Modal title="套餐支付收银台" open={!!checkout} onCancel={()=>setCheckout(null)} footer={null}>
    {checkout && <Space direction="vertical" style={{width:'100%'}}>
      <Alert type={checkout.environment==='sandbox'?'warning':'info'} message={checkout.environment==='sandbox'?'当前为沙箱支付，不变更正式租户权益':'请核对官方收银台显示的商户和金额后，由本人确认付款'}/>
      <Typography.Text copyable>{selected?.order_no}</Typography.Text><Typography.Text strong>¥{((selected?.amount_fen || 0)/100).toFixed(2)}</Typography.Text>
      {checkout.kind==='qrcode'?<QRCode value={checkout.url} size={220}/>:<Button type="primary" href={checkout.url} target="_blank" rel="noopener noreferrer">前往官方收银台</Button>}
      <Typography.Paragraph type="secondary">页面每10秒主动核对。关闭页面不丢失订单；可从订单列表继续核对。请勿重复付款，网络中断不代表支付失败。</Typography.Paragraph>
    </Space>}
  </Modal>
 </Space>
}
