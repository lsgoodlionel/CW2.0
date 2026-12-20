import {useEffect,useState} from 'react'
import {Alert,Button,Checkbox,Modal,Space,Typography} from 'antd'
import {http} from '../api'
export default function AgreementConsent({kinds=['service','privacy'],value,onChange}:{kinds?:string[];value:Record<string,string>;onChange:(v:Record<string,string>)=>void}){
 const [docs,setDocs]=useState<any[]>([]),[view,setView]=useState<any>(null),[loaded,setLoaded]=useState(false)
 async function load(){setLoaded(false);const {data}=await http.get('/public/agreements');setDocs(data);setLoaded(true);onChange({})}
 useEffect(()=>{void load()},[])
 const required=docs.filter(d=>kinds.includes(d.kind))
 return <Space direction="vertical" style={{width:'100%'}}>
  {(!loaded||required.length!==kinds.length||required.some(d=>!d.current))&&<Alert type="warning" message={loaded?'运营方尚未发布完整协议，暂不能继续此操作':'正在读取协议版本'}/>}
  {required.map(d=><Checkbox key={d.kind} disabled={!d.current} checked={!!d.current&&value[d.kind]===d.current.digest} onChange={e=>{const next={...value};if(e.target.checked)next[d.kind]=d.current.digest;else delete next[d.kind];onChange(next)}}>我已阅读并同意<Button type="link" style={{padding:'0 4px'}} onClick={e=>{e.preventDefault();e.stopPropagation();setView(d.current??{title:d.title,unpublished:true})}}>{d.title}</Button>{d.current&&<Typography.Text type="secondary">（{d.current.created_at.slice(0,10)}版）</Typography.Text>}</Checkbox>)}
  <Button size="small" onClick={()=>void load()}>刷新协议（重新确认）</Button>
  <Modal title={view?.title} open={!!view} onCancel={()=>setView(null)} footer={<Button onClick={()=>setView(null)}>关闭，返回后自主勾选</Button>} width={760}>
   {view?.unpublished?<Alert type="warning" showIcon message="该协议尚未发布" description="运营方尚未发布此协议的有效版本，当前不能阅读或确认同意。请联系平台管理员在“平台管理 → 平台协议”核对并发布；发布后点击“刷新协议（重新确认）”。"/>:<>
   <Typography.Paragraph>运营方：{view?.operator?.company_name} · 联系邮箱：{view?.operator?.contact_email}</Typography.Paragraph>
   <Typography.Paragraph style={{whiteSpace:'pre-wrap',maxHeight:'55vh',overflow:'auto'}}>{view?.content}</Typography.Paragraph>
   <Typography.Text type="secondary" copyable>{view?.digest}</Typography.Text>
   </>}
  </Modal>
 </Space>
}
