import dayjs from 'dayjs'
import {useEffect,useState} from 'react'
import {Alert,Button,Card,Checkbox,Descriptions,message,Modal,Space,Tag} from 'antd'
import {useSearchParams} from 'react-router-dom'
import {http} from '../api'
import AgreementConsent from '../components/AgreementConsent'
const STATES:Record<string,string>={pending:'待本人签约',active:'自动续费已开启',cancel_pending:'本地已停止，支付宝解约待确认',cancelled:'已取消',paused:'已暂停，须重新确认',restored:'恢复副本，扣款已暂停'}
export default function SubscriptionRenewal({current}:{current:any}){
 const [data,setData]=useState<any>(null),[open,setOpen]=useState(false),[quote,setQuote]=useState<any>(null),[agreements,setAgreements]=useState<Record<string,string>>({}),[confirmed,setConfirmed]=useState(false),[busy,setBusy]=useState(false),[params]=useSearchParams()
 async function load(){setData((await http.get('/billing/renewals')).data)}
 useEffect(()=>{void load()},[])
 useEffect(()=>{const id=params.get('renewal');if(id&&/^[a-f0-9]{32}$/.test(id))void refresh(id)},[params])
 async function refresh(id:string){setBusy(true);try{await http.post('/billing/renewals/'+id+'/refresh',{}, {timeout:30000});await load();message.info('已按支付宝验签协议结果核对')}finally{setBusy(false)}}
 return <Card title="自动续费" size="small" extra={<Button onClick={()=>void load()}>刷新</Button>}><Space direction="vertical" style={{width:'100%'}}>
 <Alert showIcon type="info" message="默认关闭，按次购买无需签约；取消不影响已付服务期" description={data?.available?'仅同套餐固定金额续费。扣款前默认提前至少5天站内和邮件提醒；提醒未发送或等待不足不扣款。签约回跳后须查得支付宝有效协议，才能开启。':'支付宝商家扣款暂未开放，请使用上方手动续费。普通扫码仅确认本次付款；企业商家账单授权仅用于查账。自动扣款须取得产品和场景准入，并由付款人另行签约。'}/>
 <Button disabled={!data?.available||!current?.expires_at||busy} onClick={async()=>{setQuote((await http.post('/billing/quote',{plan_code:current.plan})).data);setConfirmed(false);setAgreements({});setOpen(true)}}>开通支付宝自动续费</Button>
 {data?.items.map((r:any)=><Card key={r.id} size="small"><Descriptions column={{xs:1,md:3}} items={[{key:'s',label:'状态',children:<Tag>{STATES[r.state]||'待核验'}</Tag>},{key:'p',label:'套餐及每期金额',children:(r.plan?.name||'')+' · ¥'+(r.amount_fen/100).toFixed(2)},{key:'d',label:'下一扣款日期',children:r.next_charge_date}]}/><div>{r.message}</div><Space>{r.state==='pending'&&<Button onClick={async()=>{const {data}=await http.post('/billing/renewals/'+r.id+'/checkout');window.location.assign(data.url)}}>继续本人签约</Button>}<Button loading={busy} disabled={['cancelled','restored'].includes(r.state)} onClick={()=>void refresh(r.id)}>核对签约 / 解约</Button><Button danger disabled={['cancelled','restored'].includes(r.state)} onClick={()=>Modal.confirm({title:'取消后续自动续费？',content:'立即停止本地新扣款，再向支付宝解约。已发出的扣款继续核对，已付服务期保留。',onOk:async()=>{await http.post('/billing/renewals/'+r.id+'/cancel',{}, {timeout:30000});await load()}})}>取消自动续费</Button></Space></Card>)}
 </Space><Modal title="本人确认支付宝自动续费" open={open} onCancel={()=>setOpen(false)} footer={null}><Space direction="vertical" style={{width:'100%'}}>
 <Alert type="warning" message={`${quote?.plan?.name||''} · 每${quote?.plan?.billing_cycle==='year'?'年':'月'} ¥${((quote?.amount_fen||0)/100).toFixed(2)}`} description="按当前服务期确定下一扣款日；支付宝按每月1–28日约定扣款，月底到期可提前至28日，已付服务期仍顺延。日期不足提前提醒期时须先手动续费。付款人须在官方页面自主签约。"/>
 <Descriptions column={1} items={[{key:'next',label:'下次约定扣款日',children:quote?.current?.expires_at?dayjs(quote.current.expires_at).add(1,'day').date(Math.min(dayjs(quote.current.expires_at).add(1,'day').date(),28)).format('YYYY-MM-DD'):'待核对'},{key:'cancel',label:'取消入口',children:'本页自动续费→取消自动续费；也可在支付宝授权管理解除'}]}/>
 <AgreementConsent kinds={['service','privacy','renewal']} value={agreements} onChange={setAgreements}/>
 <Checkbox checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}>明确开通自动续费，知晓固定金额、提醒和随时取消入口</Checkbox>
 <Button type="primary" loading={busy} disabled={!confirmed||Object.keys(agreements).length!==3} onClick={async()=>{setBusy(true);try{const {data:created}=await http.post('/billing/renewals',{plan_code:current.plan,quote_token:quote.quote_token,agreements,confirmed});await load();window.location.assign(created.checkout.url)}finally{setBusy(false)}}}>前往支付宝本人签约（不立即扣款）</Button>
 </Space></Modal></Card>
}
