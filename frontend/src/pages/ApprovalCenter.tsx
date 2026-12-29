import { useEffect, useState, useCallback } from 'react'
import {
  Card, Table, Tag, Button, Space, Modal, Form, Input, Select, Alert, Timeline,
  Divider, message, Popconfirm, Checkbox,
} from 'antd'
import {useSearchParams} from 'react-router-dom'
import {TransactionFeed} from './TenantTransactions'
import {TransactionReviewQueue} from '../components/TransactionReviewWorkflow'
import { PlusOutlined } from '@ant-design/icons'
import {
  http, WorkflowDef, WorkflowInstance, Employee, AuthUser, ExpenseClaim, ExpenseApplication,
  WF_STATUS_LABEL, STEP_STATE_LABEL, STEP_STATE_COLOR, ATTACH_KIND_LABEL, APPLY_TYPE_LABEL, BIZ_TYPE_LABEL,
  hasPerm, fileUrl,
} from '../api'

const STATUS_COLOR: Record<string, string> = {
  pending: 'processing', approved: 'success', rejected: 'error', cancelled: 'default',
}

type BizDoc =
  | { kind: 'expense'; data: ExpenseClaim }
  | { kind: 'expense_apply'; data: ExpenseApplication }
  | null


type RevisionSide = {
  voucher_date: string
  note: string
  required_attachment_kinds: string[]
  bank_receipt_waived?: boolean
  entries: { account_id: number; sub_account: string; summary: string; debit: string; credit: string }[]
}
type RevisionEvidence = {
  before: RevisionSide
  after: RevisionSide
  reason: string
  fingerprint: string
  account_labels: Record<string, string>
  party_labels: string[]
  accounting: boolean
  accounting_voucher_numbers?: string[]
  previous_attachment_ids?: number[]
  visible_attachment_ids?: number[]
  attachment_labels?: Record<string, string>
  staged_files?: { id: string; filename: string }[]
}

function VoucherRevisionEvidence({ value, voucherId, pending }: { value: RevisionEvidence; voucherId: number | null; pending: boolean }) {
  return <Space direction="vertical" size={8} style={{ width: '100%' }}>
    <Alert type={value.accounting ? 'warning' : 'info'} message="凭证更正对照"
      description={value.accounting ? '审批通过后按所确认的归期留下冲销及更正记账记录。' : '审批通过后更新原凭证显示版本，保持原记账记录。'} />
    <div>更正原因：{value.reason}</div>
    {([['原申请前', value.before], ['拟更正后', value.after]] as const).map(([label, side], offset) =>
      <Card size="small" key={label} title={label}>
        <div>{side.voucher_date} · {value.party_labels[offset]}</div>
        <div>摘要：{side.note || '无'}</div>
        <div>附件要求：{side.required_attachment_kinds.map(kind => ATTACH_KIND_LABEL[kind] || kind).join('、') || '无'}</div>
        {(value.before.bank_receipt_waived || value.after.bank_receipt_waived) &&
          <div>银行回单：{side.bank_receipt_waived ? '人工取消要求' : '按系统默认及手工设置'}</div>}
        <Space wrap>{(offset === 0 ? value.previous_attachment_ids : value.visible_attachment_ids)?.map(id =>
          <a key={id} href={fileUrl(id, 'download')}>{value.attachment_labels?.[String(id)] || '账务附件'}</a>)}
          {offset === 1 && pending && value.staged_files?.map(file =>
            <Button key={file.id} type="link" onClick={async () => {
              const { data } = await http.get(`/vouchers/${voucherId}/revision-attachments/${file.id}`, { responseType: 'blob' })
              const url = URL.createObjectURL(data)
              const link = document.createElement('a')
              link.href = url
              link.download = file.filename
              link.click()
              setTimeout(() => URL.revokeObjectURL(url), 1000)
            }}>{file.filename}（补充）</Button>)}
        </Space>
        <Table size="small" pagination={false} rowKey={(_, i) => String(i)} dataSource={side.entries}
          columns={[
            { title: '科目', render: (_, entry) => value.account_labels[String(entry.account_id)] || entry.account_id },
            { title: '明细科目', dataIndex: 'sub_account' },
            { title: '摘要', dataIndex: 'summary' },
            { title: '借方', dataIndex: 'debit' },
            { title: '贷方', dataIndex: 'credit' },
          ]} />
      </Card>)}
    {value.accounting_voucher_numbers?.length ? <div>账务记录：{value.accounting_voucher_numbers.join('、')}</div> : null}
  </Space>
}

