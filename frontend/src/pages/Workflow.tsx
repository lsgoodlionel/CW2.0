import { useEffect, useState, useCallback } from 'react'
import {
  Card, Table, Tag, Button, Space, Modal, Form, Input, Select, Popconfirm,
  message, Alert, Collapse,
} from 'antd'
import { PlusOutlined, DeleteOutlined } from '@ant-design/icons'
import {
  http, WorkflowDef, Employee, ROLE_LABEL, ApproverCheck, APPROVER_TYPE_LABEL, BIZ_TYPE_LABEL,
} from '../api'


export default function Workflow() {
  const [presets,setPresets]=useState<any[]>([])
  const [defs, setDefs] = useState<WorkflowDef[]>([])
  const [employees, setEmployees] = useState<Employee[]>([])
  const [check, setCheck] = useState<ApproverCheck | null>(null)

  const loadDefs = useCallback(() => {
    http.get('/workflow/presets').then(r=>setPresets(r.data.presets))
    http.get<WorkflowDef[]>('/workflow/definitions').then((r) => setDefs(r.data))
    http.get<ApproverCheck>('/workflow/approver-check').then((r) => setCheck(r.data))
  }, [])
  useEffect(() => {
    loadDefs()
    http.get<Employee[]>('/personnel/employees').then((r) => setEmployees(r.data))
  }, [loadDefs])

  return (
    <Card>
      <Alert type="info" showIcon style={{marginBottom:12}} message="系统已预设凭证入账财务审核和大额分级授权" description="普通凭证自动匹配企业信息中的会计主管/审核岗；达到企业大额阈值时另需管理层/股东授权。核对与预设财务审核同人时，经本人明确同意可连续办理，不重复核相同内容。企业自定义流程优先，停用设置不会被覆盖。来源核对记录按单生成，不作为入账模板编辑。"/>
      <Collapse style={{marginBottom:12}} items={[{key:'presets',label:'系统预设流程库（'+presets.length+'类）',children:<Table rowKey="biz_type" size="small" pagination={false} dataSource={presets} columns={[
        {title:'审批事项',dataIndex:'name'},{title:'适用业务与办理方式',dataIndex:'description'},
        {title:'状态',render:(_:unknown,r:any)=>r.per_voucher?'按凭证自动生成并指派':r.enabled?'已启用；企业自定义优先':'企业已停用，系统不覆盖'},
      ]}/>}]} />
      {check && !check.ready && (
        <Alert type="warning" showIcon style={{ marginBottom: 12 }}
          message={check.has_approver ? '部分流程步骤未匹配到审批人' : '经营/大额授权岗位待补；普通财务审核另按会计主管匹配'}
          description={
            <div>
              {!check.has_approver && (
                <p style={{ marginBottom: 6 }}>
                  新建的「费用申请」按<b>部门负责人 → 分管/管理层</b>匹配，「费用报销」按<b>部门负责人 → 财务审核</b>匹配。已有自定义或停用流程保持原设置。
                  (<b>股东高于管理层,同样可审批</b>)。
                  对应管理授权步骤需在<b>人员管理</b>配置有效<b>「管理层」或「股东」</b>任职及账号权限；普通凭证财务审核按企业会计主管/审核岗匹配，不因未设置大额管理岗位一律重复审核。
                </p>
              )}
              {check.problems.map((p) => (
                <div key={p.id}>
                  流程「{p.name}」({p.biz_type_label}):
                  {p.missing_steps.map((s) => `第${s.step_no}步「${s.name}」(${s.approver_type_label})`).join('、')}
                  {' '}未匹配到审批人 — 请在流程设计里指定具体审批人,或到人员管理补充对应职位/员工。
                </div>
              ))}
            </div>
          } />
      )}
      <Design defs={defs} employees={employees} reload={loadDefs} />
    </Card>
  )
}

