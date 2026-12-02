import { useEffect, useState } from 'react'
import { Alert, Button, Card, Form, Input, Modal, Select, Space, Table, Tag, message } from 'antd'
import { useSearchParams } from 'react-router-dom'
import { http, Account } from '../api'

type Line = { side: 'debit' | 'credit'; account_code: string; amount_basis: 'manual' | 'net' | 'tax' | 'gross'; sub_account_name?: string; note?: string }
type Rule = { id: number; name: string; version: number; status: string; signal: string; role: string; event: string; lines: Line[]; rationale: string }
type Preset = Omit<Rule, 'id' | 'version' | 'status'> & { code: string; required_evidence: string; source_note: string }
type PackRule = Preset & { disabled: boolean; usable: boolean }
type PackCatalog = { standard: string | null; industry: string; pack_version: string; rules: PackRule[] }
type Coverage = { account_count: number; subaccount_count: number; auto_account_count: number;
  accounts: { code: string; name: string; active: boolean; auto_candidate: boolean;
    subaccounts: { code: string; name: string; active: boolean }[] }[] }
const signals = ['银行账户管理费', '银行手续费', '银行利息', '服务器租赁', '车辆租赁', '通讯服务', '车辆燃油', '技术服务', '办公租赁', '软件服务', '办公用品', '物业服务', '办公电费', '办公水费', '差旅服务', '办公维修', '广告推广', '销售运输', '借款利息', '生产材料', '库存商品采购', '股东出资', '短期借款到账', '短期借款归还', '客户回款', '供应商付款', '工资发放', '税费缴纳', '备用金借支', '报销款支付']
const events = [{ value: 'invoice_only', label: '仅取得发票' }, { value: 'payment_confirmed', label: '已核实付款' }, { value: 'unpaid', label: '尚未付款' }, { value: 'reimbursement', label: '费用报销' }, { value: 'service_fulfilled', label: '服务已履约' }, { value: 'advance_fulfilled', label: '预收服务已履约' }, { value: 'bank_interest_received', label: '银行利息已入账' }, { value: 'inventory_received_paid', label: '存货验收入库且已付款' }, { value: 'inventory_received_unpaid', label: '存货验收入库尚未付款' }, { value: 'bank_transaction_confirmed', label: '银行回单用途已核实' }]
const statusLabel: Record<string, string> = { draft: '待审批', approved: '已批准', retired: '已停用' }

