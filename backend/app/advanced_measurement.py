"""CAS25 PAA/VFA及CAS22 POCI/多路径回收，纯参数测算，不写账或代签。"""
from datetime import date, timedelta
import calendar
from decimal import Decimal, localcontext
from io import BytesIO
from typing import Literal
from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from . import models
from .database import get_db
from .financial_rules import _tenant
from .report_disclosures import _read

VERSION='2026.12.4-advanced-measurement-2'
Z=Decimal(0);O=Decimal(1)
SOURCES=[dict(title='保险合同准则（财会〔2020〕20号）',url='https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/202202/t20220224_3790240.htm',articles='第39—49条直接参与分红/亏损，第50—57条保费分配法'),dict(title='金融工具确认和计量（财会〔2017〕7号）',url='https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170908_2694655.htm',articles='第39、47、57及59条：信用调整利率、累计损失变动及信用减值现金短缺')]
class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False,str_strip_whitespace=True)
class Evidence(Strict):
    source_ref:str=Field(default='',max_length=1000,title='参数/判断来源')
    complete:bool=Field(default=False,title='资料及口径已核实完整')
Money=Decimal|None

def money(title,nonnegative=False):return Field(default=None,ge=0 if nonnegative else None,max_digits=24,decimal_places=6,title=title)
def _n(v):
    if v is None:return None
    return format(v.quantize(Decimal('.000000000001')),'f').rstrip('0').rstrip('.') if v else '0'
def _proof(obj,label,pending):
    if not obj.source_ref:pending.append(label+'缺来源')
    if not obj.complete:pending.append(label+'资料尚未确认完整')
def _required(obj,fields,pending):
    missing=[type(obj).model_fields[k].title or k for k in fields if getattr(obj,k) is None]
    if missing:pending.append('尚缺实际数值：'+'、'.join(missing))
    return not missing

def _yes(obj,fields,pending):
    for key,label in fields:
        if not getattr(obj,key):pending.append(label+'尚未核实')

class Payment(Evidence):
    key:str=Field(min_length=1,max_length=100,title='事件唯一编号')
    paid_on:date=Field(title='支付/回收日期')
    amount:Decimal=Field(ge=0,max_digits=24,decimal_places=6,title='给付或回收总额')
    recovery_cost:Decimal=Field(default=Z,ge=0,max_digits=24,decimal_places=6,title='同笔回收处置成本（保险给付应为零）')
class Path(Evidence):
    key:str=Field(min_length=1,max_length=100,title='情景唯一编号')
    probability:Decimal=Field(ge=0,le=1,max_digits=12,decimal_places=10,title='情景概率（小数）')
    payments:list[Payment]=Field(default_factory=list,max_length=500,title='未来逐笔回收/处置成本')
    @model_validator(mode='after')
    def unique(self):
        if len({p.key for p in self.payments})!=len(self.payments):raise ValueError('同一情景事件编号不得重复')
        return self
class ClaimPayment(Payment):
    incurred_on:date|None=Field(default=None,title='赔案实际发生日（第56条一年期起点）')
    annual_spot_rate:Decimal|None=Field(default=None,gt=-1,le=10,max_digits=14,decimal_places=10,title='该给付期限年有效即期利率（优先于单一利率）')
class RiskPeriod(Evidence):
    starts_on:date=Field(title='风险释放起日')
    ends_on:date=Field(title='风险释放止日')
    weight:Decimal=Field(ge=0,max_digits=24,decimal_places=6,title='本段预期服务费用权重')
    @model_validator(mode='after')
    def ordered(self):
        if self.starts_on>self.ends_on:raise ValueError('风险期间顺序不正确')
        return self
class PAA(Evidence):
    group_id:str=Field(default='',max_length=100,title='合同组编号')
    coverage_start:date|None=Field(default=None,title='责任期起日')
    coverage_end:date|None=Field(default=None,title='责任期止日')
    period_start:date|None=Field(default=None,title='本期服务起日')
    period_end:date|None=Field(default=None,title='本期服务止日')
    longest_contract_months:int|None=Field(default=None,ge=1,le=1200,strict=True,title='组内单份合同最长责任月数')
    approximation_basis:str=Field(default='',max_length=2000,title='超过一年时与一般模型无重大差异的测算依据')
    cashflow_volatility_not_significant:bool=Field(default=False,title='赔案前履约现金流不存在重大变动预期')
    contract_scope_source_ref:str=Field(default='',max_length=1000,title='签发人角色、合同边界与分组依据')
    opening_lrc_excluding_loss:Money=money('期初未到期责任（不含亏损部分）')
    opening_loss_component:Money=money('期初亏损部分',True)
    premiums_received:Money=money('本期已收保费',True)
    acquisition_cash:Money=money('本期保险获取现金流',True)
    opening_acquisition_asset:Money=money('期初尚未摊销获取现金流资产',True)
    acquisition_policy:Literal['capitalize','expense']='capitalize'
    acquisition_amortization:Money=money('本期获取现金流摊销',True)
    financing_adjustment:Money=money('按初始确认利率核定的融资调整')
    financing_source_ref:str=Field(default='',max_length=1000,title='初始利率/融资测算或一年内豁免依据')
    investment_component:Money=money('本期支付或转入赔款负债的投资成分',True)
    adjusted_premiums_total:Money=money('完整责任期扣除投资成分及融资调整后的已收和预计保费',True)
    revenue_method:Literal['time','expected_service']='time'
    risk_periods:list[RiskPeriod]=Field(default_factory=list,max_length=500,title='非均匀风险释放的连续完整分段')
    revenue_pattern_source_ref:str=Field(default='',max_length=1000,title='风险释放模式及保费总额测算来源')
    loss_indicator:bool|None=Field(default=None,title='实际资料是否显示可能亏损')
    fulfilment_remaining:Money=money('当日未到期责任履约现金流（含风险调整）')
    loss_assessment_source_ref:str=Field(default='',max_length=1000,title='亏损迹象及履约现值测算依据')
    incurred_claims:list[ClaimPayment]=Field(default_factory=list,max_length=500,title='已发生赔款的未来逐笔给付')
    claims_complete:bool=Field(default=False,title='已发生赔款含零赔案完整性已核实')
    claims_discount_exemption:bool=Field(default=False,title='已发生赔款一年内结清且选择一致豁免折现')
    claims_annual_rate:Decimal|None=Field(default=None,gt=-1,le=10,max_digits=14,decimal_places=10,title='已发生赔款年有效折现率')
    claims_rate_source_ref:str=Field(default='',max_length=1000,title='已发生赔款折现曲线/金融风险或一年豁免依据')
    claims_risk_adjustment:Money=money('已发生赔款非金融风险调整',True)
    claims_ra_source_ref:str=Field(default='',max_length=1000,title='已发生赔款风险调整测算依据')
    @model_validator(mode='after')
    def unique(self):
        if len({p.key for p in self.incurred_claims})!=len(self.incurred_claims):raise ValueError('赔案给付事件编号不得重复')
        return self
