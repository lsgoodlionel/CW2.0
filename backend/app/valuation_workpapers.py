"""有来源参数的精算/估值工作底稿；不抓取或猜测市场假设，不写账。"""
from datetime import date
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

VERSION='2026.12.4-valuation-2'
ZERO=Decimal(0);ONE=Decimal(1)
SOURCES={
 'insurance':dict(title='保险合同准则（财会〔2020〕20号）',url='https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/202202/t20220224_3790240.htm',articles='第20—30条：履约现金流、风险调整、合同服务边际及责任单元'),
 'ecl':dict(title='金融工具确认和计量（财会〔2017〕7号）',url='https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170908_2694655.htm',articles='第47—60条：概率加权、原实际利率及前瞻信息'),
 'fair_value':dict(title='企业会计准则第39号——公允价值计量',url='https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201512/t20151208_1602631.htm',articles='第18—24条：估值技术、市场参与者输入及可观察输入优先'),
 'discount_change':dict(title='保险折现率确定方法变更实施问答（2026-04-30）',url='https://kjs.mof.gov.cn/zt/kjzzss/sswd/xbxhtsswd/202604/t20260430_3988926.htm',articles='方法变更结合实际判断，不自动作为前期差错追溯'),
 'cohort_assumptions':dict(title='保险公司偿付能力监管规则第3号——寿险合同负债评估',url='https://www.nfra.gov.cn/chinese/docfile/2022/f692dff8714e458c95baa11f4a4a8508.pdf#page=5',articles='第17条及相关假设依据：退保等应结合自身经验；本模块仅引用假设有依据的原则，不套用监管负债计量结果'),
}
LIMITATIONS=[
 '参数须来自本企业核实资料；不生成死亡率、退保率、PD/LGD、市场曲线或执业资格确认。',
 '金额按输入单位统一换算为币种元；年利率为小数年有效利率，年数须明确，不隐含月/年换算。',
 '保险限给定非直接参与分红GMM初始测算及CSM责任单元摊销，不覆盖VFA、PAA全计量及风险调整模型校准。',
 'ECL限已核实无条件边际PD的给定损失时点估计，不代替风险阶段、担保品估值及模型校准。',
 '收益法现值不自动等于公允价值、减值额或直接入账金额；需对计量单元、市场假设及其他方法作专业判断。',
 '生命队列限同质封闭保单组、年离散且互斥的死亡/退保概率；保费和费用年初、给付年末、最后期满全部终止。不是连续竞争风险、参与分红、疾病/残疾/复效或临床个体风险模型。',
]


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False,str_strip_whitespace=True)


class Evidence(Strict):
    source_ref:str=Field(default='',max_length=1000,title='参数来源与依据')
    complete:bool=Field(default=False,title='已核实完整')


class CurvePoint(Strict):
    years:Decimal=Field(gt=0,le=100,max_digits=12,decimal_places=6,title='即期期限（年）')
    annual_rate:Decimal=Field(gt=-1,le=10,max_digits=14,decimal_places=10,title='年有效即期利率（小数）')


class Curve(Evidence):
    as_of:date|None=Field(default=None,title='曲线基准日')
    currency:str=Field(default='CNY',pattern=r'^[A-Z]{3}$',title='曲线币种')
    points:list[CurvePoint]=Field(default_factory=list,max_length=500,title='逐期限即期曲线')
    convention:Literal['annual_effective_spot']='annual_effective_spot'

    @model_validator(mode='after')
    def unique(self):
        if len({p.years for p in self.points})!=len(self.points):raise ValueError('贴现曲线期限不可重复')
        return self


class CashFlow(Evidence):
    key:str=Field(min_length=1,max_length=80,title='现金流事件编号')
    years:Decimal=Field(ge=0,le=100,max_digits=12,decimal_places=6,title='距计量日年数')
    amount:Decimal=Field(max_digits=100,decimal_places=60,title='金额（按输入单位）',description='保险流出为正、流入为负；DCF资产回收流入为正。保留队列投影期望现金流的中间精度。')


class Scenario(Evidence):
    key:str=Field(min_length=1,max_length=80,title='情景编号')
    probability:Decimal=Field(ge=0,le=1,max_digits=12,decimal_places=10,title='情景概率（小数）')
    flows:list[CashFlow]=Field(default_factory=list,max_length=1000,title='本情景现金流')

    @model_validator(mode='after')
    def unique(self):
        if len({f.key for f in self.flows})!=len(self.flows):raise ValueError('同一情景现金流事件编号不可重复')
        return self


class RiskOutcome(Evidence):
    key:str=Field(min_length=1,max_length=80,title='非金融损失情景编号')
    probability:Decimal=Field(ge=0,le=1,max_digits=12,decimal_places=10,title='损失情景概率')
    loss_present_value:Decimal=Field(ge=0,max_digits=24,decimal_places=6,title='已折现非金融损失现值')


class InsuranceInitial(Evidence):
    group_id:str=Field(default='',max_length=100,title='合同组编号')
    model:Literal['issued_GMM_nonparticipating']='issued_GMM_nonparticipating'
    scenarios:list[Scenario]=Field(default_factory=list,max_length=50,title='现金流情景')
    curve:Curve|None=Field(default=None,title='折现曲线')
    nonfinancial_risk_adjustment:Decimal|None=Field(default=None,ge=0,max_digits=24,decimal_places=6,title='非金融风险调整')
    risk_adjustment_method:Literal['given_amount','confidence_level']=Field(default='given_amount',title='非金融风险调整测算方法')
    risk_distribution:list[RiskOutcome]=Field(default_factory=list,max_length=500,title='经校准非金融损失现值分布')
    confidence_level:Decimal|None=Field(default=None,ge=Decimal('.5'),le=1,max_digits=12,decimal_places=10,title='置信水平（小数）')
    nonfinancial_only_confirmed:bool=Field(default=False,title='损失分布仅含非金融风险、未重复现金流及金融风险调整')
    risk_adjustment_source_ref:str=Field(default='',max_length=1000,title='风险调整方法及参数来源')
    cashflow_boundary_confirmed:bool=Field(default=False,title='合同边界已核实')
    grouping_confirmed:bool=Field(default=False,title='组合及亏损分组已核实')
    contract_scope_source_ref:str=Field(default='',max_length=1000,title='保险合同适用范围及签发人角色依据')
    ra_excluded_from_scenario_flows:bool=Field(default=False,title='情景现金流未重复包含风险调整')
    initial_day_cashflows_complete:bool=Field(default=False,title='初始日现金及获取现金流资产处理已核实')


