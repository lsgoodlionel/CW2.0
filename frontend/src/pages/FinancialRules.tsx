import { FillDetails } from './IndustryPackControl'
import AccountMigrationReview, { MigrationPlan } from '../components/AccountMigrationReview'
import FinancialAutomationOverview, { AutomationProfile, AccountPolicy, AccountPolicyDetails } from '../components/FinancialAutomationOverview'
import { useEffect, useState } from 'react'
import { Alert, Button, Card, Form, Input, Modal, Select, Space, Table, Tag, Tabs, Tooltip, message } from 'antd'
import { Link, useSearchParams } from 'react-router-dom'
import { http, Account } from '../api'

type Line = { side: 'debit' | 'credit'; account_code: string; template_code?:string; amount_basis: 'manual' | 'net' | 'tax' | 'gross'; sub_account_name?: string; note?: string }
type Rule = { id: number; name: string; version: number; status: string; signal: string; role: string; event: string; lines: Line[]; rationale: string }
type ReferenceLink = { document_id: string; page: number; label: string }
type Preset = Omit<Rule, 'id' | 'version' | 'status'> & { code: string; standard: string; required_evidence: string; source_note: string; references: ReferenceLink[] }
type ReferenceDocument = { id: string; title: string; authority: string; standard: string; category: string; status: string; pdf_url: string; official_url: string; pages: number; sha256: string; description: string }
type StandardAccount = { code: string; name: string; category: string; page?: number; section_page?: number; current_name?: string; current_code_by_name?: string; voucher_entry_count: number; migration_blocker: boolean; status: string; migration_action?:string; migration_reason?:string }
type AccountComparison = { standard: 'small' | 'enterprise'; source_title: string; source_url: string; catalog_status: string; migration: { blocking_code_collisions: number; voucher_entry_count: number; unmapped_legacy_accounts: { code: string; name: string; voucher_entry_count: number }[]; report_status: string }; accounts: StandardAccount[] }
type AccountPack = { standard: string; industry: string; mode: string; accounts: StandardAccount[] }
type PackRule = Preset & { disabled: boolean; usable: boolean; overridden:boolean; override_name:string|null; override_id:number|null; override_version:number|null; unavailable_reasons:string[]; matching_basis?:string[]; activation_state?:string }
type PackCatalog = { standard: string | null; industry: string; industry_label:string; pack_version: string; rules: PackRule[] }
type Coverage = { account_count: number; subaccount_count: number; auto_account_count: number; policy_covered_count?:number; policy_subaccount_count?:number;
  accounts: { code: string; name: string; active: boolean; report_key:string|null; auto_candidate: boolean; rule_count:number;
    policy?:AccountPolicy; subaccounts: { code: string; name: string; active: boolean; rule_count:number; usable_count:number; policy?:AccountPolicy }[] }[] }
const signals = ['采购预付', '办公用品暂估', '审计服务', '财务代理', '公务用车', '业务招待', '银行账户管理费', '银行手续费', '银行利息', '服务器租赁', '车辆租赁', '通讯服务', '车辆燃油', '技术服务', '办公租赁', '软件服务', '办公用品', '物业服务', '办公电费', '办公水费', '差旅服务', '办公维修', '广告推广', '销售运输', '借款利息', '生产材料', '库存商品采购', '股东出资', '短期借款到账', '短期借款归还', '客户回款', '供应商付款', '工资发放', '税费缴纳', '备用金借支', '报销款支付', '支付可退押金', '收取可退押金', '员工归还备用金']
const events = [{ value: 'invoice_only', label: '仅取得发票' }, { value: 'payment_confirmed', label: '已核实付款' }, { value: 'unpaid', label: '尚未付款' }, { value: 'reimbursement', label: '费用报销' }, { value: 'service_fulfilled', label: '服务已履约' }, { value: 'advance_fulfilled', label: '预收服务已履约' }, { value: 'bank_interest_received', label: '银行利息已入账' }, { value: 'inventory_received_paid', label: '存货验收入库且已付款' }, { value: 'inventory_received_unpaid', label: '存货验收入库尚未付款' }, { value: 'bank_transaction_confirmed', label: '银行回单用途已核实' }]
const statusLabel: Record<string, string> = { draft: '待审批', approved: '已批准', retired: '已停用' }

