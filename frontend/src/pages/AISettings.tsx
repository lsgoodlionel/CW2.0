import { useEffect, useState } from 'react'
import { Alert, Button, Card, Form, Input, Space, Spin, Switch, Typography, message } from 'antd'
import { http } from '../api'

const DEFAULT_URL = 'https://newapi.lsgood.cn:15008/'

type AIConfiguration = {
  base_url: string
  model: string
  enabled: boolean
  has_api_key: boolean
}

type AIForm = Pick<AIConfiguration, 'base_url' | 'model' | 'enabled'> & { api_key?: string }

export default function AISettings() {
  const [form] = Form.useForm<AIForm>()
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [hasApiKey, setHasApiKey] = useState(false)
  const [testMessage, setTestMessage] = useState<{ ok: boolean; message: string } | null>(null)

  useEffect(() => {
    http.get<AIConfiguration>('/llm-settings')
      .then(({ data }) => {
        setHasApiKey(data.has_api_key)
        form.setFieldsValue({ base_url: data.base_url || DEFAULT_URL, model: data.model, enabled: data.enabled })
      })
      .finally(() => setLoading(false))
  }, [form])

  const save = async () => {
    const values = await form.validateFields()
    setSaving(true)
    try {
      const { data } = await http.put<AIConfiguration>('/llm-settings', values)
      setHasApiKey(data.has_api_key)
      form.setFieldValue('api_key', '')
      setTestMessage(null)
      message.success('模型配置已保存')
    } finally {
      setSaving(false)
    }
  }

  const testConnection = async () => {
    setTesting(true)
    try {
      const { data } = await http.post<{ ok: boolean; message: string }>('/llm-settings/test')
      setTestMessage(data)
    } finally {
      setTesting(false)
    }
  }

  if (loading) return <Spin style={{ display: 'block', marginTop: 80 }} />

  return (
    <Card title="AI 模型配置" style={{ maxWidth: 760 }}>
      <Typography.Paragraph type="secondary">为当前账套配置凭证科目建议使用的模型。模型建议须经财务人员核对。</Typography.Paragraph>
      <Form form={form} layout="vertical" initialValues={{ base_url: DEFAULT_URL, enabled: false }}>
        <Form.Item name="enabled" label="启用模型建议" valuePropName="checked">
          <Switch checkedChildren="已启用" unCheckedChildren="未启用" />
        </Form.Item>
        <Form.Item name="base_url" label="API 地址" rules={[{ required: true, message: '请输入 API 地址' }, { type: 'url', message: '请输入完整的 http 或 https 地址' }]}>
          <Input placeholder={DEFAULT_URL} autoComplete="off" />
        </Form.Item>
        <Form.Item name="model" label="模型名称" rules={[{ required: true, message: '请输入模型名称' }]}>
          <Input placeholder="例如 qwen3.5:27b" autoComplete="off" />
        </Form.Item>
        <Form.Item name="api_key" label={`API 密钥${hasApiKey ? '（已保存，留空则保持现有密钥）' : ''}`}>
          <Input.Password placeholder={hasApiKey ? '输入新密钥以替换' : '请输入 API 密钥'} autoComplete="new-password" />
        </Form.Item>
      </Form>
      {testMessage && <Alert style={{ marginBottom: 16 }} type={testMessage.ok ? 'success' : 'error'} showIcon message={testMessage.message} />}
      <Space>
        <Button type="primary" loading={saving} onClick={save}>保存配置</Button>
        <Button loading={testing} onClick={testConnection}>测试已保存的配置</Button>
      </Space>
    </Card>
  )
}