class CoverageUnit(Evidence):
    key:str=Field(min_length=1,max_length=80,title='服务期间编号')
    period:Literal['current','future']=Field(title='当期或未来')
    units:Decimal=Field(ge=0,max_digits=24,decimal_places=6,title='责任单元数量')


class CSM(Evidence):
    group_id:str=Field(default='',max_length=100,title='合同组编号')
    opening:Decimal|None=Field(default=None,ge=0,max_digits=24,decimal_places=6,title='期初CSM')
    additions:Decimal|None=Field(default=None,ge=0,max_digits=24,decimal_places=6,title='当期新增CSM')
    additions_interest:Decimal|None=Field(default=None,max_digits=24,decimal_places=6,title='新增合同实际计息（已按归组时间计算）')
    locked_in_annual_rate:Decimal|None=Field(default=None,gt=-1,le=10,max_digits=14,decimal_places=10,title='初始确认锁定年有效利率')
    elapsed_years:Decimal|None=Field(default=None,ge=0,le=1,max_digits=12,decimal_places=6,title='本次滚动年数')
    future_service_adverse_change:Decimal|None=Field(default=None,max_digits=24,decimal_places=6,title='未来服务履约现金流不利变动（有利填负数）')
    fx:Decimal|None=Field(default=None,max_digits=24,decimal_places=6,title='CSM汇兑变动')
    opening_loss_component:Decimal|None=Field(default=None,ge=0,max_digits=24,decimal_places=6,title='本次未来服务变动前亏损部分')
    units:list[CoverageUnit]=Field(default_factory=list,max_length=500,title='当期及未来责任单元')
    locked_rate_source_ref:str=Field(default='',max_length=1000,title='锁定利率来源')
    service_change_source_ref:str=Field(default='',max_length=1000,title='未来服务变动划分依据')
    coverage_units_source_ref:str=Field(default='',max_length=1000,title='责任单元方法依据')
    measurement_scope_confirmed:bool=Field(default=False,title='非直接分红GMM及亏损其他分配范围已核实')
    contract_scope_source_ref:str=Field(default='',max_length=1000,title='保险合同适用范围及签发人角色依据')

    @model_validator(mode='after')
    def unique(self):
        if len({p.key for p in self.units})!=len(self.units):raise ValueError('责任单元期间编号不可重复')
        return self


class ECLBucket(Evidence):
    key:str=Field(min_length=1,max_length=80,title='违约事件编号')
    default_years:Decimal=Field(ge=0,le=100,max_digits=12,decimal_places=6,title='违约时点年数')
    loss_years:Decimal=Field(ge=0,le=100,max_digits=12,decimal_places=6,title='损失结算时点年数')
    marginal_pd:Decimal=Field(ge=0,le=1,max_digits=12,decimal_places=10,title='无条件边际PD')
    lgd:Decimal=Field(ge=0,le=1,max_digits=12,decimal_places=10,title='未折现LGD')
    ead:Decimal=Field(ge=0,max_digits=24,decimal_places=6,title='EAD违约敞口')

    @model_validator(mode='after')
    def timing(self):
        if self.loss_years<self.default_years:raise ValueError('损失结算时点不能早于违约时点')
        return self


class ECLScenario(Evidence):
    key:str=Field(min_length=1,max_length=80,title='前瞻情景编号')
    probability:Decimal=Field(ge=0,le=1,max_digits=12,decimal_places=10,title='情景概率')
    buckets:list[ECLBucket]=Field(default_factory=list,max_length=500,title='违约及损失事件')

    @model_validator(mode='after')
    def unique(self):
        if len({p.key for p in self.buckets})!=len(self.buckets):raise ValueError('同一情景违约事件编号不可重复')
        return self


class ECL(Evidence):
    instrument_id:str=Field(default='',max_length=100,title='金融工具编号')
    stage:Literal[1,2,3]=Field(default=1,title='已判断的信用风险阶段')
    pd_basis:Literal['unconditional_marginal']='unconditional_marginal'
    original_effective_annual_rate:Decimal|None=Field(default=None,gt=-1,le=10,max_digits=14,decimal_places=10,title='原实际年有效利率')
    expected_life_years:Decimal|None=Field(default=None,gt=0,le=100,max_digits=12,decimal_places=6,title='预期存续及最终回收年限')
    scenarios:list[ECLScenario]=Field(default_factory=list,max_length=50,title='前瞻损失情景')
    stage_source_ref:str=Field(default='',max_length=1000,title='风险阶段及显著信用恶化判断依据')
    rate_source_ref:str=Field(default='',max_length=1000,title='原实际利率来源')
    calibrated_pd_lgd_ead_source_ref:str=Field(default='',max_length=1000,title='前瞻PD/LGD/EAD校准来源')
    lgd_is_undiscounted:bool=Field(default=False,title='确认LGD未重复包含折现')
    purchased_credit_impaired:bool=Field(default=False,title='是否购买或源生信用减值资产')


class DCF(Evidence):
    asset_id:str=Field(default='',max_length=100,title='计量对象编号')
    flows:list[CashFlow]=Field(default_factory=list,max_length=2000,title='明确预测现金流')
    curve:Curve|None=Field(default=None,title='收益法折现曲线')
    terminal_years:Decimal|None=Field(default=None,gt=0,le=100,max_digits=12,decimal_places=6,title='终值计量年数')
    terminal_value:Decimal|None=Field(default=None,max_digits=24,decimal_places=6,title='终值金额（非现值）')
    terminal_source_ref:str=Field(default='',max_length=1000,title='终值测算来源')
    terminal_excludes_explicit_flows:bool=Field(default=False,title='终值未重复包含明确预测现金流')
    measurement_unit_source_ref:str=Field(default='',max_length=1000,title='计量单元、方法及公允价值层次依据')
    market_participant_assumptions_confirmed:bool=Field(default=False,title='市场参与者假设及可观察输入已核定')
    cashflow_currency_basis_consistent:bool=Field(default=False,title='名义实际/税前税后/币种基础一致')

    @model_validator(mode='after')
    def unique(self):
        if len({p.key for p in self.flows})!=len(self.flows):raise ValueError('现金流事件编号不可重复')
        if (self.terminal_years is None)!=(self.terminal_value is None):raise ValueError('终值金额和时点须同时提供或同时为空')
        return self


