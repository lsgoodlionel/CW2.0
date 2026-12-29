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
import IntakePrefillSources, { type IntakePrefillDocument } from '../components/IntakePrefillSources'
import TransactionAmendment from '../components/TransactionAmendment'
import VoucherLinks from '../components/VoucherLinks'
import VoucherContractLinks from '../components/VoucherContractLinks'

const { Text } = Typography
const emptyEntry = (): Entry => ({ summary: '', account_id: 0, sub_account: '', debit: 0, credit: 0 })
// 金额格式化走共享实现

const KIND_OPTIONS = Object.entries(ATTACHMENT_KIND_LABEL).map(([value, label]) => ({ value, label }))
type RelatedAttachment = Attachment & { source: string; source_label: string }
type IntakeReviewState = { is_intake_voucher: boolean; reviewed_at: string | null; paid_order_review?: string; contract_evidence?:{document_id:number;title:string;source_url?:string;calculations?:{formula:string};error?:string}[] }
type DraftProposal = {
  reimbursement_checklist?:{category:string; reason:string; source:string;
    items:{kind:string;label:string;present:boolean;suggested:boolean}[]};
  auto_basis?: string; business_context?:string; scene_options?:{context:string;rule_name:string;source:string}[]; allocations?: {document_id:number; invoice_no:string; issued_on:string; service_period:string;
  gross:string; tax:string; can_gross:boolean; can_deduct:boolean}[]; voucher_date: string | null; invoice_date: string | null; note: string;
  customer_id: number | null; customer_name: string | null; entries: Entry[];
  matched_rule: { name: string; source: string } | null;
  account_candidate: { account_id: number; account_code: string; account_name: string; reason: string; source: string } | null;
  warnings: string[]; missing: string[]; ready_to_save: boolean; documents?: IntakePrefillDocument[];
  contract_calculation?:{source_url:string;calculations:{formula:string}};review_notes?:string[] }
