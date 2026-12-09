import { useCallback, useEffect, useState, useRef } from 'react'
import {
  Card, Tabs, Table, Tag, Button, Space, Modal, Form, Input, Select, Popconfirm,
  message, Switch, Empty, DatePicker, InputNumber, Alert, Collapse,
} from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { http } from '../api'
import PlatformPayments from './PlatformPayments'
import {useSearchParams} from 'react-router-dom'

// 平台管理返回结构(本地 interface,后端契约见页面头部说明,不改生成文件)
interface PlatformTenant {
  id: number
  name: string
  code: string
  is_active: boolean
  note: string
  created_at: string | null
  member_count: number
  // 订阅字段
  plan: string
  status: string
  expires_at: string // ISO 日期 "YYYY-MM-DD",""=不限
  max_users: number // 0=不限
}

// 订阅状态 → Tag 颜色映射(表现层)
const STATUS_COLOR: Record<string, string> = {
  active: 'green',
  trial: 'blue',
  expired: 'red',
  suspended: 'default',
}

// 订阅状态可选项
const STATUS_OPTIONS = [
  { value: 'trial', label: '试用' },
  { value: 'active', label: '正式' },
  { value: 'expired', label: '已过期' },
  { value: 'suspended', label: '已暂停' },
]

interface PlatformMember {
  id: number
  user_id: number
  username: string
  display_name: string
  is_tenant_admin: boolean
}

// 超级管理员列表项(后端 /platform/users 契约,本地 interface)
interface PlatformUser {
  id: number
  username: string
  display_name: string
  is_super_admin: boolean
  is_active: boolean
  tenants: string[]
}

// 新建租户表单(可选同时创建租户管理员)
interface TenantFormValues {
  name: string
  code?: string
  note?: string
  plan?: string
  admin_username?: string
  admin_password?: string
  admin_display_name?: string
}

interface TenantEditFormValues {
  name: string
  note?: string
  plan?: string
  status?: string
  expires_at?: dayjs.Dayjs | null
  max_users?: number
}

interface MemberFormValues {
  username: string
  display_name?: string
  password?: string
  is_tenant_admin?: boolean
}

export default function PlatformAdmin() {
  // 「管理成员」跳转:由租户页签写入,成员页签据此预选租户
  const [query,setQuery]=useSearchParams()
  const activeTab=['tenants','members','super-admins','plans','payments'].includes(query.get('tab') || '') ? query.get('tab')! : 'tenants'
  const setActiveTab=useCallback((key:string)=>setQuery(previous=>{const next=new URLSearchParams(previous);next.set('tab',key);return next}),[setQuery])
  const [tenants, setTenants] = useState<PlatformTenant[]>([])
  const [plans, setPlans] = useState<PlatformPlan[]>([])
  const load = useCallback(async () => {
    const [t, p] = await Promise.all([http.get<PlatformTenant[]>('/platform/tenants'), http.get<PlatformPlan[]>('/platform/plans')])
    setTenants(t.data); setPlans(p.data)
  }, [])
  useEffect(() => { void load() }, [load])
  const [focusTenantId, setFocusTenantId] = useState<number | null>(null)

  const manageMembers = useCallback((tenantId: number) => {
    setFocusTenantId(tenantId)
    setActiveTab('members')
  }, [setActiveTab])

  return (
    <Card>
      <Alert type="info" showIcon message="平台超级管理员是最高管理者；当前业务数据始终属于右上角所选租户。" description="平台管理跨租户维护开通、成员及套餐；租户管理员只管理本企业；普通成员按本租户角色授权。切换业务租户请使用右上角“切换租户”。" style={{ marginBottom: 12 }} />
      <Collapse style={{ marginBottom: 12 }} items={[{ key: 'guide', label: '身份、隶属及数据权限说明', children: <>
        <p>平台超级管理员：全局账号身份，管理全部租户、套餐和超管授权；可显式切换至任意租户处理业务，业务列表不混合多个租户。</p>
        <p>租户管理员：成员关系上的身份，仅在该租户全权；无权进入平台或授予平台超管。普通成员：由该租户“用户与权限”配置岗位角色。</p>
        <p>一个账号可关联多个租户，在每个租户可有不同身份和角色；身份随租户切换重新计算。平台超管无需隶属租户即可管理平台，参与企业任职时可另加成员关系。</p>
        <p>开通顺序：新建租户 → 创建或关联管理员 → 设置套餐与支付通道 → 租户管理员在“套餐与支付”购买/续费。仅已启用、有月/年周期及正数价格的套餐可在线付款；不开通自动续扣，不自动开票。</p>
      </> }]} />
      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={[
          { key: 'tenants', label: '租户管理', children: <TenantTab tenants={tenants} plans={plans} reload={load} onManageMembers={manageMembers} /> },
          { key: 'members', label: '成员管理', children: <MemberTab tenants={tenants} focusTenantId={focusTenantId} reload={load} /> },
          { key: 'super-admins', label: '全局用户与超级管理员', children: <SuperAdminTab /> },
          { key: 'plans', label: '套餐设置', children: <PlanTab plans={plans} reload={load} /> },
          { key: 'payments', label: '支付管理', children: <PlatformPayments /> },
        ]}
      />
    </Card>
  )
}

