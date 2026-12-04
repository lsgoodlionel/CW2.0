"""金融两期四表证据补全。计算不写账，保险计量仅核验给定底稿，不作精算。"""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .database import get_db
from .financial_rules import _tenant
from .report_disclosures import _read
from .sector_reports import build_sector_report, catalog, ALIASES, EQUITY_COLUMNS, FINANCIAL_SOURCE, INSURANCE_SOURCE

VERSION='2026.12.4-sector-statements-2'
INSURANCE_STANDARD='https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/202202/t20220224_3790240.htm'
FINANCIAL_STANDARD='https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170908_2694655.htm'
ZERO=Decimal(0)
EQ=[c for c in EQUITY_COLUMNS if c!='所有者权益合计']
EXTRA_INCOME=('营业外收入',)
EXTRA_EXPENSE=('营业外支出','所得税费用')
RISK_KEYS={'credit','liquidity','market','fair_value','impairment'}
PORTFOLIO_ITEMS={'保险合同资产','保险合同负债','分出再保险合同资产','分出再保险合同负债'}
CREDIT_LABELS={'opening':'期初减值准备','provision':'本期计提或转回','other_change':'其他净变动',
    'writeoffs':'本期核销','recoveries':'已核实收回','closing':'期末减值准备'}
CREDIT_NUMBERS=tuple(CREDIT_LABELS)
INSURANCE_LABELS={'fulfilment_future':'未来履约现金流净负债（不含风险调整）','risk_adjustment':'非金融风险调整',
    'incurred_claims':'已发生赔款负债','reported_liability':'列报净负债（资产填负数）',
    'csm_opening':'期初合同服务边际','csm_new':'新增合同服务边际','csm_interest':'服务边际利息',
    'csm_future_change':'未来服务不利变化扣减额','csm_fx':'服务边际汇兑变动','csm_release':'服务边际本期摊销',
    'csm_closing':'期末合同服务边际','loss_opening':'期初亏损部分','loss_added':'新增亏损部分',
    'loss_released':'释放或转回亏损部分','loss_closing':'期末亏损部分','paa_remaining_liability':'保费分配法未到期责任负债',
    'loss_recovery':'再保险亏损摊回部分'}
CSM_FIELDS=('csm_opening','csm_new','csm_interest','csm_future_change','csm_fx','csm_release','csm_closing')


def insurance_required(method,kind):
    keys=['incurred_claims','reported_liability','loss_opening','loss_added','loss_released','loss_closing']
    keys+=['fulfilment_future','risk_adjustment',*CSM_FIELDS] if method=='GMM' else ['paa_remaining_liability']
    if kind=='reinsurance':keys.append('loss_recovery')
    return keys


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False,str_strip_whitespace=True)


class Evidence(Strict):
    basis:str=Field(min_length=3,max_length=2000)
    complete:bool=False


class LineFact(Evidence):
    item:str=Field(min_length=1,max_length=150)
    value:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    status:Literal['confirmed','not_applicable']='confirmed'

    @model_validator(mode='after')
    def valid(self):
        if self.status=='confirmed' and self.value is None:raise ValueError('已确认项目须给定金额')
        if self.status=='not_applicable' and self.value is not None:raise ValueError('不适用不应同时提供金额')
        return self


class CashLine(Evidence):
    item:str=Field(min_length=1,max_length=150)
    amount:Decimal=Field(ge=0,max_digits=20,decimal_places=2)


class Cash(Evidence):
    opening:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    closing:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    fx:Decimal=Field(max_digits=20,decimal_places=2)
    excluded_money:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    other_equivalents:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    lines:list[CashLine]=Field(default_factory=list,max_length=3000)


class EquityChange(Evidence):
    kind:Literal['net_profit','oci','capital','distribution','reserve','transfer','policy_change','prior_error','other']
    cells:dict[str,Decimal]


class Equity(Evidence):
    opening:dict[str,Decimal]
    changes:list[EquityChange]=Field(default_factory=list,max_length=1000)
    other_equity_split:dict[str,Decimal]=Field(default_factory=dict)


class OCI(Evidence):
    nonreclassifiable:Decimal=Field(max_digits=20,decimal_places=2)
    reclassifiable:Decimal=Field(max_digits=20,decimal_places=2)
    tax_effect:Decimal=Field(max_digits=20,decimal_places=2)
    reclassification:Decimal=Field(max_digits=20,decimal_places=2)


class EPS(Evidence):
    applicable:bool
    ordinary_weighted_shares:Decimal|None=Field(default=None,gt=0,max_digits=24,decimal_places=6)
    preferred_dividends:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    dilution_applicable:bool|None=None
    diluted_weighted_shares:Decimal|None=Field(default=None,gt=0,max_digits=24,decimal_places=6)
    dilution_profit_adjustment:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)