class Unit(Evidence):
    key:str=Field(min_length=1,max_length=100,title='责任单元编号')
    period:Literal['current','future']=Field(title='当期或未来服务')
    units:Decimal=Field(ge=0,max_digits=24,decimal_places=6,title='责任单元')
class VFA(Evidence):
    group_id:str=Field(default='',max_length=100,title='合同组编号')
    underlying_identified:bool=False
    policyholder_substantial_returns:bool=False
    benefits_substantially_vary:bool=False
    scope_source_ref:str=Field(default='',max_length=1000,title='合同开始日三项直接参与分红条件及非再保险依据')
    is_reinsurance:bool=False
    opening_csm:Money=money('期初合同服务边际',True)
    opening_loss:Money=money('未来服务变动前亏损部分',True)
    additions:Money=money('本期归入合同对CSM的影响',True)
    fx:Money=money('CSM汇兑变动')
    underlying_opening:Money=money('期初基础项目公允价值',True)
    underlying_closing:Money=money('期末基础项目公允价值',True)
    entity_share_opening:Decimal|None=Field(default=None,ge=0,le=1,max_digits=12,decimal_places=10,title='期初企业享有份额比例')
    entity_share_closing:Decimal|None=Field(default=None,ge=0,le=1,max_digits=12,decimal_places=10,title='期末企业享有份额比例')
    share_change_source_ref:str=Field(default='',max_length=1000,title='企业份额变化及基础项目估值/外部现金流依据')
    entity_distributions:Money=money('企业份额中本期已分配回报',True)
    entity_injections:Money=money('企业份额中本期外部新增投入',True)
    future_service_adverse_change:Money=money('不随基础项目变动的未来服务履约现金流增加额（有利为负）')
    future_service_source_ref:str=Field(default='',max_length=1000,title='未来服务与本期服务/金融变动划分依据')
    closing_nonunderlying_fulfilment:Money=money('期末不随基础项目回报变动的履约现金流（含风险调整）')
    risk_mitigation_elected:bool=False
    eligible_financial_change:Money=money('可适用风险缓释的金融影响（有利CSM为正）')
    mitigation_to_profit:Money=money('选择不调整CSM的金融影响（有利CSM为正）')
    written_risk_strategy:bool=False
    economic_offset:bool=False
    credit_risk_not_dominant:bool=False
    mitigation_source_ref:str=Field(default='',max_length=1000,title='书面策略/经济抵销/信用风险及逐项缓释计算依据')
    loss_service_allocation:Money=money('本期未来给付现值转出分摊至亏损部分')
    loss_risk_release:Money=money('本期风险释放分摊至亏损部分')
    loss_finance_allocation:Money=money('本期金融变动增加亏损部分（减少为负）')
    loss_allocation_source_ref:str=Field(default='',max_length=1000,title='第48条亏损分摊方法、实际发生与期末发生零分摊依据')
    units:list[Unit]=Field(default_factory=list,max_length=500,title='当期与未来责任单元')
    @model_validator(mode='after')
    def unique(self):
        if len({u.key for u in self.units})!=len(self.units):raise ValueError('责任单元编号不得重复')
        return self
