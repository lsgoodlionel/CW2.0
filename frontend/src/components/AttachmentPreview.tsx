import {useEffect, useState} from 'react'
import {Modal, Empty, Button, Alert, List, Space, Spin, Table, Typography} from 'antd'
import {DownloadOutlined} from '@ant-design/icons'
import {Attachment, fileUrl, http} from '../api'

interface Props { attachment: Attachment | null; open: boolean; onClose: () => void }
interface Entry {index:number; name:string; size:number; previewable:boolean; reason:string}
interface Preview {kind:'archive'|'json'|'text'|'table'|'binary'; name:string; entries?:Entry[]; text?:string; rows?:string[][]; truncated?:boolean; notice?:string; encoding?:string; mime?:string}
const size=(n:number)=>n<1024?`${n} B`:`${(n/1024).toFixed(1)} KB`

function BinaryMember({id,index,mime,name}:{id:number;index:number;mime:string;name:string}){
 const [src,setSrc]=useState(''),[error,setError]=useState('')
 useEffect(()=>{
  const controller=new AbortController();let url=''
  http.get(`/attachments/${id}/preview-entry`,{params:{entry_index:index},responseType:'blob',signal:controller.signal})
   .then(r=>{if(!controller.signal.aborted){url=URL.createObjectURL(r.data);setSrc(url)}})
   .catch(()=>{if(!controller.signal.aborted)setError('包内文件无法预览，请返回清单或下载原包')})
  return()=>{controller.abort();if(url)URL.revokeObjectURL(url)}
 },[id,index])
 if(error)return <Alert type="warning" message={error}/>
 if(!src)return <Spin/>
 return mime==='application/pdf'?<iframe sandbox="" src={src} title={name} style={{width:'100%',height:'65vh',border:0}}/>:
  <img src={src} alt={name} style={{maxWidth:'100%',maxHeight:'65vh'}}/>
}

function StructuredPreview({attachment}:{attachment:Attachment}){
 const [index,setIndex]=useState<number>(),[data,setData]=useState<Preview>(),[busy,setBusy]=useState(false),[error,setError]=useState('')
 useEffect(()=>{
  const controller=new AbortController();setBusy(true);setError('');setData(undefined)
  http.get<Preview>(`/attachments/${attachment.id}/preview-data`,{params:index===undefined?{}:{entry_index:index},signal:controller.signal})
   .then(r=>{if(!controller.signal.aborted)setData(r.data)})
   .catch(e=>{if(!controller.signal.aborted)setError(typeof e.response?.data?.detail==='string'?e.response.data.detail:'附件无法预览，请下载原文件查看')})
   .finally(()=>{if(!controller.signal.aborted)setBusy(false)})
  return()=>controller.abort()
 },[attachment.id,index])
 return <div>
  {index!==undefined&&<Button style={{marginBottom:12}} onClick={()=>setIndex(undefined)}>返回ZIP文件清单</Button>}
  {busy?<Spin/>:error?<Alert type="warning" message={error}/>:data&&<>
   {index!==undefined&&<Typography.Paragraph strong>{data.name}</Typography.Paragraph>}
   {data.notice&&<Alert type="info" message={data.notice} style={{marginBottom:12}}/>}
   {data.kind==='archive'&&<List dataSource={data.entries} pagination={{pageSize:20,showSizeChanger:false}} renderItem={e=><List.Item actions={[<Button key="open" disabled={!e.previewable} onClick={()=>setIndex(e.index)}>预览</Button>]}><List.Item.Meta title={e.name} description={<Space wrap><span>{size(e.size)}</span>{e.reason&&<span>{e.reason}</span>}</Space>}/></List.Item>}/>}
   {(data.kind==='text'||data.kind==='json')&&<><Typography.Text type="secondary">{data.kind==='json'?'JSON资金依据':'文本内容'} · {data.encoding}</Typography.Text><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere',maxHeight:'65vh',overflow:'auto',background:'#f6f8fa',padding:12}}>{data.text}</pre></>}
   {data.kind==='table'&&<>{data.truncated&&<Alert type="warning" message="仅展示前1000行，完整内容请下载原包"/>}<Typography.Text type="secondary">CSV账单 · {data.encoding} · {data.rows?.length||0}行（含原始标题/说明行，不执行单元格公式）</Typography.Text><Table size="small" rowKey={(_,i)=>String(i)} dataSource={data.rows} pagination={{pageSize:50,showSizeChanger:false}} scroll={{x:'max-content',y:'55vh'}} columns={Array.from({length:Math.max(0,...(data.rows||[]).map(r=>r.length))},(_,i)=>({title:`第${i+1}列`,key:i,render:(_,row:string[])=>row[i]||'',width:180}))}/></>}
   {data.kind==='binary'&&index!==undefined&&<BinaryMember key={index} id={attachment.id} index={index} mime={data.mime||''} name={data.name}/>}
  </>}
 </div>
}

export default function AttachmentPreview({attachment,open,onClose}:Props){
 if(!attachment)return null
 const mime=attachment.mime_type||'',name=attachment.original_name||''
 const structured=/\.(json|zip|csv|txt|xml|log)$/i.test(name)||['application/json','application/zip','application/x-zip-compressed'].includes(mime)
 const src=fileUrl(attachment.id,'preview'),downloadUrl=fileUrl(attachment.id,'download')
 return <Modal open={open} title={name} onCancel={onClose} width={1000} footer={[
  <Button key="download" icon={<DownloadOutlined/>} href={downloadUrl} target="_blank" rel="noreferrer">下载原文件</Button>,
  <Button key="close" type="primary" onClick={onClose}>关闭</Button>]}>
  {open&&(structured?<StructuredPreview key={attachment.id} attachment={attachment}/>:
   mime.startsWith('image/')?<img src={src} alt={name} style={{maxWidth:'100%',maxHeight:'70vh',display:'block',margin:'0 auto'}}/>:
   mime==='application/pdf'?<iframe src={src} title={name} style={{width:'100%',height:'70vh',border:0}}/>:
   mime.startsWith('text/')?<StructuredPreview key={attachment.id} attachment={attachment}/>:
   <Empty description="该格式暂不支持在线预览，请下载原文件查看"/>)}
 </Modal>
}