export default function ApprovalCenter() {
  const [reviewQuery,setReviewQuery]=useSearchParams()
  const reviewId=Number(reviewQuery.get('review_voucher_id'))
  const [reviewRefresh,setReviewRefresh]=useState(0)
  const openReview=(id:number)=>setReviewQuery(q=>{const next=new URLSearchParams(q);next.set('review_voucher_id',String(id));return next})
  const [me, setMe] = useState<AuthUser | null>(null)
  const [actorId, setActorId] = useState<number | undefined>()
  const [defs, setDefs] = useState<WorkflowDef[]>([])
  const [employees, setEmployees] = useState<Employee[]>([])
  const [todos, setTodos] = useState<WorkflowInstance[]>([])
  const [all, setAll] = useState<WorkflowInstance[]>([])
  const [detail, setDetail] = useState<WorkflowInstance | null>(null)
  const [bizDoc, setBizDoc] = useState<BizDoc>(null)
  const [submitOpen, setSubmitOpen] = useState(false)
  const [submitForm] = Form.useForm()
  const [reassignTo, setReassignTo] = useState<number | undefined>()

  // 能否管理审批(改派/撤销/删除):超管或拥有审批中心的管理/删除权限
  const canManage = Boolean(me?.is_super_admin
    || hasPerm(me, 'approval', 'edit') || hasPerm(me, 'approval', 'delete'))

  // 当前审批人身份默认取登录账号绑定的员工
  useEffect(() => {
    http.get<AuthUser>('/auth/me').then((r) => {
      setMe(r.data)
      if (r.data.employee_id) setActorId(r.data.employee_id)
    })
    http.get<WorkflowDef[]>('/workflow/definitions').then((r) => setDefs(r.data))
    http.get<Employee[]>('/personnel/employees').then((r) => setEmployees(r.data))
  }, [])

  const auditInstanceId = Number(reviewQuery.get('instance_id'))
  useEffect(() => {
    if (Number.isSafeInteger(auditInstanceId) && auditInstanceId > 0) {
      http.get<WorkflowInstance>(`/workflow/instances/${auditInstanceId}`).then(({ data }) => setDetail(data))
    }
  }, [auditInstanceId])

  const loadTodos = useCallback(() => {
    if (!actorId) { setTodos([]); return }
    http.get<WorkflowInstance[]>('/workflow/my-tasks', { params: { employee_id: actorId } })
      .then((r) => setTodos(r.data))
  }, [actorId])
  const loadAll = useCallback(() => {
    http.get<WorkflowInstance[]>('/workflow/instances').then((r) => setAll(r.data))
  }, [])
  useEffect(() => { loadTodos() }, [loadTodos])
  useEffect(() => { loadAll() }, [loadAll])

  // 打开详情时,拉取对应业务单据的完整内容
  const openDetail = (inst: WorkflowInstance) => {
    setDetail(inst); setBizDoc(null)
    if (inst.biz_type === 'expense' && inst.biz_id) {
      http.get<ExpenseClaim>(`/expense/claims/${inst.biz_id}`)
        .then((r) => setBizDoc({ kind: 'expense', data: r.data })).catch(() => {})
    } else if (inst.biz_type === 'expense_apply' && inst.biz_id) {
      http.get<ExpenseApplication>(`/expense-apply/${inst.biz_id}`)
        .then((r) => setBizDoc({ kind: 'expense_apply', data: r.data })).catch(() => {})
    }
  }

  const empOpts = employees.map((e) => ({ value: e.id, label: e.name }))
  const pendingTask = (inst: WorkflowInstance) =>
    inst.tasks.find((t) => t.result === 'pending' && t.approver_employee_id === actorId)
  const anyPendingTask = (inst: WorkflowInstance) =>
    inst.tasks.find((t) => t.result === 'pending')

  const refreshAll = (inst?: WorkflowInstance) => {
    loadTodos(); loadAll()
    if (inst) http.get<WorkflowInstance>(`/workflow/instances/${inst.id}`).then((r) => setDetail(r.data))
  }
  // 改派处理人:传 employeeId 指定,否则按流程配置自动重新匹配
  const reassign = async (inst: WorkflowInstance, employeeId?: number) => {
    const task = anyPendingTask(inst)
    if (!task) { message.warning('无进行中的待办可改派'); return }
    try {
      await http.post(`/workflow/tasks/${task.id}/reassign`, { employee_id: employeeId ?? null })
      message.success(employeeId ? '已改派处理人' : '已按流程重新匹配'); setReassignTo(undefined); refreshAll(inst)
    } catch { /* 全局拦截已提示 */ }
  }
  const cancelInst = async (inst: WorkflowInstance) => {
    await http.post(`/workflow/instances/${inst.id}/cancel`)
    message.success(inst.biz_type === 'voucher_counterparty' ? '已撤销更正申请，原凭证保持原值' : '已撤销,关联单据已退回草稿'); setDetail(null); loadTodos(); loadAll()
  }
  const delInst = async (inst: WorkflowInstance) => {
    await http.delete(`/workflow/instances/${inst.id}`)
    message.success('已删除审批实例'); setDetail(null); loadTodos(); loadAll()
  }

  const act = (inst: WorkflowInstance, approve: boolean) => {
    if(inst.biz_type==='transaction_review'&&inst.biz_id){setDetail(null);openReview(inst.biz_id);return}
    if(['voucher','voucher_counterparty','voucher_revision'].includes(inst.biz_type)&&pendingTask(inst)?.approver_employee_id!==me?.employee_id){message.warning('凭证入账审批须由当前登录账号实际绑定的指定人员处理，不能通过选择页面姓名代签');return}
    const task = pendingTask(inst)
    if (!task) { message.warning('该单当前步骤不由你审批'); return }
    const revision = inst.biz_type === 'voucher_revision' ? inst.counterparty_change as unknown as RevisionEvidence : null
    const correction = Boolean(inst.correction_origin_id || revision)
    const fingerprint = revision?.fingerprint || inst.correction_fingerprint
    let comment = '',confirmedCorrection=false,confirmedPaidOrder=false
    Modal.confirm({
      title: approve ? '审批通过' : '审批驳回',
      content: <Space direction="vertical" style={{width:'100%'}}>
        {revision && <><VoucherRevisionEvidence value={revision} voucherId={inst.biz_id} pending={inst.status === 'pending'}/>{approve && <Checkbox onChange={e=>confirmedCorrection=e.target.checked}>已核对更正前后、原始资料及归期，并确认更正结果</Checkbox>}</>}
        {inst.counterparty_change && !revision && <Alert type="info" message="原凭证往来单位更正"
          description={<><div>{String(inst.counterparty_change.old_name)} → {String(inst.counterparty_change.new_name)}</div>
          <div>{String(inst.counterparty_change.reason)}</div><a href={'/vouchers/' + inst.biz_id}>查看原凭证</a></>} />}
        {inst.paid_order_review && <>
          <Alert showIcon type="warning" message="电商订单结算复核" description={inst.paid_order_review}/>
          {approve && <Checkbox onChange={e=>{confirmedPaidOrder=e.target.checked}}>已核对付款人、账套用途和结算归属</Checkbox>}
        </>}
        {inst.correction_origin_id && <><Alert type="warning" message="关联更正审核" description={inst.correction_review_issue||'请核原单、原始附件、本次差额和所属期间；原审批不自动同意本次调整。'}/>
          <a href={`/vouchers/${inst.biz_id}`} target="_blank" rel="noreferrer">查看本次调整分录及附件</a>
          <a href={`/vouchers/${inst.correction_origin_id}`} target="_blank" rel="noreferrer">查看已入账原单及依据</a>
          {approve&&<Checkbox onChange={e=>confirmedCorrection=e.target.checked}>已核原单、差额及归期，明确同意本次更正入账</Checkbox>}</>}
        <Input.TextArea placeholder={correction?'更正审核依据（至少8字）':approve&&inst.paid_order_review?'填写付款归属核对依据':'审批意见(可选)'} onChange={(e) => { comment = e.target.value }} />
      </Space>,
      okText: approve ? '通过' : '驳回', okButtonProps: { danger: !approve },
      onOk: async () => {
        if(approve&&correction&&(!confirmedCorrection||comment.trim().length<8||!fingerprint)){
          message.warning(inst.correction_review_issue||'请核对原单及本次调整，明确勾选并填写至少8字审核依据');throw new Error('更正审核未确认')
        }
        if (approve && inst.paid_order_review && (!confirmedPaidOrder || !comment.trim())) {
          message.warning('请核对付款人、用途和结算归属，并填写依据')
          throw new Error('电商订单归属未确认')
        }
        await http.post(`/workflow/tasks/${task.id}/${approve ? 'approve' : 'reject'}`, { comment,confirmed_paid_order:confirmedPaidOrder,confirmed_correction:confirmedCorrection,correction_fingerprint:fingerprint||'' })
        message.success('已处理'); loadTodos(); loadAll(); setDetail(null)
      },
    })
  }

  const doSubmit = async () => {
    const v = await submitForm.validateFields()
    await http.post('/workflow/instances', v)
    message.success('已发起审批'); setSubmitOpen(false); loadAll()
  }

  const cols = (withAction: boolean) => [
    { title: '标题', dataIndex: 'title', render: (v: string, r: WorkflowInstance) => <a onClick={() => openDetail(r)}>{v || `#${r.id}`}</a> },
    { title: '类型', dataIndex: 'biz_type', width: 90, render: (v: string) => <Tag>{BIZ_TYPE_LABEL[v] || v}</Tag> },
    { title: '申请人', dataIndex: 'applicant_name', width: 90, render: (v: string) => v || '-' },
    { title: '当前步', dataIndex: 'current_step_no', width: 70 },
    { title: '状态', dataIndex: 'status', width: 90,
      render: (s: string) => <Tag color={STATUS_COLOR[s]}>{WF_STATUS_LABEL[s] || s}</Tag> },
    { title: '发起时间', dataIndex: 'created_at', width: 160, render: (v: string) => v.slice(0, 19).replace('T', ' ') },
    ...(withAction ? [{
      title: '操作', width: 160, render: (_: unknown, r: WorkflowInstance) => (
        <Space>
          {r.biz_type==='transaction_review'&&r.biz_id?<Button onClick={()=>openReview(r.biz_id!)}>核对原账单与分录</Button>:<>
          <a onClick={() => openDetail(r)}>查看</a>
          <a onClick={() => act(r, true)}>通过</a>
          <a style={{ color: '#cf1322' }} onClick={() => act(r, false)}>驳回</a></>}
        </Space>
      ),
    }] : []),
  ]

  return (
    <Card>
      <TransactionReviewQueue onOpen={openReview} refreshKey={reviewRefresh}/>
      {Number.isSafeInteger(reviewId)&&reviewId>0&&<TransactionFeed reviewVoucherId={reviewId} embedded onReviewed={()=>{setReviewRefresh(v=>v+1);loadTodos();loadAll()}}/>}
      <Space wrap style={{ marginBottom: 12 }}>
        <span>当前审批人身份:</span>
        <Select allowClear showSearch placeholder="选择你的员工身份" style={{ width: 240 }}
          optionFilterProp="label" value={actorId} onChange={setActorId} options={empOpts} />
        {me && !me.employee_id && (
          <span style={{ color: '#faad14' }}>
            当前账号未绑定员工,请在「用户与权限」为账号绑定员工后自动识别身份
          </span>
        )}
        <Button type="primary" icon={<PlusOutlined />} onClick={() => { submitForm.resetFields(); setSubmitOpen(true) }}>
          发起审批
        </Button>
      </Space>

      <h4>我的待办({todos.length})</h4>
      <Table rowKey="id" size="small" dataSource={todos} pagination={false}
        locale={{ emptyText: actorId ? '暂无待办' : '请先选择/绑定审批人身份' }} columns={cols(true)} />

      <h4 style={{ marginTop: 16 }}>全部审批单</h4>
      <Table rowKey="id" size="small" dataSource={all} pagination={{ pageSize: 10 }} columns={cols(false)} />

      {/* 审批详情:完整申请内容 + 流程链 */}
      <Modal title="审批详情" open={Boolean(detail)} width={720} onCancel={() => setDetail(null)}
        footer={detail && pendingTask(detail) ? [
          <Button key="r" danger onClick={() => act(detail, false)}>驳回</Button>,
          <Button key="a" type="primary" onClick={() => act(detail, true)}>通过</Button>,
        ] : null}>
        {detail && (
          <>
            {detail.biz_type==='transaction_review'&&detail.biz_id&&<Button type="primary" onClick={()=>{setDetail(null);openReview(detail.biz_id!)}}>打开交易来源核对页</Button>}
            <p><b>{detail.title}</b> · 申请人 {detail.applicant_name || '-'} ·
              <Tag style={{ marginLeft: 6 }}>{BIZ_TYPE_LABEL[detail.biz_type] || detail.biz_type}</Tag>
              <Tag color={STATUS_COLOR[detail.status]}>{WF_STATUS_LABEL[detail.status]}</Tag></p>

            {bizDoc && <BizContent doc={bizDoc} />}

            {detail.counterparty_change && detail.biz_type === 'voucher_revision' && <VoucherRevisionEvidence value={detail.counterparty_change as unknown as RevisionEvidence} voucherId={detail.biz_id} pending={detail.status === 'pending'}/>}
            {detail.counterparty_change && detail.biz_type !== 'voucher_revision' && <Alert type="info" message="往来单位更正记录"
              description={<><div>{String(detail.counterparty_change.old_name)} → {String(detail.counterparty_change.new_name)}</div>
              <div>{String(detail.counterparty_change.reason)}</div><a href={'/vouchers/' + detail.biz_id}>查看原凭证</a></>} />}
            {detail.paid_order_review && <Alert showIcon type="warning" style={{marginBottom:12}}
              message="电商订单结算复核" description={detail.paid_order_review}/>}
            {detail.biz_type==='voucher'&&detail.biz_id&&<Alert type="info" style={{marginBottom:12}} message={detail.correction_origin_id?'关联更正：本次重新审核':'凭证入账审核'} description={<Space><a href={`/vouchers/${detail.biz_id}`} target="_blank" rel="noreferrer">查看本次凭证分录及附件</a>{detail.correction_origin_id&&<a href={`/vouchers/${detail.correction_origin_id}`} target="_blank" rel="noreferrer">查看已入账原单及依据</a>}</Space>}/>}
            <Divider orientation="left" plain>审批流程</Divider>
            <Timeline items={detail.steps.map((s) => ({
              color: STEP_STATE_COLOR[s.state] || 'gray',
              children: (
                <div style={{ opacity: s.state === 'upcoming' || s.state === 'skipped' ? 0.65 : 1 }}>
                  <b>{s.step_no}. {s.name}</b> — {s.approver_name || '未指派'}
                  {' '}<Tag color={STEP_STATE_COLOR[s.state]}>{STEP_STATE_LABEL[s.state] || s.state}</Tag>
                  {s.is_current && <Tag color="blue">当前</Tag>}
                  {s.comment && <div style={{ color: '#666' }}>意见:{s.comment}</div>}
                  {s.acted_at && <div style={{ color: '#999', fontSize: 12 }}>{s.acted_at.slice(0, 19).replace('T', ' ')}</div>}
                </div>
              ),
            }))} />

            {canManage && detail.status === 'pending' && (
              <>
                <Divider orientation="left" plain>处理人管理</Divider>
                <Space wrap>
                  <span>当前处理人:{anyPendingTask(detail)?.approver_name || <Tag color="red">未指派</Tag>}</span>
                  <Select showSearch placeholder="改派给…" style={{ width: 170 }} optionFilterProp="label"
                    value={reassignTo} onChange={setReassignTo} options={empOpts} />
                  <Button onClick={() => reassign(detail, reassignTo)} disabled={!reassignTo}>改派</Button>
                  <Button onClick={() => reassign(detail)}>按流程自动匹配</Button>
                  <Popconfirm title="撤销该审批?关联单据将退回草稿" onConfirm={() => cancelInst(detail)}>
                    <Button>撤销审批</Button>
                  </Popconfirm>
                  <Popconfirm title="删除该审批实例?(关联单据退回草稿)" onConfirm={() => delInst(detail)}>
                    <Button danger>删除</Button>
                  </Popconfirm>
                </Space>
                <div style={{ color: '#999', fontSize: 12, marginTop: 6 }}>
                  提示:未匹配到审批人时,可先到「人员管理」设置管理层/股东后点「自动匹配」,或直接「改派」给指定处理人。
                </div>
              </>
            )}
          </>
        )}
      </Modal>

      {/* 发起审批(通用) */}
      <Modal title="发起审批" open={submitOpen} onOk={doSubmit} onCancel={() => setSubmitOpen(false)} okText="发起">
        <Form form={submitForm} layout="vertical">
          <Form.Item name="definition_id" label="选择流程" rules={[{ required: true }]}>
            <Select placeholder="选择审批流程"
              options={defs.filter((d) => d.is_active && !['voucher','voucher_large','transaction_review','voucher_counterparty','voucher_revision'].includes(d.biz_type)).map((d) => ({ value: d.id, label: `${d.name} (${BIZ_TYPE_LABEL[d.biz_type] || d.biz_type})` }))} />
          </Form.Item>
          <Form.Item name="title" label="标题" rules={[{ required: true }]}>
            <Input placeholder="如 报销差旅费 500 元" />
          </Form.Item>
          <Form.Item name="applicant_employee_id" label="申请人">
            <Select allowClear showSearch optionFilterProp="label" options={empOpts} />
          </Form.Item>
          <Alert type="info" showIcon message="费用申请/报销单在各自页面提交后会自动出现在此。此处用于发起通用审批。" />
        </Form>
      </Modal>
    </Card>
  )
}

