import {Descriptions,Space,Typography} from 'antd'

export type StripeAmounts = {
 currency?:string;amount?:number;subtotal?:number|null;tax_amount?:number|null
 taxes?:{amount:number;taxable_amount:number|null;reason:string|null}[]
}

const reasons:Record<string,string>={
 standard_rated:'标准税率',reduced_rated:'优惠税率',zero_rated:'零税率',
 not_collecting:'未登记征收',not_subject_to_tax:'不属于征税范围',product_exempt:'商品免税',
 customer_exempt:'客户免税',reverse_charge:'反向计税',
}

export function stripeMoney(value:number,currency:string){
 const digits=['ISK','UGX'].includes(currency)?2:new Intl.NumberFormat('en',{style:'currency',currency}).resolvedOptions().maximumFractionDigits??2
 return `${currency} ${(value/10**digits).toFixed(digits)}`
}

export default function StripeInvoiceAmounts({invoice}:{invoice:StripeAmounts}){
 const money=(value:number)=>stripeMoney(value,invoice.currency||'CNY')
 return <Space direction="vertical">
  <Descriptions size="small" column={3}>
   <Descriptions.Item label="税前金额">{invoice.subtotal==null?'未提供':money(invoice.subtotal)}</Descriptions.Item>
   <Descriptions.Item label="税额">{invoice.tax_amount==null?'未提供':money(invoice.tax_amount)}</Descriptions.Item>
   <Descriptions.Item label="含税合计">{invoice.amount==null?'未提供':money(invoice.amount)}</Descriptions.Item>
  </Descriptions>
  {invoice.taxes?.map((row,index)=><Typography.Text key={index}>
   {money(row.amount)}{row.taxable_amount!=null?` · 计税基数 ${money(row.taxable_amount)}`:''}
   {row.reason?' · '+(reasons[row.reason]||'其他 Stripe 计税原因'):''}
  </Typography.Text>)}
 </Space>
}