class Credit(Evidence):
    instrument_id:str=Field(default='',max_length=100,title='金融工具编号')
    original_on:date|None=Field(default=None,title='初始确认日')
    opening_on:date|None=Field(default=None,title='本期起日（上次计量日）')
    final_recovery_on:date|None=Field(default=None,title='有合同/法定依据的最终回收日')
    annual_rate:Decimal|None=Field(default=None,gt=-1,le=10,max_digits=14,decimal_places=10,title='年有效利率（POCI须信用调整）')
    rate_basis_confirmed:bool=Field(default=False,title='原实际/信用调整年有效利率与actual/365基础一致')
    rate_source_ref:str=Field(default='',max_length=1000,title='原实际利率/信用调整实际利率及计量依据')
    credit_status_source_ref:str=Field(default='',max_length=1000,title='初始信用减值/本期信用减值事实及权利证明')
    initial_purchase_price:Money=money('POCI初始确认价格（含实际利率组成费用）',True)
    initial_expected:list[Payment]=Field(default_factory=list,max_length=500,title='POCI初始预期净回收（含初始信用损失）')
    actual_receipts:list[Payment]=Field(default_factory=list,max_length=1000,title='初始至本期已实际回收的逐笔记录')
    actual_receipts_complete:bool=False
    opening_net_book:Money=money('本期起点摊余成本净额')
    opening_cumulative_allowance:Money=money('POCI起点初始后累计准备（允许负数）')
    current_gross_book:Money=money('普通第三阶段本期账面余额',True)
    expected_paths:list[Path]=Field(default_factory=list,max_length=100,title='本期未来多路径回收')
    cashflow_modification:bool=False
    derecognition_not_required:bool=False
    modification_source_ref:str=Field(default='',max_length=1000,title='现金流修改未终止确认及损益处理依据')
    @model_validator(mode='after')
    def unique(self):
        for rows in (self.initial_expected,self.actual_receipts):
            if len({p.key for p in rows})!=len(rows):raise ValueError('同一现金流清单事件编号不得重复')
        if len({p.key for p in self.expected_paths})!=len(self.expected_paths):raise ValueError('未来情景编号不得重复')
        return self
class MeasurementIn(Strict):
    year:int=Field(ge=2019,le=2100,strict=True,title='底稿年度')
    measurement_date:date=Field(title='资产负债表日')
    currency:str=Field(default='CNY',pattern=r'^[A-Z]{3}$',title='输入币种')
    unit:Literal['yuan','ten_thousand_yuan']='yuan'
    kind:Literal['paa','vfa','poci','stage3']=Field(title='高级计量类型')
    paa:PAA|None=None
    vfa:VFA|None=None
    poci:Credit|None=None
    stage3:Credit|None=None
    @model_validator(mode='after')
    def selected(self):
        if self.measurement_date.year!=self.year:raise ValueError('底稿年度与计量日不一致')
        if any(getattr(self,k) is not None for k in ('paa','vfa','poci','stage3') if k!=self.kind):raise ValueError('只允许所选计量类型的参数')
        return self


