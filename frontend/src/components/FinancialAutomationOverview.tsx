import { Alert, Button, Card, Collapse, Descriptions, List, Space, Statistic, Tag } from 'antd'
import { Link } from 'react-router-dom'

export type AutomationProfile = {
  version: string; pack_version: string; standard: string | null; industry: string; industry_label: string
  taxpayer_kind: string; ready: boolean; profile_note: string
  summary: { rules:number; active:number; pending:number; overrides:number; disabled:number; accounts:number; policy_covered:number }
  missing_profile: { field:string; label:string; href:string; reason:string }[]
  exceptions: { code:string; name:string; reason:string; href:string }[]
  basis: { title:string; explanation:string; url:string }[]
  priority: string[]; details: { pending:number; blocked:number }
}

export default function FinancialAutomationOverview({ profile, error, refresh, navigate }: {
  profile: AutomationProfile | null; error: boolean; refresh: () => void; navigate: (tab:string) => void
}) {
  if (error) return <Alert type="error" showIcon message="自动方案读取失败" description="未取得当前企业的匹配结果，请重试；不要据此重新初始化或复制规则。" action={<Button onClick={refresh}>重新读取</Button>}/>
  if (!profile) return <Card loading title="企业自动规则方案" />
  return <Space direction="vertical" style={{width:'100%'}} size="middle">
    <Alert type={profile.ready?'success':'warning'} showIcon
      message={profile.ready?'已根据企业信息自动匹配，无需逐项初始化':'补全企业关键信息后自动匹配'}
      description={profile.profile_note}/>
    <Card title="当前生效方案" extra={<Tag color="blue">系统自动基线</Tag>}>
      <Descriptions size="small" column={{xs:1,sm:2}} items={[
        {key:'standard',label:'执行准则',children:profile.standard==='small'?'小企业会计准则':profile.standard==='enterprise'?'企业会计准则':'待设置'},
        {key:'industry',label:'主营行业',children:profile.industry_label},
        {key:'tax',label:'增值税身份',children:profile.taxpayer_kind==='general'?'一般纳税人':profile.taxpayer_kind==='small'?'小规模纳税人':'待设置'},
        {key:'version',label:'方案版本',children:<code>{profile.version}</code>},
      ]}/>
      <Space wrap align="start" size="large" style={{marginTop:16}}>
        <Statistic title="已就绪业务规则" value={profile.summary.active}/>
        <Statistic title="待自动准备的规则" value={profile.summary.pending}/>
        <Statistic title="已纳入通用核验的科目" value={profile.summary.policy_covered} suffix={'/ '+profile.summary.accounts}/>
        <Statistic title="企业例外覆盖" value={profile.summary.overrides}/>
        <Statistic title="人工停用规则" value={profile.summary.disabled}/>
      </Space>
      <p>保存企业资料或首次办理制证时，系统准备适用的常规明细；已停用、自设或冲突的内容不会被覆盖。执行时继续核对实际业务和原件条件。</p>
      <Space wrap><Link to="/settings/finance">核对企业关键信息</Link><Button onClick={()=>navigate('catalog')}>查看自动匹配规则</Button><Button onClick={()=>navigate('coverage')}>查看科目核验覆盖</Button></Space>
    </Card>
    {!!profile.missing_profile.length && <Card title="只需补全这些企业信息" size="small">
      <List size="small" dataSource={profile.missing_profile} renderItem={item=><List.Item key={item.field} actions={[<Link key="edit" to={item.href}>补全信息</Link>]}><List.Item.Meta title={item.label} description={item.reason}/></List.Item>}/>
    </Card>}
    <Card title={profile.exceptions.length?'仅需核对的例外':'当前没有需要人工调整的规则例外'} size="small">
      {profile.exceptions.length ? <List size="small" pagination={{pageSize:5}} dataSource={profile.exceptions} renderItem={item=><List.Item key={item.code} actions={[<Link key="edit" to={item.href}>定位处理</Link>]}><List.Item.Meta title={item.name} description={item.reason}/></List.Item>}/>
        : <span>继续上传原件即可。业务发生时如缺少付款、履约或用途证据，系统会针对该笔业务集中提示。</span>}
    </Card>
    <Collapse items={[
      {key:'relationship',label:'适用规则包、账套版本与科目覆盖是什么关系？',children:<Space direction="vertical">
        <span><b>适用规则包：</b>系统根据准则、主营行业和关键财务信息自动匹配的默认业务规则，符合条件即可使用，不用复制或逐条批准。</span>
        <span><b>账套规则版本：</b>企业特殊口径的调整记录。只有默认规则不适合时才新建，批准后覆盖相同业务条件；空白表示沿用系统默认，并非尚未初始化。</span>
        <span><b>科目覆盖：</b>所有一级和明细科目自动纳入通用核验；另列可直接用于制证的业务模板数量。通用核验覆盖不等于每个科目都能仅凭发票自动制证。</span>
        <span>人工停用优先保留，不会被企业信息刷新自动重新启用。</span>
        <ol>{profile.priority.map((item,i)=><li key={i}>{item}</li>)}</ol>
      </Space>},
      {key:'basis',label:'为什么匹配这些规则？查看依据与边界',children:<List size="small" dataSource={profile.basis} renderItem={item=><List.Item><List.Item.Meta title={<a href={item.url} target="_blank" rel="noreferrer">{item.title}</a>} description={item.explanation}/></List.Item>}/>},
    ]}/>
  </Space>
}

export type AccountPolicy = {
  label:string; checks:{code:string; label:string; basis:string; implemented_by:string}[]
  guidance:string; auto_posting:boolean
}

export function AccountPolicyDetails({policy}:{policy?:AccountPolicy}) {
  if (!policy) return <span>等待核验信息</span>
  return <details><summary style={{cursor:'pointer'}}>{policy.label}</summary>
    <p>{policy.guidance}</p>
    {policy.checks.map(check=><div key={check.code}><b>{check.label}</b>：{check.basis.startsWith('https://') ? <a href={check.basis} target="_blank" rel="noreferrer">核对依据原文</a> : check.basis}</div>)}
    <small>通用核验用于检查和指引，不替代该笔业务的确认条件，也不自动过账。</small>
  </details>
}
