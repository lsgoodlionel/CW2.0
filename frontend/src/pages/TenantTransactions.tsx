import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Collapse,DatePicker,Descriptions,Form,Input,Modal,Select,Space,Switch,Table,Tag,Upload,message} from 'antd'
import {useNavigate,useSearchParams} from 'react-router-dom'
import dayjs from 'dayjs'
import {http} from '../api'
import {localTime} from '../time'
import TransactionDocuments,{TransactionOrderChain} from '../components/TransactionDocuments'
import SubscriptionRevenue from '../components/SubscriptionRevenue'
import TransactionReviewWorkflow from '../components/TransactionReviewWorkflow'
import AlipayMerchantAuthorization from './AlipayMerchantAuthorization'
import TransactionHistory from '../components/TransactionHistory'

const labels:Record<string,string>={alipay:'支付宝',wechat:'微信支付（预设）',bank:'银行直连（预设）',other:'其他支付（预设）'}
const statusLabels:Record<string,string>={pending:'待规则处理',draft:'已生成草稿',running:'同步中',completed:'已完成',no_data:'无账单/无流水',failed:'同步失败',queued:'已排队，待查询',paused:'连接停用，已暂停',interrupted:'中断后已安全续办',awaiting_bill:'账单待生成（非同步失败）',needs_revalidation:'恢复后待核验'}

async function downloadStatement(number:string){
 const r=await http.get('/transaction-feed/statements/'+number+'/download',{responseType:'blob'})
 const url=URL.createObjectURL(r.data),a=document.createElement('a');a.href=url;a.download='原始资金账单-'+number+(String(r.headers['content-type']).includes('zip')?'.zip':String(r.headers['content-type']).includes('csv')?'.csv':'.json');a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}

