import { useState } from 'react'
import { Alert, Button, Card, Collapse, List, Space, Tag, Typography } from 'antd'
import type { UploadItem } from '../pages/Intake'

const exceptionCategories = [
  ['交易身份', /身份|主体|购方|销方|税号|购销|名称/],
  ['付款与结算', /付款|收款|回单|流水|银行|结算/],
  ['报销与授权', /报销|授权|代领|委托/],
  ['履约与验收', /履约|验收|入库|签收/],
  ['税务口径', /税额|税率|抵扣|含税|不含税|税种/],
  ['日期与归期', /日期|跨期|期间|计提|预付|所属期/],
  ['科目与规则', /科目|明细|规则|场景|档案|往来/],
  ['重复与归属', /重复|已有归属|已关联|原凭证|旧账|多组|唯一证据组/],
] as const

function categories(item: UploadItem): string[] {
  const text = 'issues' in item ? item.issues?.join('；') || '' : ''
  const found = exceptionCategories.filter(([,pattern]) => pattern.test(text)).map(([label]) => label)
  return found.length ? found : ['原件及业务依据']
}

export default function UploadOutcomeReview({items,names,disabled,onFocus,onPrefill,onPrior,canClaim,onClaim}: {
  items: UploadItem[]
  names: Record<number,string>
  disabled: boolean
  onFocus: (item:UploadItem) => Promise<void>
  onPrefill: (ids:number[],context:string) => void
  onPrior: (id:number) => void
  canClaim: (item:UploadItem) => boolean
  onClaim: (item:UploadItem) => void
}) {
  const [focusing,setFocusing] = useState('')
  const [error,setError] = useState('')
  const exceptions = items.filter(item => item.status!=='draft' && item.status!=='attached' && item.status!=='claim_draft')
  const completed = items.filter(item => item.status==='draft' || item.status==='attached' || item.status==='claim_draft')
  const grouped = new Map<string,number>()
  exceptions.forEach(item => categories(item).forEach(label => grouped.set(label,(grouped.get(label) || 0)+1)))

  async function focus(item:UploadItem) {
    if (disabled || focusing) return
    setFocusing(item.document_ids.join(','));setError('')
    try { await onFocus(item) }
    catch (err:any) {
      const detail=err.response?.data?.detail
      setError(typeof detail==='string' ? detail : '未能读取本组全部原件。资料可能已移除或不属于当前账套，请刷新后核对；未改变原件归属。')
    } finally { setFocusing('') }
  }

  function renderItem(item:UploadItem) {
    const complete=item.status==='draft' || item.status==='attached' || item.status==='claim_draft'
    const issues='issues' in item ? item.issues : []
    return <List.Item><Space direction="vertical" size={4} style={{width:'100%'}}>
      <Space wrap>
        <Tag color={complete?'green':'orange'}>{item.status==='draft'?(item.existing?'已有草稿':'已生成草稿'):
          item.status==='claim_draft'?'已准备报销草稿':item.status==='attached'?'已补到凭证':item.status==='related'?'已关联待补证 #'+item.group_id:item.pre_voucher_number?'预凭证待初审':'需核对'}</Tag>
        <span>{item.document_ids.map(id=>names[id] || '原件 #'+id).join('、')}</span>
        {item.status==='attached' && <Button size="small" href={'/vouchers/'+item.voucher_id} target="_blank" rel="noreferrer">核对凭证 #{item.voucher_id}</Button>}
        {item.status==='draft' && <Button size="small" href={'/vouchers/'+item.voucher_id} target="_blank" rel="noreferrer">复核草稿 #{item.voucher_id}</Button>}
        {item.status==='claim_draft' && <Button size="small" href={'/expense?claim_id='+item.expense_claim_id} target="_blank" rel="noreferrer">核对报销草稿 #{item.expense_claim_id}</Button>}
        {!complete && <Button size="small" aria-label="查看本组原件" disabled={disabled || !!focusing} loading={focusing===item.document_ids.join(',')}
          onClick={()=>void focus(item)}>查看本组原件</Button>}
        {item.prior_voucher_ids?.map(id=><Button key={id} size="small" onClick={()=>onPrior(id)}>核对原凭证 #{id}</Button>)}
        {item.status==='review' && !item.pre_voucher_number && canClaim(item) && <Button size="small" disabled={disabled || !!focusing} onClick={()=>onClaim(item)}>确认补到报销单</Button>}
        {item.status==='prefill' && !item.pre_voucher_number && <Button size="small" disabled={disabled || !!focusing} onClick={()=>onPrefill(item.document_ids,item.business_context)}>核对预填</Button>}
      </Space>
      {!complete && <Space wrap size={4}>{categories(item).map(label=><Tag key={label}>{label}</Tag>)}</Space>}
      {!!item.related_ids?.length && <span>已合并此前收集的原件 #{item.related_ids.join('、')}</span>}
      {!!item.evidence?.length && <Typography.Text type="secondary">{item.evidence.join(' · ')}</Typography.Text>}
      {!complete && <Typography.Text type="warning">{issues?.join('；') || '本组尚需核对原件与业务依据，请查看全部原件后处理。'}</Typography.Text>}
      {item.next_step && <Typography.Text strong>{item.next_step}</Typography.Text>}
    </Space></List.Item>
  }

  if (!items.length) return null
  return <Card title={`本次处理 · 凭证草稿 ${items.filter(i=>i.status==='draft').length} 组 · 报销草稿 ${items.filter(i=>i.status==='claim_draft').length} 组 · 已补件 ${items.filter(i=>i.status==='attached').length} 组 · 需核对 ${exceptions.length} 组`}>
    {error && <Alert type="warning" showIcon message={error}/>}
    {!!exceptions.length && <Space direction="vertical" style={{width:'100%'}}>
      <Alert type="warning" showIcon message={`仍有 ${exceptions.length} 组需要处理`}
        description="已完成组已收起。请先查看以下原因和下一步；查看本组原件会定位整组资料，不会生成凭证或确认业务事实。"/>
      <Space wrap>{[...grouped].map(([label,count])=><Tag key={label}>{label} {count} 组</Tag>)}</Space>
      <List size="small" pagination={{pageSize:6,hideOnSinglePage:true}} dataSource={exceptions}
        renderItem={renderItem} style={{width:'100%'}}/>
    </Space>}
    {!!completed.length && <Collapse style={{marginTop:exceptions.length?12:0}} items={[{
      key:'completed',label:`已生成或已补件 ${completed.length} 组（展开复核）`,
      children:<List size="small" pagination={{pageSize:6,hideOnSinglePage:true}} dataSource={completed} renderItem={renderItem}/>,
    }]}/>}
    {!exceptions.length && <Typography.Paragraph type="secondary" style={{marginTop:12,marginBottom:0}}>{items.some(i=>i.status==='claim_draft') ? '报销草稿已准备。仍须核验实际垫付、用途、科目、归期及附件后提交审批，尚未生成记账凭证；草稿数量不代表财务审核通过。' : '本次没有待补证组。已生成草稿仍需复核后按流程过账，已补件请核对原凭证。'}</Typography.Paragraph>}
  </Card>
}
