import { useEffect, useState } from 'react'
import { Alert, Button, Card, Collapse, List, Space, Spin, Tag, Typography } from 'antd'
import { http } from '../api'

type DocumentPerspective = {
  document_id: number
  trade_role: string
  trade_label: string
  cash_direction: string
  cash_label: string
  counterparty_name?: string | null
  category: string
  category_label: string
  basis: string[]
  issues: string[]
  blocking: boolean
  next_step: string
}

type Perspective = {
  documents: DocumentPerspective[]
  issues: string[]
  blocking: boolean
  sources?: {title:string;url:string}[]
}

export default function TransactionPerspective({ ids, revision, names }: {
  ids: number[]
  revision: number
  names: Record<number, string>
}) {
  const [data, setData] = useState<Perspective>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const key = ids.join(',')

  useEffect(() => {
    const controller = new AbortController()
    setData(undefined)
    setError('')
    if (!key) {
      setLoading(false)
      return () => controller.abort()
    }
    setLoading(true)
    http.post<Perspective>('/intake/groups/perspective', {
      document_ids: key.split(',').map(Number),
    }, { signal: controller.signal }).then(({ data: result }) => {
      if (controller.signal.aborted) return
      if (!Array.isArray(result?.documents) || !Array.isArray(result?.issues)) {
        setError('交易关系分析结果不完整，请重试。')
        return
      }
      setData(result)
    }).catch((err: any) => {
      if (!controller.signal.aborted) {
        const detail = err.response?.data?.detail
        setError(typeof detail === 'string' ? detail : '交易关系暂时无法读取，请稍后重试。')
      }
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false)
    })
    return () => controller.abort()
  }, [key, revision, reload])

  if (!key) return null
  return <Card size="small" title="本企业交易角色与处理依据">
    <Space direction="vertical" style={{ width: '100%' }}>
      <Typography.Text type="secondary">按当前企业信息核对购销与收付主体。收款不直接等于收入，付款不直接等于费用；依据不足时先补证。</Typography.Text>
      {loading && <Spin size="small" tip="正在核对交易关系"><div style={{ minHeight: 30 }} /></Spin>}
      {error && <Alert type="warning" showIcon message={error}
        action={<Button size="small" onClick={() => setReload(v => v + 1)}>重试</Button>} />}
      {!!data?.issues.length && <Alert showIcon type={data.blocking ? 'warning' : 'info'}
        message={data.blocking ? '存在需要先核对的交易关系' : '交易关系核对提示'}
        description={data.issues.join('；')} />}
      {data && <List size="small" pagination={data.documents.length > 5 ? { pageSize: 5, size: 'small' } : false}
        dataSource={data.documents} renderItem={item => <List.Item>
          <Space direction="vertical" size={6} style={{ width: '100%' }}>
            <Typography.Text strong>{names[item.document_id] || `原件 #${item.document_id}`}</Typography.Text>
            <Space wrap size={[4, 6]}>
              <Tag color={item.blocking ? 'orange' : 'blue'}>{item.trade_label || '交易身份待核对'}</Tag>
              <Tag>{item.cash_label || '收付方向待核对'}</Tag>
              <Tag>{item.category_label || '业务性质待核对'}</Tag>
            </Space>
            {item.counterparty_name && <span>交易对方：{item.counterparty_name}</span>}
            {item.next_step && <Typography.Text>{item.next_step}</Typography.Text>}
            {!!item.issues?.length && <Typography.Text type="warning">{item.issues.join('；')}</Typography.Text>}
            {!!item.basis?.length && <Collapse size="small" style={{ width: '100%' }} items={[{
              key: 'basis', label: '查看判定依据', children: <List size="small" split={false}
                dataSource={item.basis} renderItem={basis => <List.Item>{basis}</List.Item>} />,
            }]} />}
          </Space>
        </List.Item>} />}
      {!!data?.sources?.length && <Space wrap size="small">
        <Typography.Text type="secondary">规则依据</Typography.Text>
        {data.sources.map(source=><Typography.Link key={source.url} href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</Typography.Link>)}
      </Space>}
    </Space>
  </Card>
}