class Risk(Evidence):
    key:Literal['credit','liquidity','market','fair_value','impairment']
    conclusion:str=Field(min_length=3,max_length=5000)


class DraftEvidence(Evidence):
    basis:str=Field(default='',max_length=2000)

    @model_validator(mode='after')
    def confirmed_basis(self):
        if self.complete and len(self.basis)<3:raise ValueError('确认完整前须提供至少3字的真实核验依据')
        return self


class CreditStage(Strict):
    stage:Literal[1,2,3]
    gross:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    allowance:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)


class CreditLoss(DraftEvidence):
    stages:list[CreditStage]=Field(default_factory=list,max_length=3)
    opening:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    provision:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    other_change:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    writeoffs:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    recoveries:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    closing:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)

    @model_validator(mode='after')
    def unique_stages(self):
        if len({x.stage for x in self.stages})!=len(self.stages):raise ValueError('阶段不得重复')
        if self.complete:
            if {x.stage for x in self.stages}!={1,2,3}:raise ValueError('确认完整前须分别列示三阶段')
            missing=[key for key in CREDIT_NUMBERS if getattr(self,key) is None]
            if missing or any(x.gross is None or x.allowance is None for x in self.stages):raise ValueError('确认完整前须补齐三阶段敞口、准备及滚动全部金额')
        return self


class InsuranceGroup(DraftEvidence):
    group_id:str=Field(default='',max_length=80)
    portfolio:str=Field(default='',max_length=100)
    kind:Literal['issued','reinsurance']|None=None
    method:Literal['GMM','PAA']|None=None
    fulfilment_future:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    risk_adjustment:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    incurred_claims:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    reported_liability:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    csm_opening:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    csm_new:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    csm_interest:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    csm_future_change:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    csm_fx:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    csm_release:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    csm_closing:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    loss_opening:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    loss_added:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    loss_released:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    loss_closing:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    paa_remaining_liability:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    coverage_months:int|None=Field(default=None,gt=0,le=1200)
    paa_approximation_basis:str=Field(default='',max_length=2000)
    underlying_group:str|None=None
    ceded_share:Decimal|None=Field(default=None,ge=0,le=1,max_digits=10,decimal_places=8)
    loss_recovery:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)


    @model_validator(mode='after')
    def confirmed_amounts(self):
        if self.complete:
            if not self.group_id or not self.portfolio or self.kind is None or self.method is None:raise ValueError('确认完整前须给出组号、组合、合同类型及计量方法')
            if any(getattr(self,key) is None for key in insurance_required(self.method,self.kind)):raise ValueError('确认完整前须补齐该计量方法所需金额，不能用缺省代替已确认零')
        return self


class PeriodEvidence(Evidence):
    line_facts:list[LineFact]=Field(default_factory=list,max_length=500)
    cash:Cash|None=None
    equity:Equity|None=None
    oci:OCI|None=None
    eps:EPS|None=None
    risks:list[Risk]=Field(default_factory=list,max_length=5)
    credit_loss:CreditLoss|None=None
    insurance_groups:list[InsuranceGroup]=Field(default_factory=list,max_length=2000)
    insurance_scope_complete:bool=False

    @model_validator(mode='after')
    def unique(self):
        for values,key in [(self.line_facts,'item'),(self.risks,'key'),(self.insurance_groups,'group_id')]:
            ids=[getattr(x,key) for x in values if getattr(x,key)]
            if len(ids)!=len(set(ids)):raise ValueError('明细项目、风险或合同组编号不得重复')
        return self


class SectorStatementsIn(Strict):
    year:int=Field(ge=2019,le=2100)
    sector:Literal['bank','securities','insurance']|None=None
    current:PeriodEvidence
    comparative:PeriodEvidence


def _ledger(db,year):
    """补充期初现金、未结转利润及账内额；独立损益结转不冲掉真实利润。"""
    tenant=_tenant();end=date(year,12,31);start=date(year,1,1)
    rows=db.execute(select(models.VoucherEntry,models.Voucher,models.Account).join(models.Voucher,models.Voucher.id==models.VoucherEntry.voucher_id).join(models.Account,models.Account.id==models.VoucherEntry.account_id).where(
        models.VoucherEntry.tenant_id==tenant,models.Voucher.tenant_id==tenant,models.Account.tenant_id==tenant,models.Voucher.status=='posted',models.Voucher.voucher_date<=end)).all()
    grouped=defaultdict(list)
    for row in rows:grouped[row[1].id].append(row)
    balances=defaultdict(Decimal);movement=defaultdict(Decimal);sources=defaultdict(list);opening=defaultdict(Decimal)
    for ident,lines in grouped.items():
        transfer=any(a.name=='本年利润' and a.category=='equity' for e,v,a in lines) and all(a.category=='profit' or (a.name=='本年利润' and a.category=='equity') for e,v,a in lines)
        for e,v,a in lines:
            key=(a.category,a.name);delta=e.debit-e.credit;balances[key]+=delta
            sources[key].append(dict(voucher_id=v.id,voucher_no=v.voucher_no,entry_id=e.id))
            if v.voucher_date<start:opening[key]+=delta
            elif not transfer:
                movement[key]+=delta;sources[('movement',a.category,a.name)].append(dict(voucher_id=v.id,voucher_no=v.voucher_no,entry_id=e.id))
    return balances,movement,opening,sources


