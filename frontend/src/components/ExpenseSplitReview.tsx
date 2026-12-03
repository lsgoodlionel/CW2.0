import { useState } from 'react'
import { Alert, Button, Checkbox, Descriptions, Modal, Space, Typography, message } from 'antd'
import { http } from '../api'

type Review = {
  verified: boolean
  review_token: string
  issue: string
  can_create: boolean
  documents: { id: number; kind: string }[]
  fields: Record<string, string>
}

const names: Record<string, string> = {
  expense_split: '费用分割单', invoice: '原发票', payment: '银行回单', split_settlement: '未付结算确认单',
}

export default function ExpenseSplitReview({ id, assigned, preview, onComplete }: {
  id: number
  assigned: boolean
  preview: (id: number) => Promise<void>
  onComplete: (ids: number[]) => Promise<void>
}) {
  const [review, setReview] = useState<Review>()
  const [checked, setChecked] = useState(false)
  const [busy, setBusy] = useState(false)
  const [seen, setSeen] = useState<number[]>([])
  const endpoint = '/intake/documents/' + id + '/split-review'
  const fields = review?.fields

  async function open() {
    setBusy(true)
    try {
      const { data } = await http.get<Review>(endpoint)
      setChecked(false)
      setSeen([])
      setReview(data)
    } finally { setBusy(false) }
  }

  async function finish() {
    if (!review || !checked) return
    setBusy(true)
    try {
      await http.post(endpoint, {
        review_token: review.review_token,
        decision: review.verified ? 'revoke' : 'verify',
        evidence_checked: !review.verified,
      })
      setReview(undefined)
      const match = !assigned && !review.verified && review.can_create
      message.success(review.verified ? '核验已撤销，相关草稿须重新复核' : match
        ? '已核验，正在按本企业份额重新匹配' : '已记录核验，请由制证人员继续处理')
      await onComplete(match ? review.documents.map(doc => doc.id) : [])
    } finally { setBusy(false) }
  }

  return <>
    <Alert type="info" showIcon message="本企业接受费用分割"
      description="请补齐原普通发票、分割单及同号回单或代垫未付确认单。由审批人员核验后，只为本账套生成承担份额的草稿。"
      action={<Button loading={busy} onClick={() => void open()}>核对分割资料</Button>} />
    {review && fields && <Modal open width={780} title="共同费用 · 分割依据核对"
      confirmLoading={busy} onCancel={() => setReview(undefined)} onOk={() => void finish()}
      okText={review.verified ? '撤销核验' : !assigned && review.can_create ? '核验并重新匹配' : '确认已核验'}
      okButtonProps={{ danger: review.verified, disabled: !checked || (!review.verified && (!!review.issue ||
        !review.documents.every(d => seen.includes(d.id)))) }}>
      <Space direction="vertical" style={{ width: '100%' }} size="middle">
        <Alert showIcon type={review.issue ? 'warning' : 'info'}
          message={review.issue || (review.verified ? '本组已有人工核验记录' : '逐份预览下列原件，确认实际受益与结算事实。')}
          description="这些是自动制证的证据要求。系统不鉴定签章真伪，不确认税前扣除或进项抵扣，也不改写其他企业的账簿。" />
        <Space wrap>{review.documents.map(d => <Button key={d.id} onClick={async () => {
          await preview(d.id)
          setSeen(prev => [...new Set([...prev, d.id])])
        }}>{seen.includes(d.id) ? '再次查看' : '预览'}{names[d.kind] || '原件'} #{d.id}</Button>)}</Space>
        <Descriptions bordered size="small" column={2}>
          <Descriptions.Item label="分割单号">{fields.split_no || '缺失'}</Descriptions.Item>
          <Descriptions.Item label="原发票号码">{fields.split_invoice || '缺失'}</Descriptions.Item>
          <Descriptions.Item label="开具方">{fields.split_issuer} · {fields.split_issuer_tax}</Descriptions.Item>
          <Descriptions.Item label="受益方">{fields.split_receiver} · {fields.split_receiver_tax}</Descriptions.Item>
          <Descriptions.Item label="当期费用">{fields.service_period} · {fields.split_purpose}</Descriptions.Item>
          <Descriptions.Item label="原票合计">{fields.split_gross || '缺失'} 元</Descriptions.Item>
          <Descriptions.Item label="开具方份额">{fields.issuer_share || '缺失'} 元</Descriptions.Item>
          <Descriptions.Item label="本企业份额"><strong>{fields.total_amount || '缺失'} 元</strong></Descriptions.Item>
          <Descriptions.Item label="分摊依据">{fields.split_basis} · {fields.receiver_units} / {fields.split_units}</Descriptions.Item>
          <Descriptions.Item label="结算与审批">{fields.split_status} · {fields.split_approval}</Descriptions.Item>
        </Descriptions>
        <Typography.Link href="https://fgk.chinatax.gov.cn/zcfgk/c100012/c5194804/content.html" target="_blank" rel="noopener noreferrer">
          《企业所得税税前扣除凭证管理办法》第十八、十九条
        </Typography.Link>
        <Checkbox checked={checked} onChange={e => setChecked(e.target.checked)}>
          {review.verified ? '撤销本组核验，关联草稿须重新核对。' :
            '我已核对签署原件、双方身份及审批，确认实际受益、独立交易依据、分摊金额、账期和结算方式。'}
        </Checkbox>
      </Space>
    </Modal>}
  </>
}
