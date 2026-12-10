import { ProfileLinks } from './IndustryPackControl'
import {TransactionConnections} from './TenantTransactions'
import Subscription from './Subscription'
import CompanyNotifications from './CompanyNotifications'
import { useEffect, useState } from 'react'
import {
  Alert, Card, Form, Input, Button, message, Spin, Divider, Space, Upload, Typography, Modal, Row, Col,
  Select, Switch, InputNumber, Tabs,
} from 'antd'
import { DownloadOutlined, UploadOutlined, ExclamationCircleFilled } from '@ant-design/icons'
import axios from 'axios'
import { useLocation, useNavigate } from 'react-router-dom'
import { http, Company, withToken, getToken, clearToken } from '../api'

const { Text, Paragraph } = Typography

interface FieldDef { name: keyof Company; label: string; required?: boolean; placeholder?: string }

const WORKINDUSTRY: FieldDef[] = [
  { name: 'name', label: '公司名称', required: true },
  { name: 'tax_number', label: '纳税人识别号(税号)' },
  { name: 'legal_person', label: '法定代表人 / 负责人' },
  { name: 'industry', label: '所属行业' },
  { name: 'establish_date', label: '成立日期', placeholder: '如 2020-01-01' },
  { name: 'reg_address', label: '注册地址' },
  { name: 'phone', label: '联系电话' },
]

const FINANCE: FieldDef[] = [
  { name: 'bank_name', label: '开户银行' },
  { name: 'bank_account', label: '银行账号' },
  { name: 'currency', label: '记账本位币', placeholder: '人民币' },
  { name: 'start_period', label: '启用会计期间', placeholder: '如 2025-01' },
]

const STAFF: FieldDef[] = [
  { name: 'accountant', label: '会计主管' },
  { name: 'auditor', label: '审核' },
  { name: 'bookkeeper', label: '记账' },
  { name: 'recorder', label: '录入' },
]

type SettingsSection = 'registration' | 'finance' | 'personnel' | 'seals' | 'backup' | 'transactions' | 'subscription' | 'notifications'
const SECTION_TABS: { key: SettingsSection; label: string }[] = [
  { key: 'registration', label: '工商登记' },
  { key: 'finance', label: '财务与税务' },
  { key: 'personnel', label: '人员与审批' },
  { key: 'transactions', label: '自动交易对接' },
  { key: 'subscription', label: '套餐与支付' },
  { key: 'notifications', label: '通知邮件' },
  { key: 'seals', label: '电子印章' },
  { key: 'backup', label: '备份与恢复' },
]
const SECTION_FIELDS: Record<'registration' | 'finance' | 'personnel', (keyof Company)[]> = {
  registration: WORKINDUSTRY.map((field) => field.name),
  finance: [...FINANCE.map((field) => field.name), 'accounting_standard', 'taxpayer_kind', 'is_small_micro',
    'small_micro_auto', 'restricted_industry'],
  personnel: [...STAFF.map((field) => field.name), 'accountant_employee_id','auditor_employee_id',
    'bookkeeper_employee_id','recorder_employee_id','large_voucher_threshold','intake_claimant_employee_id','intake_employee_advance'],
}

