import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Collapse,Input,Select,Space,Table,Tabs,message} from 'antd'
import {http} from '../api'

const popup=(menu:any)=><div onMouseDown={event=>event.stopPropagation()}>{menu}</div>
const riskNames:Record<string,string>={credit:'信用风险',liquidity:'流动性风险',market:'市场风险',fair_value:'公允价值',impairment:'减值依据'}
export default function SectorEvidenceEditor({value,onChange,year}:{value:any;onChange:(update:any)=>void;year:number}){
 const [forms,setForms]=useState<any>();const [failed,setFailed]=useState(false)
 useEffect(()=>{http.get('/reports/sector/statements/template',{params:{year}}).then(r=>setForms(r.data.forms)).catch(()=>setFailed(true))},[year])
 function period(key:string,change:any){onChange((old:any)=>({...old,[key]:{...old[key],...change,complete:false}}))}
 function group(key:string,index:number,patch:any){onChange((old:any)=>{const list=[...(old[key].insurance_groups||[])];list[index]={...list[index],...patch,complete:false};return {...old,[key]:{...old[key],insurance_groups:list,complete:false}}})}
 function credit(key:string,patch:any){onChange((old:any)=>({...old,[key]:{...old[key],credit_loss:{...old[key].credit_loss,...patch,complete:false},complete:false}}))}
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert type="info" message="只补充系统缺少的金融证据，已有账内金额不会被覆盖" description="空白金额保持未知。合同组与贷款可先保存草稿，确认完整后才核验；模型不估计死亡率、折现率或前瞻信用参数。现金、权益和OCI/EPS复杂资料仍可按下载说明导入。"/>
  {failed&&<Alert type="warning" message="补充表单说明读取失败，已保存输入仍保留"/>}
  <Tabs items={['current','comparative'].map(key=>{
   const data=value[key]
   if(!data)return {key,label:key==='current'?'本期':'比较期',children:<p>缺少本期资料。</p>}
   return {key,label:key==='current'?'本期':'比较期',children:<Space direction="vertical" style={{width:'100%'}}>
    <Input aria-label={key+'金融期间依据'} value={data.basis||''} placeholder="本期全年明细与完整范围的核验来源" onChange={e=>period(key,{basis:e.target.value})}/>
    <Table rowKey="item" size="small" dataSource={data.line_facts||[]} pagination={{pageSize:8}} columns={[
     {title:'缺失项目',dataIndex:'item'},
     {title:'补充金额',render:(_:any,row:any)=><Input aria-label={key+row.item+'金额'} value={row.value??''} placeholder="未知留空" onChange={e=>{const facts=[...data.line_facts];const absolute=facts.findIndex((f:any)=>f.item===row.item);facts[absolute]={...row,value:e.target.value||null,status:e.target.value?'confirmed':row.status,complete:false};period(key,{line_facts:facts})}}/>},
     {title:'口径',render:(_:any,row:any)=><Select popupRender={popup} value={row.status} style={{width:140}} options={[{value:'confirmed',label:'补充实际金额'},{value:'not_applicable',label:'实际不适用'}]} onChange={status=>{const facts=data.line_facts.map((f:any)=>f.item===row.item?{...f,status,value:status==='not_applicable'?null:f.value,complete:false}:f);period(key,{line_facts:facts})}}/>},
     {title:'依据',render:(_:any,row:any)=><Input value={row.basis} placeholder="实际依据" onChange={e=>period(key,{line_facts:data.line_facts.map((f:any)=>f.item===row.item?{...f,basis:e.target.value,complete:false}:f)})}/>},
     {title:'已核验',render:(_:any,row:any)=><Checkbox checked={row.complete} onChange={e=>period(key,{line_facts:data.line_facts.map((f:any)=>f.item===row.item?{...f,complete:e.target.checked}:f)})}/>},
    ]}/>
    <Collapse items={[
     {key:'risk',label:'信用、流动性、市场、公允价值及减值依据',children:<Space direction="vertical" style={{width:'100%'}}>{Object.entries(riskNames).map(([risk,label])=>{
      const existing=(data.risks||[]).find((r:any)=>r.key===risk)
      const update=(patch:any)=>period(key,{risks:[...(data.risks||[]).filter((r:any)=>r.key!==risk),{key:risk,conclusion:'',basis:'',complete:false,...existing,...patch}]})
      return <Card key={risk} size="small" title={label}><Input.TextArea aria-label={key+label+'结论'} rows={2} value={existing?.conclusion||''} placeholder="实际风险敞口、敏感性或不适用结论" onChange={e=>update({conclusion:e.target.value,complete:false})}/><Input aria-label={key+label+'来源'} value={existing?.basis||''} placeholder="实际风险/估值/模型底稿来源" onChange={e=>update({basis:e.target.value,complete:false})}/><Checkbox checked={existing?.complete===true} onChange={e=>update({complete:e.target.checked})}>已核实该项完整</Checkbox></Card>
     })}</Space>},
     {key:'insurance',label:'保险及再保险合同组与滚动核验',children:<Space direction="vertical" style={{width:'100%'}}>
      {forms?.insurance_groups&&<><p>{forms.insurance_groups.guidance}</p><Button onClick={()=>period(key,{insurance_groups:[...(data.insurance_groups||[]),structuredClone(forms.insurance_groups.blank)]})}>新增待核实合同组</Button></>}
      {(data.insurance_groups||[]).map((item:any,index:number)=><Card size="small" key={index} title={`合同组${index+1}：${item.group_id||'待填写'}`}>
       <Space wrap>{Object.entries(forms?.insurance_groups.identity_fields||{}).map(([field,text])=>forms.insurance_groups.choices[field]?
        <Select key={field} aria-label={key+'合同组'+index+field} popupRender={popup} style={{width:180}} placeholder={String(text)} value={item[field]||undefined} options={forms.insurance_groups.choices[field]} onChange={selected=>group(key,index,{[field]:selected})}/>:
        <Input key={field} aria-label={key+'合同组'+index+field} placeholder={String(text)} value={item[field]||''} onChange={e=>group(key,index,{[field]:e.target.value})}/>)}</Space>
       <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(180px,1fr))',gap:8,marginTop:8}}>{(forms?.insurance_groups.numbers||[]).filter((field:any)=>!field.reinsurance_only||item.kind==='reinsurance').filter((field:any)=>!item.method||field.required_for.includes(item.method)||field.reinsurance_only).map((field:any)=><label key={field.key}>{field.label}<Input aria-label={key+'合同组'+index+field.label} placeholder="未知留空" value={item[field.key]??''} onChange={e=>group(key,index,{[field.key]:e.target.value||null})}/></label>)}</div>
       {Object.entries(forms?.insurance_groups.conditional_fields||{}).map(([field,text])=><label key={field}>{String(text)}<Input value={item[field]??''} onChange={e=>group(key,index,{[field]:field==='coverage_months'?(e.target.value?Number(e.target.value):null):field==='paa_approximation_basis'?e.target.value:e.target.value||null})}/></label>)}
       <Input aria-label={key+'合同组'+index+'依据'} value={item.basis||''} placeholder="实际精算或合同计量底稿来源" onChange={e=>group(key,index,{basis:e.target.value})}/>
       <Checkbox checked={item.complete} onChange={e=>{if(e.target.checked&&!item.basis.trim()){message.warning('请先填写实际计量来源');return}const list=[...data.insurance_groups];list[index]={...item,complete:e.target.checked};period(key,{insurance_groups:list})}}>已核实本组金额及计量依据完整</Checkbox>
      </Card>)}
      <Checkbox checked={data.insurance_scope_complete===true} onChange={e=>period(key,{insurance_scope_complete:e.target.checked})}>已核实全部合同组范围，包含保险资产及再保险组</Checkbox>
     </Space>},
     {key:'credit',label:'贷款三阶段及减值准备滚动',children:<Space direction="vertical" style={{width:'100%'}}>
      {forms?.credit_loss&&<><p>{forms.credit_loss.guidance}</p>{!data.credit_loss&&<Button onClick={()=>period(key,{credit_loss:structuredClone(forms.credit_loss.blank)})}>建立贷款证据草稿</Button>}</>}
      {data.credit_loss&&<>
       <Table rowKey="stage" pagination={false} size="small" dataSource={data.credit_loss.stages} columns={[{title:'阶段',render:(_:any,row:any)=>({1:'第一阶段',2:'第二阶段',3:'第三阶段'} as any)[row.stage]},...['gross','allowance'].map(field=>({title:field==='gross'?'风险敞口':'减值准备',render:(_:any,row:any)=><Input placeholder="未知留空" value={row[field]??''} onChange={e=>credit(key,{stages:data.credit_loss.stages.map((stage:any)=>stage.stage===row.stage?{...stage,[field]:e.target.value||null}:stage)})}/>}))]}/>
       <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(180px,1fr))',gap:8}}>{(forms?.credit_loss.numbers||[]).map((field:any)=><label key={field.key}>{field.label}<Input value={data.credit_loss[field.key]??''} onChange={e=>credit(key,{[field.key]:e.target.value||null})}/></label>)}</div>
       <Input aria-label={key+'贷款来源'} value={data.credit_loss.basis||''} placeholder="风险分类、核销与预期信用损失底稿来源" onChange={e=>credit(key,{basis:e.target.value})}/>
       <Checkbox checked={data.credit_loss.complete} onChange={e=>period(key,{credit_loss:{...data.credit_loss,complete:e.target.checked}})}>已核实三阶段及准备变动完整</Checkbox>
      </>}
     </Space>},
    ]}/>
    <Checkbox checked={data.complete===true} onChange={e=>onChange((old:any)=>({...old,[key]:{...old[key],complete:e.target.checked}}))}>本期全部补充资料及实际不适用项均已核实</Checkbox>
   </Space>}
  })}/>
 </Space>
}
