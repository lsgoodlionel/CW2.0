import { useEffect, useState, useCallback } from 'react'
import {
  Card, Tabs, Table, Tag, Button, Space, Modal, Form, Input, Select, Popconfirm,
  message, Checkbox, Switch,
} from 'antd'
import { Link, useSearchParams } from 'react-router-dom'
import { PlusOutlined, ThunderboltOutlined } from '@ant-design/icons'
import {
  http, Employee, OrgUnit, ROLE_LABEL,
  AuthPreset, PermissionModule, Role, UserRow,
} from '../api'

type Job = Pick<Role, 'name' | 'note' | 'perms'>
function useJobs() {
  const [jobs, setJobs] = useState<Job[]>([])
  useEffect(() => { http.get<Job[]>('/roles/templates').then(r => setJobs(r.data)) }, [])
  return jobs
}

function expanded(perms: string[], catalog: PermissionModule[]) {
  return new Set(perms.flatMap(p => p.endsWith(':*')
    ? catalog.find(m => m.module === p.split(':')[0])?.actions.map(a => p.replace('*', a.action)) ?? [p]
    : [p]))
}

export default function Users() {
  const [params, setParams] = useSearchParams()
  return (
    <Card>
      <Tabs destroyInactiveTabPane activeKey={params.get("tab") || "users"} onChange={tab => setParams({ tab })} items={[
        { key: 'users', label: '用户管理', children: <UserTab /> },
        { key: 'roles', label: '角色与权限', children: <RoleTab /> },
        { key: 'presets', label: '授权预设', children: <PresetTab /> },
      ]} />
    </Card>
  )
}

