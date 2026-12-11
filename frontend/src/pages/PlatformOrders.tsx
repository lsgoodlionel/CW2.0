import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Input,message,Modal,Space,Table,Tag} from 'antd'
import {http} from '../api'
import {localTime} from '../time'
import {paymentStates,fulfillmentStates} from './PlatformPayments'

const names:Record<string,string>={alipay:'支付宝',wechat:'微信支付',apple:'Apple支付',stripe:'Stripe信用卡',bank:'银行直接付款'}
const fields:Record<string,string>={order:'订单快照',grant:'权益发放记录',before:'变更前',after:'变更后',payment_identity:'收款主体',tenant_current:'企业当前订阅',events:'已验签事件',order_no:'订单号',tenant_id:'企业编号',provider:'支付通道',amount_fen:'金额（分）',currency:'币种',plan_code:'套餐编码',plan_snapshot:'下单套餐',state:'收款状态',fulfillment:'套餐处理',issue:'异常原因',provider_trade_no:'网关交易号',expires_at:'截止时间',paid_at:'付款时间',created_at:'记录时间',tenant_hidden:'企业已隐藏',replaces_order_no:'替代的原订单',checkout_expired:'收银台已过期',config_version:'配置版本',app_id:'应用AppID',merchant_id:'收款商户号',environment:'支付环境',plan:'套餐',status:'订阅状态',max_users:'人数上限',is_active:'启用状态',source:'核验来源',digest:'事件摘要指纹',result:'核验结果',name:'套餐名称',code:'套餐编码',price:'价格（元）',billing_cycle:'计费周期',months:'服务月数',replace_confirmed:'已确认替换',note:'说明'}
const values:Record<string,string>={...paymentStates,...fulfillmentStates,...names,production:'正式环境',sandbox:'沙箱',manual:'人工约定',month:'月',year:'年',active:'正常',trial:'试用',expired:'已到期',suspended:'已停用',query:'主动查单',notify:'验签通知',TRADE_SUCCESS:'支付成功',TRADE_FINISHED:'交易完成',TRADE_CLOSED:'交易关闭',WAIT_BUYER_PAY:'等待买家付款',CNY:'人民币',standard:'标准版',enterprise:'企业版'}
function Evidence({value}:{value:any}) {
 if(value===null || value===undefined)return <span>无记录</span>
 if(typeof value==='string' && /^\d{4}-\d{2}-\d{2}T/.test(value))return <span>{localTime(value)}</span>
 if(typeof value!=='object')return <span>{typeof value==='boolean'?(value?'是':'否'):values[String(value)] || String(value) || '—'}</span>
 if(Array.isArray(value))return <Space direction="vertical">{value.length?value.map((v,i)=><Card size="small" key={i} title={`记录 ${i+1}`}><Evidence value={v}/></Card>):'暂无事件'}</Space>
 return <Descriptions bordered size="small" column={1}>{Object.entries(value).map(([key,v])=><Descriptions.Item key={key} label={fields[key] || `其他信息（${key}）`}><Evidence value={v}/></Descriptions.Item>)}</Descriptions>
}
export default function PlatformOrders({revision=0}:{revision?:number}){
 const [orders,setOrders]=useState<any[]>([]),[invoices,setInvoices]=useState<any[]>([]),[invoiceDetail,setInvoiceDetail]=useState<any>(null),[detail,setDetail]=useState<any>(null),[resolution,setResolution]=useState(''),[checking,setChecking]=useState(''),[feedback,setFeedback]=useState<Record<string,string>>({})
 async function load(){const [o,a]=await Promise.all([http.get('/platform/payments/orders'),http.get('/platform/billing/aftercare')]);setOrders(o.data);setInvoices(a.data.invoices||[])}
 const invoiceStates:Record<string,string>={requested:'申请待审核',processing:'申请处理中',submitted:'已提交待开具',unknown:'结果待核对',issued:'已开具',rejected:'已驳回',canceled:'已撤销',failed:'办理未完成'}
 useEffect(()=>{void load()},[revision])
 async function check(number:string){
  setChecking(number);setFeedback(v=>({...v,[number]:'正在向网关核对…'}))
  try {
   const r=await http.post('/platform/payments/orders/'+number+'/refresh',{}, {timeout:20000});await load()
   if(detail?.order.order_no===number)setDetail((await http.get('/platform/payments/orders/'+number)).data)
   setFeedback(v=>({...v,[number]:new Date().toLocaleTimeString()+' '+(paymentStates[r.data.state] || '核对完成')+'；'+(r.data.issue || fulfillmentStates[r.data.fulfillment] || '请查看订单依据')}))
  } catch(e:any){setFeedback(v=>({...v,[number]:'核对失败：'+(e.response?.data?.detail || '请求超时或网络失败，请稍后重试')}))}
  finally{setChecking('')}
 }
 return <Space direction="vertical" style={{width:'100%'}}>
  <Card title="订单管理" extra={<Button onClick={()=>void load()}>刷新</Button>}><Table rowKey="order_no" size="small" dataSource={orders} pagination={{pageSize:10}} scroll={{x:900}} columns={[
   {title:'订单号',dataIndex:'order_no'},{title:'租户',dataIndex:'tenant_id'},{title:'通道',dataIndex:'provider',render:v=>names[v]},{title:'金额（元）',dataIndex:'amount_fen',render:v=>(v/100).toFixed(2)},
   {title:'收款状态',dataIndex:'state',render:v=>paymentStates[v]||v},{title:'套餐处理',dataIndex:'fulfillment',render:v=><Tag color={v==='needs_review'?'orange':v==='applied'?'green':'default'}>{fulfillmentStates[v]||v}</Tag>},
   {title:'发票',render:(_,o)=>{const r=invoices.find(v=>v.order_no===o.order_no);return r?<Space direction="vertical"><Tag color={r.state==='issued'?'green':'orange'}>{invoiceStates[r.state]||'需核验状态'}</Tag><span>{r.invoice_no||'尚无正式发票号码'}</span><Button size="small" onClick={()=>setInvoiceDetail(r)}>查看发票内容</Button></Space>:<span>{o.state==='paid'?'尚未申请':'未付款，不开票'}</span>}},
   {title:'操作',render:(_,o)=><Space><Button size="small" onClick={async()=>setDetail((await http.get('/platform/payments/orders/'+o.order_no)).data)}>查看依据</Button><Button size="small" loading={checking===o.order_no} disabled={!!checking} onClick={()=>void check(o.order_no)}>向网关核对</Button>{feedback[o.order_no] && <span>{feedback[o.order_no]}</span>}</Space>}
  ]}/></Card>
  <Modal title="原订单订阅费用发票" open={!!invoiceDetail} onCancel={()=>setInvoiceDetail(null)} footer={null} width={720}>{invoiceDetail&&<Space direction="vertical" style={{width:'100%'}}>
   <Descriptions bordered size="small" column={1}><Descriptions.Item label="原订单">{invoiceDetail.order_no}</Descriptions.Item><Descriptions.Item label="企业 / 状态">租户 {invoiceDetail.tenant_id} · {invoiceStates[invoiceDetail.state]||invoiceDetail.state}</Descriptions.Item><Descriptions.Item label="购买方抬头 / 税号">{invoiceDetail.buyer?.name} / {invoiceDetail.buyer?.tax_no}</Descriptions.Item><Descriptions.Item label="销售方抬头 / 税号">{invoiceDetail.issuer?.seller_name||'原申请未记录'} / {invoiceDetail.issuer?.tax_no||'原申请未记录'}</Descriptions.Item><Descriptions.Item label="含税金额">¥{(invoiceDetail.amount_fen/100).toFixed(2)}</Descriptions.Item><Descriptions.Item label="正式发票号">{invoiceDetail.invoice_no||'尚未取得'}</Descriptions.Item><Descriptions.Item label="办理说明">{invoiceDetail.result}</Descriptions.Item></Descriptions>
   <Alert type="info" message="内容与税额以官方正式发票原件为准；申请受理或支付成功不代表已开票。退款前须先核对撤销 / 红冲。"/>
   {invoiceDetail.state==='issued'&&invoiceDetail.file_url&&<Button href={invoiceDetail.file_url} target="_blank" rel="noreferrer">查看正式发票 / 下载原件</Button>}
  </Space>}</Modal>
  <Modal title="订单与权益依据" open={!!detail} onCancel={()=>{setDetail(null);setResolution('')}} footer={null} width={800}><Alert type="info" message="订单快照、已验签事件摘要和权益前后值；不显示密钥或付款人敏感信息。退款或权益例外由平台核验，不能用截图手动标记已付款。"/>{detail && <Evidence value={detail} />}
   {detail?.order.fulfillment==='needs_review' && <Space direction="vertical" style={{width:'100%'}}><Alert type="warning" message="先向网关核对，按事实在租户管理调整权益；下方仅登记人工处理完成，不自动改套餐、不发起退款。"/><Input.TextArea value={resolution} onChange={e=>setResolution(e.target.value)} placeholder="填写已核对的支付/退款及人工权益处理依据，至少8字"/><Button disabled={resolution.trim().length<8} onClick={async()=>{await http.post('/platform/payments/orders/'+detail.order.order_no+'/resolve',{reason:resolution.trim(),expected_subscription:detail.tenant_current});setDetail(null);setResolution('');await load();message.success('已记录人工处理，未再次叠加权益')}}>记录已人工处理（不再自动发放）</Button></Space>}
  </Modal>
 </Space>
}