export default function Settings({admin,isSaas=false}: {admin?:boolean;isSaas?:boolean}) {
  const [form] = Form.useForm()
  const navigate = useNavigate()
  const location = useLocation()
  const pathSection = location.pathname.split('/')[2]
  const section: SettingsSection = SECTION_TABS.some((tab) => tab.key === pathSection)
    ? pathSection as SettingsSection : 'registration'
  const [company, setCompany] = useState<Company | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [staffOptions,setStaffOptions]=useState<any>(null)
  useEffect(()=>{if(section==='personnel')http.get('/company/staff-options').then(r=>setStaffOptions(r.data)).catch(()=>message.error('财务责任人候选读取失败'))},[section])

  useEffect(() => {
    http.get<Company>('/company')
      .then((r) => {
        setCompany(r.data)
        form.setFieldsValue({
          ...r.data,
          large_voucher_threshold: Number((r.data as { large_voucher_threshold?: number | string }).large_voucher_threshold || 0),
        })
      })
      .finally(() => setLoading(false))
  }, [form])

  const save = async () => {
    if (!company || !['registration','finance','personnel'].includes(section)) return
    const v = await form.validateFields(SECTION_FIELDS[section as keyof typeof SECTION_FIELDS])
    setSaving(true)
    try {
      const { data: latest } = await http.get<Company>('/company')
      if (JSON.stringify(company) !== JSON.stringify(latest)) {
        message.warning('企业资料已在其他页面更新，请先保留本页修改并刷新后再保存')
        return
      }
      const r = await http.put<Company>('/company', { ...latest, ...v })
      setCompany(r.data)
      if(section==='personnel')setStaffOptions((await http.get('/company/staff-options')).data)
      message.success(`${SECTION_TABS.find((tab) => tab.key === section)?.label}已保存`)
    } catch {
      message.error('企业信息保存失败')
    } finally {
      setSaving(false)
    }
  }

  if (loading) return <Spin style={{ display: 'block', marginTop: 80 }} />

  const renderFields = (fields: FieldDef[]) => (
    <Row gutter={16}>
      {fields.map((f) => (
        <Col xs={24} md={12} key={f.name}>
          <Form.Item name={f.name} label={f.label}
            rules={f.required ? [{ required: true, message: `请填写${f.label}` }] : []}>
            {f.name === 'industry' ? <Select showSearch placeholder="选择主营行业" options={[
              '软件和信息技术服务业', '科技和技术服务业', '商务服务业', '批发和零售业',
              '制造业', '住宿和餐饮业', '交通运输仓储和邮政业', '建筑业', '农林牧渔业', '租赁业', '能源业', '金融业', '保险业', '其他行业',
            ].map((value) => ({ value, label: value }))} /> : <Input placeholder={f.placeholder} />}
          </Form.Item>
        </Col>
      ))}
    </Row>
  )

  return (
    <>
      <Tabs activeKey={section} items={SECTION_TABS.filter(t=>isSaas||t.key!=='subscription')} onChange={(key) => navigate(`/settings/${key}`)}
        style={{ maxWidth: 900 }} />
      {admin && (section === 'registration' || section === 'finance') && <ProfileLinks company={company}/>}
      <Card title={SECTION_TABS.find((tab) => tab.key === section)?.label}
        style={{ maxWidth: 760, display: !['registration','finance','personnel'].includes(section) ? 'none' : undefined }}>
        <Form form={form} layout="vertical">
          {section === 'registration' && renderFields(WORKINDUSTRY)}
          {section === 'finance' && <>
            {renderFields(FINANCE)}
            <Form.Item name="accounting_standard" label="执行会计准则" rules={[{ required: true }]}>
              <Select options={[
                { value: '小企业会计准则', label: '小企业会计准则' },
                { value: '企业会计准则', label: '企业会计准则' },
              ]} />
            </Form.Item>
            <Alert type="warning" showIcon message="执行准则影响规则候选与报表格式" description="修改后请先保存，再查看适用规则及科目迁移对照。企业准则账套停止使用会小企报表。历史科目及凭证不会自动转换。" />
            <Divider orientation="left" plain>税务身份</Divider>
            <Row gutter={16}>
              <Col xs={24} md={12}>
                <Form.Item name="taxpayer_kind" label="增值税纳税人身份"
                  tooltip="影响增值税征收率与合同/发票默认税率:一般纳税人 13/9/6%,小规模纳税人 1/3%">
                  <Select options={[
                    { value: 'general', label: '一般纳税人' },
                    { value: 'small', label: '小规模纳税人' },
                  ]} />
                </Form.Item>
              </Col>
              <Col xs={24} md={12}>
                <Form.Item name="is_small_micro" label="小型微利企业(手动值)" valuePropName="checked"
                  tooltip="自动判断关闭时以此手动值为准;开启自动判断时,报表按标准自动复核并可手动覆盖">
                  <Switch checkedChildren="是" unCheckedChildren="否" />
                </Form.Item>
              </Col>
            </Row>
            <Row gutter={16}>
              <Col xs={24} md={12}>
                <Form.Item name="small_micro_auto" label="小型微利自动判断" valuePropName="checked"
                  tooltip="开启后,报表生成时按标准(应纳税所得额≤300万、从业人数≤300、资产总额≤5000万、非限制行业)自动判断;关闭则用上方手动值">
                  <Switch checkedChildren="自动" unCheckedChildren="手动" />
                </Form.Item>
              </Col>
              <Col xs={24} md={12}>
                <Form.Item name="restricted_industry" label="从事国家限制或禁止行业" valuePropName="checked"
                  tooltip="小型微利企业要求非国家限制或禁止行业;勾选则不符合小型微利条件">
                  <Switch checkedChildren="是" unCheckedChildren="否" />
                </Form.Item>
              </Col>
            </Row>
          </>}
          {section === 'personnel' && <>
            <Button type="link" onClick={() => navigate("/users?tab=presets")}>按已保存的企业信息准备部门、岗位与授权</Button>
            <Alert type="info" showIcon message="按三步设置：人员档案 → 实际任职 → 选择责任人并保存" description="这里是人员选择框，输入姓名仅搜索，不会新建员工。先在人员管理登记在职人员和实际岗位，再返回选择；需登录操作的人员还要在用户与权限中关联员工。责任人设置不自动授予账号权限。"/>
            {STAFF.map(field=>{
              const role=staffOptions?.roles.find((r:any)=>r.key===field.name)
              return <div key={field.name}>
                <Form.Item name={field.name} hidden><Input/></Form.Item>
                <Form.Item name={field.name+'_employee_id'} label={field.label}>
                  <Select allowClear showSearch optionFilterProp="label" loading={!staffOptions}
                    placeholder={role?.legacy_name?`历史填写：${role.legacy_name}，请选择关联人员`:'选择人员档案'}
                    options={role?.candidates.map((e:any)=>({value:e.id,label:`${e.name} · ${e.employee_no||'未填工号'} · ${e.positions.join('、')}`}))||[]}
                    onChange={id=>form.setFieldValue(field.name,role?.candidates.find((e:any)=>e.id===id)?.name||'')}/>
                </Form.Item>
                {role&&!role.candidates.length&&<Alert type="warning" showIcon message={`没有符合${field.label}任职的在职人员，输入姓名也无法选中`} description={`请核对实际分工，在人员档案添加以下任一任职：${role.required_positions.join('、')}。已有主管任职不会自动代替记账或录入任职。`}/>}
                {role?.legacy_name&&!role.matched&&<Alert type="warning" message={`${field.label}历史姓名“${role.legacy_name}”尚未关联有效人员及任职`}/>}
                <Button type="link" onClick={()=>navigate('/personnel?finance_role='+field.name)}>维护{field.label}人员与任职，完成后返回</Button></div>
            })}
            <Space><Button onClick={async()=>{setStaffOptions((await http.get('/company/staff-options')).data);message.success('候选已刷新，请选择人员并保存本页')}}>刷新人员候选</Button><Button type="link" onClick={()=>navigate('/users')}>关联登录账号与人员档案</Button></Space>
            <Divider orientation="left" plain>审批设置</Divider>
            <Row gutter={16}>
              <Col xs={24} md={12}>
                <Form.Item name="large_voucher_threshold" label="大额凭证审批阈值(元)"
                  tooltip="0=不启用凭证审批;>0 时,金额≥该值的凭证在无「凭证直录」权限时须提交审批,通过后才过账入账。还需在「流程设计」新建并启用「记账凭证(大额)」流程">
                  <InputNumber min={0} precision={2} style={{ width: 200 }} placeholder="0 表示不启用" />
                </Form.Item>
              </Col>
            </Row>
          </>}
          {section === 'personnel' && <>
            <Divider orientation="left" plain>智能收集与员工垫付报账</Divider>
            <Form.Item name="intake_claimant_employee_id" label="默认报账申请人" tooltip="只代表报账申请人，不代表实际垫付人或最终收款人。修改仅用于后续新草稿，已有报销单按各自实际业务修改申请人。">
              <Select allowClear showSearch optionFilterProp="label" placeholder="选择本账套在职人员" options={(staffOptions?.employees || []).map((e:any)=>({value:e.id,label:e.name+' · '+e.employee_no}))}/>
            </Form.Item>
            <Form.Item name="intake_employee_advance" label="默认按员工垫付准备报销草稿" valuePropName="checked"><Switch/></Form.Item>
            <Alert type="info" showIcon message="仅对本企业购方的有效发票准备报销草稿" description="启用后，智能收集核对时带入申请人、票面金额和明细。申请人与实际垫付人可以不同；实际付款人、代付授权、收款账户、业务用途及审批须按真实资料核验。草稿不代表已付款、已报销、可抵扣或已入账。企业直接付款的单据请勿混用此默认政策；新业务或混合付款可关闭默认，按组指定报销。"/>
            <Button type="link" onClick={()=>navigate('/personnel')}>维护员工姓名、任职及收款资料</Button>
          </>}
          <Button type="primary" loading={saving} onClick={save}>保存本页</Button>
        </Form>
      </Card>

      {section === 'seals' && <CompanySeals />}

      {section === 'backup' && <DataBackup />}
      {section === 'transactions' && (admin?<TransactionConnections/>:<Alert type="warning" message="仅本企业管理员可配置交易接入，请联系本企业管理员。"/>)}
      {section==='subscription'&&(isSaas&&admin?<Subscription/>:<Alert type="info" message="SaaS由本企业管理员维护订阅；私有化版本无需购买平台套餐。"/>)}
      {section==='notifications'&&(admin?<CompanyNotifications localAdmin={!isSaas}/>:<Alert type="warning" message="本企业通知地址由企业管理员维护。"/>)}
    </>
  )
}