def _insurance(facts,pending,label,ledger):
    values={item:ZERO for item in PORTFOLIO_ITEMS};rolls=[];portfolios=defaultdict(Decimal);partial=False
    if not facts.insurance_scope_complete:pending.append(label+'：保险/再保险组合范围未核实完整')
    groups={g.group_id or f'未命名组#{index+1}':g for index,g in enumerate(facts.insurance_groups)}
    for g in groups.values():
        if not g.complete:
            partial=True;pending.append(label+'：合同组'+(g.group_id or '（未命名）')+'计量底稿未确认；未知金额未计算')
            rolls.append(dict(group_id=g.group_id,portfolio=g.portfolio,method=g.method,kind=g.kind,liability=None,csm_expected=None,loss_expected=None,
                missing=[INSURANCE_LABELS[k] for k in insurance_required(g.method,g.kind) if getattr(g,k) is None],basis=g.basis,source_url=INSURANCE_STANDARD))
            continue
        csm=g.csm_opening+g.csm_new+g.csm_interest-g.csm_future_change+g.csm_fx-g.csm_release if g.method=='GMM' else None
        if g.method=='GMM' and csm!=g.csm_closing:pending.append(label+'：合同组'+g.group_id+'合同服务边际滚动不平')
        if g.kind=='issued' and g.csm_closing is not None and g.csm_closing<0:pending.append(label+'：签发合同服务边际不能为负，应核实亏损部分')
        if g.loss_opening+g.loss_added-g.loss_released!=g.loss_closing:pending.append(label+'：合同组'+g.group_id+'亏损部分滚动不平')
        if g.method=='GMM':total=g.fulfilment_future+g.risk_adjustment+g.csm_closing+g.incurred_claims
        else:
            if not (g.coverage_months and g.coverage_months<=12) and not g.paa_approximation_basis:
                pending.append(label+'：保费分配法须核实不超过一年责任期或合理近似条件')
            if g.paa_remaining_liability is None:pending.append(label+'：保费分配法缺未到期责任计量');total=None
            else:total=g.paa_remaining_liability+g.incurred_claims
            if any((g.csm_opening,g.csm_new,g.csm_interest,g.csm_future_change,g.csm_fx,g.csm_release,g.csm_closing)):
                pending.append(label+'：保费分配法不应套用合同服务边际摊销')
        if total is not None and total!=g.reported_liability:pending.append(label+'：合同组'+g.group_id+'计量组成与列报余额不符')
        if g.loss_closing>max(g.reported_liability,ZERO):pending.append(label+'：亏损部分超过相应负债，须核实分配')
        if g.kind=='reinsurance' and g.loss_recovery:
            underlying=groups.get(g.underlying_group)
            if not underlying or not underlying.complete or underlying.kind!='issued' or g.ceded_share is None or g.loss_recovery>underlying.loss_closing*g.ceded_share:
                pending.append(label+'：再保险亏损摊回部分缺对应合同组或超过承保亏损与分出比例')
        portfolios[(g.kind,g.portfolio)]+=g.reported_liability
        rolls.append(dict(group_id=g.group_id,portfolio=g.portfolio,method=g.method,kind=g.kind,
            liability=str(g.reported_liability),csm_expected=None if csm is None else str(csm),loss_expected=str(g.loss_opening+g.loss_added-g.loss_released),basis=g.basis,source_url=INSURANCE_STANDARD))
    if partial:return {item:None for item in PORTFOLIO_ITEMS},rolls
    for (kind,portfolio),amount in portfolios.items():
        prefix='保险' if kind=='issued' else '分出再保险'
        values[prefix+'合同负债' if amount>=0 else prefix+'合同资产']+=abs(amount)
    for kind,prefix in [('issued','保险'),('reinsurance','分出再保险')]:
        keys=[('asset',prefix+'合同资产'),('liability',prefix+'合同负债')]
        known=any(key in ledger for key in keys)
        ledger_net=sum((ledger.get(k,ZERO) for k in keys),ZERO)
        actual=values[prefix+'合同资产']-values[prefix+'合同负债']
        if actual and not known:pending.append(label+'：'+prefix+'合同组合有余额而账内无对应科目来源')
        elif known and ledger_net!=actual:pending.append(label+'：'+prefix+'合同组合借贷列报与账内净余额不符')
    return values,rolls


