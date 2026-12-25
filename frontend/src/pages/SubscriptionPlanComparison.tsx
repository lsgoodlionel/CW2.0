import {Button,Table,Tag} from 'antd'

export const planModuleNames = {
 expense_apply:'费用申请',expense:'费用报销',contract:'合同管理',tax:'税务管理',
}
type PlanModule = keyof typeof planModuleNames
export type PlanLimits = {max_members:number;monthly_manual_vouchers:number;modules:PlanModule[]|null}

export function describePlanModules(limits?:PlanLimits|null) {
 const modules=limits?.modules
 const choices=Object.entries(planModuleNames) as [PlanModule,string][]
 const available=choices.filter(([module])=>modules==null||modules.includes(module)).map(([,name])=>name)
 const unavailable=choices.filter(([module])=>modules!=null&&!modules.includes(module)).map(([,name])=>name)
 return {
  available,
  unavailable,
  summary: modules==null?'全部':available.join('、')||'仅基础账务',
 }
}
export const planSuggestions:Record<string,{seats:number;limits:PlanLimits}> = {
 standard:{seats:3,limits:{max_members:5,monthly_manual_vouchers:200,modules:[]}},
 pro:{seats:10,limits:{max_members:15,monthly_manual_vouchers:1500,modules:['expense_apply','expense','contract']}},
 enterprise:{seats:0,limits:{max_members:0,monthly_manual_vouchers:0,modules:null}},
}

export type ComparablePlan = {
 code:string; name:string; price:string|number; billing_cycle:string; max_users:number
 is_active:boolean; note:string; plan_limits?:PlanLimits|null
}

export default function SubscriptionPlanComparison({plans,selected,onSelect}:{
 plans:ComparablePlan[];selected?:string;onSelect:(code:string)=>void;
}){
 return <Table size="small" rowKey="code" dataSource={plans} pagination={false} scroll={{x:800}} columns={[
  {title:'套餐',render:(_,p)=><>{p.name}{selected===p.code&&<Tag color="blue">已选</Tag>}</>},
  {title:'人民币价格',render:(_,p)=>Number(p.price)>0?`¥${p.price} / ${p.billing_cycle==='month'?'月':'年'}`:'人工开通'},
  {title:'启用人数',dataIndex:'max_users',render:v=>v||'不限'},
  {title:'账号总数（含停用）',render:(_,p)=>p.plan_limits?.max_members||'不限'},
  {title:'手工新增凭证',render:(_,p)=>p.plan_limits?.monthly_manual_vouchers?
   `当月凭证达到 ${p.plan_limits.monthly_manual_vouchers} 张后停增`:'不限'},
  {title:'可录入与处理的扩展功能',render:(_,p)=>describePlanModules(p.plan_limits).summary},
  {title:'套餐说明',dataIndex:'note'},
  {title:'选择',render:(_,p)=><Button size="small" type={selected===p.code?'primary':'default'}
   onClick={()=>onSelect(p.code)}>{selected===p.code?'已选':'选择套餐'}</Button>},
 ]}/>
}
