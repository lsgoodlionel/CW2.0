import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Card, Form, DatePicker, Input, Button, Table, Select, InputNumber, Space,
  message, Upload, Tag, Popconfirm, Divider, Typography, Modal, AutoComplete,
  Alert, Checkbox,
} from 'antd'
import {
  DeleteOutlined, PlusOutlined, UploadOutlined, SaveOutlined, EyeOutlined, RollbackOutlined,
} from '@ant-design/icons'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import dayjs from 'dayjs'
import {
  http, Account, AccountTreeNode, Entry, Attachment, VoucherDetail, Customer,
  LinkedVoucher, CATEGORY_LABEL, ATTACHMENT_KIND_LABEL, PARTY_LABEL, formatAmount as yuan, toAmount,
} from '../api'
import AttachmentPreview from '../components/AttachmentPreview'
import VoucherLinks from '../components/VoucherLinks'
import VoucherContractLinks from '../components/VoucherContractLinks'

const { Text } = Typography
const emptyEntry = (): Entry => ({ summary: '', account_id: 0, sub_account: '', debit: 0, credit: 0 })
// 金额格式化走共享实现

const KIND_OPTIONS = Object.entries(ATTACHMENT_KIND_LABEL).map(([value, label]) => ({ value, label }))
type RelatedAttachment = Attachment & { source: string; source_label: string }
type IntakeReviewState = { is_intake_voucher: boolean; reviewed_at: string | null }
type DraftProposal = { can_confirm_gross?: boolean; voucher_date: string | null; invoice_date: string | null; note: string;
  customer_id: number | null; customer_name: string | null; entries: Entry[];
  matched_rule: { name: string; source: string } | null;
  account_candidate: { account_id: number; account_code: string; account_name: string; reason: string; source: string } | null;
  warnings: string[]; missing: string[]; ready_to_save: boolean }
const intakeContexts = ['未说明', '已经付款', '尚未付款', '费用报销', '管理差旅报销', '公务用车报销', '业务招待报销', '服务已经完成',
  '预收服务已经完成', '仅开票尚未履约', '银行手续费', '银行利息', '银行利息已入账',
  '材料已验收且已付款', '材料已验收尚未付款', '商品已验收且已付款',
  '商品已验收尚未付款', '银行回单业务已核实', '退款或红冲']