def _credit_loss(fact,loan_net,ledger,pending,label):
    if fact is None:
        if loan_net:pending.append(label+'：贷款有余额，须补三阶段信用风险和减值准备滚动勾稽')
        return None
    if not fact.complete:
        pending.append(label+'：三阶段及减值底稿尚未核实；未知金额未计算')
        return dict(gross=None,allowance=None,net=None,rollforward_expected=None,basis=fact.basis,
            missing=[CREDIT_LABELS[k] for k in CREDIT_NUMBERS if getattr(fact,k) is None]+
                    [f'第{s.stage}阶段'+('风险敞口' if key=='gross' else '减值准备') for s in fact.stages for key in ('gross','allowance') if getattr(s,key) is None])
    gross=sum((s.gross for s in fact.stages),ZERO);allowance=sum((s.allowance for s in fact.stages),ZERO)
    expected=fact.opening+fact.provision+fact.other_change-fact.writeoffs+fact.recoveries
    if any(s.allowance>s.gross for s in fact.stages):pending.append(label+'：分阶段减值准备超过该阶段风险敞口')
    if allowance!=fact.closing or expected!=fact.closing:pending.append(label+'：三阶段减值准备合计或滚动与期末不一致')
    if loan_net is not None and gross-allowance!=loan_net:pending.append(label+'：贷款风险敞口减准备与已列报贷款净额不一致')
    if ('asset','贷款损失准备') in ledger and -ledger[('asset','贷款损失准备')]!=allowance:pending.append(label+'：阶段减值准备与账内贷款损失准备不符')
    return dict(gross=str(gross),allowance=str(allowance),net=str(gross-allowance),rollforward_expected=str(expected),basis=fact.basis,
        formula='期末准备=期初+本期计提/转回+其他净变动-核销+已核实收回；贷款净额=三阶段敞口-准备',
        limitation='校验已给定预期信用损失底稿，不替代违约概率、损失率、阶段迁移和前瞻情景模型')


