import { useEffect, useState, useCallback, useRef } from 'react'
import {
  Table, Button, Space, DatePicker, Input, Popconfirm, Tag, message, Select, Popover,
} from 'antd'
import { PlusOutlined, PaperClipOutlined } from '@ant-design/icons'
import {TransactionFeed} from './TenantTransactions'
import { useNavigate, useSearchParams } from 'react-router-dom'
import dayjs, { Dayjs } from 'dayjs'
import { http, VoucherListItem, Customer, AccountTreeNode, ATTACHMENT_KIND_LABEL, formatYuan } from '../api'

const { RangePicker } = DatePicker

export default function VoucherList() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const [items, setItems] = useState<VoucherListItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(() => {
    const saved = Number(localStorage.getItem('cw_voucher_page_size'))
    return [10, 20, 50, 100].includes(saved) ? saved : 20
  })
  const requestSequence = useRef(0)
  const [loading, setLoading] = useState(false)
  const [range, setRange] = useState<[Dayjs, Dayjs] | null>(() => {
    const start = searchParams.get('start'), end = searchParams.get('end')
    return start && end ? [dayjs(start), dayjs(end)] : null
  })
  const [status, setStatus] = useState<string | undefined>(searchParams.get('status') || undefined)
  const [missingOnly, setMissingOnly] = useState(searchParams.get('missing_attachments') === 'true')
  const [keyword, setKeyword] = useState('')
  const [customerId, setCustomerId] = useState<number>()
  const [accountId, setAccountId] = useState<number>()
  const [flow, setFlow] = useState<string>()
  const [customers, setCustomers] = useState<Customer[]>([])
  const [accounts, setAccounts] = useState<AccountTreeNode[]>([])

  useEffect(() => {
    http.get<Customer[]>('/customers', { params: { active_only: true } }).then((r) => setCustomers(r.data))
    http.get<AccountTreeNode[]>('/accounts/tree').then((r) => setAccounts(r.data.filter((a) => a.is_active)))
  }, [])

  const load = useCallback(() => {
    const sequence = ++requestSequence.current
    setLoading(true)
    const params: Record<string, string | number> = { page, page_size: pageSize }
    if (range) {
      params.start = range[0].format('YYYY-MM-DD')
      params.end = range[1].format('YYYY-MM-DD')
    }
    if (keyword) params.keyword = keyword
    if (customerId) params.customer_id = customerId
    if (accountId) params.account_id = accountId
    if (flow) params.flow = flow
    if (status) params.status = status
    if (missingOnly) params.missing_attachments = 'true'
    http.get('/vouchers', { params })
      .then((r) => {
        if (sequence === requestSequence.current) {
          setItems(r.data.items)
          setTotal(r.data.total)
        }
      })
      .catch(() => { if (sequence === requestSequence.current) message.error('凭证列表读取失败') })
      .finally(() => { if (sequence === requestSequence.current) setLoading(false) })
  }, [page, pageSize, range, keyword, customerId, accountId, flow, status, missingOnly])

  useEffect(() => {
    const start = searchParams.get('start'), end = searchParams.get('end')
    setRange(start && end ? [dayjs(start), dayjs(end)] : null)
    setStatus(searchParams.get('status') || undefined)
    setMissingOnly(searchParams.get('missing_attachments') === 'true')
    setPage(1)
  }, [searchParams])

  useEffect(() => { load() }, [load])

  const remove = (id: number) =>
    http.delete(`/vouchers/${id}`).then(() => { message.success('已删除'); load() })
      .catch((e) => message.error(e?.response?.data?.detail || '删除失败'))
  const submitApproval = async (id: number) => {
    try {
      const {data}=await http.get(`/vouchers/${id}/transaction-review`)
      if(data.is_transaction_voucher){message.info(data.reviewed?'来源核对已通过，请在继续入账流程选择本次入账授权；匹配的同人财务审核可复用':'请先由指定人员核对原账单与已保存分录，已打开该凭证的核对页');navigate(data.review_href);return}
      await http.post(`/vouchers/${id}/submit`);message.success('已提交审批');load()
    } catch(e:any){message.error(e?.response?.data?.detail || '提交失败')}
  }
  const renderAttachmentStatus = (r: VoucherListItem) => {
    const missing = r.missing_attachment_kinds || []
    if (missing.length > 0) {
      return (
        <Space size={4} wrap>
          {missing.map((k) => (
            <Tag key={k} color="warning">缺{k === 'receipt' && r.bank_transaction
              ? '本次银行回单' : (ATTACHMENT_KIND_LABEL[k] || k)}</Tag>
          ))}
        </Space>
      )
    }
    return (r.required_attachment_kinds || []).length > 0
      ? <Tag color="success">附件齐</Tag>
      : null
  }

  const columns = [
    { title: '凭证号', dataIndex: 'voucher_no', width: 150 },
    { title: '日期', dataIndex: 'voucher_date', width: 120 },
    { title: '摘要', dataIndex: 'note', width: 260, ellipsis: true },
    {
      title: '状态', dataIndex: 'status', width: 150,
      render: (s: string, r: VoucherListItem) => (
        <Space size={4} wrap>
          {s === 'posted' ? <Tag color="success">已入账</Tag>
            : (r.workflow_instance_id ? <Tag color="processing">审批中</Tag> : <Tag>草稿</Tag>)}
          {renderAttachmentStatus(r)}
        </Space>
      ),
    },
    {
      title: '往来单位', dataIndex: 'customer_name', width: 140, ellipsis: true,
      render: (v: string) => v || '-',
    },
    {
      title: '借/贷合计', dataIndex: 'total_debit', width: 130,
      render: (v: string) => formatYuan(v),
    },
    { title: '分录', dataIndex: 'entry_count', width: 60 },
    {
      title: '附件', dataIndex: 'attachment_count', width: 230,
      render: (_n: number, r: VoucherListItem) => {
        const sources = r.attachment_kind_source_counts || {}
        const sourceLabels: Record<string, string> = { self: '本凭证', linked_voucher: '关联凭证', linked_contract: '关联合同' }
        const entries = Object.entries(sources).flatMap(([source, kinds]) =>
          Object.entries(kinds).filter(([, count]) => count > 0)
            .map(([kind, count]) => ({ source, kind, count })))
        return entries.length ? (
          <Space direction="vertical" size={4} style={{width:'100%',minWidth:0}}>
            {entries.slice(0,2).map(({ source, kind, count }) => (
              <Tag key={`${source}-${kind}`} style={{maxWidth:'100%',whiteSpace:'normal',overflowWrap:'anywhere',marginInlineEnd:0}} color={source === 'self' ? 'blue' : 'default'}>
                <PaperClipOutlined /> {sourceLabels[source] || source}·{ATTACHMENT_KIND_LABEL[kind] || kind} {count}
              </Tag>
            ))}
            {entries.length>2&&<Popover title="全部附件来源与类型" content={<div style={{maxWidth:360}}>{entries.map(({source,kind,count})=><div key={source+'-'+kind} style={{overflowWrap:'anywhere'}}>{sourceLabels[source]||source} · {ATTACHMENT_KIND_LABEL[kind]||kind}：{count} 件</div>)}</div>}><Button type="link" size="small">另 {entries.length-2} 类，查看全部</Button></Popover>}
          </Space>
        ) : '-'
      },
    },
    {
      title: '关联', dataIndex: 'link_count', width: 130,
      render: (n: number, r: VoucherListItem) => {
        const contractCount = r.contract_link_count || 0
        return n > 0 || contractCount > 0 ? (
          <Space size={4} wrap>
            {n > 0 ? <Tag color="purple">凭证 {n}</Tag> : null}
            {contractCount > 0 ? <Tag color="geekblue">合同 {contractCount}</Tag> : null}
          </Space>
        ) : '-'
      },
    },
    {
      title: '操作', width: 220,
      render: (_: unknown, r: VoucherListItem) => (
        <Space wrap style={{whiteSpace:'nowrap'}}>
          <a onClick={() => navigate(`/vouchers/${r.id}`)}>编辑</a>
          {r.transaction_review_href&&<a onClick={()=>navigate(r.transaction_review_href!)}>交易来源核对</a>}
          <a onClick={() => navigate(`/vouchers/new?copyFrom=${r.id}`)}>复制新建</a>
          {r.status === 'draft' && !r.workflow_instance_id && (
            <a onClick={() => submitApproval(r.id)}>{r.transaction_review_href?'继续核对 / 入账':'提交审批'}</a>
          )}
          <Popconfirm title="确认删除该凭证?" onConfirm={() => remove(r.id)}>
            <a style={{ color: '#cf1322' }}>删除</a>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <div className="content-card">
      <Space style={{marginBottom:12}}><Button type={searchParams.get('transactions')==='1'?'primary':'default'} onClick={()=>navigate('/vouchers?transactions=1')}>根据交易接口信息自动生成凭证</Button>{searchParams.get('transactions')==='1'&&<Button onClick={()=>navigate('/vouchers')}>返回凭证列表</Button>}</Space>
      {searchParams.get('transactions')==='1'?<TransactionFeed/>:<>
      <Space style={{ marginBottom: 16, flexWrap: 'wrap' }}>
        <RangePicker value={range} onChange={(v) => { setPage(1); setRange(v as [Dayjs, Dayjs]) }} />
        <Input.Search placeholder="搜索凭证号/摘要" allowClear
          onSearch={(v) => { setPage(1); setKeyword(v) }} style={{ width: 200 }} />
        <Select allowClear showSearch placeholder="往来单位" style={{ width: 180 }} optionFilterProp="label"
          value={customerId} onChange={(v) => { setPage(1); setCustomerId(v) }}
          options={customers.map((c) => ({ value: c.id, label: c.short_name || c.name }))} />
        <Select allowClear showSearch placeholder="费用/科目类型" style={{ width: 200 }} optionFilterProp="label"
          value={accountId} onChange={(v) => { setPage(1); setAccountId(v) }}
          options={accounts.map((a) => ({ value: a.id, label: `${a.code} ${a.name}` }))} />
        <Select allowClear placeholder="收支类型" style={{ width: 120 }}
          value={flow} onChange={(v) => { setPage(1); setFlow(v) }}
          options={[{ value: 'income', label: '收入' }, { value: 'expense', label: '支出' }]} />
        <Select allowClear placeholder="凭证状态" style={{ width: 120 }} value={status}
          onChange={(v) => { setPage(1); setStatus(v) }}
          options={[{ value: 'posted', label: '已入账' }, { value: 'draft', label: '草稿' }]} />
        <Select style={{ width: 130 }} value={missingOnly ? 'missing' : 'all'}
          onChange={(v) => { setPage(1); setMissingOnly(v === 'missing') }}
          options={[{ value: 'all', label: '全部附件状态' }, { value: 'missing', label: '仅缺附件' }]} />
        <Button type="primary" icon={<PlusOutlined />}
          onClick={() => navigate('/vouchers/new')}>新建凭证</Button>
      </Space>
      <Table
        rowKey="id" loading={loading} columns={columns} dataSource={items} tableLayout="fixed" scroll={{x:1650}}
        pagination={{
          current: page, total, pageSize, showSizeChanger: true,
          pageSizeOptions: ['10', '20', '50', '100'], showTotal: (t) => `共 ${t} 张`,
          onChange: (nextPage, nextSize) => {
            if (nextSize !== pageSize) {
              localStorage.setItem('cw_voucher_page_size', String(nextSize))
              setPageSize(nextSize)
              setPage(1)
            } else {
              setPage(nextPage)
            }
          },
        }}
      />
      </>}
    </div>
  )
}