// 审批详情里的业务单据内容(费用申请/报销:明细 + 附件)
function BizContent({ doc }: { doc: NonNullable<BizDoc> }) {
  const items = doc.data.items
  const attachments = doc.data.attachments
  const total = doc.kind === 'expense'
    ? (doc.data as ExpenseClaim).total_amount
    : (doc.data as ExpenseApplication).estimated_amount
  return (
    <>
      <Divider orientation="left" plain>
        {doc.kind === 'expense' ? '报销明细' : '费用申请明细'}
        {doc.kind === 'expense_apply' && (
          <Tag style={{ marginLeft: 8 }}>{APPLY_TYPE_LABEL[(doc.data as ExpenseApplication).apply_type]}</Tag>
        )}
      </Divider>
      <p style={{ color: '#666' }}>事由:{doc.data.reason || '-'}</p>
      <Table rowKey={(_, i) => String(i)} size="small" pagination={false} dataSource={items}
        columns={[
          { title: '类别', dataIndex: 'category', render: (v: string) => v || '-' },
          { title: '科目', dataIndex: 'account_name', render: (v: string) => v || '-' },
          { title: '明细', dataIndex: 'sub_account', render: (v: string) => v || '-' },
          { title: doc.kind === 'expense' ? '金额' : '预计金额', dataIndex: 'amount',
            align: 'right' as const, render: (v: number | string) => Number(v).toFixed(2) },
        ]}
        summary={() => (
          <Table.Summary.Row>
            <Table.Summary.Cell index={0} colSpan={3}><b>合计</b></Table.Summary.Cell>
            <Table.Summary.Cell index={3} align="right"><b>{Number(total).toFixed(2)}</b></Table.Summary.Cell>
          </Table.Summary.Row>
        )} />
      <div style={{ marginTop: 8 }}>
        <span style={{ color: '#666' }}>附件:</span>
        {attachments.length ? attachments.map((a) => (
          <a key={a.id} href={fileUrl(a.id, 'preview')} target="_blank" rel="noreferrer" style={{ marginLeft: 6 }}>
            <Tag color="blue">{ATTACH_KIND_LABEL[a.kind] || a.kind}·{a.original_name}</Tag>
          </a>
        )) : <span style={{ color: '#bbb' }}>无</span>}
      </div>
    </>
  )
}