class LifeYear(Evidence):
    year_index:int=Field(ge=1,le=100,strict=True,title='投影第几年（连续从1开始）')
    death_probability:Decimal|None=Field(default=None,ge=0,le=1,max_digits=12,decimal_places=10,title='年初在保中互斥死亡概率')
    lapse_probability:Decimal|None=Field(default=None,ge=0,le=1,max_digits=12,decimal_places=10,title='年初在保中互斥退保概率')
    premium_per_opening_policy:Decimal|None=Field(default=None,ge=0,max_digits=24,decimal_places=6,title='每份年初在保保费')
    expense_per_opening_policy:Decimal|None=Field(default=None,ge=0,max_digits=24,decimal_places=6,title='每份年初在保费用')
    death_benefit_per_death:Decimal|None=Field(default=None,ge=0,max_digits=24,decimal_places=6,title='每份死亡给付（年末）')
    surrender_benefit_per_lapse:Decimal|None=Field(default=None,ge=0,max_digits=24,decimal_places=6,title='每份退保给付（年末）')

    @model_validator(mode='after')
    def mutually_exclusive(self):
        if self.death_probability is not None and self.lapse_probability is not None and self.death_probability+self.lapse_probability>ONE:
            raise ValueError('互斥死亡与退保概率合计不能超过1；不得把独立或单减概率直接相加')
        return self


class LifeCohort(Evidence):
    group_id:str=Field(default='',max_length=100,title='同质保单组编号')
    initial_policies:int|None=Field(default=None,ge=1,le=1000000000,strict=True,title='期初有效保单份数（整数份）')
    population_unit:Literal['policies']=Field(default='policies',title='件数单位：份，不随金额万元换算')
    periods:list[LifeYear]=Field(default_factory=list,max_length=100,title='逐年假设与合同现金流参数')
    maturity_benefit_per_survivor:Decimal|None=Field(default=None,ge=0,max_digits=24,decimal_places=6,title='最后一年每份存续保单期满给付（明确0亦须核实）')
    curve:Curve|None=Field(default=None,title='对应计量日的现金流折现曲线')
    mortality_source_ref:str=Field(default='',max_length=1000,title='死亡概率表版本及本企业经验校准来源')
    lapse_source_ref:str=Field(default='',max_length=1000,title='退保概率及本企业经验校准来源')
    expense_source_ref:str=Field(default='',max_length=1000,title='费用及支付时点来源')
    contract_scope_source_ref:str=Field(default='',max_length=1000,title='合同金额、保险范围及签发人角色依据')
    homogeneous_closed_cohort_confirmed:bool=Field(default=False,title='同质封闭队列，无新单/复效/状态迁移')
    annual_exclusive_probabilities_confirmed:bool=Field(default=False,title='死亡退保为年初在保的互斥实际发生概率，非单减概率')
    start_premiums_expenses_end_benefits_confirmed:bool=Field(default=False,title='保费费用年初、死亡退保及最终期满年末支付已核实')
    final_maturity_exits_all_survivors:bool=Field(default=False,title='最后年末全部存续保单期满退出，无未投影余期')

    @model_validator(mode='after')
    def unique_periods(self):
        if len({p.year_index for p in self.periods})!=len(self.periods):raise ValueError('生命队列投影期间不得重复')
        return self


class ValuationIn(Strict):
    year:int=Field(ge=2019,le=2100,strict=True,title='底稿年度')
    measurement_date:date=Field(title='计量基准日')
    assumptions_as_of:date|None=Field(default=None,title='假设资料核验基准日')
    currency:str=Field(default='CNY',pattern=r'^[A-Z]{3}$',title='现金流币种')
    unit:Literal['yuan','ten_thousand_yuan']=Field(default='yuan',title='金额输入单位')
    kind:Literal['insurance_initial','insurance_csm','ecl','dcf','life_cohort']=Field(title='测算类型')
    insurance_initial:InsuranceInitial|None=None
    insurance_csm:CSM|None=None
    ecl:ECL|None=None
    dcf:DCF|None=None
    life_cohort:LifeCohort|None=None

    @model_validator(mode='after')
    def correct(self):
        if self.measurement_date.year!=self.year:raise ValueError('计量日年度须与底稿年度一致')
        if self.assumptions_as_of and self.assumptions_as_of>self.measurement_date:raise ValueError('假设资料核验基准日不能晚于计量日；后见信息须另核非调整事项')
        if any(getattr(self,k) is not None for k in ('insurance_initial','insurance_csm','ecl','dcf','life_cohort') if k!=self.kind):raise ValueError('只允许所选测算类型的参数；生命队列不得与自行输入保险现金流情景重复使用')
        return self


METRIC_LABELS={'expected_cashflow_pv':'概率加权现金流现值','risk_adjustment':'非金融风险调整','fulfilment_cashflows':'履约现金流合计','initial_csm':'初始合同服务边际','initial_loss':'初始亏损','initial_net_position':'初始日现金结算前净合同头寸','interest':'锁定利率利息（含新增实际计息）','csm_before_service':'摊销前CSM','current_units':'当期责任单元','total_units':'全部责任单元','csm_release':'当期CSM摊销','csm_closing':'期末CSM','loss_added':'未来服务变动新增亏损','loss_reversed':'未来服务有利变化先转回亏损','loss_after_future_service_change':'未来服务变动后亏损部分（非完整期末余额）','expected_credit_loss':'预期信用损失','stage':'信用风险阶段','horizon':'损失计量范围','explicit_cashflows_pv':'明确预测现金流现值','terminal_value_pv':'终值现值','discounted_value':'收益法折现值'}
FORMULAS={'expected_cashflow_pv':'Σ情景概率×Σ现金流/(1+该期限即期利率)^期限','fulfilment_cashflows':'概率加权现金流现值+非金融风险调整','initial_csm':'max(−履约现金流,0)','initial_loss':'max(履约现金流,0)','initial_net_position':'履约现金流+初始CSM；初始日实际收款后余额另核','csm_release':'未来服务调整后CSM×当期责任单元/全部责任单元','csm_closing':'摊销前CSM−当期摊销','expected_credit_loss':'Σ情景概率×Σ无条件边际PD×LGD×EAD/(1+原实际利率)^损失时点','discounted_value':'Σ明确现金流现值+终值现值'}
METRIC_LABELS.update(risk_expected_loss_pv='非金融损失现值均值',risk_quantile_loss_pv='给定置信水平损失现值分位数',risk_confidence_level='非金融风险调整置信水平')
FORMULAS.update(risk_adjustment='给定已核实风险调整，或非金融损失现值分位数−概率加权均值；方法选择及置信水平须有依据')
METRIC_LABELS.update(initial_policies='期初保单份数',expected_deaths='预计死亡份数',expected_lapses='预计退保份数',expected_maturities='预计期满份数',ending_policies='最终期满后在保份数',projected_premiums='预计保费总额',projected_expenses='预计费用总额',projected_death_benefits='预计死亡给付总额',projected_surrender_benefits='预计退保给付总额',projected_maturity_benefits='预计期满给付总额',projected_net_outflow='预计净流出（未折现）',projected_cashflow_pv='队列期望净流出折现现值')
FORMULAS.update(expected_deaths='Σ每年年初在保份数×该年互斥死亡概率',expected_lapses='Σ每年年初在保份数×该年互斥退保概率',expected_maturities='最后年末扣除死亡和退保后的全部存续份数',projected_cashflow_pv='Σ年初费用及保费净流出/(1+r年初)^年初时点+Σ年末给付/(1+r年末)^年末时点')