def _paa(data,payload,scale,pending):
    result={};rows=[];checks={}
    _proof(data,'保费分配参数',pending)
    if not data.group_id or not data.contract_scope_source_ref:pending.append('缺合同组及签发/分组/边界依据')
    dates=[data.coverage_start,data.coverage_end,data.period_start,data.period_end]
    date_ok=all(dates)
    if not date_ok:pending.append('责任期与本期起止日期尚缺')
    elif not (data.coverage_start<=data.period_start<=data.period_end<=data.coverage_end and data.period_end==payload.measurement_date):pending.append('本期须在完整责任期内且止于计量日');date_ok=False
    if data.longest_contract_months is None:pending.append('须核实组内最长单份合同责任期')
    elif data.longest_contract_months>12 and (not data.approximation_basis or not data.cashflow_volatility_not_significant):pending.append('超过一年须提供与一般模型无重大差异及赔案前变动不重大依据')
    if data.acquisition_policy=='expense' and (data.longest_contract_months is None or data.longest_contract_months>12):pending.append('获取现金流立即费用化选择仅适用各合同责任期不超过一年')
    fields=['opening_lrc_excluding_loss','opening_loss_component','premiums_received','acquisition_cash','acquisition_amortization','financing_adjustment','investment_component','adjusted_premiums_total','claims_risk_adjustment']
    values_ok=_required(data,fields,pending)
    for f,label in [('financing_source_ref','融资调整'),('revenue_pattern_source_ref','收入分配'),('loss_assessment_source_ref','亏损评估'),('claims_rate_source_ref','赔款折现/豁免'),('claims_ra_source_ref','赔款风险调整')]:
        if not getattr(data,f):pending.append(label+'缺来源')
    if data.loss_indicator is None:pending.append('亏损迹象未知')
    ratio=None
    if date_ok:
        if data.revenue_method=='time':ratio=Decimal((data.period_end-data.period_start).days+1)/Decimal((data.coverage_end-data.coverage_start).days+1)
        else:
            periods=sorted(data.risk_periods,key=lambda x:x.starts_on);valid=bool(periods);selected=Z
            if not periods or periods[0].starts_on!=data.coverage_start or periods[-1].ends_on!=data.coverage_end:pending.append('非均匀释放须覆盖完整责任期');valid=False
            for index,period in enumerate(periods):
                _proof(period,'风险释放分段',pending)
                if index and (period.starts_on-periods[index-1].ends_on).days!=1:pending.append('风险释放分段重叠或不连续');valid=False
                overlap=period.starts_on<=data.period_end and period.ends_on>=data.period_start
                if overlap and not(data.period_start<=period.starts_on<=period.ends_on<=data.period_end):pending.append('本期跨越非均匀风险分段，须按真实风险明细细分，不按天数猜分');valid=False
                if overlap:selected+=period.weight
            total=sum((p.weight for p in periods),Z)
            if total<=0:pending.append('风险释放权重合计须为正');valid=False
            if valid:ratio=selected/total
    if data.opening_acquisition_asset is not None and data.acquisition_cash is not None and data.acquisition_amortization is not None:
        if data.acquisition_policy=='capitalize' and data.acquisition_amortization>data.opening_acquisition_asset+data.acquisition_cash:pending.append('获取现金流摊销超过期初资产与本期资本化现金流合计')
        if data.acquisition_policy=='expense' and data.opening_acquisition_asset:pending.append('立即费用化策略与已有未摊销获取资产矛盾，须先核定会计政策及归属')
    elif data.acquisition_policy=='capitalize' and (data.acquisition_cash or data.acquisition_amortization):pending.append('资本化/摊销须有期初未摊销获取现金流资产')
    if data.acquisition_policy=='expense' and data.acquisition_amortization not in (None,Z):pending.append('立即费用化时不能再次摊销同一获取现金流')
    if values_ok and ratio is not None:
        revenue=data.adjusted_premiums_total*ratio*scale
        acq=data.acquisition_cash*scale if data.acquisition_policy=='capitalize' else Z
        baseline=(data.opening_lrc_excluding_loss+data.premiums_received+data.acquisition_amortization+data.financing_adjustment-data.investment_component)*scale-acq-revenue
        loss=None
        if data.fulfilment_remaining is not None:loss=max(data.fulfilment_remaining*scale-baseline,Z)
        elif data.loss_indicator or data.opening_loss_component:pending.append('存在亏损迹象或期初亏损部分须给当日剩余履约现金流，不得以勾选无亏损清零')
        else:loss=Z
        if loss is not None and data.loss_indicator is False and loss>0:pending.append('已给数值显示亏损，与无亏损判断冲突')
        result.update(revenue=_n(revenue),lrc_before_loss=_n(baseline),loss_component=_n(loss),loss_change=_n(loss-data.opening_loss_component*scale) if loss is not None else None,lrc=_n(baseline+loss) if loss is not None else None)
    lic=Z;claim_valid=True
    if not data.claims_complete:pending.append('已发生赔款清单（包括确无赔案）尚未核实')
    for payment in data.incurred_claims:
        _proof(payment,'赔款'+payment.key,pending)
        if payment.incurred_on is None or payment.incurred_on>payload.measurement_date:
            pending.append('赔款'+payment.key+'缺实际发生日或发生日晚于计量日，不能按计量日替代赔案发生日');claim_valid=False;continue
        days=(payment.paid_on-payload.measurement_date).days
        if days<0 or days>36600 or payment.recovery_cost:pending.append('已发生赔款须列未来100年内给付，不能夹带回收费用');claim_valid=False;continue
        if data.claims_discount_exemption:
            anniversary=date(payment.incurred_on.year+1,payment.incurred_on.month,min(payment.incurred_on.day,calendar.monthrange(payment.incurred_on.year+1,payment.incurred_on.month)[1]))
            if payment.paid_on>anniversary:pending.append('第56条豁免折现仅适用赔案实际发生后一年内支付，老赔案不能从计量日重新起算');claim_valid=False;continue
            pv=payment.amount*scale
        else:
            rate=payment.annual_spot_rate if payment.annual_spot_rate is not None else data.claims_annual_rate
            if rate is None:pending.append('赔款未豁免时缺对应期限实际即期利率');claim_valid=False;continue
            pv=payment.amount*scale/(O+rate)**(Decimal(days)/365)
        lic+=pv;rows.append(dict(item=payment.key,date=payment.paid_on.isoformat(),amount=_n(payment.amount*scale),present_value=_n(pv),source_ref=payment.source_ref))
    if claim_valid and data.claims_risk_adjustment is not None:
        lic+=data.claims_risk_adjustment*scale;result['incurred_claims_liability']=_n(lic)
        if result.get('lrc') is not None:result['total_insurance_liability']=_n(Decimal(result['lrc'])+lic)
    return result,rows,checks


