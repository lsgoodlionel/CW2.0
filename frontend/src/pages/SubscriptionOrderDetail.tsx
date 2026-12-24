import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Space,Typography} from 'antd'
import {http} from '../api'
import {paymentStates,fulfillmentStates} from './PlatformPayments'
import BillingAftercare from './BillingAftercare'
import StripeInvoiceAmounts,{stripeMoney,type StripeAmounts} from './StripeInvoiceAmounts'
const stripeInvoiceStates:Record<string,string> = {
 not_issued:'原收银台未生成商业账单',unavailable:'原收银台记录不足，暂时无法核对',
 not_applicable:'原单尚未具备商业账单查询条件',draft:'草稿',open:'已开具',paid:'已结清',uncollectible:'无法收回',void:'已作废',
}
type StripeInvoice = StripeAmounts & {status:string;number?:string;pdf_url?:string;sandbox?:boolean}

function StripeOrderInvoice({number}:{number:string}){
 const [invoice,setInvoice]=useState<StripeInvoice>()
 const [loading,setLoading]=useState(false)
 async function lookup(){
  setLoading(true);setInvoice(undefined)
  try{const {data}=await http.get<StripeInvoice>('/billing/orders/'+number+'/stripe-invoice');setInvoice(data)}
  finally{setLoading(false)}
 }
 return <Card size="small" title="Stripe 商业账单" style={{marginTop:12}}>
  <Space wrap>
   <Button loading={loading} onClick={()=>void lookup().catch(()=>undefined)}>按原单查询商业账单</Button>
   {invoice&&<Typography.Text>{stripeInvoiceStates[invoice.status]||'待核对'}{invoice.sandbox?' · 沙盒':''}{invoice.number?' · '+invoice.number:''}</Typography.Text>}
   {invoice?.pdf_url&&<a href={invoice.pdf_url} target="_blank" rel="noopener noreferrer">查看 Stripe 商业账单 PDF</a>}
  </Space>
  {invoice?.amount!=null&&<div><StripeInvoiceAmounts invoice={invoice}/></div>}
  <Typography.Paragraph type="secondary">商业账单与平台法定发票分开。查询不会开票或发起付款。</Typography.Paragraph>
 </Card>
}
export default function SubscriptionOrderDetail({number,onBack,onPay}:{number:string;onBack:()=>void;onPay?:(order:any)=>void}){
 const [detail,setDetail]=useState<any>(null)
 async function load(){setDetail((await http.get('/billing/orders/'+number)).data)}
 useEffect(()=>{setDetail(null);void load()},[number])
 const order=detail?.order
 return <Space direction="vertical" style={{width:'100%'}}><Space><Button onClick={onBack}>返回本租户订阅与订单</Button><Button onClick={()=>void load()}>刷新详情</Button></Space><Card title="订阅订单详情" loading={!detail}>
 {order&&<><Descriptions bordered column={{xs:1,md:2}} items={[{key:'n',label:'订单号',children:<Typography.Text copyable>{order.order_no}</Typography.Text>},{key:'p',label:'套餐',children:order.plan_snapshot.name},{key:'b',label:'购买企业',children:order.plan_snapshot.buyer_identity?.company_name||order.plan_snapshot.buyer_identity?.tenant_name||'历史未记录'},{key:'a',label:'订单金额',children:'¥'+(order.amount_fen/100).toFixed(2)+' '+order.currency},{key:'s',label:'支付状态',children:paymentStates[order.state]},{key:'f',label:'服务生效',children:fulfillmentStates[order.fulfillment]},{key:'e',label:'本次权益至',children:detail.service_period?.after?.expires_at||'尚未发放'},{key:'t',label:'付款时间',children:order.paid_at||'尚未确认'},{key:'c',label:'下单时间',children:order.created_at},{key:'method',label:'付款方式',children:({alipay:'支付宝',wechat:'微信',stripe:'Stripe信用卡'} as any)[order.provider]||'待核验'},{key:'trade',label:'支付机构交易号',children:order.provider_trade_no||'未确认'},{key:'r',label:'退款办理',children:detail.refunds.map((r:any)=>r.result).join('；')||'未申请'},{key:'i',label:'发票办理',children:detail.invoices.map((r:any)=>r.result).join('；')||'未申请'}]}/>
 {onPay&&order.state==='pending'&&!order.checkout_expired&&!order.plan_snapshot?.automatic_renewal&&<Button onClick={()=>onPay(order)}>核对后进入原单收银台</Button>}
 {order.provider==='stripe'&&order.state==='paid'&&<StripeOrderInvoice key={order.order_no} number={order.order_no}/>}
 {order.presentment&&<Typography.Paragraph style={{marginTop:12}}>Stripe 实付币种与金额 {stripeMoney(order.presentment.amount,order.presentment.currency)}</Typography.Paragraph>}
 {order.issue&&<Alert type="warning" message={order.issue} style={{marginTop:12}}/>}
 <Typography.Paragraph style={{marginTop:12}}>取消自动续费不等于退款，不缩短已付服务期。退款和发票请在下方按原单办理。</Typography.Paragraph>
 {Object.entries(detail.agreements||{}).length===0?<Typography.Text type="secondary">历史订单未留存本轮新增协议版本证明，不追溯补签。</Typography.Text>:Object.entries(detail.agreements).map(([k,v]:any)=><details key={k}><summary>{v.title} · {v.created_at?.slice(0,10)}版 · {v.digest?.slice(0,16)}</summary><Typography.Paragraph style={{whiteSpace:'pre-wrap'}}>{v.content}</Typography.Paragraph></details>)}
 </>}
 </Card>{order&&<BillingAftercare orders={[order]} onChanged={load}/>}</Space>
}
