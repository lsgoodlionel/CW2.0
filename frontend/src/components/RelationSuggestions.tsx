import { useEffect, useState } from 'react'
import { Alert, Button, Card, List, Space, Tag, Typography } from 'antd'
import { http } from '../api'
type ChecklistItem={label:string;present:boolean;hint:string}
type Candidate={document_ids:number[];reasons:string[];strength:string;missing:string[];checklist?:ChecklistItem[]}
type Group={group_id:string;document_ids:number[];reason:string;voucher_ids:number[]}
export default function RelationSuggestions({ids,revision,disabled,choose}:{ids:number[];revision:number;disabled:boolean;choose:(ids:number[],reason:string)=>Promise<void>}) {
  const [candidates,setCandidates]=useState<Candidate[]>([])
  const [groups,setGroups]=useState<Group[]>([])
  const [error,setError]=useState('')
  const [reload,setReload]=useState(0)
  const key=ids.join(',')
  useEffect(()=>{
    const controller=new AbortController()
    setError('')
    Promise.all([
      key ? http.post<Candidate[]>('/intake/relation-candidates',{document_ids:ids},{signal:controller.signal}) : Promise.resolve({data:[]}),
      http.get<Group[]>('/intake/manual-groups',{signal:controller.signal}),
    ]).then(([a,b])=>{setCandidates(a.data);setGroups(b.data.filter(g=>!g.voucher_ids.length))}).catch(e=>{
      if(!controller.signal.aborted)setError(e.response?.data?.detail || '关联建议读取失败，请重试')
    })
    return ()=>controller.abort()
  },[key,revision,reload])
  async function select(ids:number[],reason:string){
    try{await choose(ids,reason)}catch{setError('关联原件读取失败，请重新读取后核对')}
  }
  async function cancel(id:string){
    try{await http.delete('/intake/manual-groups/'+id);setReload(v=>v+1)}
    catch(e:any){setError(e.response?.data?.detail || '取消失败，请核对已有归属')}
  }
  if(!error && !candidates.length && !groups.length)return null
  return <Card title="多附件关联与待补证业务" size="small">
    {error && <Alert type="warning" message={error} action={<Button onClick={()=>setReload(v=>v+1)}>重试</Button>}/>}
    <Typography.Paragraph type="secondary">同一组只计算真实业务金额，发票、订单、回单及审批材料不重复相加。建议按编号及其他依据排序。材料清单只列收集进度，归属和制证条件另行核对。</Typography.Paragraph>
    <List size="small" dataSource={groups} renderItem={g=><List.Item><Space wrap>
      <Tag>已保存关联，待补证</Tag><span>{g.document_ids.map(i=>'#'+i).join('、')} · {g.reason}</span>
      <Button disabled={disabled} onClick={()=>void select(g.document_ids,g.reason)}>继续核对</Button>
      <Button disabled={disabled} onClick={()=>void cancel(g.group_id)}>取消关联</Button>
    </Space></List.Item>}/>
    <List size="small" pagination={{pageSize:6,hideOnSinglePage:true}} dataSource={candidates} renderItem={c=><List.Item><Space direction="vertical">
      <Space wrap><Tag color={c.strength==='strong'?'blue':'orange'}>{c.strength==='strong'?'关联证据明确':'待人工确认的线索'}</Tag>
        <span>{c.document_ids.map(i=>'#'+i).join('、')}</span>
        <Button disabled={disabled} onClick={()=>void select(c.document_ids,'已核对关联依据：'+c.reasons.join('；'))}>核对并关联</Button>
      </Space>
      <span>{c.reasons.join('；')}</span>
      {!!c.checklist?.length && <details>
        <summary>材料清单（{c.checklist.filter(item=>item.present).length}/{c.checklist.length} 已见）</summary>
        <ul>{c.checklist.map(item=><li key={item.label}>
          <Tag color={item.present?'blue':'orange'}>{item.present?'已见原件':'待补或核对'}</Tag>
          <span>{item.label}</span><Typography.Text type="secondary">　{item.hint}</Typography.Text>
        </li>)}</ul>
      </details>}
      {!!c.missing.length && <Typography.Text type="warning">{c.missing.join('；')}</Typography.Text>}
    </Space></List.Item>}/>
  </Card>
}
