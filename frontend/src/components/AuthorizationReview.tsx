import { useEffect, useState } from 'react'
import { Alert, Button, Checkbox, Descriptions, Modal, Space, Typography, message } from 'antd'
import { http } from '../api'

interface Review {
  verified: boolean
  review_state: 'verified' | 'pending' | 'revoked' | 'stale'
  reviewed_at?: string | null
  review_source: string
  review_token: string
  can_create: boolean
  issue: string
  fields: Record<string, string>
}

export default function AuthorizationReview({ id, assigned, onComplete }: {
  id: number
  assigned: boolean
  onComplete: (match: boolean) => Promise<void>
}) {
  const [review, setReview] = useState<Review>()
  const [url, setUrl] = useState('')
  const [checked, setChecked] = useState(false)
  const [busy, setBusy] = useState(false)
  const endpoint = '/intake/documents/' + id

  useEffect(() => () => { if (url) URL.revokeObjectURL(url) }, [url])

  const open = async () => {
    setBusy(true)
    try {
      const { data } = await http.get<Review>(endpoint + '/authorization')
      const file = await http.get<Blob>(endpoint + '/preview', { responseType: 'blob' })
      if (!['application/pdf', 'image/png', 'image/jpeg', 'image/webp'].includes(file.data.type)) {
        message.warning('请上传 PDF 或图片格式的签署原件')
        return
      }
      setChecked(false)
      setUrl(URL.createObjectURL(file.data))
      setReview(data)
    } finally { setBusy(false) }
  }
  const finish = async () => {
    if (!review || !checked) return
    setBusy(true)
    try {
      await http.post(endpoint + '/authorization', {
        review_token: review.review_token, decision: review.verified ? 'revoke' : 'verify',
        signed_original_checked: !review.verified,
      })
      setUrl('')
      const match = !review.verified && !assigned && review.can_create
      message.success(review.verified ? '已撤销确认，相关草稿须重新复核' :
        match ? '已记录人工核验，正在匹配相关附件' : '已记录人工核验，请由制证人员继续处理')
      await onComplete(match)
    } finally { setBusy(false) }
  }
  const fields = review?.fields
  return <>
    <Alert type="info" showIcon message="识别结果仅供核对，系统不能鉴定签字或印章真伪。"
      description="由报销审批人员核验签署原件。委托人、代理人、付款企业、报销单号、金额、付款日和收款账号必须相符。"
      action={<Button loading={busy} onClick={() => void open()}>核验或撤销代领授权</Button>} />
    {review && fields && <Modal open={!!url} width={850} title="委托代领原件核验"
      confirmLoading={busy} onCancel={() => setUrl('')} onOk={() => void finish()}
      okButtonProps={{ disabled: !checked || (!!review.issue && !review.verified), danger: review.verified }}
      okText={review.verified ? '撤销确认' : review.can_create && !assigned ? '确认并重新匹配' : '确认已核验'}>
      <Space direction="vertical" style={{ width: '100%' }}>
        <Alert showIcon type={review.verified ? 'info' : 'warning'}
          message={{ verified: '已记录人工核验', pending: '尚未人工核验', revoked: '此前确认已撤销', stale: '原件或账套依据已变化，须重新核验' }[review.review_state]}
          description={<>{review.review_source}{review.reviewed_at ? ' · ' + new Date(review.reviewed_at).toLocaleString('zh-CN') : ''}。系统不鉴定签名或印章真伪。</>} />
        <iframe src={url} title="委托书签署原件" style={{ width: '100%', height: '38vh', border: 0 }} />
        <Descriptions bordered size="small" column={2}>
          <Descriptions.Item label="委托人">{fields.principal_name || '缺失'}</Descriptions.Item>
          <Descriptions.Item label="代理人">{fields.agent_name || '缺失'}</Descriptions.Item>
          <Descriptions.Item label="付款单位">{fields.authorization_company || '缺失'}</Descriptions.Item>
          <Descriptions.Item label="报销单号">{fields.claim_no || '缺失'}</Descriptions.Item>
          <Descriptions.Item label="代理权限">{fields.authority || '缺失'}</Descriptions.Item>
          <Descriptions.Item label="金额（元）">{fields.total_amount || '缺失'}</Descriptions.Item>
          <Descriptions.Item label="收款账号">{fields.agent_account || '缺失'}</Descriptions.Item>
          <Descriptions.Item label="授权期间">{fields.valid_from || '缺失'} 至 {fields.valid_until || '缺失'}</Descriptions.Item>
        </Descriptions>
        {review.issue && <Alert type="warning" message={review.issue} />}
        <Typography.Link href="https://www.court.gov.cn/zixun/xiangqing/233181.html" target="_blank" rel="noopener noreferrer">
          《民法典》第一百六十五条 · 书面授权委托书
        </Typography.Link>
        <Checkbox checked={checked} onChange={e => setChecked(e.target.checked)}>
          {review.verified ? '确认撤销本次核验，相关草稿将无法凭此授权过账' :
            '我已核对原件、委托人签名或盖章、代领事项及权限、期限、金额和账号，确认该授权适用于本次报销。'}
        </Checkbox>
      </Space>
    </Modal>}
  </>
}
