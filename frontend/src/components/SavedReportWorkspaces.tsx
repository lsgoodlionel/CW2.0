import {useEffect,useState,type ReactNode} from 'react'
import {Alert,Button,Card,Checkbox,Collapse,Input,List,Select,Space,Table,Tag,Upload,message} from 'antd'
import {http} from '../api'
import SectorEvidenceEditor from './SectorEvidenceEditor'

const kinds=[{value:'statutory_notes',label:'法定附注模板'},{value:'sector_statements',label:'金融保险两期四表'},{value:'complex_consolidation',label:'复杂合并事项工作流'},{value:'complex_statements',label:'复杂合并两期四表'}]
const routes:Record<string,string>={statutory_notes:'/reports/statutory-notes',sector_statements:'/reports/sector/statements',complex_consolidation:'/reports/consolidation/complex',complex_statements:'/reports/consolidation/complex/statements'}
const label:Record<string,string>={draft:'草稿',submitted:'待主管复核',accepted:'主管已复核',rejected:'已退回'}
const popup=(menu:ReactNode)=><div onMouseDown={event=>event.stopPropagation()}>{menu}</div>
function errorText(error:any){const detail=error.response?.data?.detail;return typeof detail==='string'?detail:detail?'资料格式或字段不符合要求，请检查下载的模板及必填项':error.message||'操作未完成'}
function subtract(a:string,b:string){
 const fixed=(value:string)=>{const negative=value.startsWith('-');const [whole,fraction='']=value.replace(/^[-+]/,'').split('.');const result=BigInt(whole||'0')*1000000n+BigInt((fraction+'000000').slice(0,6));return negative?-result:result}
 const result=fixed(a)-fixed(b),absolute=result<0?-result:result
 return (result<0?'-':'')+String(absolute/1000000n)+'.'+String(absolute%1000000n).padStart(6,'0')
}
async function download(path:string,name:string,params:any,body?:any){
 const response=body?await http.post(path,body,{responseType:'blob'}):await http.get(path,{params,responseType:'blob'})
 const url=URL.createObjectURL(response.data);const link=document.createElement('a');link.href=url;link.download=name;link.click();URL.revokeObjectURL(url)
}