export default function FinancialRules() {
  const [searchParams] = useSearchParams()
  const [rules, setRules] = useState<Rule[]>([])
  const [presets, setPresets] = useState<Preset[]>([])
  const [pack, setPack] = useState<PackCatalog | null>(null)
  const [coverage, setCoverage] = useState<Coverage | null>(null)
  const [selectedPreset, setSelectedPreset] = useState<Preset | null>(null)
  const [accounts, setAccounts] = useState<Account[]>([])
  const [saving, setSaving] = useState(false)
  const [preview, setPreview] = useState<Rule | null>(null)
  const [form] = Form.useForm()
  const refresh = async () => { const { data } = await http.get<Rule[]>('/financial-rules'); setRules(data) }
  const fillPreset = (preset: Preset) => {
    setSelectedPreset(preset)
    form.setFieldsValue({ name: preset.name, signal: preset.signal, role: preset.role,
      event: preset.event, lines: preset.lines.map((line) => ({ ...line })), rationale: preset.rationale })
  }
  const refreshPack = async () => { const { data } = await http.get<PackCatalog>('/financial-rules/packs'); setPack(data) }
  const refreshCoverage = async () => { const { data } = await http.get<Coverage>('/financial-rules/coverage'); setCoverage(data) }
  useEffect(() => {
    void refresh(); void refreshPack(); void refreshCoverage()
    http.get<Account[]>('/accounts').then(({ data }) => setAccounts(data.filter((a) => a.is_active)))
    http.get<Preset[]>('/financial-rules/presets').then(({ data }) => {
      setPresets(data)
      const code = searchParams.get('preset')
      const selected = data.find((item) => item.code === code)
      if (selected) fillPreset(selected)
      else if (searchParams.get('signal')) form.setFieldsValue({
        signal: searchParams.get('signal'), role: searchParams.get('role'), event: searchParams.get('event'),
      })
    })
  }, [])
  const switchPack = async (item: PackRule) => {
    await http.put(`/financial-rules/packs/${item.code}`, { disabled: !item.disabled })
    message.success(item.disabled ? '系统规则已启用' : '系统规则已停用，历史记录保留')
    await refreshPack()
    await refreshCoverage()
  }
  const create = async () => {
    const values = await form.validateFields()
    setSaving(true)
    try { await http.post('/financial-rules', values); message.success('已保存待审批版本'); form.resetFields(); await refresh() }
    finally { setSaving(false) }
  }
  const approve = async (rule: Rule, note: string) => {
    if (note.trim().length < 10) { message.error('请填写至少 10 字的财务口径确认说明'); throw new Error('请填写财务口径确认说明') }
    await http.post(`/financial-rules/${rule.id}/approve`, { confirmed_accounting_policy: true, approval_note: note.trim() })
    message.success('已批准'); await refresh()
  }
  const confirmApproval = (rule: Rule) => {
    let note = ''
    Modal.confirm({ title: `批准 ${rule.name} v${rule.version}？`,
      content: <Space direction="vertical"><span>确认本账套科目、税务和结算口径，批准后停用同名旧版本。</span><Input.TextArea rows={3} maxLength={500} placeholder="填写财务口径确认说明，至少 10 字" onChange={(e) => { note = e.target.value }} /></Space>,
      onOk: () => approve(rule, note),
    })
  }
  const retire = async (rule: Rule) => { await http.post(`/financial-rules/${rule.id}/retire`); message.success('已停用，历史版本仍保留'); await refresh() }
  const downloadFeedback = async () => {
    const { data } = await http.get('/financial-rules/model-feedback/export')
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
    const link = document.createElement('a'); link.href = url; link.download = 'cw2-model-feedback-aggregate.json'; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 30000)
    message.success('已下载当前账套脱敏汇总；发布为规则前仍须财务审批')
  }
  return <Space direction="vertical" style={{ width: '100%' }} size="large">
    <Alert type="warning" showIcon message="系统规则包自动给出草案，不自动过账" description="企业信息中的会计准则和行业决定适用包；本账套批准版本优先。金额、税务和结算仍须核对原件。当前科目表和报表以既有 CW 账套为基线，切换准则不会迁移既有账务。" />
    <Card title={`当前适用规则包 · ${pack?.pack_version || '加载中'}`}>
      <p>{pack?.standard === 'small' ? '小企业会计准则' : pack?.standard === 'enterprise' ? '企业会计准则' : '请先设置执行会计准则'} · 行业档案：{pack?.industry || '待识别'} · {pack?.rules.filter((rule) => !rule.disabled && rule.usable).length || 0} 条可用自动候选</p>
      <Table rowKey="code" size="small" dataSource={pack?.rules || []} pagination={{ pageSize: 12 }} columns={[
        { title: '业务', dataIndex: 'name' }, { title: '条件', render: (_: unknown, item: PackRule) => `${item.signal} · ${events.find((e) => e.value === item.event)?.label || item.event}` },
        { title: '分录', render: (_: unknown, item: PackRule) => item.lines.map((line) => `${line.side === 'debit' ? '借' : '贷'} ${line.account_code}`).join(' / ') },
        { title: '状态', render: (_: unknown, item: PackRule) => <Tag color={item.disabled || !item.usable ? 'default' : 'green'}>{item.disabled ? '已停用' : item.usable ? '自动候选' : '科目或明细缺失'}</Tag> },
        { title: '调整', render: (_: unknown, item: PackRule) => <Space><Button size="small" onClick={() => fillPreset(item)}>新建账套覆盖版本</Button><Button size="small" onClick={() => void switchPack(item)}>{item.disabled ? '启用' : '停用'}</Button></Space> },
      ]} />
    </Card>
    <Card title="当前账套科目与规则覆盖">
      <p>一级科目 {coverage?.account_count ?? '—'} 个，二级科目 {coverage?.subaccount_count ?? '—'} 个；当前适配包直接涉及一级科目 {coverage?.auto_account_count ?? '—'} 个。其余科目保留手工建规则入口，不能由票面关键词推断资本化、减值或税务口径。</p>
      <Table rowKey="code" size="small" dataSource={coverage?.accounts || []} pagination={{ pageSize: 12 }} columns={[
        { title: '科目', render: (_: unknown, item: Coverage['accounts'][number]) => `${item.code} ${item.name}` },
        { title: '明细科目', render: (_: unknown, item: Coverage['accounts'][number]) => item.subaccounts.map((sub) => `${sub.code} ${sub.name}`).join('、') || '—' },
        { title: '自动候选', render: (_: unknown, item: Coverage['accounts'][number]) => item.auto_candidate ? '有' : '需补业务事实' },
      ]} />
    </Card>
    <Card title="模型建议人工反馈"><Space direction="vertical"><span>智能收集页可记录采纳、修正或拒绝。此处导出受控标签与科目计数，供开发者总结；不含原始票据、姓名或税号，也不会自动发布财务规则。</span><Button onClick={() => void downloadFeedback()}>下载当前账套脱敏反馈包</Button></Space></Card>
    <Card title="新增财务规则版本">
      <Space direction="vertical" style={{ width: '100%', marginBottom: 16 }}>
        <Select allowClear placeholder="从初始模板填入（仍需修改并审批）" style={{ width: 380 }} options={presets.map((p) => ({ value: p.code, label: p.name }))} onChange={(code?: string) => {
          const preset = presets.find((p) => p.code === code) || null
          if (preset) fillPreset(preset)
        }} />
        {selectedPreset && <Alert type="info" showIcon message="使用前应核对的证据" description={<><p>{selectedPreset.required_evidence}</p><p>{selectedPreset.source_note}</p></>} />}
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
            <Form.Item name={[field.name, 'account_code']} label="科目" rules={[{ required: true }]}><Select showSearch style={{ width: 210 }} options={accounts.map((a) => ({ value: a.code, label: `${a.code} ${a.name}` }))} optionFilterProp="label" /></Form.Item>
            <Form.Item name={[field.name, 'amount_basis']} label="金额依据" rules={[{ required: true }]}><Select style={{ width: 140 }} options={[{ value: 'manual', label: '人工填写' }, { value: 'net', label: '未税参考' }, { value: 'tax', label: '税额参考' }, { value: 'gross', label: '价税参考' }]} /></Form.Item>
            <Form.Item name={[field.name, 'sub_account_name']} label="明细科目"><Input style={{ width: 140 }} maxLength={100} placeholder="可选" /></Form.Item>
            <Form.Item name={[field.name, 'note']} label="说明"><Input maxLength={200} /></Form.Item>
            <Button danger disabled={fields.length <= 2} onClick={() => remove(field.name)}>删除</Button>
          </Space>)}
          <Button onClick={() => add({ side: 'debit', amount_basis: 'manual' })}>增加分录行</Button>
        </>}</Form.List>
        <Form.Item style={{ marginTop: 16 }}><Button type="primary" loading={saving} onClick={() => void create()}>保存待审批版本</Button></Form.Item>
      </Form>
    </Card>
    <Card title="当前账套规则版本"><Table rowKey="id" dataSource={rules} pagination={{ pageSize: 10 }} columns={[
      { title: '名称', dataIndex: 'name' }, { title: '版本', dataIndex: 'version', render: (v: number) => `v${v}` },
      { title: '标签', dataIndex: 'signal' }, { title: '角色', dataIndex: 'role', render: (v: string) => v === 'buyer' ? '购方' : v === 'seller' ? '销方' : '银行往来' },
      { title: '事件', dataIndex: 'event', render: (v: string) => events.find((e) => e.value === v)?.label || v },
      { title: '状态', dataIndex: 'status', render: (v: string) => <Tag>{statusLabel[v] || v}</Tag> },
      { title: '操作', render: (_: unknown, rule: Rule) => <Space><Button onClick={() => setPreview(rule)}>预览</Button>{rule.status === 'draft' && <Button onClick={() => confirmApproval(rule)}>批准</Button>}{rule.status === 'approved' && <Button danger onClick={() => Modal.confirm({ title: `停用 ${rule.name} v${rule.version}？`, content: '停用后不再参与科目建议；已保存的历史版本仍会保留。', onOk: () => retire(rule) })}>停用</Button>}</Space> },
    ]} /></Card>
    <Modal title={preview ? `${preview.name} v${preview.version}` : '规则预览'} open={!!preview} footer={null} onCancel={() => setPreview(null)}>
      {preview && <><p>{preview.rationale}</p>{preview.lines.map((line, i) => <p key={i}>{line.side === 'debit' ? '借' : '贷'}：{line.account_code} {accounts.find((a) => a.code === line.account_code)?.name || ''}{line.sub_account_name ? ` / ${line.sub_account_name}` : ''} · 金额人工核对（{line.amount_basis}）</p>)}<Alert type="info" message="预览不会创建凭证，金额尚未填写" /></>}
    </Modal>
  </Space>
}