def _n(value):
    if value is None:return None
    with localcontext() as ctx:
        ctx.prec=max(60,value.adjusted()+20)
        return format(value.quantize(Decimal('0.000000000001')),'f').rstrip('0').rstrip('.') if value else '0'


def _evidence(value,label,pending):
    if not value.complete:pending.append(label+'尚未确认完整')
    if not value.source_ref:pending.append(label+'缺来源依据')


def _curve(curve,payload,pending):
    if curve is None:pending.append('缺明确的贴现曲线');return {}
    _evidence(curve,'贴现曲线',pending)
    if curve.as_of!=payload.measurement_date:pending.append('曲线基准日须与计量日一致')
    if curve.currency!=payload.currency:pending.append('曲线币种与现金流币种不一致')
    return {p.years:p.annual_rate for p in curve.points}


def _factor(years,rates,pending):
    if years==0:return ONE
    if years not in rates:pending.append(f'缺期限{years}年的即期利率；未擅自插值或外推');return None
    return ONE/((ONE+rates[years])**years)


def _pv(flows,rates,scale,pending,scenario=''):
    result=ZERO;rows=[];valid=True
    for flow in flows:
        _evidence(flow,f'{scenario}现金流{flow.key}',pending);factor=_factor(flow.years,rates,pending)
        pv=flow.amount*scale*factor if factor is not None else None
        rows.append(dict(item=scenario+flow.key,years=_n(flow.years),amount=_n(flow.amount*scale),discount_factor=_n(factor),present_value=_n(pv),source_ref=flow.source_ref,formula='金额÷(1+该期限年有效即期利率)^期限'))
        if pv is None:valid=False
        else:result+=pv
    if not flows:pending.append(scenario+'未列现金流');valid=False
    return result if valid else None,rows


def _scenarios(items,pending):
    if not items:pending.append('缺至少一个有来源概率情景');return False
    if len({s.key for s in items})!=len(items):pending.append('情景编号重复');return False
    if sum((s.probability for s in items),ZERO)!=ONE:pending.append('情景概率之和必须为1，不自动归一化');return False
    for scenario in items:_evidence(scenario,'情景'+scenario.key,pending)
    return True


def _risk_adjustment(data,scale,pending):
    if not data.risk_adjustment_source_ref:pending.append('缺风险调整方法、参数及置信水平等测算来源')
    if data.risk_adjustment_method=='given_amount':
        if data.nonfinancial_risk_adjustment is None:pending.append('缺非金融风险调整金额');return None,{},[]
        return data.nonfinancial_risk_adjustment*scale,{},[]
    outcomes=data.risk_distribution
    if not outcomes or len({o.key for o in outcomes})!=len(outcomes):pending.append('置信水平法须提供编号唯一的非金融损失现值分布');return None,{},[]
    if sum((o.probability for o in outcomes),ZERO)!=ONE:pending.append('非金融损失分布概率之和必须为1');return None,{},[]
    if data.confidence_level is None:pending.append('缺非金融风险调整置信水平');return None,{},[]
    if not data.nonfinancial_only_confirmed:pending.append('未核实损失分布仅含非金融风险及未重复调整')
    for outcome in outcomes:_evidence(outcome,'非金融损失情景'+outcome.key,pending)
    expected=sum((o.probability*o.loss_present_value*scale for o in outcomes),ZERO)
    cumulative=ZERO;quantile=None
    for outcome in sorted(outcomes,key=lambda o:o.loss_present_value):
        if outcome.probability==0:continue
        cumulative+=outcome.probability
        if cumulative>=data.confidence_level:quantile=outcome.loss_present_value*scale;break
    ra=quantile-expected
    if ra<0:pending.append('给定置信水平的分位数低于均值，不能形成非负风险调整；须核验分布及方法适当性');return None,{},[]
    if data.nonfinancial_risk_adjustment is not None and abs(data.nonfinancial_risk_adjustment*scale-ra)>Decimal('.01'):pending.append('填报风险调整与置信水平法计算金额不符')
    detail=[dict(item='非金融风险/'+o.key,probability=_n(o.probability),loss_present_value=_n(o.loss_present_value*scale),source_ref=o.source_ref,formula='风险调整=给定置信水平非金融损失现值分位数−概率加权均值') for o in outcomes]
    return ra,dict(risk_expected_loss_pv=_n(expected),risk_quantile_loss_pv=_n(quantile),risk_confidence_level=_n(data.confidence_level)),detail


