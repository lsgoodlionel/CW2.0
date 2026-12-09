import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Space,Statistic,Table,Tag} from 'antd'
import {http} from '../api'
export default function PlatformOverview(){
 const [data,setData]=useState<any>(null)
 const [audit,setAudit]=useState<any[]>([])
 async function load(){const [overview,records]=await Promise.all([http.get('/platform/overview'),http.get('/platform/audit')]);setData(overview.data);setAudit(records.data)}
 useEffect(()=>{void load()},[])
 if(!data)return <Card loading/>
 const s=data.summary,h=data.server
 return <Space direction="vertical" style={{width:'100%'}}>
  <Alert showIcon type="info" message="平台运营与企业财务隔离" description={data.privacy}/>
  <Button onClick={()=>void load()}>刷新运营统计</Button>
  <Space wrap>{[['账套/租户',s.tenants],['有效租户',s.active_tenants],['平台账号',s.users],['启用账号',s.active_users],['成员关系',s.memberships],['凭证数量',s.vouchers],['附件数量',s.attachments],['收集原件数量',s.originals],['平台订阅订单',s.platform_orders],['平台已收款（元）',s.platform_paid_amount]].map(([name,value])=><Card key={name} size="small"><Statistic title={name} value={value}/></Card>)}</Space>
  <Card title="服务运行概况（只读，不展示敏感日志/连接串）"><Descriptions column={2} items={[
   {key:'db',label:'数据库连接',children:h.database_ok?'正常':'异常'},
   {key:'up',label:'进程运行',children:Math.floor(h.uptime_seconds/60)+' 分钟'},
   {key:'disk',label:'磁盘使用',children:<Tag color={h.disk_used_percent>=90?'red':'green'}>{h.disk_used_percent}% · 可用 {(h.disk_free/1024**3).toFixed(1)} GB</Tag>},
   {key:'requests',label:'近5分钟请求',children:h.requests_last_5m},
   {key:'error',label:'近5分钟服务错误',children:h.errors_5xx},
   {key:'latency',label:'请求耗时P95',children:h.latency_p95_ms===null?'暂无':h.latency_p95_ms+' ms'},
   {key:'version',label:'运行版本',children:data.version},
   {key:'build',label:'构建提交',children:data.build_commit||'本地未注入'},
  ]}/></Card>
  <Table<any> rowKey="id" dataSource={data.tenants} pagination={{pageSize:20}} columns={[
   {title:'租户名称',dataIndex:'name'},{title:'支持/对账编码',dataIndex:'code',render:v=>v||'待自动分配'},
   {title:'套餐',dataIndex:'plan'},{title:'账号成员数',dataIndex:'member_count'},
   {title:'凭证数量',dataIndex:'voucher_count'},{title:'附件数量',dataIndex:'attachment_count'},
   {title:'收集原件数',dataIndex:'original_count'},
  ]}/>
  <Card title="平台账号特殊维护记录"><Table<any> rowKey="id" size="small" dataSource={audit.filter(row=>row.target_user_id).slice(0,20)} pagination={{pageSize:5}} columns={[
   {title:'时间',dataIndex:'created_at'},{title:'操作人',dataIndex:'actor'},{title:'目标账号ID',dataIndex:'target_user_id'},{title:'企业ID',dataIndex:'tenant_id'},{title:'操作',dataIndex:'action'},{title:'异常原因',dataIndex:'reason'},
  ]}/></Card>
  <Alert type="warning" message="数量统计不代表财务审核结论；平台账号不能下载企业原件、查看凭证、访问企业交易密钥或切换成租户业务身份。需要记本运营企业账务时使用独立企业账号。"/>
 </Space>
}