def _vfa(data,payload,scale,pending):
    result={};rows=[];checks={};_proof(data,'浮动收费参数',pending)
    _yes(data,[('underlying_identified','清晰基础项目'),('policyholder_substantial_returns','保单人分享大部分回报'),('benefits_substantially_vary','给付随基础项目实质变动')],pending)
    if not data.group_id or not data.scope_source_ref or data.is_reinsurance:pending.append('须有合同开始日适用三条件及签发合同依据；再保险不适用VFA')
    for f,label in [('share_change_source_ref','基础项目估值及份额'),('future_service_source_ref','未来服务变动')]:
        if not getattr(data,f):pending.append(label+'缺来源')
    fields=['opening_csm','opening_loss','additions','fx','underlying_opening','underlying_closing','entity_share_opening','entity_share_closing','entity_distributions','entity_injections','future_service_adverse_change','closing_nonunderlying_fulfilment','eligible_financial_change','mitigation_to_profit']
    ok=_required(data,fields,pending)
    for unit in data.units:_proof(unit,'责任单元'+unit.key,pending)
    current=sum((u.units for u in data.units if u.period=='current'),Z);total=sum((u.units for u in data.units),Z)
    if total<=0 or not any(u.period=='current' for u in data.units):pending.append('须有当期及未来责任单元，合计为正');ok=False
    if not ok:return result,rows,checks
    if data.opening_csm and data.opening_loss:pending.append('同组CSM与未来服务变动前亏损部分不能同时为正')
    if data.opening_loss and data.additions:pending.append('亏损组新增合同影响须先另核分组与亏损，不与旧亏损直接抵消')
    if data.risk_mitigation_elected:
        _yes(data,[('written_risk_strategy','书面风险策略'),('economic_offset','经济抵销'),('credit_risk_not_dominant','信用风险不占主导')],pending)
        if not data.mitigation_source_ref:pending.append('缺第43条风险缓释选用及逐项测算依据')
        eligible=data.eligible_financial_change;chosen=data.mitigation_to_profit
        if abs(chosen)>abs(eligible) or chosen*eligible<0:pending.append('不调整CSM的缓释金融影响超过同向合格金融影响')
    elif data.mitigation_to_profit:pending.append('未选择风险缓释不得将已知金额排除CSM')
    share_change=(data.underlying_closing*data.entity_share_closing-data.underlying_opening*data.entity_share_opening+data.entity_distributions-data.entity_injections)*scale
    service_change=share_change-data.future_service_adverse_change*scale-data.mitigation_to_profit*scale
    available=(data.opening_csm+data.additions+data.fx)*scale
    if available<0:pending.append('新增/汇兑后CSM为负，须核对分组及币种');return result,rows,checks
    old_loss=data.opening_loss*scale
    if service_change>=0:loss_reversed=min(old_loss,service_change);pre=available+service_change-loss_reversed;loss_added=Z
    else:loss_added=max(-service_change-available,Z);pre=max(available+service_change,Z);loss_reversed=Z
    loss_after_change=old_loss+loss_added-loss_reversed
    loss_closing=None
    if loss_after_change or any(getattr(data,k) is not None for k in ['loss_service_allocation','loss_risk_release','loss_finance_allocation']):
        if _required(data,['loss_service_allocation','loss_risk_release','loss_finance_allocation'],pending):
            if not data.loss_allocation_source_ref:pending.append('缺第48条亏损分摊的实际发生及系统方法依据')
            loss_closing=loss_after_change-data.loss_service_allocation*scale-data.loss_risk_release*scale+data.loss_finance_allocation*scale
            if loss_closing<0:pending.append('亏损分摊使亏损部分为负，不能溢出转作保险服务收入')
    else:loss_closing=Z
    release=pre*current/total;closing=pre-release
    fulfilment=data.underlying_closing*(O-data.entity_share_closing)*scale+data.closing_nonunderlying_fulfilment*scale
    result=dict(entity_underlying_return=_n(share_change),future_service_csm_change=_n(service_change),loss_added=_n(loss_added),loss_reversed=_n(loss_reversed),closing_loss=_n(loss_closing),csm_before_service=_n(pre),csm_release=_n(release),csm_closing=_n(closing),remaining_fulfilment=_n(fulfilment),remaining_liability=_n(fulfilment+closing),mitigation_financial_impact=_n(data.mitigation_to_profit*scale))
    checks['CSM摊销与期末守恒']=_n(release+closing-pre)
    rows=[dict(item=u.key,period=u.period,units=_n(u.units),source_ref=u.source_ref) for u in data.units]
    return result,rows,checks


def _pv(payments,anchor,rate,scale,pending,label,final=None):
    value=Z;valid=True;rows=[]
    for p in payments:
        _proof(p,label+p.key,pending);days=(p.paid_on-anchor).days
        if days<0 or days>36600 or (final and p.paid_on>final):pending.append(label+'现金流日期超出计量/合同回收边界');valid=False;continue
        amount=(p.amount-p.recovery_cost)*scale;pv=amount/(O+rate)**(Decimal(days)/365)
        value+=pv;rows.append(dict(item=label+p.key,date=p.paid_on.isoformat(),net_amount=_n(amount),present_value=_n(pv),source_ref=p.source_ref))
    return value if valid else None,rows

