import {createContext,useContext,useMemo,useState} from 'react'
import {Alert,Button,Checkbox,Collapse,Input,Pagination,Select,Space,Typography} from 'antd'

type Schema=Record<string,any>
const labels:Record<string,string>={scope:'监管主体范围',insurance_type:'保险业务类型',organization_type:'保险机构组织形式',column:'数据列',parent:'母公司口径',solo:'法人单体',approved_consolidated:'经核定的监管并表',mutual:'相互保险组织',first:'第一档',second:'第二档',third:'第三档',brokerage:'证券经纪',underwriting:'承销与保荐',proprietary:'证券自营',asset_management:'证券资产管理',other:'其他',issued_GMM_nonparticipating:'非直接参与分红签发合同一般模型',paa:'保费分配法',vfa:'浮动收费法',poci:'购入或源生信用减值',stage3:'第三阶段回收现金短缺',year:'年度',kind:'测算方式',currency:'币种',unit:'金额单位',measurement_date:'计量日',basis:'判断依据',source_ref:'来源编号',complete:'资料已核实完整',scenarios:'情景',probability:'情景概率',weight:'权重',cashflows:'现金流',cash_flows:'现金流',amount:'金额',date:'日期',rate:'利率',discount_rate:'折现率',discount_curve:'贴现曲线',curve:'曲线',points:'曲线节点',periods:'期间',period:'期间',name:'名称',id:'标识',term:'期限',tenor:'期限',maturity:'到期日',opening:'期初',closing:'期末',current:'本期',comparative:'比较期',insurance:'保险计量',ecl:'预期信用损失',dcf:'现金流估值',life_cohort:'生命队列现金流投影',insurance_initial:'保险初始计量',insurance_csm:'合同服务边际摊销',pd:'违约概率',lgd:'违约损失率',ead:'违约风险敞口',stage:'风险阶段',stages:'风险阶段',exposure:'风险敞口',recovery:'可收回额',risk_adjustment:'非金融风险调整',coverage_units:'覆盖单位',csm:'合同服务边际',csm_opening:'期初合同服务边际',csm_new:'新增服务边际',csm_interest:'服务边际利息',csm_closing:'期末合同服务边际',csm_release:'本期摊销',cashflow:'现金流',premium:'保费',claims:'赔款',expenses:'费用',assumptions:'假设',evidence:'证据',model:'模型',sector:'适用行业',form:'表单',form_id:'表单版本',values:'数值',facts:'数值及证据',adjustments:'审慎调整',not_applicable:'不适用',notes:'说明',description:'说明',confirmed:'已核实',reviewed:'已核验',insurance_group:'保险合同组',bank:'银行',securities:'证券',liabilities:'负债',assets:'资产',equity:'权益',tax_rate:'税率',effective_interest_rate:'原实际利率',annual_rate:'年利率',source:'来源',valuation:'估值',property:'财产保险',life:'人身保险',reinsurance:'再保险',unconfirmed:'待核实',company:'保险公司法人',group:'保险集团',book:'账面余额',adjustment:'有符号非认可调整',recognized:'认可金额',value:'数值',regulatory:'监管核验',yuan:'元',ten_thousand_yuan:'万元',CNY_yuan:'人民币元',equity_cost:'权益证券成本集中度',equity_market:'权益证券市值集中度',nonequity_scale:'非权益证券集中度',managed_plan:'集合资管计划集中度',single_client:'单一融资客户集中度',collateral_stock:'担保股票集中度',report_date:'报告日',reporting_date:'报告日',reporting_currency:'列报币种',base:'基础值',opening_balance:'期初余额',closing_balance:'期末余额'}
const Names=createContext<Record<string,string>>({})
const enumLabel=(value:any)=>typeof value==='boolean'?(value?'是':'否'):labels[String(value)]||String(value)
const fieldLabel=(key:string,schema:Schema)=>schema.title&&/[\u4e00-\u9fff]/.test(schema.title)?schema.title:labels[key]||schema.title||key
function resolve(schema:Schema,root:Schema):Schema{
 if(schema.$ref){const parts=schema.$ref.split('/').slice(1);let found:any=root;for(const part of parts)found=found?.[part.replace(/~1/g,'/').replace(/~0/g,'~')];return {...found,...Object.fromEntries(Object.entries(schema).filter(([k])=>k!=='$ref'))}}
 return schema
}
function concrete(schema:Schema,root:Schema,value:any):Schema{
 const resolved=resolve(schema,root)
 if(resolved.anyOf||resolved.oneOf){const choices=(resolved.anyOf||resolved.oneOf).map((item:Schema)=>resolve(item,root)).filter((item:Schema)=>item.type!=='null');const selected=choices.find((item:Schema)=>item.type==='object'&&value&&typeof value==='object'&&!Array.isArray(value))||choices.find((item:Schema)=>item.type==='array'&&Array.isArray(value))||choices.find((item:Schema)=>item.type==='string')||choices[0]||{};return {...selected,...Object.fromEntries(Object.entries(resolved).filter(([key])=>!['anyOf','oneOf'].includes(key)))}}
 return resolved
}
function seed(schema:Schema,root:Schema):any{
 const s=concrete(schema,root,undefined)
 if(s.default!==undefined&&s.default!==null)return structuredClone(s.default)
 if(s.type==='object'||s.properties){const value:Record<string,any>={};for(const [key,raw] of Object.entries(s.properties||{})){const field=resolve(raw as Schema,root);if(field.default!==undefined&&field.default!==null)value[key]=structuredClone(field.default)}return value}
 if(s.type==='array')return []
 return null
}
function FieldEditor({schema,root,value,onChange,path,depth=0}:{schema:Schema;root:Schema;value:any;onChange:(value:any)=>void;path:string;depth?:number}){
 const names=useContext(Names)
 const [page,setPage]=useState(1);const [filter,setFilter]=useState('');const [entryKey,setEntryKey]=useState('')
 const s=concrete(schema,root,value),nullable=resolve(schema,root).anyOf?.some((item:Schema)=>item.type==='null')
 if(depth>9)return <Alert type="warning" message="层级较深，请使用结构化资料导入"/>
 if(s.enum||s.const!==undefined)return <Select aria-label={path} allowClear showSearch optionFilterProp="label" style={{minWidth:200}} value={value??undefined} onChange={v=>onChange(v??null)} options={(s.enum||[s.const]).map((v:any)=>({value:v,label:names[String(v)]||enumLabel(v)}))} popupRender={menu=><div onMouseDown={event=>event.stopPropagation()}>{menu}</div>}/>
 if(s.type==='boolean')return <Checkbox aria-label={path} checked={value===true} onChange={event=>onChange(event.target.checked)}>确认（仅在有实际依据时勾选）</Checkbox>
 if(s.type==='array'){
  const rows=Array.isArray(value)?value:[]
  const title=(row:any,index:number)=>row&&names[row.key]?names[row.key]:row&&names[row.table+'.'+row.line]?`${row.table} ${names[row.table+'.'+row.line]}（${labels[row.column]||row.column}）`:row&&row.table&&row.cell?`${names[row.table]||row.table} ${row.cell}`:row?.ident||row?.key||`第${index+1}项`
  const found=rows.map((row:any,index:number)=>({row,index,title:title(row,index)})).filter((entry:any)=>!filter||(entry.title+' '+JSON.stringify(entry.row)).toLocaleLowerCase().includes(filter.toLocaleLowerCase()))
  const selectedPage=Math.min(page,Math.max(1,Math.ceil(found.length/12)))
  const visible=found.slice((selectedPage-1)*12,selectedPage*12)
  return <Space direction="vertical" style={{width:'100%'}}>
   {rows.length>12&&<><Input aria-label={path+'查找明细'} placeholder="按项目、编号或来源查找，编辑仍对应原行" value={filter} onChange={event=>{setFilter(event.target.value);setPage(1)}}/><Typography.Text type="secondary">共{rows.length}项，当前匹配{found.length}项</Typography.Text></>}
   <Collapse items={visible.map(({row,index,title}:any)=>({key:String(index),label:title,children:<Space direction="vertical" style={{width:'100%'}}><FieldEditor schema={s.items||{}} root={root} value={row} path={`${path}第${index+1}项`} depth={depth+1} onChange={v=>onChange(rows.map((item:any,i:number)=>i===index?v:item))}/><Button danger onClick={()=>onChange(rows.filter((_:any,i:number)=>i!==index))}>移除此项</Button></Space>}))}/>
   {found.length>12&&<Pagination simple current={selectedPage} pageSize={12} total={found.length} onChange={setPage}/>}
   <Button disabled={rows.length>=(s.maxItems||500)} onClick={()=>{onChange([...rows,seed(s.items||{},root)]);setFilter('');setPage(Math.floor(rows.length/12)+1)}}>新增{path.split(' / ').slice(-1)[0]}</Button>
  </Space>
 }

 if(s.type==='object'||s.properties){
  if(nullable&&value==null)return <Button onClick={()=>onChange(seed(s,root))}>填写{path.split(' / ').slice(-1)[0]}</Button>
  const data=value&&typeof value==='object'?value:{}
  if(!s.properties){const supplied=s['x-key-labels']||{};const keys=Object.keys(data);return <Space direction="vertical" style={{width:'100%'}}>
   {keys.map(key=><Space key={key} align="start"><Typography.Text>{supplied[key]||names[key]||labels[key]||key}</Typography.Text><FieldEditor schema={typeof s.additionalProperties==='object'?s.additionalProperties:{type:'string'}} root={root} value={data[key]} path={path+' / '+(supplied[key]||names[key]||labels[key]||key)} depth={depth+1} onChange={v=>onChange(Object.fromEntries(Object.entries({...data,[key]:v}).filter(([,value])=>value!==undefined)))}/><Button danger onClick={()=>onChange(Object.fromEntries(Object.entries(data).filter(([k])=>k!==key)))}>移除此项</Button></Space>)}
   <Space>{Object.keys(supplied).length?<Select aria-label={path+'新增项目'} style={{minWidth:200}} value={entryKey||undefined} options={Object.entries(supplied).filter(([key])=>!keys.includes(key)).map(([value,label])=>({value,label:String(label)}))} onChange={setEntryKey}/>:<Input aria-label={path+'新增项目'} placeholder="项目编号或名称" value={entryKey} onChange={event=>setEntryKey(event.target.value)}/>}<Button disabled={!entryKey.trim()||keys.includes(entryKey.trim())||['__proto__','constructor','prototype'].includes(entryKey.trim())} onClick={()=>{onChange(Object.fromEntries([...Object.entries(data),[entryKey.trim(),null]]));setEntryKey('')}}>增加实际项目</Button></Space>
  </Space>}

  const catalogFields=['asset_category','bank_type','bank_capital_ratio','rating','modified_duration','characteristic_sum','characteristic_source_ref','default_rule_applicability_confirmed'];const customFields=['factor','factor_effective_from','factor_source_ref'];const factorForm=!!s.properties.factor_mode&&!!s.properties.asset_category;return <Space direction="vertical" style={{width:'100%'}}>{Object.entries(s.properties).filter(([key])=>!factorForm||!(data.factor_mode==='catalog'?customFields:catalogFields).includes(key)).map(([key,raw])=>{
   const item={...raw as Schema};if(key==='line'&&data.table){const entries=Object.entries(names).filter(([code])=>code.startsWith(data.table+'.'));if(entries.length)item.enum=entries.map(([code])=>code.slice(data.table.length+1))}const label=fieldLabel(key,resolve(item,root)),required=s.required?.includes(key)
   return <div key={key} style={{width:'100%',padding:'6px 0'}}><Typography.Text strong>{label}{required?' *':''}</Typography.Text>{item.description&&<div><Typography.Text type="secondary">{item.description}</Typography.Text></div>}
    <div style={{marginTop:4}}><Names.Provider value={key==='line'&&data.table?{...names,...Object.fromEntries(Object.entries(names).filter(([code])=>code.startsWith(data.table+'.')).map(([code,label])=>[code.slice(data.table.length+1),label]))}:names}><FieldEditor schema={item} root={root} value={data[key]} path={`${path} / ${label}`} depth={depth+1} onChange={v=>{const next={...data};if(factorForm&&key==='factor_mode'&&v!==data.factor_mode)for(const hidden of v==='catalog'?customFields:catalogFields){const definition=resolve(s.properties[hidden]||{},root);if(definition.default!==undefined)next[hidden]=structuredClone(definition.default);else delete next[hidden]}if(v===undefined)delete next[key];else next[key]=v;if(key!=='complete'&&Object.prototype.hasOwnProperty.call(data,'complete'))next.complete=false;if(key!=='scope_complete'&&Object.prototype.hasOwnProperty.call(data,'scope_complete'))next.scope_complete=false;onChange(next)}}/></Names.Provider></div></div>
  })}{nullable&&<Button onClick={()=>onChange(null)}>暂不填写此组资料</Button>}</Space>
 }
 const numeric=s.type==='number'||s.type==='integer'
 return <Input aria-label={path} value={value??''} placeholder={s.format==='date'?'YYYY-MM-DD':numeric?'输入实际数值；未知请留空':s.description||'填写实际资料'} onChange={event=>{const text=event.target.value;if(!text){onChange(nullable?null:undefined);return}onChange(numeric&&s.type==='integer'&&/^[-+]?\d+$/.test(text)?Number(text):text)}}/>
}
export default function StructuredEvidenceEditor({schema,value,onChange,fieldLabels={},enumLabels={}}:{schema:Schema;value:any;onChange:(value:any)=>void;fieldLabels?:Record<string,string>;enumLabels?:Record<string,string>}){
 const prepared=useMemo(()=>{const result=structuredClone(schema);if(result.properties?.expected_risk_totals)result.properties.expected_risk_totals['x-key-labels']={market:'市场风险',credit:'信用风险',insurance:'保险风险'};if(result.$defs?.Fact?.properties?.key&&Object.keys(fieldLabels).length)result.$defs.Fact.properties.key.enum=Object.keys(fieldLabels);return result},[schema,fieldLabels])
 const [advanced,setAdvanced]=useState(false);const [raw,setRaw]=useState('');const [error,setError]=useState('')
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert showIcon type="info" message="按实际资料补充参数，系统不代填未知假设" description="小数按原值保存；概率、利率的单位及适用期以字段说明为准。编辑后点击保存修订再查看重新计算结果，保存不会自动确认资料完整。"/>
  <Names.Provider value={{...fieldLabels,...enumLabels}}><FieldEditor schema={prepared} root={prepared} value={value} onChange={onChange} path="测算资料"/></Names.Provider>
  <Button onClick={()=>{setAdvanced(!advanced);setRaw(JSON.stringify(value,null,2));setError('')}}>{advanced?'收起结构化资料编辑':'高级：编辑完整结构化资料'}</Button>
  {advanced&&<><Input.TextArea aria-label="完整结构化测算资料" rows={12} value={raw} onChange={event=>setRaw(event.target.value)}/><Button onClick={()=>{try{const parsed=JSON.parse(raw);if(!parsed||typeof parsed!=='object'||Array.isArray(parsed))throw new Error('须输入JSON对象');onChange(parsed);setError('')}catch{setError('格式不正确，请输入完整JSON对象')}}}>应用到当前未保存资料</Button>{error&&<Alert type="error" message={error}/>}</>}
 </Space>
}