def _project_life(data,payload,scale,pending):
    for field,label in [('mortality_source_ref','死亡概率表及经验校准'),('lapse_source_ref','退保概率及经验校准'),('expense_source_ref','费用及支付时点'),('contract_scope_source_ref','合同及保险签发人适用范围')]:
        if not getattr(data,field):pending.append('生命队列缺'+label+'来源')
    for field,label in [('homogeneous_closed_cohort_confirmed','同质封闭队列'),('annual_exclusive_probabilities_confirmed','年离散互斥发生概率'),('start_premiums_expenses_end_benefits_confirmed','年初保费费用与年末给付'),('final_maturity_exits_all_survivors','最终期满全部终止且无余期')]:
        if not getattr(data,field):pending.append('生命队列尚未核实'+label)
    if not data.group_id:pending.append('生命队列缺合同组编号')
    rates=_curve(data.curve,payload,pending)
    numeric_valid=True
    if data.initial_policies is None:pending.append('生命队列缺整数期初保单份数');numeric_valid=False
    if data.maturity_benefit_per_survivor is None:pending.append('生命队列缺最终期满每份给付，未发生也须核实填写0');numeric_valid=False
    ordered=sorted(data.periods,key=lambda p:p.year_index)
    if not ordered or [p.year_index for p in ordered]!=list(range(1,len(ordered)+1)):
        pending.append('生命队列期间必须从第1年起连续，不能跳过未预测期间');numeric_valid=False
    fields=('death_probability','lapse_probability','premium_per_opening_policy','expense_per_opening_policy','death_benefit_per_death','surrender_benefit_per_lapse')
    for period in ordered:
        _evidence(period,f'第{period.year_index}年生命队列参数',pending)
        missing=[f for f in fields if getattr(period,f) is None]
        if missing:pending.append(f'第{period.year_index}年缺'+ '、'.join(LifeYear.model_fields[f].title for f in missing));numeric_valid=False
    if not numeric_valid:return {},[],{},None,[]
    n=Decimal(data.initial_policies);rows=[];checks={};flows=[]
    totals={k:ZERO for k in ('deaths','lapses','maturities','premiums','expenses','death_benefits','surrender_benefits','maturity_benefits')}
    for period in ordered:
        opening=n;deaths=opening*period.death_probability;lapses=opening*period.lapse_probability;survivors=opening-deaths-lapses
        final=period.year_index==len(ordered);maturities=survivors if final else ZERO
        # 人数仅为期望值，允许小数；件数不随金额万元单位缩放。
        premiums=opening*period.premium_per_opening_policy*scale;expenses=opening*period.expense_per_opening_policy*scale
        death_benefits=deaths*period.death_benefit_per_death*scale;surrender_benefits=lapses*period.surrender_benefit_per_lapse*scale
        maturity_benefits=maturities*data.maturity_benefit_per_survivor*scale
        n=survivors-maturities
        checks[f'第{period.year_index}年件数守恒']=_n(opening-deaths-lapses-maturities-n)
        checks[f'第{period.year_index}年概率守恒']=_n(period.death_probability+period.lapse_probability+(ONE-period.death_probability-period.lapse_probability)-ONE)
        for key,value in [('deaths',deaths),('lapses',lapses),('maturities',maturities),('premiums',premiums),('expenses',expenses),('death_benefits',death_benefits),('surrender_benefits',surrender_benefits),('maturity_benefits',maturity_benefits)]:totals[key]+=value
        start=Decimal(period.year_index-1);end=Decimal(period.year_index)
        def flow(suffix,when,amount):
            return CashFlow(key=f'life-y{period.year_index}-{suffix}',years=when,amount=amount,source_ref=period.source_ref+'；队列参数：'+data.source_ref,complete=period.complete)
        flows.extend([flow('premium',start,-premiums),flow('expense',start,expenses),flow('death',end,death_benefits),flow('surrender',end,surrender_benefits)])
        if final:flows.append(flow('maturity',end,maturity_benefits))
        rows.append(dict(item=f'第{period.year_index}年',opening_policies=_n(opening),death_probability=_n(period.death_probability),lapse_probability=_n(period.lapse_probability),expected_deaths=_n(deaths),expected_lapses=_n(lapses),survivors_before_maturity=_n(survivors),expected_maturities=_n(maturities),ending_policies=_n(n),premiums=_n(premiums),expenses=_n(expenses),death_benefits=_n(death_benefits),surrender_benefits=_n(surrender_benefits),maturity_benefits=_n(maturity_benefits),start_time_years=_n(start),end_time_years=_n(end),source_ref=period.source_ref,formula='死亡=年初件数×死亡概率；退保=年初件数×互斥退保概率；存续=年初−死亡−退保；保费费用年初、给付年末'))
    checks['全期件数守恒']=_n(Decimal(data.initial_policies)-totals['deaths']-totals['lapses']-totals['maturities']-n)
    net=totals['expenses']+totals['death_benefits']+totals['surrender_benefits']+totals['maturity_benefits']-totals['premiums']
    pv,discount_rows=_pv(flows,rates,ONE,pending,'队列/')
    measures=dict(initial_policies=str(data.initial_policies),expected_deaths=_n(totals['deaths']),expected_lapses=_n(totals['lapses']),expected_maturities=_n(totals['maturities']),ending_policies=_n(n),projected_premiums=_n(totals['premiums']),projected_expenses=_n(totals['expenses']),projected_death_benefits=_n(totals['death_benefits']),projected_surrender_benefits=_n(totals['surrender_benefits']),projected_maturity_benefits=_n(totals['maturity_benefits']),projected_net_outflow=_n(net))
    if pv is not None:measures['projected_cashflow_pv']=_n(pv)
    candidate=dict(year=payload.year,measurement_date=payload.measurement_date.isoformat(),assumptions_as_of=payload.assumptions_as_of.isoformat() if payload.assumptions_as_of else None,currency=payload.currency,unit='yuan',kind='insurance_initial',insurance_initial=dict(group_id=data.group_id,source_ref='生命队列期望现金流生成；'+data.source_ref,complete=False,scenarios=[dict(key='life_cohort_expected_cashflows',probability='1',source_ref=data.source_ref,complete=False,flows=[f.model_dump(mode='json') for f in flows])],curve=data.curve.model_dump(mode='json') if data.curve else None,nonfinancial_risk_adjustment=None,risk_adjustment_source_ref='',contract_scope_source_ref=data.contract_scope_source_ref,cashflow_boundary_confirmed=False,grouping_confirmed=False,ra_excluded_from_scenario_flows=True,initial_day_cashflows_complete=False))
    return measures,rows,checks,candidate,discount_rows


def build_valuation(db,payload:ValuationIn):
    with localcontext() as ctx:
        ctx.prec=60
        return _build(db,payload)