def _credit(data,payload,scale,pending,poci):
    _proof(data,'信用计量参数',pending);measures={};rows=[];checks={}
    if not data.instrument_id or not data.rate_source_ref or not data.credit_status_source_ref:pending.append('缺金融工具、原/信用调整利率与信用减值状态来源')
    if data.cashflow_modification and (not data.derecognition_not_required or not data.modification_source_ref):pending.append('修改现金流须核定未终止确认及原利率测算，不能混作新金融资产')
    if not data.rate_basis_confirmed:pending.append('须核定原实际/信用调整利率与actual/365年有效基础一致')
    if data.annual_rate is None:pending.append('缺实际年有效利率');return measures,rows,checks
    if not data.final_recovery_on or data.final_recovery_on<payload.measurement_date:pending.append('缺有效最终回收期限或已超回收日')
    paths=data.expected_paths
    valid=bool(paths) and sum((p.probability for p in paths),Z)==O
    if not valid:pending.append('须至少一个情景且概率之和严格为1，不自动归一化')
    recovery=Z
    for path in paths:
        _proof(path,'回收情景'+path.key,pending)
        if any(p.paid_on<=payload.measurement_date for p in path.payments):pending.append('未来回收含计量日已发生现金，须先转实际记录，防重复');valid=False
        pv,detail=_pv(path.payments,payload.measurement_date,data.annual_rate,scale,pending,path.key+'/',data.final_recovery_on);rows+=detail
        if pv is None:valid=False
        else:recovery+=path.probability*pv
    if not valid:return measures,rows,checks
    measures['expected_recovery_pv']=_n(recovery)
    if recovery<0:pending.append('净回收现值为负，须另核新增履约义务，不能直接生成负资产')
    if not poci:
        if data.initial_purchase_price is not None or data.initial_expected or data.opening_cumulative_allowance is not None:pending.append('普通第三阶段不能混用POCI初始参数或负累计准备')
        if data.actual_receipts:
            if not data.actual_receipts_complete:pending.append('须核实既往回收已计入本期账面余额，避免重复扣减')
            for payment in data.actual_receipts:
                _proof(payment,'已计入账面回收'+payment.key,pending)
                if payment.paid_on>payload.measurement_date:pending.append('已回收记录不能晚于计量日')
        if data.current_gross_book is None:pending.append('缺普通第三阶段账面余额')
        else:
            gross=data.current_gross_book*scale;shortfall=gross-recovery
            if recovery>gross+Decimal('.01'):pending.append('普通第三阶段回收现值超过账面余额，须核对合同权利，不能按POCI形成负准备')
            measures.update(gross_book=_n(gross),raw_credit_shortfall=_n(shortfall),loss_allowance=_n(max(shortfall,Z)),net_book=_n(gross-max(shortfall,Z)))
        return measures,rows,checks
    dates_ok=bool(data.original_on and data.opening_on)
    if not dates_ok:pending.append('POCI须提供初始和本期起点日期');return measures,rows,checks
    if not data.original_on<=data.opening_on<=payload.measurement_date or (payload.measurement_date-data.original_on).days>36600:pending.append('POCI起点/计量日期顺序或期限无效');return measures,rows,checks
    if data.initial_purchase_price is not None and data.initial_purchase_price<=0:pending.append('初始确认价格非正，不能据此校准POCI信用调整利率')
    if data.initial_purchase_price is None:pending.append('缺含实际利率组成费用的初始价格');return measures,rows,checks
    if not data.initial_expected:pending.append('缺含初始信用损失的预期现金流，不能以合同原额校准POCI利率')
    if any(p.paid_on<=data.original_on for p in data.initial_expected):pending.append('POCI初始预期须为确认后净回收，同日收付须先明确确认时点并单列')
    initial,detail=_pv(data.initial_expected,data.original_on,data.annual_rate,scale,pending,'初始预期/',data.final_recovery_on);rows+=detail
    price=data.initial_purchase_price*scale
    if initial is not None and abs(initial-price)>Decimal('.01'):pending.append('初始预期现值不等于确认价格，信用调整实际利率未通过校准')
    if not data.actual_receipts_complete:pending.append('初始以来实际回收清单含零记录完整性未核实')
    def reference(on):
        total=price*(O+data.annual_rate)**(Decimal((on-data.original_on).days)/365)
        for payment in data.actual_receipts:
            if payment.paid_on<=data.original_on or payment.paid_on>payload.measurement_date:pending.append('实际回收日期须在初始至计量日之间');continue
            _proof(payment,'实际回收'+payment.key,pending)
            if payment.paid_on<=on:total-=(payment.amount-payment.recovery_cost)*scale*(O+data.annual_rate)**(Decimal((on-payment.paid_on).days)/365)
        return total
    opening_ref=reference(data.opening_on);closing_ref=reference(payload.measurement_date)
    if data.opening_on==data.original_on:
        opening_net=price if data.opening_net_book is None else data.opening_net_book*scale
        opening_allowance=Z if data.opening_cumulative_allowance is None else data.opening_cumulative_allowance*scale
        if opening_allowance:pending.append('POCI初始不单列初始预期信用损失准备')
    else:
        if data.opening_net_book is None or data.opening_cumulative_allowance is None:pending.append('后续POCI缺上次摊余净额及初始后累计准备');return measures,rows,checks
        opening_net=data.opening_net_book*scale;opening_allowance=data.opening_cumulative_allowance*scale
    if abs(opening_ref-opening_allowance-opening_net)>Decimal('.01'):pending.append('POCI期初参考额−累计准备不等于上次摊余净额')
    elapsed=Decimal((payload.measurement_date-data.opening_on).days)/365;factor=(O+data.annual_rate)**elapsed
    receipts=Z;receipt_interest=Z
    for payment in data.actual_receipts:
        if data.opening_on<payment.paid_on<=payload.measurement_date:
            amount=(payment.amount-payment.recovery_cost)*scale;receipts+=amount
            receipt_interest+=amount*((O+data.annual_rate)**(Decimal((payload.measurement_date-payment.paid_on).days)/365)-O)
    interest=opening_net*(factor-O)-receipt_interest;pre_impairment=opening_net+interest-receipts
    cumulative=closing_ref-recovery;charge=pre_impairment-recovery
    allowance_unwind=opening_allowance*(factor-O)
    measures.update(initial_expected_pv=_n(initial),initial_recognized_amount=_n(price),reference_value=_n(closing_ref),cumulative_allowance=_n(cumulative),opening_allowance=_n(opening_allowance),allowance_interest_unwind=_n(allowance_unwind),impairment_loss_or_gain=_n(charge),net_interest_income=_n(interest),net_book=_n(recovery))
    checks['累计准备变动分解']=_n(cumulative-opening_allowance-allowance_unwind-charge)
    checks['净额滚动']=_n(opening_net+interest-receipts-charge-recovery)
    return measures,rows,checks

