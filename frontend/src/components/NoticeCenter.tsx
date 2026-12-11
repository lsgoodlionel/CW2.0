import {useEffect,useState} from 'react'
import {Badge,Button,Drawer,Empty,List,Space,Tag,Typography} from 'antd'
import {BellOutlined} from '@ant-design/icons'
import {useNavigate} from 'react-router-dom'
import {http} from '../api'
import {localTime} from '../time'
export default function NoticeCenter(){
 const [open,setOpen]=useState(false),[data,setData]=useState<any>({items:[],unread:0}),[busy,setBusy]=useState(false),navigate=useNavigate()
 async function load(){setBusy(true);try{setData((await http.get('/notifications')).data)}catch{/* 保留已读到的消息；下次可见/手动刷新补取。 */}finally{setBusy(false)}}
 useEffect(()=>{const refresh=()=>{if(document.visibilityState==='visible')void load()};refresh();const timer=setInterval(refresh,30000);window.addEventListener('focus',refresh);document.addEventListener('visibilitychange',refresh);return()=>{clearInterval(timer);window.removeEventListener('focus',refresh);document.removeEventListener('visibilitychange',refresh)}},[])
 return <><Badge count={data.unread} size="small"><Button icon={<BellOutlined/>} onClick={()=>{setOpen(true);void load()}}>个人消息</Button></Badge>
 <Drawer title="个人消息 · 订阅与运营通知" open={open} onClose={()=>setOpen(false)} width={460} styles={{wrapper:{maxWidth:'100vw'}}} extra={<Button size="small" loading={busy} onClick={()=>void load()}>刷新</Button>}>
  {data.items.length?<List dataSource={data.items} renderItem={(row:any)=><List.Item><Space direction="vertical" style={{width:'100%'}}><Typography.Text strong>{!row.read_at&&<Tag color="blue">未读</Tag>}{row.title}</Typography.Text><span>{row.message}</span><Typography.Text type="secondary">{localTime(row.created_at)}</Typography.Text><Space>{!row.read_at&&<Button size="small" onClick={async()=>{await http.post('/notifications/'+row.id+'/read');await load()}}>标记已读</Button>}<Button size="small" type="link" onClick={async()=>{await http.post('/notifications/'+row.id+'/read');setOpen(false);navigate(row.link);await load()}}>查看原业务</Button></Space></Space></List.Item>}/>:<Empty description="暂无本身份可查看的订阅或运营消息"/>}
 </Drawer></>
}