const intakeContexts = ['未说明', '已经付款', '尚未付款', '费用报销', '采购全额预付未交付', '办公用品本期已领用未付款不抵扣', '单税种已计提并缴清', '管理差旅报销', '公务用车报销', '业务招待报销', '服务已经完成',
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
  const [editVersion,setEditVersion]=useState(0)
  const [amendState,setAmendState]=useState<any>(null)
  const [voucherStatus, setVoucherStatus] = useState('posted')
  const [revisionEditing, setRevisionEditing] = useState(false)
  const [stagedFiles, setStagedFiles] = useState<{ id: string; filename: string }[]>([])
  const [transactionReviewHref,setTransactionReviewHref]=useState<string|null>(null)
  const [intakeReview, setIntakeReview] = useState<IntakeReviewState | null>(null)
  const [businessContext, setBusinessContext] = useState(searchParams.get('businessContext') || '未说明')
  const [draftProposal, setDraftProposal] = useState<DraftProposal | null>(null)
  const [analyzingDraft, setAnalyzingDraft] = useState(false)
  const [draftAnalysisError, setDraftAnalysisError] = useState(false)
  const dateEdited = useRef(false)
  const currentEntries = useRef(entries)
  currentEntries.current = entries
  const lastAutoEntries = useRef<Entry[]>([])
  const draftAnalysisVersion = useRef(0)
  const [reviewStateReady, setReviewStateReady] = useState(!isEdit)
  const [uploadKind, setUploadKind] = useState('invoice')
  const [previewing, setPreviewing] = useState<Attachment | null>(null)
  const [mergedAttachmentKindCounts, setMergedAttachmentKindCounts] = useState<Record<string, number>>({})
  const [attachmentSourceCounts, setAttachmentSourceCounts] = useState<Record<string, number>>({})
  const [attachmentKindSourceCounts, setAttachmentKindSourceCounts] = useState<Record<string, Record<string, number>>>({})

  const intakeKey = intakeDocumentIds.join(',')
  const [taxChoices, setTaxChoices] = useState<Record<number,string>>({})
  const [confirmedDate, setConfirmedDate] = useState<string | null>(null)
  const analyzeDraft = async (context: string, choices: Record<number,string> = {}, date = confirmedDate) => {
    if (!isIntakeCreate) return
    const version = ++draftAnalysisVersion.current
    setAnalyzingDraft(true)
    setDraftAnalysisError(false)
    try {
      const { data } = await http.post<DraftProposal>('/intake/groups/draft-proposal', {
        document_ids: intakeDocumentIds, business_context: context, tax_choices: choices, confirmed_date: date,
      })
      if (version !== draftAnalysisVersion.current) return
      const incoming: Entry[] = data.entries.length ? data.entries.map((entry) => ({
        ...entry, debit: toAmount(entry.debit), credit: toAmount(entry.credit),
      })) : data.account_candidate ? [
        { ...emptyEntry(), account_id: data.account_candidate.account_id, summary: data.note }, emptyEntry(),
      ] : [emptyEntry(), emptyEntry()]
      const previousEntries = lastAutoEntries.current
      const signature = (rows: Entry[]) => JSON.stringify(rows.map(e =>
        [e.account_id, e.sub_account || '', e.summary || '', toAmount(e.debit), toAmount(e.credit)]))
      if (previousEntries.length && signature(currentEntries.current) !== signature(previousEntries)
          && signature(incoming) !== signature(previousEntries)) {
        message.warning('分录已有人工调整，保留原分录。请按新口径手工更新，或重新打开预填页。')
        setDraftProposal({...data, ready_to_save:false, matched_rule:null,
          missing:['新建议尚未应用，请核对已有人工调整', ...data.missing]})
        return
      }
      if (context === '未说明' && data.business_context) setBusinessContext(data.business_context)
      setTaxChoices(choices)
      setDraftProposal(data)
      const existingNote = form.getFieldValue('note')
      const existingCustomer = form.getFieldValue('customer_id')
      const existingDate = form.getFieldValue('voucher_date')
      form.setFieldsValue({
        note: !existingNote || existingNote === draftProposal?.note ? data.note : existingNote,
        customer_id: existingCustomer || data.customer_id || undefined,
        voucher_date: dateEdited.current ? existingDate : data.voucher_date ? dayjs(data.voucher_date) : null,
      })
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
    } catch {
      if (version === draftAnalysisVersion.current) setDraftAnalysisError(true)
    } finally { if (version === draftAnalysisVersion.current) setAnalyzingDraft(false) }
  }

  useEffect(() => {
    if (!isIntakeCreate) return
    dateEdited.current = false
    lastAutoEntries.current = []
    setEntries([emptyEntry(), emptyEntry()])
    form.resetFields(['voucher_no', 'voucher_date', 'note', 'customer_id', 'required_attachment_kinds', 'bank_receipt_waived'])
    setDraftProposal(null)
    setConfirmedDate(null)
    const context = searchParams.get('businessContext') || '未说明'
    setBusinessContext(context)
    void analyzeDraft(context, {}, null)
    return () => { draftAnalysisVersion.current++ }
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
    setRevisionEditing(false)
    setStagedFiles([])
    setIntakeReview(null)
    http.get<VoucherDetail>(`/vouchers/${id}`).then((r) => {
      const v = r.data
      setVoucherStatus(v.status)
      setTransactionReviewHref(v.transaction_review_href||null)
      form.setFieldsValue({
        voucher_date: dayjs(v.voucher_date), note: v.note,
        voucher_no: v.voucher_no, customer_id: v.customer_id ?? undefined,
        required_attachment_kinds: v.configured_required_attachment_kinds ?? v.required_attachment_kinds ?? [],
        bank_receipt_waived: v.bank_receipt_waived ?? false,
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
  }, [id, isEdit, form, editVersion])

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
        required_attachment_kinds: v.configured_required_attachment_kinds ?? v.required_attachment_kinds ?? [],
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
  const waiveBankReceipt = Form.useWatch('bank_receipt_waived', form) === true
  const bankReceiptRequired = bankTransaction && !waiveBankReceipt
  const requiredKinds = Array.from(new Set([...(watchedRequiredKinds || []), ...(bankReceiptRequired ? ['receipt'] : [])]))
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

  const lockedFields = isEdit && !revisionEditing && (voucherStatus === 'posted' || Boolean(amendState?.needs_withdrawal))
  const columns = [
    {
      title: '摘要', dataIndex: 'summary',
      render: (_: unknown, _r: Entry, i: number) => (
        <Input disabled={lockedFields} value={entries[i].summary} placeholder="摘要"
          onChange={(e) => updateEntry(i, { summary: e.target.value })} />
      ),
    },
    {
      title: '会计科目', dataIndex: 'account_id', width: 240,
      render: (_: unknown, _r: Entry, i: number) => (
        <Select disabled={lockedFields} showSearch value={entries[i].account_id || undefined} placeholder="选择科目"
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
          <AutoComplete disabled={lockedFields} value={entries[i].sub_account} style={{ width: '100%' }}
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
        <InputNumber disabled={lockedFields} value={entries[i].debit || null} precision={2} style={{ width: '100%' }}
          controls={false} placeholder="0.00 (负数为红字)"
          onChange={(v) => updateEntry(i, { debit: Number(v) || 0, credit: 0 })} />
      ),
    },
    {
      title: '贷方金额', dataIndex: 'credit', width: 150,
      render: (_: unknown, _r: Entry, i: number) => (
        <InputNumber disabled={lockedFields} value={entries[i].credit || null} precision={2} style={{ width: '100%' }}
          controls={false} placeholder="0.00 (负数为红字)"
          onChange={(v) => updateEntry(i, { credit: Number(v) || 0, debit: 0 })} />
      ),
    },
    {
      title: '', width: 50,
      render: (_: unknown, _r: Entry, i: number) => (
        <Button type="text" danger icon={<DeleteOutlined />} disabled={lockedFields || entries.length <= 1}
          onClick={() => setEntries((prev) => prev.filter((_, idx) => idx !== i))} />
      ),
    },
  ]

  const intakeSourcesReady = !isIntakeCreate || (!analyzingDraft && !draftAnalysisError
    && draftProposal?.documents?.length === intakeDocumentIds.length
    && draftProposal.documents.every(doc => intakeDocumentIds.includes(doc.id) && doc.available && !doc.assigned))
  const voucherDate = Form.useWatch('voucher_date', form)

  const save = async (requestedStatus?: 'draft' | 'posted') => {
    if (invalidIntakeQuery) return message.error('收集原件编号无效，请从智能收集页重新选择')
    if (!reviewStateReady || !intakeSourcesReady) return message.error('请先核对原件是否完整且未归属')
    const values = await form.validateFields().catch(() => null)
    if (!values) return
    const valid = entries.filter((e) => e.account_id && (e.debit !== 0 || e.credit !== 0))
    if (valid.length < 1) return message.error('请至少填写一条有效分录')
    if (!balanced) return message.error(`借贷不平衡:借 ${yuan(totalDebit)} ≠ 贷 ${yuan(totalCredit)}`)

    const payload = {
      voucher_no: values.voucher_no || '',
      voucher_date: values.voucher_date.format('YYYY-MM-DD'),
      note: values.note || '',
      customer_id: values.customer_id ?? null,
      status: requestedStatus || 'draft',
      required_attachment_kinds: values.required_attachment_kinds ?? [],
      bank_receipt_waived: values.bank_receipt_waived === true,
      entries: valid.map((e) => ({
        summary: e.summary, account_id: e.account_id, sub_account: e.sub_account,
        // 编辑态可能仍是接口读回的字符串,提交前统一成数字
        debit: toAmount(e.debit), credit: toAmount(e.credit),
      })),
    }
    if (revisionEditing) {
      let reason = ''
      Modal.confirm({
        title: '提交原凭证更正审批',
        okText: '提交审批',
        content: <Space direction="vertical" style={{ width: '100%' }}>
          <span>审核人将核对修改内容及归期。审批通过后，同一凭证号显示最新内容。涉及记账的变动由系统保留冲销和更正的账务记录。</span>
          <Input.TextArea placeholder="更正原因（至少8字）" maxLength={300} onChange={e => { reason = e.target.value }} />
        </Space>,
        onOk: async () => {
          if (reason.trim().length < 8) {
            message.warning('请填写至少8字的更正原因')
            throw new Error('未填写更正依据')
          }
          await http.post('/vouchers/' + id + '/revision', {
            target: payload, reason: reason.trim(), attachment_ids: attachments.map(item => item.id),
            staged_file_ids: stagedFiles.map(item => item.id),
          })
          message.success('已提交更正；审批后原凭证显示最新版本')
          setRevisionEditing(false)
          setEditVersion(v => v + 1)
        },
      })
      return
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
        setVoucherStatus((res.data as VoucherDetail).status)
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

  const removeStagedFile = async (fileId: string) => {
    await http.delete(`/vouchers/${id}/revision-attachments/${fileId}`)
    setStagedFiles(files => files.filter(file => file.id !== fileId))
  }

  const uploadProps = {
    showUploadList: false,
    customRequest: async (opt: { file: unknown; onSuccess?: (b: unknown) => void; onError?: (e: Error) => void }) => {
      if (!isEdit) { message.warning('请先保存凭证,再上传附件'); return }
      const fd = new FormData()
      fd.append('file', opt.file as Blob)
      fd.append('kind', uploadKind)
      try {
        if (revisionEditing) {
          const { data } = await http.post<{id: string; filename: string}>(`/vouchers/${id}/revision-attachments`, fd)
          setStagedFiles(old => [...old, data])
          message.success('资料已暂存，随本次更正一起提交审批')
          opt.onSuccess?.({})
          return
        }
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
      {isEdit&&id&&<TransactionAmendment key={`${id}:${editVersion}`} voucherId={Number(id)} onState={setAmendState} onChanged={()=>setEditVersion(v=>v+1)}/>}
      {transactionReviewHref&&id&&<Alert type="info" showIcon style={{marginBottom:16}} message={voucherStatus==='draft'?'交易接口草稿：保存保留草稿，核对与入账授权可连续办理':'交易接口凭证已入账'} description={voucherStatus==='draft'?'先保存变更，再申请指定人员重新核对。退款须先满足原收款等依赖。':'使用凭证内的“更正凭证”修改需要更正的字段，然后提交审批。'} action={<Button onClick={()=>navigate(transactionReviewHref)}>前往交易核对 / 指定人员审核</Button>}/> }
      {isEdit && !reviewStateReady && <Alert type="warning" showIcon style={{ marginBottom: 16 }}
        message="正在核对凭证来源状态" description="状态读取完成后才能保存或过账。" />}
      {amendState?.is_correction && <Alert showIcon type="warning" style={{marginBottom:16}} message="关联更正 / 差额调整草稿" description={<span>请填写本次调整分录，原单金额不会复制；先保存，再提交指定人员审核。原单、退款及订阅分月依据请一并核对。<a href={`/vouchers/${amendState.origin_id}`}>查看原凭证及依据</a></span>}/>}
      <PrepaidSchedule accounts={accounts} original={() => isEdit ? form.getFieldValue('voucher_no') : ''} />
      {isIntakeCreate && <Alert type="info" showIcon style={{ marginBottom: 16 }}
        message={`智能收集原件 ${intakeDocumentIds.length} 份`}
        description="请核对业务期间、原件、结算归属和借贷分录。保存时这些原件会随同一张草稿入库。草稿须人工复核后才能过账。" />}
      {isIntakeCreate && <Card size="small" title="原件识别与草稿预填" style={{ marginBottom: 16 }}>
        <Space wrap><Select value={businessContext} style={{ minWidth: 250 }} popupMatchSelectWidth={420} options={[
          ...(draftProposal?.scene_options?.length ? [{label:'当前原件与账套规则可匹配，请确认实际发生的场景',
            options:draftProposal.scene_options.map(s=>({value:s.context,label:s.context+' · '+(s.source==='tenant'?'本账套':'系统')+' '+s.rule_name}))}] : []),
          {label:'其他场景', options:intakeContexts.filter(value=>!draftProposal?.scene_options?.some(s=>s.context===value))
            .map(value=>({value, label:value === '未说明' && draftProposal?.auto_basis === 'paid_order'
              ? '电商订单已实付 · 付款归属待核对' : value}))}
        ]}
          onChange={v => { setBusinessContext(v); void analyzeDraft(v) }} /><Button loading={analyzingDraft} onClick={() => void analyzeDraft(businessContext, taxChoices)}>重新分析并补全空白项</Button></Space>
        {draftProposal?.allocations?.map(ticket => (
          <Space wrap key={ticket.document_id} style={{display:'flex', marginTop:8}}>
            <span>#{ticket.document_id} {ticket.invoice_no} · 开票 {ticket.issued_on || '待核'} · 所属期 {ticket.service_period || '待核'} · 含税 {ticket.gross ?? '待核'} · 税额 {ticket.tax ?? '待核'}</span>
            {ticket.can_gross && <Select style={{width:310}} disabled={analyzingDraft}
              placeholder="请逐票确认税务口径" allowClear value={taxChoices[ticket.document_id]}
              options={[{value:'gross', label:'已核实不抵扣，按含税金额计入'},
                {value:'deduct', label:'已核实扣税凭证、用途及本期全额抵扣', disabled:!ticket.can_deduct}]}
              onChange={value => { const next = {...taxChoices}
                if (value) next[ticket.document_id] = value
                else delete next[ticket.document_id]
                void analyzeDraft(businessContext, next)
              }} />}
          </Space>
        ))}
        {draftProposal?.allocations?.some(t => t.can_gross && !t.can_deduct) && <p>抵扣预填需一般纳税人、匹配的购方税号、完整票号和税价数据，以及启用的 2221 应交增值税（进项税额）明细。特殊用途或部分抵扣请单独核算。</p>}
        {draftAnalysisError && <Alert style={{ marginTop: 12 }} type="error" showIcon
          message="无法读取本组原件及预填。请重试分析，或返回智能收集核对原件权限和归属。" />}
        {draftProposal?.reimbursement_checklist && <details style={{marginTop:8}}>
          <summary>{draftProposal.reimbursement_checklist.category} · 报销资料清单</summary>
          {draftProposal.reimbursement_checklist.items.map(item => <div key={item.kind}>
            {item.present ? '已收集' : item.suggested ? '建议核对' : '待补或核对'} · {item.label}
          </div>)}
        </details>}
        {draftProposal?.documents?.length ? <IntakePrefillSources
          key={intakeKey} documents={draftProposal.documents} /> : null}
        {(draftProposal?.allocations?.length || (voucherDate && dateEdited.current)) ? <Button style={{marginTop:8}} disabled={analyzingDraft}
          onClick={() => {
            const date = form.getFieldValue('voucher_date')?.format('YYYY-MM-DD')
            if (!date) return message.warning('请先选择凭证日期')
            setConfirmedDate(date); void analyzeDraft(businessContext, taxChoices, date)
          }}>确认下方凭证日期为本组业务日</Button> : null}
        {draftProposal && <Alert style={{ marginTop: 12 }} type={draftProposal.ready_to_save ? 'success' : 'warning'} showIcon
          message={draftProposal.ready_to_save ? '可以保存待复核草稿' : draftProposal.entries.length
            ? '已有规则分录建议，仍待核对' : '已展示可识别字段，待补证或核对'}
          description={<Space direction="vertical" size={0}>
            {draftProposal.matched_rule && <span>匹配规则：{draftProposal.matched_rule.name}（{draftProposal.matched_rule.source === 'system' ? '系统' : '账套'}）</span>}
            {draftProposal.customer_name && <span>票面往来单位：{draftProposal.customer_name}</span>}
            {draftProposal.invoice_date && <span>开票日期：{draftProposal.invoice_date}（不自动作为凭证日期）</span>}
            {draftProposal.account_candidate && <span>辅助科目候选：{draftProposal.account_candidate.account_code} {draftProposal.account_candidate.account_name}（{draftProposal.account_candidate.source === 'model' ? '模型' : '内置规则'}；{draftProposal.account_candidate.reason}）。仍须补齐借贷分录。</span>}
            {draftProposal.missing.map((item) => <span key={item}>待补：{item}</span>)}
            {draftProposal.warnings.map((item) => <span key={item}>待核对：{item}</span>)}
            {draftProposal.contract_calculation&&<span>专项计算：{draftProposal.contract_calculation.calculations.formula} <a href={draftProposal.contract_calculation.source_url} target="_blank" rel="noreferrer">官方案例依据</a></span>}
            {draftProposal.review_notes?.map(item=><span key={item}>{item}</span>)}
          </Space>} />}
        {intakeReview?.contract_evidence?.map(item=><Alert key={item.document_id} style={{marginTop:8}} type="info" message={item.title}
          description={<>{item.error||item.calculations?.formula} {item.source_url&&<a href={item.source_url} target="_blank" rel="noreferrer">官方依据</a>}。进度、成本和前期余额仍须与业务台账核对；草稿生成不等于批准过账。</>}/>) }
      </Card>}
      {intakeReview?.is_intake_voucher && voucherStatus === 'draft' && <Alert type="warning" showIcon style={{ marginBottom: 16 }}
        message={intakeReview.reviewed_at ? '当前草稿已复核；修改后须重新复核' : '智能制证草稿待人工复核'}
        description="先保存修改，再核对关联原件和分录，最后确认过账。" />}
      {intakeReview?.paid_order_review && <Alert showIcon type="warning" style={{ marginBottom: 16 }}
        message="电商订单结算复核" description={intakeReview.paid_order_review} />}
      <Form form={form} disabled={lockedFields} layout="inline" initialValues={{ voucher_date: hasIntakeQuery ? undefined : dayjs() }}
        style={{ marginBottom: 16, rowGap: 12 }}>
        <Form.Item name="voucher_date" label="凭证日期" rules={[{ required: true }]}>
          <DatePicker onChange={() => {
            if (isIntakeCreate) {
              dateEdited.current = true
              if (confirmedDate) {
                setConfirmedDate(null)
                void analyzeDraft(businessContext, taxChoices, null)
              }
            }
          }} />
        </Form.Item>
        <Form.Item name="voucher_no" label="凭证号">
          <Input disabled={revisionEditing || lockedFields} placeholder="留空自动生成" allowClear />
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

      <Space id="correction-actions" style={{ marginTop: 12 }}>
        <Button disabled={lockedFields} icon={<PlusOutlined />} onClick={() => setEntries((p) => [...p, emptyEntry()])}>
          增加分录
        </Button>
        {revisionEditing && <Button type="primary" onClick={() => void save()}>提交凭证更正</Button>}
        {revisionEditing && <Button onClick={async () => {
          await Promise.all(stagedFiles.map(file => removeStagedFile(file.id)))
          setRevisionEditing(false)
          setEditVersion(v => v + 1)
        }}>放弃本次编辑</Button>}
        {!revisionEditing && <Button type="primary" icon={<SaveOutlined />} loading={saving} disabled={lockedFields || invalidIntakeQuery || !reviewStateReady || !intakeSourcesReady} onClick={() => void save()}>
          {voucherStatus === 'posted' && isEdit ? '保存凭证' : '保存草稿'}
        </Button>}
        {isEdit && intakeReview?.is_intake_voucher && voucherStatus === 'draft' && <>
          <Button loading={reviewing} onClick={() => void reviewIntakeVoucher()}>复核原件与分录</Button>
          {!intakeReview.paid_order_review && <Button disabled={!intakeReview.reviewed_at}
            loading={saving} onClick={() => void save('posted')}>确认过账</Button>}
        </>}
        {isEdit && !revisionEditing && amendState?.can_revise && <Button type="primary" onClick={() => {
          setStagedFiles(amendState.staged_files || [])
          setRevisionEditing(true)
        }}>更正凭证</Button>}
        {isEdit && amendState?.can_discard_empty && <Button danger onClick={() => Modal.confirm({
          title: '作废这张空白更正草稿？', okText: '作废草稿', okButtonProps: { danger: true },
          content: '系统会保留作废记录并打开原凭证。请在原凭证发起需要的更正。',
          onOk: async () => {
            await http.delete('/vouchers/' + id)
            message.success('空白草稿已作废，原凭证保持原值')
            navigate('/vouchers/' + amendState.origin_id, { replace: true })
          },
        })}>作废空白更正草稿</Button>}
        {isEdit && amendState && voucherStatus === 'draft' && !amendState.is_generated &&
          (!intakeReview?.is_intake_voucher || !!intakeReview.paid_order_review) &&
          !amendState.needs_withdrawal && !amendState.can_discard_empty &&
          <Button loading={saving} disabled={!!intakeReview?.paid_order_review && !intakeReview.reviewed_at} onClick={() => Modal.confirm({
            title: '提交凭证入账审批？',
            content: '本次提交已保存的分录和附件。审批通过之前，凭证保持未入账。',
            okText: '提交审批',
            onOk: async () => {
              setSaving(true)
              try {
                await http.post(`/vouchers/${id}/submit`)
                message.success('已提交入账审批')
                setEditVersion(v => v + 1)
              } finally {
                setSaving(false)
              }
            },
          })}>提交审批</Button>}
        {isEdit && !amendState?.is_generated && (
          <Button danger icon={<RollbackOutlined />} onClick={reverse}>
            红字冲销
          </Button>
        )}
      </Space>

      <Divider />
      <h3>附件凭证(发票 / 银行回单 / 合同 / 完税证明 / 其他)</h3>
      {isIntakeCreate && <p>上方列出的 {draftProposal?.documents?.length ?? 0} 份智能收集原件待随草稿保存。</p>}
      <Form form={form} disabled={lockedFields} layout="inline" style={{ marginBottom: 12, rowGap: 8 }}>
        <Form.Item name="bank_receipt_waived" valuePropName="checked" hidden>
          <Checkbox />
        </Form.Item>
        <Form.Item name="required_attachment_kinds" label="需要附件（手工设置）">
          <Select mode="multiple" allowClear placeholder="选择本凭证应补齐的原始单据"
            style={{ minWidth: 360 }} options={KIND_OPTIONS}
            onChange={(kinds: string[]) => {
              if (kinds.includes('receipt')) form.setFieldValue('bank_receipt_waived', false)
              else if (bankTransaction && watchedRequiredKinds?.includes('receipt'))
                form.setFieldValue('bank_receipt_waived', true)
            }} />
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
        message={waiveBankReceipt ? '本凭证已取消银行回单要求' :
          '凭证含银行存款分录，默认要求上传本次银行回单。关联凭证或合同的历史回单仅供查阅。'}
        action={!lockedFields && (
          <Button size="small" onClick={() => {
            if (!waiveBankReceipt) {
              form.setFieldValue('required_attachment_kinds', (watchedRequiredKinds || []).filter(kind => kind !== 'receipt'))
            }
            form.setFieldValue('bank_receipt_waived', !waiveBankReceipt)
          }}>{waiveBankReceipt ? '恢复银行回单要求' : '取消银行回单要求'}</Button>
        )} />}
      {!isEdit && <Text type="secondary">可先保存已核实的平衡分录为草稿，后续再上传或关联所缺附件。</Text>}
      {isEdit && (
        <>
          {!lockedFields && (!revisionEditing || amendState?.is_generated) && <Space style={{ marginBottom: 12 }}>
            <Select value={uploadKind} style={{ width: 130 }} onChange={setUploadKind}
              options={KIND_OPTIONS} />
            <Upload {...uploadProps}>
              <Button icon={<UploadOutlined />}>{revisionEditing ? '补充更正资料' : '上传附件'}</Button>
            </Upload>
            {voucherStatus==='draft' && !revisionEditing && <Button
              onClick={()=>Modal.confirm({title:'前往智能收集补件？',
                content:'请先保存当前分录变更。可在智能收集上传新附件或选择已收集原件，再补入这张草稿。',
                okText:'前往补件',onOk:()=>navigate(`/intake?supplementDraft=${id}`)})}>
              从智能收集补件
            </Button>}
          </Space>}
          {revisionEditing && stagedFiles.length > 0 && <Space wrap>
            {stagedFiles.map(item => <Tag key={item.id} closable onClose={event => {
              event.preventDefault()
              void removeStagedFile(item.id)
            }}>{item.filename}（待审批）</Tag>)}
          </Space>}
          <Divider orientation="left">本凭证附件（本次交易）</Divider>
          <Table rowKey="id" size="small" pagination={false} dataSource={attachments}
            locale={{ emptyText: '暂无附件' }}
            columns={[
              {
                title: '类型', dataIndex: 'kind', width: 130,
                render: (k: string, r: Attachment) => (
                  <Select disabled={lockedFields || revisionEditing} size="small" value={k} style={{ width: 110 }} options={KIND_OPTIONS}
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
                    {revisionEditing ? <Button type="link" onClick={() => setAttachments(items => items.filter(item => item.id !== r.id))}>从新版移除</Button>
                      : !lockedFields && <Popconfirm title="删除该附件?" onConfirm={() => removeAttachment(r.id)}>
                        <Button type="text" danger icon={<DeleteOutlined />} />
                      </Popconfirm>}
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

type Schedule = { voucher_no:string; voucher_id:number; debit:string; credit:string; amount:string;
  lines:{month:string; amount:string; remaining:string}[] }

function PrepaidSchedule({accounts, original}: {accounts:Account[]; original:()=>string}) {
  const [open, setOpen] = useState(false)
  const [result, setResult] = useState<Schedule>()
  const [loading, setLoading] = useState(false)
  const [form] = Form.useForm()
  const download = () => {
    if (!result) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], {type:'application/json'}))
    const link = document.createElement('a')
    link.href = url
    link.download = '预付分摊底稿-' + result.voucher_id + '.json'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 30000)
  }
  return <>
    <Button style={{marginBottom:12}} onClick={() => {
      form.resetFields(); form.setFieldValue('voucher_no', original()); setResult(undefined); setOpen(true)
    }}>预付服务按月分摊</Button>
    <Modal open={open} forceRender title="预付服务分摊底稿" footer={null} onCancel={() => !loading && setOpen(false)}>
      <p>仅适用于服务逐月均匀受益。请先核对合同、已摊金额和可抵扣税额，仅填实际待摊费用。系统按整月均摊并调平分币尾差，不查验剩余预付余额，也不生成凭证或过账。</p>
      <Form form={form} disabled={loading} onValuesChange={() => setResult(undefined)}
        onFinish={async ({months, ...values}) => {
          setLoading(true); setResult(undefined)
          try {
            const {data} = await http.post<Schedule>('/intake/prepaid-schedule', {
              ...values, first:months[0].format('YYYY-MM'), last:months[1].format('YYYY-MM'),
            })
            setResult(data)
          } finally { setLoading(false) }
        }}>
        <Form.Item name="voucher_no" label="原预付凭证号" rules={[{required:true}]}><Input maxLength={40}/></Form.Item>
        <Form.Item name="amount" label="待摊金额" rules={[{required:true}]}><InputNumber stringMode min="0.01" step="0.01" style={{width:'100%'}} /></Form.Item>
        <Form.Item name="months" label="服务起止月" rules={[{required:true}]}><DatePicker.RangePicker picker="month"/></Form.Item>
        <Form.Item name="expense_id" label="费用科目" rules={[{required:true}]}><Select options={accounts
          .filter(a => ['管理费用','销售费用'].includes(a.name)).map(a => ({value:a.id,label:a.code+' '+a.name}))}/></Form.Item>
        <Space><Button htmlType="submit" loading={loading}>计算分摊</Button>
          {result && <Button onClick={download}>下载底稿 JSON</Button>}</Space>
      </Form>
      {result && <><p>借 {result.debit} / 贷 {result.credit} · 合计 {result.amount}</p>
        <Table rowKey="month" size="small" pagination={{pageSize:6}} dataSource={result.lines} columns={[
          {title:'所属月',dataIndex:'month'}, {title:'本月摊销',dataIndex:'amount'}, {title:'计划剩余',dataIndex:'remaining'},
        ]}/></>}
    </Modal>
  </>
}
