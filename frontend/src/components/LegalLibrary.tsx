import { useEffect, useMemo, useState } from 'react'
import { Alert, Button, Card, Collapse, Descriptions, Empty, Input, List, Modal, Select, Space, Spin, Table, Tabs, Tag, Tree, Typography, message } from 'antd'
import { FileTextOutlined, MinusSquareOutlined, PlusSquareOutlined } from '@ant-design/icons'
import type { DataNode } from 'antd/es/tree'
import { http } from '../api'

type Implementation = {path:string;sha256:string;inputs:string;decision:string;outputs:string;route:string;screen:string;functions:{name:string;line:number;end_line:number;purpose:string}[]}
type Usage = {implementation_trace:Implementation[];translation_note:string; id:string; title:string; clause:string; method:string; boundary:string; kind:string; paths:string[]; page:number|null; document_id:string; article_anchor?:{label:string;page:number;snippet:string} }
type ArchiveResolution = {state:string;reason:string;related_document_ids?:string[];source_assets?:{title:string;official_url:string;file_url:string;sha256:string;namespaces?:string[]}[]}
type Document = {organization:{topic:string;family:string;role:string;note:string};relations:{document_id:string;relationship:string;direction:string}[]; id:string; title:string; url:string; level:string; authority:string; standards:string[]; category:string; jurisdiction:string; industry:string; status:string; verification:string; source_nature:string; effective_from:string; effective_until:string; trace_status:string;
  archive:null|{pdf_url:string; sha256:string; pages:number; kind:string; description:string; original_url?:string; original_sha256?:string};
  locations:{path:string;line:number;kind:string}[]; usages:Usage[]; retrieval?:{reason?:string; checked_on?:string}; archive_resolution?:ArchiveResolution }
type PresetTrace = {code:string;name:string;standard:string;signal:string;role:string;rationale:string;required_evidence:string;source_note:string;boundary:string;references:{document_id:string;page:number|null;label:string}[]}
type Library = { version:string; manifest_sha256:string; documents:Document[]; usages:Usage[]; presets:PresetTrace[]; modules:{path:string;sha256:string;symbols:{name:string;line:number}[];usage_indices:number[];status:string}[]; limitations:string[]; summary:{documents:number;archived:number;mapped_documents:number;usages:number;pending_archive:number;non_document_sources?:number;pending_clauses:number;modules:number;pending_modules:number;presets:number} }
const standards:Record<string,string> = {small:'小企业会计准则',enterprise:'企业会计准则',common:'通用（含税务）'}
const levels=['国家','部委','行业','地方','参考']

