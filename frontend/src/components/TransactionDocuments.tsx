import {useEffect,useState} from 'react'
import {Alert,Button,Card,Input,Popconfirm,Space,Table,Tag,message} from 'antd'
import {http} from '../api'
import {localTime} from '../time'
const names:Record<string,string>={queued:'已排队补件',awaiting:'官方文件待生成 / 稍后重试',ready:'官方原文件已留存',blocked:'需核验后续办',paused:'恢复后已暂停'}
export default function TransactionDocuments({transactionId}:{transactionId:string}){
 const [data,setData]=useState<any>({items:[]}),[busy,setBusy]=useState(false)
 const [outer,setOuter]=useState("")
 async function load(){setData((await http.get('/transaction-feed/'+transactionId+'/documents')).data)}
 useEffect(()=>{setOuter("");setData({items:[]});void load().catch(()=>{});const timer=setInterval(()=>void load().catch(()=>{}),5000);return()=>clearInterval(timer)},[transactionId])
 async function download(doc:any){const r=await http.get('/transaction-documents/'+doc.id+'/download',{responseType:'blob'});const url=URL.createObjectURL(r.data),a=document.createElement('a');a.href=url;a.download=doc.filename;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
 return <Card size="small" title="官方交易原文件与补件进度" extra={<Button loading={busy} onClick={()=>void load()}>刷新凭据</Button>}>
  <Alert type="info" showIcon message={data.explanation||'完整流水号、金额、方向和时间一致后才关联，不按金额猜配'} description="接口原始响应与官方账单原文件分别留存，不能把系统JSON摘要称为官方PDF。整日账单包含本企业该日其他流水，按本企业财务权限查看。当日账单通常次日生成，已有草稿不会因补件重复生成。"/>
  <Table<any> size="small" rowKey="id" dataSource={data.items} pagination={false} scroll={{x:650}} columns={[{title:'文件 / 期间',render:(_,d)=><span>{d.filename||(d.kind==='invoice'?'正式发票':'支付宝官方资金账单')}<br/>{d.period}</span>},{title:'状态',render:(_,d)=><Tag color={d.state==='ready'&&d.matches_transaction&&d.integrity_ok?'green':'orange'}>{names[d.state]||'待核验'}</Tag>},{title:'结果 / 下次查询',render:(_,d)=><span>{d.message}{d.state==='ready'&&!d.matches_transaction&&<strong>；未匹配本笔完整流水，未附入凭证</strong>}<br/>{d.next_attempt_at?localTime(d.next_attempt_at):''}</span>},{title:'操作',render:(_,d)=>d.state==='ready'&&d.integrity_ok?<Button onClick={()=>void download(d)}>下载官方原文件</Button>:null}]}/>
  <Space style={{marginTop:8}}>{data.can_retry&&<Button loading={busy} onClick={async()=>{setBusy(true);try{await http.post('/transaction-feed/'+transactionId+'/documents');await load();message.success('已安排原期间官方账单补件，不重复导入流水或生成凭证')}finally{setBusy(false)}}}>取得 / 续办官方凭据</Button>}</Space>
  {data.can_red&&<Space wrap style={{marginTop:8}}>
    <Input placeholder="红票商户开票申请号" value={outer} maxLength={100} onChange={e=>setOuter(e.target.value)}/>
    <Popconfirm title="已人工核对本笔退款与红票申请的对应关系？" description="仅查询已有红票，不发起退款或开票。核验通过后仍须复核凭证。" onConfirm={async()=>{
      setBusy(true)
      try{await http.post('/transaction-feed/'+transactionId+'/red-invoice',{outer_apply_id:outer.trim()});setOuter('');await load();message.success('已安排卖方授权查询红票')}finally{setBusy(false)}
    }}><Button loading={busy} disabled={!/^[A-Za-z0-9_-]{1,100}$/.test(outer.trim())}>核验并补附红票</Button></Popconfirm>
  </Space>}
 </Card>
}

export function TransactionOrderChain({rows,onOpen}:{rows:any[];onOpen:(id:number)=>void}){
 return rows?.length>1?<Card size="small" title="同订单收款、费用与退款"><Table<any> rowKey="id" size="small" pagination={false} dataSource={rows} columns={[{title:'时间',dataIndex:'occurred_at'},{title:'业务',dataIndex:'kind'},{title:'实际资金',render:(_,r)=>(r.direction==='in'?'收款 ':'付款 ')+(r.amount_fen/100).toFixed(2)},{title:'凭证',render:(_,r)=>r.voucher_id?<Button onClick={()=>onOpen(r.voucher_id)}>查看关联凭证</Button>:'尚未生成'}]}/></Card>:null
}
