import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Descriptions,Input,Space,Table,Tag,message} from 'antd'
import {useNavigate} from 'react-router-dom'
import {http} from '../api'

export default function SubscriptionRevenue({transactionId}:{transactionId:string}){
 const [data,setData]=useState<any>(null),[busy,setBusy]=useState(false)
 const [taxBasis,setTaxBasis]=useState(''),[taxConfirmed,setTaxConfirmed]=useState(false)
 const navigate=useNavigate()
 async function load(){setData((await http.get('/transaction-feed/'+transactionId+'/subscription')).data)}
 useEffect(()=>{void load()},[transactionId])
 async function generate(){setBusy(true);try{const {data:r}=await http.post('/transaction-feed/'+transactionId+'/subscription');message.info('新增分月草稿 '+r.created+(r.waiting?'；'+r.waiting:'')+(r.issues.length?'；'+r.issues.join('；'):''));await load()}finally{setBusy(false)}}
 async function review(id:number){setBusy(true);try{const {data:r}=await http.post('/transaction-feed/subscription-vouchers/'+id+'/review');message.success(r.message);await load()}finally{setBusy(false)}}
 return <Card title="SaaS服务期分月确认收入">
  <Space direction="vertical" style={{width:'100%'}}>
   <Alert type="info" showIcon message="到账先记预收/合同负债；服务期内按月确认收入" description="系统按已生效服务期和已核不含税净额，按实际服务天数直线分摊并按自然月汇总；累计分币取整，最后分完。原收款资金和已核增值税不在月度分录中重复计入。先展示完整计划；原收款已过账且服务月已结束时才自动生成当期草稿，人工复核后按凭证流程过账。"/>
   {data&&!data.ready&&<Alert type="warning" showIcon message="分月计划待补证" description={data.issues.join('；')}/>}
   {data?.tax_confirmation_allowed&&!data.has_tax_fact&&<Space direction="vertical" style={{width:'100%'}}>
    <Alert type="warning" message="未开票也应按已履约进度确认收入，不能一直等待发票" description={`原凭证当前预收净额 ${(data.recorded_net_fen/100).toFixed(2)} 元、税额 ${(data.recorded_tax_fen/100).toFixed(2)} 元。先按真实税务口径在原凭证核对/调整净额及税额；零税额须有舍入、免税或不征税等明确依据，不能因未开票直接置零。正式发票到达后优先按正式票面核验。`}/>
    <Input.TextArea value={taxBasis} maxLength={1000} placeholder="仅在缺正式发票时填写财务核定的未开票口径及具体依据（不少于10字）" onChange={e=>setTaxBasis(e.target.value)}/>
    <Checkbox checked={taxConfirmed} onChange={e=>setTaxConfirmed(e.target.checked)}>已核原预收净额、税额及适用税务依据；本确认不代表发票开具、免税认定或税务申报</Checkbox>
    <Button loading={busy} disabled={!taxConfirmed||taxBasis.trim().length<10} onClick={async()=>{setBusy(true);try{const {data:r}=await http.post('/transaction-feed/'+transactionId+'/subscription/tax',{basis:taxBasis,confirmed:taxConfirmed});message.success(r.message);await load()}finally{setBusy(false)}}}>确认未开票核定依据</Button>
   </Space>}
   {data?.ready&&<>
    <Descriptions size="small" column={1}>
     <Descriptions.Item label="服务期 / 净额">{data.source.service_start} 至 {data.source.service_end} · {(data.source.net_fen/100).toFixed(2)} 元</Descriptions.Item>
     <Descriptions.Item label="原单 / 发票">{data.source.platform_order} · {data.source.invoice_no||'无编号'}</Descriptions.Item>
     <Descriptions.Item label="月度分录">借：{data.liability_name}；贷：{data.income_name}（仅本期净额）</Descriptions.Item>
     <Descriptions.Item label="规则与依据">{data.rule_name} · {data.basis}</Descriptions.Item>
    </Descriptions>
    <Space wrap><Button loading={busy} disabled={data.source_status!=='posted'||!data.lines.some((r:any)=>r.due&&!r.voucher_id&&!r.cancelled&&r.amount_fen>0)} onClick={()=>void generate()}>补齐已到期月度草稿（不重复生成）</Button><Button onClick={()=>navigate(data.rule_href)}>查看统一规则原文依据</Button></Space>
    <Table<any> size="small" rowKey="month" dataSource={data.lines} pagination={{pageSize:6}} scroll={{x:700}} columns={[
     {title:'服务月 / 天数',render:(_,r)=>`${r.month} / ${r.days}天`},
     {title:'当月 / 剩余净额',render:(_,r)=>`${(r.amount_fen/100).toFixed(2)} / ${(r.remaining_fen/100).toFixed(2)}`},
     {title:'日期与状态',render:(_,r)=><>{r.posting_date}<br/>{r.cancelled?<Tag>本人已取消</Tag>:!r.due?<Tag>待月末</Tag>:data.source_status!=='posted'?<Tag color="orange">原收款待过账</Tag>:r.reviewed?<Tag color="green">已复核</Tag>:<Tag color="orange">待当期复核</Tag>}</>},
     {title:'操作',render:(_,r)=>r.voucher_id?<Space><Button size="small" onClick={()=>navigate('/vouchers/'+r.voucher_id)}>打开分月草稿</Button>{!r.reviewed&&<Button size="small" loading={busy} disabled={!r.due||data.source_status!=='posted'} onClick={()=>void review(r.voucher_id)}>复核本月</Button>}</Space>:r.cancelled?'已取消，不自动重建':r.amount_fen===0?'本月分币取整为零，无空凭证':!r.due?'服务月末再生成':'待生成'}
    ]}/>
   </>}
  </Space>
 </Card>
}