export function TransactionConnections(){
 const [query,setQuery]=useSearchParams()
 const provider=Object.keys(labels).includes(query.get('provider')||'')?query.get('provider')!:'alipay'
 const setProvider=(value:string)=>setQuery(previous=>{const next=new URLSearchParams(previous);next.set('provider',value);return next})
 const [form]=Form.useForm(),[rows,setRows]=useState<any[]>([]),[accounts,setAccounts]=useState<any[]>([]),[rules,setRules]=useState<any[]>([]),[busy,setBusy]=useState(false),[day,setDay]=useState(dayjs().subtract(1,'day'))
 const [scenarios,setScenarios]=useState<any[]>([]),[progress,setProgress]=useState<any>(null),[refreshed,setRefreshed]=useState('')
 const [library,setLibrary]=useState<any>(null),[binding,setBinding]=useState<any>(null),[dirty,setDirty]=useState(false)
 async function loadProgress(){const r=await http.get('/transaction-feed',{params:{connection_id:current?.id,page_size:1}});setProgress(r.data);setRefreshed(dayjs().format('YYYY-MM-DD HH:mm:ss'))}
 useEffect(()=>{http.get('/company/transaction-scenarios').then(r=>setScenarios(r.data))},[])
 const current=rows.find(r=>r.provider===provider)?.settings
 const [advanced,setAdvanced]=useState(false)
 const managed=['alipay_merchant','retired_legacy'].includes(current?.settings.access_mode)
 const navigate=useNavigate()
 async function load(){
  const [r,a,c,l]=await Promise.all([http.get('/company/transaction-connections'),http.get('/accounts/tree'),http.get('/company'),http.get('/company/transaction-rule-library')]);setRows(r.data);setAccounts(a.data.filter((v:any)=>v.is_active));setLibrary(l.data);return {rows:r.data,accounts:a.data,company:c.data}
 }
 useEffect(()=>{void load()},[])
 useEffect(()=>{
  const value=rows.find(r=>r.provider===provider)?.settings
  form.resetFields()
  setDirty(false)
  if(value){form.setFieldsValue({...value.settings,enabled:value.enabled,auto_sync:value.auto_sync,auto_draft:value.auto_draft});setRules(value.rules)}
  else{form.setFieldsValue({...rows.find(r=>r.provider===provider)?.defaults,environment:'production',signing_mode:'certificate',encryption_mode:'AES',sync_mode:'accountlog',public_origin:window.location.origin,enabled:false,auto_sync:false,auto_draft:true});setRules([])}
 },[provider,rows])
 async function save(disable=false){setBusy(true);try{
  const {enabled,auto_sync,auto_draft,...settings}=await form.validateFields()
  const payload:any={settings,expected_revision:current?.revision,enabled:disable?false:!!enabled,auto_sync:!!auto_sync,auto_draft:!!auto_draft}
  if(managed)delete payload.enabled
  if(current)payload.rules=rules
  await http.put('/company/transaction-connections/'+provider,payload);await load();message.success(managed?'会计科目与同步设置已保存':'已保存本企业连接，材料及接口校验结果见下方')
 }finally{setBusy(false)}}
 useEffect(()=>{if(!current?.id)return;void loadProgress().catch(()=>message.error('同步进度读取失败，请刷新重试'));const timer=setInterval(()=>void loadProgress().catch(()=>{}),5000);return()=>clearInterval(timer)},[current?.id])
 const options=accounts.map(a=>({value:a.id,label:a.code+' '+a.name}))
 const materialNames:Record<string,string>={private_key:'应用签名私钥',app_cert:'应用公钥证书',alipay_cert:'支付宝公钥证书',root_cert:'支付宝根证书链',aes_key:'AES密钥'}
 return <Space direction="vertical" style={{width:'100%'}}>
  {current && <Card title="同步任务与结果" extra={<Button onClick={async()=>{await loadProgress();message.success('已刷新同步结果')}}>刷新结果</Button>}>
   <p>最近刷新：{refreshed || '加载中'}；已接收资金数据 {progress?.total ?? '—'} 笔；已有草稿 {progress?.state_counts?.draft ?? 0} 笔（仍须复核）。<Button onClick={()=>navigate('/vouchers?transactions=1')}>查看流水、草稿与例外</Button></p>
   <Table<any> rowKey="id" size="small" dataSource={progress?.runs?.filter((r:any)=>r.connection_id===current.id).slice(0,5)} pagination={false} columns={[
    {title:'任务/日期',render:(_,r)=><span>{r.id}<br/>{r.period}</span>},{title:'开始/完成时间',render:(_,r)=><span>{localTime(r.created_at)}<br/>{r.finished_at ? localTime(r.finished_at) : '尚未结束'}</span>},
    {title:'状态',dataIndex:'status',render:v=>statusLabels[v]||v},{title:'新增/重复/例外',render:(_,r)=>`${r.imported}/${r.duplicate}/${r.exceptions}`},{title:'结果与下一步',render:(_,r)=><span>{r.message}<br/>{r.status==='awaiting_bill'?'当日资金账单按T+1生成，次日09:30后有界续办；授权状态不因此失效。':r.status==='no_data'?'所选期间无可用账单，不生成空凭证；可核对有流水的日期。':r.status==='failed'?'检查连接验证及失败原因后重试。':'查看流水与规则；符合条件的生成草稿后仍需人工复核。'}</span>}
   ]}/>
  </Card>}
  <Space wrap>{Object.entries(labels).map(([key,label])=><Button key={key} type={provider===key?'primary':'default'} onClick={()=>setProvider(key)}>{label}</Button>)}</Space>
  {provider==='alipay'&&<AlipayMerchantAuthorization reload={load}/>}
  {provider!=='alipay' && <Alert type="warning" message="仅保存申请/对接信息，不进行未实现的银行或微信接口调用；以后取得官方接口与认证材料后接入适配器。"/>}
  {provider==='alipay'&&!managed&&current&&<Alert type="warning" showIcon message="正在使用历史自带密钥连接，与商家扫码授权是两条独立接入方式" description="扫码确认同一商户后，将沿用本连接的账单、流水和草稿，并清除历史密钥；不读取平台收款资金作为其他企业账单。若暂未具备第三方应用，可保留当前连接，或主动停用旧接入。" action={<Button danger onClick={()=>Modal.confirm({title:'停用历史连接并清除本企业接入密钥？',content:'停止后不会再同步；账单、流水与凭证保留。此操作不影响平台收款和开票配置。重新接入须完成商家扫码授权。',okText:'确认停用并清除密钥',onOk:async()=>{await http.post('/company/transaction-connections/alipay/retire-legacy',{expected_revision:current.revision});await load();message.success('历史密钥已清除，业务记录保留')}})}>停用旧接入</Button>}/>}
  {provider==='alipay'&&<Button type="link" onClick={()=>setAdvanced(!advanced)}>{advanced?'收起高级设置':managed?'会计科目与同步设置':'高级设置与历史自带材料连接'}</Button>}
  <Card style={{display:provider==='alipay'&&!advanced?'none':undefined}} title={managed?'会计科目与同步设置':labels[provider]+'交易对接'}>
   <Form form={form} layout="vertical" onValuesChange={()=>setDirty(true)}>
    {!managed&&<>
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
    </>}
    <Form.Item name="funds_account_id" label="支付账户余额科目" extra="按科目ID关联，官方迁号/改名后保持关系；默认按唯一的“其他货币资金”科目预设"><Select allowClear showSearch optionFilterProp="label" options={options.filter(o=>accounts.find(a=>a.id===o.value)?.category==='asset')}/></Form.Item>
    <Form.Item name="funds_sub_account" label="余额明细科目名称"><Input placeholder="支付宝账户"/></Form.Item>
    <Form.Item name="bank_account_id" label="企业银行科目（提现/充值规则参考）"><Select allowClear options={options}/></Form.Item>
    <Form.Item name="bank_sub_account" label="实际企业银行明细"><Input/></Form.Item>
    <Form.Item name="auto_sync" label="每日北京时间09:30同步昨日资金" valuePropName="checked"><Switch disabled={provider!=='alipay'}/></Form.Item>
    <Form.Item name="auto_draft" label="同步后按唯一规则自动生成待复核草稿" valuePropName="checked"><Switch disabled={provider!=='alipay'}/></Form.Item>
    {!managed&&<Form.Item name="enabled" label="启用此企业连接" valuePropName="checked"><Switch disabled={provider!=='alipay'}/></Form.Item>}
    <Space><Button loading={busy} type="primary" onClick={()=>void save()}>保存并核验配置</Button>{!managed&&<Button loading={busy} onClick={()=>void save(true)}>先保存为停用配置</Button>}</Space>
   </Form>
  </Card>
  {managed&&current?.enabled&&<Space wrap><DatePicker value={day} onChange={d=>d&&setDay(d)}/><Button loading={busy} onClick={async()=>{setBusy(true);try{const r=await http.post('/company/transaction-connections/'+current.id+'/sync',{day:day.format('YYYY-MM-DD')});message.info(r.data.message);await loadProgress()}finally{setBusy(false)}}}>同步所选日期</Button></Space>}
  {current && provider==='alipay' && !managed && advanced && <Card title="历史材料上传与接口验证">
   <Space direction="vertical" style={{width:'100%'}}>{[...Object.keys(materialNames),...(current.settings.signing_mode==='public_key'?['alipay_public_key']:[])].map(kind=><Space key={kind}><span>{materialNames[kind]||'支付宝验签公钥'}</span><Tag>{current.material_status[kind]?'已保存':'待上传'}</Tag><Upload showUploadList={false} beforeUpload={async file=>{if(file.size>64000){message.error('单份材料限64KB');return false}const data=new FormData();data.append('file',file);data.append('expected_revision',String(current.revision));await http.post('/company/transaction-connections/'+provider+'/materials/'+kind,data);await load();return false}}><Button>上传/替换</Button></Upload></Space>)}</Space>
   <Space direction="vertical" style={{marginTop:12}}>{(current.validation.checks||[]).map((c:any,i:number)=><span key={i}><Tag color={c.ok?'green':'orange'}>{c.ok?'通过':c.required===false?'待在线确认':'待完善'}</Tag>{c.label} {c.message}</span>)}</Space>
   {current.validation.merchant_candidate && <Button onClick={()=>form.setFieldValue('merchant_id',current.validation.merchant_candidate)}>从应用证书带入本企业收款PID（保存后验证）</Button>}
   <Descriptions column={1}><Descriptions.Item label="接收通知地址">{current.settings.public_origin+current.notify_path}</Descriptions.Item><Descriptions.Item label="接口验证">{current.connection_test?.message||'尚未测试'}</Descriptions.Item><Descriptions.Item label="最近同步">{current.last_sync_at?localTime(current.last_sync_at):'尚未同步'}</Descriptions.Item></Descriptions>
   <Space wrap><DatePicker value={day} onChange={d=>d&&setDay(d)}/><Button loading={busy} onClick={async()=>{setBusy(true);try{const r=await http.post('/company/transaction-connections/'+current.id+'/test',{day:day.format('YYYY-MM-DD')},{timeout:20000});await load();await loadProgress();message.info(r.data.message)}finally{setBusy(false)}}}>只读接口验证（不入账）</Button><Button disabled={!current.enabled} loading={busy} onClick={async()=>{setBusy(true);try{const r=await http.post('/company/transaction-connections/'+current.id+'/sync',{day:day.format('YYYY-MM-DD')},{timeout:120000});await load();await loadProgress();message.info(r.data.message)}finally{setBusy(false)}}}>同步所选日期</Button></Space>
   <Alert style={{marginTop:12}} type="info" message="交易通知只触发权威资金查询，账单不主动推送全部流水。资金账单通常次日生成；无数据、失败、重复和草稿分别显示。通知URL不可当作OAuth回调或其他平台消息网关。"/>
  </Card>}
  {current&&provider==='alipay'&&advanced&&
   <Upload showUploadList={false} beforeUpload={async file=>{if(file.size>8*1024*1024){message.error('原账单限8MB');return false}const data=new FormData();data.append('file',file);const r=await http.post('/company/transaction-connections/'+current.id+'/statements',data,{timeout:60000});let note='';Modal.confirm({title:'人工来源：请先下载核对本企业原始资金账单',content:<Space direction="vertical"><span>未作为接口验签来源。哈希：{r.data.sha256}</span><Button onClick={()=>void downloadStatement(r.data.statement_id)}>下载原账单核对</Button><Input.TextArea placeholder="填写账户归属、原件来源及核验依据（至少8字）" onChange={e=>{note=e.target.value}}/></Space>,onOk:async()=>{if(note.trim().length<8){message.warning('请填写实际核验依据');throw new Error('需要核验依据')}await http.post('/company/transaction-statements/'+r.data.statement_id+'/confirm',{sha256:r.data.sha256,note:note.trim()});message.success('已记录人工来源核验；仍须按规则生成草稿并复核')}});return false}}><Button style={{marginTop:12}}>补充上传支付宝原始资金账单（需人工核来源）</Button></Upload>}
  {provider==='alipay' && <Card title="统一财务模板：自动继承，无需逐项初始化" extra={<Button onClick={()=>navigate('/financial-rules')}>管理企业财务规则</Button>}>
   <Alert showIcon type="info" message="交易对接负责账户与资金证据，分录复用本企业财务模板" description="企业已批准的有效模板优先，随后按企业准则使用系统默认模板；停用、科目改码及规则版本统一关联。特殊情况可直接引用已有模板，无需复制分录。暂记收付款会完整预填，但核实实际归属前不能复核过账。"/>
   <p>规则库 {library?.version || '加载中'}；{library?.precedence?.join(' → ')}</p>
   <Table<any> rowKey="key" size="small" pagination={false} dataSource={library?.rows || []} columns={[
    {title:'常规业务',dataIndex:'name'},{title:'自动识别的账务类型',render:(_,r)=>r.types.join('、')},
    {title:'使用状态与条件',render:(_,r)=><>{r.status}<br/>{r.condition || r.selected_template}</>},
    {title:'统一维护',render:(_,r)=>r.href?<Button size="small" onClick={()=>navigate(r.href)}>查看模板与依据</Button>:<span>按原交易证据核验</span>},
   ]}/>
   {current && <Button style={{marginTop:12}} onClick={()=>{if(dirty){message.warning('请先保存当前账户设置，再建立模板引用');return}setBinding({kind:'',value:''})}}>直接引用企业已有财务模板（特殊情况）</Button>}
  </Card>}
  <Collapse items={[{key:'scenario-evidence',label:'查看各场景的证据与判断说明',children:<Table<any> size="small" rowKey="key" dataSource={scenarios} pagination={false} columns={[{title:'场景',dataIndex:'name'},{title:'预判线索',dataIndex:'signals'},{title:'自动核验条件 / 例外',dataIndex:'require'},{title:'处理依据',dataIndex:'basis'}]}/>}]} />
  {current && <Collapse items={[{key:'legacy-overrides',label:'企业交易例外与历史精确规则（通常无需设置）',children:<Card title="本企业交易例外">
   <Alert type="info" message="这里仅保留企业有意设置的交易例外及历史兼容项。常规服务费、利息与收付款直接调用统一财务模板；引用保留模板身份、有效版本和停用状态，不复制分录。"/>
   <Table<any> rowKey="key" pagination={false} dataSource={rules} columns={[
    {title:'名称',render:(_,r)=><Input value={r.name} onChange={e=>setRules(rules.map(v=>v.key===r.key?{...v,name:e.target.value}:v))}/>},
    {title:'账务类型（精确）',render:(_,r)=><Input value={r.kind} onChange={e=>setRules(rules.map(v=>v.key===r.key?{...v,kind:e.target.value}:v))}/>},
    {title:'方向',render:(_,r)=><Select value={r.direction} options={[{value:'in',label:'收入资金'},{value:'out',label:'支出资金'}]} onChange={direction=>setRules(rules.map(v=>v.key===r.key?{...v,direction}:v))}/>},
    {title:'对方科目 / 引用模板',render:(_,r)=>r.template_source?<Tag>引用：{r.template_key}（跟随有效版本）</Tag>:<Select style={{width:190}} value={r.account_id} options={options} onChange={account_id=>setRules(rules.map(v=>v.key===r.key?{...v,account_id}:v))}/>},
    {title:'明细',render:(_,r)=>r.template_source?'使用统一模板明细':<Input value={r.sub_account} onChange={e=>setRules(rules.map(v=>v.key===r.key?{...v,sub_account:e.target.value}:v))}/>},
    {title:'启用',render:(_,r)=><Switch checked={r.enabled} onChange={enabled=>setRules(rules.map(v=>v.key===r.key?{...v,enabled}:v))}/>},
    {title:'操作',render:(_,r)=><Button danger onClick={()=>setRules(rules.filter(v=>v.key!==r.key))}>删除</Button>},
   ]} scroll={{x:1050}}/>
   <Space><Button onClick={()=>setRules([...rules,{key:crypto.randomUUID(),name:'企业补充规则',kind:'',direction:'out',account_id:null,sub_account:'',enabled:true}])}>新增精确规则</Button><Button loading={busy} onClick={()=>void save()}>保存规则及配置</Button><Button onClick={()=>navigate('/vouchers?transactions=1')}>查看同步、例外与生成草稿</Button></Space>
  </Card>}]} />}
  <Modal open={!!binding} title="引用已有财务模板，不复制分录" onCancel={()=>setBinding(null)} confirmLoading={busy} okText="保存引用" onOk={async()=>{
   const t=library?.template_options?.find((v:any)=>v.source+':'+v.key===binding?.value)
   if(!binding?.kind?.trim()||!t){message.warning('请选择模板并填写需要覆盖的精确账务类型');return}
   setBusy(true);try{await http.put('/company/transaction-connections/'+provider,{expected_revision:current.revision,rules:[...rules,{key:crypto.randomUUID(),name:t.name,kind:binding.kind.trim(),direction:t.direction,enabled:true,template_source:t.source,template_key:t.key}]});setBinding(null);await load();message.success('已保存模板引用，后续跟随该企业政策的有效版本')}finally{setBusy(false)}
  }}>
   <Alert type="info" message="仅直接引用资金证据足以支持的结算模板。需要履约、税额或分摊明细的模板，请在统一财务规则中结合原件使用。"/>
   <Input style={{marginTop:12}} placeholder="仅在特殊情况填写精确类型，例如企业专用收费类型" value={binding?.kind || ''} onChange={e=>setBinding({...binding,kind:e.target.value})}/>
   <Select style={{width:'100%',marginTop:12}} showSearch optionFilterProp="label" placeholder="选择已有企业模板 / 系统模板" value={binding?.value || undefined} onChange={value=>setBinding({...binding,value})} options={(library?.template_options || []).map((v:any)=>({value:v.source+':'+v.key,label:(v.source==='tenant'?'企业已批准 · ':'系统默认 · ')+v.name+' · '+v.version+(v.reason?' · '+v.reason:''),disabled:!v.compatible}))}/>
   <Button type="link" onClick={()=>navigate('/financial-rules')}>打开统一财务规则查看全部模板</Button>
  </Modal>
 </Space>
}