// ---------------- 流程设计 ----------------
function Design({ defs, employees, reload }: { defs: WorkflowDef[]; employees: Employee[]; reload: () => void }) {
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState<WorkflowDef | null>(null)
  const [form] = Form.useForm()
  const [references,setReferences]=useState<{definition:WorkflowDef;items:any[]}|null>(null)
  const inspectReferences=async(d:WorkflowDef)=>{
    const response=await http.get("/workflow/instances",{params:{definition_id:d.id}})
    setReferences({definition:d,items:response.data})
  }

  const openEdit = (d: WorkflowDef | null) => {
    setEditing(d); form.resetFields()
    if (d) form.setFieldsValue(d)
    else form.setFieldsValue({ biz_type: 'expense', is_active: true, steps: [{ approver_type: 'employee' }] })
    setOpen(true)
  }
  const save = async () => {
    const v = await form.validateFields()
    if (editing) await http.put(`/workflow/definitions/${editing.id}`, v)
    else await http.post('/workflow/definitions', v)
    message.success('流程已保存'); setOpen(false); reload()
  }
  const remove = (id: number) =>
    http.delete(`/workflow/definitions/${id}`).then(() => { message.success('已删除'); reload() })

  const empOpts = employees.map((e) => ({ value: e.id, label: `${e.name}${e.employee_no ? ` (${e.employee_no})` : ''}` }))

  return (
    <>
      <Button type="primary" icon={<PlusOutlined />} style={{ marginBottom: 12 }}
        onClick={() => openEdit(null)}>新建流程</Button>
      <Table rowKey="id" size="small" dataSource={defs.filter(d=>d.biz_type!=='transaction_review' && !d.redundant_system_of)} pagination={false}
        columns={[
          { title: '流程名称', render: (_:unknown,r:WorkflowDef)=><>{r.name}<div><Tag>{r.source_label}</Tag><small>编号 {r.id} · 历史 {r.instance_ids?.length||0} · 进行中 {r.pending_instances||0}</small><Button type="link" size="small" onClick={()=>inspectReferences(r)}>查看精确引用</Button></div></> },
          { title: '业务类型', dataIndex: 'biz_type', width: 110, render: (v: string) => BIZ_TYPE_LABEL[v] || '自定义审批事项' },
          {
            title: '审批步骤', dataIndex: 'steps',
            render: (steps: WorkflowDef['steps']) => (
              <Space wrap size={4}>
                {steps.map((s, i) => (
                  <Tag key={i}>{i + 1}.{s.name || '步骤'}·{s.approver_name || APPROVER_TYPE_LABEL[s.approver_type]}</Tag>
                ))}
              </Space>
            ),
          },
          { title: '状态', dataIndex: 'is_active', width: 70, render: (a: boolean) => a ? <Tag color="green">启用</Tag> : <Tag>停用</Tag> },
          {
            title: '操作', width: 110, render: (_: unknown, r: WorkflowDef) => (
              <Space>
                {r.biz_type==='transaction_review'?<span>按单核对，去审批中心处理</span>:<>
                <a onClick={() => openEdit(r)}>编辑</a>
                <Popconfirm title="删除该流程?" onConfirm={() => remove(r.id)}>
                  <a style={{ color: '#cf1322' }}>删除</a>
                </Popconfirm>
                </>}
              </Space>
            ),
          },
        ]} />

      <Collapse style={{marginTop:16}} items={[{key:'history',label:`按单核对与重复系统记录（${defs.filter(d=>d.biz_type==='transaction_review'||d.redundant_system_of).length}条，保留历史）`,children:<Table rowKey="id" pagination={false} dataSource={defs.filter(d=>d.biz_type==='transaction_review'||d.redundant_system_of)} columns={[
        {title:'记录',render:(_:unknown,r:WorkflowDef)=><>{r.name} · 编号 {r.id}<div>{r.source_label}{r.redundant_system_of?` · 与系统流程 ${r.redundant_system_of} 规则及状态相同`:''}</div></>},
        {title:'步骤与指定人员',render:(_:unknown,r:WorkflowDef)=>r.steps.map(s=>`${s.name} · ${s.approver_name||APPROVER_TYPE_LABEL[s.approver_type]}`).join(' → ')},
        {title:'引用与状态',render:(_:unknown,r:WorkflowDef)=><>{r.instance_ids?.length||0} 个历史实例 · {r.pending_instances||0} 个进行中 · {r.is_active?'启用':'停用'}<div>按单记录的启停不代表共享模板启停</div></>},
        {title:'办理',render:(_:unknown,r:WorkflowDef)=> <Button type="link" onClick={()=>inspectReferences(r)}>查看精确引用</Button>},
      ]}/>}]} />
      <Modal title={`流程定义 #${references?.definition.id} 的精确引用`} open={!!references} onCancel={()=>setReferences(null)} footer={null} width={780}>
        <Alert type="info" message="按实例实际引用的流程定义编号查询，与实例编号是否相同无关；停用流程仍保留历史引用。" />
        <Table rowKey="id" size="small" dataSource={references?.items||[]} columns={[
          {title:'实例编号',dataIndex:'id'},{title:'引用定义编号',dataIndex:'definition_id'},
          {title:'业务类型',dataIndex:'biz_type',render:(v:string)=>BIZ_TYPE_LABEL[v]||'自定义审批事项'},
          {title:'业务编号',dataIndex:'biz_id'},
          {title:'状态',dataIndex:'status',render:(v:string)=>({pending:'审批中',approved:'已通过',rejected:'已驳回',cancelled:'已撤销'}[v]||'待核对')},
        ]}/><a href="/approvals">到审批中心办理业务</a>
      </Modal>
      <Modal title={editing ? '编辑流程' : '新建流程'} open={open} onOk={save}
        onCancel={() => setOpen(false)} okText="保存" width={680}>
        <Form form={form} layout="vertical">
          <Space>
            <Form.Item name="name" label="流程名称" rules={[{ required: true }]}>
              <Input placeholder="如 费用报销审批" style={{ width: 260 }} />
            </Form.Item>
            <Form.Item name="biz_type" label="业务类型" rules={[{ required: true }]}>
              <Select style={{ width: 140 }}
                options={Object.entries(BIZ_TYPE_LABEL).filter(([value])=>!['transaction_review','voucher_counterparty','voucher_revision'].includes(value)).map(([value, label]) => ({ value, label }))} />
            </Form.Item>
          </Space>
          <Form.Item name="note" label="说明"><Input /></Form.Item>
          <div style={{ fontWeight: 600, margin: '8px 0' }}>审批步骤(按顺序)</div>
          <Form.List name="steps">
            {(fields, { add, remove }) => (
              <>
                {fields.map((field, idx) => (
                  <Space key={field.key} align="baseline" style={{ display: 'flex', marginBottom: 8 }}>
                    <span>第{idx + 1}步</span>
                    <Form.Item name={[field.name, 'name']} style={{ marginBottom: 0 }}>
                      <Input placeholder="步骤名(如 经理审批)" style={{ width: 150 }} />
                    </Form.Item>
                    <Form.Item name={[field.name, 'approver_type']} initialValue="employee" style={{ marginBottom: 0 }}>
                      <Select style={{ width: 130 }}
                        options={Object.entries(APPROVER_TYPE_LABEL).map(([value, label]) => ({ value, label }))} />
                    </Form.Item>
                    <Form.Item shouldUpdate style={{ marginBottom: 0 }}>
                      {() => {
                        const t = form.getFieldValue(['steps', field.name, 'approver_type'])
                        if (t === 'employee') return (
                          <Form.Item name={[field.name, 'approver_employee_id']} noStyle>
                            <Select showSearch placeholder="选审批人" style={{ width: 160 }}
                              optionFilterProp="label" options={empOpts} />
                          </Form.Item>
                        )
                        if (t === 'role') return (
                          <Form.Item name={[field.name, 'approver_role']} noStyle initialValue="management">
                            <Select style={{ width: 160 }}
                              options={Object.entries(ROLE_LABEL).map(([value, label]) => ({ value, label }))} />
                          </Form.Item>
                        )
                        return <span style={{ color: '#999', width: 160, display: 'inline-block' }}>系统自动指派</span>
                      }}
                    </Form.Item>
                    <DeleteOutlined style={{ color: '#cf1322' }} onClick={() => remove(field.name)} />
                  </Space>
                ))}
                <Button type="dashed" icon={<PlusOutlined />} onClick={() => add({ approver_type: 'employee' })}>
                  增加审批步骤
                </Button>
              </>
            )}
          </Form.List>
        </Form>
      </Modal>
    </>
  )
}

