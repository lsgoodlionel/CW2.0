import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,DatePicker,Descriptions,Form,Input,Modal,Select,Space,Switch,Table,Tag,Upload,message} from 'antd'
import {useNavigate} from 'react-router-dom'
import dayjs from 'dayjs'
import {http} from '../api'
import {localTime} from '../time'

const labels:Record<string,string>={alipay:'支付宝',wechat:'微信支付（预设）',bank:'银行直连（预设）',other:'其他支付（预设）'}
const statusLabels:Record<string,string>={pending:'待规则处理',draft:'已生成草稿',running:'同步中',completed:'已完成',no_data:'无账单/无流水',failed:'同步失败',queued:'已排队，待查询',paused:'连接停用，已暂停',interrupted:'中断后已安全续办',awaiting_bill:'通知已收，账单待生成',needs_revalidation:'恢复后待核验'}

async function downloadStatement(number:string){
 const r=await http.get('/transaction-feed/statements/'+number+'/download',{responseType:'blob'})
 const url=URL.createObjectURL(r.data),a=document.createElement('a');a.href=url;a.download='原始资金账单-'+number+(String(r.headers['content-type']).includes('zip')?'.zip':String(r.headers['content-type']).includes('csv')?'.csv':'.json');a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}

export function TransactionConnections(){
 const [form]=Form.useForm(),[rows,setRows]=useState<any[]>([]),[provider,setProvider]=useState('alipay'),[accounts,setAccounts]=useState<any[]>([]),[rules,setRules]=useState<any[]>([]),[busy,setBusy]=useState(false),[day,setDay]=useState(dayjs().subtract(1,'day'))
 const [scenarios,setScenarios]=useState<any[]>([]),[progress,setProgress]=useState<any>(null),[refreshed,setRefreshed]=useState('')
 async function loadProgress(){const r=await http.get('/transaction-feed',{params:{connection_id:current?.id,page_size:1}});setProgress(r.data);setRefreshed(dayjs().format('YYYY-MM-DD HH:mm:ss'))}
 useEffect(()=>{http.get('/company/transaction-scenarios').then(r=>setScenarios(r.data))},[])
 const current=rows.find(r=>r.provider===provider)?.settings
 const navigate=useNavigate()
 async function load(){
  const [r,a,c]=await Promise.all([http.get('/company/transaction-connections'),http.get('/accounts/tree'),http.get('/company')]);setRows(r.data);setAccounts(a.data.filter((v:any)=>v.is_active));return {rows:r.data,accounts:a.data,company:c.data}
 }
 useEffect(()=>{void load()},[])
 useEffect(()=>{
  const value=rows.find(r=>r.provider===provider)?.settings
  form.resetFields()
  if(value){form.setFieldsValue({...value.settings,enabled:value.enabled,auto_sync:value.auto_sync,auto_draft:value.auto_draft});setRules(value.rules)}
  else{form.setFieldsValue({...rows.find(r=>r.provider===provider)?.defaults,environment:'production',signing_mode:'certificate',encryption_mode:'AES',sync_mode:'accountlog',public_origin:window.location.origin,enabled:false,auto_sync:false,auto_draft:false});setRules([])}
 },[provider,rows])
 async function save(disable=false){setBusy(true);try{
  const {enabled,auto_sync,auto_draft,...settings}=await form.validateFields()
  const payload:any={settings,expected_revision:current?.revision,enabled:disable?false:!!enabled,auto_sync:!!auto_sync,auto_draft:!!auto_draft}
  if(current)payload.rules=rules
  await http.put('/company/transaction-connections/'+provider,payload);await load();message.success('已保存本企业连接，材料及接口校验结果见下方')
 }finally{setBusy(false)}}
 useEffect(()=>{if(!current?.id)return;void loadProgress().catch(()=>message.error('同步进度读取失败，请刷新重试'));const timer=setInterval(()=>void loadProgress().catch(()=>{}),5000);return()=>clearInterval(timer)},[current?.id])
 const options=accounts.map(a=>({value:a.id,label:a.code+' '+a.name}))
 const materialNames:Record<string,string>={private_key:'应用签名私钥',app_cert:'应用公钥证书',alipay_cert:'支付宝公钥证书',root_cert:'支付宝根证书链',aes_key:'AES密钥'}
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert type="info" showIcon message="接入本企业自己的交易与资金账单" description="此处与平台套餐收款设置独立，不继承平台密钥。先完善企业名称/税号，再绑定归本企业所有的支付宝账户及余额科目；先验证只读账务接口，再启用。系统只生成待复核草稿，不自动过账或推算发票税额。"/>
  {current && <Card title="同步任务与结果" extra={<Button onClick={async()=>{await loadProgress();message.success('已刷新同步结果')}}>刷新结果</Button>}>
   <p>最近刷新：{refreshed || '加载中'}；已接收资金数据 {progress?.total ?? '—'} 笔；已有草稿 {progress?.state_counts?.draft ?? 0} 笔（仍须复核）。<Button onClick={()=>navigate('/vouchers?transactions=1')}>查看流水、草稿与例外</Button></p>
   <Table<any> rowKey="id" size="small" dataSource={progress?.runs?.filter((r:any)=>r.connection_id===current.id).slice(0,5)} pagination={false} columns={[
    {title:'任务/日期',render:(_,r)=><span>{r.id}<br/>{r.period}</span>},{title:'开始/完成时间',render:(_,r)=><span>{localTime(r.created_at)}<br/>{r.finished_at ? localTime(r.finished_at) : '尚未结束'}</span>},
    {title:'状态',dataIndex:'status',render:v=>statusLabels[v]||v},{title:'新增/重复/例外',render:(_,r)=>`${r.imported}/${r.duplicate}/${r.exceptions}`},{title:'结果与下一步',render:(_,r)=><span>{r.message}<br/>{r.status==='no_data'?'当前日期无资金数据，不生成空凭证；可换有流水的日期再同步。':r.status==='failed'?'检查连接验证及失败原因后重试。':'查看流水与规则；符合条件的生成草稿后仍需人工复核。'}</span>}
   ]}/>
  </Card>}
  <Space wrap>{Object.entries(labels).map(([key,label])=><Button key={key} type={provider===key?'primary':'default'} onClick={()=>setProvider(key)}>{label}</Button>)}</Space>
  {provider!=='alipay' && <Alert type="warning" message="仅保存申请/对接信息，不进行未实现的银行或微信接口调用；以后取得官方接口与认证材料后接入适配器。"/>}
  <Card title={labels[provider]+'交易对接'}>
   <Form form={form} layout="vertical">
    <Form.Item name="owner_name" label="交易账户所属企业全名" extra="须与企业信息一致；不允许把个人或其他企业账户当本企业资金来源"><Input/></Form.Item>
    <Form.Item name="ownership_confirmed" valuePropName="checked"><Checkbox>我已核对该账户归当前企业所有</Checkbox></Form.Item>
    <Form.Item name="app_id" label="应用 AppID / 申请编号"><Input/></Form.Item>
    <Form.Item name="merchant_id" label="企业支付宝PID / 商户号"><Input/></Form.Item>
    {provider==='alipay' ? <>
     <Form.Item name="environment" hidden><Input/></Form.Item>
     <Form.Item name="signing_mode" label="接口加签方式"><Select options={[{value:'certificate',label:'RSA2证书模式'},{value:'public_key',label:'RSA2公钥模式'}]}/></Form.Item>
     <Form.Item name="encryption_mode" label="接口内容加密"><Select options={[{value:'AES',label:'AES-CBC'},{value:'none',label:'不加密（仍验签及HTTPS）'}]}/></Form.Item>
     <Form.Item name="sync_mode" label="权威资金来源"><Select options={[{value:'accountlog',label:'支付宝商家账户账务明细查询'},{value:'bill',label:'支付宝资金账单下载（非交易汇总）'}]}/></Form.Item>
    </> : <><Form.Item name="institution" label="银行/机构名称"><Input/></Form.Item><Form.Item name="endpoint_hint" label="官方接口地址（仅记录，不发起连接）"><Input/></Form.Item><Form.Item name="account_alias" label="账户说明"><Input/></Form.Item></>}
    <Form.Item name="public_origin" label="系统公网HTTPS源站"><Input/></Form.Item>
    <Form.Item name="funds_account_id" label="支付账户余额科目" extra="按科目ID关联，官方迁号/改名后保持关系；默认按唯一的“其他货币资金”科目预设"><Select allowClear showSearch optionFilterProp="label" options={options.filter(o=>accounts.find(a=>a.id===o.value)?.category==='asset')}/></Form.Item>
    <Form.Item name="funds_sub_account" label="余额明细科目名称"><Input placeholder="支付宝账户"/></Form.Item>
    <Form.Item name="bank_account_id" label="企业银行科目（提现/充值规则参考）"><Select allowClear options={options}/></Form.Item>
    <Form.Item name="bank_sub_account" label="实际企业银行明细"><Input/></Form.Item>
    <Form.Item name="auto_sync" label="每日北京时间09:30同步昨日资金" valuePropName="checked"><Switch disabled={provider!=='alipay'}/></Form.Item>
    <Form.Item name="auto_draft" label="同步后按唯一规则自动生成待复核草稿" valuePropName="checked"><Switch disabled={provider!=='alipay'}/></Form.Item>
    <Form.Item name="enabled" label="启用此企业连接" valuePropName="checked"><Switch disabled={provider!=='alipay'}/></Form.Item>
    <Space><Button loading={busy} type="primary" onClick={()=>void save()}>保存并核验配置</Button><Button loading={busy} onClick={()=>void save(true)}>先保存为停用配置</Button></Space>
   </Form>
  </Card>
  {current && provider==='alipay' && <Card title="材料上传与接口验证（单份64KB，不回显密钥）">
   <Space direction="vertical" style={{width:'100%'}}>{[...Object.keys(materialNames),...(current.settings.signing_mode==='public_key'?['alipay_public_key']:[])].map(kind=><Space key={kind}><span>{materialNames[kind]||'支付宝验签公钥'}</span><Tag>{current.material_status[kind]?'已保存':'待上传'}</Tag><Upload showUploadList={false} beforeUpload={async file=>{if(file.size>64000){message.error('单份材料限64KB');return false}const data=new FormData();data.append('file',file);data.append('expected_revision',String(current.revision));await http.post('/company/transaction-connections/'+provider+'/materials/'+kind,data);await load();return false}}><Button>上传/替换</Button></Upload></Space>)}</Space>
   <Space direction="vertical" style={{marginTop:12}}>{(current.validation.checks||[]).map((c:any,i:number)=><span key={i}><Tag color={c.ok?'green':'orange'}>{c.ok?'通过':c.required===false?'待在线确认':'待完善'}</Tag>{c.label} {c.message}</span>)}</Space>
   {current.validation.merchant_candidate && <Button onClick={()=>form.setFieldValue('merchant_id',current.validation.merchant_candidate)}>从应用证书带入本企业收款PID（保存后验证）</Button>}
   <Descriptions column={1}><Descriptions.Item label="接收通知地址">{current.settings.public_origin+current.notify_path}</Descriptions.Item><Descriptions.Item label="接口验证">{current.connection_test?.message||'尚未测试'}</Descriptions.Item><Descriptions.Item label="最近同步">{current.last_sync_at?localTime(current.last_sync_at):'尚未同步'}</Descriptions.Item></Descriptions>
   <Space wrap><DatePicker value={day} onChange={d=>d&&setDay(d)}/><Button loading={busy} onClick={async()=>{setBusy(true);try{const r=await http.post('/company/transaction-connections/'+current.id+'/test',{day:day.format('YYYY-MM-DD')},{timeout:20000});await load();await loadProgress();message.info(r.data.message)}finally{setBusy(false)}}}>只读接口验证（不入账）</Button><Button disabled={!current.enabled} loading={busy} onClick={async()=>{setBusy(true);try{const r=await http.post('/company/transaction-connections/'+current.id+'/sync',{day:day.format('YYYY-MM-DD')},{timeout:120000});await load();await loadProgress();message.info(r.data.message)}finally{setBusy(false)}}}>同步所选日期</Button></Space>
   <Alert style={{marginTop:12}} type="info" message="交易通知只触发权威资金查询，账单不主动推送全部流水。资金账单通常次日生成；无数据、失败、重复和草稿分别显示。通知URL不可当作OAuth回调或其他平台消息网关。"/>
   <Upload showUploadList={false} beforeUpload={async file=>{if(file.size>8*1024*1024){message.error('原账单限8MB');return false}const data=new FormData();data.append('file',file);const r=await http.post('/company/transaction-connections/'+current.id+'/statements',data,{timeout:60000});let note='';Modal.confirm({title:'人工来源：请先下载核对本企业原始资金账单',content:<Space direction="vertical"><span>未作为接口验签来源。哈希：{r.data.sha256}</span><Button onClick={()=>void downloadStatement(r.data.statement_id)}>下载原账单核对</Button><Input.TextArea placeholder="填写账户归属、原件来源及核验依据（至少8字）" onChange={e=>{note=e.target.value}}/></Space>,onOk:async()=>{if(note.trim().length<8){message.warning('请填写实际核验依据');throw new Error('需要核验依据')}await http.post('/company/transaction-statements/'+r.data.statement_id+'/confirm',{sha256:r.data.sha256,note:note.trim()});message.success('已记录人工来源核验；仍须按规则生成草稿并复核')}});return false}}><Button style={{marginTop:12}}>补充上传支付宝原始资金账单（需人工核来源）</Button></Upload>
  </Card>}
  <Card title="内置日常交易预判（自动使用，无需逐项启用）"><Table<any> size="small" rowKey="key" dataSource={scenarios} pagination={false} columns={[{title:'场景',dataIndex:'name'},{title:'预判线索',dataIndex:'signals'},{title:'自动核验条件 / 例外',dataIndex:'require'},{title:'处理依据',dataIndex:'basis'}]}/></Card>
  {current && <Card title="精确账务类型→对方科目规则">
   <Alert type="info" message="先按本企业准则预设手续费/利息；规则按账务类型与方向精确匹配，不把所有收款当收入。系统预判订阅、退订、退款、充值提现等场景；可核销的单一预收/预付退款自动关联原交易，收入/税额和跨期例外继续复用智能收集证据。"/>
   <Table<any> rowKey="key" pagination={false} dataSource={rules} columns={[
    {title:'名称',render:(_,r)=><Input value={r.name} onChange={e=>setRules(rules.map(v=>v.key===r.key?{...v,name:e.target.value}:v))}/>},
    {title:'账务类型（精确）',render:(_,r)=><Input value={r.kind} onChange={e=>setRules(rules.map(v=>v.key===r.key?{...v,kind:e.target.value}:v))}/>},
    {title:'方向',render:(_,r)=><Select value={r.direction} options={[{value:'in',label:'收入资金'},{value:'out',label:'支出资金'}]} onChange={direction=>setRules(rules.map(v=>v.key===r.key?{...v,direction}:v))}/>},
    {title:'对方科目',render:(_,r)=><Select style={{width:190}} value={r.account_id} options={options} onChange={account_id=>setRules(rules.map(v=>v.key===r.key?{...v,account_id}:v))}/>},
    {title:'明细',render:(_,r)=><Input value={r.sub_account} onChange={e=>setRules(rules.map(v=>v.key===r.key?{...v,sub_account:e.target.value}:v))}/>},
    {title:'启用',render:(_,r)=><Switch checked={r.enabled} onChange={enabled=>setRules(rules.map(v=>v.key===r.key?{...v,enabled}:v))}/>},
    {title:'操作',render:(_,r)=><Button danger onClick={()=>setRules(rules.filter(v=>v.key!==r.key))}>删除</Button>},
   ]} scroll={{x:1050}}/>
   <Space><Button onClick={()=>setRules([...rules,{key:crypto.randomUUID(),name:'企业补充规则',kind:'',direction:'out',account_id:null,sub_account:'',enabled:true}])}>新增精确规则</Button><Button loading={busy} onClick={()=>void save()}>保存规则及配置</Button><Button onClick={()=>navigate('/vouchers?transactions=1')}>查看同步、例外与生成草稿</Button></Space>
  </Card>}
 </Space>
}