type SealKind = 'finance' | 'company'
type SealState = Record<SealKind, { configured: boolean; updated_at: string | null }>

function CompanySeals() {
  const [seals, setSeals] = useState<SealState | null>(null)
  const [crop, setCrop] = useState<Record<SealKind, string>>({ finance: 'top_left', company: 'top_right' })
  const [busy, setBusy] = useState<SealKind | null>(null)
  const [revision, setRevision] = useState(0)
  const [sealUrls, setSealUrls] = useState<Partial<Record<SealKind, string>>>({})
  const refresh = async () => {
    const r = await http.get<SealState>('/company/seals')
    setSeals(r.data)
    setRevision((value) => value + 1)
  }
  useEffect(() => { refresh().catch(() => message.error('印章配置读取失败')) }, [])
  useEffect(() => {
    if (!seals) return
    const urls: Partial<Record<SealKind, string>> = {}
    let cancelled = false
    Promise.all((['finance', 'company'] as SealKind[]).filter((kind) => seals[kind].configured)
      .map(async (kind) => {
        const r = await http.get<Blob>(`/company/seals/${kind}`, { responseType: 'blob' })
        urls[kind] = URL.createObjectURL(r.data)
      })).then(() => {
        if (!cancelled) setSealUrls(urls)
        else Object.values(urls).forEach((url) => URL.revokeObjectURL(url))
      }).catch(() => message.error('印章预览读取失败'))
    return () => { cancelled = true; Object.values(urls).forEach((url) => URL.revokeObjectURL(url)) }
  }, [revision])

  const upload = async (kind: SealKind, file: File) => {
    const form = new FormData()
    form.append('file', file)
    form.append('crop', crop[kind])
    setBusy(kind)
    try {
      await http.put(`/company/seals/${kind}`, form)
      await refresh()
      message.success(`${kind === 'finance' ? '财务专用章' : '单位公章'}已保存`)
    } catch (err) {
      message.error(axios.isAxiosError(err) ? (err.response?.data?.detail || '印章上传失败') : '印章上传失败')
    } finally { setBusy(null) }
    return false
  }

  const clear = async (kind: SealKind) => {
    setBusy(kind)
    try {
      await http.put(`/company/seals/${kind}/clear`)
      await refresh()
      message.success('印章已移除')
    } finally { setBusy(null) }
  }

  return <Card title="电子印章" style={{ maxWidth: 760, marginTop: 16 }}>
    <Paragraph type="secondary">上传红色印章照片后，系统自动去除白底；账簿 PDF 的财务专用章按 22×22 mm、财务报表 PDF 的单位公章按直径 42 mm 输出，均盖在企业名称文字上。页面图片仅供查看，打印尺寸以 A4 PDF 为准。此处仅允许企业设置编辑权限人员维护。</Paragraph>
    <Row gutter={16}>
      {(['finance', 'company'] as SealKind[]).map((kind) => <Col xs={24} md={12} key={kind}>
        <Card size="small" title={kind === 'finance' ? '财务专用章（会计账簿）' : '单位公章（财务报表）'}>
          {seals?.[kind]?.configured && sealUrls[kind] ? <img alt={kind === 'finance' ? '财务专用章' : '单位公章'}
            src={sealUrls[kind]}
            style={{ display: 'block', width: kind === 'finance' ? '22mm' : '42mm',
              height: kind === 'finance' ? '22mm' : '42mm', objectFit: 'contain',
              margin: '0 auto 12px' }} />
            : <Text type="secondary">尚未上传</Text>}
          <Space wrap style={{ marginTop: 12 }}>
            <Select value={crop[kind]} style={{ width: 150 }} onChange={(value) => setCrop({ ...crop, [kind]: value })}
              options={[{ value: 'full', label: '整张照片' }, { value: 'top_left', label: '左上区域' },
                { value: 'top_right', label: '右上区域' }, { value: 'bottom_left', label: '左下区域' },
                { value: 'bottom_right', label: '右下区域' }]} />
            <Upload accept="image/jpeg,image/png,image/webp" showUploadList={false}
              beforeUpload={(file) => { upload(kind, file); return false }}>
              <Button icon={<UploadOutlined />} loading={busy === kind}>上传照片</Button>
            </Upload>
            {seals?.[kind]?.configured && <Button danger loading={busy === kind} onClick={() => clear(kind)}>移除</Button>}
          </Space>
        </Card>
      </Col>)}
    </Row>
  </Card>
}

