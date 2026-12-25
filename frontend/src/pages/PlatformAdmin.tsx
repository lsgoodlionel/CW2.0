import { useCallback, useEffect, useState } from 'react'
import {
  Card, Tabs, Table, Tag, Button, Space, Modal, Form, Input, Select, Popconfirm,
  message, Switch, DatePicker, InputNumber, Alert, Collapse,
} from 'antd'
import { EditOutlined, PlusOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { http } from '../api'
import PlatformPayments from './PlatformPayments'
import PlatformBusiness from './PlatformBusiness'
import PlatformOrders from './PlatformOrders'
import BillingAftercare from './BillingAftercare'
import PlatformOverview from './PlatformOverview'
import PlatformNotifications from './PlatformNotifications'
import PlatformBackups from './PlatformBackups'
import PlatformAgreements from './PlatformAgreements'
import DataLifecycle from './DataLifecycle'
import {describePlanModules,planModuleNames,planSuggestions,type ComparablePlan} from './SubscriptionPlanComparison'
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
  member_active: boolean
  global_active: boolean
  affected_tenants: string[]
  is_platform_operator: boolean
  id: number
  user_id: number
  username: string
  display_name: string
  is_tenant_admin: boolean
  is_active: boolean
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
  owner_email?: string
}

interface TenantEditFormValues {
  name: string
  note?: string
  plan?: string
  status?: string
  expires_at?: dayjs.Dayjs | null
  max_users?: number
}