export function TransactionFeed(){
 const [data,setData]=useState<any>({items:[],runs:[]}),[page,setPage]=useState(1),[selected,setSelected]=useState<React.Key[]>([]),[detail,setDetail]=useState<any>(null),[busy,setBusy]=useState(false)
 const navigate=useNavigate()
 async function load(){const r=await http.get('/transaction-feed',{params:{page,page_size:20}});setData(r.data)}
 useEffect(()=>{void load()},[page])
 useEffect(()=>{if(!data.runs.some((r:any)=>['running','queued'].includes(r.status)))return;const timer=setInterval(()=>void load(),10000);return()=>clearInterval(timer)},[page,data.runs])
 async function generate(ids:React.Key[]){setBusy(true);try{const r=await http.post('/transaction-feed/generate',{ids});message.info('新增草稿 '+r.data.filter((v:any)=>v.status==='draft').length+'；其余请查看例外或既有归属');await load();setSelected([])}finally{setBusy(false)}}
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert type="info" showIcon message="接口资金记录 → 核来源/规则 → 生成草稿 → 人工复核 → 按凭证流程过账" description="不会将通知、交易账单和资金账单重复相加，不自动假定收入、成本或可抵扣税额。编号冲突、外币和缺业务规则集中作为例外。"/>
  <Space><Button onClick={()=>navigate('/settings/transactions')}>本企业交易对接设置 / 同步账单</Button><Button onClick={()=>void load()}>刷新进度</Button><Button loading={busy} type="primary" disabled={!selected.length} onClick={()=>void generate(selected)}>根据所选接口信息生成凭证草稿</Button></Space>
  <Table<any> rowKey="id" dataSource={data.items} rowSelection={{selectedRowKeys:selected,onChange:setSelected}} scroll={{x:1100}} pagination={{current:page,pageSize:20,total:data.total,onChange:setPage}} columns={[
   {title:'交易时间',dataIndex:'occurred_at'},{title:'类型',dataIndex:'kind'},{title:'交易/订单号',render:(_,r)=><>{r.transaction_no}<br/>{r.order_no}</>},
   {title:'方向/金额',render:(_,r)=>(r.direction==='in'?'收入资金 ':'支出资金 ')+(r.amount_fen/100).toFixed(2)+' '+r.currency},
   {title:'摘要',dataIndex:'description'},{title:'处理',dataIndex:'state',render:v=>statusLabels[v]||v},
   {title:'例外',render:(_,r)=>(r.issues||[]).join('；')},{title:'操作',render:(_,r)=><Space><Button onClick={async()=>setDetail((await http.get('/transaction-feed/'+r.id+'/preview')).data)}>查看与预填</Button>{r.voucher_id&&<Button onClick={()=>navigate('/vouchers/'+r.voucher_id)}>打开草稿/凭证</Button>}</Space>},
  ]}/>
  <Card title="任务与接收通知进度"><Table<any> rowKey="id" dataSource={data.runs} pagination={{pageSize:5}} columns={[{title:'日期',dataIndex:'period'},{title:'来源',dataIndex:'source',render:v=>({api:'接口拉取',request:'用户同步请求',file:'原账单文件',notify:'验签通知',platform_signal:'平台收款后资金查询'} as any)[v]||v},{title:'状态',dataIndex:'status',render:v=>statusLabels[v]||v},{title:'新增/重复/例外',render:(_,r)=>`${r.imported}/${r.duplicate}/${r.exceptions}`},{title:'结果/原因',dataIndex:'message'}]}/></Card>
  <Modal width={900} open={!!detail} title="原始资金与凭证预填核验" onCancel={()=>setDetail(null)} footer={null}>{detail&&<Space direction="vertical" style={{width:'100%'}}>
   <Descriptions column={1}><Descriptions.Item label="资金来源">{detail.transaction_no||detail.order_no} · {detail.occurred_at}</Descriptions.Item><Descriptions.Item label="原账单哈希">{detail.source.sha256}</Descriptions.Item><Descriptions.Item label="业务场景">{detail.proposal.scenario?.name || '已有凭证'}；{detail.proposal.scenario?.require}</Descriptions.Item><Descriptions.Item label="判定依据">{detail.proposal.basis||'已有凭证归属，禁止重复生成'}</Descriptions.Item></Descriptions>
   <Button onClick={()=>void downloadStatement(detail.source.statement_id)}>下载原始账单（企业管理员）</Button>
   {(detail.proposal.issues||[]).map((v:string)=><Alert key={v} type="warning" showIcon message={v}/>)}
   <Table<any> rowKey="account_id" size="small" dataSource={detail.proposal.entries} pagination={false} columns={[{title:'科目',render:(_,e)=>e.account_code+' '+e.account_name},{title:'明细',dataIndex:'sub_account'},{title:'摘要',dataIndex:'summary'},{title:'借方',dataIndex:'debit'},{title:'贷方',dataIndex:'credit'}]}/>
   {detail.proposal.associations?.length>0 && <Alert type="info" message={'完整交易/订单编号关联原件：'+detail.proposal.associations.map((a:any)=>a.document_id+(a.voucher_id?'（已制证，先核重复）':'')).join('、')}/>}
   <Space><Button disabled={!detail.proposal.ready} loading={busy} type="primary" onClick={async()=>{await generate([detail.id]);setDetail((await http.get('/transaction-feed/'+detail.id+'/preview')).data)}}>按当前规则生成完整草稿</Button>
   <Button onClick={()=>navigate('/settings/transactions')}>调整或补充本企业规则</Button>
   {detail.voucher_id&&<><Button onClick={()=>navigate('/vouchers/'+detail.voucher_id)}>核对/修改凭证</Button><Button onClick={()=>Modal.confirm({title:'确认已核对本笔原账单、资金方向、金额、科目、归期及附件？',content:'此操作只记录复核，不自动过账；后续分录或附件变化会要求重新复核。',onOk:async()=>{await http.post('/transaction-feed/'+detail.id+'/review');message.success('当前草稿复核已记录');await load();setDetail(null)}})}>确认当前草稿复核</Button></>}
   </Space><Alert type="info" message={detail.review_hint}/>
  </Space>}</Modal>
 </Space>
}