function DataBackup() {
  const [importing, setImporting] = useState(false)
  const maxBackupBytes = 1024 * 1024 * 1024

  const exportData = () => {
    // 直接以浏览器下载方式导出 zip 备份
    window.open(withToken('/api/data/export'), '_blank')
  }

  const doImport = (file: File) => {
    if (file.size > maxBackupBytes) {
      message.error('备份文件超过 1 GiB 网页恢复上限，请联系管理员制定离线恢复方案')
      return false
    }
    Modal.confirm({
      title: '确认导入备份?',
      icon: <ExclamationCircleFilled />,
      content: `将导入 ${(file.size / 1024 / 1024).toFixed(1)} MB 备份并【整体替换】当前数据（凭证、附件、科目、企业信息）。请确认已另存当前备份。`,
      okText: '确认导入', okButtonProps: { danger: true }, cancelText: '取消',
      onOk: async () => {
        setImporting(true)
        const fd = new FormData()
        fd.append('file', file)
        try {
          const r = await http.post('/data/import', fd, { timeout: 10 * 60 * 1000 })
          message.success(
            `导入成功:科目 ${r.data.accounts}、凭证 ${r.data.vouchers}、附件 ${r.data.attachments}`+
              (r.data.reporting_workspaces?`、财务底稿 ${r.data.reporting_workspaces}（恢复后需重新计算与复核）`:''),
          )
          // 整站恢复会按备份重建账号,原登录令牌随之失效:直接探测(绕过 401 拦截器的"登录已过期"提示)
          const me = await axios.get('/api/auth/me', {
            headers: { Authorization: `Bearer ${getToken()}` }, validateStatus: () => true,
          })
          if (me.status === 401) {
            clearToken()
            message.info('账号已按备份恢复,请用备份中的账号重新登录')
            setTimeout(() => { location.href = '/login' }, 1500)
          }
        } finally {
          setImporting(false)
        }
      },
    })
    return false // 阻止 antd 默认上传
  }

  return (
    <Card title="数据备份 / 恢复" style={{ maxWidth: 560, marginTop: 16 }}>
      <Paragraph type="secondary">
        导出会将企业信息、会计科目、全部凭证与附件打包为一个 zip 文件;
        导入可从该 zip 恢复整站数据(用于迁移或备份还原)。
      </Paragraph>
      <Space>
        <Button type="primary" icon={<DownloadOutlined />} onClick={exportData}>
          一键导出备份
        </Button>
        <Upload accept=".zip" showUploadList={false} beforeUpload={doImport}>
          <Button icon={<UploadOutlined />} loading={importing}>导入备份(.zip)</Button>
        </Upload>
      </Space>
      <Divider style={{ margin: '16px 0' }} />
      <Paragraph type="secondary">网页恢复支持不超过 1 GB 的原始备份 ZIP；若前置反向代理仍返回 413，需同步调整该代理的请求体限制。</Paragraph>
      <Text type="warning">注意:导入为整体替换,请先导出当前数据做好备份。</Text>
    </Card>
  )
}
