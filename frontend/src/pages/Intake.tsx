import { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, Button, Card, Checkbox, Col, Empty, Input, List, Modal, Progress, Row, Select, Space, Tabs, Tag, Typography, message } from 'antd'
import { InboxOutlined, ReloadOutlined } from '@ant-design/icons'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { http, Account } from '../api'
import AuthorizationReview from '../components/AuthorizationReview'
import SettlementOperationsReview from '../components/SettlementOperationsReview'
import ExpenseSplitReview from '../components/ExpenseSplitReview'
import RelationSuggestions from '../components/RelationSuggestions'
import TransactionPerspective from '../components/TransactionPerspective'
import UploadOutcomeReview from '../components/UploadOutcomeReview'
import ManualGroupReview from '../components/ManualGroupReview'
import SettlementGuide from '../components/SettlementGuide'

interface CollectedDocument {
  is_red?: boolean
  id: number
  original_name: string
  status: string
  pre_voucher_history?: {number:string;status:string;document_ids:number[];reason?:string}[]
  document_type: string
  extracted_fields: Record<string, unknown>
  warnings: string[]
  duplicate: boolean
  voucher_id: number | null
  expense_claim_id: number | null
  batch_id: number | null
}

interface AccountSuggestion {
  account_id: number
  account_code: string
  account_name: string
  reason: string
  confidence: number | null
  source?: 'approved_rule' | 'rule' | 'model' | string
  business_event?: string
  party_role?: string
  warnings?: string[]
  feedback_id?: number | null
  feedback_status?: string | null
}

interface TemplatePreview {
  matched: boolean
  source?: 'tenant' | 'system'
  preset_code?: string | null
  signal?: string | null
  role?: string
  event?: string
  name?: string
  version?: number
  rationale?: string
  lines?: { side: 'debit' | 'credit'; account_code: string; account_name: string; sub_account_name?: string; amount_basis: string }[]
  warnings: string[]
}

interface Candidate {
  target_type: string
  target_id: number
  score: number
  reasons: string[]
  recommended: boolean
}

type QueueRow = {
  name: string
  phase: '排队中' | '上传识别中' | '已收集' | '上传失败' | '排队补识别' | '补识别中' | '已有归属，保持不变' | '已补识别' | '待核对'
  doc?: CollectedDocument
  issue?: string
}

export type UploadItem = {
  document_ids: number[]
  evidence?: string[]
  next_step?: string
  pre_voucher_number?: string
  related_ids?: number[]
  prior_voucher_ids?: number[]
} & (
  | { status: 'draft'; voucher_id: number; existing: boolean; supplemented?:boolean; matched_rule?: {name:string} }
  | { status: 'prefill'; business_context: string; issues: string[] }
  | { status: 'review'; issues?: string[]; pre_voucher_number?:string }
  | { status: 'related'; group_id: number; issues?: string[] }
  | { status: 'attached'; voucher_id: number; issues?: string[] }
  | { status: 'claim_draft'; expense_claim_id: number }
)

export type UploadResult = UploadItem | {status:'batch'|'review'; items:UploadItem[]}

interface Reconciliation {
  pre_voucher?: {number:string;token:string;facts:Record<string,string>[];sources:[number,number][];alternatives:number[][]}
  prepare_advance?: boolean
  reimbursement_checklist?: {category:string;items:{kind:string;label:string;present:boolean;suggested:boolean}[]}
  open_prefill?:boolean
  invoice_id:number|null
  document_ids:number[]
  action:'draft'|'claim'|'supplement'|null
  context:string
  evidence:string[]
  issues:string[]
  claim_id?:number|null
  token?:string
  proposal?:{voucher_date:string; note:string; matched_rule?:{name:string}}
}

interface GroupPreview {
  document_ids: number[]
  reasons: string[]
  warnings: string[]
  candidates: Candidate[]
}

interface IntakeBatch {
  id: number
  status: 'open' | 'finished'
  grouping_status: 'queued' | 'running' | 'completed' | 'failed'
  grouping_error: string
  grouping_attempts: number
  groups: { document_ids: number[]; warnings: string[] }[]
  created_at: string
  finished_at: string | null
  document_ids: number[]
  total: number
  assigned: number
  needs_review: number
}

interface ExpenseClaimOption {
  id: number
  claim_no: string
  reason: string
  status: string
  total_amount: number | string
}

const statusLabel: Record<string, string> = {
  pending: '待处理', processing: '识别中', recognized: '待确认', needs_review: '待人工核对',
  unassigned: '待归属', assigned: '已归属', duplicate: '重复文件', failed: '处理失败',
}

const claimStatusLabel: Record<string, string> = {
  draft: '草稿', pending: '审批中', approved: '已通过', rejected: '已驳回',
  voucher_draft: '凭证待复核/过账', paid: '凭证已过账', voucher_missing: '关联凭证缺失',
}

const typeLabels: Record<string, string> = {expense_manifest:'报销汇总表',journal_reference:'记账凭证副本',
  expense_split:'费用分割单', split_settlement:'分割结算确认单',
  travel_itinerary:'出行行程单', claim_authorization:'委托代领授权书', expense_claim:'费用报销单', acceptance:'采购验收单', retail_receipt:'零售小票', invoice:'发票', payment:'银行回单', payment_proof:'支付凭证', order:'订单', tax_payment:'税票',
  contract:'合同', ticket:'客票', unknown:'类型待确认',
}

const fieldLabels: Record<string, string> = {lodging_name:'酒店名称',check_in:'入住日期',check_out:'离店日期',travel_platform:'出行平台',payment_provider:'支付渠道',travel_operator:'行程运营主体',platform_dates:'平台页面日期（含义待核）',order_paid_amount:'订单实付金额', order_total:'订单金额', delivery_on:'订单显示的签收或送达日期', order_date:'下单日期（非履约日期）', order_paid_on:'订单支付日期（非履约日期）', order_status:'订单状态', payment_method:'支付方式', card_last4:'交易卡末四位（非完整账号）', original_amount:'原币交易金额', original_currency:'原币币种', statement_descriptor:'消费账单描述', service_from:'服务开始日', service_until:'服务结束日', reference_voucher_no:'凭证编号',journal_company:'核算单位',journal_date:'凭证日期',journal_debit:'借方合计',journal_credit:'贷方合计',
  tax_items:'缴款明细',tax_includes_late_fee:'回单含税收滞纳金',
  settlement_origin:'原往来凭证号',settlement_line:'原分录行号',settlement_kind:'结算方式',difference_type:'差额性质',

  acceptance_no:'验收单号', acceptance_status:'验收结论', acceptance_on:'验收日期',
  split_no:'分割单号', split_issuer:'开具方', split_issuer_tax:'开具方税号',
  split_receiver:'受益方', split_receiver_tax:'受益方税号', split_invoice:'原发票号码',
  split_seller_tax:'原票销方税号', split_gross:'原票价税合计', issuer_share:'开具方承担金额',
  split_purpose:'费用项目', split_basis:'分摊依据', split_units:'分摊总量', receiver_units:'受益方用量',
  split_approval:'审批结论', split_status:'分割结算状态', split_date:'确认日期', split_agreed:'双方确认',
  split_warning:'分割资料异常', principal_name:'委托人', agent_name:'代理人', agent_account:'代理人收款账号',
  authorization_company:'委托书付款单位', authorization_tax_id:'付款单位税号',
  valid_from:'授权起始日', valid_until:'授权截止日', authority:'代理权限',
  claimant_name:'报销申请人', claim_items:'报销明细金额', claim_approved:'报销审批结论',
  payer_bank:'付款方开户行', payee_bank:'收款方开户行', billing_type:'计费类型', tax_display:'税额标记', bank_account_type:'银行户别', bank_kind:'回单业务',
  bank_service:'银行服务', payer_account:'付款账号', payee_account:'收款账号', receipt_no:'回单编号',
  transaction_status:'交易状态', currency:'币种', bank_account:'银行账号',
  settlement_status:'结算状态', claim_no:'报销单号',
  original_invoice_no: '原蓝票号码', original_invoice_code: '原蓝票代码', is_red: '红字标记',
  accrual_voucher_no:'原计提凭证号', payer_tax_id:'付款方税号', payee_tax_id:'收款方税号',
  tax_payment_no:'缴款序号', taxpayer_name:'纳税人名称', taxpayer_id:'纳税人识别号', tax_type:'税种',
  merchant_receipt:'商户收据类型', receipt_total:'票面原币合计', receipt_currency:'票面币种', tax_period:'税款所属期', tax_paid:'实缴税款', tax_review:'税款核对',
  invoice_no: '发票号码', invoice_code: '发票代码', invoice_type: '发票类型',
  issued_on: '开票日期', total_amount: '价税合计', net_amount: '未税金额',
  tax_amount: '税额', tax_rate: '税率', service_period: '服务期间',
  seller_name: '销售方', seller_tax_id: '销售方税号',
  buyer_name: '购买方', buyer_tax_id: '购买方税号',
  amount: '金额', date: '业务日期',
  payer_name:'付款人', payee_name:'收款人', transaction_amount:'交易金额', transaction_on:'交易日期',
  occurred_on:'业务日期', transaction_no:'流水号', contract_no:'合同编号', ticket_no:'客票号码', attachment_type:'附件类别',
  merchant: '商家', description: '项目名称', order_no: '订单号',
}