interface TenantTabProps {
  tenants: PlatformTenant[]
  plans: PlatformPlan[]
  reload: () => Promise<void>
  onManageMembers: (tenantId: number) => void
}

function TenantTab({ onManageMembers, tenants, plans, reload: load }: TenantTabProps) {
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState<PlatformTenant | null>(null)
  const [form] = Form.useForm<TenantFormValues>()
  const [editForm] = Form.useForm<TenantEditFormValues>()


  const openCreate = () => { form.resetFields(); form.setFieldValue("plan", "standard"); setOpen(true) }
  const create = async () => {
    const values = await form.validateFields()
    await http.post<PlatformTenant>('/platform/tenants', values)
    message.success('租户已创建')
    setOpen(false); load()
  }

  const openEdit = (tenant: PlatformTenant) => {
    setEditing(tenant)
    editForm.resetFields()
    editForm.setFieldsValue({
      name: tenant.name,
      note: tenant.note,
      plan: tenant.plan,
      status: tenant.status,
      expires_at: tenant.expires_at ? dayjs(tenant.expires_at) : null,
      max_users: tenant.max_users,
    })
  }
  const saveEdit = async () => {
    const values = await editForm.validateFields()
    const payload = {
      ...values,
      // DatePicker 清空表示不限,提交空字符串;否则转 ISO 日期字符串
      expires_at: values.expires_at ? values.expires_at.format('YYYY-MM-DD') : '',
    }
    await http.put<PlatformTenant>(`/platform/tenants/${editing!.id}`, payload)
    message.success('已保存'); setEditing(null); load()
  }

  const toggleActive = async (tenant: PlatformTenant) => {
    await http.put<PlatformTenant>(`/platform/tenants/${tenant.id}`, { is_active: !tenant.is_active })
    message.success(tenant.is_active ? '已停用' : '已启用'); load()
  }

  const reprovision = async (tenant: PlatformTenant) => {
    await http.post(`/platform/tenants/${tenant.id}/reprovision`)
    message.success('已重新初始化'); load()
  }

  const columns = [
    { title: '名称', dataIndex: 'name', width: 180 },
    { title: '编码', dataIndex: 'code', width: 140, render: (v: string) => v || '-' },
    {
      title: '状态', dataIndex: 'is_active', width: 90,
      render: (active: boolean) => active ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>,
    },
    {
      title: '成员数', dataIndex: 'member_count', width: 80,
      render: (count: number) => <Tag color="blue">{count}</Tag>,
    },
    { title: '套餐', dataIndex: 'plan', width: 110, render: (v: string) => plans.find(p => p.code === v)?.name || v || '-' },
    {
      title: '订阅状态', dataIndex: 'status', width: 100,
      render: (status: string) => {
        const opt = STATUS_OPTIONS.find((o) => o.value === status)
        return <Tag color={STATUS_COLOR[status] ?? 'default'}>{opt?.label ?? status ?? '-'}</Tag>
      },
    },
    {
      title: '到期', dataIndex: 'expires_at', width: 110,
      render: (v: string) => v || '不限',
    },
    {
      title: '用户上限', dataIndex: 'max_users', width: 90,
      render: (v: number) => (v > 0 ? v : '不限'),
    },
    {
      title: '创建时间', dataIndex: 'created_at', width: 170,
      render: (v: string | null) => v || '-',
    },
    {
      title: '操作', width: 300, render: (_: unknown, tenant: PlatformTenant) => (
        <Space>
          <a onClick={() => openEdit(tenant)}>编辑</a>
          <a onClick={() => onManageMembers(tenant.id)}>管理成员</a>
          <Popconfirm
            title={tenant.is_active ? '停用该租户?' : '启用该租户?'}
            onConfirm={() => toggleActive(tenant)}
          >
            <a style={{ color: tenant.is_active ? '#cf1322' : '#389e0d' }}>
              {tenant.is_active ? '停用' : '启用'}
            </a>
          </Popconfirm>
          <Popconfirm
            title="重新初始化该租户基础数据?(幂等补齐)"
            onConfirm={() => reprovision(tenant)}
          >
            <a>重新初始化</a>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <>
      <Button type="primary" icon={<PlusOutlined />} style={{ marginBottom: 12 }} onClick={openCreate}>新建租户</Button>
      <Table rowKey="id" size="small" columns={columns} dataSource={tenants} pagination={false} />

      <Modal title="新建租户" open={open} onOk={create} onCancel={() => setOpen(false)} okText="创建">
        <Form form={form} layout="vertical">
          <Form.Item name="name" label="租户名称" rules={[{ required: true, message: '请输入租户名称' }]}><Input /></Form.Item>
          <Form.Item name="code" label="编码"><Input /></Form.Item>
          <Form.Item name="note" label="备注"><Input.TextArea rows={2} /></Form.Item>
          <Form.Item name="plan" label="初始套餐" rules={[{required: true}]}><Select options={plans.filter(p => p.is_active).map(p => ({value: p.code, label: p.name}))} /></Form.Item>
          <div style={{ fontWeight: 600, margin: '4px 0 8px' }}>同时创建租户管理员(可选)</div>
          <Form.Item name="admin_username" label="管理员用户名"><Input /></Form.Item>
          <Form.Item name="admin_password" label="管理员密码"><Input.Password /></Form.Item>
          <Form.Item name="admin_display_name" label="管理员姓名"><Input /></Form.Item>
        </Form>
      </Modal>

      <Modal title="编辑租户" open={Boolean(editing)} onOk={saveEdit} onCancel={() => setEditing(null)} okText="保存">
        <Form form={editForm} layout="vertical">
          <Form.Item name="name" label="租户名称" rules={[{ required: true, message: '请输入租户名称' }]}><Input /></Form.Item>
          <Form.Item name="plan" label="套餐" extra="选择套餐会带入默认用户上限，可单独调整；目录改价不影响既有租户配额。"><Select options={plans.filter(p => p.is_active || p.code === editing?.plan).map(p => ({ value: p.code, label: p.name, disabled: !p.is_active }))} onChange={code => editForm.setFieldValue('max_users', plans.find(p => p.code === code)?.max_users ?? 0)} /></Form.Item>
          <Form.Item name="status" label="订阅状态"><Select options={STATUS_OPTIONS} /></Form.Item>
          <Form.Item name="expires_at" label="到期日期" extra="清空表示不限">
            <DatePicker style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="max_users" label="用户上限" extra="0 表示不限">
            <InputNumber min={0} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="note" label="备注"><Input.TextArea rows={2} /></Form.Item>
        </Form>
      </Modal>
    </>
  )
}

interface MemberTabProps {
  tenants: PlatformTenant[]
  reload: () => Promise<void>
  focusTenantId: number | null
}

function MemberTab({ focusTenantId, tenants, reload }: MemberTabProps) {
  const [selectedTenantId, setSelectedTenantId] = useState<number | null>(null)
  const [members, setMembers] = useState<PlatformMember[]>([])
  const selectedRef = useRef(selectedTenantId)
  selectedRef.current = selectedTenantId
  const [open, setOpen] = useState(false)
  const [form] = Form.useForm<MemberFormValues>()


  // 从租户页签「管理成员」跳转过来时,预选对应租户
  useEffect(() => {
    if (focusTenantId != null) setSelectedTenantId(focusTenantId)
  }, [focusTenantId])

  const loadMembers = useCallback((tenantId: number) => {
    http.get<PlatformMember[]>(`/platform/tenants/${tenantId}/members`).then((r) => { if (selectedRef.current === tenantId) setMembers(r.data) })
  }, [])
  useEffect(() => {
    let active = true
    setMembers([])
    setOpen(false)
    if (selectedTenantId != null) http.get<PlatformMember[]>(`/platform/tenants/${selectedTenantId}/members`).then(r => { if (active) setMembers(r.data) })
    return () => { active = false }
  }, [selectedTenantId])

  const openCreate = () => { form.resetFields(); form.setFieldsValue({ is_tenant_admin: false }); setOpen(true) }
  const create = async () => {
    const values = await form.validateFields()
    await http.post<PlatformMember>(`/platform/tenants/${selectedTenantId}/members`, values)
    message.success('成员已添加'); setOpen(false); loadMembers(selectedTenantId!); void reload()
  }

  const toggleAdmin = async (member: PlatformMember) => {
    await http.put<PlatformMember>(`/platform/members/${member.id}`, { is_tenant_admin: !member.is_tenant_admin })
    message.success('已更新'); loadMembers(selectedTenantId!)
  }

  const remove = async (member: PlatformMember) => {
    await http.delete(`/platform/members/${member.id}`)
    message.success('已移除'); loadMembers(selectedTenantId!); void reload()
  }

  const columns = [
    { title: '用户名', dataIndex: 'username', width: 150 },
    { title: '显示名', dataIndex: 'display_name', width: 150, render: (v: string) => v || '-' },
    {
      title: '租户管理员', dataIndex: 'is_tenant_admin', width: 120,
      render: (isAdmin: boolean) => isAdmin ? <Tag color="gold">租户管理员</Tag> : <Tag>成员</Tag>,
    },
    {
      title: '操作', width: 200, render: (_: unknown, member: PlatformMember) => (
        <Space>
          <a onClick={() => toggleAdmin(member)}>
            {member.is_tenant_admin ? '取消管理员' : '设为管理员'}
          </a>
          <Popconfirm title="从该租户移除此成员?" onConfirm={() => remove(member)}>
            <a style={{ color: '#cf1322' }}>移除</a>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <>
      <Space style={{ marginBottom: 12 }}>
        <span>选择租户:</span>
        <Select
          style={{ width: 260 }}
          placeholder="请选择租户"
          value={tenants.some(t => t.id === selectedTenantId) ? selectedTenantId : undefined}
          onChange={(value) => setSelectedTenantId(value)}
          showSearch
          optionFilterProp="label"
          options={tenants.map((t) => ({ value: t.id, label: t.name }))}
        />
        <Button
          type="primary"
          icon={<PlusOutlined />}
          disabled={selectedTenantId == null}
          onClick={openCreate}
        >添加成员</Button>
      </Space>

      {selectedTenantId == null
        ? <Empty description="请先选择一个租户" />
        : <Table rowKey="id" size="small" columns={columns} dataSource={members} pagination={false} />}

      <Modal title="添加成员" open={open} onOk={create} onCancel={() => setOpen(false)} okText="添加">
        <Form form={form} layout="vertical">
          <Form.Item name="username" label="用户名" rules={[{ required: true, message: '请输入用户名' }]}><Input /></Form.Item>
          <p style={{ color: '#888', marginTop: -8 }}>用户名已存在则关联该全局用户;不存在则以下方密码新建全局用户。</p>
          <Form.Item name="display_name" label="显示名(新建用户时使用)"><Input /></Form.Item>
          <Form.Item name="password" label="密码(新建用户时使用)"><Input.Password /></Form.Item>
          <Form.Item name="is_tenant_admin" label="设为租户管理员" valuePropName="checked"><Switch /></Form.Item>
        </Form>
      </Modal>
    </>
  )
}

function SuperAdminTab() {
  const [users, setUsers] = useState<PlatformUser[]>([])
  const [keyword, setKeyword] = useState('')
  const [editingUser, setEditingUser] = useState<PlatformUser | null>(null)
  const [editUserForm] = Form.useForm()
  const [open, setOpen] = useState(false)
  const [form] = Form.useForm()

  const load = useCallback((search: string) => {
    http
      .get<PlatformUser[]>('/platform/users', { params: { keyword: search || undefined } })
      .then((r) => setUsers(r.data))
  }, [])
  useEffect(() => { load('') }, [load])

  const toggleSuperAdmin = async (user: PlatformUser) => {
    await http.put<PlatformUser>(`/platform/users/${user.id}/super-admin`, {
      is_super_admin: !user.is_super_admin,
    })
    message.success(user.is_super_admin ? '已取消超级管理员' : '已设为超级管理员')
    load(keyword)
  }

  const columns = [
    { title: '用户名', dataIndex: 'username', width: 160 },
    { title: '显示名', dataIndex: 'display_name', width: 160, render: (v: string) => v || '-' },
    {
      title: '超级管理员', dataIndex: 'is_super_admin', width: 110,
      render: (isSuper: boolean) => isSuper ? <Tag color="red">是</Tag> : <Tag>否</Tag>,
    },
    {
      title: '所属租户', dataIndex: 'tenants',
      render: (tenants: string[]) =>
        tenants.length > 0
          ? <Space size={[4, 4]} wrap>{tenants.map((name) => <Tag key={name} color="blue">{name}</Tag>)}</Space>
          : '-',
    },
    {
      title: '启用状态', dataIndex: 'is_active', width: 100,
      render: (active: boolean) => active ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>,
    },
    {
      title: '操作', width: 140, render: (_: unknown, user: PlatformUser) => (
        <Space><a onClick={() => { setEditingUser(user); editUserForm.resetFields(); editUserForm.setFieldsValue(user) }}>维护账号</a><Popconfirm
          title={user.is_super_admin ? '取消该用户的超级管理员?' : '设为超级管理员?'}
          onConfirm={() => toggleSuperAdmin(user)}
        >
          <Switch checked={user.is_super_admin} checkedChildren="超级" unCheckedChildren="普通" />
        </Popconfirm></Space>
      ),
    },
  ]

  return (
    <>
      <Alert type="warning" showIcon message="平台超管拥有全平台最高权限，仅授予可信平台维护人员。企业负责人请设为租户管理员。至少保留一个启用的平台超管。" style={{ marginBottom: 12 }} />
      <Modal title="维护全局账号（影响所有租户）" open={!!editingUser} onCancel={() => setEditingUser(null)} onOk={async () => {
        const v = await editUserForm.validateFields()
        await http.put(`/platform/users/${editingUser!.id}`, { ...v, password: v.password || undefined })
        setEditingUser(null); load(keyword); message.success('账号已更新')
      }}>
        <Form form={editUserForm} layout="vertical">
          <Form.Item name="display_name" label="姓名"><Input /></Form.Item>
          <Form.Item name="is_active" label="启用账号（停用影响全部所属租户）" valuePropName="checked"><Switch /></Form.Item>
          <Form.Item name="password" label="重置密码（留空保留原密码）" rules={[{min:6}]}><Input.Password /></Form.Item>
        </Form>
      </Modal>
      <Modal title="新建全局用户 / 平台超级管理员" open={open} onCancel={() => setOpen(false)} onOk={async () => {
        const values = await form.validateFields()
        await http.post('/platform/users', values)
        setOpen(false); load(keyword); message.success('已创建；如需企业任职，请到成员管理关联租户')
      }}>
        <Form form={form} layout="vertical">
          <Form.Item name="username" label="用户名" rules={[{ required: true }]}><Input /></Form.Item>
          <Form.Item name="password" label="密码" rules={[{ required: true, min: 6 }]}><Input.Password /></Form.Item>
          <Form.Item name="display_name" label="姓名"><Input /></Form.Item>
          <Form.Item name="is_super_admin" label="授予平台超级管理员（全平台最高权限）" valuePropName="checked"><Switch /></Form.Item>
        </Form>
      </Modal>
      <Space style={{ marginBottom: 12 }}>
        <Button type="primary" onClick={() => { form.resetFields(); setOpen(true) }}>新建全局用户</Button>
        <Input.Search
          style={{ width: 280 }}
          placeholder="按用户名/显示名搜索"
          allowClear
          value={keyword}
          onChange={(e) => setKeyword(e.target.value)}
          onSearch={(value) => load(value)}
        />
      </Space>
      <Table rowKey="id" size="small" columns={columns} dataSource={users} pagination={false} />
    </>
  )
}


interface PlatformPlan {
  code: string; name: string; max_users: number; price: string | number
  billing_cycle: string; is_active: boolean; note: string
}
function PlanTab({ plans, reload }: { plans: PlatformPlan[]; reload: () => Promise<void> }) {
  const [editing, setEditing] = useState<PlatformPlan | null>(null)
  const [form] = Form.useForm<PlatformPlan>()
  const open = (p?: PlatformPlan) => {
    const value = p || { code: '', name: '', max_users: 0, price: 0, billing_cycle: 'manual', is_active: true, note: '' }
    setEditing(value); form.resetFields(); form.setFieldsValue(value)
  }
  return <>
    <Alert type="info" showIcon message="月/年周期且价格大于0的启用套餐可在线购买；人工约定或0元套餐不进入收银台。价格、人数、周期在下单时冻结，目录改价不追溯改旧订单/订阅。支付管理配置并启用通道后，租户管理员可在“套餐与支付”购买。停用套餐阻止新选择，保留既有订单与订阅。" style={{ marginBottom: 12 }} />
    <Button onClick={() => open()} style={{ marginBottom: 12 }}>新增套餐</Button>
    <Table rowKey="code" dataSource={plans} pagination={false} columns={[
      { title: '编码', dataIndex: 'code' }, { title: '名称', dataIndex: 'name' },
      { title: '人数上限', dataIndex: 'max_users', render: v => v || '不限' },
      { title: '参考价格（元）', dataIndex: 'price' },
      { title: '周期', dataIndex: 'billing_cycle', render: v => ({ manual: '人工约定', month: '月', year: '年' }[v as string] || v) },
      { title: '状态', dataIndex: 'is_active', render: v => v ? '启用' : '停用' },
      { title: '说明', dataIndex: 'note' }, { title: '操作', render: (_, p) => <a onClick={() => open(p)}>编辑</a> },
    ]} />
    <Modal title="维护套餐" open={editing !== null} onCancel={() => setEditing(null)} onOk={async () => {
      const v = await form.validateFields(); await http.put(`/platform/plans/${v.code}`, v)
      setEditing(null); await reload(); message.success('目录已保存，既有租户配额保持不变')
    }}>
      <Form form={form} layout="vertical">
        <Form.Item name="code" label="编码" rules={[{ required: true, pattern: /^[a-z][a-z0-9_-]{0,19}$/ }]}><Input disabled={!!editing?.code} /></Form.Item>
        <Form.Item name="name" label="名称" rules={[{ required: true }]}><Input /></Form.Item>
        <Form.Item name="max_users" label="默认人数上限（0不限）"><InputNumber min={0} precision={0} /></Form.Item>
        <Form.Item name="price" label="参考价格（元）"><InputNumber min={0} precision={2} /></Form.Item>
        <Form.Item name="billing_cycle" label="周期"><Select options={[{value:'manual',label:'人工约定'},{value:'month',label:'月'},{value:'year',label:'年'}]} /></Form.Item>
        <Form.Item name="is_active" label="启用" valuePropName="checked"><Switch /></Form.Item>
        <Form.Item name="note" label="说明"><Input.TextArea /></Form.Item>
      </Form>
    </Modal>
  </>
}