export default function SavedReportWorkspaces({year,listingStatus,onUseNotes,defaults}:{year:number;listingStatus:string;onUseNotes?:(id:number)=>void;defaults?:any}){
 const [kind,setKind]=useState('statutory_notes');const [rows,setRows]=useState<any[]>([]);const [active,setActive]=useState<any>()
 const [title,setTitle]=useState('');const [payload,setPayload]=useState<any>();const [basis,setBasis]=useState('');const [decision,setDecision]=useState('submit');const [busy,setBusy]=useState(false)
 const [showScope,setShowScope]=useState(false);const [extraColumns,setExtraColumns]=useState(false)
 async function list(){try{setRows((await http.get('/reports/workspaces',{params:{year}})).data)}catch(e){message.error(errorText(e))}}
 function show(data:any){setActive(data);setTitle(data.title);setPayload(data.payload);setBasis('');setKind(data.kind)}
 useEffect(()=>{setActive(undefined);setPayload(undefined);setTitle('');void list()},[year])
 async function open(id:number){setBusy(true);try{show((await http.get('/reports/workspaces/'+id)).data)}catch(e){message.error(errorText(e))}finally{setBusy(false)}}
 async function create(raw:any,synthetic=false){
  setBusy(true)
  try{const data=(await http.post('/reports/workspaces',{title:`${year}年${kinds.find(k=>k.value===kind)?.label}${synthetic?'（合成演示）':''}`,kind,year,payload:raw,synthetic})).data;show(data);await list();message.success('底稿已保存，可随时重新打开')}
  catch(e){message.error(errorText(e))}finally{setBusy(false)}
 }
 async function prepare(){
  if(kind.startsWith('complex_')){message.info('多主体控制及投资资料无法从本账套推断，请导入已核实资料；可先下载示例学习');return}
  if(kind==='statutory_notes'){await create({year,listing_status:listingStatus,consolidated:false,evidence:[],scope_complete:false});return}
  try{const template=(await http.get(routes[kind]+'/template',{params:{year}})).data;await create(template.example,false)}catch(e){message.error(errorText(e))}
 }
 async function save(){setBusy(true);try{show((await http.put('/reports/workspaces/'+active.id,{title,kind:active.kind,year:active.year,payload,synthetic:active.synthetic,expected_revision:active.revision})).data);await list();message.success('修订已保存，旧签收不再适用于新修订')}catch(e){message.error(errorText(e))}finally{setBusy(false)}}
 async function decide(){
  if(!basis.trim()){message.warning('请填写核验依据');return}setBusy(true)
  try{show((await http.post(`/reports/workspaces/${active.id}/decisions`,{decision,basis,expected_revision:active.revision,fingerprint:active.fingerprint})).data);await list();message.success('底稿处理记录已保存')}
  catch(e){message.error(errorText(e))}finally{setBusy(false)}
 }
 function evidence(note:any,patch:any){setPayload((previous:any)=>{
  const old=(previous.evidence||[]).find((e:any)=>e.rule_id===note.id)||{rule_id:note.id,source_ref:'',narrative:'',rows:[],complete:false}
  return {...previous,evidence:[...(previous.evidence||[]).filter((e:any)=>e.rule_id!==note.id),{...old,...patch}]}
 })}
 const result=active?.result
 const pending=result?[...(result.pending||[]),...(result.errors||[]),...(result.blockers||[])]:[]
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert showIcon type="info" message="按企业属性匹配模板，保存后持续核验" description="账内金额和来源自动取数，缺失明细集中补充。保存草稿不代表确认事实；规则、账务或企业责任人变化后须重新计算。合成演示底稿禁止提交实际签收。"/>
  {kind==='statutory_notes'&&defaults&&<Card size="small" title={`本企业自动匹配：${defaults.notes.filter((note:any)=>note.required).length}项披露事项`}>
    <List size="small" pagination={{pageSize:5}} dataSource={defaults.notes.filter((note:any)=>note.required)} renderItem={(note:any)=><List.Item><List.Item.Meta title={note.title} description={note.missing.length?note.missing.join('；'):'已带入现有依据，仍须核实完整业务范围'}/></List.Item>}/>
  </Card>}
  <Space wrap>
   <Select aria-label="财务底稿类型" popupRender={popup} value={kind} onChange={value=>{setKind(value);setActive(undefined);setPayload(undefined)}} options={kinds} style={{width:220}}/>
   <Button loading={busy} onClick={prepare}>按企业信息新建底稿</Button>
   <Button onClick={()=>download(kind==='statutory_notes'?routes[kind]+'/catalog':routes[kind]+'/template','财务资料说明.json',{year}).catch(e=>message.error(errorText(e)))}>下载资料说明与示例</Button>
   <Upload accept=".json" showUploadList={false} beforeUpload={async(file)=>{try{if(file.size>2*1024*1024)throw new Error('单份底稿资料不能超过2MB');const parsed=JSON.parse(await file.text());if(parsed.synthetic===true)message.warning('将保存为合成演示底稿，不能提交实际签收');await create(parsed.example||parsed,parsed.synthetic===true)}catch(e){message.error(errorText(e))}return false}}><Button>导入资料并保存底稿</Button></Upload>
  </Space>
  <Table rowKey="id" size="small" dataSource={rows} pagination={{pageSize:6}} columns={[
   {title:'底稿',dataIndex:'title'},{title:'类型',dataIndex:'kind_label'},{title:'修订',dataIndex:'revision'},
   {title:'历史状态',render:(_:any,row:any)=>label[row.status]||row.status},{title:'操作',render:(_:any,row:any)=><Button onClick={()=>open(row.id)}>打开并核验来源</Button>},
  ]}/>
  {active&&<>
   <Card title={<>{active.kind_label} · 修订{active.revision} <Tag color={active.stale?'orange':active.ready?'green':'default'}>{active.status_label}</Tag></>}>
    {active.synthetic&&<Alert type="warning" message="合成演示，仅供学习；禁止提交实际财务签收"/>}
    {active.stale&&<Alert type="warning" message="规则、来源或恢复状态已变化" description="原历史签收保留，但当前底稿须选择重新计算、补齐差异后再提交。"/>}
    {active.error&&<Alert type="error" message="当前资料不能计算" description="请补充或调整资料后保存修订；旧历史记录仍保留。"/>}
    <Input aria-label="工作底稿名称" value={title} onChange={event=>setTitle(event.target.value)}/>
    <Space wrap style={{marginTop:8}}><Button type="primary" loading={busy} onClick={save}>保存修订并重新核验</Button>
     {active.kind==='statutory_notes'&&!active.synthetic&&<Button disabled={active.stale} onClick={()=>onUseNotes?.(active.id)}>将已保存附注纳入核验包</Button>}
     <Button onClick={()=>download(`/reports/workspaces/${active.id}/export`,`${title}.xlsx`,{}).catch(e=>message.error(errorText(e)))}>下载底稿与修订签收依据</Button>
    </Space>
    <details><summary>查看归档修订（{active.revisions?.length||0}项，保留当时输入与计算结果）</summary>
     <Table rowKey="revision" size="small" dataSource={active.revisions||[]} pagination={{pageSize:5}} columns={[{title:'修订',dataIndex:'revision'},{title:'归档人员',dataIndex:'captured_by'},{title:'规则版本',dataIndex:'engine_version'},
      {title:'操作',render:(_:any,row:any)=><Button onClick={()=>download(`/reports/workspaces/${active.id}/export`,`${title}-修订${row.revision}.xlsx`,{revision:row.revision}).catch(e=>message.error(errorText(e)))}>下载当时归档结果</Button>}]}/>
    </details>
   </Card>
   {!!pending.length&&<Card size="small" title="集中例外与缺失依据"><List size="small" pagination={{pageSize:8}} dataSource={pending} renderItem={(item:any)=><List.Item>{typeof item==='string'?item:`${item.title||item.rule_id||''}：${item.reason||item.message||''}`}</List.Item>}/></Card>}
   {active.kind==='sector_statements'&&payload&&<SectorEvidenceEditor value={payload} onChange={setPayload} year={year}/>}
   {active.kind==='statutory_notes'&&result?.notes&&<>
    <Checkbox checked={payload?.scope_complete===true} onChange={event=>setPayload({...payload,scope_complete:event.target.checked})}>已核实本期业务范围，包含表外、期后和零余额仍须披露的事项</Checkbox>
    <Space><Checkbox checked={showScope} onChange={event=>setShowScope(event.target.checked)}>查看未触发但可能涉及的事项</Checkbox><Checkbox checked={extraColumns} onChange={event=>setExtraColumns(event.target.checked)}>显示关联方、风险及期限等补充列</Checkbox></Space>
    <Collapse items={result.notes.filter((note:any)=>showScope||note.required).map((note:any)=>{
     const entry=(payload?.evidence||[]).find((item:any)=>item.rule_id===note.id)||{source_ref:'',narrative:'',rows:[],complete:false}
     return {key:note.id,label:<>{note.title} <Tag>{note.status==='prepared'?'已具备依据':note.required?'待核对':'待核实范围'}</Tag></>,children:<Space direction="vertical" style={{width:'100%'}}>
      <p>{note.trigger_reason} <a href={note.source.url} target="_blank" rel="noreferrer">{note.source.title}</a></p>
      {note.missing?.map((text:string)=><Alert key={text} type="warning" message={text}/>)}
      <Input aria-label={note.title+'来源'} placeholder="真实合同、台账或批准记录的来源编号" value={entry.source_ref} onChange={event=>evidence(note,{source_ref:event.target.value})}/>
      <Input.TextArea aria-label={note.title+'业务说明'} rows={3} value={entry.narrative} placeholder="说明实际业务、政策或判断；不直接采用合成示例" onChange={event=>evidence(note,{narrative:event.target.value})}/>
      <Table rowKey={(_:any,index?:number)=>String(index)} size="small" scroll={{x:extraColumns?1600:900}} pagination={false} dataSource={entry.rows} columns={['item','opening','changes','closing','amount','source_ref',...(extraColumns?['period','party','risk','tenor','rate']:[])].map(key=>({title:({item:'项目',opening:'期初借方净额',changes:'本期净变动',closing:'期末借方净额',amount:'金额',source_ref:'明细来源',period:'期间',party:'关联方',risk:'风险',tenor:'期限',rate:'比率'} as any)[key],render:(_:any,row:any,index:number)=><Input aria-label={note.title+key+index} value={row[key]??''} onChange={event=>{const updated=[...entry.rows];updated[index]={...row,[key]:event.target.value};if(!event.target.value)delete updated[index][key];evidence(note,{rows:updated})}}/>}))}/>
      <Space wrap><Button onClick={()=>evidence(note,{rows:[...entry.rows,{item:''}]})}>增加实际明细</Button>
       {!!note.subledger_rows?.length&&<Button onClick={()=>{if(entry.rows.length){message.warning('已有明细已保留，请另行核对或删除后预填');return}evidence(note,{source_ref:entry.source_ref||'本账套已过账科目与明细自动汇总，待核实范围',rows:note.subledger_rows.map((row:any)=>({item:(row.name+' '+(row.sub_account||'')).trim().slice(0,150),opening:row.opening,changes:subtract(row.debit,row.credit),closing:row.closing,source_ref:('账内凭证：'+row.sources.map((source:any)=>source.voucher_no).join('、')).slice(0,480)})),complete:false})}}>从账内明细预填调节表</Button>}
       <Checkbox checked={entry.complete} onChange={event=>evidence(note,{complete:event.target.checked})}>已核实本项资料完整</Checkbox></Space>
      {!!note.subledger_rows?.length&&<details><summary>查看自动带入的账内明细与凭证来源（{note.subledger_rows.length}项）</summary><Table rowKey={(_:any,index?:number)=>String(index)} size="small" dataSource={note.subledger_rows} pagination={{pageSize:6}} columns={[{title:'科目',dataIndex:'name'},{title:'明细',dataIndex:'sub_account'},{title:'期末借方净额',dataIndex:'closing'},{title:'凭证',render:(_:any,row:any)=>row.sources?.map((source:any)=><a key={source.entry_id} href={'/vouchers/'+source.voucher_id} target="_blank" rel="noreferrer">{source.voucher_no} </a>)}]}/></details>}
     </Space>}
    })}/>
   </>}
   {result?.sheets&&<Collapse items={result.sheets.map((sheet:any)=>({key:sheet.title,label:sheet.title,children:<Table rowKey="item" size="small" dataSource={sheet.rows} pagination={{pageSize:12}} scroll={{x:1000}} columns={sheet.columns?[{title:'项目',dataIndex:'item'},...sheet.columns.map((column:string)=>({title:column,render:(_:any,row:any)=>row.cells?.[column]??'待核对'}))]:[{title:'项目',dataIndex:'item'},{title:'本期',render:(_:any,row:any)=>row.current??'待核对'},{title:'比较期',render:(_:any,row:any)=>row.previous??'待核对'},{title:'计算式',dataIndex:'formula'}]}/>}))}/>}
   {result?.multi_layer&&<Card size="small" title="多层合并与少数权益"><p>集团归母权益：{result.multi_layer.parent_equity??'待核对'}；少数权益：{result.multi_layer.minority_equity??'待核对'}</p><Table rowKey={(_:any,index?:number)=>String(index)} size="small" dataSource={result.multi_layer.rows||[]} pagination={{pageSize:12}} columns={[{title:'科目',dataIndex:'account_name'},{title:'合并借方净额',dataIndex:'closing'}]}/></Card>}
   {active.kind!=='statutory_notes'&&<Alert type="info" message="复杂明细可下载填写说明后按结构导入新底稿" description="当前已保存资料不会丢失；可下载当前输入调整后另存。金融组合、现金、权益或收购估值等未给证据不能由账内余额猜测。" action={<Button onClick={()=>{const blob=new Blob([JSON.stringify(active.payload,null,2)],{type:'application/json'});const url=URL.createObjectURL(blob);const link=document.createElement('a');link.href=url;link.download='当前底稿输入.json';link.click();URL.revokeObjectURL(url)}}>下载当前输入</Button>}/>}
   <Card size="small" title="提交与会计主管复核">
    <Space><Select aria-label="工作底稿处理动作" popupRender={popup} value={decision} onChange={setDecision} options={[{value:'submit',label:'提交主管'},{value:'accept',label:'主管通过'},{value:'reject',label:'主管退回'},{value:'refresh',label:'重新计算并使旧复核失效'}]}/><Button loading={busy} onClick={decide}>执行底稿处理</Button></Space>
    <Input.TextArea aria-label="底稿处理依据" rows={3} value={basis} onChange={event=>setBasis(event.target.value)} placeholder="填写实际核验资料、结论及依据；主管须使用本人绑定账号"/>
    <Table rowKey={(_:any,index?:number)=>String(index)} size="small" dataSource={active.events} pagination={{pageSize:5}} columns={[{title:'处理',render:(_:any,row:any)=>({submit:'提交',accept:'主管通过',reject:'主管退回',refresh:'重新计算'} as any)[row.decision]},{title:'人员',dataIndex:'name'},{title:'修订',dataIndex:'revision'},{title:'依据',dataIndex:'basis'}]}/>
   </Card>
  </>}
 </Space>
}
