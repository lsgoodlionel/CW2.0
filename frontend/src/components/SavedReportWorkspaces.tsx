import {useEffect,useState,type ReactNode} from 'react'
import {Alert,Button,Card,Checkbox,Collapse,Input,List,Select,Space,Table,Tag,Upload,message} from 'antd'
import {http} from '../api'
import SectorEvidenceEditor from './SectorEvidenceEditor'
import StructuredEvidenceEditor from './StructuredEvidenceEditor'

const kinds=[{value:'statutory_notes',label:'法定附注模板'},{value:'sector_statements',label:'金融保险两期四表'},{value:'complex_consolidation',label:'复杂合并事项工作流'},{value:'complex_statements',label:'复杂合并两期四表'},{value:'valuation',label:'精算估值测算'},{value:'regulatory',label:'监管专表核验'},{value:'insurance_regulatory',label:'保险偿付主表'},{value:'advanced_measurement',label:'高级计量与信用回收'},{value:'regulatory_details',label:'监管明细与集团表'},{value:'bank_disclosures',label:'银行公开监管披露'}]
const routes:Record<string,string>={statutory_notes:'/reports/statutory-notes',sector_statements:'/reports/sector/statements',complex_consolidation:'/reports/consolidation/complex',complex_statements:'/reports/consolidation/complex/statements',valuation:'/reports/valuation',regulatory:'/reports/regulatory',insurance_regulatory:'/reports/insurance-regulatory',advanced_measurement:'/reports/advanced-measurement',regulatory_details:'/reports/regulatory-details',bank_disclosures:'/reports/bank-disclosures'}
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

function sheetColumns(sheet:any){
 if(sheet.columns)return [{title:'项目',dataIndex:'item'},...sheet.columns.map((column:string)=>({title:column,render:(_:any,row:any)=><span title={[row.column_labels?.[column],row.column_coordinates?.[column]].filter(Boolean).join(' · ')}>{row.cells?.[column]??'待核对'}</span>}))]
 const identity=[{title:'项目',dataIndex:'item'}]
 if(sheet.code==='S03')return [...identity,...['current','previous'].flatMap(period=>['book','adjustment','recognized'].map(column=>({title:(period==='current'?'本期':'上期')+({book:'账面',adjustment:'有符号调整',recognized:'认可'} as any)[column],render:(_:any,row:any)=>row[period+'_columns']?.[column]??'待核对'}))),{title:'单位',dataIndex:'unit'},{title:'计算式',dataIndex:'formula'}]
 return [...identity,{title:'本期',render:(_:any,row:any)=>row.current??'待核对'},{title:'比较期',render:(_:any,row:any)=>row.previous??'待核对'},{title:'单位',dataIndex:'unit'},{title:'计算式',dataIndex:'formula'}]
}