export function TransactionFeed({reviewVoucherId,embedded=false,onReviewed}:{reviewVoucherId?:number;embedded?:boolean;onReviewed?:()=>void}={}){
 const [reviewQuery,setReviewQuery]=useSearchParams()
 const targetVoucher=reviewVoucherId??Number(reviewQuery.get('review_voucher_id'))
 const [data,setData]=useState<any>({items:[],runs:[]}),[page,setPage]=useState(1),[selected,setSelected]=useState<React.Key[]>([]),[detail,setDetail]=useState<any>(null),[busy,setBusy]=useState(false)
 const navigate=useNavigate()
 async function load(){if(embedded)return;const r=await http.get('/transaction-feed',{params:{page,page_size:20}});setData(r.data)}
 useEffect(()=>{if(!Number.isSafeInteger(targetVoucher)||targetVoucher<=0)return;let active=true;void http.get('/vouchers/'+targetVoucher+'/transaction-review').then(async({data})=>{if(!data.transactions?.length){message.warning('该凭证没有交易接口来源');return}const r=await http.get('/transaction-feed/'+data.transactions[0].id+'/preview');if(active)setDetail(r.data)});return()=>{active=false}},[targetVoucher])
 useEffect(()=>{void load()},[page])
 useEffect(()=>{const timer=setInterval(()=>{if(!document.hidden)void load()},15000);return()=>clearInterval(timer)},[page])
 async function generate(ids:React.Key[]){setBusy(true);try{const r=await http.post('/transaction-feed/generate',{ids});message.info('新增草稿 '+r.data.filter((v:any)=>v.status==='draft').length+'；其余请查看例外或既有归属');await load();setSelected([])}finally{setBusy(false)}}
 return <Space direction="vertical" style={{width:'100%'}}>
  {!embedded&&<>
  <Alert type="info" showIcon message="接口资金记录 → 核来源/规则 → 生成草稿 → 人工复核 → 按凭证流程过账" description="不会将通知、交易账单和资金账单重复相加，不自动假定收入、成本或可抵扣税额。编号冲突、外币和缺业务规则集中作为例外。"/>
  <Space wrap><Button onClick={()=>navigate('/settings/transactions')}>本企业交易对接设置 / 同步账单</Button><Button onClick={()=>void load()}>刷新进度</Button>
   <Button loading={busy} type="primary" disabled={!data.items.some((r:any)=>r.ready&&!r.voucher_id)} onClick={()=>void generate(data.items.filter((r:any)=>r.ready&&!r.voucher_id).map((r:any)=>r.id))}>按企业模板处理本页可制证流水</Button>
   <Button loading={busy} disabled={!selected.length} onClick={()=>void generate(selected)}>生成所选草稿</Button>
   {data.platform_evidence_available&&<Button loading={busy} disabled={!data.items.some((r:any)=>r.voucher_id)} onClick={async()=>{setBusy(true);try{const r=await http.post('/transaction-feed/platform-evidence',{ids:data.items.filter((v:any)=>v.voucher_id).map((v:any)=>v.id)});message.info('新增订单补充附件 '+r.data.added+'，更新系统摘要 '+(r.data.updated_summaries||0)+'；'+r.data.message);await load()}finally{setBusy(false)}}}>补全本页草稿订单信息</Button>}</Space>
  {!!data.platform_activity?.length&&<Card title="本运营企业的平台付款/退款提示（不计入资金流水）">
   <Alert type="info" message="资金日账单T+1，平台订单提示先到达" description="仅显示与本企业已授权收款主体一致的最近7日最多50个已核验订阅订单及退款。平台状态不是官方资金流水，不能从提示直接制证；账单到达后按完整订单/交易/退款编号匹配，避免重复入账。"/>
   <Table<any> size="small" rowKey="id" dataSource={data.platform_activity} pagination={{pageSize:5}} scroll={{x:1000}} columns={[
    {title:'平台核验时间',dataIndex:'recorded_at',render:v=>localTime(v)},
    {title:'类型',dataIndex:'kind',render:v=>v==='refund'?'已核验退款':'已核验收款'},
    {title:'交易企业/抬头依据',render:(_,r)=><>{r.buyer_name}<br/>{r.name_basis}</>},
    {title:'平台/支付宝订单',render:(_,r)=><>{r.platform_order_no}<br/>{r.alipay_trade_no}<br/>{r.refund_request_no&&('退款请求 '+r.refund_request_no)}{r.provider_refund_no&&<><br/>{r.provider_refund_no}</>}</>},
    {title:'套餐/金额',render:(_,r)=><>{r.plan_name}<br/>{(r.amount_fen/100).toFixed(2)}元</>},
    {title:'资金账单',render:(_,r)=><Tag color={r.ledger_matched?'green':'orange'}>{r.ledger_matched?'已精确匹配':'待官方账单核对'}</Tag>}
   ]}/></Card>}
  <Table<any> rowKey="id" dataSource={data.items} rowSelection={{selectedRowKeys:selected,onChange:setSelected}} scroll={{x:1100}} pagination={{current:page,pageSize:20,total:data.total,onChange:setPage}} columns={[
   {title:'交易时间',dataIndex:'occurred_at'},{title:'类型',dataIndex:'kind'},{title:'交易/订单号',render:(_,r)=><>{r.transaction_no}<br/>{r.order_no}{(r.matching?.original_trade_no||r.matching?.source?.transaction_no)&&<div style={{fontSize:12,color:'#666'}}>原交易/业务号 {r.matching.original_trade_no||r.matching.source.transaction_no}</div>}</>},
   {title:'方向/金额',render:(_,r)=>(r.direction==='in'?'收入资金 ':'支出资金 ')+(r.amount_fen/100).toFixed(2)+' '+r.currency},
   {title:'交易企业',render:(_,r)=>r.platform_context?.kind==='fee'?'支付宝':r.platform_context?.buyer_name||r.counterparty||'待核对'},{title:'摘要',render:(_,r)=><>{r.description}{r.platform_context&&<><br/>平台订阅：{r.platform_context.plan_name}</>}</>},{title:'处理',render:(_,r)=>r.lifecycle?.voucher_missing?<Tag color="orange">{r.lifecycle.can_regenerate?'凭证已删除，待重新生成':'原凭证缺失，待核历史'}</Tag>:r.state==='pending'?(r.ready?(r.provisional?'可预填暂记草稿':'可自动生成草稿'):'待补证/规则例外'):statusLabels[r.state]||r.state},
   {title:'共用财务规则',render:(_,r)=><Space direction="vertical"><span>{r.rule_name} {r.rule_version}</span>{r.rule_href&&<Button size="small" onClick={()=>navigate(r.rule_href)}>查看统一模板</Button>}{r.provisional&&<Tag color="orange">业务归属待核实</Tag>}</Space>},
   {title:'例外 / 核验提示',render:(_,r)=>r.lifecycle?.message||(r.issues?.length?r.issues:r.warnings||[]).join('；')},{title:'操作',render:(_,r)=><Space><Button onClick={async()=>setDetail((await http.get('/transaction-feed/'+r.id+'/preview')).data)}>查看与预填 / 操作历史</Button>{r.voucher_id&&<Button onClick={()=>navigate('/vouchers/'+r.voucher_id)}>打开草稿/凭证</Button>}</Space>},
  ]}/>
  <Card title="任务与接收通知进度"><Table<any> rowKey="id" dataSource={data.runs} pagination={{pageSize:5}} columns={[{title:'日期',dataIndex:'period'},{title:'来源',dataIndex:'source',render:v=>({api:'接口拉取',request:'用户同步请求',file:'原账单文件',notify:'验签通知',platform_signal:'平台收款后资金查询'} as any)[v]||v},{title:'状态',dataIndex:'status',render:v=>statusLabels[v]||v},{title:'新增/重复/例外',render:(_,r)=>`${r.imported}/${r.duplicate}/${r.exceptions}`},{title:'结果/原因',dataIndex:'message'}]}/></Card>
  </>}
  <Modal width={900} open={!!detail} title="原始资金与凭证预填核验" onCancel={()=>{setDetail(null);setReviewQuery(q=>{const n=new URLSearchParams(q);n.delete('review_voucher_id');return n})}} footer={null}>{detail&&<Space direction="vertical" style={{width:'100%'}}>
   <Descriptions column={1}><Descriptions.Item label="资金来源">{detail.transaction_no||detail.order_no} · {detail.occurred_at}</Descriptions.Item><Descriptions.Item label="原账单哈希">{detail.source.sha256}</Descriptions.Item><Descriptions.Item label="业务场景">{detail.proposal.scenario?.name || '已有凭证'}；{detail.proposal.scenario?.require}</Descriptions.Item><Descriptions.Item label="判定依据">{detail.proposal.basis||'已有凭证归属，禁止重复生成'}</Descriptions.Item></Descriptions>
   {detail.proposal.matching&&<Descriptions column={1} title="原交易自动追溯（关联证据与记账审核分别核对）">
    <Descriptions.Item label="支付宝原交易 / 业务流水号">{detail.proposal.matching.original_trade_no||detail.proposal.matching.source?.transaction_no||'尚未唯一确定'}</Descriptions.Item>
    <Descriptions.Item label="原商户订单 / 退款请求">{detail.proposal.matching.original_order_no||detail.proposal.platform_context?.platform_order_no||'原商户订单待核'} · {detail.proposal.matching.source?.refund_request_no||detail.proposal.platform_context?.refund_request_no||'见原账单'}</Descriptions.Item>
    {detail.proposal.matching.source&&<Descriptions.Item label="编号来源">{detail.proposal.matching.source.method}；{detail.proposal.matching.source.external_key}；SHA-256 {detail.proposal.matching.source.statement_sha256}</Descriptions.Item>}
    {detail.proposal.matching.source?.merchant_reference&&<Descriptions.Item label="本笔账单商户标识">{detail.proposal.matching.source.merchant_reference}（退款行不直接视为原商户订单号）</Descriptions.Item>}
    <Descriptions.Item label="原凭证">{detail.proposal.matching.original_voucher_id?<Space><span>{detail.proposal.matching.original_voucher_no} · {detail.proposal.matching.original_status==='posted'?'已过账':'待复核/过账'}</span><Button size="small" onClick={()=>navigate('/vouchers/'+detail.proposal.matching.original_voucher_id)}>核对原交易凭证</Button></Space>:'尚未关联原凭证，先核原交易；编号已恢复不等于允许冲销'}</Descriptions.Item>
   </Descriptions>}
   {detail.proposal.matching?.original_voucher_id&&<Alert type="info" message="关联已找到，制证与入账分别检查" description={detail.proposal.ready?"可以先生成待复核退款草稿并自动关联原单。原单未过账或红票未核时，退款复核保持禁止；生成草稿不代表冲销已入账余额。":"先打开上方原交易凭证核对其状态、科目及实际业务。历史暂收草稿不能视为已确认收入；订阅应先采用预收/合同负债，按服务期分月确认。原单改动后须重新核退款分录，不能按金额猜配。"}/> }
   <Button onClick={()=>void downloadStatement(detail.source.statement_id)}>下载原始接口响应 / 导入账单（企业管理员）</Button>
   {detail.proposal.platform_context&&<Descriptions column={1} title="平台原订单补充依据（不替代官方资金账单）"><Descriptions.Item label="交易企业">{detail.proposal.platform_context.buyer_name} · {detail.proposal.platform_context.name_basis}</Descriptions.Item><Descriptions.Item label="订阅及订单">{detail.proposal.platform_context.plan_name} · {detail.proposal.platform_context.platform_order_no} · {detail.proposal.platform_context.alipay_trade_no}</Descriptions.Item><Descriptions.Item label="退款请求">{detail.proposal.platform_context.refund_request_no||'无'}</Descriptions.Item></Descriptions>}
   {detail.proposal.platform_context?.kind==='payment'&&<SubscriptionRevenue transactionId={detail.id}/>}
   <TransactionDocuments transactionId={detail.id}/>
   <TransactionOrderChain rows={detail.order_chain||[]} onOpen={id=>navigate('/vouchers/'+id)}/>
   <TransactionHistory detail={detail} onDone={async()=>{await load();setDetail((await http.get('/transaction-feed/'+detail.id+'/preview')).data)}}/>
   {detail.proposal.rule_name&&<Alert type="info" message={'引用财务规则：'+detail.proposal.rule_name+' · '+detail.proposal.rule_version} action={<Button onClick={()=>navigate(detail.proposal.rule_href||'/financial-rules')}>查看模板与依据</Button>}/>}
   {(detail.proposal.warnings||[]).map((v:string)=><Alert key={v} type="warning" showIcon message={v}/>)}
   {(detail.proposal.issues||[]).map((v:string)=><Alert key={v} type="warning" showIcon message={v}/>)}
   <Table<any> rowKey="account_id" size="small" dataSource={detail.proposal.entries} pagination={false} columns={[{title:'科目',render:(_,e)=>e.account_code+' '+e.account_name},{title:'明细',dataIndex:'sub_account'},{title:'摘要',dataIndex:'summary'},{title:'借方',dataIndex:'debit'},{title:'贷方',dataIndex:'credit'}]}/>
   {detail.proposal.associations?.length>0 && <Alert type="info" message={'完整交易/订单编号关联原件：'+detail.proposal.associations.map((a:any)=>a.document_id+(a.voucher_id?'（已制证，先核重复）':'')).join('、')}/>}
   <Space><Button disabled={!detail.proposal.ready} loading={busy} type="primary" onClick={async()=>{await generate([detail.id]);setDetail((await http.get('/transaction-feed/'+detail.id+'/preview')).data)}}>按当前规则生成完整草稿</Button>
   <Button onClick={()=>navigate(detail.proposal.rule_href||'/financial-rules')}>查看 / 调整统一财务模板</Button>
   {detail.voucher_id&&<><Button onClick={()=>navigate('/vouchers/'+detail.voucher_id)}>核对/修改凭证</Button><TransactionReviewWorkflow voucherId={detail.voucher_id} salesConfirmation={detail.proposal.sales_confirmation_required} onChanged={()=>{onReviewed?.();void load();void http.get('/transaction-feed/'+detail.id+'/preview').then(r=>setDetail(r.data))}}/></>}
   </Space><Alert type="info" message={detail.review_hint}/>
  </Space>}</Modal>
 </Space>
}