export default function FinancialRules() {
  const [searchParams, setSearchParams] = useSearchParams()
  const param = (key:string) => searchParams.get(key) || ''
  const update = (values:Record<string,string>, replace=false) => {
    const next = new URLSearchParams(searchParams)
    Object.entries(values).forEach(([k,v]) => v ? next.set(k,v) : next.delete(k))
    setSearchParams(next, {replace})
  }
  const tabs = ['auto','catalog','coverage','editor','versions','feedback','references','migration','reader']
  const activeTab = tabs.includes(param('tab')) ? param('tab') :
    param('preset') || param('signal') ? 'editor' : 'auto'
  const advanced = param('advanced') === '1' || ['editor','feedback','references','migration','reader'].includes(activeTab)
  const setActiveTab = (tab:string) => update({tab})
  const pagination = (name:string, pageSize:number, count=Infinity) => ({pageSize, showSizeChanger:false,
    current:Math.min(Math.max(1,Math.ceil(count/pageSize)),Math.max(1, Math.floor(Number(param(name))) || 1)), onChange:(n:number) => update({[name]:String(n)},true)})
  const [migrationPlan, setMigrationPlan] = useState<MigrationPlan|null>(null)
  const prepareMigration = async () => {
    try { const {data}=await http.get<MigrationPlan>('/financial-rules/account-migration'); setMigrationPlan(data) }
    catch { message.error('迁移预览读取失败，请核对企业准则') }
  }
  const applyMigration = async (ids:number[], syncSubaccounts:boolean) => {
    if (!migrationPlan) return
    setSaving(true)
    try { const {data}=await http.post('/financial-rules/account-migration',{token:migrationPlan.token,account_ids:ids,sync_subaccounts:syncSubaccounts});setMigrationPlan(null);reload();message.success(data.message || '缺科目及所选编号已处理，历史关联保留，请复核报表和账簿') }
    catch(e:any) { message.error(e.response?.data?.detail || '迁移失败，请刷新预览') }
    finally {setSaving(false)}
  }
  const [revision, setRevision] = useState(0)
  const reload = () => setRevision(v => v + 1)
  const [rules, setRules] = useState<Rule[]>([])
  const [presets, setPresets] = useState<Preset[]>([])
  const [pack, setPack] = useState<PackCatalog | null>(null)
  const [automation, setAutomation] = useState<AutomationProfile|null>(null)
  const [automationError,setAutomationError] = useState(false)
  const [coverage, setCoverage] = useState<Coverage | null>(null)
  const [coverageError, setCoverageError] = useState(false)
  const [selectedPreset, setSelectedPreset] = useState<Preset | null>(null)
  const [accounts, setAccounts] = useState<Account[]>([])
  const [saving, setSaving] = useState(false)
  const [preview, setPreview] = useState<Rule | null>(null)
  const [references, setReferences] = useState<ReferenceDocument[]>([])
  const [accountComparison, setAccountComparison] = useState<AccountComparison | null>(null)
  const accountStandard = param('standard') || pack?.standard || 'small'
  const filtered = param('filter') === '1'
  const packIndustry = param('industry') || pack?.industry || 'general'
  const [migrationError, setMigrationError] = useState(false)
  const [accountPack, setAccountPack] = useState<AccountPack | null>(null)
  const referenceFilter = param('refs') || '全部'
  const openReference = (link: ReferenceLink) =>
    update({tab:'reader', from:activeTab, doc:link.document_id, page:String(link.page)})
  const [form] = Form.useForm()
  const formLines = Form.useWatch('lines',form) as Line[] | undefined
  const refresh = async () => { const { data } = await http.get<Rule[]>('/financial-rules'); setRules(data) }
  const fillPreset = (preset: Preset) => {
    setSelectedPreset(preset)
    update({tab:"editor",preset:preset.code})
    form.setFieldsValue({ name: preset.name, signal: preset.signal, role: preset.role,
      event: preset.event, lines: preset.lines.map((line) => ({ ...line })), rationale: preset.rationale })
  }
  const refreshPack = async () => { const { data } = await http.get<PackCatalog>('/financial-rules/packs'); setPack(data) }
  const refreshCoverage = async () => {
    try { const { data } = await http.get<Coverage>('/financial-rules/coverage'); setCoverage(data); setCoverageError(false) }
    catch { setCoverageError(true) }
  }
  useEffect(() => {
    void refresh(); void refreshPack(); void refreshCoverage()
    let active = true
    http.get<AutomationProfile>('/financial-rules/automation').then(({data})=>{if(active){setAutomation(data);setAutomationError(false)}})
      .catch(()=>{if(active)setAutomationError(true)})
    http.get<Account[]>('/accounts').then(({ data }) => setAccounts(data.filter((a) => a.is_active)))
    return ()=>{active=false}
  }, [revision])
  useEffect(() => {
    window.addEventListener('focus', reload)
    return () => window.removeEventListener('focus', reload)
  }, [])
  useEffect(() => {
    http.get<ReferenceDocument[]>('/financial-rules/references').then(({ data }) => setReferences(data))
    http.get<Preset[]>('/financial-rules/presets').then(({ data }) => setPresets(data))
  }, [])
  useEffect(() => {
      const data = presets
      if (!data.length) return
      const code = searchParams.get('preset')
      const selected = data.find((item) => item.code === code)
      if (selected?.code && selected.code === selectedPreset?.code) return
      if (!selected) setSelectedPreset(null)
      if (selected) {
        setSelectedPreset(selected)
        form.setFieldsValue(selected)
      }
      else if (searchParams.get('signal')) form.setFieldsValue({
        signal: searchParams.get('signal'), role: searchParams.get('role'), event: searchParams.get('event'),
      })
  }, [presets, searchParams.get('preset'), searchParams.get('signal'),searchParams.get('role'),searchParams.get('event')])
  const switchPack = async (item: PackRule) => {
    await http.put(`/financial-rules/packs/${item.code}`, { disabled: !item.disabled })
    message.success(item.disabled ? '系统规则已启用' : '系统规则已停用，历史记录保留')
    await refreshPack()
    await refreshCoverage()
  }
  const create = async () => {
    const values = await form.validateFields()
    setSaving(true)
    try { await http.post('/financial-rules', values); message.success('已保存待审批版本'); form.resetFields(); setSelectedPreset(null); update({tab:'versions',version:'',vp:'',preset:'',signal:'',role:'',event:''}); await refresh() }
    finally { setSaving(false) }
  }
  const approve = async (rule: Rule, note: string) => {
    if (note.trim().length < 10) { message.error('请填写至少 10 字的财务口径确认说明'); throw new Error('请填写财务口径确认说明') }
    await http.post(`/financial-rules/${rule.id}/approve`, { confirmed_accounting_policy: true, approval_note: note.trim() })
    message.success('已批准'); reload()
  }
  const confirmApproval = (rule: Rule) => {
    let note = ''
    Modal.confirm({ title: `批准 ${rule.name} v${rule.version}？`,
      content: <Space direction="vertical"><span>确认本账套科目、税务和结算口径，批准后停用同名旧版本。</span><Input.TextArea rows={3} maxLength={500} placeholder="填写财务口径确认说明，至少 10 字" onChange={(e) => { note = e.target.value }} /></Space>,
      onOk: () => approve(rule, note),
    })
  }
  const retire = async (rule: Rule) => { await http.post(`/financial-rules/${rule.id}/retire`); message.success('已停用，历史版本仍保留'); reload() }
  const downloadFeedback = async () => {
    const { data } = await http.get('/financial-rules/model-feedback/export')
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
    const link = document.createElement('a'); link.href = url; link.download = 'cw2-model-feedback-aggregate.json'; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 30000)
    message.success('已下载当前账套脱敏汇总；发布为规则前仍须财务审批')
  }
  const downloadMigrationPreview = () => {
    if (!accountComparison) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(accountComparison, null, 2)], { type: 'application/json' }))
    const link = document.createElement('a'); link.href = url; link.download = `cw2-account-preview-${accountStandard}.json`; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 30000)
  }
  useEffect(() => {
    if (activeTab !== 'migration' || !pack) return
    let active = true
    setMigrationError(false)
    Promise.all([
      http.get<AccountComparison>('/financial-rules/standard-accounts', {params:{standard:accountStandard}}),
      http.get<AccountPack>('/financial-rules/account-pack', {params:{standard:accountStandard,industry:packIndustry}})
    ]).then(([comparison,chosen]) => { if (active) { setAccountComparison(comparison.data); setAccountPack(chosen.data) } })
      .catch(() => { if (active) setMigrationError(true) })
    return () => { active = false }
  }, [accountStandard, packIndustry, activeTab, !!pack, revision])
  const migrationReady = accountComparison?.standard === accountStandard && accountPack?.standard === accountStandard && accountPack?.industry === packIndustry
  const migrationRows = migrationReady ? accountComparison?.accounts.filter(a => !filtered || accountPack?.accounts.some(b => b.code === a.code)) || [] : []
  const currentReference = references.find((item) => item.id === param('doc'))
  const page = Math.max(1, Math.min(currentReference?.pages || 1, parseInt(param('page'),10) || 1))
  const query = param('q').trim()
  const coverageRows = coverage?.accounts.filter(a => (!param('unmapped') || !a.report_key) &&
    [a.name,a.code,...a.subaccounts.flatMap(s => [s.code,s.name])].some(v => v.includes(param('cq').trim()))) || []
  const baseline = pack?.rules.filter(rule => rule.usable) || []
  const newAccountRule = (code:string, detail='') => {
    setSelectedPreset(null)
    update({tab:'editor',preset:'',signal:'',role:'',event:''})
    form.resetFields()
    form.setFieldsValue({lines:[{side:'debit',account_code:code,sub_account_name:detail,amount_basis:'manual'},
      {side:'credit',amount_basis:'manual'}]})
  }
  const drill = (code:string, detail='') => update({tab:'catalog',parent:code,detail,q:'',rp:'',unavailable:''})
  const catalog = pack?.rules.filter(rule => (!param('parent') || rule.lines.some(line =>
    line.account_code === param('parent') && (!param('detail') || line.sub_account_name === param('detail')))) && (!param('unavailable') || !rule.usable) &&
    [rule.code, rule.name, rule.signal, ...rule.lines.flatMap(line => [line.account_code,line.sub_account_name || ''])].some(v => v.includes(query))) || []
  return <Space direction="vertical" style={{ width: '100%' }} size="middle">
    <Space wrap>
      <Link to="/settings/registration" target="_blank">{pack?.industry_label || '主营行业'}</Link>
      <Link to="/settings/finance" target="_blank">{pack?.standard === 'small' ? '小企业会计准则' : pack?.standard === 'enterprise' ? '企业会计准则' : '设置准则'}</Link>
      <Link to="/accounts" target="_blank">管理科目</Link>
      <Button size="small" onClick={()=>update({advanced:advanced?'':'1',tab:advanced?'auto':activeTab})}>{advanced?'收起高级设置':'特殊情况与高级设置'}</Button>
      {advanced && <details><summary style={{cursor:'pointer'}}>手工补齐明细工具</summary><FillDetails after={reload}/></details>}
    </Space>
    <Tabs activeKey={activeTab} onChange={setActiveTab} items={[
      { key: 'auto', label: '企业自动方案' }, { key: 'catalog', label: '适用规则包' }, { key: 'coverage', label: '科目覆盖' },
      { key: 'versions', label: '默认与例外版本' },
      ...(advanced ? [{ key: 'editor', label: '例外规则调整' }, { key: 'feedback', label: '模型反馈' }, { key: 'migration', label: '科目迁移对照' }, { key: 'references', label: '法规目录' }] : []),
      ...(activeTab === 'reader' ? [{key:'reader',label:'原文预览'}] : []),
    ]} />
    {activeTab === 'references' ? <>
      <Alert type="info" showIcon message="财税法规与执行指引库" description="PDF 随当前版本保存，支持在线预览和下载。条文须结合生效时间、企业执行准则及真实业务核对；目录链接只提示参考位置，不等于自动批准分录。" />
      <Card title="分类查看">
        <Select value={referenceFilter} onChange={v => update({refs:v},true)} style={{ width: 210, marginBottom: 16 }} options={['全部', '小企业会计准则', '企业会计准则', '通用'].map((value) => ({ value, label: value }))} />
        <Table rowKey="id" size="small" pagination={false} dataSource={references.filter((item) => referenceFilter === '全部' || item.standard === referenceFilter)} columns={[
          { title: '层级', render: (_: unknown, item: ReferenceDocument) => `${item.standard} / ${item.category}` },
          { title: '文件', dataIndex: 'title' }, { title: '发布机关', dataIndex: 'authority' },
          { title: '页数', dataIndex: 'pages' },
          { title: '操作', render: (_: unknown, item: ReferenceDocument) => <Space><Button size="small" onClick={() => openReference({document_id:item.id,page:1,label:item.title})}>预览</Button><a href={item.pdf_url} download>下载 PDF</a><a href={item.official_url} target="_blank" rel="noreferrer">官方原文</a></Space> },
        ]} />
      </Card>
    </> : activeTab === 'reader' ? <>
      <Space wrap><Button onClick={() => setActiveTab(tabs.includes(param('from')) ? param('from') : 'references')}>返回来源页</Button>
        {currentReference && <a href={currentReference.pdf_url} download>下载 PDF</a>}</Space>
      {!currentReference && references.length > 0 && <Alert type="warning" message="目录中没有这份文件，请返回重新选择" />}
      {currentReference && <Card title={`${currentReference.title} · 第 ${page} 页`} extra={<a href={currentReference.official_url} target="_blank" rel="noreferrer">核对财政部原文</a>}>
        <p>{currentReference.description} · SHA-256：<code>{currentReference.sha256}</code></p>
        <iframe title={currentReference.title} src={`${currentReference.pdf_url}#page=${page}`} style={{ width: '100%', height: '70vh', border: '1px solid #ddd' }} />
      </Card>}
    </> : activeTab === 'migration' ? <>
      <Card title="准则科目目录与旧账迁移预览">
        <Select value={accountStandard} style={{ width: 200, marginBottom: 12 }} options={[{ value: 'small', label: '小企业会计准则' }, { value: 'enterprise', label: '企业会计准则' }]}
          onChange={v => update({standard:v,mp:''},true)} />
        <Button type="primary" onClick={prepareMigration}>补齐缺科目并调整官方编号</Button>
        <AccountMigrationReview plan={migrationPlan} displayedStandard={accountStandard} saving={saving}
          close={()=>setMigrationPlan(null)} submit={applyMigration} />
        <Button onClick={() => update({industry:'',standard:'',filter:'1',mp:''},true)}>跟随企业设置</Button>
        <Button style={{ marginLeft: 8, marginBottom: 12 }} onClick={downloadMigrationPreview} disabled={!migrationReady || migrationError}>导出只读迁移预览</Button>
        {migrationError && <Alert type="error" message="迁移对照读取失败，请重新读取" action={<Button onClick={reload}>重试</Button>}/>}
        <Alert type="warning" showIcon message={accountComparison?.catalog_status || '加载中'} description={`预览不修改历史账务。当前账套已有 ${accountComparison?.migration.voucher_entry_count ?? '—'} 条凭证分录；${accountComparison?.migration.blocking_code_collisions ?? '—'} 项仍需核对。保留身份的安全迁号可包含已用科目，不自动改含义。${accountComparison?.migration.report_status || ''}`} style={{ marginBottom: 12 }} />
        <p>{accountComparison?.source_title} · <a href={accountComparison?.source_url} target="_blank" rel="noreferrer">查看原文来源</a></p>
        <p><Link to="/accounts">管理当前账套科目</Link> · <Button type="link" onClick={() => setActiveTab('coverage')}>查看规则覆盖</Button></p>
        <p>目录外既有或自设科目：{accountComparison?.migration.unmapped_legacy_accounts.length ?? '—'} 个。系统保留其身份与历史引用；仅含义不明或有引用的占号项需核对，不要求逐项改成官方科目。</p>
        <Space style={{ marginBottom: 12 }}><Button onClick={() => update({filter:filtered?'':'1',mp:''},true)}>{filtered ? "显示全部" : "仅行业建议"}</Button><Select value={packIndustry} onChange={v => update({industry:v,filter:'1',mp:''},true)} style={{ width: 190 }} options={[
          ['general', '一般'], ['technology', '科技'], ['manufacturing', '制造'], ['trade', '商贸'], ['service', '服务'],
          ['hospitality','住宿餐饮'], ['logistics','物流运输'], ['finance', '金融'], ['insurance', '保险'], ['construction', '建筑'], ['agriculture', '农业'], ['energy', '能源'], ['leasing', '租赁'],
        ].map(([value, label]) => ({ value, label }))} /><span>建议目录 {accountPack?.accounts.length ?? '—'} 项；仅供筛选，不自动增设科目。</span></Space>
        <Table rowKey="code" size="small" loading={!migrationReady && !migrationError} dataSource={migrationRows} pagination={pagination('mp',15,migrationRows.length)} columns={[
          { title: '类别', dataIndex: 'category' }, { title: '官方编号', dataIndex: 'code' }, { title: '官方科目', dataIndex: 'name' },
          { title:'同名编号', render:(_,r:StandardAccount) => r.current_code_by_name ? <Link to={'/accounts?code='+encodeURIComponent(r.current_code_by_name)}>{r.current_code_by_name}</Link> : '—'}, { title: '当前同码科目', render: (_: unknown, item: StandardAccount) => item.current_name || '—' },
          { title: '对照', render: (_: unknown, item: StandardAccount) => <Tooltip title={item.migration_reason || '查看调整预览核对处理依据'}><Tag color={item.migration_blocker ? 'red' : item.status === '一致' ? 'green' : 'orange'}>{item.status}{['create','update'].includes(item.migration_action || '') && !item.migration_blocker ? ' · 可预览处理' : ''}{item.voucher_entry_count ? ` · 已用 ${item.voucher_entry_count} 笔` : ''}</Tag></Tooltip> },
          { title: '原文', render: (_: unknown, item: StandardAccount) => item.section_page ? <Button size="small" onClick={() => openReference({ document_id: 'small_appendix', page: item.section_page!, label: item.name })}>账务处理 · 第 {item.section_page} 页</Button> : <a href={accountComparison?.source_url} target="_blank" rel="noreferrer">应用指南目录</a> },
        ]} />
      </Card>
    </> : <>
    {activeTab === 'auto' && <FinancialAutomationOverview profile={automation} error={automationError} refresh={reload} navigate={setActiveTab}/>}
    {activeTab === 'catalog' && <>
    <Alert type="info" showIcon message="适用规则包已按企业信息自动匹配，无需复制初始化" description="这是系统默认业务规则。企业特殊口径才需要建立账套覆盖版本；人工停用保持有效。业务发生时按原件条件决定能否制证，生成后不自动过账；切换准则不会改写既有账务。" />
    <Card title={`当前适用规则包 · ${pack?.pack_version || '加载中'}`}>
      <p>{pack?.standard === 'small' ? '小企业会计准则' : pack?.standard === 'enterprise' ? '企业会计准则' : '请先设置执行会计准则'} · 行业档案：{pack?.industry_label || '待识别'} · {pack?.rules.filter((rule) => !rule.disabled && rule.usable).length || 0} 条可用自动候选</p>
      <Space wrap style={{marginBottom:12}}>
        <Input allowClear placeholder="搜索业务、科目编号或明细" value={param('q')} onChange={e => update({q:e.target.value,rp:''},true)}/>
        <Button onClick={() => update({unavailable:param('unavailable')?'':'1',rp:''},true)}>{param('unavailable')?'显示全部':'仅看不可用项'}</Button>
      </Space>
      {param('parent') && <p>匹配一级科目 {param('parent')} {param('detail')}　<Button size="small" onClick={() => setActiveTab('coverage')}>返回科目覆盖</Button> <Button size="small" onClick={() => update({parent:'',detail:'',rp:''})}>清除科目条件</Button></p>}
      <Table rowKey="code" size="small" dataSource={catalog} scroll={{x:1000}} pagination={pagination('rp',10,catalog.length)} columns={[
        { title: '业务', dataIndex: 'name' }, { title: '条件', render: (_: unknown, item: PackRule) => `${item.signal} · ${events.find((e) => e.value === item.event)?.label || item.event}` },
        { title:'分录', render:(_:unknown,item:PackRule) => item.lines.map((l,i) => <div key={i}>
          {l.side === 'debit' ? '借' : '贷'} {l.account_code ? <Link target="_blank" to={'/accounts?code='+encodeURIComponent(l.account_code)}>{l.account_code} {l.sub_account_name}</Link> : '待匹配'}{l.template_code && l.account_code !== l.template_code && <small>（系统原编号 {l.template_code}）</small>}
        </div>) },
        { title:'状态', render:(_:unknown,item:PackRule) => <>
          <Tag color={item.usable?'green':item.activation_state==='pending_details'?'blue':'default'}>{item.activation_state==='overridden'?'企业例外版本优先':item.disabled?'人工停用':item.activation_state==='pending_details'?'使用时自动准备明细':item.usable?'已自动启用':'需核对例外'}</Tag>
          {item.override_id && <Button type="link" onClick={() => update({tab:'versions',version:String(item.override_id),vp:''})}>{item.override_name} v{item.override_version}</Button>}
          {item.unavailable_reasons?.map(reason => <div key={reason}>{reason}</div>)}
        </> },
        { title:'依据', render:(_:unknown,item:PackRule) => <details><summary style={{cursor:'pointer'}}>条件与原文</summary>
          {item.matching_basis?.map((reason,i)=><p key={i}>{reason}</p>)}<p>{item.rationale}</p><p>{item.required_evidence}</p><p>{item.source_note}</p>
          {item.references?.map((link,i) => <Button key={i} size="small" onClick={() => openReference(link)}>{link.label}</Button>)}
        </details> },
        { title: '特殊调整', render: (_: unknown, item: PackRule) => <details><summary style={{cursor:'pointer'}}>仅例外时调整</summary><Space direction="vertical"><Button size="small" onClick={() => fillPreset(item)}>新建账套覆盖版本</Button><Button size="small" onClick={() => void switchPack(item)}>{item.disabled ? '恢复系统规则' : '停用此规则'}</Button></Space></details> },
      ]} />
    </Card>
    </>}
    {activeTab === 'coverage' && <Card title="当前账套科目与规则覆盖">
      <p>一级科目 {coverage?.account_count ?? '—'} 个、明细 {coverage?.subaccount_count ?? '—'} 个；通用核验覆盖 {coverage?.policy_covered_count ?? '—'} 个一级科目和 {coverage?.policy_subaccount_count ?? '—'} 个明细，无需逐项设置。业务制证模板直接涉及 {coverage?.auto_account_count ?? '—'} 个一级科目，仍须满足原件、用途和期间条件。</p>
      <Button onClick={() => update({tab:'migration',filter:'1'})}>对照准则科目与行业目录</Button>
      <p>会小企与税务归集根据名称和类别对应科目，仅用于归集核对，不代表企业准则正式报表。</p>
      <Space wrap style={{marginBottom:12}}>
        <Input allowClear placeholder="搜索编号、科目或明细" value={param('cq')} onChange={e => update({cq:e.target.value, cp:''},true)}/>
        <Button onClick={() => update({unmapped:param('unmapped')?'':'1',cp:''},true)}>{param('unmapped')?'显示全部':'仅看无映射'}</Button>
      </Space>
      {coverageError && <Alert type="warning" message="科目覆盖未能刷新" action={<Button onClick={refreshCoverage}>重新读取</Button>}/>}
      <Table rowKey="code" size="small" loading={!coverage && !coverageError} scroll={{x:720,scrollToFirstRowOnChange:false}} dataSource={coverageRows}
        locale={{emptyText:coverageError?'读取失败，请重试':'没有符合条件的科目'}}
        pagination={pagination('cp',12,coverageRows.length)} columns={[
        { title: '科目', width:180, render: (_, item) => <Link target="_blank" to={'/accounts?code='+encodeURIComponent(item.code)}>{item.code} {item.name}{!item.active && '（停用）'}</Link> },
        { title: '明细科目', render: (_, item) => item.subaccounts.length ?
          <details><summary style={{cursor:'pointer'}}>{item.subaccounts.length} 项</summary>{item.subaccounts.map(s =>
            <div key={s.code}>{s.code} {s.name} · {s.rule_count ? <Button type="link" size="small" onClick={() => drill(item.code,s.name)}>{s.usable_count}/{s.rule_count} 条可用业务模板</Button> : <span>沿用父科目通用核验</span>}{!s.active && '（停用）'}<AccountPolicyDetails policy={s.policy}/>{advanced && <Button size="small" onClick={() => newAccountRule(item.code,s.name)}>特殊口径调整</Button>}</div>)}</details> : '—' },
        { title:'会小企与税务归集', render:(_,item) => item.report_key ? '已映射' : <Tag color="orange">无映射</Tag> },
        { title: '系统核验与业务模板', render: (_, item) => <Space direction="vertical" size={2}>
          <AccountPolicyDetails policy={item.policy}/>
          {item.rule_count ? <Button type="link" onClick={() => drill(item.code)}>{item.rule_count} 条业务预设{item.auto_candidate?' · 有可用规则':''}</Button> : <span>特殊业务按证据判断，无需先建规则</span>}
          {advanced && <Button size="small" onClick={() => newAccountRule(item.code)}>特殊口径调整</Button>}
        </Space> },
      ]} />
    </Card>}
    {activeTab === 'feedback' && <Card title="模型建议人工反馈"><Space direction="vertical"><span>智能收集页可记录采纳、修正或拒绝。此处导出受控标签与科目计数，供开发者总结；不含原始票据、姓名或税号，也不会自动发布财务规则。</span><Button onClick={() => void downloadFeedback()}>下载当前账套脱敏反馈包</Button></Space></Card>}
    {activeTab === 'editor' && <Card title="新增财务规则版本">
      <Space direction="vertical" style={{ width: '100%', marginBottom: 16 }}>
        <Select value={selectedPreset?.code} allowClear showSearch optionFilterProp="label" placeholder="从初始模板填入（仍需修改并审批）" style={{ width: 380 }} options={presets.map((p) => ({ value: p.code, label: (p.standard === "enterprise" ? "企业 · " : "小企业 · ") + p.name }))} onChange={(code?: string) => {
          const preset = presets.find((p) => p.code === code) || null
          if (preset) fillPreset(preset)
          else { setSelectedPreset(null); update({preset:'',tab:'editor'},true) }
        }} />
        {selectedPreset && <Alert type="info" showIcon message="使用前应核对的证据" description={<><p>{selectedPreset.required_evidence}</p><p>{selectedPreset.source_note}</p>{selectedPreset.references?.map((link) => <Button key={link.document_id+link.label} size="small" onClick={() => openReference(link)}>{link.label} · 第 {link.page} 页</Button>)}</>} />}
      </Space>
      <Form form={form} layout="vertical" initialValues={{ role: 'buyer', event: 'unpaid', lines: [{ side: 'debit', amount_basis: 'manual' }, { side: 'credit', amount_basis: 'manual' }] }}>
        <Space wrap>
          <Form.Item name="name" label="规则名称" rules={[{ required: true }]}><Input maxLength={100} placeholder="同名递增版本" /></Form.Item>
          <Form.Item name="signal" label="业务标签" rules={[{ required: true }]}><Select style={{ width: 170 }} options={signals.map((v) => ({ value: v, label: v }))} /></Form.Item>
          <Form.Item name="role" label="本公司角色" rules={[{ required: true }]}><Select style={{ width: 140 }} options={[{ value: 'buyer', label: '购方' }, { value: 'seller', label: '销方' }, { value: 'neutral', label: '银行往来' }]} /></Form.Item>
          <Form.Item name="event" label="业务事件" rules={[{ required: true }]}><Select style={{ width: 160 }} options={events} /></Form.Item>
        </Space>
        <Form.Item name="rationale" label="财务批准依据" rules={[{ required: true }]}><Input.TextArea rows={2} maxLength={500} /></Form.Item>
        <Form.List name="lines">{(fields, { add, remove }) => <>
          {fields.map((field) => <Space key={field.key} wrap align="baseline">
            <Form.Item name={[field.name, 'side']} label="方向" rules={[{ required: true }]}><Select style={{ width: 90 }} options={[{ value: 'debit', label: '借方' }, { value: 'credit', label: '贷方' }]} /></Form.Item>
            <Form.Item name={[field.name, 'account_code']} label="科目" rules={[{ required: true }]}><Select showSearch style={{ width: 210 }} onChange={() => form.setFieldValue(['lines',field.name,'sub_account_name'],'')} options={accounts.map((a) => ({ value: a.code, label: `${a.code} ${a.name}` }))} optionFilterProp="label" /></Form.Item>
            <Form.Item name={[field.name, 'amount_basis']} label="金额依据" rules={[{ required: true }]}><Select style={{ width: 140 }} options={[{ value: 'manual', label: '人工填写' }, { value: 'net', label: '未税参考' }, { value: 'tax', label: '税额参考' }, { value: 'gross', label: '价税参考' }]} /></Form.Item>
            <Form.Item name={[field.name, 'sub_account_name']} label="明细科目"><Select style={{width:180}} placeholder="可选" allowClear showSearch optionFilterProp="label"
              options={coverage?.accounts.find(a => a.code === formLines?.[field.name]?.account_code)?.subaccounts.filter(s => s.active).map(s => ({value:s.name,label:s.code+' '+s.name}))}/></Form.Item>
            <Form.Item name={[field.name, 'note']} label="说明"><Input maxLength={200} /></Form.Item>
            <Button danger disabled={fields.length <= 2} onClick={() => remove(field.name)}>删除</Button>
          </Space>)}
          <Button onClick={() => add({ side: 'debit', amount_basis: 'manual' })}>增加分录行</Button>
        </>}</Form.List>
        <Form.Item style={{ marginTop: 16 }}><Button type="primary" loading={saving} onClick={() => void create()}>保存待审批版本</Button></Form.Item>
      </Form>
    </Card>}
    {activeTab === 'versions' && <>
      <Card title="当前系统自动基线" loading={!automation && !automationError}>
        {automationError ? <Alert type="warning" message="自动基线读取失败" action={<Button onClick={reload}>重新读取</Button>}/> : <>
          <p><Tag color={automation?.ready?'green':'orange'}>{automation?.ready?'自动生效 · 无需初始化':'企业资料待补全'}</Tag><code>{automation?.version}</code> · 系统包 {automation?.pack_version}</p>
          <p>该版本由当前企业资料、实际适用规则及人工覆盖状态自动计算；资料或规则变化后自动重新匹配。下方账套版本仅记录企业特殊调整，空白不代表没有生效规则。</p>
        </>}
      </Card>
      <Card title={`系统预设基线 · ${pack?.pack_version || '加载中'}`}>
        <p>{pack?.industry_label} · {pack?.standard === 'small' ? '小企业会计准则' : pack?.standard === 'enterprise' ? '企业会计准则' : '待设置执行准则'} · 当前有 {baseline.length} 条可用预设。调整后在本账套生成独立版本。</p>
        <Table rowKey="code" size="small" loading={!pack} dataSource={baseline}
          locale={{emptyText:'当前没有可直接使用的预设，请到适用规则包查看原因或补齐科目。'}}
          pagination={pagination('bp',5,baseline.length)} columns={[
            {title:'规则',dataIndex:'name'}, {title:'业务条件',render:(_,r) => r.signal+' · '+(events.find(e=>e.value===r.event)?.label || r.event)},
            {title:'分录',render:(_,r) => r.lines.map((l,i) => <div key={i}>{l.side==='debit'?'借':'贷'} {l.account_code} {accounts.find(a => a.code === l.account_code)?.name} {l.sub_account_name}</div>)},
            {title:'操作',render:(_,r) => <Button size="small" onClick={() => fillPreset(r)}>调整为账套版本</Button>}
          ]}/>
      </Card>
      <Card title="当前账套规则版本">
      <p>这里只记录企业特殊口径。正常使用沿用自动基线，不需要复制、初始化或逐条批准；批准的企业版本优先，停用后保留历史。<Button type="link" onClick={() => setActiveTab('catalog')}>查看自动规则与特殊调整</Button></p>
      {param('version') && <Button onClick={() => update({version:'',vp:''})}>显示全部账套版本</Button>}
      <Table rowKey="id" dataSource={rules.filter(r => !param('version') || String(r.id) === param('version'))} locale={{emptyText:'没有企业例外版本，沿用系统自动基线即可'}} pagination={pagination('vp',10,param('version')?1:rules.length)} columns={[
      { title: '名称', dataIndex: 'name' }, { title: '版本', dataIndex: 'version', render: (v: number) => `v${v}` },
      { title: '标签', dataIndex: 'signal' }, { title: '角色', dataIndex: 'role', render: (v: string) => v === 'buyer' ? '购方' : v === 'seller' ? '销方' : '银行往来' },
      { title: '事件', dataIndex: 'event', render: (v: string) => events.find((e) => e.value === v)?.label || v },
      { title: '状态', dataIndex: 'status', render: (v: string) => <Tag>{statusLabel[v] || v}</Tag> },
      { title: '操作', render: (_: unknown, rule: Rule) => <Space><Button onClick={() => setPreview(rule)}>预览</Button>{rule.status === 'draft' && <Button onClick={() => confirmApproval(rule)}>批准</Button>}{rule.status === 'approved' && <Button danger onClick={() => Modal.confirm({ title: `停用 ${rule.name} v${rule.version}？`, content: '停用后不再参与科目建议；已保存的历史版本仍会保留。', onOk: () => retire(rule) })}>停用</Button>}</Space> },
    ]} /></Card></>}
    <Modal title={preview ? `${preview.name} v${preview.version}` : '规则预览'} open={!!preview} footer={null} onCancel={() => setPreview(null)}>
      {preview && <><p>{preview.rationale}</p>{preview.lines.map((line, i) => <p key={i}>{line.side === 'debit' ? '借' : '贷'}：{line.account_code} {accounts.find((a) => a.code === line.account_code)?.name || ''}{line.sub_account_name ? ` / ${line.sub_account_name}` : ''} · 金额人工核对（{line.amount_basis}）</p>)}<Alert type="info" message="预览不会创建凭证，金额尚未填写" /></>}
    </Modal>
    </>}
  </Space>
}
