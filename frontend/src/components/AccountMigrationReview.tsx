import { useEffect, useState } from 'react'
import { Alert, Checkbox, Collapse, Modal, Space, Table, Tag, Typography } from 'antd'
import { Link } from 'react-router-dom'

export type MigrationRow = {
  id: number
  action?: 'create' | 'update'
  old_code: string
  old_name: string
  code: string
  name: string
  blocked: boolean
  reason: string
  usage_count?: number
  subaccount_count?: number
  depends_on?: number[]
  subaccount_depends_on?: number[]
  subaccount_blocked?: boolean
  subaccount_reason?: string
  blocker_account_id?: number
  blocker_account_code?: string
  blocker_code?: string
  is_active?: boolean
  subaccount_updates?: { id:number; old_code:string; code:string; name:string; blocked:boolean }[]
  preserved_legacy?: boolean
  source_url?: string
}

export type MigrationPlan = {
  token: string
  standard?: 'small' | 'enterprise'
  rows: MigrationRow[]
}

const dependencies = (row: MigrationRow, sync: boolean) => [
  ...(row.depends_on || []), ...(sync ? row.subaccount_depends_on || [] : []),
]

function eligibleRows(rows: MigrationRow[], sync: boolean) {
  const eligible = new Set(rows.filter(row => !row.blocked && !(sync && row.subaccount_blocked)).map(row => row.id))
  let changed = true
  while (changed) {
    changed = false
    for (const row of rows) {
      if (eligible.has(row.id) && dependencies(row, sync).some(id => !eligible.has(id))) {
        eligible.delete(row.id)
        changed = true
      }
    }
  }
  return eligible
}

function includeDependencies(rows: MigrationRow[], ids: number[], sync: boolean) {
  const eligible = eligibleRows(rows, sync)
  const selected = new Set(ids.filter(id => eligible.has(id)))
  let changed = true
  while (changed) {
    changed = false
    for (const row of rows) {
      if (!selected.has(row.id)) continue
      for (const id of dependencies(row, sync)) {
        if (!selected.has(id)) { selected.add(id); changed = true }
      }
    }
  }
  return [...selected]
}

