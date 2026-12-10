import { useEffect, useState } from 'react'
import { Alert, Button, Card, Form, Input, InputNumber, Space, Spin, Switch, Table, Typography, message } from 'antd'
import { http } from '../api'

const DEFAULT_URL = 'https://newapi.lsgood.cn:15008/'

type AIConfiguration = {
  base_url: string
  model: string
  enabled: boolean
  has_api_key: boolean
  timeout_seconds: number
}

type AIForm = Pick<AIConfiguration, 'base_url' | 'model' | 'enabled' | 'timeout_seconds'> & { api_key?: string }

export default function AISettings() {
  const [form] = Form.useForm<AIForm>()
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [hasApiKey, setHasApiKey] = useState(false)
  const [evaluating, setEvaluating] = useState(false)
  const [evaluation, setEvaluation] = useState<any>(null)
  const [testMessage, setTestMessage] = useState<{ ok: boolean; message: string } | null>(null)

  async function waitEvaluation(state:any) {
    setEvaluating(true)
    try {
      for(let n=0;state.status==='pending'&&n<160;n++){
        await new Promise(r=>setTimeout(r,2000))
        state=(await http.get('/llm-settings/evaluations/'+state.job_id,{timeout:15000})).data
      }
      if(state.status==='complete')setEvaluation(state.result)
      else message.warning(state.message || '评估仍在后台处理，可稍后重新打开本页查看结果')
    } finally {setEvaluating(false)}
  }

  useEffect(() => {
    http.get<AIConfiguration>('/llm-settings')
      .then(({ data }) => {
        setHasApiKey(data.has_api_key)
        form.setFieldsValue({ base_url: data.base_url || DEFAULT_URL, model: data.model, enabled: data.enabled, timeout_seconds:data.timeout_seconds || 20 })
      })
      .finally(() => setLoading(false))
    http.get('/llm-settings/evaluations/latest').then(({data})=>{
      if(data.status==='complete')setEvaluation(data.result)
      else if(data.status==='pending')void waitEvaluation(data).catch(()=>message.warning('评估仍在后台，可稍后查看结果'))
    }).catch(()=>{})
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
      const { data } = await http.post<{ ok: boolean; message: string }>('/llm-settings/test', {}, {timeout:75000})
      setTestMessage(data)
    } finally {
      setTesting(false)
    }
  }

  if (loading) return <Spin style={{ display: 'block', marginTop: 80 }} />

  return (
    <Card title="AI 模型配置" style={{ maxWidth: 760 }}>
      <Typography.Paragraph type="secondary">为当前账套配置凭证科目建议使用的模型。模型建议须经财务人员核对。</Typography.Paragraph>
      <Form form={form} layout="vertical" initialValues={{ base_url: DEFAULT_URL, enabled: false, timeout_seconds:20 }}>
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
        <Form.Item name="timeout_seconds" label="单次模型请求超时（秒）" rules={[{required:true}]}><InputNumber min={1} max={60}/></Form.Item>
      </Form>
      {testMessage && <Alert style={{ marginBottom: 16 }} type={testMessage.ok ? 'success' : 'error'} showIcon message={testMessage.message} />}
      <Space>
        <Button type="primary" loading={saving} onClick={save}>保存配置</Button>
        <Button loading={testing} onClick={testConnection}>测试已保存的配置</Button>
        <Button aria-label="运行公开案例模型评估" loading={evaluating} onClick={async()=>{
          setEvaluating(true)
          try {
            const state=(await http.post('/llm-settings/evaluations', {}, {timeout:15000})).data
            await waitEvaluation(state)
          }
          catch(e:any) {message.error(e.response?.data?.detail || '模型评估未完成，请核对接口响应')}
          finally {setEvaluating(false)}
        }}>运行公开案例模型评估</Button>
      </Space>
      {evaluating&&<Typography.Paragraph>评估已在后台执行，页面持续读取进度。离开页面不会改动财务账，完成结果可再次打开本页查看。</Typography.Paragraph>}
      {evaluation && <Card title="真实模型建议评估" style={{marginTop:16}}>
        <p>共 {evaluation.total} 例，正确 {evaluation.correct}，错误 {evaluation.incorrect}，弃答 {evaluation.abstained}，调用失败 {evaluation.error}。</p>
        <p>{evaluation.scope}</p>
        <Table rowKey="case_id" size="small" pagination={false} dataSource={evaluation.results} columns={[
          {title:'案例',dataIndex:'case_id'}, {title:'耗时',dataIndex:'latency_ms',render:v=>`${v}毫秒`}, {title:'失败原因与下一步',render:(_,r:any)=>r.diagnostic?.message || '—'}, {title:'标准科目',dataIndex:'expected_account_code'},
          {title:'模型科目',dataIndex:'predicted_account_code'},
          {title:'答案依据',render:(_,r:any)=><a href={r.source_url} target="_blank" rel="noreferrer">{r.answer_kind==='official_worked_example'?'官方原例':'法规推导'}</a>},
          {title:'结果',render:(_,r:any)=>({correct:'正确',incorrect:'错误',abstained:'弃答',error:'调用失败'}[r.status as string] || r.status)},
        ]}/>
      </Card>}
    </Card>
  )
}
