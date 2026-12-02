import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Checkbox, Col, Empty, List, Modal, Row, Space, Tag, Typography, Upload, message } from 'antd'
import { InboxOutlined, ReloadOutlined } from '@ant-design/icons'
import { http } from '../api'

interface CollectedDocument {
  id: number
  original_name: string
  status: string
  document_type: string
  extracted_fields: Record<string, unknown>
  warnings: string[]
  duplicate: boolean
  voucher_id: number | null
}

interface Candidate {
  target_type: string
  target_id: number
  score: number
  reasons: string[]
  recommended: boolean
}

interface GroupPreview {
  document_ids: number[]
  reasons: string[]
  warnings: string[]
  candidates: Candidate[]
}

const statusLabel: Record<string, string> = {
  pending: '待处理', processing: '识别中', recognized: '待确认', needs_review: '待人工核对',
  unassigned: '待归属', assigned: '已归属', duplicate: '重复文件', failed: '处理失败',
}

const fieldLabels: Record<string, string> = {
  invoice_no: '发票号码', issued_on: '开票日期', total_amount: '价税合计', tax_amount: '税额',
  seller_name: '销售方', seller_tax_id: '销售方税号',
  buyer_name: '购买方', buyer_tax_id: '购买方税号',
  amount: '金额', date: '业务日期',
  merchant: '商家', description: '项目名称', order_no: '订单号',
}

function fieldText(value: unknown): string {
  if (value == null || value === '') return '—'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

export default function Intake() {
  const [documents, setDocuments] = useState<CollectedDocument[]>([])
  const [loading, setLoading] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [groups, setGroups] = useState<GroupPreview[]>([])

  const loadDocuments = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await http.get<CollectedDocument[] | { items: CollectedDocument[] }>('/intake/documents')
      setDocuments(Array.isArray(data) ? data : data.items)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void loadDocuments() }, [loadDocuments])

  const uploadFile = async (file: File) => {
    setUploading(true)
    try {
      const body = new FormData()
      body.append('file', file)
      const { data } = await http.post<CollectedDocument>('/intake/documents', body, { timeout: 120000 })
      message.success(data.duplicate ? `${file.name} 已存在` : `${file.name} 已收集`)
      await loadDocuments()
      setSelectedId(data.id)
      setSelectedIds((ids) => ids.includes(data.id) ? ids : [...ids, data.id])
    } finally {
      setUploading(false)
    }
  }

  const selected = documents.find((item) => item.id === selectedId) || documents[0]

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

  const attachGroup = (group: GroupPreview, candidate: Candidate) => {
    Modal.confirm({
      title: '确认附件归属',
      content: `将所选 ${group.document_ids.length} 份原件补到凭证 ${candidate.target_id}？请先核对原件和交易。`,
      okText: '确认归属', cancelText: '取消',
      onOk: async () => {
        await http.post('/intake/groups/attach', {
          document_ids: group.document_ids, voucher_id: candidate.target_id,
        })
        message.success('已补到凭证')
        setGroups([])
        setSelectedIds([])
        await loadDocuments()
      },
    })
  }

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      <Card>
        <Typography.Paragraph type="secondary">上传发票、订单或付款材料，识别后核对票面信息与归属。文件和识别结果会保留在当前账套。</Typography.Paragraph>
        <Space>
          <Upload multiple showUploadList={false} accept=".pdf,.ofd,.xml,.png,.jpg,.jpeg"
            customRequest={({ file, onSuccess, onError }) => {
              void uploadFile(file as File).then(() => onSuccess?.({})).catch((error) => onError?.(error))
            }}>
            <Button type="primary" icon={<InboxOutlined />} loading={uploading}>收集文件</Button>
          </Upload>
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void loadDocuments()}>刷新记录</Button>
          <Button disabled={!selectedIds.length} onClick={() => void previewGroups()}>查看归组建议（{selectedIds.length}）</Button>
        </Space>
      </Card>
      <Row gutter={[16, 16]}>
        <Col xs={24} lg={10}><Card title={`已收集文件（${documents.length}）`} loading={loading}>
          <List dataSource={documents} locale={{ emptyText: <Empty description="上传文件后在这里核对" /> }}
            renderItem={(item) => (
              <List.Item onClick={() => setSelectedId(item.id)} style={{ cursor: 'pointer', background: selected?.id === item.id ? '#f0f5ff' : undefined, padding: 12 }}>
                {!item.voucher_id && <Checkbox checked={selectedIds.includes(item.id)} onClick={(event) => event.stopPropagation()}
                  onChange={(event) => setSelectedIds((ids) => event.target.checked ? [...ids, item.id] : ids.filter((id) => id !== item.id))} />}
                <List.Item.Meta title={item.original_name} description={
                  <Space size={8}>
                    <Tag color={item.duplicate ? 'orange' : item.voucher_id ? 'green' : 'blue'}>
                      {item.duplicate ? '重复文件' : item.voucher_id ? '已关联凭证' : statusLabel[item.status] || item.status}
                    </Tag>
                    <span>{item.document_type || '类型待确认'}</span>
                  </Space>
                } />
              </List.Item>
            )} />
        </Card></Col>
        <Col xs={24} lg={14}><Card title="识别与核对" >
          {selected ? <Space direction="vertical" size="middle" style={{ width: '100%' }}>
            <Typography.Text strong>{selected.original_name}</Typography.Text>
            <Button onClick={() => void previewDocument(selected.id)}>预览原件</Button>
            {selected.warnings?.length > 0 && <Alert type="warning" showIcon message="需要核对" description={selected.warnings.join('；')} />}
            <List size="small" bordered dataSource={Object.entries(selected.extracted_fields || {})}
              locale={{ emptyText: '暂无可确认的识别字段，请核对原件' }}
              renderItem={([name, value]) => <List.Item><strong style={{ minWidth: 145 }}>{fieldLabels[name] || name}</strong>{fieldText(value)}</List.Item>} />
            {selected.voucher_id && <Button href={`/vouchers/${selected.voucher_id}`}>查看关联凭证</Button>}
          </Space> : <Empty description="选择左侧文件查看识别结果" />}
        </Card></Col>
      </Row>
      {groups.map((group) => <Card key={group.document_ids.join('-')} title={`建议组 · 文件 ${group.document_ids.join('、')}`}>
        <Space direction="vertical">
          <Typography.Text>{group.reasons.join('；') || '暂无自动归组证据，请人工逐份核对'}</Typography.Text>
          {group.warnings.map((warning) => <Alert key={warning} type="warning" message={warning} />)}
          {group.candidates.map((candidate) => <Space key={`${candidate.target_type}-${candidate.target_id}`}>
            <Tag color={candidate.recommended ? 'green' : 'default'}>{candidate.recommended ? '优先核对' : '候选'}</Tag>
            <span>{candidate.target_type === 'voucher' ? '凭证' : '报销单'} {candidate.target_id} · {candidate.reasons.join('、')}</span>
            {candidate.target_type === 'voucher' && <Button onClick={() => attachGroup(group, candidate)}>补到凭证</Button>}
          </Space>)}
        </Space>
      </Card>)}
    </Space>
  )
}
