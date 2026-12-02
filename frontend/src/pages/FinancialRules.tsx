import { useEffect, useState } from 'react'
import { Alert, Button, Card, Form, Input, Modal, Select, Space, Table, Tag, message } from 'antd'
import { http, Account } from '../api'

type Line = { side: 'debit' | 'credit'; account_code: string; amount_basis: 'manual' | 'net' | 'tax' | 'gross'; note?: string }
type Rule = { id: number; name: string; version: number; status: string; signal: string; role: string; event: string; lines: Line[]; rationale: string }
type Preset = Omit<Rule, 'id' | 'version' | 'status'> & { code: string; required_evidence: string; source_note: string }
const signals = ['银行账户管理费', '银行手续费', '银行利息', '服务器租赁', '车辆租赁', '通讯服务', '车辆燃油', '技术服务', '办公租赁', '软件服务', '办公用品']
const events = [{ value: 'invoice_only', label: '仅取得发票' }, { value: 'payment_confirmed', label: '已核实付款' }, { value: 'unpaid', label: '尚未付款' }, { value: 'reimbursement', label: '费用报销' }, { value: 'service_fulfilled', label: '服务已履约' }, { value: 'advance_fulfilled', label: '预收服务已履约' }, { value: 'bank_interest_received', label: '银行利息已入账' }]
const statusLabel: Record<string, string> = { draft: '待审批', approved: '已批准', retired: '已停用' }

export default function FinancialRules() {
  const [rules, setRules] = useState<Rule[]>([])
  const [presets, setPresets] = useState<Preset[]>([])
  const [selectedPreset, setSelectedPreset] = useState<Preset | null>(null)
  const [accounts, setAccounts] = useState<Account[]>([])
  const [saving, setSaving] = useState(false)
  const [preview, setPreview] = useState<Rule | null>(null)
  const [form] = Form.useForm()
  const refresh = async () => { const { data } = await http.get<Rule[]>('/financial-rules'); setRules(data) }
  useEffect(() => { void refresh(); http.get<Account[]>('/accounts').then(({ data }) => setAccounts(data.filter((a) => a.is_active))); http.get<Preset[]>('/financial-rules/presets').then(({ data }) => setPresets(data)) }, [])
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
    <Alert type="warning" showIcon message="模板仅供逐行核对" description="批准后才参与当前账套科目建议；金额、税务和结算仍须核对原件，模板不会自动记账。科目编码使用当前账套配置，不能直接视为某套会计准则的官方编码。" />
    <Card title="模型建议人工反馈"><Space direction="vertical"><span>智能收集页可记录采纳、修正或拒绝。此处导出受控标签与科目计数，供开发者总结；不含原始票据、姓名或税号，也不会自动发布财务规则。</span><Button onClick={() => void downloadFeedback()}>下载当前账套脱敏反馈包</Button></Space></Card>
    <Card title="新增财务规则版本">
      <Space direction="vertical" style={{ width: '100%', marginBottom: 16 }}>
        <Select allowClear placeholder="从初始模板填入（仍需修改并审批）" style={{ width: 380 }} options={presets.map((p) => ({ value: p.code, label: p.name }))} onChange={(code?: string) => {
          const preset = presets.find((p) => p.code === code) || null
          setSelectedPreset(preset)
          if (preset) form.setFieldsValue({ name: preset.name, signal: preset.signal, role: preset.role, event: preset.event, lines: preset.lines.map((line) => ({ ...line })), rationale: preset.rationale })
        }} />
        {selectedPreset && <Alert type="info" showIcon message="使用前应核对的证据" description={<><p>{selectedPreset.required_evidence}</p><p>{selectedPreset.source_note}</p></>} />}
      </Space>
      <Form form={form} layout="vertical" initialValues={{ role: 'buyer', event: 'unpaid', lines: [{ side: 'debit', amount_basis: 'manual' }, { side: 'credit', amount_basis: 'manual' }] }}>
        <Space wrap>
          <Form.Item name="name" label="规则名称" rules={[{ required: true }]}><Input maxLength={100} placeholder="同名递增版本" /></Form.Item>
          <Form.Item name="signal" label="业务标签" rules={[{ required: true }]}><Select style={{ width: 170 }} options={signals.map((v) => ({ value: v, label: v }))} /></Form.Item>
          <Form.Item name="role" label="本公司角色" rules={[{ required: true }]}><Select style={{ width: 140 }} options={[{ value: 'buyer', label: '购方' }, { value: 'seller', label: '销方' }, { value: 'neutral', label: '银行收息' }]} /></Form.Item>
          <Form.Item name="event" label="业务事件" rules={[{ required: true }]}><Select style={{ width: 160 }} options={events} /></Form.Item>
        </Space>
        <Form.Item name="rationale" label="财务批准依据" rules={[{ required: true }]}><Input.TextArea rows={2} maxLength={500} /></Form.Item>
        <Form.List name="lines">{(fields, { add, remove }) => <>
          {fields.map((field) => <Space key={field.key} wrap align="baseline">
            <Form.Item name={[field.name, 'side']} label="方向" rules={[{ required: true }]}><Select style={{ width: 90 }} options={[{ value: 'debit', label: '借方' }, { value: 'credit', label: '贷方' }]} /></Form.Item>
            <Form.Item name={[field.name, 'account_code']} label="科目" rules={[{ required: true }]}><Select showSearch style={{ width: 210 }} options={accounts.map((a) => ({ value: a.code, label: `${a.code} ${a.name}` }))} optionFilterProp="label" /></Form.Item>
            <Form.Item name={[field.name, 'amount_basis']} label="金额依据" rules={[{ required: true }]}><Select style={{ width: 140 }} options={[{ value: 'manual', label: '人工填写' }, { value: 'net', label: '未税参考' }, { value: 'tax', label: '税额参考' }, { value: 'gross', label: '价税参考' }]} /></Form.Item>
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
      { title: '标签', dataIndex: 'signal' }, { title: '角色', dataIndex: 'role', render: (v: string) => v === 'buyer' ? '购方' : v === 'seller' ? '销方' : '银行收息' },
      { title: '事件', dataIndex: 'event', render: (v: string) => events.find((e) => e.value === v)?.label || v },
      { title: '状态', dataIndex: 'status', render: (v: string) => <Tag>{statusLabel[v] || v}</Tag> },
      { title: '操作', render: (_: unknown, rule: Rule) => <Space><Button onClick={() => setPreview(rule)}>预览</Button>{rule.status === 'draft' && <Button onClick={() => confirmApproval(rule)}>批准</Button>}{rule.status === 'approved' && <Button danger onClick={() => Modal.confirm({ title: `停用 ${rule.name} v${rule.version}？`, content: '停用后不再参与科目建议；已保存的历史版本仍会保留。', onOk: () => retire(rule) })}>停用</Button>}</Space> },
    ]} /></Card>
    <Modal title={preview ? `${preview.name} v${preview.version}` : '规则预览'} open={!!preview} footer={null} onCancel={() => setPreview(null)}>
      {preview && <><p>{preview.rationale}</p>{preview.lines.map((line, i) => <p key={i}>{line.side === 'debit' ? '借' : '贷'}：{line.account_code} {accounts.find((a) => a.code === line.account_code)?.name || ''} · 金额人工核对（{line.amount_basis}）</p>)}<Alert type="info" message="预览不会创建凭证，金额尚未填写" /></>}
    </Modal>
  </Space>
}
