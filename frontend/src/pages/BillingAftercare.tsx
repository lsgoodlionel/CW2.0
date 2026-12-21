import {useEffect,useRef,useState} from 'react'
import {Alert,Button,Card,Checkbox,DatePicker,Descriptions,Form,Input,message,Modal,Space,Table,Tag} from 'antd'
import {http} from '../api'
const states:Record<string,string>={requested:'待审核',processing:'已发起，等待确认',unknown:'结果待核对',succeeded:'已原路退款',rejected:'已驳回',issued:'已开具',submitted:'已提交开票',failed:'办理未完成',canceled:'已撤销'}
export default function BillingAftercare({platform=false,orders=[],onChanged}:{platform?:boolean;orders?:any[];onChanged?:()=>Promise<any>}){
 const [data,setData]=useState<any>({refunds:[],invoices:[]}),[busy,setBusy]=useState(false),[refund,setRefund]=useState<any>(null),[form]=Form.useForm()
 const [refundQuote,setRefundQuote]=useState<any>(null),[termination,setTermination]=useState('')
 const quoteSequence=useRef(0)
 async function quoteRefund(order:any,date=''){
   const sequence=++quoteSequence.current
   setRefundQuote(null)
   const {data}=await http.get('/billing/orders/'+order.order_no+'/refund-quote',{params:date?{termination_date:date}:{}})
   if(sequence===quoteSequence.current)setRefundQuote(data)
 }
 const [invoice,setInvoice]=useState<any>(null),[invoiceForm]=Form.useForm()
 async function load(){setData((await http.get(platform?'/platform/billing/aftercare':'/billing/aftercare')).data)}
 useEffect(()=>{void load()},[platform])
 const paid=orders.filter(o=>o.state==='paid'&&o.provider==='alipay'&&!data.refunds.some((r:any)=>r.order_no===o.order_no&&['requested','processing','unknown'].includes(r.state)))
 return <Card size="small" title={platform?'订阅退款与发票办理':'退款与订阅发票'} extra={<Button onClick={()=>void load()}>刷新办理进度</Button>}>
  <Alert type="info" showIcon message={platform?'退款会产生真实原路资金操作，请核对原订单与服务期':'支付宝订阅按未使用服务期核算原路退款'} description={data.refund_policy||'仅支持原单、原收款主体与唯一退款号。结果未知只查原申请，不能重复退款；订阅后续变化不会被自动覆盖。'} style={{marginBottom:12}}/>
  {!platform&&<Space wrap style={{marginBottom:12}}>{paid.map(o=><Button disabled={data.invoices.some((r:any)=>r.order_no===o.order_no&&!['rejected','canceled'].includes(r.state))} title="已申请或开具发票须先由运营方核实撤销/红冲" key={o.order_no} onClick={async()=>{form.resetFields();setRefundQuote(null);setTermination('');setRefund({order:o,key:crypto.randomUUID()});await quoteRefund(o)}}>申请退款：{o.plan_snapshot.name} ¥{(o.amount_fen/100).toFixed(2)} · 订单{o.order_no.slice(-8)}</Button>)}</Space>}
  <Table<any> size="small" rowKey="id" dataSource={data.refunds} pagination={{pageSize:5}} scroll={{x:800}} columns={[{title:'原订单',dataIndex:'order_no'},{title:'退款金额',render:(_,r)=>'¥'+(r.amount_fen/100).toFixed(2)},{title:'服务期核算',render:(_,r)=>r.settlement?<span>{r.settlement.start||'尚未履约'} 至 {r.settlement.end||'未发放'}<br/>未使用 {r.settlement.unused_days} / {r.settlement.total_days} 天<br/>终止 {r.settlement.termination_date||'未履约'}</span>:'历史整单退款'},{title:'状态',render:(_,r)=><Tag>{states[r.state]||r.state}</Tag>},{title:'原因与办理结果',render:(_,r)=><span>{r.reason}<br/>{r.result}{r.entitlement==='settled'?'；已结算，当前结算记录截止 '+(r.settlement_outcome?.after?.expires_at||'无固定日期'):r.entitlement==='needs_review'?'；服务期需运营方核验':''}</span>},...(platform?[{title:'操作',render:(_:any,r:any)=><Space>{r.state==='requested'&&<><Button size="small" onClick={()=>{form.resetFields();setRefund(r)}}>审核 / 原路退款</Button></>}{['processing','unknown'].includes(r.state)&&<Button loading={busy} size="small" onClick={async()=>{setBusy(true);try{await http.post('/platform/billing/refunds/'+r.id,{action:'query'});await load();message.info('已核对原退款号，请查看状态和说明')}finally{setBusy(false)}}}>核对原退款</Button>}</Space>}]:[])]}/>
  <Card size="small" title="订阅费用发票" style={{marginTop:12}}>
   {!platform&&<><Alert type={data.invoice_available?'info':'warning'} message={data.invoice_available?'抬头取自本企业信息，金额按原订单实付；正式结果验签后才显示已开具':'平台尚未启用或需重新核验乐企开票，请联系运营方'} description={!data.invoice_available?'开票权限办理或核验期间，在线申请暂不可用；不影响已生效订阅、支付订单查询和本企业账务功能。':undefined} style={{marginBottom:12}}/>
    <Space wrap style={{marginBottom:12}}>{orders.filter(o=>o.state==='paid'&&o.provider==='alipay'&&o.fulfillment!=='refunded'&&!data.invoices.some((r:any)=>r.order_no===o.order_no)&&!data.refunds.some((r:any)=>r.order_no===o.order_no&&r.state!=='rejected')).map(o=><Button disabled={!data.invoice_available} key={o.order_no} onClick={()=>{invoiceForm.resetFields();invoiceForm.setFieldsValue(data.invoice_buyer);setInvoice(o)}}>申请订阅发票：{o.plan_snapshot.name} ¥{(o.amount_fen/100).toFixed(2)} · 订单{o.order_no.slice(-8)}</Button>)}</Space></>}
   <Table<any> size="small" rowKey="id" dataSource={data.invoices} pagination={{pageSize:5}} scroll={{x:800}} columns={[{title:'原订单',dataIndex:'order_no'},{title:'金额',render:(_,r)=>'¥'+(r.amount_fen/100).toFixed(2)},{title:'状态',render:(_,r)=><Tag>{states[r.state]||r.state}</Tag>},{title:'发票号码 / 办理说明',render:(_,r)=><span>{r.invoice_no}<br/>{r.result}</span>},{title:'操作',render:(_,r)=><Space>{r.state==='issued'&&r.file_url&&<Button size="small" href={r.file_url} target="_blank" rel="noreferrer">查看 / 下载PDF</Button>}{r.state!=='requested'&&<Button size="small" loading={busy} onClick={async()=>{setBusy(true);try{await http.post(platform?'/platform/billing/invoices/'+r.id:'/billing/invoices/'+r.id+'/query',platform?{action:'query'}:{});await load()}finally{setBusy(false)}}}>查询原申请</Button>}{platform&&r.state==='requested'&&<Button size="small" onClick={()=>Modal.confirm({title:'确认实际申请开具订阅发票？',content:'请核对销售主体、购买方抬头、原交易金额与默认商品，提交后不能直接删除重建。',onOk:async()=>{await http.post('/platform/billing/invoices/'+r.id,{action:'submit',confirmed:true});await load()}})}>审核并提交开票</Button>}</Space>}]}/>
  </Card>
  <Modal title="申请本企业订阅费用发票" open={!!invoice} onCancel={()=>setInvoice(null)} footer={null}>
   <Alert type="info" showIcon message="平台运营企业通过支付宝乐企向本租户企业开票" description="抬头或税号有误请先修改企业信息。提交申请不代表发票已开具；已申请开票的原单退款须先核对撤销或红冲。"/>
   <p>原订单：{invoice?.order_no} · 金额 ¥{((invoice?.amount_fen||0)/100).toFixed(2)}</p>
   <Form form={invoiceForm} layout="vertical" onFinish={async values=>{setBusy(true);try{await http.post('/billing/orders/'+invoice.order_no+'/invoice',values);setInvoice(null);await load();message.success('申请已留存，请查看办理状态和核验结果')}finally{setBusy(false)}}}>
    <Form.Item name="name" label="本企业抬头" rules={[{required:true}]}><Input disabled/></Form.Item><Form.Item name="tax_no" label="本企业税号" rules={[{required:true}]}><Input disabled/></Form.Item>
    <Form.Item name="email" label="已验证的本企业通知邮箱" extra="在企业信息→通知邮件维护并验证，状态通知和发票入口发送至该地址。" rules={[{required:true,type:'email'}]}><Input disabled maxLength={254}/></Form.Item>
    <Form.Item name="confirmed" valuePropName="checked" rules={[{validator:(_,v)=>v?Promise.resolve():Promise.reject(new Error('请确认原交易与企业开票信息'))}]}><Checkbox>确认本企业订阅交易、抬头和税号，了解开票后退款须先核红冲</Checkbox></Form.Item>
    <Button type="primary" htmlType="submit" loading={busy}>确认并提交开票申请</Button>
   </Form>
  </Modal>
  <Modal title={platform?'审核支付宝原路退款':'申请未使用服务期退款'} open={!!refund} onCancel={()=>setRefund(null)} footer={null}>
   <Alert type="warning" showIcon message={platform?'确认退款会由平台商户实际退回原付款账户':'提交申请不会立即退款或改变服务期'} description="原订单已开票或申请中时须先核实撤销/红冲。按原订单实际服务期核算。仅当当前权益与原单一致时自动结算，后续订单或人工变更不会被覆盖。"/>
   <p>原订单：{refund?.order_no||refund?.order?.order_no} · 金额 ¥{((refund?.amount_fen||refund?.order?.amount_fen||0)/100).toFixed(2)}</p>
   {!platform&&<Space direction="vertical" style={{width:'100%'}}><DatePicker key={refund?.key} aria-label="退款终止日期" placeholder="默认今日起终止" onChange={async(_,value)=>{const day=String(value);setTermination(day);await quoteRefund(refund.order,day)}}/>
    {refundQuote&&<Alert type="info" message={'本次拟退 ¥'+(refundQuote.calculation.amount_fen/100).toFixed(2)} description={'原服务期 '+(refundQuote.calculation.start||'尚未履约')+' 至 '+(refundQuote.calculation.end||'未发放')+'；未使用 '+refundQuote.calculation.unused_days+' / '+refundQuote.calculation.total_days+' 天；已退/在途 ¥'+(refundQuote.calculation.previous_refunded_fen/100).toFixed(2)}/>}</Space>}
   {platform&&refund?.settlement&&<Descriptions size="small" column={1} items={[{key:'period',label:'原服务期',children:refund.settlement.start+' 至 '+refund.settlement.end},{key:'days',label:'未使用/总天数',children:refund.settlement.unused_days+' / '+refund.settlement.total_days},{key:'termination',label:'终止日期',children:refund.settlement.termination_date}]}/>}
   <Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{if(platform){await http.post('/platform/billing/refunds/'+refund.id,{action:'approve',reason:values.reason,confirm_full_refund:values.confirm===true})}else{await http.post('/billing/orders/'+refund.order.order_no+'/refund',{reason:values.reason,request_key:refund.key,termination_date:termination||null,quote_digest:refundQuote?.quote_digest})}await load();await onChanged?.();setRefund(null);message.success(platform?'办理已返回，请核对状态；结果待核不代表退款失败':'退款申请已保存')}finally{setBusy(false)}}}>
    <Form.Item name="reason" label={platform?'运营审核依据':'退款原因'} rules={[{required:true,min:platform?8:5}]}><Input.TextArea maxLength={300}/></Form.Item>
    {platform&&<Form.Item name="confirm" valuePropName="checked" rules={[{validator:(_,v)=>v?Promise.resolve():Promise.reject(new Error('请确认实际原路退款及服务期处理'))}]}><Checkbox>确认本次金额的原路退款及所示服务期结算</Checkbox></Form.Item>}
    <Space><Button htmlType="submit" type="primary" danger={platform} loading={busy} disabled={!platform&&(!refundQuote||refundQuote.calculation.amount_fen<=0)}>{platform?'确认审核并原路退款':'提交退款申请'}</Button>{platform&&<Button loading={busy} onClick={async()=>{const reason=form.getFieldValue('reason');if(!reason||reason.trim().length<8){message.warning('请填写至少8字驳回依据');return}setBusy(true);try{await http.post('/platform/billing/refunds/'+refund.id,{action:'reject',reason});setRefund(null);await load()}finally{setBusy(false)}}}>驳回申请</Button>}</Space>
   </Form>
  </Modal>
 </Card>
}