const contextOptions = [
  '未说明', '已经付款', '尚未付款', '费用报销', '采购全额预付未交付', '办公用品本期已领用未付款不抵扣', '单税种已计提并缴清', '管理差旅报销', '公务用车报销', '业务招待报销', '服务已经完成',
  '预收服务已经完成', '仅开票尚未履约', '银行手续费', '银行利息',
  '银行利息已入账', '退款或红冲',
  '材料已验收且已付款', '材料已验收尚未付款',
  '商品已验收且已付款', '商品已验收尚未付款',
  '银行回单业务已核实',
]

const eventLabels: Record<string, string> = {
  invoice_only: '票面资料，业务事实待核对', payment_confirmed: '经办人选择已付款',
  unpaid: '经办人选择尚未付款', reimbursement: '费用报销',
  service_fulfilled: '服务已完成', invoice_unfulfilled: '仅开票未履约',
  advance_fulfilled: '预收服务已完成', bank_interest_received: '银行利息已入账',
  inventory_received_paid: '存货验收入库且已付款',
  inventory_received_unpaid: '存货验收入库尚未付款',
  bank_transaction_confirmed: '银行回单业务已核实',
  reversal: '退款或红冲', production_use: '生产用途',
}

const roleLabels: Record<string, string> = { buyer: '购买方', seller: '销售方', neutral: '银行往来', unknown: '待确认' }

function recognitionLabel(name: string, value: unknown, documentType: string) {
  const source = (value as { source?: string } | null)?.source || ''
  if (name === 'total_amount' && documentType === 'expense_split') return '本企业承担金额'
  if (source.endsWith(':tender-row') && name === 'total_amount') return 'PayPal 实付'
  if (source.endsWith(':tender-row') && name === 'currency') return '实付币种'
  if (source.endsWith(':consumption-row') && name === 'transaction_amount') return '人民币扣款金额'
  if (source.endsWith(':consumption-row') && name === 'currency') return '扣款币种'
  return fieldLabels[name] || name
}

function fieldText(value: unknown, showAmountEvidence = false) {
  if (value == null || value === '') return <Typography.Text type="secondary">—</Typography.Text>
  if (typeof value === 'object' && !Array.isArray(value)) {
    const field = value as Record<string, unknown>
    const display = String(field.value ?? '—')
    const evidence = field.original_text && String(field.original_text) !== display
      ? `原文：${String(field.original_text)}` : ''
    const confidence = typeof field.confidence === 'number'
      ? `置信度 ${Math.round(field.confidence * 100)}%` : ''
    const source = field.source ? `来源 ${String(field.source)}` : ''
    const conflicts = showAmountEvidence && Array.isArray(field.conflicts) ? field.conflicts : []
    const components = showAmountEvidence && Array.isArray(field.non_total_candidates) ? field.non_total_candidates : []
    return <Space direction="vertical" size={0}>
      <Typography.Text>{display}</Typography.Text>
      {(evidence || confidence || source) && <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        {[evidence, confidence, source].filter(Boolean).join(' · ')}
      </Typography.Text>}
      {conflicts.length > 0 && <details>
        <summary>待核对金额或币种（{conflicts.length}）</summary>
        <ul>{conflicts.map((candidate, index) => <li key={index}>{fieldText(candidate)}</li>)}</ul>
      </details>}
      {components.length > 0 && <details>
        <summary>识别金额依据（{components.length}）</summary>
        <ul>{components.map((candidate, index) => <li key={index}>{fieldText(candidate)}</li>)}</ul>
      </details>}
    </Space>
  }
  return String(value)
}