export default function PlatformAdmin() {
  // 「管理成员」跳转:由租户页签写入,成员页签据此预选租户
  const [query,setQuery]=useSearchParams()
  const requestedTab = query.get('tab')
  const setActiveTab=useCallback((key:string)=>setQuery(previous=>{const next=new URLSearchParams(previous);next.set('tab',key);return next}),[setQuery])
  const [billingRevision,setBillingRevision]=useState(0)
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

  const tabs = [
    {key:'overview',label:'运营总览',children:<PlatformOverview/>},
    {key:'business',label:'运营方信息',children:<PlatformBusiness/>},
    {key:'notifications',label:'邮件与注册',children:<PlatformNotifications/>},
    {key:'data-lifecycle',label:'数据与隐私',children:<DataLifecycle platform/>},
    {key:'agreements',label:'平台协议',children:<PlatformAgreements/>},
    {key:'backups',label:'平台备份',children:<PlatformBackups active={requestedTab === 'backups'}/>},
    { key: 'tenants', label: '租户管理', children: <TenantTab tenants={tenants} plans={plans} reload={load} onManageMembers={manageMembers} /> },
    { key: 'members', label: '成员管理', children: <MemberTab tenants={tenants} focusTenantId={focusTenantId} reload={load} /> },
    { key: 'super-admins', label: '全局用户与超级管理员', children: <SuperAdminTab /> },
    { key: 'plans', label: '套餐设置', children: <PlanTab plans={plans} reload={load} /> },
    { key: 'payments', label: '支付管理', children: <PlatformPayments /> },
    { key: 'orders', label: '订单管理', children: <Space direction="vertical" style={{width:'100%'}}><PlatformOrders revision={billingRevision}/><BillingAftercare platform onChanged={async()=>{setBillingRevision(v=>v+1)}}/></Space> },
  ]
  const activeTab = tabs.find(tab => tab.key === requestedTab)?.key ?? 'overview'

  return (
    <Card>
      <Alert type="info" showIcon message="平台超级管理员只管理运营平台，不拥有企业账务权限" description="运营方维护租户开通、账号状态、套餐、平台收款与通知；企业管理员独立维护本企业资料、交易授权与账务。运营企业自身记账也须使用独立企业账号。" style={{ marginBottom: 12 }} />
      <Collapse style={{ marginBottom: 12 }} items={[{ key: 'guide', label: '身份、隶属及数据权限说明', children: <>
        <p>平台超级管理员：全局运营身份，仅管理开通、订阅及平台账号；不能查看企业业务内容，也不能切换租户取得账务权限。私有化单机模式才兼任本地账套管理员。</p>
        <p>租户管理员：成员关系上的身份，仅在该租户全权；无权进入平台或授予平台超管。普通成员：由该租户“用户与权限”配置岗位角色。</p>
        <p>普通企业账号可关联多个租户，各自权限独立；平台账号与企业账号分开，历史平台成员关系不赋予账务权。运营方与本企业可以是同一组织，但支付密钥和交易连接仍各自设置，不继承共用。</p>
        <p>开通顺序：新建租户 → 创建或关联管理员 → 设置套餐与支付通道 → 租户管理员在“套餐与支付”购买/续费。仅已启用、有月/年周期及正数价格的套餐可在线付款；不开通自动续扣，不自动开票。</p>
      </> }]} />
      <Tabs
        activeKey={activeTab}
        onChange={setActiveTab}
        items={tabs}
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
    const {owner_email,...payload}=values
    const result=await http.post<PlatformTenant>('/platform/tenants', payload)
    setOpen(false); await load()
    if(owner_email) {await http.post(`/platform/tenants/${result.data.id}/owner-invite`,{email:owner_email});message.success('租户已创建，负责人验证邀请已进入邮件队列')}
    else message.success('租户已创建，请在成员管理邀请负责人')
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
          <Form.Item name="code" label="编码（留空自动生成）"><Input /></Form.Item>
          <Form.Item name="note" label="备注"><Input.TextArea rows={2} /></Form.Item>
          <Form.Item name="plan" label="初始套餐" rules={[{required: true}]}><Select options={plans.filter(p => p.is_active).map(p => ({value: p.code, label: p.name}))} /></Form.Item>
          <Form.Item name="owner_email" label="企业负责人的验证邮箱（可选）" rules={[{type:'email'}]} extra="负责人自行验证邮箱并设置密码；运营人员不代设企业密码。邮件发送失败时租户仍保留，可从成员管理重新邀请。"><Input /></Form.Item>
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

function MemberTab({focusTenantId,tenants,reload}:MemberTabProps){
 const [selected,setSelected]=useState<number|null>(null),[members,setMembers]=useState<PlatformMember[]>([]),[email,setEmail]=useState(''),[busy,setBusy]=useState(false)
 const [recovery,setRecovery]=useState<PlatformMember|null>(null),[recoveryForm]=Form.useForm()
 useEffect(()=>{if(focusTenantId!=null)setSelected(focusTenantId)},[focusTenantId])
 useEffect(()=>{let active=true;setMembers([]);if(selected!=null)http.get(`/platform/tenants/${selected}/members`).then(r=>{if(active)setMembers(r.data)});return()=>{active=false}},[selected])
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert type="info" showIcon message="平台只核对账号隶属，不直接授予企业账务权限" description="空租户可邀请首位负责人，须由本人验证邮箱；已有企业的新增成员及岗位授权由该企业管理员办理。平台仍可撤销异常成员关系，但不得移除最后一位有效管理员。"/>
  <Select style={{width:300}} placeholder="选择租户" value={tenants.some(t=>t.id===selected)?selected:undefined} onChange={setSelected} options={tenants.map(t=>({value:t.id,label:t.name}))}/>
  {selected!=null && <><Table rowKey="id" dataSource={members} pagination={false} columns={[{title:'账号',dataIndex:'username'},{title:'姓名',dataIndex:'display_name'},{title:'身份',render:(_,m)=>m.is_platform_operator?'历史关联，不赋企业权限':m.is_tenant_admin?'企业管理员':'成员'},{title:'状态',render:(_,m)=>m.is_platform_operator?'无企业权限':`全局账号${m.global_active?'启用':'停用'} / 本企业${m.member_active?'启用':'停用'}`},{title:'异常处理',render:(_,m)=>m.is_platform_operator?<Tag>平台账号由平台账号页维护</Tag>:<Space><Button size="small" onClick={()=>{setRecovery(m);recoveryForm.resetFields();recoveryForm.setFieldsValue({reason:'',display_name:m.display_name,member_active:m.member_active,is_tenant_admin:m.is_tenant_admin,send_reset:false})}}>特殊维护</Button><Popconfirm title="撤销本企业成员及岗位授权？其他企业身份保留。" onConfirm={async()=>{await http.delete(`/platform/members/${m.id}`);setMembers((await http.get(`/platform/tenants/${selected}/members`)).data);await reload()}}><Button danger size="small">撤销隶属</Button></Popconfirm></Space>}]}/>
   {!members.length && <Space><Input placeholder="负责人邮箱" value={email} onChange={e=>setEmail(e.target.value)}/><Button loading={busy} disabled={!email} onClick={async()=>{setBusy(true);try{await http.post(`/platform/tenants/${selected}/owner-invite`,{email});message.success('邀请已排队，负责人验证后才生效');setEmail('')}finally{setBusy(false)}}}>邀请企业负责人</Button></Space>}
  </>}
  <Modal title={recovery?`特殊账号维护：${recovery.username} · ${tenants.find(t=>t.id===selected)?.name||''}`:''} open={!!recovery} onCancel={()=>setRecovery(null)} onOk={async()=>{const v=await recoveryForm.validateFields();await http.post(`/platform/users/${recovery!.user_id}/recovery`,{...v,global_active:v.global_active===''?undefined:v.global_active==='enable'?true:v.global_active==='disable'?false:undefined,tenant_id:selected});setRecovery(null);setMembers((await http.get(`/platform/tenants/${selected}/members`)).data);message.success('已记录原因并撤销旧会话；本人可查收安全通知')}}>
   <Form form={recoveryForm} layout="vertical"><Alert type="warning" showIcon message="仅用于异常恢复；不接管企业账务或代设密码" description="目标必须是本企业既有成员。姓名、成员启停和管理员标志只影响本企业；重设链接只发本人已验证邮箱。"/>
    <Form.Item name="reason" label="异常原因与授权依据（进入平台审计）" rules={[{required:true,min:15}]}><Input.TextArea rows={3}/></Form.Item>
    <Form.Item name="display_name" label="本企业显示姓名"><Input maxLength={60}/></Form.Item>
    <Form.Item name="member_active" label="本企业成员启用" valuePropName="checked"><Switch/></Form.Item>
    <Form.Item name="is_tenant_admin" label="本企业管理员" valuePropName="checked"><Switch/></Form.Item>
    <Alert type="warning" message={`当前全局账号：${recovery?.global_active?'启用':'停用'}；本企业成员：${recovery?.member_active?'启用':'停用'}`} description={`全局启停影响所有关联企业：${recovery?.affected_tenants.join('、')||'无'}。本次任何特殊维护均撤销此账号所有旧会话。`}/>
    <Form.Item name="global_active" label="特殊全局账号操作" initialValue=""><Select options={[{value:'',label:'不改变全局账号状态'},{value:'enable',label:'恢复全局账号'},{value:'disable',label:'停用全局账号（影响所有关联企业）'}]}/></Form.Item>
    <Form.Item noStyle shouldUpdate={(a,b)=>a.global_active!==b.global_active}>{({getFieldValue})=>getFieldValue('global_active')?<Form.Item name="acknowledge_all_tenants" label="我已核对上方所有关联企业并获授权" valuePropName="checked" rules={[{validator:(_,v)=>v?Promise.resolve():Promise.reject(new Error('全局操作须确认全部企业影响'))}]}><Switch/></Form.Item>:null}</Form.Item>
    <Form.Item name="send_reset" label="向本人验证邮箱发送密码重设链接" valuePropName="checked"><Switch/></Form.Item>
   </Form>
  </Modal>
 </Space>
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
        <Space>{user.is_super_admin?<a onClick={() => { setEditingUser(user); editUserForm.resetFields(); editUserForm.setFieldsValue(user) }}>维护平台账号</a>:<Tag>企业特殊维护见成员管理</Tag>}<Popconfirm
          title={user.is_super_admin ? '取消该用户的超级管理员?' : '设为超级管理员?'}
          onConfirm={() => toggleSuperAdmin(user)}
          disabled={!user.is_super_admin}
        >
          {user.is_super_admin ? <Switch checked checkedChildren="超级" unCheckedChildren="普通" /> : <Tag>企业身份不可直接升为超管</Tag>}
        </Popconfirm>{!user.is_super_admin && <Button size="small" onClick={() => { form.resetFields(); setOpen(true) }}>用独立邮箱邀请运营人员</Button>}</Space>
      ),
    },
  ]

  return (
    <>
      <Alert type="warning" showIcon message="平台超管拥有全平台最高权限，仅授予可信平台维护人员。企业负责人请设为租户管理员。至少保留一个启用的平台超管。" style={{ marginBottom: 12 }} />
      <Modal title="维护全局账号（影响所有租户）" open={!!editingUser} onCancel={() => setEditingUser(null)} onOk={async () => {
        const v = await editUserForm.validateFields()
        await http.put(`/platform/users/${editingUser!.id}`, editingUser!.is_super_admin ? {...v,password:v.password||undefined} : {is_active:v.is_active})
        setEditingUser(null); load(keyword); message.success('账号已更新')
      }}>
        <Form form={editUserForm} layout="vertical">
          {editingUser?.is_super_admin && <Form.Item name="display_name" label="姓名"><Input /></Form.Item>}
          <Form.Item name="is_active" label="启用账号（停用影响全部所属租户）" valuePropName="checked"><Switch /></Form.Item>
          {editingUser?.is_super_admin && <Form.Item name="password" label="重置平台账号密码（不影响企业账号）" rules={[{min:8}]}><Input.Password /></Form.Item>}
        </Form>
      </Modal>
      <Modal title="邀请平台维护人员（独立运营身份）" open={open} onCancel={() => setOpen(false)} onOk={async () => {
        const values = await form.validateFields()
        await http.post('/platform/operator-invites', {email:values.email})
        setOpen(false); load(keyword); message.success('邀请已排队；本人验证邮箱及密码后授予平台身份，不关联企业')
      }}>
        <Form form={form} layout="vertical">
          <Form.Item name="email" label="平台维护人员邮箱" rules={[{required:true,type:'email'}]}><Input /></Form.Item>
          <Alert type="warning" message="仅邀请可信平台人员；已有企业成员必须使用独立邮箱，不转换企业账号。"/>
        </Form>
      </Modal>
      <Space style={{ marginBottom: 12 }}>
        <Button type="primary" onClick={() => { form.resetFields(); setOpen(true) }}>邀请平台维护人员</Button>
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


type PlatformPlan = ComparablePlan
function PlanTab({ plans, reload }: { plans: PlatformPlan[]; reload: () => Promise<void> }) {
  const [editing, setEditing] = useState<PlatformPlan | null>(null)
  const [form] = Form.useForm<PlatformPlan & {configureLimits:boolean;restrictModules:boolean}>()
  const configureLimits=Form.useWatch('configureLimits',form)
  const restrictModules=Form.useWatch('restrictModules',form)
  const open = (p?: PlatformPlan) => {
    const value = p || { code: '', name: '', max_users: 0, price: 0, billing_cycle: 'manual', is_active: true, note: '' }
    const plan_limits=value.plan_limits?{...value.plan_limits,modules:value.plan_limits.modules??undefined}:undefined
    setEditing(value); form.resetFields(); form.setFieldsValue({...value,plan_limits,configureLimits:!!value.plan_limits,
      restrictModules:value.plan_limits?.modules!=null})
  }
  return <>
    <Alert type="info" showIcon message="月/年周期且价格大于0的启用套餐可在线购买；人工约定或0元套餐不进入收银台。价格、周期和权益在下单时冻结，修改目录不追溯调整既有订单或订阅。支付管理配置并启用通道后，租户管理员可在“套餐与支付”购买。停用套餐阻止新选择，保留既有订单与订阅。" style={{ marginBottom: 12 }} />
    <Button onClick={() => open()} style={{ marginBottom: 12 }}>新增套餐</Button>
    <Table rowKey="code" dataSource={plans} pagination={false} scroll={{x:1120}} columns={[
      { title: '套餐', width: 175, render: (_, p) => <Space direction="vertical" size={2}>
        <strong>{p.name}</strong><small style={{overflowWrap:'anywhere'}}>{p.code}</small>
      </Space> },
      { title: '参考价格（元）', dataIndex: 'price', width: 105 },
      { title: '周期', dataIndex: 'billing_cycle', width: 85, render: v => ({ manual: '人工约定', month: '月', year: '年' }[v as string] || v) },
      { title: '状态', dataIndex: 'is_active', width: 65, render: v => v ? '启用' : '停用' },
      { title: '套餐额度', width: 185, render: (_, p) => <Space direction="vertical" size={2}>
        <span>启用人数 {p.max_users || '不限'}</span>
        <span>账号总数（含停用） {p.plan_limits?.max_members || '不限'}</span>
        <span>每月手工凭证 {p.plan_limits?.monthly_manual_vouchers ? `${p.plan_limits.monthly_manual_vouchers} 张` : '不限'}</span>
      </Space> },
      { title: '扩展功能', width: 165, render: (_, p) => {
        const modules = describePlanModules(p.plan_limits)
        return p.plan_limits?.modules == null
          ? <>全部扩展功能<br />{modules.available.join('、')}</>
          : modules.summary
      } },
      { title: '说明', dataIndex: 'note' },
      { title: '操作', width: 125, fixed: 'right', render: (_, p) =>
        <Button icon={<EditOutlined />} aria-label={`编辑套餐：${p.name}`} onClick={() => open(p)}>编辑套餐</Button> },
    ]} />
    <Modal title="维护套餐" open={editing !== null} onCancel={() => setEditing(null)} onOk={async () => {
      const v = await form.validateFields()
      const {configureLimits,restrictModules,plan_limits,...base}=v
      const payload={...base,plan_limits:configureLimits?{max_members:plan_limits?.max_members||0,
        monthly_manual_vouchers:plan_limits?.monthly_manual_vouchers||0,
        modules:restrictModules?plan_limits?.modules||[]:null}:null}
      const response = editing?.code ? await http.put(`/platform/plans/${editing.code}`, payload) : await http.post('/platform/plans', payload)
      if (response.data.stripe_price_sync) message.info(response.data.stripe_price_sync)
      setEditing(null); await reload(); message.success('目录已保存，既有租户配额保持不变')
    }}>
      <Form form={form} layout="vertical">
        <Form.Item name="code" label="编码（新建时自动分配，保存后固定）"><Input disabled placeholder="保存时由系统自动设置" /></Form.Item>
        <Form.Item name="name" label="名称" rules={[{ required: true }]}><Input /></Form.Item>
        <Form.Item name="max_users" label="默认人数上限（0不限）"><InputNumber min={0} precision={0} /></Form.Item>
        {editing&&planSuggestions[editing.code]&&<Button onClick={()=>{
          const preset=planSuggestions[editing.code]
          form.setFieldsValue({max_users:preset.seats,configureLimits:true,
            restrictModules:preset.limits.modules!=null,
            plan_limits:{...preset.limits,modules:preset.limits.modules??undefined}})
        }}>带入本级建议值</Button>}
        <Form.Item name="configureLimits" label="设置套餐账号、录入量与扩展功能" valuePropName="checked"><Switch /></Form.Item>
        {configureLimits&&<>
          <Form.Item name={['plan_limits','max_members']} label="账号总数上限（含停用，0 不限）"><InputNumber min={0} max={100000} precision={0}/></Form.Item>
          <Form.Item name={['plan_limits','monthly_manual_vouchers']} label="手工新增凭证的月度上限（0 不限）"
            extra="按凭证日期所属月的现有凭证数量计算。自动生成、冲销和历史查询继续按现有业务流程。">
            <InputNumber min={0} max={1000000} precision={0}/>
          </Form.Item>
          <Form.Item name="restrictModules" label="限制扩展功能的录入与处理" valuePropName="checked"><Switch /></Form.Item>
          {restrictModules&&<Form.Item name={['plan_limits','modules']} label="允许录入与处理的扩展功能">
            <Select mode="multiple" options={Object.entries(planModuleNames).map(([value,label])=>({value,label}))}/>
          </Form.Item>}
        </>}
        <Form.Item name="price" label="参考价格（元）"><InputNumber min={0} precision={2} /></Form.Item>
        <Form.Item name="billing_cycle" label="周期"><Select options={[{value:'manual',label:'人工约定'},{value:'month',label:'月'},{value:'year',label:'年'}]} /></Form.Item>
        <Form.Item name="is_active" label="启用" valuePropName="checked"><Switch /></Form.Item>
        <Form.Item name="note" label="说明"><Input.TextArea /></Form.Item>
      </Form>
    </Modal>
  </>
}
