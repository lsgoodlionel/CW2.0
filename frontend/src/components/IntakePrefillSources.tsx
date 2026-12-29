import { useEffect, useState } from 'react'
import { Alert, Button, Collapse, Descriptions, Modal, Space, Spin, Tag } from 'antd'
import { http } from '../api'

type Candidate = { value: string; source?: string; original_text?: string }
type Field = Candidate & { conflicts?: Candidate[] }
export type IntakePrefillDocument = {
  id: number
  name: string
  kind: string
  available: boolean
  assigned: boolean
  fields: Record<string, Field | string>
}

const kinds: Record<string, string> = {
  invoice: '发票', order: '订单', payment: '付款回单', acceptance: '验收单',
  travel_itinerary: '行程单', tax_payment: '缴款证明', contract: '合同',
}

const labels: Record<string, string> = {
  merchant_receipt: '商户收据类型', receipt_total: '收据实付金额', receipt_currency: '收据币种或符号', payment_provider: '支付平台',
  description: '业务摘要', item_summary: '商品或服务', buyer_name: '购买方', seller_name: '销售方',
  payer_name: '付款方', payee_name: '收款方', merchant: '商户', invoice_no: '发票号',
  reference_invoice_no: '引用发票号', order_no: '订单号', acceptance_no: '验收单号',
  order_date: '下单日期', order_paid_on: '订单显示的支付日期', delivery_on: '订单显示的签收或送达日期',
  order_total: '原件列示的订单金额', order_paid_amount: '订单显示的实付金额', payment_method: '订单显示的支付方式',
  order_status: '订单状态', settlement_status: '原件显示的结算状态',
  issued_on: '开票日期', transaction_on: '回单交易日期', occurred_on: '业务发生日期候选',
  business_date: '原件标注的业务日期', acceptance_on: '验收日期',
  service_from: '服务开始日', service_until: '服务结束日', service_period: '服务期间',
  total_amount: '价税合计', transaction_amount: '交易金额', net_amount: '不含税金额',
  invoice_type: '票种', tax_amount: '税额', tax_rate: '税率', tax_display: '票面税务标记', currency: '币种',
}

const sourceLabels: Record<string, string> = {
  'derived:explicit-order-paid-row': '旧识别记录中的人民币实付行',
  'derived:explicit-exempt-invoice-line': '票面明细明确免税',
  'derived:total-minus-net': '价税合计减不含税金额',
  'derived:total-minus-tax': '价税合计减税额',
  'derived:explicit-exempt-equal-net-gross': '票面明确免税，且含税及不含税合计相等',
}

function OriginalPreview({ document }: { document: IntakePrefillDocument }) {
  const [file, setFile] = useState<{ src: string; mime: string }>()
  const [error, setError] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    let src = ''
    http.get<Blob>(`/intake/documents/${document.id}/preview`, { responseType: 'blob', signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted) return
        src = URL.createObjectURL(data)
        setFile({ src, mime: data.type })
      })
      .catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => { controller.abort(); if (src) URL.revokeObjectURL(src) }
  }, [document.id])
  if (error) return <Alert type="error" message="无法读取原件，请核对原件是否仍在本账套。" />
  if (!file) return <Spin />
  if (/^image\/(png|jpeg|webp|gif)$/.test(file.mime)) {
    return <img src={file.src} alt={document.name} style={{ maxWidth: '100%', maxHeight: '70vh' }} />
  }
  if (file.mime === 'application/pdf') {
    return <iframe src={file.src} title={document.name} style={{ width: '100%', height: '70vh', border: 0 }} />
  }
  return <Button href={file.src} download={document.name}>下载原件核对</Button>
}

export default function IntakePrefillSources({ documents }: { documents: IntakePrefillDocument[] }) {
  const [selected, setSelected] = useState<IntakePrefillDocument>()
  return <>
    <Collapse size="small" defaultActiveKey={documents.length <= 3 ? documents.map(doc => doc.id) : []} items={documents.map(document => ({
      key: document.id,
      label: <Space wrap>
        <span>#{document.id} {document.name}</span>
        <Tag>{kinds[document.kind] || '其他原件'}</Tag>
        {!document.available && <Tag color="error">原件缺失</Tag>}
        {document.assigned && <Tag color="warning">已有归属</Tag>}
      </Space>,
      extra: <Button size="small" disabled={!document.available}
        onClick={event => { event.stopPropagation(); setSelected(document) }}>预览原件</Button>,
      children: <>
        <Descriptions size="small" column={1} items={Object.entries(document.fields).filter(([key]) =>
          !(document.kind === 'order' && key === 'total_amount' && document.fields.order_paid_amount)
        ).map(([key, raw]) => {
          const field = typeof raw === 'object' ? raw : { value: raw }
          const values = [field, ...(field.conflicts || [])]
          const label = key === 'total_amount' && document.kind === 'order'
            ? '订单识别金额' : labels[key]
          return { key, label, children: <Space direction="vertical" size={0}>
            {values.length > 1 && <Tag color="warning">存在不同识别值</Tag>}
            {values.map((item, index) => <span key={index}>
              {item.value}{item.original_text && item.original_text !== item.value && ` · 原文 ${item.original_text}`}
              {item.source && ` · 来源 ${sourceLabels[item.source] || item.source}`}
            </span>)}
          </Space> }
        })} />
        {document.kind === 'invoice' && !document.fields.tax_amount &&
          <Alert type="warning" message="税额待核对。请查看票面金额栏，或补传数电发票 XML。" />}
      </>,
    }))} />
    <Modal open={!!selected} title={selected?.name} footer={null} width={950} onCancel={() => setSelected(undefined)}>
      {selected && <OriginalPreview key={selected.id} document={selected} />}
    </Modal>
  </>
}