def _period(db,base,evidence,index,pending):
    label='本期' if index==0 else '比较期';year=base['year']-index;groups=catalog(base['sector'])
    ledger,movement,opening,refs=_ledger(db,year);facts={f.item:f for f in evidence.line_facts}
    if not evidence.complete:pending.append(label+'：全年账内资料及补充事实未核实完整')
    values={};provenance={};rows_by={r['item']:r for s in base['sheets'][:2] for r in s['rows'] if r['category'] in {'asset','liability','equity','income','expense'}}
    known_items=set(sum((groups[c] for c in ('asset','liability','equity','income','expense')),[]))|set(EXTRA_INCOME+EXTRA_EXPENSE)
    for unknown in facts.keys()-known_items:pending.append(label+'：未知补充项目'+unknown)
    insurance_values,rolls=_insurance(evidence,pending,label,ledger) if base['sector']=='insurance' else ({},[])
    if base['sector']!='insurance' and evidence.insurance_groups:pending.append(label+'：非保险行业不能提供保险组合替代账内项目')
    for item in known_items:
        row=rows_by.get(item);known=None
        if row and row['status']=='ledger':known=Decimal(row['current' if index==0 else 'previous'])
        if item in EXTRA_INCOME+EXTRA_EXPENSE:
            if ('profit',item) in ledger:known=movement[('profit',item)]*(-1 if item in EXTRA_INCOME else 1)
        if item=='未分配利润':
            unclosed=-sum((v for (category,name),v in ledger.items() if category=='profit'),ZERO)
            if any(category=='profit' for category,name in ledger):known=(known or ZERO)+unclosed
        if item in insurance_values:known=insurance_values[item] if evidence.insurance_scope_complete else None
        fact=facts.get(item)
        if known is not None:
            category='profit' if item in groups['income']+groups['expense']+list(EXTRA_INCOME+EXTRA_EXPENSE) else next((c for c in ('asset','liability','equity') if item in groups[c]),'equity')
            source_keys=[('movement','profit',name) if category=='profit' else (category,name) for name in ALIASES.get(item,item).split()]
            entries=[r for key in source_keys for r in refs.get(key,[])]
            values[item]=known;provenance[item]=dict(source='已过账账务/组合勾稽',entries=entries,basis=evidence.basis)
            if fact and (fact.status=='not_applicable' and known!=0 or fact.status=='confirmed' and fact.value!=known):pending.append(label+'：'+item+'补充值与已知账内金额冲突，未覆盖账内数')
        elif item in insurance_values and insurance_values[item] is None:
            values[item]=None;pending.append(label+'：'+item+'组合底稿尚未确认完整，未使用零额或补充事实覆盖')
        elif fact and fact.complete:
            values[item]=fact.value if fact.status=='confirmed' else ZERO;provenance[item]=dict(source='已确认补充事实' if fact.status=='confirmed' else '已核定不适用',basis=fact.basis)
        else:values[item]=None;pending.append(label+'：'+item+'缺少可确认账内值或不适用依据')
    unknown=[r for r in base['unmapped_accounts'] if not (r['category']=='profit' and r['account_name'] in EXTRA_INCOME+EXTRA_EXPENSE)]
    if unknown:pending.append(label+'：存在未映射科目，须核实其列报，不能将完整性声明代替映射')
    credit=_credit_loss(evidence.credit_loss,values.get('发放贷款和垫款'),ledger,pending,label)
    if base['sector']=='insurance':
        releases=sum((g.csm_release for g in evidence.insurance_groups if g.complete and g.kind=='issued' and g.method=='GMM'),ZERO)
        if releases and values.get('保险服务收入') is not None and releases>values['保险服务收入']:
            pending.append(label+'：合同服务边际摊销超过保险服务收入，须核对收入组成与投资成分剔除')
    def total(items):return None if any(values.get(k) is None for k in items) else sum((values[k]*(-1 if k in {'库存股','摊回保险服务费用','分出再保险财务收益'} else 1) for k in items),ZERO)
    assets=total(groups['asset']);liabilities=total(groups['liability']);equity=total(groups['equity']);income=total(groups['income']);expense=total(groups['expense'])
    operating=income-expense if income is not None and expense is not None else None
    profit=operating+values['营业外收入']-values['营业外支出'] if operating is not None and all(values[k] is not None for k in EXTRA_INCOME+EXTRA_EXPENSE) else None
    net=profit-values['所得税费用'] if profit is not None else None
    values.update(资产总计=assets,负债合计=liabilities,所有者权益合计=equity,营业总收入=income,营业总支出=expense,营业利润=operating,利润总额=profit,净利润=net)
    checks={}
    if assets is not None and liabilities is not None and equity is not None:
        checks['资产负债权益差额']=assets-liabilities-equity
        if checks['资产负债权益差额']:pending.append(label+'：资产负债权益不平')
        values['负债和所有者权益总计']=liabilities+equity
    else:values['负债和所有者权益总计']=None
    oci=None
    if evidence.oci and evidence.oci.complete:
        oci=evidence.oci.nonreclassifiable+evidence.oci.reclassifiable-evidence.oci.tax_effect-evidence.oci.reclassification
    else:pending.append(label+'：其他综合收益组成、所得税及重分类资料未确认')
    values['其他综合收益的税后净额']=oci;values['综合收益总额']=net+oci if net is not None and oci is not None else None
    values['基本每股收益']=values['稀释每股收益']=None
    eps=evidence.eps
    if not eps or not eps.complete:pending.append(label+'：每股收益适用性及股数未核实')
    elif eps.applicable:
        if net is None or eps.ordinary_weighted_shares is None or eps.preferred_dividends is None or eps.dilution_applicable is None:pending.append(label+'：每股收益缺归属利润/优先股股利/加权股数/稀释性')
        else:
            basic=(net-eps.preferred_dividends)/eps.ordinary_weighted_shares;values['基本每股收益']=basic
            if not eps.dilution_applicable:values['稀释每股收益']=basic
            elif eps.diluted_weighted_shares is None or eps.dilution_profit_adjustment is None:pending.append(label+'：稀释每股收益缺调整后利润及股数')
            else:
                diluted=(net-eps.preferred_dividends+eps.dilution_profit_adjustment)/eps.diluted_weighted_shares
                if diluted>basic:pending.append(label+'：潜在股份反稀释，不应直接列入稀释每股收益')
                else:values['稀释每股收益']=diluted
    risks={r.key:r for r in evidence.risks if r.complete}
    for missing in RISK_KEYS-risks.keys():pending.append(label+'：缺少'+{'credit':'信用风险','liquidity':'流动性风险','market':'市场风险','fair_value':'公允价值层次','impairment':'减值判断'}[missing]+'披露与依据')
    cash={};cash_sources={};cash_facts=evidence.cash
    cash_items={item:(group,1 if group.endswith('流入') else -1) for group,items in groups['cash'].items() for item in items}
    if not cash_facts or not cash_facts.complete:pending.append(label+'：缺少完整现金流分类及现金等价物范围')
    else:
        cash=defaultdict(Decimal)
        for line in cash_facts.lines:
            if line.item not in cash_items or not line.complete:pending.append(label+'：现金流项目未知或未核实'+line.item);continue
            cash[line.item]+=line.amount;cash_sources.setdefault(line.item,[]).append(line.basis)
        for activity in ('经营','投资','筹资'):
            for word in ('流入','流出'):cash[activity+'活动现金'+word+'小计']=sum((cash[k] for k in groups['cash'][activity+word]),ZERO)
            cash[activity+'活动产生的现金流量净额']=cash[activity+'活动现金流入小计']-cash[activity+'活动现金流出小计']
        netcash=sum((cash[a+'活动产生的现金流量净额'] for a in ('经营','投资','筹资')),ZERO)+cash_facts.fx
        cash.update({'汇率变动对现金及现金等价物的影响':cash_facts.fx,'现金及现金等价物净增加额':netcash,'期初现金及现金等价物余额':cash_facts.opening,'期末现金及现金等价物余额':cash_facts.closing})
        money_names={'库存现金','银行存款','其他货币资金','存放中央银行款项','存放同业款项'}
        money=sum((v for (cat,name),v in ledger.items() if cat=='asset' and name in money_names),ZERO)
        checks['现金首尾差额']=cash_facts.opening+netcash-cash_facts.closing
        checks['现金范围与账内余额差额']=money-cash_facts.excluded_money+cash_facts.other_equivalents-cash_facts.closing
        for key in ('现金首尾差额','现金范围与账内余额差额'):
            if checks[key]:pending.append(label+'：'+key+'不为零')
    eqrows=[];eq=evidence.equity
    closing={k:values.get(k) for k in EQ}
    other=values.get('其他权益工具')
    if other is not None:
        if eq and set(eq.other_equity_split)==set(EQ[1:4]) and sum(eq.other_equity_split.values(),ZERO)==other:closing.update(eq.other_equity_split)
        elif other==0:closing.update({k:ZERO for k in EQ[1:4]})
        else:pending.append(label+'：其他权益工具分列不完整')
    def eqtotal(cells):return None if any(v is None for v in cells.values()) else sum((v*(-1 if k=='库存股' else 1) for k,v in cells.items()),ZERO)
    if not eq or not eq.complete or set(eq.opening)!=set(EQ):pending.append(label+'：缺少权益期初列或完整变动事项')
    else:
        running=dict(eq.opening);eqrows.append(dict(item='上年年末余额',cells=dict(running),basis=eq.basis))
        movements=defaultdict(lambda:{k:ZERO for k in EQ})
        for change in eq.changes:
            if not change.complete or set(change.cells)-set(EQ):pending.append(label+'：权益变动未确认或列未知');continue
            for key,value in change.cells.items():movements[change.kind][key]+=value;running[key]+=value
        if net is not None and sum(movements['net_profit'].values(),ZERO)!=net:pending.append(label+'：权益净利润变动与利润表不一致')
        if oci is not None and movements['oci']['其他综合收益']!=oci:pending.append(label+'：权益其他综合收益与利润表不一致')
        for kind,cells in movements.items():eqrows.append(dict(item=kind,cells=cells,basis=eq.basis))
        for key in EQ:
            if closing[key] is not None:
                checks['权益-'+key]=running[key]-closing[key]
                if checks['权益-'+key]:pending.append(label+'：权益'+key+'期初加变动不等于期末')
        eqrows.append(dict(item='本年年末余额',cells=closing,basis=eq.basis))
    for row in eqrows:row['cells']={**{k:None if v is None else str(v) for k,v in row['cells'].items()},'所有者权益合计':None if eqtotal(row['cells']) is None else str(eqtotal(row['cells']))}
    return dict(values=values,cash=cash,equity=eqrows,checks=checks,provenance=provenance,cash_sources=cash_sources,insurance=rolls,credit_loss=credit,risk=[r.model_dump(mode='json') for r in evidence.risks])


