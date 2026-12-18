import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Form,Input,message,Space,Table,Tag,Typography} from 'antd'
import {http} from '../api'
export default function PlatformAgreements(){
 const [docs,setDocs]=useState<any[]>([]),[kind,setKind]=useState('service'),[form]=Form.useForm(),[busy,setBusy]=useState(false)
 async function load(){const {data}=await http.get('/platform/agreements');setDocs(data);return data}
 function fill(d:any){const current=d.versions.at(-1);form.setFieldsValue({title:current?.title||d.title,content:current?.content||d.template,publish:false,confirmed_review:false})}
 useEffect(()=>{void load().then(d=>fill(d[0]))},[])
 const selected=docs.find(d=>d.kind===kind)
 return <Space direction="vertical" style={{width:'100%'}}><Alert type="info" showIcon message="平台使用、隐私与自动续费协议" description="模板是维护起点。请按实际运营主体、供应商、收费和数据处理安排核对后发布；已发布版本永久留痕，不覆盖用户已同意的旧版本。新版本生效后新注册/下单须重新确认，旧自动续费暂停等待重签。"/>
 <Space>{docs.map(d=><Button key={d.kind} type={kind===d.kind?'primary':'default'} onClick={()=>{setKind(d.kind);fill(d)}}>{d.title}</Button>)}</Space>
 <Card size="small" title={selected?.title}><Form form={form} layout="vertical" onFinish={async values=>{setBusy(true);try{await http.put('/platform/agreements/'+kind,{...values,expected_revision:selected.revision});const next=await load();fill(next.find((d:any)=>d.kind===kind));message.success(values.publish?'新版本已发布，旧版本保留':'草案已保存，不向用户展示')}finally{setBusy(false)}}}>
 <Form.Item name="title" label="标题" rules={[{required:true}]}><Input maxLength={120}/></Form.Item><Form.Item name="content" label="协议正文（纯文本，不执行HTML）" rules={[{required:true,min:100}]}><Input.TextArea rows={14} maxLength={40000}/></Form.Item>
 <Form.Item name="publish" valuePropName="checked"><Checkbox>发布为当前有效版本（不勾选只保存草案）</Checkbox></Form.Item><Form.Item name="confirmed_review" valuePropName="checked"><Checkbox>已核对运营方信息、联系邮箱、当前业务与适用要求，确认本次发布内容</Checkbox></Form.Item><Button type="primary" htmlType="submit" loading={busy}>保存协议版本</Button>
 </Form></Card>
 <Table rowKey="id" size="small" dataSource={[...(selected?.versions||[])].reverse()} columns={[{title:'时间',dataIndex:'created_at'},{title:'标题',dataIndex:'title'},{title:'状态',render:(_:unknown,r:any)=><Tag color={r.published?'green':'default'}>{r.published?'已发布留存':'草案留存'}</Tag>},{title:'版本摘要',render:(_:unknown,r:any)=><Typography.Text copyable>{r.digest.slice(0,16)}</Typography.Text>}]} />
 </Space>
}