export default function VoucherEdit() {
  const { id } = useParams()
  const isEdit = Boolean(id)
  const [searchParams] = useSearchParams()
  const copyFrom = searchParams.get('copyFrom')  // 复制自某条凭证生成新凭证
  const hasIntakeQuery = searchParams.has('intakeDocumentIds')
  const intakeParts = (searchParams.get('intakeDocumentIds') || '').split(',')
  const intakeDocumentIds = intakeParts.map((item) => Number(item))
  const isIntakeCreate = !isEdit && hasIntakeQuery && intakeDocumentIds.length > 0
    && intakeDocumentIds.length <= 100 && intakeParts.every((item) => /^\d+$/.test(item))
    && intakeDocumentIds.every((item) => Number.isSafeInteger(item) && item > 0)
    && new Set(intakeDocumentIds).size === intakeDocumentIds.length
  const invalidIntakeQuery = !isEdit && hasIntakeQuery && !isIntakeCreate
  const navigate = useNavigate()
  const [form] = Form.useForm()
  const [accounts, setAccounts] = useState<Account[]>([])
  const [subMap, setSubMap] = useState<Record<number, { value: string; label: string }[]>>({})
  const [customers, setCustomers] = useState<Customer[]>([])
  const [entries, setEntries] = useState<Entry[]>([emptyEntry(), emptyEntry()])
  const [attachments, setAttachments] = useState<Attachment[]>([])
  const [relatedAttachments, setRelatedAttachments] = useState<RelatedAttachment[]>([])
  const [links, setLinks] = useState<LinkedVoucher[]>([])
  const [saving, setSaving] = useState(false)
  const [reviewing, setReviewing] = useState(false)
  const [voucherStatus, setVoucherStatus] = useState('posted')
  const [intakeReview, setIntakeReview] = useState<IntakeReviewState | null>(null)
  const [businessContext, setBusinessContext] = useState(searchParams.get('businessContext') || '未说明')
  const [draftProposal, setDraftProposal] = useState<DraftProposal | null>(null)
  const [analyzingDraft, setAnalyzingDraft] = useState(false)
  const lastAutoEntries = useRef<Entry[]>([])
  const draftAnalysisVersion = useRef(0)
  const [reviewStateReady, setReviewStateReady] = useState(!isEdit)
  const [uploadKind, setUploadKind] = useState('invoice')
  const [previewing, setPreviewing] = useState<Attachment | null>(null)
  const [mergedAttachmentKindCounts, setMergedAttachmentKindCounts] = useState<Record<string, number>>({})
  const [attachmentSourceCounts, setAttachmentSourceCounts] = useState<Record<string, number>>({})
  const [attachmentKindSourceCounts, setAttachmentKindSourceCounts] = useState<Record<string, Record<string, number>>>({})

  const intakeKey = intakeDocumentIds.join(',')
  const [grossConfirmed, setGrossConfirmed] = useState(false)
  const analyzeDraft = async (context: string, confirmGross = false) => {
    if (!isIntakeCreate) return
    const version = ++draftAnalysisVersion.current
    setAnalyzingDraft(true)
    try {
      const { data } = await http.post<DraftProposal>('/intake/groups/draft-proposal', {
        document_ids: intakeDocumentIds, business_context: context, gross_expense_confirmed: confirmGross,
      })
      if (version !== draftAnalysisVersion.current) return
      setGrossConfirmed(confirmGross && !!data.can_confirm_gross)
      setDraftProposal(data)
      const existingNote = form.getFieldValue('note')
      const existingCustomer = form.getFieldValue('customer_id')
      const existingDate = form.getFieldValue('voucher_date')
      form.setFieldsValue({
        note: !existingNote || existingNote === draftProposal?.note ? data.note : existingNote,
        customer_id: existingCustomer || data.customer_id || undefined,
        voucher_date: data.voucher_date && (!existingDate || dayjs(existingDate).isSame(dayjs(), 'day'))
          ? dayjs(data.voucher_date) : existingDate,
      })
      const incoming: Entry[] = data.entries.length ? data.entries.map((entry) => ({
        ...entry, debit: toAmount(entry.debit), credit: toAmount(entry.credit),
      })) : data.account_candidate ? [
        { ...emptyEntry(), account_id: data.account_candidate.account_id, summary: data.note }, emptyEntry(),
      ] : [emptyEntry(), emptyEntry()]
      const previousEntries = lastAutoEntries.current
      setEntries((current) => Array.from({ length: Math.max(current.length, incoming.length) }, (_, index) => {
        const entry = current[index] || emptyEntry()
        const next = incoming[index]
        const previous = previousEntries[index]
        if (!next) {
          const unchangedAuto = previous && entry.summary === previous.summary
            && entry.account_id === previous.account_id && entry.sub_account === previous.sub_account
            && toAmount(entry.debit) === toAmount(previous.debit)
            && toAmount(entry.credit) === toAmount(previous.credit)
          return unchangedAuto ? null : entry
        }
        const useAuto = <K extends keyof Entry>(key: K) =>
          !entry[key] || (previous !== undefined && entry[key] === previous[key]) ? next[key] : entry[key]
        return { summary: useAuto('summary'), account_id: useAuto('account_id'),
          sub_account: useAuto('sub_account'), debit: useAuto('debit'), credit: useAuto('credit') }
      }).filter((entry): entry is Entry => entry !== null))
      lastAutoEntries.current = incoming
    } finally { if (version === draftAnalysisVersion.current) setAnalyzingDraft(false) }
  }

  useEffect(() => {
    if (isIntakeCreate) void analyzeDraft(businessContext)
  }, [intakeKey, isIntakeCreate])

  useEffect(() => {
    http.get<AccountTreeNode[]>('/accounts/tree').then((r) => {
      setAccounts(r.data.filter((a) => a.is_active))
      const map: Record<number, { value: string; label: string }[]> = {}
      r.data.forEach((a) => {
        map[a.id] = a.sub_accounts
          .filter((s) => s.is_active)
          .map((s) => ({ value: s.name, label: `${s.code} ${s.name}` }))
      })
      setSubMap(map)
    })
    http.get<Customer[]>('/customers', { params: { active_only: true } })
      .then((r) => setCustomers(r.data))
  }, [])

  useEffect(() => {
    if (!isEdit) return
    setReviewStateReady(false)
    setIntakeReview(null)
    http.get<VoucherDetail>(`/vouchers/${id}`).then((r) => {
      const v = r.data
      setVoucherStatus(v.status)
      form.setFieldsValue({
        voucher_date: dayjs(v.voucher_date), note: v.note,
        voucher_no: v.voucher_no, customer_id: v.customer_id ?? undefined,
        required_attachment_kinds: v.required_attachment_kinds || [],
      })
      setEntries(v.entries.length ? v.entries : [emptyEntry(), emptyEntry()])
      setAttachments(v.attachments)
      setRelatedAttachments(v.related_attachments || [])
      setMergedAttachmentKindCounts(v.attachment_kind_counts || {})
      setAttachmentSourceCounts(v.attachment_source_counts || {})
      setAttachmentKindSourceCounts(v.attachment_kind_source_counts || {})
      setLinks(v.links)
    })
    http.get<IntakeReviewState>(`/intake/vouchers/${id}/review-state`)
      .then((r) => setIntakeReview(r.data))
      .then(() => setReviewStateReady(true))
      .catch(() => message.error('凭证来源状态读取失败，请刷新页面后再操作'))
  }, [id, isEdit, form])

  const refreshAttachmentContext = () => {
    if (!isEdit) return
    http.get<VoucherDetail>(`/vouchers/${id}`).then(({ data }) => {
      setMergedAttachmentKindCounts(data.attachment_kind_counts || {})
      setAttachmentSourceCounts(data.attachment_source_counts || {})
      setAttachmentKindSourceCounts(data.attachment_kind_source_counts || {})
      setRelatedAttachments(data.related_attachments || [])
    })
  }

  // 新建时若带 copyFrom:复制该凭证的摘要/科目/金额,生成一条新凭证(日期取今天、单号留空、不带附件/关联)
  useEffect(() => {
    if (isEdit || !copyFrom || hasIntakeQuery) return
    http.get<VoucherDetail>(`/vouchers/${copyFrom}`).then((r) => {
      const v = r.data
      form.setFieldsValue({
        voucher_date: dayjs(), note: v.note,
        voucher_no: '', customer_id: v.customer_id ?? undefined,
        required_attachment_kinds: v.required_attachment_kinds || [],
      })
      const copied = v.entries.map((e) => ({
        summary: e.summary, account_id: e.account_id, sub_account: e.sub_account,
        debit: e.debit, credit: e.credit,
      }))
      setEntries(copied.length ? copied : [emptyEntry(), emptyEntry()])
      message.success('已复制凭证内容,请核对后保存生成新凭证')
    })
  }, [copyFrom, isEdit, hasIntakeQuery, form])

  const accountOptions = useMemo(() => {
    const groups: Record<string, { label: string; options: { label: string; value: number }[] }> = {}
    accounts.forEach((a) => {
      const g = groups[a.category] || (groups[a.category] = { label: CATEGORY_LABEL[a.category] || a.category, options: [] })
      g.options.push({ label: `${a.code} ${a.name}`, value: a.id })
    })
    return Object.values(groups)
  }, [accounts])

  const totalDebit = entries.reduce((s, e) => s + toAmount(e.debit), 0)
  const totalCredit = entries.reduce((s, e) => s + toAmount(e.credit), 0)
  const note = Form.useWatch('note', form) as string | undefined
  const postingEffects = useMemo(() => {
    const codes = new Map(accounts.map((a) => [a.id, a.code]))
    const effects = { revenue: 0, expense: 0, bank: 0, tax: 0 }
    for (const entry of entries) {
      const code = codes.get(entry.account_id)
      const debit = toAmount(entry.debit)
      const credit = toAmount(entry.credit)
      if (code === '6001' || code === '6051') effects.revenue += credit - debit
      if (['6401', '6402', '6403', '6601', '6602', '6603', '6701', '6711', '6801'].includes(code || ''))
        effects.expense += debit - credit
      if (code === '1002') effects.bank += debit - credit
      if (code === '2221') effects.tax += credit - debit
    }
    return effects
  }, [accounts, entries])
  const directionWarning = (Boolean(note && /退款/.test(note)) && postingEffects.bank > 0)
    || (Boolean(note && /冲减收入|冲销收入/.test(note)) && postingEffects.revenue > 0)
  const watchedRequiredKinds = Form.useWatch('required_attachment_kinds', form) as string[] | undefined
  const bankTransaction = entries.some((e) => accounts.some((a) => a.id === e.account_id && a.code === '1002')
    && (toAmount(e.debit) !== 0 || toAmount(e.credit) !== 0))
  const requiredKinds = Array.from(new Set([...(watchedRequiredKinds || []), ...(bankTransaction ? ['receipt'] : [])]))
  const selfAttachmentKindCounts = useMemo(() => attachments.reduce<Record<string, number>>((acc, att) => {
    acc[att.kind] = (acc[att.kind] || 0) + 1
    return acc
  }, {}), [attachments])
  const effectiveAttachmentKindCounts = isEdit ? mergedAttachmentKindCounts : selfAttachmentKindCounts
  const missingAttachmentKinds = requiredKinds.filter((kind) => !(kind === 'receipt' && bankTransaction
    ? selfAttachmentKindCounts[kind] : effectiveAttachmentKindCounts[kind]))
  const sourceItems = [
    ['self', '本凭证'],
    ['linked_voucher', '关联凭证'],
    ['linked_contract', '关联合同'],
  ] as const
  // 允许红字(负数)冲销:借贷相等且不为零即可。
  // 按“分”取整比较,规避 310 + 401.91 = 711.9100000000001 这类浮点误差。
  const cents = (n: number) => Math.round(n * 100)
  const balanced = cents(totalDebit) === cents(totalCredit) && cents(totalDebit) !== 0

  const updateEntry = (idx: number, patch: Partial<Entry>) =>
    setEntries((prev) => prev.map((e, i) => (i === idx ? { ...e, ...patch } : e)))

  const columns = [
    {
      title: '摘要', dataIndex: 'summary',
      render: (_: unknown, _r: Entry, i: number) => (
        <Input value={entries[i].summary} placeholder="摘要"
          onChange={(e) => updateEntry(i, { summary: e.target.value })} />
      ),
    },
    {
      title: '会计科目', dataIndex: 'account_id', width: 240,
      render: (_: unknown, _r: Entry, i: number) => (
        <Select showSearch value={entries[i].account_id || undefined} placeholder="选择科目"
          style={{ width: '100%' }} options={accountOptions}
          filterOption={(input, opt) => (opt?.label ?? '').toString().includes(input)}
          onChange={(v) => updateEntry(i, { account_id: v })} />
      ),
    },
    {
      title: '明细科目(二级)', dataIndex: 'sub_account', width: 170,
      render: (_: unknown, _r: Entry, i: number) => {
        const opts = subMap[entries[i].account_id] || []
        return (
          <AutoComplete value={entries[i].sub_account} style={{ width: '100%' }}
            options={opts} allowClear
            placeholder={entries[i].account_id ? '选择或输入(自动新建)' : '先选科目'}
            filterOption={(input, opt) => (opt?.label ?? '').toString().includes(input)}
            onChange={(v) => updateEntry(i, { sub_account: v || '' })} />
        )
      },
    },
    {
      title: '借方金额', dataIndex: 'debit', width: 150,
      render: (_: unknown, _r: Entry, i: number) => (
        <InputNumber value={entries[i].debit || null} precision={2} style={{ width: '100%' }}
          controls={false} placeholder="0.00 (负数为红字)"
          onChange={(v) => updateEntry(i, { debit: Number(v) || 0, credit: 0 })} />
      ),
    },
    {
      title: '贷方金额', dataIndex: 'credit', width: 150,
      render: (_: unknown, _r: Entry, i: number) => (
        <InputNumber value={entries[i].credit || null} precision={2} style={{ width: '100%' }}
          controls={false} placeholder="0.00 (负数为红字)"
          onChange={(v) => updateEntry(i, { credit: Number(v) || 0, debit: 0 })} />
      ),
    },
    {
      title: '', width: 50,
      render: (_: unknown, _r: Entry, i: number) => (
        <Button type="text" danger icon={<DeleteOutlined />} disabled={entries.length <= 1}
          onClick={() => setEntries((prev) => prev.filter((_, idx) => idx !== i))} />
      ),
    },
  ]

  const save = async (requestedStatus?: 'draft' | 'posted') => {
    if (invalidIntakeQuery) return message.error('收集原件编号无效，请从智能收集页重新选择')
    if (!reviewStateReady) return message.error('尚未取得凭证来源状态，请稍后重试')
    const values = await form.validateFields()
    const valid = entries.filter((e) => e.account_id && (e.debit !== 0 || e.credit !== 0))
    if (valid.length < 1) return message.error('请至少填写一条有效分录')
    if (!balanced) return message.error(`借贷不平衡:借 ${yuan(totalDebit)} ≠ 贷 ${yuan(totalCredit)}`)

    const payload = {
      voucher_no: values.voucher_no || '',
      voucher_date: values.voucher_date.format('YYYY-MM-DD'),
      note: values.note || '',
      customer_id: values.customer_id ?? null,
      status: requestedStatus || (isIntakeCreate || (intakeReview?.is_intake_voucher && voucherStatus === 'draft')
        ? 'draft' : 'posted'),
      required_attachment_kinds: requiredKinds,
      entries: valid.map((e) => ({
        summary: e.summary, account_id: e.account_id, sub_account: e.sub_account,
        // 编辑态可能仍是接口读回的字符串,提交前统一成数字
        debit: toAmount(e.debit), credit: toAmount(e.credit),
      })),
    }
    setSaving(true)
    try {
      const res = isIntakeCreate
        ? await http.post<{ voucher_id: number }>('/intake/groups/draft', {
          document_ids: intakeDocumentIds, voucher: payload,
        })
        : isEdit
          ? await http.put<VoucherDetail>(`/vouchers/${id}`, payload)
          : await http.post<VoucherDetail>('/vouchers', payload)
      message.success('保存成功')
      if (isIntakeCreate) navigate(`/vouchers/${(res.data as { voucher_id: number }).voucher_id}`, { replace: true })
      else if (!isEdit) navigate(`/vouchers/${(res.data as VoucherDetail).id}`, { replace: true })
      else {
        setVoucherStatus(payload.status)
        if (payload.status === 'draft') setIntakeReview((state) => state && ({ ...state, reviewed_at: null }))
      }
    } finally {
      setSaving(false)
    }
  }

  const reviewIntakeVoucher = async () => {
    if (!id) return
    setReviewing(true)
    try {
      const { data } = await http.post<{ reviewed_at: string }>(`/intake/vouchers/${id}/review`)
      setIntakeReview({ is_intake_voucher: true, reviewed_at: data.reviewed_at })
      message.success('已复核当前保存的凭证和原件；修改后须重新复核')
    } finally {
      setReviewing(false)
    }
  }

  const reverse = () => {
    Modal.confirm({
      title: '生成红字冲销凭证?',
      content: '将新建一张金额取负、借贷科目相同的红字凭证,并与本凭证建立「冲销」关联。',
      okText: '确认冲销', cancelText: '取消',
      onOk: async () => {
        const r = await http.post<VoucherDetail>(`/vouchers/${id}/reverse`)
        message.success('已生成红字冲销凭证')
        navigate(`/vouchers/${r.data.id}`)
      },
    })
  }

  const uploadProps = {
    showUploadList: false,
    customRequest: async (opt: { file: unknown; onSuccess?: (b: unknown) => void; onError?: (e: Error) => void }) => {
      if (!isEdit) { message.warning('请先保存凭证,再上传附件'); return }
      const fd = new FormData()
      fd.append('file', opt.file as Blob)
      fd.append('kind', uploadKind)
      try {
        const r = await http.post<Attachment>(`/vouchers/${id}/attachments`, fd)
        setAttachments((prev) => [...prev, r.data])
        setMergedAttachmentKindCounts((prev) => ({ ...prev, [r.data.kind]: (prev[r.data.kind] || 0) + 1 }))
        setAttachmentSourceCounts((prev) => ({ ...prev, self: (prev.self || 0) + 1 }))
        message.success('附件已上传')
        opt.onSuccess?.({})
      } catch (e) {
        opt.onError?.(e as Error)
      }
    },
  }

  const removeAttachment = (aid: number) =>
    http.delete(`/attachments/${aid}`).then(() => {
      setAttachments((prev) => {
        const removed = prev.find((a) => a.id === aid)
        if (removed) {
          setMergedAttachmentKindCounts((counts) => ({
            ...counts,
            [removed.kind]: Math.max((counts[removed.kind] || 0) - 1, 0),
          }))
          setAttachmentSourceCounts((counts) => ({ ...counts, self: Math.max((counts.self || 0) - 1, 0) }))
        }
        return prev.filter((a) => a.id !== aid)
      })
      message.success('附件已删除')
    })

  const changeKind = (aid: number, kind: string) => {
    const fd = new FormData()
    fd.append('kind', kind)
    http.patch(`/attachments/${aid}`, fd).then(() => {
      setAttachments((prev) => {
        const old = prev.find((a) => a.id === aid)
        if (old && old.kind !== kind) {
          setMergedAttachmentKindCounts((counts) => ({
            ...counts,
            [old.kind]: Math.max((counts[old.kind] || 0) - 1, 0),
            [kind]: (counts[kind] || 0) + 1,
          }))
        }
        return prev.map((a) => (a.id === aid ? { ...a, kind } : a))
      })
      message.success('附件类型已更新')
    })
  }

  return (
    <Card title={isEdit ? '编辑凭证' : (isIntakeCreate ? '核对原件并生成草稿' : copyFrom ? '复制新建凭证' : '新建凭证')}
      extra={<Button onClick={() => navigate('/vouchers')}>返回列表</Button>}>
      {invalidIntakeQuery && <Alert type="error" showIcon style={{ marginBottom: 16 }}
        message="收集原件编号无效" description="请返回智能收集页重新选择文件，当前页面不会创建普通凭证。" />}
      {isEdit && !reviewStateReady && <Alert type="warning" showIcon style={{ marginBottom: 16 }}
        message="正在核对凭证来源状态" description="状态读取完成后才能保存或过账。" />}
      {isIntakeCreate && <Alert type="info" showIcon style={{ marginBottom: 16 }}
        message={`智能收集原件 ${intakeDocumentIds.length} 份`}
        description="请核对业务期间、原件、是否已经付款和借贷分录。保存后仅生成草稿，须再次人工复核才能过账。" />}
      {isIntakeCreate && <Card size="small" title="原件识别与草稿预填" style={{ marginBottom: 16 }}>
        <Space wrap><Select value={businessContext} style={{ width: 220 }} options={intakeContexts.map((value) => ({ value, label: value }))}
          onChange={v => { setBusinessContext(v); void analyzeDraft(v) }} /><Button loading={analyzingDraft} onClick={() => void analyzeDraft(businessContext, grossConfirmed)}>重新分析并补全空白项</Button></Space>
        {draftProposal?.can_confirm_gross && <p><Checkbox disabled={analyzingDraft} checked={grossConfirmed}
          onChange={e => void analyzeDraft(businessContext, e.target.checked)}>已核实本票进项税不抵扣，按价税合计计入费用或存货</Checkbox></p>}
        {draftProposal && <Alert style={{ marginTop: 12 }} type={draftProposal.ready_to_save ? 'success' : 'warning'} showIcon
          message={draftProposal.matched_rule ? `已按${draftProposal.matched_rule.source === 'system' ? '系统' : '账套'}规则预填：${draftProposal.matched_rule.name}` : '已预填可确认字段，分录仍需补充'}
          description={<Space direction="vertical" size={0}>
            {draftProposal.customer_name && <span>票面往来单位：{draftProposal.customer_name}</span>}
            {draftProposal.invoice_date && <span>开票日期：{draftProposal.invoice_date}（不自动作为凭证日期）</span>}
            {draftProposal.account_candidate && <span>辅助科目候选：{draftProposal.account_candidate.account_code} {draftProposal.account_candidate.account_name}（{draftProposal.account_candidate.source === 'model' ? '模型' : '内置规则'}；{draftProposal.account_candidate.reason}）。仍须补齐借贷分录。</span>}
            {draftProposal.missing.map((item) => <span key={item}>待补：{item}</span>)}
            {draftProposal.warnings.map((item) => <span key={item}>待核对：{item}</span>)}
          </Space>} />}
      </Card>}
      {intakeReview?.is_intake_voucher && voucherStatus === 'draft' && <Alert type="warning" showIcon style={{ marginBottom: 16 }}
        message={intakeReview.reviewed_at ? '当前草稿已复核；修改后须重新复核' : '智能制证草稿待人工复核'}
        description="先保存修改，再核对关联原件和分录，最后确认过账。" />}
      <Form form={form} layout="inline" initialValues={{ voucher_date: dayjs() }}
        style={{ marginBottom: 16, rowGap: 12 }}>
        <Form.Item name="voucher_date" label="凭证日期" rules={[{ required: true }]}>
          <DatePicker />
        </Form.Item>
        <Form.Item name="voucher_no" label="凭证号">
          <Input placeholder="留空自动生成" allowClear />
        </Form.Item>
        <Form.Item name="customer_id" label="往来单位">
          <Select allowClear showSearch placeholder="关联往来单位(可选)" style={{ width: 240 }}
            optionFilterProp="label"
            options={customers.map((c) => ({
              value: c.id,
              label: `[${PARTY_LABEL[c.party_type] || '往来'}] ${c.short_name || c.name}`,
            }))} />
        </Form.Item>
        <Form.Item name="note" label="摘要" style={{ flex: 1, minWidth: 200 }}>
          <Input placeholder="本张凭证摘要" allowClear />
        </Form.Item>
      </Form>

      <Table rowKey={(_, i) => String(i)} columns={columns} dataSource={entries}
        pagination={false} size="small"
        summary={() => (
          <Table.Summary fixed>
            <Table.Summary.Row>
              <Table.Summary.Cell index={0} colSpan={3}>
                <Text strong>合计</Text>
                {' '}
                <Tag color={balanced ? 'green' : 'red'}>
                  {balanced ? '借贷平衡' : '借贷不平衡'}
                </Tag>
              </Table.Summary.Cell>
              <Table.Summary.Cell index={3}>
                <Text strong>{yuan(totalDebit)}</Text>
              </Table.Summary.Cell>
              <Table.Summary.Cell index={4}>
                <Text strong>{yuan(totalCredit)}</Text>
              </Table.Summary.Cell>
              <Table.Summary.Cell index={5} />
            </Table.Summary.Row>
          </Table.Summary>
        )}
      />

      <Alert style={{ marginTop: 12 }} type={directionWarning ? 'warning' : 'info'} showIcon
        message={directionWarning ? '分录方向与摘要中的退款或冲减收入相反，请核对借贷栏及正负号' : '本凭证入账影响预览'}
        description={<>
          营业收入 {postingEffects.revenue >= 0 ? '+' : ''}{yuan(postingEffects.revenue)}；
          成本费用 {postingEffects.expense >= 0 ? '+' : ''}{yuan(postingEffects.expense)}；
          银行存款 {postingEffects.bank >= 0 ? '+' : ''}{yuan(postingEffects.bank)}；
          应交税费 {postingEffects.tax >= 0 ? '+' : ''}{yuan(postingEffects.tax)}。
          借方负数与贷方正数的方向相同；贷方负数与借方正数的方向相同。
        </>} />

      <Space style={{ marginTop: 12 }}>
        <Button icon={<PlusOutlined />} onClick={() => setEntries((p) => [...p, emptyEntry()])}>
          增加分录
        </Button>
        <Button type="primary" icon={<SaveOutlined />} loading={saving} disabled={invalidIntakeQuery || !reviewStateReady} onClick={() => void save()}>
          {isIntakeCreate || (intakeReview?.is_intake_voucher && voucherStatus === 'draft') ? '保存草稿' : '保存凭证'}
        </Button>
        {isEdit && intakeReview?.is_intake_voucher && voucherStatus === 'draft' && <>
          <Button loading={reviewing} onClick={() => void reviewIntakeVoucher()}>复核原件与分录</Button>
          <Button disabled={!intakeReview.reviewed_at} loading={saving} onClick={() => void save('posted')}>确认过账</Button>
        </>}
        {isEdit && (
          <Button danger icon={<RollbackOutlined />} onClick={reverse}>
            红字冲销
          </Button>
        )}
      </Space>

      <Divider />
      <h3>附件凭证(发票 / 银行回单 / 合同 / 完税证明 / 其他)</h3>
      <Form form={form} layout="inline" style={{ marginBottom: 12, rowGap: 8 }}>
        <Form.Item name="required_attachment_kinds" label="需要附件">
          <Select mode="multiple" allowClear placeholder="选择本凭证应补齐的原始单据"
            style={{ minWidth: 360 }} options={KIND_OPTIONS} />
        </Form.Item>
        <Form.Item label="附件状态">
          {requiredKinds.length ? (
            missingAttachmentKinds.length ? (
              <Space size={4} wrap>
                {missingAttachmentKinds.map((kind) => (
                  <Tag key={kind} color="warning">缺{kind === 'receipt' && bankTransaction
                    ? '本次银行回单' : (ATTACHMENT_KIND_LABEL[kind] || kind)}</Tag>
                ))}
              </Space>
            ) : <Tag color="success">附件齐</Tag>
          ) : <Text type="secondary">未设置必需附件</Text>}
        </Form.Item>
        <Form.Item label="统计来源">
          <Space size={4} wrap>
            {sourceItems.map(([key, label]) => {
              const counts = key === 'self' ? selfAttachmentKindCounts : (attachmentKindSourceCounts[key] || {})
              return <Tag key={key}>{label} {key === 'self' ? attachments.length : (attachmentSourceCounts[key] || 0)}：
                {Object.entries(counts).filter(([, count]) => count > 0)
                  .map(([kind, count]) => `${ATTACHMENT_KIND_LABEL[kind] || kind} ${count}`).join('、') || '无'}
              </Tag>
            })}
          </Space>
        </Form.Item>
      </Form>
      {bankTransaction && <Alert type={missingAttachmentKinds.includes('receipt') ? 'warning' : 'info'}
        showIcon style={{ marginBottom: 12 }}
        message="本凭证涉及银行存款：须上传本次交易的银行回单。关联凭证或合同的历史回单仅供查阅，不计作本次回单。" />}
      {!isEdit && <Text type="secondary">保存凭证后即可上传附件。</Text>}
      {isEdit && (
        <>
          <Space style={{ marginBottom: 12 }}>
            <Select value={uploadKind} style={{ width: 130 }} onChange={setUploadKind}
              options={KIND_OPTIONS} />
            <Upload {...uploadProps}>
              <Button icon={<UploadOutlined />}>上传附件</Button>
            </Upload>
          </Space>
          <Divider orientation="left">本凭证附件（本次交易）</Divider>
          <Table rowKey="id" size="small" pagination={false} dataSource={attachments}
            locale={{ emptyText: '暂无附件' }}
            columns={[
              {
                title: '类型', dataIndex: 'kind', width: 130,
                render: (k: string, r: Attachment) => (
                  <Select size="small" value={k} style={{ width: 110 }} options={KIND_OPTIONS}
                    onChange={(nk) => changeKind(r.id, nk)} />
                ),
              },
              {
                title: '文件名', dataIndex: 'original_name',
                render: (name: string, r: Attachment) => (
                  <a onClick={() => setPreviewing(r)}>{name}</a>
                ),
              },
              { title: '大小', dataIndex: 'size_bytes', width: 110, render: (b: number) => `${(b / 1024).toFixed(1)} KB` },
              {
                title: '操作', width: 110,
                render: (_: unknown, r: Attachment) => (
                  <Space>
                    <Button type="text" icon={<EyeOutlined />} onClick={() => setPreviewing(r)}>预览</Button>
                    <Popconfirm title="删除该附件?" onConfirm={() => removeAttachment(r.id)}>
                      <Button type="text" danger icon={<DeleteOutlined />} />
                    </Popconfirm>
                  </Space>
                ),
              },
            ]} />
          <Divider orientation="left">关联资料（仅供查阅）</Divider>
          <Table<RelatedAttachment> rowKey={(r) => `${r.source}-${r.id}`} size="small" pagination={false}
            dataSource={relatedAttachments} locale={{ emptyText: '暂无关联附件' }}
            columns={[
              { title: '来源', dataIndex: 'source_label', width: 210 },
              { title: '类型', dataIndex: 'kind', width: 120,
                render: (kind: string) => ATTACHMENT_KIND_LABEL[kind] || kind },
              { title: '文件名', dataIndex: 'original_name',
                render: (name: string, r: Attachment) => <a onClick={() => setPreviewing(r)}>{name}</a> },
              { title: '操作', width: 100,
                render: (_: unknown, r: Attachment) =>
                  <Button type="text" icon={<EyeOutlined />} onClick={() => setPreviewing(r)}>预览</Button> },
            ]} />
        </>
      )}

      <Divider />
      <h3>凭证关联(预收款 / 挂账 / 核销 / 应收款)</h3>
      {!isEdit && <Text type="secondary">保存凭证后即可添加关联。</Text>}
      {isEdit && (
        <VoucherLinks voucherId={Number(id)} links={links} onChange={(next) => {
          setLinks(next); refreshAttachmentContext()
        }} />
      )}

      <Divider />
      <h3>关联合同</h3>
      {!isEdit && <Text type="secondary">保存凭证后即可关联合同。</Text>}
      {isEdit && <VoucherContractLinks voucherId={Number(id)} onChange={refreshAttachmentContext} />}

      <AttachmentPreview attachment={previewing} open={Boolean(previewing)}
        onClose={() => setPreviewing(null)} />
    </Card>
  )
}