def build_sector_statements(db,payload:SectorStatementsIn):
    base=build_sector_report(db,payload.year,payload.sector);pending=[]
    current=_period(db,base,payload.current,0,pending);previous=_period(db,base,payload.comparative,1,pending)
    groups=catalog(base['sector'])
    def rows(keys,category):return [dict(item=k,current=None if current['values'].get(k) is None else str(current['values'][k]),previous=None if previous['values'].get(k) is None else str(previous['values'][k]),formula='按已过账账内数与带依据补充明细归集，已知账内值禁止无勾稽覆盖',sources=current['provenance'].get(k,{}),previous_sources=previous['provenance'].get(k,{}),source_url=base['source_url'],category=category) for k in keys]
    balance=rows(groups['asset']+['资产总计']+groups['liability']+['负债合计']+groups['equity']+['所有者权益合计','负债和所有者权益总计'],'balance')
    profit=rows(groups['income']+groups['expense']+list(EXTRA_INCOME+EXTRA_EXPENSE)+['营业总收入','营业总支出','营业利润','利润总额','净利润','其他综合收益的税后净额','综合收益总额','基本每股收益','稀释每股收益'],'profit')
    cashkeys=list(dict.fromkeys([k for items in groups['cash'].values() for k in items]+list(current['cash'])+list(previous['cash'])))
    cash=[dict(item=k,current=str(current['cash'].get(k,ZERO)) if current['cash'] else None,previous=str(previous['cash'].get(k,ZERO)) if previous['cash'] else None,formula='逐项已确认现金流及现金范围调节；未提供完整证据保留空值',sources=current['cash_sources'].get(k,[]),source_url=base['source_url']) for k in cashkeys]
    prior_eq={r['item']:r for r in previous['equity']}
    eq=[dict(r,previous_cells=prior_eq.get(r['item'],{}).get('cells',{k:None for k in EQUITY_COLUMNS})) for r in current['equity']]
    checks={label+'-'+k:str(v) for label,data in [('本期',current),('比较期',previous)] for k,v in data['checks'].items()}
    # 比较期期末与本期期初必须连续，不允许以两份独立完整声明绕过。
    if payload.current.cash and payload.comparative.cash and payload.current.cash.opening!=payload.comparative.cash.closing:pending.append('现金比较期期末与本期期初不连续')
    if payload.current.equity and previous['equity']:
        closing=previous['equity'][-1]['cells']
        for key,value in payload.current.equity.opening.items():
            if closing.get(key) is not None and Decimal(closing[key])!=value:pending.append('权益比较期期末与本期期初不连续：'+key)
    return dict(company=base['company'],year=payload.year,sector=base['sector'],format=base['format'],version=VERSION,
        sheets=[dict(title='资产负债表',rows=balance),dict(title='利润表',rows=profit),dict(title='现金流量表',rows=cash),dict(title='所有者权益变动表',columns=EQUITY_COLUMNS,rows=eq)],
        checks=checks,pending=sorted(set(pending)),insurance_rollforwards={'current':current['insurance'],'comparative':previous['insurance']},credit_loss_checks={'current':current['credit_loss'],'comparative':previous['credit_loss']},risk_disclosures={'current':current['risk'],'comparative':previous['risk']},
        statements_ready=not pending,filing_ready=False,review_only=True,sources=[base['source_url'],FINANCIAL_STANDARD]+([INSURANCE_STANDARD] if base['sector']=='insurance' else []),
        limitations=['数值完整性及勾稽不等于完整精算、风险计量或主管已签收','保险仅核验已给定计量底稿，未从保单计算折现率、死亡率或履约现金流','适用当前已核验年度人民币银行/证券/保险单体报表，不含监管专表及金融混合集团合并'])