LABELS={'revenue':'保险服务收入','lrc_before_loss':'亏损前未到期责任','loss_component':'期末亏损部分','loss_change':'亏损部分变动','lrc':'未到期责任负债','incurred_claims_liability':'已发生赔款负债','total_insurance_liability':'保险合同负债合计','entity_underlying_return':'企业基础项目份额回报变动','future_service_csm_change':'未来服务CSM净变动','loss_added':'新增亏损','loss_reversed':'转回亏损','closing_loss':'变动后亏损部分','csm_before_service':'摊销前CSM','csm_release':'本期CSM摊销','csm_closing':'期末CSM','remaining_fulfilment':'期末未到期履约现金流','remaining_liability':'期末未到期责任负债','mitigation_financial_impact':'不调整CSM的金融影响','expected_recovery_pv':'概率加权净回收现值','gross_book':'第三阶段账面余额','raw_credit_shortfall':'原始现金短缺','loss_allowance':'第三阶段损失准备','net_book':'期末摊余净额','initial_expected_pv':'初始预期净回收现值','initial_recognized_amount':'POCI初始确认额','reference_value':'按初始价格及实际回收滚动的参考额','cumulative_allowance':'初始后累计准备（允许负）','opening_allowance':'期初累计准备','allowance_interest_unwind':'累计准备利息展开','impairment_loss_or_gain':'本期减值损失（负为利得）','net_interest_income':'按摊余净额及信用调整利率的利息收入'}
FORMULAS={'revenue':'完整责任期调整保费×本期风险释放权重/完整权重','lrc':'期初非亏损责任+保费−资本化获取现金流+摊销+融资−收入−投资成分+当日亏损部分','incurred_claims_liability':'未来赔款给付折现现值+独立非金融风险调整','entity_underlying_return':'期末公允价值×期末企业份额−期初公允价值×期初份额+已分配企业回报−企业外部投入','future_service_csm_change':'企业基础项目回报−未来服务不利履约变动−选用缓释金融影响','csm_release':'调整后CSM×当期责任单元/全部当期未来责任单元','cumulative_allowance':'初始价格按信用调整利率及实际回收滚动的参考额−本期预期回收现值','loss_allowance':'max(账面余额−多路径净回收现值,0)','impairment_loss_or_gain':'期初摊余净额+净利息−本期实收−本期预期回收现值'}

def build_measurement(db,payload):
    with localcontext() as ctx:
        ctx.prec=80
        pending=[];data=getattr(payload,payload.kind);scale=Decimal(10000) if payload.unit=='ten_thousand_yuan' else O
        company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant())) if db is not None else None
        if company is not None and company.accounting_standard!='企业会计准则':pending.append('当前企业未执行企业会计准则，本结果仅供学习，不作为本账套计量就绪')
        if data is None:measures={};rows=[];checks={};pending.append('请填写所选计量类型的参数及来源')
        elif payload.kind=='paa':measures,rows,checks=_paa(data,payload,scale,pending)
        elif payload.kind=='vfa':measures,rows,checks=_vfa(data,payload,scale,pending)
        else:measures,rows,checks=_credit(data,payload,scale,pending,payload.kind=='poci')
        pending=list(dict.fromkeys(pending));ready=not pending and bool(measures)
        return dict(year=payload.year,company=company.name if company else '未绑定企业的参数测算',kind=payload.kind,title={'paa':'保费分配法计量','vfa':'浮动收费法CSM及亏损桥接','poci':'购入或源生信用减值计量','stage3':'普通第三阶段多路径回收'}[payload.kind],version=VERSION,currency=payload.currency,input_unit=payload.unit,result_unit='元',measurement_date=payload.measurement_date.isoformat(),pending=pending,errors=[],checks=checks,measurement_ready=ready,filing_ready=False,measures=measures,rows=rows,metrics=[dict(label=LABELS.get(k,k),value=v,unit='元',formula=FORMULAS.get(k,'见有来源的输入、逐笔现值及滚动核验'),source_ref=data.source_ref if data else '') for k,v in measures.items()],sources=SOURCES,limitations=['全部计算依赖已核实参数，不生成保险经验率、市场估值或信用减值事实，不自动过账或代签。','PAA收入按完整责任期风险释放分配；不能将已收保费直接视为保险服务收入。融资调整与获取现金流原始计量须给依据。','VFA仅签发直接参与分红组的给定基础项目与未来服务桥接；风险缓释按已核实第43条条件，不自动判定套期有效性或OCI分解。','POCI信用调整利率必须通过初始预期现值校准；允许初始后有利变动形成负累计准备，不能映射为普通第三阶段负准备。','贴现采用明确actual/365年有效率；不重新估计利率或自动判断终止确认。'])

def workspace_validate(raw):return MeasurementIn.model_validate(raw).model_dump(mode='json')
def workspace_preview(db,raw):return build_measurement(db,MeasurementIn.model_validate(raw))
def measurement_workbook(data):
    book=Workbook();sheet=book.active;sheet.title='高级计量与依据'
    for k in ('title','company','year','version','kind','currency','input_unit','measurement_date','measurement_ready','filing_ready'):sheet.append([k,str(data[k])])
    for p in data['pending']+data['limitations']:sheet.append(['核验及边界',p])
    for s in data['sources']:sheet.append(['原文',s['title'],s['articles'],s['url']])
    values=book.create_sheet('指标与公式');values.append(['指标','金额（元）','公式','来源'])
    for m in data['metrics']:values.append([m['label'],m['value'],m['formula'],m['source_ref']])
    detail=book.create_sheet('逐笔现值与责任单元');keys=list(dict.fromkeys(k for row in data['rows'] for k in row));detail.append(keys or ['未填明细'])
    for row in data['rows']:detail.append([str(row.get(k,'')) for k in keys])
    checks=book.create_sheet('守恒检查');checks.append(['项目','差额'])
    for k,v in data['checks'].items():checks.append([k,v])
    for s in book:
        s.freeze_panes='A2'
        for row in s:
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
    stream=BytesIO();book.save(stream);return stream.getvalue()