def _build(db,payload):
    pending=[];rows=[];measures={};checks={};generated_insurance_input=None;discount_rows=[];scale=Decimal(10000) if payload.unit=='ten_thousand_yuan' else ONE
    if payload.assumptions_as_of is None:pending.append('缺假设资料核验基准日')
    data=getattr(payload,payload.kind)
    if data is None:pending.append('请填写本测算类型的实际参数和来源')
    else:
        _evidence(data,'测算参数',pending)
        if payload.kind=='insurance_initial':
            if not data.group_id:pending.append('缺合同组编号')
            if not data.contract_scope_source_ref:pending.append('缺保险合同适用范围及签发人角色依据，不能仅凭企业名称适用保险准则')
            for field,label in [('cashflow_boundary_confirmed','现金流合同边界'),('grouping_confirmed','合同组合及亏损分组'),('ra_excluded_from_scenario_flows','情景现金流未重复计入非金融风险调整'),('initial_day_cashflows_complete','初始日现金流及获取现金流资产处理')]:
                if not getattr(data,field):pending.append(label+'尚未确认')
            rates=_curve(data.curve,payload,pending);valid=_scenarios(data.scenarios,pending);expected=ZERO
            for scenario in data.scenarios:
                value,detail=_pv(scenario.flows,rates,scale,pending,scenario.key+'/');rows+=detail
                if value is None:valid=False
                else:expected+=scenario.probability*value
            ra,risk_metrics,risk_rows=_risk_adjustment(data,scale,pending);rows+=risk_rows
            if ra is None:valid=False
            if valid:
                fcf=expected+ra;csm=max(-fcf,ZERO);loss=max(fcf,ZERO)
                measures=dict(expected_cashflow_pv=_n(expected),risk_adjustment=_n(ra),fulfilment_cashflows=_n(fcf),initial_csm=_n(csm),initial_loss=_n(loss),initial_net_position=_n(fcf+csm),**risk_metrics)
                checks['fulfilment_plus_csm_minus_net_position']='0'
        elif payload.kind=='insurance_csm':
            if not data.contract_scope_source_ref:pending.append('缺保险合同适用范围及签发人角色依据')
            fields=['opening','additions','additions_interest','locked_in_annual_rate','elapsed_years','future_service_adverse_change','fx','opening_loss_component']
            missing=[f for f in fields if getattr(data,f) is None]
            if missing:pending.append('缺CSM/亏损滚动参数：'+'、'.join(CSM.model_fields[k].title or k for k in missing))
            for f,label in [('locked_rate_source_ref','锁定利率'),('service_change_source_ref','未来服务变动及当期/未来划分'),('coverage_units_source_ref','责任单元确定方法')]:
                if not getattr(data,f):pending.append('缺'+label+'来源')
            if not data.measurement_scope_confirmed:pending.append('须确认非直接分红GMM、未来服务变动及亏损部分其他分配已另核')
            if not data.group_id:pending.append('缺合同组编号')
            for unit in data.units:_evidence(unit,'责任单元'+unit.key,pending)
            current=sum((u.units for u in data.units if u.period=='current'),ZERO);total=sum((u.units for u in data.units),ZERO)
            if total<=0:pending.append('当期及未来责任单元合计须大于0')
            if not any(u.period=='current' for u in data.units):pending.append('缺当期责任单元；零服务亦需明确列0')
            if not missing and total>0:
                if data.opening>0 and data.opening_loss_component>0:pending.append('同一GMM合同组不得同时以正CSM和亏损部分开账，请核对分组及滚动时点')
                interest=data.opening*((ONE+data.locked_in_annual_rate)**data.elapsed_years-ONE)*scale+data.additions_interest*scale
                available=(data.opening+data.additions+data.fx)*scale+interest
                if available<0:pending.append('利息及汇兑调整后CSM为负，须核对分类和锁定利率')
                else:
                    adverse=data.future_service_adverse_change*scale;old_loss=data.opening_loss_component*scale
                    if adverse>=0:pre=max(available-adverse,ZERO);loss_added=max(adverse-available,ZERO);loss_reversed=ZERO
                    else:loss_reversed=min(-adverse,old_loss);pre=available-adverse-loss_reversed;loss_added=ZERO
                    release=pre*current/total;closing=pre-release;loss_closing=old_loss+loss_added-loss_reversed
                    measures=dict(interest=_n(interest),csm_before_service=_n(pre),current_units=_n(current),total_units=_n(total),csm_release=_n(release),csm_closing=_n(closing),loss_added=_n(loss_added),loss_reversed=_n(loss_reversed),loss_after_future_service_change=_n(loss_closing))
                    checks['csm_release_plus_closing_minus_before']=_n(release+closing-pre)
                    rows=[dict(item=u.key,period=u.period,units=_n(u.units),source_ref=u.source_ref) for u in data.units]
        elif payload.kind=='ecl':
            valid=_scenarios(data.scenarios,pending)
            if data.original_effective_annual_rate is None:pending.append('缺原实际年有效利率');valid=False
            if data.expected_life_years is None:pending.append('缺预期存续年限');valid=False
            for f,label in [('stage_source_ref','风险阶段及信用恶化判断'),('rate_source_ref','原实际利率'),('calibrated_pd_lgd_ead_source_ref','前瞻性PD/LGD/EAD校准')]:
                if not getattr(data,f):pending.append('缺'+label+'来源')
            if not data.instrument_id:pending.append('缺金融工具编号')
            if not data.lgd_is_undiscounted:pending.append('须确认LGD未重复包含折现；已折现LGD不得再次折现')
            if data.purchased_credit_impaired:pending.append('购买或源生信用减值须经信用调整实际利率与累计变动模型，本入口不适用');valid=False
            total=ZERO
            for scenario in data.scenarios:
                if not scenario.buckets:pending.append('情景'+scenario.key+'缺违约损失事件');valid=False
                pd_sum=sum((b.marginal_pd for b in scenario.buckets),ZERO)
                if pd_sum>ONE:pending.append('情景'+scenario.key+'无条件边际PD合计超过1；累计PD须先转边际');valid=False
                if data.stage==3 and (len(scenario.buckets)!=1 or pd_sum!=ONE or scenario.buckets[0].default_years!=ZERO):pending.append('第三阶段须单笔时点0、PD为1的剩余损失估计；复杂回收路径须另用现金短缺模型');valid=False
                subtotal=ZERO
                for bucket in scenario.buckets:
                    _evidence(bucket,'违约事件'+bucket.key,pending)
                    if data.expected_life_years is not None and (bucket.default_years>data.expected_life_years or bucket.loss_years>data.expected_life_years):pending.append('事件'+bucket.key+'超过明确存续/最终回收期限');valid=False
                    included=data.stage!=1 or bucket.default_years<=ONE
                    df=ONE/((ONE+data.original_effective_annual_rate)**bucket.loss_years) if data.original_effective_annual_rate is not None else None
                    value=bucket.marginal_pd*bucket.lgd*bucket.ead*scale*df if df is not None else None
                    rows.append(dict(item=scenario.key+'/'+bucket.key,default_years=_n(bucket.default_years),loss_years=_n(bucket.loss_years),pd=_n(bucket.marginal_pd),lgd=_n(bucket.lgd),ead=_n(bucket.ead*scale),discount_factor=_n(df),included=included,present_value=_n(value),weighted_value=_n(value*scenario.probability) if value is not None and included else '0' if not included else None,source_ref=bucket.source_ref,formula='情景概率×无条件边际PD×未折现LGD×EAD÷(1+原实际利率)^损失结算年数'))
                    if included and value is not None:subtotal+=value
                total+=subtotal*scenario.probability
            if valid:measures=dict(expected_credit_loss=_n(total),stage=data.stage,horizon='未来12个月内违约事件的全部存续期损失' if data.stage==1 else '整个预期存续期')
        elif payload.kind=='life_cohort':
            measures,rows,checks,generated_insurance_input,discount_rows=_project_life(data,payload,scale,pending)
        elif payload.kind=='dcf':
            rates=_curve(data.curve,payload,pending);value,rows=_pv(data.flows,rates,scale,pending)
            if not data.asset_id:pending.append('缺计量资产或负债编号')
            if not data.measurement_unit_source_ref:pending.append('缺计量单元、估值方法及公允价值层次来源')
            if not data.market_participant_assumptions_confirmed:pending.append('未确认市场参与者假设及可观察输入优先')
            if not data.cashflow_currency_basis_consistent:pending.append('未确认名义实际、税前税后及币种与折现率一致')
            terminal_pv=ZERO
            if data.terminal_value is not None:
                if not data.terminal_source_ref or not data.terminal_excludes_explicit_flows:pending.append('终值缺来源或尚未排除与明确预测现金流重复')
                if any(f.years>data.terminal_years for f in data.flows):pending.append('明确现金流不得晚于终值时点，须核实重复范围')
                df=_factor(data.terminal_years,rates,pending);terminal_pv=data.terminal_value*scale*df if df is not None else None
                rows.append(dict(item='终值',years=_n(data.terminal_years),amount=_n(data.terminal_value*scale),discount_factor=_n(df),present_value=_n(terminal_pv),source_ref=data.terminal_source_ref,formula='终值÷(1+对应期限即期利率)^期限'))
            if value is not None and terminal_pv is not None:measures=dict(explicit_cashflows_pv=_n(value),terminal_value_pv=_n(terminal_pv),discounted_value=_n(value+terminal_pv))
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant())) if db is not None else None
    applicability=dict(standard=company.accounting_standard if company else None,industry=company.industry if company else None,usage='analytical_workpaper')
    if company and payload.kind!='dcf' and company.accounting_standard!='企业会计准则':
        pending.append('当前账套未执行企业会计准则；ECL/GMM仅供学习测算，不得直接替代小企业准则处理，须先核定适用准则')
        applicability['usage']='learning_only'
    pending=list(dict.fromkeys(pending));ready=not pending and bool(measures)
    title={'insurance_initial':'保险合同初始计量','insurance_csm':'CSM责任单元及亏损核验','ecl':'预期信用损失','dcf':'现金流折现估值','life_cohort':'生命队列现金流投影'}[payload.kind]
    proposed=[]
    if ready:
        mapping={'insurance_initial':{'risk_adjustment':'risk_adjustment','initial_csm':'csm_new'},'insurance_csm':{'interest':'csm_interest','csm_release':'csm_release','csm_closing':'csm_closing'},'ecl':{'expected_credit_loss':'allowance'},'dcf':{'discounted_value':'valuation_amount'},'life_cohort':{'projected_cashflow_pv':'expected_cashflow_pv'}}[payload.kind]
        for metric,target in mapping.items():
            # 初始FCF含初始日现金，不冒充期末future余额。
            value=measures[metric]
            proposed.append(dict(metric=metric,target_field=target,value=value,currency=payload.currency,unit='yuan',source_ref=data.source_ref,measurement_date=payload.measurement_date.isoformat(),object_id=getattr(data,'group_id',getattr(data,'instrument_id',getattr(data,'asset_id',''))),requires_explicit_adoption=True,notice='仅单合同组/工具测算候选，须按组和期间归集，不能覆盖企业或阶段总额；核对计量日、单位及底稿快照后显式采用。'))
    count_metrics={'initial_policies','expected_deaths','expected_lapses','expected_maturities','ending_policies','current_units','total_units'}
    return dict(year=payload.year,company=company.name if company else '未绑定企业的参数测算',currency=payload.currency,input_unit=payload.unit,result_unit='元',kind=payload.kind,title=title,version=VERSION,measurement_date=payload.measurement_date.isoformat(),assumptions_as_of=payload.assumptions_as_of.isoformat() if payload.assumptions_as_of else None,applicability=applicability,measures=measures,rows=rows,discount_rows=discount_rows,checks=checks,pending=pending,errors=[],valuation_ready=ready,filing_ready=False,limitations=LIMITATIONS,sources=list(SOURCES.values()),proposed_values=proposed,generated_insurance_input=generated_insurance_input if ready else None,generated_insurance_notice='队列生成的是同一输入的期望现金流；须另核合同边界、分组和风险调整后显式采用，不可再同时加入重复外部情景。初始日保费保留为时点0流入，不冒充已收款后的期末负债。' if payload.kind=='life_cohort' else None,metrics=[dict(label=METRIC_LABELS.get(k,k),value=v,unit='期望份数/责任单元' if k in count_metrics else '小数概率' if k=='risk_confidence_level' else '' if k in {'stage','horizon'} else '元',formula=FORMULAS.get(k,'见逐项参数及计算明细'),source_ref=data.source_ref if data else '') for k,v in measures.items()],sheets=[dict(title=title,rows=[dict(item=k,value=v) for k,v in measures.items()])])


