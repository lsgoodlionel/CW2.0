import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Form,Input,Modal,Select,Space,Table,Tag,message} from 'antd'
import {http} from '../api'
import StripeInvoiceAmounts,{type StripeAmounts} from './StripeInvoiceAmounts'

type PricePlan = {
 code:string;name:string;amount:number;currency:string;interval:string;eligible:boolean
 price_id:string|null;managed:boolean;mapping_current:boolean
}
type PriceMappings = {revision:number;plans:PricePlan[]}
type TaxResult = {ok:boolean;checks:{label:string;ok:boolean;detail?:string}[]}
type TaxRecord = {checked_at:string;connection_matches:boolean;profile:Record<string,string|null>;checks:TaxResult['checks'];head_office?:Record<string,string>}
type InvoicePreview = StripeAmounts & {kind:'initial'|'renewal';period_start:number;period_end:number}
const cycleNames:Record<string,string> = {month:'月付',year:'年付',manual:'非周期'}
const prefix = '/platform/payments/stripe'

export default function StripeProductSetup({sandbox,configId}:{sandbox:boolean;configId?:string}){
 const [mappings,setMappings]=useState<PriceMappings>()
 const [tax,setTax]=useState<TaxResult>()
 const [taxRecords,setTaxRecords]=useState<TaxRecord[]>([])
 const [preview,setPreview]=useState<InvoicePreview>()
 const [previewForm]=Form.useForm()
 const [documents,setDocuments]=useState<{invoice_creation:boolean;revision:number}>()
 const [busy,setBusy]=useState(false)
 const [priceForm]=Form.useForm<{plan_code:string;price_id:string}>()
 const [taxForm]=Form.useForm()
 const registrationCountry=Form.useWatch('registration_country',taxForm)
 const registrationState=Form.useWatch('registration_state',taxForm)
 const registrationType=Form.useWatch('registration_type',taxForm)
 const [headOffice]=Form.useForm()
 const [operatorAddress,setOperatorAddress]=useState('')
 const [useOperator,setUseOperator]=useState(false)
 const [reportedOffice,setReportedOffice]=useState<{head_office:Record<string,string>;tax_settings_active:boolean}>()
 useEffect(()=>{if(sandbox)void http.get<{operator_address:string}>(prefix+'/tax-head-office')
   .then(({data})=>setOperatorAddress(data.operator_address)).catch(()=>undefined)},[sandbox,configId])
 async function load(){const {data}=await http.get<PriceMappings>(prefix+'/price-mappings');setMappings(data)}
 useEffect(()=>{setTax(undefined);setPreview(undefined);void load().catch(()=>undefined)
   void http.get(prefix+'/checkout-documents').then(({data})=>setDocuments(data)).catch(()=>undefined)
  void http.get<TaxRecord[]>(prefix+'/tax-verifications').then(({data})=>setTaxRecords(data)).catch(()=>undefined)
 },[configId])
 async function saveTaxEvidence(){
  const values=await taxForm.validateFields().catch(()=>null)
  if(!values)return
  setBusy(true)
  try{
   const {data}=await http.post<TaxResult & {saved:boolean;records?:TaxRecord[]}>(prefix+'/tax-verifications',values)
   setTax(data)
   if(data.saved&&data.records){setTaxRecords(data.records);message.success('已重新核验并保存通过记录')}
   else message.warning('本次核验有差异，未覆盖已有记录')
  }finally{setBusy(false)}
 }
 async function save(plan_code:string,price_id:string|null){
  if(!mappings)return
  setBusy(true)
  try{
   const {data}=await http.put<PriceMappings>(prefix+'/price-mappings',{plan_code,price_id,expected_revision:mappings.revision})
   setMappings(data);message.success(price_id?'沙盒周期价格映射已保存':'周期价格映射已移除')
  }catch(e:any){if(e?.response?.status===409)await load().catch(()=>undefined)}
  finally{setBusy(false)}
 }
 function sync(plan:PricePlan){
  if(!mappings)return
  Modal.confirm({title:'同步此套餐的 Stripe 沙盒周期价格？',
   content:'只创建或复用沙盒周期价格。此套餐以后更改金额或周期时，将在同一沙盒更新映射；不建立订阅或付款。',
   onOk:async()=>{setBusy(true);try{
    const {data}=await http.post<PriceMappings>(prefix+'/sync-price',{plan_code:plan.code,expected_revision:mappings.revision,confirmed:true})
    setMappings(data);message.success('Stripe 沙盒周期价格已同步')
   }finally{setBusy(false)}}})
 }
 async function loadSavedOffice(){
  setBusy(true)
  try{
   const {data}=await http.get<{head_office:Record<string,string>;tax_settings_active:boolean}>(prefix+'/tax-head-office/saved')
   setReportedOffice(data)
  }finally{setBusy(false)}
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
    {title:'映射状态',render:(_,p)=><><Tag color={p.mapping_current?'green':'default'}>{p.mapping_current?'与当前 CW 配置匹配':p.price_id?'需重新核对':'未设置'}</Tag>{p.managed&&<Tag>随套餐更新</Tag>}</>},
    {title:'操作',render:(_,p)=><Space>{p.eligible&&<Button size="small" disabled={busy||!sandbox} onClick={()=>sync(p)}>同步沙盒价格</Button>}{p.price_id&&<Button size="small" disabled={busy} onClick={()=>void save(p.code,null)}>移除映射</Button>}</Space>},
   ]}/>
  </Card>
  <Card size="small" title="Billing 与 Tax 沙盒账单预览">
   <p>使用既有沙盒客户和固定周期价格。留空订阅 ID 预览首期，填写既有订阅 ID 预览续期。只计算预览税额，不生成账单或付款。</p>
   <Form name="stripe_invoice_preview" form={previewForm} layout="vertical" disabled={!sandbox||busy} onValuesChange={()=>setPreview(undefined)} onFinish={async values=>{
    setBusy(true);setPreview(undefined)
    try{
     const {data}=await http.post<InvoicePreview>(prefix+'/invoice-preview',{
      price_id:values.price_id,customer_id:values.customer_id,subscription_id:values.subscription_id||null,
     })
     setPreview(data)
    }catch{ /* 统一请求层提示 */ }finally{setBusy(false)}
   }}>
    <Space wrap>
     <Form.Item label="预览周期价格 ID" name="price_id" rules={[{required:true,pattern:/^price_[A-Za-z0-9]+$/}]}>
      <Input placeholder="price_..."/>
     </Form.Item>
     <Form.Item label="沙盒客户 ID" name="customer_id" rules={[{required:true,pattern:/^cus_[A-Za-z0-9]+$/}]}>
      <Input placeholder="cus_..."/>
     </Form.Item>
     <Form.Item label="沙盒订阅 ID（续期时填写）" name="subscription_id" rules={[{pattern:/^sub_[A-Za-z0-9]+$/}]}>
      <Input placeholder="sub_..."/>
     </Form.Item>
    </Space>
    <Button htmlType="submit">生成沙盒账单预览</Button>
   </Form>
   {preview&&<Card size="small" style={{marginTop:12}} title={preview.kind==='renewal'?'续期账单预览':'首期账单预览'}>
    <p>服务期（UTC） {new Date(preview.period_start*1000).toISOString().slice(0,10)} 至 {new Date(preview.period_end*1000).toISOString().slice(0,10)}</p>
    <StripeInvoiceAmounts invoice={preview}/>
   </Card>}
  </Card>
  <Card size="small" title="Invoicing 商业账单">
   <Space wrap><Tag>{documents?.invoice_creation?'沙盒商业账单已启用':'沙盒商业账单未启用'}</Tag>
   <Button disabled={!sandbox||!documents||busy} onClick={()=>{
    if(!documents)return
    const next=!documents.invoice_creation
    Modal.confirm({title:next?'为后续沙盒 Checkout 启用商业账单？':'关闭后续沙盒商业账单？',
     content:'仅影响之后新建的一次性沙盒订单。不会下单、付款、补开旧账单或修改正式收款设置。',
     onOk:async()=>{setBusy(true);try{
      const {data}=await http.put(prefix+'/checkout-documents',{invoice_creation:next,expected_revision:documents.revision,confirmed:true})
      setDocuments(data)
     }finally{setBusy(false)}}})
   }}>{documents?.invoice_creation?'关闭沙盒商业账单':'启用沙盒商业账单'}</Button></Space>
   <p>费用已支付且 Stripe 已为该笔收款生成商业账单时，租户管理员可在本租户订阅订单详情按原单查看。一次性 Checkout 须在建立会话时显式启用账单生成，周期订阅则由 Stripe Billing 生成各期账单。现有历史一次性订单不会补开。</p>
  </Card>
  <Card size="small" title="Tax 沙盒总部地址">
   <Space wrap>
    <Button disabled={!sandbox||busy} onClick={()=>void loadSavedOffice().catch(()=>undefined)}>读取 Stripe 已保存的总部地址</Button>
    {reportedOffice&&<Tag color={reportedOffice.tax_settings_active?'green':'default'}>{reportedOffice.tax_settings_active?'沙盒 Tax 设置有效':'沙盒 Tax 设置待核对'}</Tag>}
   </Space>
   {reportedOffice&&<p>{formatOffice(reportedOffice.head_office)||'Stripe 未返回总部地址'}</p>}
   <Form form={headOffice} layout="vertical" disabled={!sandbox||busy} onFinish={values=>Modal.confirm({
    title:'更新 Stripe 沙盒总部地址？',
    content:'只更新沙盒的总部地址。不会创建税务登记或开启自动计税。',
    onOk:async()=>{setBusy(true);try{
     const {data}=await http.put(prefix+'/tax-head-office',{...values,use_operator_address:useOperator,confirmed:true})
     setReportedOffice(undefined)
     message.success(data.tax_settings_active?'地址已保存，Stripe Tax 设置有效':'地址已保存，Stripe Tax 尚有其他配置待核对')
    }finally{setBusy(false)}}
   })}>
    <Button disabled={!operatorAddress||!sandbox||busy} onClick={()=>{headOffice.setFieldValue('line1',operatorAddress);setUseOperator(true)}}>引用平台运营企业地址</Button>
    <Space wrap style={{marginTop:12}}>
     <Form.Item label="总部国家代码" name="country" rules={[{required:true,pattern:/^[A-Z]{2}$/}]}><Input placeholder="两位大写国家代码"/></Form.Item>
     <Form.Item label="城市" name="city" rules={[{required:true}]}><Input/></Form.Item>
     <Form.Item label="州／省" name="state"><Input/></Form.Item>
     <Form.Item label="邮编" name="postal_code"><Input/></Form.Item>
     <Form.Item label="街道及门牌" name="line1" rules={[{required:true,max:200}]}><Input onChange={()=>setUseOperator(false)}/></Form.Item>
    </Space>
    <Button htmlType="submit">确认并更新沙盒地址</Button>
   </Form>
  </Card>
  <Card size="small" title="Tax 指定登记配置校验">
   <Form form={taxForm} layout="vertical" disabled={!sandbox||busy} onValuesChange={()=>setTax(undefined)} onFinish={async values=>{
    setBusy(true);setTax(undefined)
    try{const {data}=await http.post<TaxResult>(prefix+'/tax-check',values);setTax(data)}catch{ /* 统一请求层提示 */ }finally{setBusy(false)}
   }}>
    <Space wrap>
     <Form.Item name="seller_country" label="总部国家代码" rules={[{required:true,pattern:/^[A-Z]{2}$/}]}><Input placeholder="两位大写国家代码"/></Form.Item>
     <Form.Item name="registration_country" label="登记国家代码" rules={[{required:true,pattern:/^[A-Z]{2}$/}]}><Input placeholder="两位大写国家代码"/></Form.Item>
     <Form.Item name="registration_id" label="Stripe 税务登记 ID" rules={[{required:true,pattern:/^taxreg_[A-Za-z0-9]+$/}]}><Input placeholder="taxreg_..."/></Form.Item>
     {registrationCountry==='US'&&<>
      <Form.Item name="registration_state" label="登记州代码" preserve={false} normalize={value=>value.trim().toUpperCase()}
        rules={[{required:true,pattern:/^[A-Z]{2}$/,message:'请输入两位州代码，例如 CO'}]}><Input placeholder="例如 CO" maxLength={2}/></Form.Item>
      <Form.Item name="registration_type" label="登记类型" preserve={false} rules={[{required:true,message:'请选择预期登记类型'}]}>
       <Select style={{minWidth:160}} options={[{value:'state_sales_tax',label:'州级销售税'},{value:'home_rule_tax',label:'市级自治销售税'}]}/>
      </Form.Item>
      {registrationType==='home_rule_tax'&&<Form.Item name="city_jurisdiction" label="城市辖区代码" preserve={false}
        normalize={value=>value.trim()} rules={[{required:true,pattern:registrationState==='CO'?/^[0-9]{5}$/:/^[A-Za-z0-9_-]{1,40}$/,
         message:registrationState==='CO'?'请输入五位城市辖区代码，例如 Denver 的 20000':'请输入 Stripe 城市辖区代码'}]}>
       <Input placeholder="例如 Denver：20000" maxLength={40}/>
      </Form.Item>}
     </>}
     <Form.Item name="tax_code" label="默认商品税码" rules={[{required:true,pattern:/^txcd_[0-9]{8}$/}]}><Input placeholder="txcd_..."/></Form.Item>
     <Form.Item name="tax_behavior" label="默认价格税务行为" rules={[{required:true}]}>
      <Select style={{minWidth:120}} options={[{value:'inclusive',label:'价格含税'},{value:'exclusive',label:'价格外加税'}]}/>
     </Form.Item>
    </Space>
    <Space wrap><Button htmlType="submit">只读核对 Tax 配置</Button>
     <Button onClick={()=>void saveTaxEvidence().catch(()=>undefined)}>重新核验并保存通过记录</Button>
    </Space>
   </Form>
   {tax&&<Descriptions size="small" column={1} title={tax.ok?'指定配置匹配':'指定配置仍有差异'}>
    {tax.checks.map(item=><Descriptions.Item key={item.label} label={item.label}>
     <Tag color={item.ok?'green':'orange'}>{item.ok?'通过':'不匹配'}</Tag>{item.detail}
    </Descriptions.Item>)}
   </Descriptions>}
   <p>结果核对 Stripe 沙盒配置，不能用来认定实际税务义务或启用自动计税。</p>
   {taxRecords.length>0&&<Card size="small" title="已保存的沙盒登记核验">
    <p>保留最近通过结果与核验时间。Stripe 配置仍可能随后变化，请按需重新核验。</p>
    {taxRecords.map(r=><details key={r.checked_at+':'+r.profile.registration_id}>
     <summary>{r.profile.registration_country} {r.profile.registration_state||''} {r.profile.city_jurisdiction||''} {r.profile.registration_id} · {new Date(r.checked_at).toLocaleString()} {r.connection_matches?'':' · 已更换连接'}</summary>
     <ul>{r.checks.map(c=><li key={c.label}>{c.label}：通过 {c.detail}</li>)}</ul>
     {r.head_office&&<p>核验时 Stripe 回读总部地址 {formatOffice(r.head_office)}</p>}
    </details>)}
   </Card>}
  </Card>
 </Space>
}

function formatOffice(address:Record<string,string>){
 return ['line1','line2','city','state','postal_code','country'].map(key=>address[key]).filter(Boolean).join(' · ')
}