export default function Intake() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const requestedDraft = searchParams.get('supplementDraft') ?? ''
  const draftTarget = /^\d+$/.test(requestedDraft) && Number.isSafeInteger(Number(requestedDraft))
    ? Number(requestedDraft) : 0
  const [documents, setDocuments] = useState<CollectedDocument[]>([])
  const [loading, setLoading] = useState(false)
  const [rescanning, setRescanning] = useState(false)
  const [revision, setRevision] = useState(0)
  const [advanced, setAdvanced] = useState(false)
  const [processing, setProcessing] = useState(false)
  const picker = useRef<HTMLInputElement>(null)
  const [queue, setQueue] = useState<QueueRow[]>([])
  const [manualReason,setManualReason] = useState('')
  const [manualOpen, setManualOpen] = useState(false)
  const currentIds = useRef<number[]>([])
  const uploadLock = useRef(false)
  const [uploadItems, setUploadItems] = useState<UploadItem[]>([])
  const [expensePolicy,setExpensePolicy]=useState<any>(null)
  useEffect(()=>{http.get('/intake/expense-policy').then(r=>setExpensePolicy(r.data)).catch(()=>undefined)},[])
  const [failedFiles, setFailedFiles] = useState<string[]>([])
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [groups, setGroups] = useState<GroupPreview[]>([])
  const [batches, setBatches] = useState<IntakeBatch[]>([])
  const [batchId, setBatchId] = useState<number | null>(null)
  const [batchBusy, setBatchBusy] = useState(false)
  const [suggesting, setSuggesting] = useState(false)
  const [suggestion, setSuggestion] = useState<AccountSuggestion | null>(null)
  const [feedbackOpen, setFeedbackOpen] = useState(false)
  const [feedbackDecision, setFeedbackDecision] = useState<'accepted' | 'corrected' | 'rejected'>('accepted')
  const [feedbackAccount, setFeedbackAccount] = useState<string | undefined>()
  const [feedbackNote, setFeedbackNote] = useState('')
  const [feedbackAccounts, setFeedbackAccounts] = useState<Account[]>([])
  const [feedbackDone, setFeedbackDone] = useState(false)
  const [templatePreview, setTemplatePreview] = useState<TemplatePreview | null>(null)
  const [previewingTemplate, setPreviewingTemplate] = useState(false)
  const [businessContext, setBusinessContext] = useState('未说明')
  const [claimPickerGroup, setClaimPickerGroup] = useState<GroupPreview | null>(null)
  const [claimPickerId, setClaimPickerId] = useState<number | null>(null)
  const [claimOptions, setClaimOptions] = useState<ExpenseClaimOption[]>([])
  const [claimPickerBusy, setClaimPickerBusy] = useState(false)
  const [draftBusy, setDraftBusy] = useState(false)
  const analysisVersion = useRef(0)

  const loadDocuments = useCallback(async () => {
    setLoading(true)
    try {
      const [{ data }, { data: batchData }] = await Promise.all([
        http.get<CollectedDocument[] | { items: CollectedDocument[] }>('/intake/documents'),
        http.get<IntakeBatch[]>('/intake/batches'),
      ])
      const rows = Array.isArray(data) ? data : data.items
      // The main inbox returns the latest 100 only. A duplicate can be much older.
      const missing = currentIds.current.filter(id => !rows.some(row => row.id === id))
      const extra: CollectedDocument[] = []
      for (let i=0; i<missing.length; i+=5) {
        const requests = missing.slice(i,i+5).map(id => http.get<CollectedDocument>('/intake/documents/'+id))
        for (const result of await Promise.allSettled(requests)) {
          if (result.status === 'fulfilled') extra.push(result.value.data)
        }
      }
      const all = [...extra, ...rows]
      setDocuments(all)
      const available = new Set(all
        .filter((document) => !document.voucher_id && !document.expense_claim_id)
        .map((document) => document.id))
      setSelectedIds((ids) => ids.filter((id) => available.has(id)))
      setBatches(batchData)
      setRevision(v => v + 1)
      setBatchId((current) => current !== null && batchData.some((batch) => batch.id === current)
        ? current : null)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void loadDocuments() }, [loadDocuments])

  const uploadFile = async (file: File) => {
    const body = new FormData()
    body.append('file', file)
    const {data} = await http.post<CollectedDocument>('/intake/documents', body, {
      timeout:120000, params:batchId === null ? undefined : {batch_id:batchId},
    })
    return data
  }

  const openPrefill = (ids:number[], context:string) => navigate('/vouchers/new?'+new URLSearchParams({
    intakeDocumentIds:ids.join(','), businessContext:context,
  }))

  const completeGroups = async (ids:number[], navigateSingle:boolean) => {
    const {data} = await http.post<UploadResult>('/intake/groups/complete-upload',
      {document_ids:ids, include_related:true}, {timeout:120000})
    if ('prepared_customers' in data && Number(data.prepared_customers) > 0)
      message.info(`已按完整票面身份准备 ${data.prepared_customers} 条往来档案，原有及停用档案保持不变`)
    await displayResult(data, ids, navigateSingle)
  }

  const displayResult = async (data:UploadResult, ids:number[], navigateSingle:boolean) => {
    const items = 'items' in data ? data.items : [data]
    const affected = new Set(items.flatMap(row=>row.document_ids))
    setUploadItems(previous => [...items, ...previous.filter(row=>!row.document_ids.some(id=>affected.has(id)))])
    const unresolved = [...new Set(items.flatMap(row => row.status === 'draft' || row.status === 'attached' || row.status === 'claim_draft' ? [] : row.document_ids))]
    setSelectedIds(unresolved.filter(id => ids.includes(id)))
    setSelectedId(unresolved.find(id => ids.includes(id)) ?? ids[0])
    setBusinessContext('未说明')
    await loadDocuments()
    if (items.some(item=>item.pre_voucher_number)) setQueueView('pre')
    if ('items' in data || !navigateSingle || data.pre_voucher_number) return
    if (data.status === 'draft') {
      const rule = data.matched_rule?.name
      const related = data.related_ids?.length ? '，已并入此前原件 '+data.related_ids.join('、') : ''
      message.success(data.supplemented ? '已补入原待复核草稿' : data.existing ? '已找到原件对应的待复核草稿' :
        `已生成待复核草稿${rule ? ' · ' + rule : ''}${related}`)
      navigate('/vouchers/'+data.voucher_id)
    } else if (data.status === 'claim_draft') {
      message.success('已准备报销草稿，尚未审批或入账')
      navigate('/expense?claim_id='+data.expense_claim_id)
    } else if (data.status === 'prefill') {
      message.info([...data.issues, data.next_step].filter(Boolean).join('。'), 8)
      openPrefill(data.document_ids, data.business_context)
    }
  }

  const focusOutcome = async (item:UploadItem) => {
    // 先读取整组当前状态。404/权限错误时不默认选中不完整的原件范围。
    const loaded:CollectedDocument[]=[]
    for (let offset=0;offset<item.document_ids.length;offset+=5) {
      const responses=await Promise.all(item.document_ids.slice(offset,offset+5)
        .map(id=>http.get<CollectedDocument>('/intake/documents/'+id)))
      loaded.push(...responses.map(response=>response.data))
    }
    const ids=new Set(loaded.map(doc=>doc.id))
    currentIds.current=item.document_ids
    setBatchId(null)
    setDocuments(previous=>[...loaded,...previous.filter(doc=>!ids.has(doc.id))])
    setSelectedId(loaded.find(doc=>!doc.voucher_id && !doc.expense_claim_id)?.id ?? loaded[0]?.id ?? null)
    // 已生成或已归属原件只读显示，不能被默认送入再次制证。
    setSelectedIds(loaded.filter(doc=>!doc.voucher_id && !doc.expense_claim_id
      && ['recognized','needs_review','unassigned'].includes(doc.status)).map(doc=>doc.id))
    setBusinessContext(item.status==='prefill'?item.business_context:'未说明')
    setGroups([]);setMatches([]);setSuggestion(null);setTemplatePreview(null)
    setRevision(version=>version+1)
    window.requestAnimationFrame(()=>document.getElementById('intake-review')?.scrollIntoView({behavior:'smooth'}))
  }

  const processUploads = async (files: File[]) => {
    if (uploadLock.current || !files.length) return
    if (files.length > 100) { message.warning('每次最多处理 100 份原件'); return }
    uploadLock.current = true
    setProcessing(true)
    setFailedFiles([])
    setUploadItems([])
    currentIds.current = []
    setSelectedIds([])
    setQueue(files.map(file=>({name:file.name,phase:'排队中'})))
    const updateRow = (index:number, patch:Partial<QueueRow>) =>
      setQueue(rows=>rows.map((row,i)=>i===index ? {...row,...patch} : row))
    const docs: CollectedDocument[] = []
    const failed:string[] = []
    try {
      let targetBatch = batchId
      // Keep OCR requests bounded, but group only after the whole selection is accounted for.
      for (let start=0; start<files.length;) {
        const chunk = [files[start]]
        let bytes = files[start].size
        while (chunk.length<3 && start+chunk.length<files.length) {
          const next = files[start+chunk.length]
          if (bytes+next.size>12*1024*1024) break
          chunk.push(next)
          bytes += next.size
        }
        chunk.forEach((_,i)=>updateRow(start+i,{phase:'上传识别中'}))
        const fail = (i:number, issue:string) => {
          failed.push(chunk[i].name)
          updateRow(start+i,{phase:'上传失败',issue})
        }
        try {
          if (files.length===1) {
            const doc = await uploadFile(chunk[0])
            docs.push(doc)
            updateRow(start,{phase:'已收集',doc})
          } else {
            const body = new FormData()
            chunk.forEach(file=>body.append('files',file))
            type Bulk = { batch_id:number; results:{index:number;document?:CollectedDocument;error?:string}[] }
            const response = await http.post<Bulk>('/intake/documents/bulk',body,{
              params:targetBatch===null ? undefined : {batch_id:targetBatch},timeout:210000,
            })
            targetBatch = response.data.batch_id
            chunk.forEach((_,i)=>{
              const result = response.data.results.find(r=>r.index===i)
              if (!result?.document) return fail(i,result?.error || '未收到此份原件的识别结果，请重新核对')
              docs.push(result.document)
              updateRow(start+i,{phase:'已收集',doc:result.document})
            })
          }
        } catch (e:any) {
          const detail = e.response?.data?.detail
          const issue = e.code === 'ERR_CANCELED'
            ? '上传请求被中断，服务器可能已保存部分原件；请先刷新并核对已有批次，相同文件重传会去重'
            : e.code === 'ECONNABORTED'
              ? '上传识别等待超时；已保存原件会保留，请在已有批次继续处理，勿重复新建批次'
              : typeof detail === 'string' ? detail : '请检查文件格式、大小及网络后重试'
          chunk.forEach((_,i)=>fail(i,issue))
        }
        start += chunk.length
      }
      const reused = docs.filter(d => d.duplicate && d.batch_id !== targetBatch)
      setBatchId(reused.length ? null : targetBatch)
      if (reused.length) message.info(`复用 ${reused.length} 份此前批次的相同原件，原归属不变；已切到全部文件并继续跨批次核对，不重复保存。`, 8)
      setFailedFiles(failed)
      const ids = [...new Set(docs.map(d => d.id))]
      currentIds.current = ids
      if (!ids.length) { await loadDocuments(); return }
      setSelectedIds(ids)
      setSelectedId(ids[0])
      if (draftTarget) {
        await loadDocuments()
        message.info('已收集原件，请核对所选文件后确认补入原草稿')
        return
      }
      if (failed.length) {
        // 用户选择的证据不完整，避免把存疑的未付款或单票误判成独立业务。
        await loadDocuments()
        return
      }
      await completeGroups(ids, files.length === 1 && !docs[0].duplicate)
    } catch {
      await loadDocuments().catch(()=>undefined)
      message.warning('本次处理未完成，已成功收集的原件会保留，可勾选后重新匹配')
    } finally { uploadLock.current = false; setProcessing(false) }
  }

  const retrySelection = async (ids: number[]) => {
    if (uploadLock.current || !ids.length) return
    if (ids.length > 100) { message.warning('每次最多处理 100 份原件'); return }
    uploadLock.current = true
    setProcessing(true)
    try {
      await completeGroups(ids, false)
    } catch {
      await loadDocuments().catch(()=>undefined)
      message.warning('请核对原件归属及附件是否可读，已保存草稿保留')
    } finally { uploadLock.current = false; setProcessing(false) }
  }

  const confirmDraftSupplement = async () => {
    if (!draftTarget || !selectedIds.length || selectedIds.length > 100) return
    const documentIds = [...selectedIds]
    const {data} = await http.get<{voucher_no:string;status:string;workflow_instance_id?:number}>(`/vouchers/${draftTarget}`)
    if (data.status !== 'draft' || data.workflow_instance_id) {
      message.warning('目标凭证已进入审批或已入账，请返回原凭证核对')
      return
    }
    Modal.confirm({
      title: `补入草稿 ${data.voucher_no}？`,
      content: `确认 ${documentIds.length} 份所选原件均属于该草稿。补件保留原分录，已复核的草稿需重新复核。`,
      okText: '确认补件',
      onOk: async () => {
        await http.post('/intake/groups/attach',{
          document_ids:documentIds,voucher_id:draftTarget,draft_only:true,
        })
        message.success('已补入原待复核草稿')
        navigate(`/vouchers/${draftTarget}`)
      },
    })
  }

  const references = documents.filter(d=>d.voucher_id && !d.expense_claim_id)
    .map(d=>({value:d.id,label:'凭证 #'+d.voucher_id+' · 原件 #'+d.id+' · '+d.original_name}))
  const doneCount = queue.filter(row => row.doc || row.issue).length
  const activeBatch = batches.find((batch) => batch.id === batchId)
  const visibleDocuments = activeBatch
    ? documents.filter((document) => activeBatch.document_ids.includes(document.id))
    : documents
  const selected = visibleDocuments.find((item) => item.id === selectedId) || visibleDocuments[0]

  const createNewBatch = async () => {
    setBatchBusy(true)
    try {
      const { data } = await http.post<IntakeBatch>('/intake/batches', {
        idempotency_key: crypto.randomUUID(),
      })
      await loadDocuments()
      setUploadItems([])
      setFailedFiles([])
      currentIds.current = []
      setQueue([])
      setBatchId(data.id)
      setSelectedId(null)
      setSelectedIds([])
      setGroups([])
      setSuggestion(null)
      setTemplatePreview(null)
      setBusinessContext('未说明')
      message.success('收集批次已创建')
    } finally {
      setBatchBusy(false)
    }
  }

  const closeBatch = async () => {
    if (!activeBatch) return
    setBatchBusy(true)
    try {
      await http.post(`/intake/batches/${activeBatch.id}/finish`, {}, {timeout:120000})
      await loadDocuments()
      if (activeBatch.document_ids.length) {
        for (let offset=0; offset<activeBatch.document_ids.length; offset+=100)
          await completeGroups(activeBatch.document_ids.slice(offset,offset+100), false)
      }
      message.success('批次已结束，已核对本批及跨批次原件；待补证项目可继续处理')
    } catch {
      await loadDocuments().catch(() => undefined)
      message.warning('批次状态已刷新；自动核对未完成时，可使用“重新核对本批”继续处理')
    } finally {
      setBatchBusy(false)
    }
  }

  const retryBatch = async () => {
    if (!activeBatch?.document_ids.length || uploadLock.current) return
    uploadLock.current = true
    setProcessing(true)
    try {
      currentIds.current = activeBatch.document_ids
      if (activeBatch.status === 'finished' && activeBatch.grouping_status !== 'completed')
        await http.post(`/intake/batches/${activeBatch.id}/retry-grouping`, {}, {timeout:120000})
      for (let offset=0; offset<activeBatch.document_ids.length; offset+=100)
        await completeGroups(activeBatch.document_ids.slice(offset,offset+100), false)
      message.success('本批与其他批次的关联已重新核对；证据不足的原件仍需补证')
    } catch {
      await loadDocuments().catch(() => undefined)
      message.warning('本批核对未完成，原件和已有草稿均已保留，请稍后重试')
    } finally {
      uploadLock.current = false
      setProcessing(false)
    }
  }

  const supplementBatch = async () => {
    if (!activeBatch || uploadLock.current) return
    const ids = activeBatch.document_ids
    uploadLock.current = true; setProcessing(true); setFailedFiles([]); setUploadItems([])
    setQueue(ids.map(id => ({ name: `原件 #${id}`, phase: '排队补识别' })))
    const failed: string[] = []
    try {
      for (let index = 0; index < ids.length; index++) {
        const id = ids[index]
        setQueue(rows => rows.map((r, i) => i === index ? { ...r, phase: '补识别中' } : r))
        try {
          const {data: doc} = await http.get<CollectedDocument>(`/intake/documents/${id}`)
          if (doc.voucher_id || doc.expense_claim_id) {
            setQueue(rows => rows.map((r,i) => i === index ? {...r, phase:'已有归属，保持不变', doc} : r)); continue
          }
          const {data} = await http.post<CollectedDocument>(`/intake/documents/${id}/recognize`, {}, {timeout:120000})
          setQueue(rows => rows.map((r,i) => i === index ? {...r, name: data.original_name, phase:'已补识别', doc:data} : r))
        } catch (e:any) {
          const message = e.response?.data?.detail || '识别未完成，原件保留'
          setQueue(rows => rows.map((r,i) => i === index ? {...r, phase:'待核对', issue:message} : r))
          if (e.response?.status !== 422 && e.response?.status !== 409) failed.push(`原件 #${id}`)
        }
      }
      for (let offset=0; offset<ids.length; offset+=100) await completeGroups(ids.slice(offset,offset+100), false)
    } catch {
      message.warning('部分原件尚未核对完成，已有进度保留，可继续处理')
    } finally {
      setFailedFiles(failed); await loadDocuments().catch(()=>undefined)
      uploadLock.current=false; setProcessing(false)
    }
  }

  const previewDocument = async (id: number) => {
    const response = await http.get(`/intake/documents/${id}/preview`, { responseType: 'blob' })
    const url = URL.createObjectURL(response.data)
    window.open(url, '_blank', 'noopener,noreferrer')
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
  }

  const previewGroups = async () => {
    const { data } = await http.post<GroupPreview[]>('/intake/groups/preview', { document_ids: selectedIds })
    setGroups(data)
  }

  const suggestAccount = async (documentId: number, silent = false, version = analysisVersion.current) => {
    setSuggesting(true)
    setSuggestion(null)
    setFeedbackDone(false)
    try {
      const { data } = await http.post<AccountSuggestion | { status: string }>(
        `/intake/documents/${documentId}/account-suggestion`, { business_context: businessContext })
      if (version !== analysisVersion.current) return
      if ('account_id' in data) setSuggestion(data)
      else if (!silent) message.info('当前没有可靠的科目候选，请人工核对或检查管理员模型配置')
    } finally {
      if (version === analysisVersion.current) setSuggesting(false)
    }
  }

  const openFeedback = async () => {
    const { data } = await http.get<Account[]>('/accounts')
    setFeedbackAccounts(data.filter((account) => account.is_active))
    setFeedbackDecision('accepted'); setFeedbackAccount(undefined); setFeedbackNote('')
    setFeedbackOpen(true)
  }

  const saveFeedback = async () => {
    if (!suggestion?.feedback_id || feedbackNote.trim().length < 3) {
      message.error('请填写至少 3 字的审核依据'); return
    }
    if (feedbackDecision === 'corrected' && !feedbackAccount) {
      message.error('请选择修正后的科目'); return
    }
    await http.post(`/intake/account-suggestions/${suggestion.feedback_id}/review`, {
      decision: feedbackDecision,
      final_account_code: feedbackDecision === 'corrected' ? feedbackAccount : undefined,
      note: feedbackNote.trim(),
    })
    setFeedbackOpen(false); setFeedbackDone(true)
    message.success('人工判断已记录；不会自动生成财务规则或凭证')
  }

  const previewTemplate = async (documentId: number, version = analysisVersion.current) => {
    setPreviewingTemplate(true)
    setTemplatePreview(null)
    try {
      const { data } = await http.post<TemplatePreview>('/financial-rules/document-preview', {
        document_id: documentId, business_context: businessContext,
      })
      if (version === analysisVersion.current) setTemplatePreview(data)
    } finally {
      if (version === analysisVersion.current) setPreviewingTemplate(false)
    }
  }

  const attachDocuments = async (group: GroupPreview, targetId: number, isClaim: boolean) => {
    await http.post(isClaim ? '/intake/groups/attach-claim' : '/intake/groups/attach', {
      document_ids: group.document_ids,
      [isClaim ? 'expense_claim_id' : 'voucher_id']: targetId,
    })
    message.success(isClaim ? '已补到指定报销单' : '已补到凭证')
    setGroups([])
    setSelectedIds([])
    await loadDocuments()
  }

  const attachGroup = (group: GroupPreview, candidate: Candidate) => {
    const isClaim = candidate.target_type === 'expense_claim'
    Modal.confirm({
      title: '确认附件归属',
      content: `将所选 ${group.document_ids.length} 份原件补到${isClaim ? '报销单' : '凭证'} ${candidate.target_id}？请先核对原件、报销明细和交易；归属后不能再分配给其他业务对象。`,
      okText: '确认归属', cancelText: '取消',
      onOk: () => attachDocuments(group, candidate.target_id, isClaim),
    })
  }

  const openClaimPicker = async (group: GroupPreview) => {
    setClaimPickerBusy(true)
    try {
      const { data } = await http.get<ExpenseClaimOption[]>('/expense/claims')
      setClaimOptions(data)
      setClaimPickerId(null)
      setClaimPickerGroup(group)
    } finally {
      setClaimPickerBusy(false)
    }
  }

  const attachChosenClaim = async () => {
    if (!claimPickerGroup || !claimPickerId) return
    setClaimPickerBusy(true)
    try {
      await attachDocuments(claimPickerGroup, claimPickerId, true)
      setClaimPickerGroup(null)
      setClaimPickerId(null)
    } finally {
      setClaimPickerBusy(false)
    }
  }

  const previewReversal = async (id: number) => {
    const url = `/intake/documents/${id}/reversal`
    type Entry = { account: string; sub_account: string; debit: string; credit: string }
    const { data } = await http.get<{ origin_id: number; origin_no: string; origin_date: string; date: string; preview_token: string; entries: Entry[] }>(url)
    Modal.confirm({
      title: '核对原凭证与全额冲销分录',
      content: <div>
        <a href={`/vouchers/${data.origin_id}`} target="_blank" rel="noreferrer">{data.origin_date} 原凭证 {data.origin_no}</a>
        <p>草稿日期暂用红票开具日 {data.date}。请核对业务期间，并确认整张凭证均需冲销。银行分录仍需本凭证退款回单。</p>
        {data.entries.map((e, i) => <div key={i}>{e.account} {e.sub_account} · {Number(e.debit) ? '借 '+e.debit : '贷 '+e.credit}</div>)}
      </div>,
      okText: '确认全额冲销并建草稿', cancelText: '取消',
      onOk: async () => {
        const result = await http.post<{voucher_id:number}>(url, {preview_token:data.preview_token, confirmed_full_reversal:true})
        navigate(`/vouchers/${result.data.voucher_id}`)
      },
    })
  }

  const openDraft = (group: Pick<GroupPreview, 'document_ids'>) => navigate(`/vouchers/new?${new URLSearchParams({
    intakeDocumentIds: group.document_ids.join(','), businessContext,
  })}`)

  const autoDraft = async (group: GroupPreview) => {
    setDraftBusy(true)
    try {
      const { data } = await http.post<{ voucher_id: number; warnings: string[] }>('/intake/groups/auto-draft', {
        document_ids: group.document_ids, business_context: businessContext,
      })
      message.success('已生成待复核草稿；请核对原件与分录后再过账')
      navigate(`/vouchers/${data.voucher_id}`)
    } catch (error) {
      if ((error as { response?: { status?: number } }).response?.status === 409) {
        message.info('原件信息不足以自动保存，已打开预填草稿供补充')
        openDraft(group)
      } else throw error
    } finally { setDraftBusy(false) }
  }

  // 选择/上传后自动完成归组与只读建议；手动按钮只保留重新分析入口。
  const [matches, setMatches] = useState<Reconciliation[]>([])
  const [firstReview, setFirstReview] = useState<Reconciliation>()
  const [firstReason, setFirstReason] = useState('')
  const [reviewBusy, setReviewBusy] = useState(false)
  const [queueView, setQueueView] = useState<string | undefined>()
  const [checkingMatches, setCheckingMatches] = useState(false)
  const [matchError, setMatchError] = useState('')
  const [applying, setApplying] = useState(false)
  const applyMatches = (rows:Reconciliation[]) => Modal.confirm({
    title:'确认处理 ' + rows.length + ' 组原件？',
    content:'请核对下列组中跨批次原件、业务用途、签收或流水。系统逐组复核后补报销附件或保存待复核草稿，不自动过账。',
    onOk:async () => {
      setApplying(true)
      const report:string[] = []
      try {
        for (const row of rows) {
          try {
            const {data} = await http.post('/intake/groups/reconcile/apply', {
              document_ids:row.document_ids, claim_id:row.claim_id, token:row.token,
              expected_prepare_advance:!!row.prepare_advance,
            })
            setUploadItems(current => current.filter(item=>!item.document_ids.some(id=>row.document_ids.includes(id))))
            report.push('原件 '+row.document_ids.join('、')+' → '+(data.expense_claim_id
              ? '报销单 #'+data.expense_claim_id : '草稿 #'+data.voucher_id))
          } catch {
            report.push('原件 '+row.document_ids.join('、')+' · 未确认成功，请重新核对')
          }
        }
        Modal.info({title:'逐组处理结果', content:<div style={{maxHeight:320,overflow:'auto'}}>
          {report.map((v,i) => <p key={i}>{v}</p>)}</div>})
        await loadDocuments()
        setRevision(v => v+1)
      } finally { setApplying(false) }
    },
  })
  const claimFor = (item:UploadItem) => matches.find(row => row.action === 'claim' &&
    row.document_ids.length === item.document_ids.length && row.document_ids.every(id=>item.document_ids.includes(id)))
  const analysisIds = selectedIds.length ? selectedIds : visibleDocuments.filter(d => !d.voucher_id && !d.expense_claim_id).slice(0,100).map(d => d.id)
  const selectedKey = processing || draftTarget ? '' : analysisIds.join(',')
  const readyRows = matches.filter(row => row.action)
  const preRows = matches.filter(row => row.pre_voucher)
  const reviewRows = matches.filter(row => !row.action && !row.pre_voucher)
  const decidePre = async (decision:'confirm'|'reject') => {
    if (!firstReview?.pre_voucher || reviewBusy || firstReason.trim().length<3) return
    setReviewBusy(true)
    try {
      await http.post('/intake/pre-vouchers/review',{document_ids:firstReview.document_ids,
        token:firstReview.pre_voucher.token,decision,reason:firstReason.trim()})
      setFirstReview(undefined); setRevision(v=>v+1)
      message.success(decision==='confirm'?'已确认原件关联，结算及分录将另行核对':'已排除本次匹配')
    } catch(e:any) {message.error(e.response?.data?.detail || '初审未完成，请刷新核对')}
    finally {setReviewBusy(false)}
  }
  const openQueueView = queueView ?? (readyRows.length ? 'ready' : preRows.length ? 'pre' : 'review')
  const reviewedIds = selectedIds.length ? selectedIds :
    selected && !selected.voucher_id && !selected.expense_claim_id ? [selected.id] : []
  const confirmReviewed = (ids: number[]) => Modal.confirm({
    title: '确认原件并检查制证条件？',
    content: `将重新核对这 ${ids.length} 份原件和本账套关联材料。证据齐全的业务组生成待复核草稿；其余会列出缺项。审批和入账在凭证页办理。`,
    okText: '确认并检查',
    cancelText: '返回核对',
    onOk: () => retrySelection(ids),
  })
  useEffect(() => {
    setMatches([]); setMatchError('')
    setCheckingMatches(Boolean(selectedKey))
    if (!selectedKey) { setGroups([]); return }
    let cancelled = false
    const timer = window.setTimeout(() => {
      http.post<Reconciliation[]>('/intake/groups/reconcile', { document_ids:selectedKey.split(',').map(Number) })
        .then(({data}) => { if (!cancelled) setMatches(data) })
        .catch(() => { if (!cancelled) setMatchError('跨批次核对未完成，请缩小选择范围后重试') })
        .finally(() => { if (!cancelled) setCheckingMatches(false) })
      http.post<GroupPreview[]>('/intake/groups/preview', { document_ids: selectedKey.split(',').map(Number) })
        .then(({ data }) => { if (!cancelled) setGroups(data) })
        .catch(() => { if (!cancelled) setGroups([]) })
    }, 350)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [selectedKey, revision])

  useEffect(() => {
    const version = ++analysisVersion.current
    if (!advanced || !selected?.id || selected.voucher_id || selected.expense_claim_id) {
      setSuggestion(null); setTemplatePreview(null); setSuggesting(false); setPreviewingTemplate(false)
      return
    }
    void Promise.allSettled([suggestAccount(selected.id, true, version), previewTemplate(selected.id, version)])
  }, [selected?.id, businessContext, revision, advanced])

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Card>
        <Typography.Paragraph type="secondary">上传后系统按业务归组。证据齐全的组自动生成待复核草稿，待处理组会提示下一步。</Typography.Paragraph>
        {advanced && <Alert type="info" showIcon message={expensePolicy?.ready ? `员工垫付报账：默认申请人 ${expensePolicy.applicant_name}；自动准备报销草稿，实际垫付人与审批另核` : '员工垫付的单据：先设置默认报账申请人，再自动准备报销草稿'} description={<Space wrap>
          <Button size="small" onClick={()=>navigate('/settings/personnel')}>设置申请人与垫付政策</Button>
          <Button size="small" onClick={()=>navigate('/settings/finance')}>维护企业付款账户</Button>
          <Button size="small" onClick={()=>navigate('/expense')}>核对报销及代付关系</Button>
          <span>他人代付不改变申请人；身份证明、付款证明、授权与审批分别核验。混合企业付款请按组处理，不启用统一垫付政策。</span>
        </Space>}/>}
        {!!draftTarget && <Alert type="info" showIcon style={{marginBottom:12}}
          message={`给原草稿 #${draftTarget} 补件`}
          description="只勾选或上传属于该草稿的原件，核对凭证字号后确认补件。上传时只收集文件。"
          action={<Button onClick={()=>navigate('/intake')}>返回普通收集</Button>}/>}
        <Space wrap style={{ marginBottom: 16 }}>
          <Select disabled={processing || batchBusy} style={{ minWidth: 260 }} value={batchId ?? 'all'}
            onChange={(value) => { currentIds.current=[]; setQueue([]); setUploadItems([]); setFailedFiles([]); setBatchId(value === 'all' ? null : Number(value)); setSelectedId(null); setSelectedIds([]); setGroups([]); setSuggestion(null); setTemplatePreview(null); setBusinessContext('未说明') }}
            options={[{ value: 'all', label: '全部文件（含旧资料）' }, ...batches.map((batch) => ({
              value: batch.id,
              label: `批次 #${batch.id} · ${batch.status === 'open' ? '收集中' : '已结束'} · ${batch.total} 份`,
            }))]} />
          <Button disabled={processing} onClick={() => void createNewBatch()} loading={batchBusy}>新建收集批次</Button>
          {!draftTarget && activeBatch?.status === 'open' && <Button disabled={processing} onClick={() => void closeBatch()} loading={batchBusy}>结束当前批次</Button>}
          {!draftTarget && activeBatch && <Button disabled={processing || batchBusy || !activeBatch.document_ids.length}
            onClick={() => void supplementBatch()}>补识别并继续制证</Button>}
          {!draftTarget && activeBatch?.status === 'finished' && <Button disabled={processing || !activeBatch.document_ids.length}
            onClick={() => void retryBatch()} loading={batchBusy}>重新核对本批（含跨批次）</Button>}
        </Space>
        {activeBatch && <div style={{ maxWidth: 520, marginBottom: 16 }}>
          <Typography.Text>批次 #{activeBatch.id}：已归属 {activeBatch.assigned} / {activeBatch.total}，待核对 {activeBatch.needs_review}</Typography.Text>
          <Progress percent={activeBatch.total ? Math.round(activeBatch.assigned / activeBatch.total * 100) : 0} size="small" />
          {activeBatch.status === 'finished' && <Typography.Text type={activeBatch.grouping_status === 'failed' ? 'danger' : 'secondary'}>
            {activeBatch.grouping_status === 'completed'
              ? `批次归组已完成：${activeBatch.groups.length} 组，${activeBatch.groups.filter(group => group.document_ids.length > 1).length} 组含多份原件。归组不等于制证，待核对项可继续跨批次匹配。`
              : activeBatch.grouping_status === 'failed' ? activeBatch.grouping_error || '归组失败，请重试'
                : activeBatch.grouping_status === 'running' ? '批次归组处理中' : '批次归组待处理'}
          </Typography.Text>}
        </div>}
        <Space wrap>
          <input ref={picker} type="file" hidden multiple accept=".xlsx,.docx,.pdf,.ofd,.xml,.png,.jpg,.jpeg"
            disabled={processing || batchBusy || activeBatch?.status === 'finished'}
            onChange={event=>{
              const files = Array.from(event.currentTarget.files ?? [])
              event.currentTarget.value = ''
              void processUploads(files)
            }}/>
          <div onDragOver={event=>event.preventDefault()} onDrop={event=>{
            event.preventDefault()
            if (!processing && !batchBusy && activeBatch?.status !== 'finished')
              void processUploads(Array.from(event.dataTransfer.files))
          }}>
            <Button type="primary" icon={<InboxOutlined />} loading={processing} onClick={()=>picker.current?.click()}
              disabled={processing || batchBusy || activeBatch?.status === 'finished'}>{draftTarget?'上传待补原件':'上传附件并生成待复核草稿'}</Button>
            <Typography.Text type="secondary"> 可多选或拖放至此，最多 100 份</Typography.Text>
          </div>
          {draftTarget ? <Button type="primary" disabled={processing || !selectedIds.length || selectedIds.length>100}
            onClick={()=>void confirmDraftSupplement()}>补入选定草稿（{selectedIds.length} 份）</Button> :
            <Button disabled={processing || !selectedIds.length || selectedIds.length>100}
              onClick={()=>{setManualReason('经核对原件属于同一笔业务');setManualOpen(true)}}>手动关联所选原件（{selectedIds.length} 份）</Button>}
          {!!selectedIds.length && <Button disabled={processing} onClick={()=>setSelectedIds([])}>清空勾选</Button>}
          {!draftTarget && !!selectedIds.length && <Button disabled={processing} onClick={() => confirmReviewed(selectedIds)}>
            确认所选原件（{selectedIds.length} 份）
          </Button>}
          <Button size="small" onClick={() => setAdvanced(v=>!v)}>{advanced ? '收起高级工具' : '展开高级工具'}</Button>
          {advanced && <><Button icon={<ReloadOutlined />} loading={loading} onClick={() => void loadDocuments()}>刷新记录</Button>
          <Button disabled={selectedIds.length < 2} onClick={() => openDraft({document_ids:selectedIds})}>合并所选原件预填</Button>
          <Button disabled={!selectedIds.length} onClick={() => void previewGroups()}>重新归组（{selectedIds.length}）</Button></>}
        </Space>
      </Card>
      {!draftTarget && <Card title="制证待办" loading={loading || checkingMatches}
        extra={<Button disabled={processing || applying || checkingMatches} onClick={() => setRevision(v => v + 1)}>重新核对</Button>}>
        <Typography.Paragraph type="secondary">
          {selectedIds.length ? `当前核对已勾选的 ${selectedIds.length} 份原件` : '当前核对文件列表中的未归属原件'}，同时查找本账套其他批次的关联材料。
        </Typography.Paragraph>
        {matchError ? <Alert type="warning" showIcon message={matchError} /> :
          !matches.length ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={processing ? '正在处理原件' : '当前范围暂无制证待办'} /> :
          <>
            {!readyRows.length && <Alert type="info" showIcon message="当前没有可生成的凭证草稿"
              description="查看下方原因。补传所缺材料后，系统会重新匹配对应业务。" />}
            <Tabs activeKey={openQueueView} onChange={setQueueView} items={[
              {key:'ready',label:`可处理（${readyRows.length}）`},
              {key:'pre',label:`预凭证待初审（${preRows.length}）`},
              {key:'review',label:`待补证或核对（${reviewRows.length}）`},
            ]} />
            {openQueueView === 'ready' && readyRows.length > 0 && <Button type="primary" loading={applying}
              disabled={processing} onClick={() => applyMatches(readyRows)}>确认处理全部 {readyRows.length} 组</Button>}
            <List size="small" pagination={{pageSize:6,hideOnSinglePage:true}}
              dataSource={openQueueView === 'ready' ? readyRows : openQueueView === 'pre' ? preRows : reviewRows}
              locale={{emptyText:'当前分类没有业务组'}}
              renderItem={row => <List.Item>
                <Space direction="vertical" style={{width:'100%'}}>
                  <Typography.Text strong>{row.pre_voucher && row.pre_voucher.number+' · '}原件 {row.document_ids.map(id => '#' + id).join('、')}</Typography.Text>
                  {row.issues.map((issue, index) => <Typography.Text key={index}>{issue}</Typography.Text>)}
                  {row.proposal && <Typography.Text>{row.proposal.voucher_date} · {row.proposal.note}</Typography.Text>}
                  {row.reimbursement_checklist && <details>
                    <summary>{row.reimbursement_checklist.category} · 报销资料清单</summary>
                    {row.reimbursement_checklist.items.map(item => <div key={item.kind}>
                      {item.present ? '已收集' : item.suggested ? '建议核对' : '待补或核对'} · {item.label}
                    </div>)}
                  </details>}
                  {(row.evidence.length > 0 || row.proposal?.matched_rule) && <details>
                    <summary>查看匹配依据</summary>
                    {row.evidence.length > 0 && <div>{row.evidence.join('；')}</div>}
                    {row.proposal?.matched_rule && <div>{row.proposal.matched_rule.name}</div>}
                  </details>}
                  <Space wrap>
                    {row.pre_voucher && <Button type="primary" onClick={()=>{setFirstReview(row);setFirstReason('')}}>初审预凭证</Button>}
                    <Button disabled={processing || applying} onClick={() => void focusOutcome({
                      status:'review',document_ids:row.document_ids,
                    }).catch(() => message.warning('部分原件无法读取，请刷新后重试'))}>核对本组原件</Button>
                    {row.action && <Button type="primary" disabled={processing || applying} onClick={() => applyMatches([row])}>
                      {row.action === 'claim' ? '确认补到报销单' : row.action === 'supplement' ? '确认补入原草稿' : row.prepare_advance ? '确认生成报销草稿' : '确认生成待复核草稿'}
                    </Button>}
                    {!row.pre_voucher && ((!row.action && row.evidence.length > 0) || row.open_prefill) &&
                      <Button disabled={processing || applying} onClick={() => openPrefill(row.document_ids, row.context)}>打开凭证预填</Button>}
                  </Space>
                </Space>
              </List.Item>} />
          </>}
      </Card>}
      {firstReview?.pre_voucher && <Modal open title={'预凭证初审 · '+firstReview.pre_voucher.number}
        onCancel={()=>!reviewBusy && setFirstReview(undefined)} footer={<Space>
          <Button disabled={reviewBusy} onClick={()=>setFirstReview(undefined)}>返回</Button>
          <Button disabled={firstReason.trim().length<3} loading={reviewBusy} onClick={()=>void decidePre('reject')}>排除此匹配</Button>
          <Button type="primary" disabled={firstReason.trim().length<3} loading={reviewBusy} onClick={()=>void decidePre('confirm')}>确认原件关联</Button>
        </Space>}>
        <Space direction="vertical" style={{width:'100%'}}>
          <Alert type="info" message="初审确认原件是否属于同一笔业务，付款归属与会计分录另行复核。" />
          <strong>初步业务场景 · {firstReview.context}</strong>
          {firstReview.evidence.map(x=><div key={x}>{x}</div>)}
          {firstReview.document_ids.map((id,i)=><Card size="small" key={id} title={'原件 #'+id}
            extra={<Button size="small" onClick={()=>void previewDocument(id)}>预览原件</Button>}>
            {Object.entries(firstReview.pre_voucher!.facts[i] || {}).map(([key,val])=><div key={key}>{fieldLabels[key] || key}：{val}</div>)}
          </Card>)}
          {firstReview.pre_voucher.sources.map(([id,line])=><Button key={id+'-'+line} onClick={()=>void previewDocument(id)}>核对汇总表 #{id} 第 {line} 行</Button>)}
          {firstReview.pre_voucher.alternatives.map(ids=><div key={ids.join(',')}>竞争候选原件 {ids.map(i=>'#'+i).join('、')}</div>)}
          {firstReview.issues.map(x=><div key={x}>{x}</div>)}
          <Input.TextArea value={firstReason} maxLength={300} placeholder="记录本次初审依据（至少三个字）" onChange={e=>setFirstReason(e.target.value)}/>
        </Space>
      </Modal>}
      {advanced && <>
      <TransactionPerspective ids={selected ? [selected.id] : []}
        revision={revision} names={Object.fromEntries(documents.map(doc => [doc.id, doc.original_name]))} />
      <RelationSuggestions ids={processing ? [] : analysisIds} revision={revision} disabled={processing} choose={async (ids,reason)=>{
        currentIds.current=ids; setBatchId(null); setSelectedIds(ids); setSelectedId(ids[0]);
        setManualReason(reason); await loadDocuments(); setManualOpen(true)
      }}/>
      <SettlementGuide />
      </>}
      {manualOpen && <ManualGroupReview key={selectedIds.join(',')} ids={selectedIds} references={references} initialReason={manualReason}
        names={selectedIds.map(id=>documents.find(d=>d.id===id)?.original_name || '原件 #'+id)}
        close={()=>setManualOpen(false)}
        complete={async (data:UploadResult)=>{
          setManualOpen(false)
          setProcessing(true)
          uploadLock.current=true
          try { await displayResult(data, selectedIds, false) }
          catch { message.warning('关联结果已返回，刷新原件失败，请刷新后核对。') }
          finally { setProcessing(false); uploadLock.current=false }
        }}/>}
      {!!queue.length && <Card size="small" title={`本次处理 · 已处理 ${doneCount} / ${queue.length} 份`}>
        <Progress percent={Math.floor(doneCount/queue.length*100)} status={failedFiles.length?'exception':processing?'active':'normal'} />
        <div role="status">{processing && doneCount<queue.length ? '分批识别中，每次请求返回后更新该批结果…' :
          processing && doneCount===queue.length && !failedFiles.length ? '正在核对原件、归组和生成草稿…' :
          `已收集 ${queue.filter(row=>row.doc).length} 份，去重后 ${new Set(queue.flatMap(row=>row.doc?[row.doc.id]:[])).size} 份原件`}</div>
        <div style={{maxHeight:260,overflowY:'auto'}}>
          {queue.map((row,index)=>{
            const doc = row.doc
            const group = doc && uploadItems.find(item=>item.document_ids.includes(doc.id))
            return <div key={index} style={{paddingBlock:4,overflowWrap:'anywhere'}}>
              <Tag color={row.issue?'red':doc?'green':'blue'}>{row.phase}</Tag>{index+1}. {row.name}
              {doc && <> · #{doc.id} {typeLabels[doc.document_type] || '类型待确认'}
                {doc.duplicate && <Tag color="orange">复用相同原件</Tag>}
                {group && <Tag>{group.status==='draft'?'草稿 #'+group.voucher_id:group.status==='attached'?'已补件':group.status==='related'?'已关联待补证':'需核对'}</Tag>}
                {visibleDocuments.some(d=>d.id===doc.id) && <Button type="link" size="small" disabled={processing}
                  onClick={()=>{ setSelectedId(doc.id); document.getElementById('intake-review')?.scrollIntoView() }}>查看识别</Button>}
              </>}
              {row.issue && <Typography.Text type="danger"> · {row.issue}</Typography.Text>}
            </div>
          })}
        </div>
      </Card>}
      {!!failedFiles.length && <Alert type="warning" showIcon message="上传不完整，本次暂未自动制证"
        description={`未收集：${failedFiles.join('、')}。请重新选择整组文件上传，系统会复用已收集的原件。`} />}
      <UploadOutcomeReview items={uploadItems} names={Object.fromEntries(documents.map(doc=>[doc.id,doc.original_name]))}
        disabled={processing || applying} onFocus={focusOutcome} onPrefill={openPrefill} onPrior={id=>navigate('/vouchers/'+id)}
        canClaim={item=>!!claimFor(item)} onClaim={item=>{const claim=claimFor(item);if(claim) applyMatches([claim])}}/>
      <Row id="intake-review" gutter={[16, 16]}>
        <Col xs={24} lg={10}><Card title={`已收集文件（${visibleDocuments.length}）`} loading={loading}>
          <List dataSource={visibleDocuments} pagination={{pageSize:10,hideOnSinglePage:true,showSizeChanger:false}} locale={{ emptyText: <Empty description="当前范围暂无文件" /> }}
            renderItem={(item) => (
              <List.Item style={{ background: selected?.id === item.id ? '#f0f5ff' : undefined, padding: 12 }}>
                {!item.voucher_id && !item.expense_claim_id && <Checkbox disabled={processing} aria-label={'选择原件 '+item.original_name} checked={selectedIds.includes(item.id)} onClick={(event) => event.stopPropagation()}
                  onChange={(event) => setSelectedIds((ids) => event.target.checked ? [...ids, item.id] : ids.filter((id) => id !== item.id))} />}
                <List.Item.Meta title={<Button type="link" style={{padding:0,height:'auto',whiteSpace:'normal',textAlign:'left'}}
                  onClick={event => {
                    event.stopPropagation()
                    setSelectedId(item.id)
                    setSuggestion(null)
                    setTemplatePreview(null)
                    setBusinessContext('未说明')
                  }}>{item.original_name}</Button>} description={
                  <Space size={8}>
                    <Tag color={item.duplicate ? 'orange' : item.voucher_id || item.expense_claim_id ? 'green' : 'blue'}>
                      {item.duplicate ? '重复文件' : item.voucher_id ? '已关联凭证'
                        : item.expense_claim_id ? '已关联报销单' : item.status === 'needs_review' && Object.keys(item.extracted_fields || {}).length && !item.warnings.length ? '已识别，待业务核验' : statusLabel[item.status] || item.status}
                    </Tag>
                    {!!item.voucher_id && <Button type="link" size="small" onClick={e=>{e.stopPropagation();navigate('/vouchers/'+item.voucher_id)}}>查看凭证</Button>}
                    <span>{typeLabels[item.document_type] || '类型待确认'}</span>
                  </Space>
                } />
              </List.Item>
            )} />
        </Card></Col>
        <Col xs={24} lg={14}><Card title="核对附件识别结果">
          {selected ? <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <Typography.Text strong>{selected.original_name}</Typography.Text>
            {!draftTarget && reviewedIds.length > 0 && !selected.voucher_id && !selected.expense_claim_id &&
              <Space wrap>
                <Button type="primary" disabled={processing || applying || rescanning}
                  onClick={() => confirmReviewed(reviewedIds)}>确认原件并检查制证（{reviewedIds.length} 份）</Button>
                <Typography.Text type="secondary">请先对照原件核对金额、主体和结算材料。</Typography.Text>
              </Space>}
            {selected.pre_voucher_history?.map(item=><div key={item.number}>
              {item.number} · {{pending:'生成时待初审',confirm:'初审已确认关联',reject:'初审已排除'}[item.status]} ·
              原件 {item.document_ids.map(id=>'#'+id).join('、')} {item.reason}
            </div>)}
            {selected.is_red && selected.document_type === 'invoice' && !selected.voucher_id && !selected.expense_claim_id &&
              <Alert type="warning" message="检测到红票，请核对关联蓝票。部分冲销或证据不足须人工处理。"
                action={<Button onClick={() => void previewReversal(selected.id)}>核对原凭证并预览红冲</Button>} />}
            <Button onClick={() => void previewDocument(selected.id)}>预览原件</Button>
            {!selected.voucher_id && !selected.expense_claim_id && !selected.is_red &&
              (selected.document_type === 'payment' || selected.document_type === 'invoice') &&
              <SettlementOperationsReview key={selected.id + '-' + revision} id={selected.id} invoice={selected.document_type === 'invoice'}
                selectedIds={selectedIds} disabled={processing} />}
            {selected.document_type === 'expense_split' &&
              <ExpenseSplitReview key={selected.id + '-' + revision} id={selected.id} assigned={!!selected.voucher_id}
                preview={previewDocument} onComplete={async ids => {
                  await loadDocuments()
                  setRevision(v => v + 1)
                  if (ids.length) await completeGroups(ids, true)
                }} />}
            {selected.document_type === 'claim_authorization' &&
              <AuthorizationReview key={selected.id + '-' + revision} id={selected.id} assigned={!!selected.voucher_id}
                onComplete={async (match) => {
                  await loadDocuments()
                  setRevision(v => v + 1)
                  if (match) await completeGroups([selected.id], true)
                }} />}
            {!selected.voucher_id && !selected.expense_claim_id &&
              <Button loading={rescanning} onClick={async () => {
                setRescanning(true)
                try {
                  await http.post(`/intake/documents/${selected.id}/recognize`, {}, {timeout:120000})
                  await loadDocuments()
                  setRevision(v => v+1)
                  message.success('已重新识别，差异保留供核对')
                } finally { setRescanning(false) }
              }}>重新识别原件</Button>}
            {advanced && <><Space wrap><Typography.Text>已核对业务场景：</Typography.Text>
              <Select style={{ minWidth: 180 }} value={businessContext}
                options={contextOptions.map((value) => ({ value, label: value }))}
                onChange={(value) => { setBusinessContext(value); setSuggestion(null); setTemplatePreview(null) }} />
              <Button loading={suggesting || previewingTemplate} onClick={() => {
                const version = ++analysisVersion.current
                void Promise.allSettled([suggestAccount(selected.id, false, version), previewTemplate(selected.id, version)])
              }}>重新分析</Button>
            </Space>
            {templatePreview && <Alert type={templatePreview.matched ? 'info' : 'warning'} showIcon
              message={templatePreview.matched ? `${templatePreview.source === 'system' ? '系统规则包' : '本账套规则'}：${templatePreview.name} v${templatePreview.version} · 分录结构` : '当前没有唯一适配规则'}
              description={<Space direction="vertical" size={0}>
                {templatePreview.rationale && <span>批准依据：{templatePreview.rationale}</span>}
                {templatePreview.lines?.map((line, index) => <span key={`${line.account_code}-${index}`}>
                  {line.side === 'debit' ? '借' : '贷'}：{line.account_code} {line.account_name}{line.sub_account_name ? ` / ${line.sub_account_name}` : ''} · 金额依据 {({gross:"价税合计",net:"不含税金额",tax:"税额",manual:"按业务及税务口径核对"} as Record<string,string>)[line.amount_basis] || line.amount_basis}
                </span>)}
                {templatePreview.warnings.map((warning) => <span key={warning}>{warning}</span>)}
                <Button size="small" onClick={() => navigate(`/financial-rules?${new URLSearchParams({
                  ...(templatePreview.preset_code ? { preset: templatePreview.preset_code } : {}),
                  ...(templatePreview.signal ? { signal: templatePreview.signal } : {}),
                  ...(templatePreview.role ? { role: templatePreview.role } : {}),
                  ...(templatePreview.event ? { event: templatePreview.event } : {}),
                }).toString()}`)}>结果不符？调整或新建对应规则</Button>
              </Space>} />}
            {suggestion && <Alert type="info" showIcon message={`候选科目：${suggestion.account_code} ${suggestion.account_name}`}
              description={<Space direction="vertical" size={0}>
                <span>{suggestion.source === 'approved_rule' ? '本账套已批准模板' : suggestion.source === 'system_pack' ? '适配系统规则包' : suggestion.source === 'rule' ? '内置规则' : suggestion.source === 'model' ? '模型建议' : '科目候选'}：{suggestion.reason}</span>
                {suggestion.business_event && <span>业务事件：{eventLabels[suggestion.business_event] || suggestion.business_event}</span>}
                {suggestion.party_role && <span>本账套角色：{roleLabels[suggestion.party_role] || suggestion.party_role}</span>}
                {suggestion.confidence != null && <span>模型自报置信度：{Math.round(suggestion.confidence * 100)}%（未经本账套样本校准）</span>}
                {suggestion.warnings?.map((warning) => <span key={warning}>待核对：{warning}</span>)}
                <span>请结合原件、结算事实和账套政策核对后制证。</span>
                {suggestion.source === 'model' && suggestion.feedback_id &&
                  (feedbackDone || suggestion.feedback_status !== 'pending' ? <Tag color="green">该模型建议已记录人工判断</Tag> :
                    <Button size="small" onClick={() => void openFeedback()}>记录模型建议的人工判断</Button>)}
              </Space>} />}
            </>}
            {selected.warnings?.length > 0 && <Alert type="warning" showIcon message="需要核对" description={selected.warnings.join('；')} />}
            <List size="small" bordered dataSource={Object.entries(selected.extracted_fields || {})}
              locale={{ emptyText: '暂无可确认的识别字段，请核对原件' }}
              renderItem={([name, value]) => <List.Item><strong style={{ minWidth: 145 }}>{recognitionLabel(name, value, selected.document_type)}</strong>{fieldText(value,
                ['total_amount', 'transaction_amount', 'original_amount', 'currency', 'original_currency'].includes(name))}</List.Item>} />
            {selected.voucher_id && <Button href={`/vouchers/${selected.voucher_id}`}>查看关联凭证</Button>}
            {selected.expense_claim_id && <Button onClick={() => navigate('/expense')}>前往费用报销（#{selected.expense_claim_id}）</Button>}
          </Space> : <Empty description="选择左侧文件查看识别结果" />}
        </Card></Col>
      </Row>
      {(advanced || !!matchError) && groups.map((group) => <Card key={group.document_ids.join('-')} title={`建议组 · 文件 ${group.document_ids.join('、')}`}>
        <Space direction="vertical">
          <Typography.Text>{group.reasons.join('；') || '暂无自动归组证据，请人工逐份核对'}</Typography.Text>
          {group.warnings.map((warning) => <Alert key={warning} type="warning" message={warning} />)}
          {group.candidates.map((candidate) => <Space key={`${candidate.target_type}-${candidate.target_id}`}>
            <Tag color={candidate.recommended ? 'green' : 'default'}>{candidate.recommended ? '优先核对' : '候选'}</Tag>
            <span>{candidate.target_type === 'voucher' ? '凭证' : '报销单'} {candidate.target_id} · {candidate.reasons.join('、')}</span>
            {(candidate.target_type === 'voucher' || candidate.target_type === 'expense_claim') &&
              <Button onClick={() => attachGroup(group, candidate)}>
                {candidate.target_type === 'expense_claim' ? '补到报销单' : '补到凭证'}
              </Button>}
          </Space>)}
          <Button loading={claimPickerBusy} onClick={() => void openClaimPicker(group)}>
            指定其他报销单归属
          </Button>
          <Button type="primary" loading={draftBusy} onClick={() => void autoDraft(group)}>
            一键生成待复核草稿
          </Button>
          <Button onClick={() => openDraft(group)}>先检查预填内容</Button>
        </Space>
      </Card>)}
      <Modal title="指定报销单归属" open={claimPickerGroup !== null}
        onCancel={() => { setClaimPickerGroup(null); setClaimPickerId(null) }}
        onOk={() => void attachChosenClaim()} okText="确认归属" confirmLoading={claimPickerBusy}
        okButtonProps={{ disabled: claimPickerId === null }}>
        <Typography.Paragraph>请核对原件与报销明细。归属后原件不能再分配给其他凭证或报销单。</Typography.Paragraph>
        <Select showSearch style={{ width: '100%' }} placeholder="选择当前账套报销单"
          value={claimPickerId} onChange={setClaimPickerId}
          optionFilterProp="label" options={claimOptions.map((claim) => ({
            value: claim.id,
            label: `${claim.claim_no} · ${claim.reason || '无事由'} · ${claim.total_amount} 元 · ${claimStatusLabel[claim.status] || claim.status}`,
          }))} />
      </Modal>
      <Modal title="审核模型科目建议" open={feedbackOpen} onCancel={() => setFeedbackOpen(false)}
        onOk={() => void saveFeedback()} okText="保存人工判断">
        <Space direction="vertical" style={{ width: '100%' }}>
          <Alert type="warning" showIcon message="此判断只形成账套内反馈记录；生成财务规则仍须管理员核定完整借贷、税务和结算口径。" />
          <Select value={feedbackDecision} onChange={setFeedbackDecision} options={[
            { value: 'accepted', label: '采纳建议科目' },
            { value: 'corrected', label: '改为其他科目' },
            { value: 'rejected', label: '证据不足，拒绝建议' },
          ]} />
          {feedbackDecision === 'corrected' && <Select showSearch optionFilterProp="label"
            placeholder="选择本账套启用科目" style={{ width: '100%' }} value={feedbackAccount}
            onChange={setFeedbackAccount} options={feedbackAccounts.map((a) => ({
              value: a.code, label: `${a.code} ${a.name}`,
            }))} />}
          <Input.TextArea rows={3} maxLength={300} value={feedbackNote} onChange={(e) => setFeedbackNote(e.target.value)}
            placeholder="说明核对过的原件、业务用途或拒绝原因（请勿粘贴税号、姓名和票据原文）" />
        </Space>
      </Modal>
    </Space>
  )
}