def examples(year=2026):
    ref='合成独立手算输入，仅学习/隔离测试，不是本企业精算或市场参数'
    def yes(**kw):return dict(source_ref=ref,complete=True,**kw)
    def base(kind,data):return dict(year=year,measurement_date=f'{year}-12-31',currency='CNY',unit='yuan',kind=kind,**{kind:data})
    def pay(key,day,amount,cost=0):return yes(key=key,paid_on=day,amount=str(amount),recovery_cost=str(cost))
    paa=base('paa',yes(group_id='SYN-PAA',coverage_start=f'{year}-01-01',coverage_end=f'{year}-12-31',period_start=f'{year}-01-01',period_end=f'{year}-12-31',longest_contract_months=12,contract_scope_source_ref=ref,opening_lrc_excluding_loss='0',opening_loss_component='0',opening_acquisition_asset='0',premiums_received='120',acquisition_cash='12',acquisition_policy='capitalize',acquisition_amortization='12',financing_adjustment='0',financing_source_ref=ref,investment_component='0',adjusted_premiums_total='120',revenue_pattern_source_ref=ref,loss_indicator=False,loss_assessment_source_ref=ref,claims_complete=True,claims_discount_exemption=False,claims_annual_rate='.1',claims_rate_source_ref=ref,incurred_claims=[dict(pay('claim',(date(year,12,31)+timedelta(days=365)).isoformat(),110),incurred_on=f'{year}-12-31')],claims_risk_adjustment='5',claims_ra_source_ref=ref))
    vfa=base('vfa',yes(group_id='SYN-VFA',underlying_identified=True,policyholder_substantial_returns=True,benefits_substantially_vary=True,scope_source_ref=ref,opening_csm='100',opening_loss='0',additions='0',fx='0',underlying_opening='1000',underlying_closing='1100',entity_share_opening='.2',entity_share_closing='.2',entity_distributions='0',entity_injections='0',share_change_source_ref=ref,future_service_adverse_change='10',future_service_source_ref=ref,closing_nonunderlying_fulfilment='20',eligible_financial_change='0',mitigation_to_profit='0',units=[yes(key='now',period='current',units='1'),yes(key='future',period='future',units='3')]))
    original=(date(year,12,31)-timedelta(days=365)).isoformat();opening=original
    def credit(kind,expected):return base(kind,yes(instrument_id='SYN-'+kind,original_on=original,opening_on=opening,final_recovery_on=(date(year,12,31)+timedelta(days=365)).isoformat(),annual_rate='.1',rate_basis_confirmed=True,rate_source_ref=ref,credit_status_source_ref=ref,initial_purchase_price='100' if kind=='poci' else None,initial_expected=[pay('initial',(date(year,12,31)+timedelta(days=365)).isoformat(),121)] if kind=='poci' else [],actual_receipts_complete=True,current_gross_book='100' if kind=='stage3' else None,expected_paths=expected))
    poci=credit('poci',[yes(key='base',probability='1',payments=[pay('future',(date(year,12,31)+timedelta(days=365)).isoformat(),110)])])
    stage3=credit('stage3',[yes(key='base',probability='.5',payments=[pay('first',(date(year,12,31)+timedelta(days=365)).isoformat(),110)]),yes(key='downside',probability='.5',payments=[pay('collateral',(date(year,12,31)+timedelta(days=365)).isoformat(),66,11)])])
    return [dict(title='PAA完整年度收入与赔款',synthetic=True,input=paa,expected={'revenue':'120','lrc':'0','incurred_claims_liability':'105'},manual_answer='0+120−12+12−120=0；110/1.1+5=105'),dict(title='VFA基础项目份额与责任单元',synthetic=True,input=vfa,expected={'entity_underlying_return':'20','csm_release':'27.5','csm_closing':'82.5','remaining_liability':'982.5'},manual_answer='份额回报20；(100+20−10)/4=27.5；1100×80%+20+82.5=982.5'),dict(title='POCI累计不利变动',synthetic=True,input=poci,expected={'initial_expected_pv':'100','cumulative_allowance':'10','impairment_loss_or_gain':'10','net_interest_income':'10'},manual_answer='121/1.1²=100；一年后参考110，预期110/1.1=100，累计准备10'),dict(title='第三阶段抵押品与多路径回收',synthetic=True,input=stage3,expected={'expected_recovery_pv':'75','loss_allowance':'25'},manual_answer='50%×110/1.1+50%×(66−11)/1.1=75；100−75=25')]

PARAMETERS={'paa':PAA,'vfa':VFA,'poci':Credit,'stage3':Credit}
def template(year=2026):
    blank=dict(year=year,measurement_date=f'{year}-12-31',currency='CNY',unit='yuan',kind='paa',paa={})
    return dict(version=VERSION,title='PAA/VFA及信用减值高级计量',notice='空白模板不确认实际参数；示例仅合成手算。',synthetic=False,blank=blank,example=blank,input_schema=MeasurementIn.model_json_schema(),forms={'blank_parameters':{k:c().model_dump(mode='json') for k,c in PARAMETERS.items()}},enum_labels={'paa':'保费分配法','vfa':'浮动收费法','poci':'购入或源生信用减值','stage3':'普通第三阶段','capitalize':'资本化摊销','expense':'发生时费用化','time':'随时间均匀释放','expected_service':'按预期服务费用释放','current':'当期','future':'未来'},examples=examples(year),sources=SOURCES)
router=APIRouter(prefix='/api/reports/advanced-measurement',tags=['advanced-measurement'],dependencies=[Depends(_read)])
@router.get('/template')
def read_template(year:int=Query(default=2026,ge=2019,le=2100)):return template(year)
@router.post('/preview')
def preview(payload:MeasurementIn,db=Depends(get_db)):return build_measurement(db,payload)
@router.post('/export-excel')
def export(payload:MeasurementIn,db=Depends(get_db)):
    return StreamingResponse(iter([measurement_workbook(build_measurement(db,payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="advanced-measurement.xlsx"'})
