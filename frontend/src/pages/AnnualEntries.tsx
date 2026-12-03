import { useEffect, useState } from 'react'
import { Alert, Input, Table } from 'antd'
import { http } from '../api'

interface Result {rows:Record<string,string>[]; count:number; balance:string}

export default function AnnualEntries({year}:{year:number}) {
  const [query,setQuery] = useState({page:1,search:''})
  const [data,setData] = useState<Result>()
  const [error,setError] = useState('')
  useEffect(() => {
    let active = true
    setData(undefined)
    setError('')
    http.get<Result>('/tax/report/cit-annual/entries',{params:{year,...query}})
      .then(r=>{if(active) setData(r.data)})
      .catch(e=>{if(active) setError(e.response?.data?.detail || '取数失败，请重新查询')})
    return ()=>{active=false}
  },[year,query])
  return <>
    <Input.Search placeholder="查科目、明细、摘要或凭证号" maxLength={100} allowClear
      onSearch={search=>setQuery({page:1,search})}/>
    <p>当前账簿中已过账的损益分录，排除独立损益结转。账簿变化后请重新测算。点击凭证号查看原单。</p>
    {error && <Alert type="error" message={error}/>}
    {data && <p>匹配 {data.count} 行，筛选范围内贷减借合计 {data.balance} 元。</p>}
    <Table size="small" dataSource={data?.rows} loading={!error&&!data} scroll={{x:850}}
      pagination={{current:query.page,total:data?.count,pageSize:20,showSizeChanger:false,
        onChange:page=>setQuery({...query,page})}}
      columns={[{title:'日期',dataIndex:'date'}, {title:'凭证',render:(_,r)=>
        <a href={'/vouchers/'+r.voucher_id} target="_blank" rel="noreferrer">{r.no}</a>},
        ...Object.entries({account:'科目',detail:'明细',summary:'摘要',debit:'借方',credit:'贷方'})
          .map(([dataIndex,title])=>({dataIndex,title}))]}/>
  </>
}