def workspace_validate(raw_dict):
    return SectorStatementsIn.model_validate(raw_dict).model_dump(mode='json')


def workspace_preview(db,raw_dict):
    return build_sector_statements(db,SectorStatementsIn.model_validate(raw_dict))


def statements_workbook(data):
    book=Workbook();cover=book.active;cover.title='状态及依据'
    for row in [('企业',data['company']),('年度',data['year']),('数值条件具备',str(data['statements_ready'])),('正式报送','未核验'),('模板版本',VERSION)]:cover.append(row)
    for source in data['sources']:cover.append(('官方原文',source))
    for message in data['pending']+data['limitations']:cover.append(('待核对/边界',message))
    for sheet in data['sheets']:
        ws=book.create_sheet(sheet['title'])
        if 'columns' in sheet:
            ws.append(['项目',*sheet['columns'],*['比较期'+c for c in sheet['columns']]])
            for row in sheet['rows']:ws.append([row['item'],*[row['cells'].get(c) for c in sheet['columns']],*[row['previous_cells'].get(c) for c in sheet['columns']]])
        else:
            ws.append(['项目','本期','比较期','计算/来源'])
            for row in sheet['rows']:ws.append([row['item'],row['current'],row['previous'],str(row['sources'])])
    for ws in book:
        ws.freeze_panes='B2'
        for row in ws:
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
    stream=BytesIO();book.save(stream);return stream.getvalue()