export default function AccountMigrationReview({ plan, displayedStandard, saving, close, submit }: {
  plan: MigrationPlan | null
  displayedStandard: string
  saving: boolean
  close: () => void
  submit: (ids: number[], syncSubaccounts: boolean) => Promise<void>
}) {
  const [sync, setSync] = useState(true)
  const [ids, setIds] = useState<number[]>([])
  const [notice, setNotice] = useState('')
  const rows = plan?.rows || []
  const eligible = eligibleRows(rows, sync)
  useEffect(() => {
    setSync(true)
    setIds([...eligibleRows(plan?.rows || [], true)])
    setNotice('')
  }, [plan?.token])

  function changeSelection(keys: React.Key[]) {
    const next = keys as number[]
    const removed = new Set(ids.filter(id => !next.includes(id)))
    if (removed.size) {
      let changed = true
      while (changed) {
        changed = false
        for (const row of rows) {
          if (!removed.has(row.id) && dependencies(row, sync).some(id => removed.has(id))) {
            removed.add(row.id); changed = true
          }
        }
      }
      const cleaned = next.filter(id => !removed.has(id) && eligible.has(id))
      setIds(cleaned)
      setNotice(cleaned.length < next.length ? '已同时取消依赖这些编号的操作，避免占号冲突。' : '')
    } else {
      const selected = includeDependencies(rows, next, sync)
      setIds(selected)
      setNotice(selected.length > next.length ? '已补选需先腾出编号的关联操作。已有凭证仍保留原科目ID。' : '')
    }
  }

  function changeSync(checked: boolean) {
    const before = eligibleRows(rows, sync)
    const after = eligibleRows(rows, checked)
    const unlocked = checked ? [] : [...after].filter(id => !before.has(id))
    setSync(checked)
    setIds(includeDependencies(rows, [...ids, ...unlocked], checked))
    setNotice(checked ? '将同步可确定标准前缀的明细编号；自定义明细编号保留。' : '仅调整一级科目，保留现有二级明细编号与关联。')
  }

  const selected = rows.filter(row => ids.includes(row.id))
  const createCount = selected.filter(row => row.action === 'create' || row.id < 0).length
  const updateCount = selected.length - createCount
  const blockedCount = rows.filter(row => !eligible.has(row.id)).length
  const label = plan?.standard === 'enterprise' ? '企业会计准则' : '小企业会计准则'
  return <Modal title="核对官方科目补齐与调整" open={!!plan} width={1100}
    onCancel={close} closable={!saving} maskClosable={!saving} keyboard={!saving}
    onOk={() => void submit(ids, sync)} confirmLoading={saving}
    okButtonProps={{ disabled: !ids.length, 'aria-label': '确认补齐与调整' }} okText="确认补齐与调整">
    <Space direction="vertical" style={{ width: '100%' }}>
      <Alert type="info" showIcon message={`本次按企业信息中的「${label}」处理`}
        description={plan?.standard && displayedStandard !== plan.standard
          ? '当前页面查看的目录与企业执行准则不同。本次操作以企业信息为准；如需切换准则，请先核对企业设置及会计政策。'
          : '缺失科目会在预览中列为新增；已有科目保留ID、凭证金额及父子关联，并同步账套规则和模型反馈的一级编码。'} />
      <Space wrap>
        <Tag color="blue">已选新增 {createCount} 项</Tag><Tag color="green">已选调整 {updateCount} 项</Tag>
        <Tag color={blockedCount ? 'orange' : 'default'}>待核对 {blockedCount} 项</Tag>
        <Checkbox checked={sync} disabled={saving} onChange={event => changeSync(event.target.checked)}>同步标准前缀的二级明细编号</Checkbox>
      </Space>
      <Typography.Text type="secondary">历史凭证通过科目及明细ID关联，编号调整不改金额、摘要和归属。灰色项目需先核对原因；有凭证不等于不能调整，含义无法确定时不可直接覆盖。</Typography.Text>
      <Typography.Text type="secondary">仅确认无凭证、明细、申请报销、规则或反馈引用的旧目录占号科目，可保留原ID和名称转为自定义编号腾号，不删除。有引用或含义未明的项目仍需核对。</Typography.Text>
      {notice && <Alert type="info" message={notice} />}
      {!rows.length && <Alert type="success" message="当前没有需要补齐或调整的项目" />}
      <Table<MigrationRow> rowKey="id" size="small" dataSource={rows} scroll={{ x: 1050 }}
        pagination={{ pageSize: 12, showSizeChanger: false, showTotal: total => `共 ${total} 项` }}
        rowSelection={{ selectedRowKeys: ids, onChange: changeSelection,
          getCheckboxProps: row => ({ disabled: saving || !eligible.has(row.id), 'aria-label': `选择${row.code}${row.name}` }) }}
        columns={[
          { title: '处理', width: 115, render: (_, row) => <Space direction="vertical" size={0}><Tag color={row.action === 'create' || row.id < 0 ? 'blue' : undefined}>{row.preserved_legacy ? '保留旧科目腾号' : row.action === 'create' || row.id < 0 ? '新增' : '调整'}</Tag>{(row.action === 'create' || row.id < 0) && row.is_active === false && <Tag>默认停用</Tag>}</Space> },
          { title: '当前科目', width: 165, render: (_, row) => row.old_code ? <Link to={'/accounts?code=' + encodeURIComponent(row.old_code)}>{row.old_code} {row.old_name}</Link> : '尚未设置' },
          { title: '目标科目', width: 175, render: (_, row) => <span>{row.code} {row.name}</span> },
          { title: '已有记录', width: 105, render: (_, row) => <span>凭证 {row.usage_count || 0} 笔<br/>明细 {row.subaccount_count || 0} 项</span> },
          { title: '依据及处理指引', render: (_, row) => <Space direction="vertical" size={2}>
            <Typography.Text type={!eligible.has(row.id) ? 'warning' : undefined}>{row.reason}</Typography.Text>
            {row.subaccount_reason && <Typography.Text type={sync && row.subaccount_blocked ? 'warning' : 'secondary'}>{row.subaccount_reason}</Typography.Text>}
            {row.subaccount_blocked && <Typography.Text type="secondary">可关闭明细编号同步，先保留旧明细编号调整一级科目。</Typography.Text>}
            {!!row.depends_on?.length && <Typography.Text type="secondary">需同时选择关联科目以腾出目标编号。</Typography.Text>}
            {(row.blocker_account_code || row.blocker_code) && <Link to={'/accounts?code=' + encodeURIComponent(row.blocker_account_code || row.blocker_code || '')}>定位占号科目 {row.blocker_account_code || row.blocker_code}</Link>}
            {row.source_url && <Typography.Link href={row.source_url} target="_blank" rel="noopener noreferrer">核对原文</Typography.Link>}
            {!!row.subaccount_updates?.length && <Collapse size="small" items={[{key:'details',label:`查看 ${row.subaccount_updates.length} 项明细编号变化`,children:<Space direction="vertical" size={2}>{row.subaccount_updates.map(detail=><Typography.Text key={detail.id} type={detail.blocked?'warning':undefined}>{detail.old_code} → {detail.code} {detail.name}{detail.blocked?'（编号冲突，暂不可同步）':''}</Typography.Text>)}</Space>}]} />}
          </Space> },
        ]} />
    </Space>
  </Modal>
}