def workspace_validate(raw_dict):return ValuationIn.model_validate(raw_dict).model_dump(mode='json')

def workspace_preview(db,raw_dict):return build_valuation(db,ValuationIn.model_validate(raw_dict))


def valuation_workbook(data):
    book=Workbook();cover=book.active;cover.title='测算状态与依据'
    for k,label in {'company':'企业','year':'年度','title':'测算类型','currency':'币种','input_unit':'金额输入单位','result_unit':'结果单位','measurement_date':'计量日','assumptions_as_of':'假设资料基准日','version':'规则版本','valuation_ready':'参数及核验就绪','filing_ready':'正式报送批准'}.items():cover.append([label,str(data[k])])
    for message in data['pending']+data['limitations']:cover.append(['待核验/边界',message])
    for source in data['sources']:cover.append(['官方依据',source['title'],source['articles'],source['url']])
    values=book.create_sheet('测算结果')
    values.append(['指标','数值或结论','单位','计算式','来源'])
    for metric in data['metrics']:values.append([metric['label'],str(metric['value']),metric['unit'],metric['formula'],metric['source_ref']])
    detail=book.create_sheet('明细与计算式');columns=list(dict.fromkeys(k for row in data['rows'] for k in row));detail.append(columns or ['未填明细'])
    for row in data['rows']:detail.append([str(row.get(k,'')) for k in columns])
    if data.get('discount_rows'):
        discounted=book.create_sheet('投影现金流贴现明细');columns=list(dict.fromkeys(k for row in data['discount_rows'] for k in row));discounted.append(columns)
        for row in data['discount_rows']:discounted.append([str(row.get(k,'')) for k in columns])
    for sheet in book:
        sheet.freeze_panes='A2'
        for cells in sheet:
            for cell in cells:
                if isinstance(cell.value,str):cell.data_type='s'
    stream=BytesIO();book.save(stream);return stream.getvalue()


