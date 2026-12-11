import {useEffect,useState} from 'react'
import {Alert,Button,Card,Descriptions,Space,Table,Tag,Typography} from 'antd'
import {http} from '../api'
export default function AlipayMessageSettings(){
 const [data,setData]=useState<any>(),[busy,setBusy]=useState(false)
 async function load(){setBusy(true);try{setData((await http.get('/platform/payments/messages')).data)}finally{setBusy(false)}}
 useEffect(()=>{void load()},[])
 const states:Record<string,string>={received:'已验签待处理',routed:'已分类分发',needs_review:'需运营核对',ignored:'非本系统产品，已留存不群发'}
 return <Card size="small" title="FROM平台消息 · 站内与邮件通知" extra={<Button loading={busy} onClick={()=>void load()}>刷新接收记录</Button>}>
 <Alert type="warning" showIcon message="消息订阅方式必须与接收端一致" description={data?.setup}/>
 <Descriptions column={1} size="small" style={{marginTop:12}}><Descriptions.Item label="应用网关（HTTP）"><Typography.Text copyable>{data?.gateway_url}</Typography.Text></Descriptions.Item><Descriptions.Item label="接收结果">先RSA2验签和幂等留存，再后台核对原订单/申请；不按通知直接执行扣款、退款、开票或撤销服务期。相同notify_id不重复发信。</Descriptions.Item><Descriptions.Item label="收件范围">平台：当前启用且邮箱已验证的超级管理员；租户：已核实原业务对应企业的管理员站内消息，以及该企业已验证通知邮箱（否则回退已验证管理员邮箱）。发送前再校验身份。</Descriptions.Item></Descriptions>
 <Alert style={{marginBottom:12}} type="info" message={`消息：待处理 ${data?.health?.messages?.received||0}，待运营核验 ${data?.health?.messages?.needs_review||0}；邮件：待发 ${data?.health?.mail?.queued||0}，失败 ${data?.health?.mail?.failed||0}。SMTP受理不等于本人收件。`}/>
 <Table<any> size="small" rowKey="scene" pagination={false} dataSource={data?.transports||[]} columns={[{title:'场景',dataIndex:'scene'},{title:'采用方式',dataIndex:'choice'},{title:'选择依据',dataIndex:'reason'}]}/>
 <Table<any> size="small" rowKey="method" pagination={{pageSize:5}} dataSource={data?.routes||[]} scroll={{x:700}} columns={[{title:'消息类别',dataIndex:'title'},{title:'接收对象与依据',dataIndex:'audience'},{title:'动作边界',dataIndex:'effect'}]}/>
 <Table<any> size="small" rowKey="id" pagination={{pageSize:5}} dataSource={data?.events||[]} scroll={{x:700}} columns={[{title:'消息接口',dataIndex:'method'},{title:'状态',render:(_,r)=><Tag>{states[r.state]||r.state}</Tag>},{title:'处理结果',dataIndex:'result'},{title:'租户编号',dataIndex:'tenant_id'}]}/>
 <Space><Button href="https://opendocs.alipay.com/common/02km9j" target="_blank" rel="noreferrer">官方接入说明</Button><Button href="/platform?tab=notifications">邮件模板与发送记录</Button></Space>
 </Card>
}
