import { useEffect, useState } from 'react'
import { Button, Modal, Space, Table, message } from 'antd'
import { Link } from 'react-router-dom'
import { http, Company } from '../api'

type Detail = { code:string; parent:string; name:string; status:string; source:string }
type Plan = { industry_label:string; standard:string|null; rows:Detail[] }

export function FillDetails({ after }: { after?: () => void }) {
  const [plan, setPlan] = useState<Plan>()
  const [saving, setSaving] = useState(false)
  const missing = plan?.rows.filter(r => r.status === '可补齐').length || 0
  const preview = async () => setPlan((await http.get<Plan>('/financial-rules/detail-pack')).data)
  return <>
    <Button onClick={preview}>预览并补齐行业明细</Button>
    <Modal title={plan?.industry_label + ' · 明细建议'} open={!!plan} width={720}
      onCancel={() => !saving && setPlan(undefined)} confirmLoading={saving}
      okText={'补齐 ' + missing + ' 项'} okButtonProps={{disabled:!missing || !plan?.standard}}
      onOk={async () => {
        setSaving(true)
        try {
          await http.post('/financial-rules/detail-pack', plan)
          message.success('已补齐 ' + missing + ' 项明细')
          setPlan(undefined)
          after?.()
        } catch {
          setPlan(undefined)
          message.error('未确认补齐成功，请重新预览当前账套')
        } finally { setSaving(false) }
      }}>
      <p>仅补齐已保存企业资料对应的建议明细。停用项、已有明细和历史凭证保持原样。<a target="_blank" rel="noreferrer" href="https://www.mof.gov.cn/gkml/caizhengwengao/wg2013/wg201309/201403/t20140319_1056828.htm">成本核算参考</a></p>
      {plan && <Table size="small" rowKey={r => r.code+r.name} pagination={{pageSize:8}}
        dataSource={[...plan.rows].sort((a,b) => Number(b.status === '可补齐')-Number(a.status === '可补齐'))}
        columns={[
          {title:'一级科目', render:(_,r) => r.code+' '+r.parent},
          {title:'明细',dataIndex:'name'}, {title:'来源',dataIndex:'source'},
          {title:'状态',dataIndex:'status'},
        ]}/>}
    </Modal>
  </>
}

export function ProfileLinks({ company, after }: {company?:Company|null; after?:()=>void}) {
  const [profile, setProfile] = useState<Company>()
  useEffect(() => {
    if (company) return
    const load = () => { void http.get<Company>('/company').then(r => setProfile(r.data)) }
    load()
    window.addEventListener('focus',load)
    return () => window.removeEventListener('focus',load)
  }, [company])
  const saved = company || profile
  return <Space wrap style={{marginBottom:12}}>
    {saved && <span>已保存 · {saved.accounting_standard} · {saved.industry || '未设置行业'}</span>}
    <FillDetails after={after}/>
    <Link to="/financial-rules?tab=catalog" target="_blank">适用规则</Link>
    <Link to="/financial-rules?tab=migration" target="_blank">科目迁移对照</Link>
    {company ? <Link to="/accounts" target="_blank">会计科目</Link> : <Link to="/settings/finance" target="_blank">企业设置</Link>}
  </Space>
}