export default function LegalLibrary({selected,select,companyStandard,view,page}:{selected:string;select:(id:string,view?:string,page?:number)=>void;companyStandard?:string|null;view:string;page:number}) {
  const [data,setData]=useState<Library>();const [error,setError]=useState(false)
  const [query,setQuery]=useState('');const [standard,setStandard]=useState('all');const [scope,setScope]=useState('all')
  const [modulesOpen,setModulesOpen]=useState(false);const [moduleQuery,setModuleQuery]=useState('')
  const [presetsOpen,setPresetsOpen]=useState(false);const [presetQuery,setPresetQuery]=useState('')
  const [expanded,setExpanded]=useState<React.Key[]>(['level:国家','level:部委'])
  const tab=['usages','relations','details','sources','preview'].includes(view)?view:'usages'
  const setTab=(next:string)=>select(selected,next,page)
  const setPage=(next:number|((current:number)=>number))=>select(selected,tab,typeof next==='function'?next(page):next)
  const [usagePage,setUsagePage]=useState(1)
  const reload=()=>{setError(false);http.get<Library>('/financial-rules/legal-library').then(r=>setData(r.data)).catch(()=>setError(true))}
  useEffect(reload,[])
  const rows=useMemo(()=> (data?.documents || []).filter(d=>{
    const q=query.trim().toLowerCase()
    return (!q || JSON.stringify([d.title,d.authority,d.category,d.organization,d.status,d.usages,d.locations]).toLowerCase().includes(q)) &&
      (standard==='all'||d.standards.includes(standard)||d.standards.includes('common')) &&
      (scope==='all'||scope==='candidate'&&!/征求意见|历史|分批|旧政策|基线|非法律/.test(d.status)||scope==='archive'&&!d.archive&&d.archive_resolution?.state!=='technical_identifier'||scope==='clauses'&&d.trace_status==='代码引用待逐条核验'||scope==='draft'&&/征求意见|历史|分批|旧政策|基线/.test(d.status))
  }),[data,query,standard,scope])
  const tree=useMemo(()=>{
    const output:DataNode[]=[]
    for(const level of levels){
      const docs=rows.filter(d=>d.level===level);if(!docs.length)continue
      const root:DataNode={key:`level:${level}`,title:`${level}（${docs.length}）`,selectable:false,children:[]}
      for(const authority of [...new Set(docs.map(d=>d.authority))].sort()){
        const branch:DataNode={key:`${root.key}:${authority}`,title:authority,selectable:false,children:[]}
        const owned=docs.filter(d=>d.authority===authority)
        branch.title=`${authority}（${owned.length}个来源入口）`
        for(const subject of [...new Set(owned.map(d=>d.organization.topic))].sort()){
          const group=owned.filter(d=>d.organization.topic===subject)
          const node:DataNode={key:`${branch.key}:${subject}`,title:`${subject}（${group.length}）`,selectable:false,children:[]}
          for(const family of [...new Set(group.map(d=>d.organization.family))].sort()){
            node.children!.push({key:`${node.key}:${family}`,title:family,selectable:false,children:group.filter(d=>d.organization.family===family).sort((a,b)=>a.title.localeCompare(b.title,'zh-CN')).map(d=>({key:d.id,title:<span>{d.title}<Typography.Text type="secondary" style={{fontSize:11}}> · {d.organization.role}</Typography.Text></span>,isLeaf:true,icon:<FileTextOutlined/>}))})
          }
          branch.children!.push(node)
        }
        root.children!.push(branch)
      }
      output.push(root)
    }
    return output
  },[rows])
  const current=data?.documents.find(d=>d.id===selected)
  useEffect(()=>{
    if(!current)return
    const branch=`level:${current.level}:${current.authority}`;const std=`${branch}:${current.organization.topic}`
    setExpanded(keys=>[...new Set([...keys,`level:${current.level}`,branch,std,`${std}:${current.organization.family}`])])
  },[current?.id])
  const reveal=(doc:Document)=>{
    const branch=`level:${doc.level}:${doc.authority}`;const std=`${branch}:${doc.organization.topic}`
    setExpanded(keys=>[...new Set([...keys,`level:${doc.level}`,branch,std,`${std}:${doc.organization.family}`])]);select(doc.id,'usages',1);setUsagePage(1)
  }
  const exportAudit=async(format:'json'|'csv')=>{try{const r=await http.get('/financial-rules/legal-library/export',{params:{format},responseType:'blob'});const u=URL.createObjectURL(r.data);const a=document.createElement('a');a.href=u;a.download=`CW法规与算法追溯清单.${format}`;a.click();URL.revokeObjectURL(u)}catch{message.error('导出失败，请稍后重试')}}
  if(error)return <Alert type="error" message="法规核查目录读取失败" action={<Button onClick={reload}>重试</Button>}/>
  if(!data)return <Spin tip="正在读取法规与算法追溯目录"/>
  return <Space direction="vertical" style={{width:'100%'}} size="middle">
    <Alert type="info" showIcon message="法规与算法合规核查目录" description="左侧点＋逐级展开：发布层级 → 机关 → 业务主题 → 文件体系 → 原文入口（附件、同文入口和修订版不等于独立法律）。右侧查看具体条文、系统如何使用、工程判断及适用边界；收录和留存不等于专业合规签收。"/>
    <Space wrap><Tag>文件 {data.summary.documents}</Tag><Tag>本地留存 {data.summary.archived}</Tag><Tag>条文映射 {data.summary.usages}</Tag><Tag color="orange">待留存 {data.summary.pending_archive}</Tag>{!!data.summary.non_document_sources&&<Tag>已说明技术标识 {data.summary.non_document_sources}</Tag>}<Tag color="orange">代码引用待逐条核验 {data.summary.pending_clauses}</Tag><Button onClick={()=>setModulesOpen(true)}>算法模块与待核清单（{data.summary.modules}）</Button><Button onClick={()=>setPresetsOpen(true)}>默认制证规则依据（{data.summary.presets}）</Button><Button onClick={()=>exportAudit('csv')}>导出核查清单 CSV</Button><Button onClick={()=>exportAudit('json')}>导出完整技术清单 JSON</Button></Space>
    <Space wrap>
      <Input.Search aria-label="检索法规和算法" placeholder="文件、条文、算法、模块、机关" value={query} onChange={e=>setQuery(e.target.value)} allowClear style={{width:280}}/>
      <Select aria-label="法规适用准则" value={standard} onChange={setStandard} style={{width:210}} options={[{value:'all',label:'全部准则'},...Object.entries(standards).map(([value,label])=>({value,label}))]}/>
      <Button disabled={!companyStandard} onClick={()=>setStandard(companyStandard || 'all')}>按企业准则筛选（含通用）</Button>
      <Select aria-label="法规核查范围" value={scope} onChange={setScope} style={{width:220}} options={[{value:'all',label:'全部状态（效力须核验）'},{value:'candidate',label:'执行候选（排除草案/过渡）'},{value:'archive',label:'待补原文留存'},{value:'clauses',label:'代码引用待逐条核验'},{value:'draft',label:'历史／征求意见／过渡资料'}]}/>
    </Space>
    <div style={{display:'flex',gap:16,alignItems:'flex-start',flexWrap:'wrap'}}>
      <Card size="small" title={`法规分类（${rows.length}）`} style={{flex:'0 1 330px',minWidth:260,maxHeight:'76vh',overflow:'auto'}} extra={<Button size="small" onClick={()=>setExpanded([])}>收起</Button>}>
        {!!query&&<List size="small" dataSource={rows.slice(0,12)} renderItem={d=><List.Item><Button type="link" style={{whiteSpace:'normal',height:'auto',textAlign:'left'}} onClick={()=>reveal(d)}>{d.title}</Button></List.Item>}/>} 
        {!rows.length?<Empty description="当前筛选没有文件"/>:<Tree showLine showIcon blockNode treeData={tree} expandedKeys={expanded} onExpand={keys=>setExpanded(keys)} selectedKeys={current?[current.id]:[]} onSelect={keys=>{const d=rows.find(x=>x.id===keys[0]);if(d)reveal(d)}} switcherIcon={({expanded,isLeaf})=>isLeaf?null:expanded?<MinusSquareOutlined/>:<PlusSquareOutlined/>}/>}
      </Card>
      <div style={{flex:'1 1 580px',minWidth:0}}>
        {!current?<Card><Empty description="从左侧展开并选择文件，或搜索算法名称"/><Alert type="warning" message="待核对事项不会隐藏" description={data.limitations.join(' ')}/></Card>:<Card title={<span style={{whiteSpace:'normal'}}>{current.title}</span>}>
          <Space wrap><Tag>{current.level} / {current.authority}</Tag><Tag color="blue">{current.trace_status}</Tag><Tag color="orange">{current.status}</Tag><a href={current.url} target="_blank" rel="noreferrer">{current.archive_resolution?.state==='technical_identifier'?'技术标识地址':'官方原文'}</a>{current.archive&&<a href={current.archive.pdf_url} download>下载{current.archive.kind==='官方PDF原文件'?'官方PDF':'留存PDF'}</a>}{current.archive?.original_url&&<a href={current.archive.original_url} download>下载原始附件</a>}</Space>
          <Tabs activeKey={tab} onChange={setTab} items={[
            {key:'usages',label:`条文与算法（${current.usages.length}）`,children:<>
              {!current.usages.length&&<Alert type="warning" showIcon message={current.trace_status} description="尚无经整理的具体条文映射。下方引用位置仅证明曾引用该地址，不能据此宣称算法遵从了某条规定。"/>}
              <List pagination={{pageSize:4,showSizeChanger:false,current:Math.min(usagePage,Math.max(1,Math.ceil(current.usages.length/4))),onChange:setUsagePage}} dataSource={current.usages} renderItem={u=><List.Item><Space direction="vertical" style={{width:'100%'}}>
                <Typography.Text strong>{u.title}</Typography.Text><Space wrap><Tag>{u.kind}</Tag><Typography.Text strong>条文／位置：{u.clause}</Typography.Text>{u.page&&current.archive&&<Button size="small" onClick={()=>select(selected,'preview',u.page!)}>查看第{u.page}页</Button>}</Space>
                <div><b>本条如何转化为业务判断：</b>{u.method}</div>
                <Typography.Text type="secondary">{u.translation_note}</Typography.Text>
                <Collapse size="small" style={{width:'100%'}} items={u.implementation_trace.map(t=>({key:t.path,label:`实现链：${t.path} → ${t.screen}`,children:<>
                  <Descriptions column={1} size="small" bordered items={[
                    {key:'input',label:'输入事实',children:t.inputs},
                    {key:'decision',label:'算法与判断步骤',children:t.decision},
                    {key:'specific',label:'本条具体使用方式',children:u.method},
                    {key:'output',label:'输出与系统入口',children:<>{t.outputs} · <a href={t.route}>{t.screen}</a></>},
                    {key:'hash',label:'本版代码指纹',children:<Typography.Text style={{wordBreak:'break-all'}}>{t.sha256}</Typography.Text>},
                  ]}/>
                  <Table rowKey="name" size="small" pagination={{pageSize:5,showSizeChanger:false}} dataSource={t.functions} columns={[{title:'实际函数／代码行',render:(_,f)=>`${f.name}（${f.line}—${f.end_line}）`},{title:'函数职责（源码说明）',dataIndex:'purpose'}]}/>
                </>}))}/>
<Alert type="warning" message="适用边界／人工核查" description={u.boundary}/><Typography.Text type="secondary">实现模块：{u.paths.join('、')}</Typography.Text>
                {u.article_anchor&&<><Button size="small" onClick={()=>select(selected,'preview',u.article_anchor!.page)}>定位原文{u.article_anchor.label} · 第{u.article_anchor.page}页</Button><Typography.Paragraph style={{whiteSpace:'pre-wrap',margin:0}} ellipsis={{rows:3,expandable:true,symbol:'展开原文摘录'}}>原文检索摘录（须核原文）：{u.article_anchor.snippet}</Typography.Paragraph></>}
              </Space></List.Item>}/>
            </>},
            {key:'relations',label:`文件关系（${current.relations.length}）`,children:<>
              <Alert showIcon type="info" message={current.organization.family} description={current.organization.note}/>
              <p>本入口性质：{current.organization.role}。一个文件可以有多个官方入口；共同主题不表示法律上下位关系。</p>
              <List locale={{emptyText:'本项未登记明确主附件或修订关系；同主题文件仍可在左侧连续查阅。'}} dataSource={current.relations} renderItem={r=>{const d=data.documents.find(x=>x.id===r.document_id);return <List.Item><Space direction="vertical"><Tag>{r.direction} · {r.relationship}</Tag><Button type="link" style={{height:'auto',whiteSpace:'normal'}} onClick={()=>{if(d){setQuery('');setStandard('all');setScope('all');reveal(d)}}}>{d?.title || r.document_id}</Button></Space></List.Item>}}/>
            </>},
            {key:'details',label:'效力与适用范围',children:<Descriptions bordered column={1} size="small" items={[
              {key:'standard',label:'准则适用',children:current.standards.map(s=>standards[s]).join('、')},
              {key:'area',label:'地域与行业',children:`${current.jurisdiction} / ${current.industry}`},
              {key:'nature',label:'文件性质',children:current.source_nature},
              {key:'status',label:'效力提示',children:current.status},
              {key:'date',label:'起止时间',children:`${current.effective_from||'按原文/分批执行核对'} — ${current.effective_until||'未登记终止日，不代表永久有效'}`},
              {key:'verification',label:'核对状态',children:current.verification},
              {key:'archive',label:'原文留存',children:current.archive?`${current.archive.kind} · ${current.archive.pages}页 · ${current.archive.description}`:current.archive_resolution?.state==='technical_identifier'?<Space direction="vertical"><span>{current.archive_resolution.reason}</span>{current.archive_resolution.related_document_ids?.map(id=>{const related=data.documents.find(d=>d.id===id);return related&&<Button key={id} size="small" onClick={()=>{setQuery('');setStandard('all');setScope('all');reveal(related)}}>查看关联标准：{related.title}</Button>})}{current.archive_resolution.source_assets?.map(asset=><Space key={asset.file_url} wrap><span>{asset.title}</span><a href={asset.official_url} target="_blank" rel="noreferrer">官方来源</a><a href={asset.file_url} download>下载留存附件</a></Space>)}</Space>:`未完成本地留存；${current.retrieval?.reason||'须访问官方原文核对'}`},
              {key:'hash',label:'文件指纹',children:<Typography.Text style={{wordBreak:'break-all'}} copyable={!!current.archive}>{current.archive?.sha256||'暂无本地PDF哈希'}</Typography.Text>}
            ]}/>},
            {key:'sources',label:`代码／历史引用（${current.locations.length}）`,children:<><Alert type="info" message="代码引用和历史讨论分开标示；下列路径和行号仅表示文字引用的位置：当前代码可能提供算法、资料链接或常量；历史文档是当时设计/验收记录，不证明现在仍执行。请在“条文与算法”查看输入、具体使用方式、输出和实际函数，不按引用次数判断法律数量。"/><Table rowKey={r=>`${r.path}:${r.line}`} size="small" pagination={{pageSize:8,showSizeChanger:false}} dataSource={current.locations} columns={[{title:'位置',render:(_,r)=><span style={{wordBreak:'break-all'}}>{r.path}:{r.line}</span>},{title:'类型',render:(_,r)=>r.kind==='runtime'?'当前代码引用':'历史文档引用'}]}/></>},
            {key:'preview',label:'原文预览',children:current.archive?<><Space><Button disabled={page<=1} onClick={()=>setPage(p=>p-1)}>上一页</Button><span>第{page}页 / {current.archive.pages}页</span><Button disabled={page>=current.archive.pages} onClick={()=>setPage(p=>p+1)}>下一页</Button></Space><p>{current.archive.kind}，页码为本文件页码；网页排印页码不冒充法定原PDF页码。</p><iframe key={`${current.id}:${page}`} title={`${current.title}原文预览`} src={`${current.archive.pdf_url}#page=${Math.min(page,current.archive.pages)}`} style={{width:'100%',height:'68vh',border:'1px solid #ddd'}}/></>:current.archive_resolution?.state==='technical_identifier'?<Alert type="info" message="此项是技术标识，不存在法规原文PDF" description={current.archive_resolution.reason}/>:<Alert type="warning" message="本文件尚未留存可核验PDF" description={<span>保留真实访问失败原因；请使用上方官方原文链接。不会以错误页或AI摘要冒充原文。</span>}/>}
          ]}/>
        </Card>}
      </div>
    </div>
    <Typography.Text type="secondary" style={{wordBreak:'break-all'}}>目录版本 {data.version} · 清单SHA-256 {data.manifest_sha256}</Typography.Text>
    <Modal title="算法实现与依据覆盖核查" open={modulesOpen} onCancel={()=>setModulesOpen(false)} footer={<Button onClick={()=>setModulesOpen(false)}>关闭</Button>} width={1000}>
      <Alert type="warning" message={`${data.summary.modules}个业务模块，${data.summary.pending_modules}个尚无专项条文映射`} description="有映射也不等于全量法律覆盖。正则、相似度、工作流和数值容差通常属于工程判断；不能给这些阈值编造法定条文。展开查看实际函数及文件指纹。"/>
      <Input.Search aria-label="检索算法模块" placeholder="模块或函数名" value={moduleQuery} onChange={e=>setModuleQuery(e.target.value)} style={{margin:'12px 0'}}/>
      <Table rowKey="path" size="small" pagination={{pageSize:8,showSizeChanger:false}} dataSource={data.modules.filter(m=>JSON.stringify(m).toLowerCase().includes(moduleQuery.toLowerCase()))} expandable={{expandedRowRender:m=><><p>文件SHA-256：{m.sha256}</p><p>{m.symbols.map(s=>`${s.name}:${s.line}`).join('、')}</p></>}} columns={[
        {title:'实现模块',dataIndex:'path',render:v=><span style={{wordBreak:'break-all'}}>{v}</span>},
        {title:'核查状态',dataIndex:'status'},
        {title:'条文入口',render:(_,m)=><Space wrap>{m.usage_indices.map(i=>{const u=data.usages[i];return u&&<Button key={i} size="small" style={{height:'auto',whiteSpace:'normal'}} onClick={()=>{const d=data.documents.find(x=>x.id===u.document_id);if(d){setQuery('');setStandard('all');setScope('all');reveal(d);setUsagePage(Math.floor(d.usages.findIndex(x=>x.id===u.id)/4)+1);setModulesOpen(false)}}}>{u.title} · {u.clause}</Button>})}</Space>}
      ]}/>
    </Modal>
    <Modal title="默认制证规则与原文依据" open={presetsOpen} onCancel={()=>setPresetsOpen(false)} footer={<Button onClick={()=>setPresetsOpen(false)}>关闭</Button>} width={1000}>
      <Alert type="info" message="系统模板是依据原则和常见业务归纳的起始方案，不是法规原文逐字规定的分录" description="企业自行调整的规则仍在默认与例外版本查看；此清单只包括随当前发行版提供的默认模板。"/>
      <Input.Search aria-label="检索默认制证规则依据" placeholder="规则名称、业务、代码或依据" value={presetQuery} onChange={e=>setPresetQuery(e.target.value)} style={{margin:'12px 0'}}/>
      <Table rowKey="code" size="small" pagination={{pageSize:6,showSizeChanger:false}} dataSource={data.presets.filter(p=>JSON.stringify(p).toLowerCase().includes(presetQuery.toLowerCase()))} expandable={{expandedRowRender:p=><><p>规则判断：{p.rationale}</p><p>必要原件：{p.required_evidence}</p><p>来源及边界：{p.source_note} {p.boundary}</p></>}} columns={[
        {title:'默认规则',render:(_,p)=><>{p.name}<div><Typography.Text type="secondary">{p.code}</Typography.Text></div></>},
        {title:'适用准则',render:(_,p)=>standards[p.standard]},
        {title:'原文入口',render:(_,p)=><Space wrap>{p.references.map((r,i)=><Button key={i} size="small" style={{height:'auto',whiteSpace:'normal'}} onClick={()=>{const d=data.documents.find(x=>x.id===r.document_id);if(d){setQuery('');setStandard('all');setScope('all');select(d.id,r.page&&d.archive?'preview':'usages',r.page||1);setUsagePage(1);setPresetsOpen(false)}}}>{r.label}{r.page?` · 第${r.page}页`:''}</Button>)}</Space>}
      ]}/>
    </Modal>
  </Space>
}
