import {createContext,useContext,useMemo,useState} from 'react'
import {Alert,Button,Checkbox,Collapse,Input,Select,Space,Typography} from 'antd'

type Schema=Record<string,any>
const labels:Record<string,string>={year:'年度',kind:'测算方式',currency:'币种',unit:'金额单位',measurement_date:'计量日',basis:'判断依据',source_ref:'来源编号',complete:'资料已核实完整',scenarios:'情景',probability:'情景概率',weight:'权重',cashflows:'现金流',cash_flows:'现金流',amount:'金额',date:'日期',rate:'利率',discount_rate:'折现率',discount_curve:'贴现曲线',curve:'曲线',points:'曲线节点',periods:'期间',period:'期间',name:'名称',id:'标识',term:'期限',tenor:'期限',maturity:'到期日',opening:'期初',closing:'期末',current:'本期',comparative:'比较期',insurance:'保险计量',ecl:'预期信用损失',dcf:'现金流估值',life_cohort:'生命队列现金流投影',insurance_initial:'保险初始计量',insurance_csm:'合同服务边际摊销',pd:'违约概率',lgd:'违约损失率',ead:'违约风险敞口',stage:'风险阶段',stages:'风险阶段',exposure:'风险敞口',recovery:'可收回额',risk_adjustment:'非金融风险调整',coverage_units:'覆盖单位',csm:'合同服务边际',csm_opening:'期初合同服务边际',csm_new:'新增服务边际',csm_interest:'服务边际利息',csm_closing:'期末合同服务边际',csm_release:'本期摊销',cashflow:'现金流',premium:'保费',claims:'赔款',expenses:'费用',assumptions:'假设',evidence:'证据',model:'模型',sector:'适用行业',form:'表单',form_id:'表单版本',values:'数值',facts:'数值及证据',adjustments:'审慎调整',not_applicable:'不适用',notes:'说明',description:'说明',confirmed:'已核实',reviewed:'已核验',insurance_group:'保险合同组',bank:'银行',securities:'证券',liabilities:'负债',assets:'资产',equity:'权益',tax_rate:'税率',effective_interest_rate:'原实际利率',annual_rate:'年利率',source:'来源',valuation:'估值',property:'财产保险',life:'人身保险',reinsurance:'再保险',unconfirmed:'待核实',company:'保险公司法人',group:'保险集团',book:'账面余额',adjustment:'有符号非认可调整',recognized:'认可金额',value:'数值',regulatory:'监管核验',yuan:'元',ten_thousand_yuan:'万元',CNY_yuan:'人民币元',equity_cost:'权益证券成本集中度',equity_market:'权益证券市值集中度',nonequity_scale:'非权益证券集中度',managed_plan:'集合资管计划集中度',single_client:'单一融资客户集中度',collateral_stock:'担保股票集中度',report_date:'报告日',reporting_date:'报告日',reporting_currency:'列报币种',base:'基础值',opening_balance:'期初余额',closing_balance:'期末余额'}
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
 const s=concrete(schema,root,value),nullable=resolve(schema,root).anyOf?.some((item:Schema)=>item.type==='null')
 if(depth>9)return <Alert type="warning" message="层级较深，请使用结构化资料导入"/>
 if(s.enum||s.const!==undefined)return <Select aria-label={path} allowClear style={{minWidth:200}} value={value??undefined} onChange={v=>onChange(v??null)} options={(s.enum||[s.const]).map((v:any)=>({value:v,label:names[String(v)]||enumLabel(v)}))} popupRender={menu=><div onMouseDown={event=>event.stopPropagation()}>{menu}</div>}/>
 if(s.type==='boolean')return <Checkbox aria-label={path} checked={value===true} onChange={event=>onChange(event.target.checked)}>确认（仅在有实际依据时勾选）</Checkbox>
 if(s.type==='array'){
  const rows=Array.isArray(value)?value:[];return <Space direction="vertical" style={{width:'100%'}}>
   <Collapse items={rows.map((row:any,index:number)=>({key:String(index),label:row&&names[row.key]?names[row.key]:row&&names[row.table+'.'+row.line]?`${row.table} ${names[row.table+'.'+row.line]}（${labels[row.column]||row.column}）`:`第${index+1}项`,children:<Space direction="vertical" style={{width:'100%'}}><FieldEditor schema={s.items||{}} root={root} value={row} path={`${path}第${index+1}项`} depth={depth+1} onChange={v=>onChange(rows.map((item:any,i:number)=>i===index?v:item))}/><Button danger onClick={()=>onChange(rows.filter((_:any,i:number)=>i!==index))}>移除此项</Button></Space>}))}/>
   <Button disabled={rows.length>=(s.maxItems||500)} onClick={()=>onChange([...rows,seed(s.items||{},root)])}>新增{path.split(' / ').slice(-1)[0]}</Button>
  </Space>
 }
 if(s.type==='object'||s.properties){
  if(nullable&&value==null)return <Button onClick={()=>onChange(seed(s,root))}>填写{path.split(' / ').slice(-1)[0]}</Button>
  const data=value&&typeof value==='object'?value:{}
  if(!s.properties)return <Alert type="info" message="此处为按指定键填写的资料，请使用完整模板导入"/>
  return <Space direction="vertical" style={{width:'100%'}}>{Object.entries(s.properties).map(([key,raw])=>{
   const item={...raw as Schema};if(key==='line'&&data.table){const entries=Object.entries(names).filter(([code])=>code.startsWith(data.table+'.'));if(entries.length)item.enum=entries.map(([code])=>code.slice(data.table.length+1))}const label=fieldLabel(key,resolve(item,root)),required=s.required?.includes(key)
   return <div key={key} style={{width:'100%',padding:'6px 0'}}><Typography.Text strong>{label}{required?' *':''}</Typography.Text>{item.description&&<div><Typography.Text type="secondary">{item.description}</Typography.Text></div>}
    <div style={{marginTop:4}}><Names.Provider value={key==='line'&&data.table?{...names,...Object.fromEntries(Object.entries(names).filter(([code])=>code.startsWith(data.table+'.')).map(([code,label])=>[code.slice(data.table.length+1),label]))}:names}><FieldEditor schema={item} root={root} value={data[key]} path={`${path} / ${label}`} depth={depth+1} onChange={v=>{const next={...data};if(v===undefined)delete next[key];else next[key]=v;onChange(next)}}/></Names.Provider></div></div>
  })}{nullable&&<Button onClick={()=>onChange(null)}>暂不填写此组资料</Button>}</Space>
 }
 const numeric=s.type==='number'||s.type==='integer'
 return <Input aria-label={path} value={value??''} placeholder={s.format==='date'?'YYYY-MM-DD':numeric?'输入实际数值；未知请留空':s.description||'填写实际资料'} onChange={event=>{const text=event.target.value;if(!text){onChange(nullable?null:undefined);return}onChange(numeric&&s.type==='integer'&&/^[-+]?\d+$/.test(text)?Number(text):text)}}/>
}
export default function StructuredEvidenceEditor({schema,value,onChange,fieldLabels={}}:{schema:Schema;value:any;onChange:(value:any)=>void;fieldLabels?:Record<string,string>}){
 const prepared=useMemo(()=>{const result=structuredClone(schema);if(result.$defs?.Fact?.properties?.key&&Object.keys(fieldLabels).length)result.$defs.Fact.properties.key.enum=Object.keys(fieldLabels);return result},[schema,fieldLabels])
 const [advanced,setAdvanced]=useState(false);const [raw,setRaw]=useState('');const [error,setError]=useState('')
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert showIcon type="info" message="按实际资料补充参数，系统不代填未知假设" description="小数按原值保存；概率、利率的单位及适用期以字段说明为准。编辑后点击保存修订再查看重新计算结果，保存不会自动确认资料完整。"/>
  <Names.Provider value={fieldLabels}><FieldEditor schema={prepared} root={prepared} value={value} onChange={onChange} path="测算资料"/></Names.Provider>
  <Button onClick={()=>{setAdvanced(!advanced);setRaw(JSON.stringify(value,null,2));setError('')}}>{advanced?'收起结构化资料编辑':'高级：编辑完整结构化资料'}</Button>
  {advanced&&<><Input.TextArea aria-label="完整结构化测算资料" rows={12} value={raw} onChange={event=>setRaw(event.target.value)}/><Button onClick={()=>{try{const parsed=JSON.parse(raw);if(!parsed||typeof parsed!=='object'||Array.isArray(parsed))throw new Error('须输入JSON对象');onChange(parsed);setError('')}catch{setError('格式不正确，请输入完整JSON对象')}}}>应用到当前未保存资料</Button>{error&&<Alert type="error" message={error}/>}</>}
 </Space>
}
