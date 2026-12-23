import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Form,Input,Select,Space,Table,Tag,message} from 'antd'
import {http} from '../api'

type PricePlan = {
 code:string;name:string;amount:number;currency:string;interval:string;eligible:boolean
 price_id:string|null;mapping_current:boolean
}
type PriceMappings = {revision:number;plans:PricePlan[]}
type TaxResult = {ok:boolean;checks:{label:string;ok:boolean}[]}
const cycleNames:Record<string,string> = {month:'月付',year:'年付',manual:'非周期'}
const prefix = '/platform/payments/stripe'

export default function StripeProductSetup({sandbox,configId}:{sandbox:boolean;configId?:string}){
 const [mappings,setMappings]=useState<PriceMappings>()
 const [tax,setTax]=useState<TaxResult>()
 const [busy,setBusy]=useState(false)
 const [priceForm]=Form.useForm<{plan_code:string;price_id:string}>()
 const [taxForm]=Form.useForm()
 async function load(){const {data}=await http.get<PriceMappings>(prefix+'/price-mappings');setMappings(data)}
 useEffect(()=>{setTax(undefined);void load().catch(()=>undefined)},[configId])
 async function save(plan_code:string,price_id:string|null){
  if(!mappings)return
  setBusy(true)
  try{
   const {data}=await http.put<PriceMappings>(prefix+'/price-mappings',{plan_code,price_id,expected_revision:mappings.revision})
   setMappings(data);message.success(price_id?'沙盒周期价格映射已保存':'周期价格映射已移除')
  }catch(e:any){if(e?.response?.status===409)await load().catch(()=>undefined)}
  finally{setBusy(false)}
 }
 return <Space direction="vertical" style={{width:'100%',marginTop:16}}>
  <Alert showIcon type="info" message="配置与核验不会开始订阅或启用自动计税"/>
  <Card size="small" title="Billing 套餐与周期价格">
   <Form form={priceForm} layout="inline" disabled={!sandbox||busy} onFinish={v=>save(v.plan_code,v.price_id.trim())}>
    <Form.Item name="plan_code" label="CW 套餐" rules={[{required:true}]}>
     <Select style={{minWidth:180}} options={(mappings?.plans||[]).filter(p=>p.eligible).map(p=>({value:p.code,label:p.name+' · '+cycleNames[p.interval]}))}/>
    </Form.Item>
    <Form.Item name="price_id" label="Stripe 周期价格 ID" rules={[{required:true,pattern:/^price_[A-Za-z0-9]+$/}]}>
     <Input placeholder="price_..."/>
    </Form.Item>
    <Button type="primary" htmlType="submit" disabled={!mappings}>核对并保存映射</Button>
   </Form>
   <Table size="small" rowKey="code" pagination={false} dataSource={mappings?.plans||[]} scroll={{x:560}} style={{marginTop:12}} columns={[
    {title:'套餐',dataIndex:'name'},
    {title:'套餐价格与周期',render:(_,p)=><>{p.currency} {(p.amount/100).toFixed(2)} · {cycleNames[p.interval]||p.interval}</>},
    {title:'周期价格 ID',dataIndex:'price_id',render:v=>v||'未绑定'},
    {title:'映射状态',render:(_,p)=><Tag color={p.mapping_current?'green':'default'}>{p.mapping_current?'与当前 CW 配置匹配':p.price_id?'需重新核对':'未设置'}</Tag>},
    {title:'操作',render:(_,p)=>p.price_id&&<Button size="small" disabled={busy} onClick={()=>void save(p.code,null)}>移除映射</Button>},
   ]}/>
  </Card>
  <Card size="small" title="Tax 指定登记配置校验">
   <Form form={taxForm} layout="vertical" disabled={!sandbox||busy} onFinish={async values=>{
    setBusy(true);setTax(undefined)
    try{const {data}=await http.post<TaxResult>(prefix+'/tax-check',values);setTax(data)}finally{setBusy(false)}
   }}>
    <Space wrap>
     <Form.Item name="seller_country" label="总部国家代码" rules={[{required:true,pattern:/^[A-Z]{2}$/}]}><Input placeholder="两位大写国家代码"/></Form.Item>
     <Form.Item name="registration_country" label="登记国家代码" rules={[{required:true,pattern:/^[A-Z]{2}$/}]}><Input placeholder="两位大写国家代码"/></Form.Item>
     <Form.Item name="registration_id" label="Stripe 税务登记 ID" rules={[{required:true,pattern:/^taxreg_[A-Za-z0-9]+$/}]}><Input placeholder="taxreg_..."/></Form.Item>
     <Form.Item name="tax_code" label="默认商品税码" rules={[{required:true,pattern:/^txcd_[0-9]{8}$/}]}><Input placeholder="txcd_..."/></Form.Item>
     <Form.Item name="tax_behavior" label="默认价格税务行为" rules={[{required:true}]}>
      <Select style={{minWidth:120}} options={[{value:'inclusive',label:'价格含税'},{value:'exclusive',label:'价格外加税'}]}/>
     </Form.Item>
    </Space>
    <Button htmlType="submit">只读核对 Tax 配置</Button>
   </Form>
   {tax&&<Descriptions size="small" column={1} title={tax.ok?'指定配置匹配':'指定配置仍有差异'}>
    {tax.checks.map(item=><Descriptions.Item key={item.label} label={item.label}><Tag color={item.ok?'green':'orange'}>{item.ok?'通过':'不匹配'}</Tag></Descriptions.Item>)}
   </Descriptions>}
   <p>结果核对 Stripe 沙盒配置，不能用来认定实际税务义务或启用自动计税。</p>
  </Card>
 </Space>
}