def evidence_forms():
    """给逐项UI的空白结构。未知金额保持null，不以示例零冒充确认。"""
    return dict(
        insurance_groups=dict(label='保险及再保险合同组',
            blank=InsuranceGroup().model_dump(mode='json'),
            identity_fields={'group_id':'合同组编号','portfolio':'所属组合','kind':'签发/分出再保险','method':'GMM/保费分配法'},
            choices={'kind':[{'value':'issued','label':'签发合同'},{'value':'reinsurance','label':'分出再保险'}],
                     'method':[{'value':'GMM','label':'一般计量模型'},{'value':'PAA','label':'保费分配法'}]},
            numbers=[dict(key=k,label=label,required_for=[m for m in ('GMM','PAA') if k in insurance_required(m,'issued')],
                          reinsurance_only=k=='loss_recovery') for k,label in INSURANCE_LABELS.items()],
            conditional_fields={'coverage_months':'PAA责任期月数；不超过12月或须说明合理近似条件',
                'paa_approximation_basis':'PAA近似计量条件依据','underlying_group':'亏损摊回对应签发合同组','ceded_share':'亏损分出比例，0到1'},
            guidance='先保存草稿，未知金额保留空白。GMM确认后才核验CSM滚动；PAA不要求填写不存在的CSM零额。再保险亏损摊回须关联已确认底层组。'),
        credit_loss=dict(label='贷款三阶段与减值准备',
            blank=CreditLoss(stages=[CreditStage(stage=n) for n in (1,2,3)]).model_dump(mode='json'),
            stage_fields={'stage':'信用风险阶段','gross':'该阶段风险敞口','allowance':'该阶段减值准备'},
            numbers=[dict(key=k,label=label,required=True) for k,label in CREDIT_LABELS.items()],
            guidance='三个阶段及滚动金额均未知时可先保存；确认完整后才计算。实际未发生的变动也应核实后明确填写0。'),
        confirmation='complete=false仅保存未核实证据，不参与数值就绪；complete=true须提供真实依据及该方法全部必要金额。')


router=APIRouter(prefix='/api/reports/sector/statements',tags=['sector-statements'],dependencies=[Depends(_read)])


@router.post('/preview')
def preview(payload:SectorStatementsIn,db:Session=Depends(get_db)):return build_sector_statements(db,payload)


@router.post('/export-excel')
def export(payload:SectorStatementsIn,db:Session=Depends(get_db)):
    return StreamingResponse(iter([statements_workbook(build_sector_statements(db,payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="sector-statements-review.xlsx"'})


@router.get('/template')
def template(year:int=Query(ge=2019,le=2100),db:Session=Depends(get_db)):
    base=build_sector_report(db,year);groups=catalog(base['sector'])
    def period(index):
        ledger,_,_,_=_ledger(db,year-index)
        unknown=[r['item'] for s in base['sheets'][:2] for r in s['rows'] if r['category'] in {'asset','liability','equity','income','expense'} and r['status']!='ledger' and r['item'] not in PORTFOLIO_ITEMS]
        if any(category=='profit' for category,name in ledger):unknown=[item for item in unknown if item!='未分配利润']
        return dict(basis='请替换为实际全年明细核验依据',complete=False,line_facts=[dict(item=k,value=None,status='not_applicable',complete=False,basis='示例：须核实实际不适用后确认') for k in [*unknown,*EXTRA_INCOME,*EXTRA_EXPENSE]],cash=None,equity=None,oci=None,eps=None,risks=[],insurance_groups=[],insurance_scope_complete=False)
    return dict(title=base['format']+'两期四表补充资料',synthetic=True,version=VERSION,notice='这是待填写模板，不是企业已核定金额；未完成项不会自动当成零。',example=dict(year=year,sector=base['sector'],current=period(0),comparative=period(1)),
        fields={'line_facts':'只补缺失项目；与已知账内值冲突时不覆盖，未发生须附依据确认不适用','cash':'逐项现金流、首尾、汇率和现金范围调节，complete确认范围完整后未列项目才按零','equity':'全部权益期初列、变动性质及金额和来源，与比较期及净利润/OCI勾稽','oci':'非重分类、可重分类、所得税和重分类变动','eps':'适用性、普通股股数与股利及稀释性','risks':'信用/流动性/市场/公允价值/减值五项结论及依据','credit_loss':'贷款三阶段风险敞口/准备及核销滚动；与净额及账内准备勾稽，不代替PD/LGD/前瞻模型','insurance_groups':'合同组和组合分别归集；GMM核验CSM/亏损滚动，PAA核验适用性/剩余责任，再保险亏损摊回关联底层组'},sources=[base['source_url'],FINANCIAL_STANDARD]+([INSURANCE_STANDARD] if base['sector']=='insurance' else []),catalog=groups,forms=evidence_forms())