export default function SavedReportWorkspaces({year,listingStatus,onUseNotes,defaults}:{year:number;listingStatus:string;onUseNotes?:(id:number)=>void;defaults?:any}){
 const [kind,setKind]=useState('statutory_notes');const [rows,setRows]=useState<any[]>([]);const [active,setActive]=useState<any>()
 const [title,setTitle]=useState('');const [payload,setPayload]=useState<any>();const [basis,setBasis]=useState('');const [decision,setDecision]=useState('submit');const [busy,setBusy]=useState(false)
 const [inputSchema,setInputSchema]=useState<any>();const [templateInfo,setTemplateInfo]=useState<any>()
 const [bankClass,setBankClass]=useState('unconfirmed');const [bankSystemic,setBankSystemic]=useState(false)
 const [sourceChoices,setSourceChoices]=useState<any[]>([])
 const [importTables,setImportTables]=useState<string[]>([]);const [importDemo,setImportDemo]=useState(false)
 const [showScope,setShowScope]=useState(false);const [extraColumns,setExtraColumns]=useState(false)
 async function list(){try{setRows((await http.get('/reports/workspaces',{params:{year}})).data)}catch(e){message.error(errorText(e))}}
 function show(data:any){setActive(data);setTitle(data.title);setPayload(data.payload);setBasis('');setKind(data.kind);if(data.kind==='bank_disclosures'){setBankClass(data.payload.bank_class);setBankSystemic(data.payload.domestic_systemic===true)}}
 useEffect(()=>{setActive(undefined);setPayload(undefined);setTitle('');void list()},[year])
 async function open(id:number){setBusy(true);try{show((await http.get('/reports/workspaces/'+id)).data)}catch(e){message.error(errorText(e))}finally{setBusy(false)}}
 async function create(raw:any,synthetic=false){
  setBusy(true)
  try{const data=(await http.post('/reports/workspaces',{title:`${year}年${kinds.find(k=>k.value===kind)?.label}${synthetic?'（合成演示）':''}`,kind,year,payload:raw,synthetic})).data;show(data);await list();message.success('底稿已保存，可随时重新打开');return data}
  catch(e){message.error(errorText(e));return undefined}finally{setBusy(false)}
 }
 async function prepare(){
  if(kind.startsWith('complex_')){message.info('多主体控制及投资资料无法从本账套推断，请导入已核实资料；可先下载示例学习');return}
  if(kind==='statutory_notes'){await create({year,listing_status:listingStatus,consolidated:false,evidence:[],scope_complete:false});return}
  if(kind==='bank_disclosures'&&bankClass==='unconfirmed'){message.warning('请先按监管依据选择银行档次；已有底稿不会改变');return}
  try{const template=(await http.get(routes[kind]+'/template',{params:{year,...(kind==='bank_disclosures'?{bank_class:bankClass,systemic:bankSystemic}:{})}})).data;if(!template.blank&&!template.example)throw new Error('此类型须按模板补充资料后导入');await create(template.blank||template.example,false)}catch(e){message.error(errorText(e))}
 }
 async function save(){setBusy(true);try{show((await http.put('/reports/workspaces/'+active.id,{title,kind:active.kind,year:active.year,payload,synthetic:active.synthetic,expected_revision:active.revision})).data);await list();message.success('修订已保存，旧签收不再适用于新修订')}catch(e){message.error(errorText(e))}finally{setBusy(false)}}
 async function decide(){
  if(dirty){message.warning('请先保存修改，再执行提交或主管处理');return}
  if(!basis.trim()){message.warning('请填写核验依据');return}setBusy(true)
  try{show((await http.post(`/reports/workspaces/${active.id}/decisions`,{decision,basis,expected_revision:active.revision,fingerprint:active.fingerprint})).data);await list();message.success('底稿处理记录已保存')}
  catch(e){message.error(errorText(e))}finally{setBusy(false)}
 }
 function evidence(note:any,patch:any){setPayload((previous:any)=>{
  const old=(previous.evidence||[]).find((e:any)=>e.rule_id===note.id)||{rule_id:note.id,source_ref:'',narrative:'',rows:[],complete:false}
  return {...previous,evidence:[...(previous.evidence||[]).filter((e:any)=>e.rule_id!==note.id),{...old,...patch}]}
 })}
 useEffect(()=>{let live=true;setInputSchema(undefined);setTemplateInfo(undefined);setImportTables([]);if(!['valuation','regulatory','insurance_regulatory','advanced_measurement','regulatory_details','bank_disclosures','complex_statements'].includes(kind))return;http.get(routes[kind]+'/template',{params:{year,...(kind==='bank_disclosures'?{bank_class:active?.kind==='bank_disclosures'?active.payload.bank_class:bankClass,systemic:active?.kind==='bank_disclosures'?active.payload.domestic_systemic:bankSystemic}:{})}}).then(response=>{if(live){setInputSchema(response.data.input_schema);setTemplateInfo(response.data)}}).catch(e=>{if(live)message.error(errorText(e))});return()=>{live=false}},[kind,year,bankClass,bankSystemic,active?.id,active?.payload.bank_class,active?.payload.domestic_systemic])
 useEffect(()=>{let live=true;setSourceChoices([]);if(kind==='regulatory_details'&&active&&payload?.mode==='risk_rollup')http.get('/reports/regulatory-details/insurance-sources',{params:{year}}).then(response=>{if(live)setSourceChoices(response.data)}).catch(e=>{if(live)message.error(errorText(e))});return()=>{live=false}},[kind,year,active?.id,payload?.mode])
 function bindSource(id:number){
  const source=sourceChoices.find(item=>item.workspace_id===id)
  if(!source||!source.ready||source.stale||source.synthetic){message.warning('来源尚未就绪、已变更或是演示资料，请先打开来源核验');return}
  if(payload.as_of&&payload.as_of!==source.as_of||payload.scope&&payload.scope!=='unconfirmed'&&payload.scope!==source.scope){message.warning('主表报告期或主体与当前底稿不符，请先核对，系统不会覆盖已设口径');return}
  const risks=Array.from(new Set((payload.risks||[]).map((row:any)=>row.risk))) as string[]
  const mapped:Record<string,string[]>={}
  for(const row of payload.risks||[]){const line=row.s05_line||(row.factor_mode!=='verified_custom'?(templateInfo.factor_catalog||[]).find((rule:any)=>rule.key===row.asset_category)?.s05_line:'');if(!line){message.warning('部分明细还不能确定主表子风险，请先核对其默认类别或自定义子行');return}mapped[row.risk]=Array.from(new Set([...(mapped[row.risk]||[]),line]))}
  if(!risks.length||risks.includes('insurance')){message.warning('请先填写市场或信用风险明细；保险风险须先走对应矩阵，不直接对净额');return}
  setPayload({...payload,as_of:source.as_of,scope:source.scope,scope_source_ref:payload.scope_source_ref||`引用本账套${source.title}修订${source.revision}的公司口径`,scope_complete:false,expected_risk_totals:{},risk_totals_source_ref:'',risk_totals_as_of:null,risk_totals_scope:'unconfirmed',insurance_source:{workspace_id:id,revision:source.revision,fingerprint:source.fingerprint,lines:mapped}})
 }
 const branchKeys=Object.keys(templateInfo?.forms?.blank_parameters||{})
 const modeFields:Record<string,string[]>=templateInfo?.active_fields||{}
 const modeOnly=Array.from(new Set(Object.values(modeFields).flat()))
 const editorSchema=inputSchema?{...inputSchema,properties:Object.fromEntries(Object.entries(inputSchema.properties||{}).filter(([key])=>(!branchKeys.includes(key)||key===payload?.kind)&&(!modeOnly.includes(key)||(modeFields[payload?.mode]||[]).includes(key))&&!(kind==='regulatory_details'&&(key==='insurance_source'||payload?.insurance_source&&['expected_risk_totals','risk_totals_source_ref','risk_totals_as_of','risk_totals_scope'].includes(key)))&&!(kind==='bank_disclosures'&&['bank_class','domestic_systemic'].includes(key))))}:inputSchema
 function changeParameters(next:any){
  if(branchKeys.length&&payload?.kind!==next.kind){next={...next};for(const key of branchKeys)next[key]=key===next.kind?structuredClone(templateInfo.forms.blank_parameters[key]):null}
  if(modeOnly.length&&payload?.mode!==next.mode){next={...next,scope_complete:false};for(const key of modeOnly)if(!(modeFields[next.mode]||[]).includes(key)){if(Array.isArray(next[key]))next[key]=[];else delete next[key]}}
  setPayload(next)
 }
 const learningCases=Array.isArray(templateInfo?.examples)?templateInfo.examples:Object.entries(templateInfo?.examples||{}).map(([key,input])=>({title:({multi_layer:'多层控股四表',foreign_translation:'外币折算四表',acquisition:'取得控制四表',disposal:'失控处置四表',reciprocal_subsidiaries:'受控子公司相互持股',common_control_subgroup:'同控子集团穿透重述',same_day_sequential_transactions:'同日多层顺序交易',bundled_disposal_oci:'一揽子处置与OCI衔接',common_control_restatement:'同控合并追溯重述',retained_control_periods:'保留控制期间分段'} as Record<string,string>)[key]||'复杂合并学习案例',input}))
 const dirty=!!active&&(title!==active.title||JSON.stringify(payload)!==JSON.stringify(active.payload))
 const result=active?.result
 const pending=result?[...(result.pending||[]),...(result.errors||[]),...(result.blockers||[]),...(result.failures||[])]:[]
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert showIcon type="info" message="按企业属性匹配模板，保存后持续核验" description="账内金额和来源自动取数，缺失明细集中补充。保存草稿不代表确认事实；规则、账务或企业责任人变化后须重新计算。合成演示底稿禁止提交实际签收。"/>
  {kind==='statutory_notes'&&defaults&&<Card size="small" title={`本企业自动匹配：${defaults.notes.filter((note:any)=>note.required).length}项披露事项`}>
    <List size="small" pagination={{pageSize:5}} dataSource={defaults.notes.filter((note:any)=>note.required)} renderItem={(note:any)=><List.Item><List.Item.Meta title={note.title} description={note.missing.length?note.missing.join('；'):'已带入现有依据，仍须核实完整业务范围'}/></List.Item>}/>
  </Card>}
  <Space wrap>
   <Select aria-label="财务底稿类型" popupRender={popup} value={kind} onChange={value=>{setKind(value);setActive(undefined);setPayload(undefined)}} options={kinds} style={{width:220}}/>
   <Button loading={busy} onClick={prepare}>按企业信息新建底稿</Button>
   <Button onClick={()=>download(kind==='statutory_notes'?routes[kind]+'/catalog':routes[kind]+'/template','财务资料说明.json',{year,...(kind==='bank_disclosures'?{bank_class:bankClass,systemic:bankSystemic}:{})}).catch(e=>message.error(errorText(e)))}>下载资料说明与示例</Button>
   <Upload accept=".json" showUploadList={false} beforeUpload={async(file)=>{try{if(file.size>2*1024*1024)throw new Error('单份底稿资料不能超过2MB');const parsed=JSON.parse(await file.text());if(parsed.synthetic===true)message.warning('将保存为合成演示底稿，不能提交实际签收');await create(parsed.input||parsed.blank||parsed.example||parsed,parsed.synthetic===true)}catch(e){message.error(errorText(e))}return false}}><Button>导入资料并保存底稿</Button></Upload>
  </Space>
  {['valuation','regulatory','insurance_regulatory','advanced_measurement','regulatory_details','bank_disclosures'].includes(kind)&&templateInfo&&<Alert type="info" message={templateInfo.notice||'请选择适用业务，按实际证据测算；当前表式与参数边界见资料说明'} description={templateInfo.sources&&<Space wrap>{Object.entries(templateInfo.sources).map(([key,source]:any)=>{const url=typeof source==='string'?source:source.url;return <a key={key} href={url} target="_blank" rel="noreferrer">{typeof source==='string'?key:source.title||key}</a>})}</Space>}/> }
  {kind==='bank_disclosures'&&<Alert type="info" message="按监管分档选用新底稿的官方原式" description={<Space wrap><Select aria-label="新建银行档次" value={bankClass} onChange={value=>{setBankClass(value);if(value==='third')setBankSystemic(false)}} options={[{value:'unconfirmed',label:'待核实档次'},{value:'first',label:'第一档'},{value:'second',label:'第二档'},{value:'third',label:'第三档'}]}/><Checkbox checked={bankSystemic} disabled={bankClass==='third'} onChange={event=>setBankSystemic(event.target.checked)}>国内系统重要性银行</Checkbox><span>仅决定新建模板；已保存底稿保留原分档与依据，变更口径请另建。</span></Space>}/>}
  {kind==='regulatory_details'&&templateInfo?.importable_tables&&<Card size="small" title="从官方结构的XLSX导入实际数据">
   <Space wrap><Select aria-label="监管导入表式" mode="multiple" maxCount={5} showSearch optionFilterProp="label" style={{minWidth:400,maxWidth:'100%'}} value={importTables} onChange={setImportTables} options={templateInfo.importable_tables} placeholder="选择1—5张同主体表式"/>
    <Checkbox checked={importDemo} onChange={event=>setImportDemo(event.target.checked)}>本次是合成演示资料</Checkbox>
    <Button disabled={!importTables.length} onClick={()=>download('/reports/regulatory-details/template-excel','监管安全填写模板.xlsx',{table_ids:JSON.stringify(importTables)}).catch(e=>message.error(errorText(e)))}>下载安全填写模板</Button>
    <Upload accept=".xlsx" showUploadList={false} disabled={!importTables.length||busy} beforeUpload={async file=>{setBusy(true);try{if(file.size>12*1024*1024)throw new Error('XLSX不能超过12MB，请按表式拆分');const form=new FormData();form.append('file',file);form.append('year',String(year));form.append('table_ids',JSON.stringify(importTables));const imported=(await http.post('/reports/regulatory-details/import-excel',form)).data;const saved=await create(imported.payload,importDemo);if(saved)message.info(imported.notice)}catch(e){message.error(errorText(e))}finally{setBusy(false)}return false}}><Button disabled={!importTables.length||busy}>导入原表并保存未确认底稿</Button></Upload>
   </Space><p>仅提取核验表式的叶子数值及来源，不使用公式缓存，不自动确认报告日期、主体或缺失值。公司和集团表应分别导入。</p>
  </Card>}
  {!!learningCases.length&&<details><summary>公开方法的合成手算示例（仅供学习）</summary><List size="small" dataSource={learningCases} renderItem={(example:any)=><List.Item actions={[<Button key="create" loading={busy} onClick={()=>create(example.input||example.example,true)}>保存为演示底稿</Button>]}><List.Item.Meta title={example.title} description={example.manual_answer||'合成场景，不能替代本企业实际证据和主管签收'}/></List.Item>}/></details>}
  <Table rowKey="id" size="small" dataSource={rows} pagination={{pageSize:6}} columns={[
   {title:'底稿',dataIndex:'title'},{title:'类型',dataIndex:'kind_label'},{title:'修订',dataIndex:'revision'},
   {title:'历史状态',render:(_:any,row:any)=>label[row.status]||row.status},{title:'操作',render:(_:any,row:any)=><Button onClick={()=>open(row.id)}>打开并核验来源</Button>},
  ]}/>
  {active&&<>
   <Card title={<>{active.kind_label} · 修订{active.revision} <Tag color={active.stale?'orange':active.ready?'green':'default'}>{active.status_label}</Tag></>}>
    {active.kind==='bank_disclosures'&&<p>本底稿原式：{({first:'第一档',second:'第二档',third:'第三档',unconfirmed:'待核实档次'} as any)[active.payload.bank_class]}，{active.payload.domestic_systemic?'国内系统重要性银行原式':'非系统重要性/本档原式'}；变更顶部新建选项不会改写本记录。</p>}
    {active.synthetic&&<Alert type="warning" message="合成演示，仅供学习；禁止提交实际财务签收"/>}
    {active.stale&&<Alert type="warning" message="规则、来源或恢复状态已变化" description="原历史签收保留，但当前底稿须选择重新计算、补齐差异后再提交。"/>}
    {active.error&&<Alert type="error" message="当前资料不能计算" description="请补充或调整资料后保存修订；旧历史记录仍保留。"/>}
    {dirty&&<Alert type="warning" message="当前有未保存修改，请保存修订后再提交或核对新计算结果"/>}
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
   {!!result?.limitations?.length&&<Collapse items={[{key:'limitations',label:'适用范围与尚需专业资料的情形',children:<List size="small" dataSource={result.limitations} renderItem={(text:string)=><List.Item>{text}</List.Item>}/>}]} />}
   {!!result?.warnings?.length&&<Alert type="warning" message="预警与需注意事项" description={result.warnings.join('；')}/>}
   {!!pending.length&&<Card size="small" title="集中例外与缺失依据"><List size="small" pagination={{pageSize:8}} dataSource={pending} renderItem={(item:any)=><List.Item>{typeof item==='string'?item:`${item.title||item.rule_id||''}：${item.reason||item.message||''}`}</List.Item>}/></Card>}
   {['valuation','regulatory','insurance_regulatory','advanced_measurement','regulatory_details','bank_disclosures'].includes(active.kind)&&inputSchema&&payload&&<Card title="测算参数与实际证据"><StructuredEvidenceEditor schema={editorSchema} value={payload} onChange={changeParameters} fieldLabels={templateInfo?.field_labels} enumLabels={templateInfo?.enum_labels}/></Card>}
   {['valuation','regulatory','insurance_regulatory','advanced_measurement','regulatory_details','bank_disclosures'].includes(active.kind)&&result&&<Card title="计算结果与自动核验"><p>核验结果：{active.ready?'证据齐全且勾稽通过':'尚需补充资料或处理例外'}；正式签收由会计主管本人完成。</p>{Array.isArray(result.metrics)&&<Table rowKey={(_:any,index?:number)=>String(index)} size="small" pagination={{pageSize:10}} dataSource={result.metrics} columns={[{title:'指标',dataIndex:'label'},{title:'测算值',dataIndex:'value'},{title:'单位',dataIndex:'unit'},{title:'公式',dataIndex:'formula'},{title:'来源',dataIndex:'source_ref'}]}/>}{result.generated_insurance_input&&<Alert type="info" message="可由相同投影现金流继续保险初始计量" description={result.generated_insurance_notice} action={<Button disabled={active.stale||dirty} onClick={()=>{const next=structuredClone(result.generated_insurance_input);next.insurance_initial.source_ref=(next.insurance_initial.source_ref+'；来源底稿'+active.id+'修订'+active.revision+'快照'+active.fingerprint).slice(0,1000);void create(next,active.synthetic)}}>另存为待补风险调整的GMM底稿</Button>}/> }<details><summary>查看完整计算和核验数据（高级）</summary><pre style={{whiteSpace:'pre-wrap',maxHeight:500,overflow:'auto'}}>{JSON.stringify(result,null,2)}</pre></details></Card>}
   {active.kind==='regulatory_details'&&payload?.import_sha256&&<Alert type="info" message="导入数值可集中确认，缺失项继续补证" description="核对报告期、主体和原文件后，可一次确认有该文件哈希来源且有值的叶子。此操作不确认空值、公式、风险因子或底稿范围，也不代替主管签收。" action={<Button onClick={()=>{if(!payload.as_of||payload.scope==='unconfirmed'||!payload.scope_source_ref?.trim()){message.warning('请先在参数表单核对报告日期、主体范围及依据');return}setPayload({...payload,cells:payload.cells.map((cell:any)=>cell.source_ref?.startsWith('导入SHA256:'+payload.import_sha256+'；')&&(cell.value!==null&&cell.value!==undefined&&cell.value!==''||typeof cell.text_value==='string'&&cell.text_value.trim())?{...cell,complete:true}:cell)})}}>确认已核对的导入数值</Button>}/>}
   {active.kind==='regulatory_details'&&payload?.mode==='risk_rollup'&&<Card size="small" title="关联同主体同期保险主表，自动核对分散前汇总">
    <Select aria-label="风险汇总来源主表" style={{minWidth:350,maxWidth:'100%'}} value={payload.insurance_source?.workspace_id} options={sourceChoices.map(source=>({value:source.workspace_id,label:`${source.title} · 修订${source.revision} · ${source.as_of||'日期待核'}${source.ready&&!source.stale?'':'（待核验）'}`,disabled:!source.ready||source.stale||source.synthetic}))} onChange={bindSource} placeholder="选择已保存且输入就绪的本年度主表"/>
    <p>明确引用修订及快照；来源改变后本底稿须重算与重新关联。来源输入就绪不代表主管已签收。</p>
    {payload.insurance_source&&<>{Object.entries(payload.insurance_source.lines).map(([risk,lines]:any)=>{const source=sourceChoices.find(item=>item.workspace_id===payload.insurance_source.workspace_id);return <div key={risk}><span>{risk==='market'?'市场风险':'信用风险'}对应S05子行：</span><Select aria-label={risk+'来源子行'} mode="multiple" style={{width:'100%'}} value={lines} options={(source?.allowed_lines[risk]||lines).map((line:string)=>({value:line,label:`S05 ${line} ${source?.line_labels?.[line]||''}`}))} onChange={selected=>setPayload({...payload,scope_complete:false,insurance_source:{...payload.insurance_source,lines:{...payload.insurance_source.lines,[risk]:selected}}})}/></div>})}<Button onClick={()=>setPayload({...payload,insurance_source:null,scope_complete:false})}>改用有独立来源的手工汇总</Button></>}
   </Card>}
   {active.kind==='complex_statements'&&inputSchema&&payload&&<Collapse items={[{key:'periods',label:'同控追溯与持股期间分段证据',children:<StructuredEvidenceEditor schema={{...inputSchema,properties:Object.fromEntries(Object.entries(inputSchema.properties||{}).filter(([key])=>['ownership_periods','ownership_transactions','common_restatements','bundled_disposals'].includes(key))),required:[]}} value={payload} onChange={next=>setPayload({...payload,...next})}/>}]} />}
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
   {result?.sheets&&!['valuation','advanced_measurement'].includes(active.kind)&&<Collapse items={result.sheets.map((sheet:any)=>({key:sheet.title,label:sheet.title,children:<Table rowKey="item" size="small" dataSource={sheet.rows} pagination={{pageSize:12}} scroll={{x:1000}} columns={sheetColumns(sheet)}/>}))}/>}
   {result?.multi_layer&&<Card size="small" title="多层合并与少数权益"><p>集团归母权益：{result.multi_layer.parent_equity??'待核对'}；少数权益：{result.multi_layer.minority_equity??'待核对'}</p><Table rowKey={(_:any,index?:number)=>String(index)} size="small" dataSource={result.multi_layer.rows||[]} pagination={{pageSize:12}} columns={[{title:'科目',dataIndex:'account_name'},{title:'合并借方净额',dataIndex:'closing'}]}/></Card>}
   {active.kind!=='statutory_notes'&&<Alert type="info" message="复杂明细可下载填写说明后按结构导入新底稿" description="当前已保存资料不会丢失；可下载当前输入调整后另存。金融组合、现金、权益或收购估值等未给证据不能由账内余额猜测。" action={<Button onClick={()=>{const blob=new Blob([JSON.stringify(active.payload,null,2)],{type:'application/json'});const url=URL.createObjectURL(blob);const link=document.createElement('a');link.href=url;link.download='当前底稿输入.json';link.click();URL.revokeObjectURL(url)}}>下载当前输入</Button>}/>}
   <Card size="small" title="提交与会计主管复核">
    <Space><Select aria-label="工作底稿处理动作" popupRender={popup} value={decision} onChange={setDecision} options={[{value:'submit',label:'提交主管'},{value:'accept',label:'主管通过'},{value:'reject',label:'主管退回'},{value:'refresh',label:'重新计算并使旧复核失效'}]}/><Button loading={busy} disabled={dirty} onClick={decide}>执行底稿处理</Button></Space>
    <Input.TextArea aria-label="底稿处理依据" rows={3} value={basis} onChange={event=>setBasis(event.target.value)} placeholder="填写实际核验资料、结论及依据；主管须使用本人绑定账号"/>
    <Table rowKey={(_:any,index?:number)=>String(index)} size="small" dataSource={active.events} pagination={{pageSize:5}} columns={[{title:'处理',render:(_:any,row:any)=>({submit:'提交',accept:'主管通过',reject:'主管退回',refresh:'重新计算'} as any)[row.decision]},{title:'人员',dataIndex:'name'},{title:'修订',dataIndex:'revision'},{title:'依据',dataIndex:'basis'}]}/>
   </Card>
  </>}
 </Space>
}
