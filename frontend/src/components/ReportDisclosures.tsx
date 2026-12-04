import {useEffect,useState} from 'react'
import {Alert,Button,Card,Input,InputNumber,List,Select,Space,Table,Tag,message} from 'antd'
import {http} from '../api'

type Fact={key:string;label:string;value:any;status:string;source:string;kind:string;required:boolean;basis?:string;editable?:boolean}
type Draft={year:number;can_edit:boolean;balance_convention:string;eps?:{basic:string|null;diluted:string|null};facts:Fact[];pending:{key:string;label:string;reason:string}[];numeric_notes:any[];equity:{columns:string[];rows:any[];unclassified:any[];checks:any};tax_depreciation_checks:any[];data_complete:boolean;can_confirm:boolean}
const has=(object:object,key:string)=>Object.prototype.hasOwnProperty.call(object,key)

export default function ReportDisclosures({year}:{year:number}) {
 const [data,setData]=useState<Draft>();const [error,setError]=useState(false);const [busy,setBusy]=useState(false)
 const [edits,setEdits]=useState<Record<string,any>>({});const [basis,setBasis]=useState('');const [all,setAll]=useState(false)
 const load=async()=>{try{setData((await http.get('/reports/disclosures',{params:{year}})).data);setError(false)}catch{setError(true)}}
 useEffect(()=>{setData(undefined);setEdits({});void load()},[year])
 const set=(f:Fact,value:any)=>setEdits(old=>({...old,[f.key]:value}))
 async function save(){
  if(!basis.trim()){message.warning('请填写本次调整的事实依据');return}
  setBusy(true)
  try{const response=await http.put<Draft>('/reports/disclosures',{facts:Object.entries(edits).map(([key,value])=>({key,value,status:'confirmed',basis}))},{params:{year}});setData(response.data);setError(false);setEdits({});message.success('披露事实已保存，数值和例外已重新核对')}
  catch(e:any){message.error(typeof e.response?.data?.detail==='string'?e.response.data.detail:'事实未保存，请检查填写内容及管理员权限')}
  finally{setBusy(false)}
 }
 if(error)return <Alert type="error" message="披露底稿读取失败" action={<Button onClick={load}>重新读取</Button>}/>
 if(!data)return <Card loading title="数值附注与集中例外"/>
 const facts=data.facts.filter(f=>all||f.required||has(edits,f.key))
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert showIcon type={data.can_confirm?'success':'warning'} message={data.can_confirm?'披露事实已具备核对条件':'请集中核对披露事实与来源'} description="账内金额自动生成，缺失的业务事实保留待核对。税务折旧仅用于差异核验，不能直接代替财务折旧。底稿完整性不等于已经批准对外报送。"/>
  {!!data.pending.length&&<Card title="集中待核对事项" size="small"><List size="small" pagination={{pageSize:6}} dataSource={data.pending} renderItem={p=><List.Item><List.Item.Meta title={p.label} description={p.reason}/></List.Item>}/></Card>}
  <Card title={`${year}年披露事实`} extra={<Button onClick={()=>setAll(!all)}>{all?'只看必要事实':'查看全部事实'}</Button>}>
   <Table rowKey="key" size="small" dataSource={facts} pagination={{pageSize:8}} columns={[
    {title:'事实与状态',render:(_,f:Fact)=><><b>{f.label}</b><br/><Tag>{({derived:'自动取数',confirmed:'已确认',not_applicable:'不适用',pending:'待核对'} as Record<string,string>)[f.status]||f.status}</Tag><div>{f.source}</div></>},
    {title:'内容',render:(_,f:Fact)=>{
     const value=has(edits,f.key)?edits[f.key]:f.value
     if(!data.can_edit||f.editable===false)return value===true?'是':value===false?'否':String(value??'待提供')
     if(f.kind==='boolean')return <Select
      aria-label={f.label}
      style={{width:150}}
      allowClear
      value={value===true?'yes':value===false?'no':undefined}
      options={[{value:'yes',label:'是'},{value:'no',label:'否'}]}
      // Options already prevent mousedown from moving focus. Prevent rc-select
      // from scheduling another focus change after the operator moves on.
      popupRender={menu=><div onMouseDown={event=>event.stopPropagation()}>{menu}</div>}
      onChange={v=>set(f,v===undefined?null:v==='yes')}
     />
     if(f.kind==='decimal')return <InputNumber aria-label={f.label} stringMode value={value} onChange={v=>set(f,v)}/>
     return <Input.TextArea aria-label={f.label} value={value??''} rows={2} onChange={e=>set(f,e.target.value)}/>
    }},
   ]}/>
   <Input.TextArea aria-label="本次披露调整依据" placeholder="填写本次事实确认或调整的依据，可引用合同、台账或管理层确认记录" value={basis} onChange={e=>setBasis(e.target.value)}/>
   <Button style={{marginTop:8}} type="primary" loading={busy} disabled={!data.can_edit||!Object.keys(edits).length} onClick={save}>保存本次事实并重新核验</Button>
  </Card>
  <Card title="账内数值附注"><p>{data.balance_convention}</p><Table rowKey="account_id" size="small" scroll={{x:900}} dataSource={data.numeric_notes} pagination={{pageSize:12}} columns={[
   {title:'科目',render:(_,r:any)=>r.code+' '+r.name},{title:'期初',dataIndex:'opening'},{title:'本期借方',dataIndex:'debit'},
   {title:'本期贷方',dataIndex:'credit'},{title:'期末',dataIndex:'closing'},
   {title:'来源',render:(_,r:any)=><details><summary>凭证分录</summary>{r.sources?.map((s:any)=><div key={s.entry_id}><a href={'/vouchers/'+s.voucher_id} target="_blank" rel="noreferrer">{s.voucher_no}</a></div>)}</details>},
  ]}/></Card>
  <Card title="所有者权益变动矩阵"><Table rowKey="key" size="small" scroll={{x:1400}} dataSource={data.equity.rows} pagination={false}
   columns={[{title:'变动项目',dataIndex:'label',fixed:'left' as const},...data.equity.columns.map(c=>({title:c,render:(_:unknown,r:any)=>r.cells[c]??'待核对'}))]}/>
   {!!data.equity.unclassified.length&&<Alert type="warning" message={`有${data.equity.unclassified.length}项权益变动尚未唯一分类，请核对来源后补充事实。`}/>}</Card>
  {data.eps?.basic!=null&&<Card title="适用每股收益计算"><p>基本每股收益 {data.eps.basic}，稀释每股收益 {data.eps.diluted??'待核对'}。按已核定利润和加权股数计算，潜在股份的反稀释性仍须核对。</p></Card>}
  {!!data.tax_depreciation_checks.length&&<Card title="账税折旧交叉核验"><Table rowKey={(_,i)=>String(i)} size="small" dataSource={data.tax_depreciation_checks} columns={[
   {title:'项目',dataIndex:'label'},{title:'账面金额',dataIndex:'book_amount'},{title:'税务金额',dataIndex:'tax_amount'},
   {title:'差额',dataIndex:'difference'},{title:'核验说明',dataIndex:'status'},{title:'来源',dataIndex:'source'},
  ]}/></Card>}
 </Space>
}
