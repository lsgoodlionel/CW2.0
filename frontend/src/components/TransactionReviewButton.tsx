import {Button,Checkbox,Modal,Space,message} from 'antd'
import {http} from '../api'
export default function TransactionReviewButton({detail,onDone}:{detail:any;onDone:()=>Promise<void>}){
 return <Button disabled={!!detail.proposal.review_issues?.length} onClick={()=>{let confirmedSales=false;Modal.confirm({title:'确认已核对原账单、资金方向、金额、科目、归期和附件？',content:<Space direction="vertical"><span>只记录人工复核，不自动过账；分录、附件、规则或税务口径变化须重新复核。</span>{detail.proposal.sales_confirmation_required&&<Checkbox onChange={e=>{confirmedSales=e.target.checked}}>已核本期销售履约、适用税率与免税事项，确认当前收入和税额分拆</Checkbox>}</Space>,onOk:async()=>{if(detail.proposal.sales_confirmation_required&&!confirmedSales){message.warning('请先核实并确认本期履约及税务口径');throw new Error('请先确认业务事实')}await http.post('/transaction-feed/'+detail.id+'/review',{confirmed_sales_treatment:confirmedSales});message.success('当前草稿复核已记录');await onDone()}})}}>确认当前草稿复核</Button>
}
