import { useEffect, useState } from 'react'
import { Alert, Button, Card, Col, Form, Input, InputNumber, Modal, Row, Space, Tag, message } from 'antd'
import { http } from '../api'

const fields = [
  { key: 'response_workdays', label: '权利请求答复', unit: '工作日', max: 365, start: '提交申请后，按中国大陆节假日及调休计算' },
  { key: 'business_days', label: '主库及在线附件处理', unit: '天', max: 3650, start: '核实身份及范围后，执行仍需人工确认' },
  { key: 'backup_days', label: '受管备份清除', unit: '天', max: 3650, start: '按备份创建时间清理；申请另行记录清除期限' },
  { key: 'security_log_days', label: '一般登录安全记录留存', unit: '天', max: 3650, start: '限本系统已分类的登录与账套切换记录' },
  { key: 'email_challenge_days', label: '过期邮箱验证记录保留', unit: '天', max: 3650, start: '从验证记录过期时起算' },
] as const

export type RetentionPeriods = Record<typeof fields[number]['key'], number>
type FormValues = RetentionPeriods & { reason: string }

export default function DataRetentionRules({ policy, revision, journalReady, onSaved }: {
  policy: RetentionPeriods & { enabled: boolean }
  revision: number
  journalReady: boolean
  onSaved: () => Promise<void>
}) {
  const [form] = Form.useForm<FormValues>()
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    form.setFieldsValue({ ...policy, reason: '' })
  }, [form, policy, revision])

  async function save(enabled: boolean, changes?: FormValues) {
    setBusy(true)
    try {
      await http.put('/platform/data-lifecycle', {
        ...changes, enabled, expected_revision: revision, confirmed: true,
      })
      await onSaved()
      message.success(changes ? '留存规则已保存' : (enabled ? '定时清理已启用' : '定时清理已暂停'))
    } finally {
      setBusy(false)
    }
  }

  return <Card size="small" title="留存规则设置" extra={
    <Space>
      <Tag color={policy.enabled ? 'green' : 'default'}>{policy.enabled ? '定时清理已启用' : '定时清理已暂停'}</Tag>
      <Button disabled={busy || (!policy.enabled && !journalReady)} onClick={() => Modal.confirm({
        title: policy.enabled ? '暂停定时清理？' : '按已保存的留存规则启用清理？',
        content: policy.enabled ? '停止后续定时清理，已登记的删除指令在恢复时仍须重放。'
          : '后续任务会按已保存规则清理已到期的受管备份、一般安全记录和过期验证记录。',
        onOk: () => save(!policy.enabled),
      })}>{policy.enabled ? '暂停定时清理' : '启用定时清理'}</Button>
    </Space>
  }>
    <Form name="data-retention-rules" form={form} layout="vertical" onFinish={values => Modal.confirm({
      title: '保存留存规则？',
      content: '已生成的个案期限会保留。后续期限按新规则计算；如果定时清理已开启，下一轮将按新期限判断哪些记录已到期。',
      onOk: () => save(policy.enabled, values),
    })}>
      <Alert showIcon type="info" message="保存期限与启用定时清理为两个独立操作"
        description="请核对已发布的隐私政策和适用留存要求。企业账务、支付开票、同意记录及争议保全不纳入这项定时清理。"
        style={{ marginBottom: 16 }} />
      <Row gutter={[16, 0]}>
        {fields.map(field => <Col xs={24} md={12} xl={8} key={field.key}>
          <Form.Item name={field.key} label={`${field.label}（${field.unit}）`} extra={field.start}
            rules={[{ required: true, type: 'integer', min: 1, max: field.max,
              message: `请输入 1–${field.max} 的整数` }]}>
            <InputNumber min={1} max={field.max} precision={0} style={{ width: '100%' }} />
          </Form.Item>
        </Col>)}
      </Row>
      <Form.Item name="reason" label="变更依据" rules={[{ required: true, whitespace: true, min: 8, max: 300 }]}>
        <Input.TextArea rows={2} maxLength={300} showCount />
      </Form.Item>
      <Button type="primary" htmlType="submit" loading={busy}>保存留存规则</Button>
    </Form>
  </Card>
}