def examples(year):
    source='合成手算参数，仅用于隔离验收，不是市场行情或本企业假设'
    def yes(**kwargs):return dict(source_ref=source,complete=True,**kwargs)
    def curve(points):return yes(as_of=f'{year}-12-31',currency='CNY',points=[dict(years=str(t),annual_rate=str(r)) for t,r in points])
    def base(kind,value):return dict(year=year,measurement_date=f'{year}-12-31',assumptions_as_of=f'{year}-12-31',currency='CNY',unit='yuan',kind=kind,**{kind:value})
    def flow(key,t,amount):return yes(key=key,years=str(t),amount=str(amount))
    initial=base('insurance_initial',yes(group_id='SYN-GMM',scenarios=[yes(key='base',probability='1',flows=[flow('premium',0,-120),flow('claim',1,110)])],curve=curve([(1,'.1')]),nonfinancial_risk_adjustment='10',risk_adjustment_source_ref=source,cashflow_boundary_confirmed=True,grouping_confirmed=True,ra_excluded_from_scenario_flows=True,initial_day_cashflows_complete=True))
    csm=base('insurance_csm',yes(group_id='SYN-CSM',opening='100',additions='0',additions_interest='0',locked_in_annual_rate='.1',elapsed_years='1',future_service_adverse_change='10',fx='0',opening_loss_component='0',units=[yes(key='current',period='current',units='1'),yes(key='future',period='future',units='3')],locked_rate_source_ref=source,service_change_source_ref=source,coverage_units_source_ref=source,measurement_scope_confirmed=True))
    ecl=base('ecl',yes(instrument_id='SYN-LOAN',stage=1,original_effective_annual_rate='.1',expected_life_years='2',scenarios=[yes(key='base',probability='1',buckets=[yes(key='default-first-year-loss-next-year',default_years='1',loss_years='2',marginal_pd='.1',lgd='.5',ead='242')])],stage_source_ref=source,rate_source_ref=source,calibrated_pd_lgd_ead_source_ref=source,lgd_is_undiscounted=True))
    dcf=base('dcf',yes(asset_id='SYN-DCF',flows=[flow('year1',1,110),flow('year2',2,144)],curve=curve([(1,'.1'),(2,'.2')]),measurement_unit_source_ref=source,market_participant_assumptions_confirmed=True,cashflow_currency_basis_consistent=True))
    initial['insurance_initial']['contract_scope_source_ref']=source;csm['insurance_csm']['contract_scope_source_ref']=source
    life=base('life_cohort',yes(group_id='SYN-LIFE-2Y',initial_policies=1000,periods=[yes(year_index=1,death_probability='.1',lapse_probability='.2',premium_per_opening_policy='10',expense_per_opening_policy='1',death_benefit_per_death='100',surrender_benefit_per_lapse='5'),yes(year_index=2,death_probability='.1',lapse_probability='.1',premium_per_opening_policy='10',expense_per_opening_policy='1',death_benefit_per_death='100',surrender_benefit_per_lapse='5')],maturity_benefit_per_survivor='20',curve=curve([(1,'.1'),(2,'.1')]),mortality_source_ref=source,lapse_source_ref=source,expense_source_ref=source,contract_scope_source_ref=source,homogeneous_closed_cohort_confirmed=True,annual_exclusive_probabilities_confirmed=True,start_premiums_expenses_end_benefits_confirmed=True,final_maturity_exits_all_survivors=True))
    return [dict(title='GMM初始确认',synthetic=True,input=initial,expected={'fulfilment_cashflows':'-10','initial_csm':'10','initial_loss':'0'},manual_answer='-120+110/1.1+10=-10；CSM=10；净头寸0不是收款后的负债账面余额'),dict(title='CSM责任单元',synthetic=True,input=csm,expected={'interest':'10','csm_release':'25','csm_closing':'75'},manual_answer='(100+100×10%−10)×1/(1+3)=25；期末75'),dict(title='12月违约、全存续损失',synthetic=True,input=ecl,expected={'expected_credit_loss':'10'},manual_answer='0.1×0.5×242÷1.1²=10；阶段1不能截断违约后损失'),dict(title='非平坦即期曲线',synthetic=True,input=dcf,expected={'discounted_value':'200'},manual_answer='110/1.1+144/1.2²=200，不将即期曲线当远期率逐年相乘'),dict(title='两年封闭生命队列',synthetic=True,input=life,expected={'expected_deaths':'170','expected_lapses':'270','expected_maturities':'560','ending_policies':'0','projected_net_outflow':'14250','projected_cashflow_pv':'10603.305785123967'},manual_answer='年1：100死亡、200退保、700存续；年2：70死亡、70退保、560期满；净时点现金流t0=-9000,t1=4700,t2=18550；现值=1283000/121。概率是互斥发生率，非独立单减率。')]


router=APIRouter(prefix='/api/reports/valuation',tags=['valuation-workpapers'],dependencies=[Depends(_read)])


@router.get('/template')
def template(year:int=Query(ge=2019,le=2100)):
    blank=dict(year=year,measurement_date=f'{year}-12-31',currency='CNY',unit='yuan',kind='dcf',dcf={})
    return dict(version=VERSION,title='精算及估值参数工作底稿',synthetic=False,notice='默认空白draft不带业务确认；examples均为合成手算输入。',example=blank,draft=blank,blank=blank,examples=examples(year),input_schema=ValuationIn.model_json_schema(),sources=list(SOURCES.values()),limitations=LIMITATIONS,forms={'blank_parameters':{k:c().model_dump(mode='json') for k,c in [('insurance_initial',InsuranceInitial),('insurance_csm',CSM),('ecl',ECL),('dcf',DCF),('life_cohort',LifeCohort)]}})


@router.post('/preview')
def preview(payload:ValuationIn,db=Depends(get_db)):return build_valuation(db,payload)


@router.post('/export-excel')
def export(payload:ValuationIn,db=Depends(get_db)):
    return StreamingResponse(iter([valuation_workbook(build_valuation(db,payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="valuation-workpaper.xlsx"'})
