import {useEffect,useState,useRef} from 'react'
import {Alert,Button,Card,Collapse,Input,List,Select,Space,Table,Tag,Tabs,Upload,message} from 'antd'
import {http} from '../api'
import SavedReportWorkspaces from './SavedReportWorkspaces'

function failure(error:any){return typeof error.response?.data?.detail==='string'?error.response.data.detail:'操作未完成，请检查年度、企业信息和输入资料'}
async function download(path:string,filename:string,params:any,body?:any){
 const response=body?await http.post(path,body,{responseType:'blob'}):await http.get(path,{params,responseType:'blob'})
 const url=URL.createObjectURL(response.data);const anchor=document.createElement('a');anchor.href=url;anchor.download=filename;anchor.click();URL.revokeObjectURL(url)
}
export default function ReportWorkbench({year,listingStatus='unspecified'}:{year:number;listingStatus?:string}){
 const [data,setData]=useState<any>();const [error,setError]=useState('');const [busy,setBusy]=useState(false)
 const [evidence,setEvidence]=useState('');const [decision,setDecision]=useState('submit')
 const [sector,setSector]=useState<any>();const [sectorError,setSectorError]=useState('')
 const [consolidated,setConsolidated]=useState<any>();const [input,setInput]=useState<any>()
 const [statements,setStatements]=useState<any>();const [statementsInput,setStatementsInput]=useState<any>()
 const [notesId,setNotesId]=useState<number>();const [tab,setTab]=useState('saved')
 const latest=useRef(0)
 const params={year,listing_status:listingStatus,notes_workspace_id:notesId}
 async function load(){const request=++latest.current;try{const data=(await http.get('/reports/package',{params})).data;if(request===latest.current){setData(data);setError('')}}catch(e){if(request===latest.current)setError(failure(e))}}
 useEffect(()=>{setData(undefined);setEvidence('');setConsolidated(undefined);setInput(undefined);setStatements(undefined);setStatementsInput(undefined)},[year,listingStatus])
 useEffect(()=>{void load();return()=>{latest.current++}},[year,listingStatus,notesId])
 useEffect(()=>{setNotesId(undefined)},[year,listingStatus])
 async function review(){
  if(!evidence.trim()){message.warning('请填写本次核验的资料与结论依据');return}
  setBusy(true)
  try{await http.post('/reports/package/reviews',{fingerprint:data.fingerprint,decision,evidence,
   responsibility:decision==='submit'?'制表提交':'企业会计主管',listing_status:listingStatus,notes_workspace_id:notesId},{params:{year}});await load();message.success('当前快照的人工核验记录已保存')}
  catch(e){message.error(failure(e))}finally{setBusy(false)}
 }
 return <Tabs activeKey={tab} onChange={setTab} destroyOnHidden items={[
  {key:'saved',label:'默认模板与保存底稿',children:<SavedReportWorkspaces year={year} listingStatus={listingStatus} defaults={data?.statutory_notes} onUseNotes={id=>{setNotesId(id);setTab('package')}}/>},
  {key:'package',label:'附注核验包与主管复核',children:<Space direction="vertical" style={{width:'100%'}}>
   {error&&<Alert type="error" message={error} action={<Button onClick={load}>重新读取</Button>}/>}
   <Alert type="info" message="系统汇总账内数据，主管只核验事实和例外" description="签收由企业信息中关联的在职会计主管使用本人绑定账号完成；制表提交与复核须为不同账号。账务或披露变化后旧签收失效。系统记录不替代专业资格认证、审计或正式报送。"/>
   {data&&<>
    {data.notes_source&&<Alert type="info" message={`本核验包采用：${data.notes_source.title} · 修订${data.notes_source.revision}`}/>}
    <Space wrap><Button onClick={load}>重新核对当前快照</Button><Button onClick={()=>download('/reports/package/export',`财务核验包-${year}.xlsx`,params).catch(e=>message.error(failure(e)))}>下载附注与核验包</Button><a href="/settings/personnel">设置会计主管与人员关联</a></Space>
    {!!data.blockers.length&&<Card title="集中待处理事项" size="small"><List size="small" pagination={{pageSize:6}} dataSource={data.blockers} renderItem={(text:any)=><List.Item>{text}</List.Item>}/></Card>}
    <Collapse items={data.sections.map((section:any)=>({key:section.key,label:<>{section.title} <Tag>{section.status==='pending'?'待核对':section.status==='derived'?'自动取数':'已确认'}</Tag></>,children:<>
     <a href={section.source_url} target="_blank" rel="noreferrer">{section.basis} 原文依据</a>
     {section.content&&<List size="small" dataSource={Object.entries(section.content).map(([key,value])=>({key,value}))} renderItem={(r:any)=><List.Item>{({name:'企业名称',registered_address:'注册地址',established:'成立日期',industry:'行业',standard:'执行准则',currency:'币种',period:'会计期间',accounting_supervisor:'会计主管'} as any)[r.key]||r.key}：{r.key==='accounting_supervisor'?r.value?.name||'尚未关联':String(r.value||'待核对')}</List.Item>}/>}
     {section.facts&&<Table size="small" rowKey="key" pagination={false} dataSource={section.facts} columns={[{title:'项目',dataIndex:'label'},{title:'内容',render:(_:any,r:any)=>r.value===true?'是':r.value===false?'否':r.value??(r.status==='not_applicable'?'已确认不适用':'待核对')},{title:'确认依据',dataIndex:'basis'}]}/>}
     {section.rows&&<p>已关联 {section.rows.length} 个科目的期初、发生与期末数，明细及凭证来源见“数值附注与例外”及下载包。</p>}
    </>}))}/>
    <Card title="人工核验与签收" size="small">
     <Space wrap><Select aria-label="核验动作" value={decision} onChange={setDecision} options={[{value:'submit',label:'制表提交'},{value:'accept',label:'主管复核通过'},{value:'reject',label:'主管退回补充'}]}/><Button loading={busy} disabled={decision!=='reject'&&!data.can_submit} onClick={review}>保存核验记录</Button></Space>
     <Input.TextArea aria-label="核验结论依据" value={evidence} onChange={e=>setEvidence(e.target.value)} placeholder="实际核验的资料、处理意见及依据；主管须使用本人账号" rows={3}/>
     <Table rowKey="id" size="small" pagination={{pageSize:5}} dataSource={data.reviews} columns={[{title:'人员',dataIndex:'actor_name'},{title:'岗位责任',dataIndex:'responsibility'},{title:'决定',render:(_:any,r:any)=>({submit:'已提交',accept:'复核通过',reject:'退回'} as any)[r.decision]},{title:'版本',render:(_:any,r:any)=><Tag color={r.current?'green':'orange'}>{r.current?'当前快照':'已失效，需重新核验'}</Tag>},{title:'依据',dataIndex:'evidence'}]}/>
    </Card>
   </>}
  </Space>},
  {key:'sector',label:'金融保险专用核对',children:<Space direction="vertical" style={{width:'100%'}}>
   <Alert type="info" message="按企业信息自动选择银行、证券或保险格式" description="仅对应行业及已核验年度适用。保险合同分组、计量和现金流不能从普通科目余额推算；缺失内容显示待核对。"/>
   <Button onClick={async()=>{try{setSector((await http.get('/reports/sector',{params:{year}})).data);setSectorError('')}catch(e){setSectorError(failure(e));setSector(undefined)}}}>读取本企业专用核对表</Button>
   {sectorError&&<Alert type="warning" message={sectorError}/>}
   {sector&&<><Button onClick={()=>download('/reports/sector/export-excel',`专用核对表-${year}.xlsx`,{year}).catch(e=>message.error(failure(e)))}>下载专用表与例外</Button>
    <List size="small" pagination={{pageSize:5}} dataSource={sector.pending} renderItem={(p:any)=><List.Item>{p.item}：{p.reason}</List.Item>}/>
    <Tabs items={sector.sheets.map((sheet:any)=>({key:sheet.title,label:sheet.title,children:<Table size="small" rowKey="item" dataSource={sheet.rows} pagination={{pageSize:15}} columns={[{title:'项目',dataIndex:'item'},{title:'本期',render:(_:any,r:any)=>r.current??'待核对'},{title:'比较期',render:(_:any,r:any)=>r.previous??'待核对'},{title:'公式',dataIndex:'formula'},{title:'来源科目',render:(_:any,r:any)=>r.source_accounts?.join('、')}]}/>}))}/></>}
  </Space>},
  {key:'consolidation',label:'合并范围与抵销底稿',children:<Space direction="vertical" style={{width:'100%'}}>
   <Alert type="warning" message="先统一政策、期间与币种，再核对控制范围和抵销" description="导入已核验单体试算和抵销证据，独立预览，不修改原账、不跨租户读取资料。当前一层底稿不能替代完整合并四表、复杂收购或外币折算。"/>
   <Space wrap><Button onClick={()=>download('/reports/consolidation/template','合并底稿输入示例.json',{}).catch(e=>message.error(failure(e)))}>下载输入说明与示例</Button>
    <Upload accept=".json" showUploadList={false} beforeUpload={async(file)=>{try{if(file.size>5*1024*1024)throw new Error('请将导入文件限制在5MB以内');const parsed=JSON.parse(await file.text());const payload=parsed.synthetic===true?parsed.example:parsed;if(parsed.synthetic===true)message.warning('当前导入的是合成示例，不是企业实际合并结果');setConsolidated((await http.post('/reports/consolidation/preview',payload)).data);setInput(payload)}catch(e:any){message.error(e.response?failure(e):e.message||'文件格式不正确')}return false}}><Button>导入合并资料并核验</Button></Upload></Space>
   {consolidated&&<><Button onClick={()=>download('/reports/consolidation/export-excel',`合并核对底稿-${year}.xlsx`,{},input).catch(e=>message.error(failure(e)))}>下载合并底稿与抵销依据</Button>
    <List size="small" dataSource={[...consolidated.errors,...consolidated.pending]} renderItem={(p:any)=><List.Item>{p}</List.Item>}/>
    <Table rowKey={(r:any)=>r.category+r.account_name} size="small" scroll={{x:800}} dataSource={consolidated.rows} columns={[{title:'科目',dataIndex:'account_name'},{title:'抵销后期末借方净额',dataIndex:'closing'},{title:'抵销后本期发生净额',dataIndex:'movement'},{title:'来源',render:(_:any,r:any)=>r.sources?.map((s:any)=>s.entity_id+' '+s.source_ref).join('；')}]}/>
   </>}
  </Space>},
  {key:'statements',label:'非金融集团合并四表',children:<Space direction="vertical" style={{width:'100%'}}>
    <Alert type="info" message="四表按已核验两期单体及抵销资料计算" description="限同口径一层非金融集团。比较期、现金流、权益变动及每股收益等均须有明确来源；缺失项目保留空值和待核对，不写入任何单体账。完整数值核验不等于已完成法定附注或主管签收。"/>
    <Space wrap><Button onClick={()=>download('/reports/consolidation/statements/template','合并四表输入说明.json',{}).catch(e=>message.error(failure(e)))}>下载四表输入说明与示例</Button>
     <Upload accept=".json" showUploadList={false} beforeUpload={async(file)=>{try{if(file.size>5*1024*1024)throw new Error('请将导入文件限制在5MB以内');const parsed=JSON.parse(await file.text());const payload=parsed.synthetic===true?parsed.example:parsed;if(parsed.synthetic===true)message.warning('这是合成四表示例，不能作为企业实际报表');setStatements((await http.post('/reports/consolidation/statements/preview',payload)).data);setStatementsInput(payload)}catch(e:any){message.error(e.response?failure(e):e.message||'四表资料格式不正确')}return false}}><Button>导入资料计算合并四表</Button></Upload></Space>
    {statements&&<>
      <Alert type={statements.statements_ready?'success':'warning'} message={`${statements.company} · ${statements.year}年 · ${statements.statements_ready?'当前数值核验条件具备':'仍有待核对事项'}`}/>
      <Button onClick={()=>download('/reports/consolidation/statements/export-excel',`合并四表核对-${statements.year}.xlsx`,{},statementsInput).catch(e=>message.error(failure(e)))}>下载合并四表及勾稽</Button>
      <List size="small" pagination={{pageSize:6}} dataSource={statements.pending} renderItem={(p:any)=><List.Item>{p}</List.Item>}/>
      <Tabs items={statements.sheets.map((sheet:any)=>({key:sheet.title,label:sheet.title,children:<Table size="small" rowKey="item" scroll={{x:sheet.columns?1800:800}} dataSource={sheet.rows} pagination={{pageSize:15}} columns={sheet.columns?
        [{title:'项目',dataIndex:'item'},...sheet.columns.map((column:string)=>({title:column,render:(_:any,row:any)=>row.cells?.[column]??'待核对'}))]:
        [{title:'项目',dataIndex:'item'},{title:'本期',render:(_:any,row:any)=>row.current??'待核对'},{title:'比较期',render:(_:any,row:any)=>row.previous??'待核对'},{title:'公式与来源',render:(_:any,row:any)=><><span>{row.formula}</span> <a href={row.source_url} target="_blank" rel="noreferrer">格式原文</a></>}]}/>}))}/>
    </>}
  </Space>},
 ]}/>
}