function UserTab() {
  const [saas,setSaas]=useState(false)
  useEffect(()=>{http.get('/auth/me').then(r=>setSaas(!!r.data.is_saas))},[])
  const [users, setUsers] = useState<UserRow[]>([])
  const [roles, setRoles] = useState<Role[]>([])
  const [employees, setEmployees] = useState<Employee[]>([])
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState<UserRow | null>(null)
  const [form] = Form.useForm()
  const [pwOpen, setPwOpen] = useState<UserRow | null>(null)
  const [pwForm] = Form.useForm()
  const jobs = useJobs()
  const [catalog, setCatalog] = useState<PermissionModule[]>([])
  const jobName = Form.useWatch('job_name', form)
  const job = jobs.find(j => j.name === jobName)
  const selected: number[] = Form.useWatch('role_ids', form) ?? []
  const admin = editing?.is_tenant_admin || editing?.is_super_admin

  const employeeId = Form.useWatch('employee_id', form)
  const [revision, refresh] = useState(0)
  const [advice, setAdvice] = useState<{ employee: number; ids: number[]; adopted?: boolean; failed?: boolean }>()
  useEffect(() => {
    setAdvice(undefined)
    if (!open || admin || !employeeId) return
    let current = true
    Promise.all([
      http.get<{ role_ids: number[] }>('/auth-presets/resolve', { params: { employee_id: employeeId } }),
      http.get<Role[]>('/roles'),
    ]).then(([response, available]) => {
      if (!current) return
      const ids = response.data.role_ids
      setRoles(available.data)
      setAdvice({ employee: employeeId, ids, failed: ids.some(id => !available.data.some(r => r.id === id)) })
    }).catch(() => { if (current) setAdvice({ employee: employeeId, ids: [], failed: true }) })
    return () => { current = false }
  }, [open, employeeId, admin, revision])
  const suggestion = employeeId === advice?.employee ? advice : undefined
  const adopted = suggestion?.adopted ? suggestion.ids : []
  const combined = expanded([...roles.filter(r => selected.includes(r.id) || adopted.includes(r.id)).flatMap(r => r.perms),
    ...(job?.perms ?? [])], catalog)

  const load = useCallback(() => {
    http.get<PermissionModule[]>('/auth/permission-catalog').then(r => setCatalog(r.data))
    http.get<UserRow[]>('/users').then((r) => setUsers(r.data))
    http.get<Role[]>('/roles').then((r) => setRoles(r.data))
    http.get<Employee[]>('/personnel/employees').then((r) => setEmployees(r.data))
  }, [])
  useEffect(() => { load() }, [load])

  const openEdit = (u: UserRow | null) => {
    http.get<Role[]>('/roles').then((r) => setRoles(r.data))  // 同步最新角色
    setEditing(u); form.resetFields()
    if (u) form.setFieldsValue(u)
    else form.setFieldsValue({ role_ids: [] })
    setOpen(true)
  }
  const save = async () => {
    const v = await form.validateFields()
    v.preset_role_ids = suggestion?.employee === v.employee_id ? adopted : []
    if (editing) await http.put(`/users/${editing.id}`, editing.profile_locked
      ? { role_ids: v.role_ids, preset_role_ids: v.preset_role_ids, job_name: v.job_name } : { ...v, employee_id: v.employee_id ?? null })
    else if(saas){await http.post('/company/members/invite',{email:v.email,is_tenant_admin:!!v.is_tenant_admin,job_name:v.job_name,role_ids:[...new Set([...v.role_ids,...v.preset_role_ids])]});message.info('邀请已进入邮件队列；本人验证后生效，任职姓名可在入职后关联')}
    else await http.post('/users', v)
    message.success('已保存'); setOpen(false); load()
  }
  const remove = (id: number) =>
    http.delete(`/users/${id}`).then(() => { message.success('已删除'); load() })
  const resetPw = async () => {
    const v = await pwForm.validateFields()
    await http.post(`/users/${pwOpen!.id}/reset-password`, v)
    message.success('密码已重置'); setPwOpen(null)
  }

  const columns = [
    { title: '用户名', dataIndex: 'username', width: 130 },
    { title: '姓名', dataIndex: 'display_name', width: 120, render: (v: string) => v || '-' },
    { title: '角色', dataIndex: 'role_names', render: (v: string[], r: UserRow) => (r.is_tenant_admin || r.is_super_admin) ? <Tag color="gold">{r.is_super_admin ? "系统管理员" : "租户管理员"}</Tag> : v.map((n) => <Tag key={n}>{n}</Tag>) },
    { title: '状态', dataIndex: 'is_active', width: 80, render: (a: boolean) => a ? <Tag color="green">启用</Tag> : <Tag>停用</Tag> },
    {
      title: '操作', width: 180, render: (_: unknown, r: UserRow) => (
        <Space>
          {saas && r.profile_locked ? <Tag>管理员身份</Tag> : <a onClick={() => openEdit(r)}>编辑</a>}
          {saas ? <Tag>本人邮箱重设密码</Tag> : r.profile_locked ? <Tag>资料受保护</Tag> : <a onClick={() => { setPwOpen(r); pwForm.resetFields() }}>重置密码</a>}
          {!r.profile_locked && r.username !== 'admin' && (
            <Popconfirm title="删除该用户?" onConfirm={() => remove(r.id)}>
              <a style={{ color: '#cf1322' }}>删除</a>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ]

  return (
    <>
      <Button type="primary" icon={<PlusOutlined />} style={{ marginBottom: 12 }} onClick={() => openEdit(null)}>{saas?'邀请成员':'新建用户'}</Button>
      <Table rowKey="id" size="small" columns={columns} dataSource={users} pagination={false} />

      <Modal title={editing ? '编辑用户' : saas?'邮箱邀请成员':'新建用户'} open={open} onOk={save} onCancel={() => setOpen(false)} okText="保存">
        <Form form={form} layout="vertical">
          {!editing && saas && <><Form.Item name="email" label="成员邮箱" rules={[{required:true,type:'email'}]}><Input /></Form.Item><Form.Item name="is_tenant_admin" label="授予本企业管理员" valuePropName="checked"><Switch /></Form.Item></>}
          {!editing && !saas && <>
            <Form.Item name="username" label="用户名" rules={[{ required: true, min: 2 }]}><Input /></Form.Item>
            <Form.Item name="password" label="初始密码" rules={[{ required: true, min: 6 }]}><Input.Password /></Form.Item>
          </>}
          {(!saas || editing) && <Form.Item name="display_name" label="姓名"><Input disabled={editing?.profile_locked} /></Form.Item>}
          <Form.Item name="employee_id" label="关联员工">
            <Select disabled={editing?.profile_locked} allowClear showSearch optionFilterProp="label"
              options={employees.map((e) => ({ value: e.id, label: e.name }))} />
          </Form.Item>
          {editing?.profile_locked && <p>企业管理员不能作为下级成员编辑；本人可维护登录邮箱和口令，特殊恢复由平台审计办理。</p>}
          {admin ? <p>管理员已拥有全部权限。</p> : <>
          <Form.Item name="job_name" label="快捷岗位" extra={job?.note ?? '保存时创建或复用当前账套角色，权限与下方角色叠加。'}>
            <Select allowClear placeholder="可选岗位" options={jobs.map(j => ({ value: j.name, label: j.name }))} />
          </Form.Item>
          {employeeId && <Form.Item label="部门与职位建议">
            {!suggestion ? '查询中…' : suggestion.failed ? '无法读取最新预设' : !suggestion.ids.length
              ? '暂无匹配预设' : <>
                {suggestion.ids.map(id => <Tag key={id} color={suggestion.adopted ? 'green' : undefined}>
                  {roles.find(r => r.id === id)?.name}
                </Tag>)}
                <Button size="small" icon={<ThunderboltOutlined />}
                  onClick={() => setAdvice({ ...suggestion, adopted: !suggestion.adopted })}>
                  {suggestion.adopted ? '取消追加' : '追加建议角色'}
                </Button>
              </>}
            <Button type="link" size="small" onClick={() => refresh(n => n + 1)}>刷新建议</Button>
            <div>切换员工或刷新后需重新采用建议，已有角色和手动选择保持不变。</div>
          </Form.Item>}
          <Form.Item name="role_ids" label="已有与手选角色（可多选）">
            <Select mode="multiple" options={roles.map((r) => ({ value: r.id, label: r.name }))} />
          </Form.Item>
          <p>保存后权限（按账套模块授权，可涉及其他员工资料和单据）</p>
          {['create', 'edit', 'delete'].some(a => combined.has('user:' + a)) &&
            <p style={{ color: '#ad4e00' }}>用户管理写权限可影响账号或角色授权，请仅授予可信人员。</p>}
          {!combined.size && <Tag>未分配角色权限</Tag>}
          {catalog.map(m => {
            const enabled = m.actions.filter(a => combined.has(`${m.module}:${a.action}`))
            const sensitive = ['user', 'data'].includes(m.module) || enabled.some(a => ['direct', 'approve', 'delete'].includes(a.action))
            return enabled.length ? <Tag key={m.module} color={sensitive ? 'orange' : 'blue'} style={{ marginBottom: 6 }}>
              {m.label} · {enabled.map(a => a.label).join(' / ')}
            </Tag> : null
          })}
          </>}
          {editing && <Form.Item name="is_active" label="启用" valuePropName="checked"><Switch disabled={editing.profile_locked || editing.username === "admin"} /></Form.Item>}
        </Form>
      </Modal>

      <Modal title={`重置密码 — ${pwOpen?.username}`} open={Boolean(pwOpen)} onOk={resetPw} onCancel={() => setPwOpen(null)} okText="重置">
        <Form form={pwForm} layout="vertical">
          <Form.Item name="new_password" label="新密码" rules={[{ required: true, min: 6 }]}><Input.Password /></Form.Item>
        </Form>
      </Modal>
    </>
  )
}

function RoleTab() {
  const jobs = useJobs()
  const [roles, setRoles] = useState<Role[]>([])
  const [catalog, setCatalog] = useState<PermissionModule[]>([])
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState<Role | null>(null)
  const [form] = Form.useForm()
  const [perms, setPerms] = useState<Set<string>>(new Set())

  const load = useCallback(() => {
    http.get<Role[]>('/roles').then((r) => setRoles(r.data))
    http.get<PermissionModule[]>('/auth/permission-catalog').then((r) => setCatalog(r.data))
  }, [])
  useEffect(() => { load() }, [load])

  const openEdit = (r: Role | null) => {
    setEditing(r); form.resetFields()
    if (r) { form.setFieldsValue(r); setPerms(expanded(r.perms, catalog)) }
    else setPerms(new Set())
    setOpen(true)
  }
  const toggle = (perm: string, checked: boolean) => {
    setPerms((prev) => { const n = new Set(prev); checked ? n.add(perm) : n.delete(perm); return n })
  }
  const toggleModule = (m: PermissionModule, checked: boolean) => {
    setPerms((prev) => {
      const n = new Set(prev)
      m.actions.forEach((a) => { const p = `${m.module}:${a.action}`; checked ? n.add(p) : n.delete(p) })
      return n
    })
  }
  const save = async () => {
    const v = await form.validateFields()
    const body = { ...v, perms: Array.from(perms) }
    if (editing) await http.put(`/roles/${editing.id}`, body)
    else await http.post('/roles', body)
    message.success('已保存'); setOpen(false); load()
  }
  const remove = (id: number) =>
    http.delete(`/roles/${id}`).then(() => { message.success('已删除'); load() })

  return (
    <>
      <Button type="primary" icon={<PlusOutlined />} style={{ marginBottom: 12 }} onClick={() => openEdit(null)}>新建角色</Button>
      <Table rowKey="id" size="small" pagination={false} dataSource={roles}
        columns={[
          { title: '角色', dataIndex: 'name', width: 150 },
          { title: '说明', dataIndex: 'note', ellipsis: true },
          { title: '权限数', dataIndex: 'perms', width: 90, render: (p: string[]) => <Tag color="blue">{p.length}</Tag> },
          {
            title: '操作', width: 120, render: (_: unknown, r: Role) => (
              <Space>
                <a onClick={() => openEdit(r)}>编辑</a>
                <Popconfirm title="删除该角色?" onConfirm={() => remove(r.id)}>
                  <a style={{ color: '#cf1322' }}>删除</a>
                </Popconfirm>
              </Space>
            ),
          },
        ]} />

      <Modal title={editing ? '编辑角色' : '新建角色'} open={open} onOk={save} onCancel={() => setOpen(false)} okText="保存" width={640}>
        <Form form={form} layout="vertical">
          {!editing && <Form.Item label="从岗位模板填写">
            <Select<string> key={String(open)} placeholder="选择后可改名、调整权限，也可直接手动填写"
              options={jobs.map(j => ({ value: j.name, label: j.name + ' · ' + j.note }))}
              onChange={(name: string) => {
                const j = jobs.find(job => job.name === name)!
                form.setFieldsValue({ name: roles.some(r => r.name === name) ? name + '（自定义）' : name, note: j.note })
                setPerms(new Set(j.perms))
              }} />
          </Form.Item>}
          <Form.Item name="name" label="角色名称" rules={[{ required: true }]}><Input /></Form.Item>
          <Form.Item name="note" label="说明"><Input /></Form.Item>
        </Form>
        <div style={{ fontWeight: 600, marginBottom: 8 }}>权限设置(勾选允许的操作)</div>
        {catalog.map((m) => {
          const allChecked = m.actions.every((a) => perms.has(`${m.module}:${a.action}`))
          return (
            <div key={m.module} style={{ borderBottom: '1px solid #f0f0f0', padding: '6px 0' }}>
              <Checkbox checked={allChecked} onChange={(e) => toggleModule(m, e.target.checked)}>
                <b>{m.label}</b>
              </Checkbox>
              <span style={{ marginLeft: 16 }}>
                {m.actions.map((a) => {
                  const p = `${m.module}:${a.action}`
                  return (
                    <Checkbox key={p} checked={perms.has(p)} onChange={(e) => toggle(p, e.target.checked)}
                      style={{ marginLeft: 8 }}>{a.label}</Checkbox>
                  )
                })}
              </span>
            </div>
          )
        })}
      </Modal>
    </>
  )
}

interface OrganizationPlan {
  industry: string; standard: string; revision: string; configured: boolean
  rows: { job: string; department: string; position: string; role_type: string; note: string; state: string; recommended: boolean }[]
}

function OrganizationGuide({ onSaved }: { onSaved: () => void }) {
  const [plan, setPlan] = useState<OrganizationPlan>()
  const [selected, setSelected] = useState<string[]>([])
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const load = useCallback(async () => {
    const { data } = await http.get<OrganizationPlan>('/auth-presets/organization-plan')
    setPlan(data)
    setSelected(data.rows.filter(r => r.recommended && r.state === '可套用').map(r => r.job))
  }, [])
  useEffect(() => { void load() }, [load])
  const available = plan?.rows.filter(row => row.state === '可套用') ?? []
  const apply = async () => {
    if (!plan || !selected.length) return
    setBusy(true)
    try {
      const { data } = await http.post('/auth-presets/organization-plan', { revision: plan.revision, jobs: selected })
      message.success(`已新增 ${data.created} 条岗位预设，用户现有授权未变`)
      setOpen(false); onSaved(); await load()
    } finally { setBusy(false) }
  }
  return <Card size="small" title="按企业信息准备部门和岗位" style={{ marginBottom: 12 }}>
    <Space wrap>
      <span>{plan ? `${plan.industry} · ${plan.standard || '待设置准则'}` : '读取企业配置…'}</span>
      <Link to="/settings/registration">企业信息</Link>
      <Button disabled={!plan?.configured} onClick={async () => { await load(); setOpen(true) }}>查看推荐并套用</Button>
      <Link to="/personnel">维护部门和员工任职</Link>
    </Space>
    <p>保存所属行业后可直接套用推荐岗位，也可一次选中全部可用岗位。套用后可在人员管理中安排任职。</p>
    <Modal width={820} title="选择要建立的岗位预设" open={open} onCancel={() => setOpen(false)} onOk={apply}
      confirmLoading={busy} okText={`确认套用 ${selected.length} 项`} okButtonProps={{ disabled: !selected.length }}>
      <Space wrap style={{ marginBottom: 8 }}>
        <Button onClick={() => setSelected(available.map(r => r.job))} disabled={!available.length}>
          全选可套用岗位（{available.length}）
        </Button>
        <Button onClick={() => setSelected(available.filter(r => r.recommended).map(r => r.job))}>仅选推荐岗位</Button>
        <Button onClick={load}>刷新企业方案</Button>
      </Space>
      <Table rowKey="job" size="small" pagination={false} dataSource={plan?.rows}
        rowSelection={{ selectedRowKeys: selected, onChange: keys => setSelected(keys.map(String)),
          getCheckboxProps: r => ({ disabled: r.state !== '可套用' }) }}
        columns={[{ title: '部门', dataIndex: 'department' }, { title: '职位／角色', dataIndex: 'job' },
          { title: '职位类别', dataIndex: 'role_type', render: (k: string) => ROLE_LABEL[k] },
          { title: '职责', dataIndex: 'note' }, { title: '状态', dataIndex: 'state' }]} />
    </Modal>
  </Card>
}

function PresetTab() {
  const [presets, setPresets] = useState<AuthPreset[]>([])
  const [roles, setRoles] = useState<Role[]>([])
  const [units, setUnits] = useState<OrgUnit[]>([])
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState<AuthPreset | null>(null)
  const [form] = Form.useForm()

  const load = useCallback(() => {
    http.get<AuthPreset[]>('/auth-presets').then((r) => setPresets(r.data))
    http.get<Role[]>('/roles').then((r) => setRoles(r.data))
    http.get<OrgUnit[]>('/personnel/org-units').then((r) => setUnits(r.data))
  }, [])
  useEffect(() => { load() }, [load])

  const openEdit = (p: AuthPreset | null) => {
    http.get<Role[]>('/roles').then((r) => setRoles(r.data))  // 同步最新角色
    setEditing(p); form.resetFields()
    if (p) form.setFieldsValue(p)
    setOpen(true)
  }
  const save = async () => {
    const v = await form.validateFields()
    if (editing) await http.put(`/auth-presets/${editing.id}`, v)
    else await http.post('/auth-presets', v)
    message.success('已保存'); setOpen(false); load()
  }
  const remove = (id: number) =>
    http.delete(`/auth-presets/${id}`).then(() => { message.success('已删除'); load() })
  const apply = () =>
    http.post('/auth-presets/apply').then((r) => {
      message.success(`已按预设更新 ${r.data.updated} / ${r.data.total} 个用户的角色`)
    })

  const roleTypeOpts = [{ value: '', label: '全部职位' },
    ...Object.entries(ROLE_LABEL).map(([value, label]) => ({ value, label }))]

  return (
    <>
      <OrganizationGuide onSaved={load} />
      <Space style={{ marginBottom: 12 }}>
        <Button type="primary" icon={<PlusOutlined />} onClick={() => openEdit(null)}>新建预设</Button>
        <Popconfirm title="将按预设覆盖所有关联员工用户的角色,确认?" onConfirm={apply}>
          <Button icon={<ThunderboltOutlined />}>批量应用到用户</Button>
        </Popconfirm>
      </Space>
      <p style={{ color: '#888' }}>任职匹配时显示建议。只有手动采用并保存、或明确批量应用后才授予角色。</p>
      <Table rowKey="id" size="small" pagination={false} dataSource={presets}
        columns={[
          { title: '部门', dataIndex: 'org_unit_name', render: (v: string) => <Tag>{v}</Tag> },
          { title: '员工职位角色', dataIndex: 'emp_role_label', render: (v: string) => <Tag color="blue">{v}</Tag> },
          { title: '具体职位', dataIndex: 'position', render: (v: string) => v || '不限' },
          { title: '授予系统角色', dataIndex: 'role_name', render: (v: string) => <Tag color="green">{v}</Tag> },
          { title: '说明', dataIndex: 'note', ellipsis: true, render: (v: string) => v || '-' },
          {
            title: '操作', width: 110, render: (_: unknown, r: AuthPreset) => (
              <Space>
                <a onClick={() => openEdit(r)}>编辑</a>
                <Popconfirm title="删除该预设?" onConfirm={() => remove(r.id)}>
                  <a style={{ color: '#cf1322' }}>删除</a>
                </Popconfirm>
              </Space>
            ),
          },
        ]} />

      <Modal title={editing ? '编辑授权预设' : '新建授权预设'} open={open} onOk={save} onCancel={() => setOpen(false)} okText="保存">
        <Form form={form} layout="vertical">
          <Form.Item name="org_unit_id" label="部门(留空=全部部门)">
            <Select allowClear options={units.map((u) => ({ value: u.id, label: u.name }))} />
          </Form.Item>
          <Form.Item name="emp_role_type" label="员工职位角色" initialValue="">
            <Select options={roleTypeOpts} />
          </Form.Item>
          <Form.Item name="position" label="具体职位（留空匹配该类别所有职位）"><Input maxLength={60} /></Form.Item>
          <Form.Item name="role_id" label="授予系统角色" rules={[{ required: true }]}>
            <Select options={roles.map((r) => ({ value: r.id, label: r.name }))} />
          </Form.Item>
          <Form.Item name="note" label="说明"><Input /></Form.Item>
        </Form>
      </Modal>
    </>
  )
}
