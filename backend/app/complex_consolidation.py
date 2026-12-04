"""复杂合并的证据工作流：多层经济归属、境外报表折算、购买法及处置测算。

所有入口只计算显式导入的资料，不读取其他租户，不写入单体账。
控制判断独立于经济权益；税务、估值和重述事实必须有来源，不能用系统猜测补齐。
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .consolidated_reports import TrialLine, Control, Elimination
from .report_disclosures import _read

VERSION='2026.12.4-complex-2'
SOURCES={
    'control':'https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46248.htm',
    'fx':'https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46229.htm',
    'acquisition':'https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46228.htm',
}
ZERO=Decimal(0)
Money=Decimal


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False,str_strip_whitespace=True)


class Evidence(Strict):
    source_ref:str=Field(min_length=1,max_length=500)
    complete:bool=False


class GroupEntity(Evidence):
    entity_id:str=Field(min_length=1,max_length=80)
    name:str=Field(min_length=1,max_length=200)
    year:int=Field(ge=2019,le=2100)
    currency:str=Field(min_length=1,max_length=20)
    policy_id:str=Field(min_length=1,max_length=100)
    standard:Literal['企业会计准则']='企业会计准则'
    control:Control|None=None
    balances:list[TrialLine]=Field(min_length=1,max_length=2000)
    profit_excludes_closing_and_internal_returns:bool=False
    oci_excludes_internal_returns:bool=False

    @model_validator(mode='after')
    def unique_accounts(self):
        if len({x.account_name for x in self.balances})!=len(self.balances):raise ValueError('每个主体须先按科目汇总，不能重复列同名科目')
        if any(not x.account_name.strip() or not x.source_ref.strip() for x in self.balances):raise ValueError('科目及试算来源不能只含空白')
        if self.control and not self.control.basis.strip():raise ValueError('控制判断依据不能只含空白')
        return self


class Ownership(Evidence):
    owner_id:str=Field(min_length=1,max_length=80)
    child_id:str=Field(min_length=1,max_length=80)
    share:Decimal=Field(gt=0,le=1,max_digits=10,decimal_places=8)
    investment_account:str=Field(min_length=1,max_length=100)
    investment_carrying:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    # 以调整后可辨认净资产为基础的历史投资调整/商誉须单独提供，并与估值底稿匹配。
    recognized_goodwill:Decimal=Field(default=ZERO,ge=0,max_digits=20,decimal_places=2)
    measurement_adjusted:bool=False


class RetainedChange(Evidence):
    local_change:Decimal=Field(max_digits=20,decimal_places=2)
    transaction_rate:Decimal=Field(gt=0,max_digits=16,decimal_places=8)


class FXLine(Strict):
    account_name:str=Field(min_length=1,max_length=100)
    category:Literal['asset','liability','equity','profit','cost']
    closing:Decimal=Field(max_digits=20,decimal_places=2)
    movement:Decimal=Field(default=ZERO,max_digits=20,decimal_places=2)
    basis:Literal['closing','historical','transaction','average','retained']
    rate:Decimal|None=Field(default=None,gt=0,max_digits=16,decimal_places=8)
    source_ref:str=Field(min_length=1,max_length=500)
    retained_opening_local:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    retained_opening_translated:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    retained_changes:list[RetainedChange]=Field(default_factory=list,max_length=500)


class FXTranslation(Evidence):
    entity_id:str=Field(min_length=1,max_length=80)
    source_currency:str=Field(min_length=1,max_length=20)
    target_currency:str=Field(min_length=1,max_length=20)
    closing_rate:Decimal=Field(gt=0,max_digits=16,decimal_places=8)
    average_rate_representative:bool=False
    cta_tax_effect:Decimal=Field(max_digits=20,decimal_places=2)
    tax_treatment_reviewed:bool=False
    tax_effect_already_in_trial:bool=False
    lines:list[FXLine]=Field(min_length=1,max_length=2000)


class Acquisition(Evidence):
    key:str=Field(min_length=1,max_length=80)
    kind:Literal['non_common','common']
    acquisition_on:date
    ownership_after:Decimal=Field(gt=0,le=1,max_digits=10,decimal_places=8)
    consideration:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    identifiable_assets_fair_value:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    liabilities_fair_value:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    deferred_tax_assets:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    deferred_tax_liabilities:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    tax_reviewed:bool=False
    bargain_reassessment_complete:bool=False
    previous_interest_fair_value:Decimal=Field(default=ZERO,ge=0,max_digits=20,decimal_places=2)
    previous_interest_carrying:Decimal=Field(default=ZERO,ge=0,max_digits=20,decimal_places=2)
    previous_reclassifiable_oci:Decimal=Field(default=ZERO,max_digits=20,decimal_places=2)
    previous_interest_measurement_reviewed:bool=False
    ultimate_controller_book_net_assets:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    common_control_not_temporary:bool=False
    available_capital_reserve:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    comparative_restatement_reviewed:bool=False


class Disposal(Evidence):
    key:str=Field(min_length=1,max_length=80)
    disposal_on:date
    kind:Literal['loss_of_control','retained_control']
    prior_interest:Decimal=Field(gt=0,le=1,max_digits=10,decimal_places=8)
    disposed_interest:Decimal=Field(gt=0,le=1,max_digits=10,decimal_places=8)
    proceeds:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    net_assets_excluding_goodwill:Decimal=Field(max_digits=20,decimal_places=2)
    goodwill:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    retained_interest_fair_value:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    retained_interest_carrying:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    reclassifiable_oci_to_profit:Decimal=Field(max_digits=20,decimal_places=2)
    control_conclusion_reviewed:bool=False
    valuation_reviewed:bool=False
    oci_treatment_reviewed:bool=False
    is_bundled_transaction:bool=False
    bundle_accounting_reviewed:bool=False
    original_common_control:bool|None=Field(default=None,title='已识别原取得为同控合并；未知保持空')
    original_common_origin_source_ref:str=Field(default='',max_length=500,title='原取得方式及同控资本公积来源')
    original_common_capital_to_profit:Decimal|None=Field(default=None,max_digits=20,decimal_places=2,title='原同控资本公积转损益（禁止，须明确0）')
    original_common_capital_to_retained:Decimal|None=Field(default=None,max_digits=20,decimal_places=2,title='原同控资本公积转留存（禁止，须明确0）')

    @model_validator(mode='after')
    def shares(self):
        if self.disposed_interest>self.prior_interest:raise ValueError('处置份额不能超过处置前份额')
        return self


class ComplexConsolidationIn(Strict):
    year:int=Field(ge=2019,le=2100)
    reporting_currency:str=Field(default='CNY',min_length=1,max_length=20)
    policy_id:str=Field(default='policy',min_length=1,max_length=100)
    parent_id:str|None=Field(default=None,min_length=1,max_length=80)
    scope_complete:bool=False
    reciprocal_ordinary_rights_confirmed:bool=Field(default=False,title='互持均为普通经济权益且无特殊优先/非比例回报')
    reciprocal_rights_source_ref:str=Field(default='',max_length=500,title='互持经济权利和资本层级核实来源')
    entities:list[GroupEntity]=Field(default_factory=list,max_length=100)
    ownership:list[Ownership]=Field(default_factory=list,max_length=300)
    translations:list[FXTranslation]=Field(default_factory=list,max_length=100)
    eliminations:list[Elimination]=Field(default_factory=list,max_length=500)
    acquisitions:list[Acquisition]=Field(default_factory=list,max_length=100)
    disposals:list[Disposal]=Field(default_factory=list,max_length=100)

    @model_validator(mode='after')
    def unique_keys(self):
        for rows,key in [(self.entities,'entity_id'),(self.translations,'entity_id'),(self.acquisitions,'key'),(self.disposals,'key'),(self.eliminations,'key')]:
            if len({getattr(x,key) for x in rows})!=len(rows):raise ValueError('同一类业务标识不能重复')
        if len({(x.owner_id,x.child_id) for x in self.ownership})!=len(self.ownership):raise ValueError('同一直接持股关系不得重复')
        if self.entities and self.parent_id not in {x.entity_id for x in self.entities}:raise ValueError('集团资料必须包含母公司')
        if any(x.entity_id not in {e.entity_id for e in self.entities} for x in self.translations):raise ValueError('折算资料须对应集团实际主体')
        if not self.entities and (self.ownership or self.eliminations or self.translations):raise ValueError('持股/抵销/折算资料须同时提供实际主体')
        if not self.entities and not self.acquisitions and not self.disposals:raise ValueError('至少提供一项集团或收购处置资料')
        return self


def _cent(value):return value.quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
def _s(value):return str(value)


def translate_fx(case:FXTranslation):
    pending=[];errors=[];out=[]
    if not case.complete:pending.append('境外经营报表及汇率来源尚未确认完整')
    if case.source_currency==case.target_currency:errors.append('源币种与目标币种相同，不应重复进行境外报表折算')
    if sum((x.closing for x in case.lines),ZERO):errors.append('原币试算借贷不平，不能用折算差额掩盖')
    if len({x.account_name for x in case.lines})!=len(case.lines):errors.append('折算资料同名科目重复，请先在原币按科目汇总并保留汇率明细')
    for line in case.lines:
        value=movement=None;rate=line.rate
        if line.category in {'asset','liability','cost'}:
            if line.basis!='closing':errors.append(line.account_name+'资产负债应采用期末即期汇率')
            rate=case.closing_rate
        elif line.category=='profit':
            if line.basis not in {'transaction','average'} or rate is None:errors.append(line.account_name+'损益须有交易日或合理近似汇率')
            if line.basis=='average' and not case.average_rate_representative:pending.append('平均汇率是否合理近似交易日汇率尚未核实')
        elif line.account_name in {'利润分配','未分配利润'}:
            if line.basis!='retained' or line.retained_opening_local is None or line.retained_opening_translated is None:
                errors.append('未分配利润须按已折算期初及当期变化滚动，不能一律用期末汇率')
            else:
                if line.retained_opening_local+sum((x.local_change for x in line.retained_changes),ZERO)!=line.closing:errors.append('未分配利润原币期初加变化不等于期末')
                if any(not x.complete for x in line.retained_changes):pending.append('未分配利润滚动变化来源尚未确认')
                value=_cent(line.retained_opening_translated+sum((x.local_change*x.transaction_rate for x in line.retained_changes),ZERO));movement=ZERO
        else:
            if line.basis!='historical' or rate is None:errors.append(line.account_name+'非留存收益权益应采用发生时汇率')
        if value is None and rate is not None:value=_cent(line.closing*rate);movement=_cent(line.movement*rate)
        if value is not None:out.append(dict(account_name=line.account_name,category=line.category,closing=_s(value),movement=_s(movement),source_ref=line.source_ref))
    if not case.tax_treatment_reviewed or (case.cta_tax_effect and not case.tax_effect_already_in_trial):pending.append('折算差额所得税影响未核定或尚未反映在输入试算，不能擅自作零税处理')
    cta=sum((Decimal(x['closing']) for x in out),ZERO) if not errors else None
    if cta is not None:
        existing=next((x for x in out if x['account_name']=='其他综合收益' and x['category']=='equity'),None)
        if existing:existing['closing']=_s(Decimal(existing['closing'])-cta)
        else:out.append(dict(account_name='其他综合收益',category='equity',closing=_s(-cta),movement='0',source_ref=case.source_ref+'；CAS19第12条折算差额'))
    return dict(entity_id=case.entity_id,rows=out,translation_difference=_s(cta) if cta is not None else None,
        tax_effect=_s(case.cta_tax_effect),checks={'translated_trial_difference':_s(sum((Decimal(x['closing']) for x in out),ZERO))},
        ready=not pending and not errors,pending=pending,errors=errors,source_url=SOURCES['fx'],
        formula='资产负债期末汇率、非留存权益历史汇率、损益交易或已核实近似汇率；差额列其他综合收益，不计当期经营利润')


def measure_acquisition(case:Acquisition):
    pending=[]
    if not case.complete:pending.append('合并范围、购买日及估值来源尚未核定')
    if not case.tax_reviewed:pending.append('可辨认资产负债的所得税影响须独立核定')
    result=dict(key=case.key,kind=case.kind,date=case.acquisition_on.isoformat(),pending=pending,source_ref=case.source_ref,source_url=SOURCES['acquisition'])
    if case.kind=='common':
        if not case.common_control_not_temporary:pending.append('须核实同一最终控制且控制并非暂时性，不能只看关联方名称')
        if case.ultimate_controller_book_net_assets is None or case.available_capital_reserve is None:
            pending.append('缺少最终控制方账面净资产及可冲减资本公积来源');result.update(ready=False);return result
        share=case.ultimate_controller_book_net_assets*case.ownership_after;difference=_cent(share-case.consideration)
        reduction=min(max(-difference,ZERO),case.available_capital_reserve)
        if not case.comparative_restatement_reviewed:pending.append('同控比较报表及期初范围追溯调整尚未核实')
        result.update(share_of_book_net_assets=_s(_cent(share)),goodwill='0',capital_reserve_change=_s(difference if difference>=0 else -reduction),
            retained_earnings_reduction=_s(max(-difference-reduction,ZERO)),formula='取得最终控制方账面净资产份额减对价；差额调整资本公积，不足冲减留存收益')
    else:
        fair_net=case.identifiable_assets_fair_value+case.deferred_tax_assets-case.liabilities_fair_value-case.deferred_tax_liabilities
        cost=case.consideration+case.previous_interest_fair_value;difference=_cent(cost-fair_net*case.ownership_after)
        if case.previous_interest_fair_value or case.previous_interest_carrying or case.previous_reclassifiable_oci:
            if not case.previous_interest_measurement_reviewed:pending.append('分步取得控制前持股公允价值重估及OCI重分类尚未核定')
        if difference<0 and not case.bargain_reassessment_complete:pending.append('廉价购买须重新复核可辨认项目、税效及合并成本后才能确认收益')
        result.update(fair_net_assets=_s(_cent(fair_net)),combination_cost=_s(_cent(cost)),goodwill=_s(max(difference,ZERO)),
            bargain_gain=_s(max(-difference,ZERO)) if case.bargain_reassessment_complete else None,
            previous_interest_remeasurement_gain=_s(case.previous_interest_fair_value-case.previous_interest_carrying+case.previous_reclassifiable_oci),
            minority_at_acquisition=_s(_cent(fair_net*(1-case.ownership_after))),formula='成本含已持股购买日公允价值；商誉＝成本－取得可辨认净资产公允价值份额（已计递延税）')
    result['ready']=not pending
    return result


def measure_disposal(case:Disposal):
    pending=[]
    if not case.complete or not case.control_conclusion_reviewed:pending.append('处置时点和是否丧失控制须有独立证据，不能只按出售比例判断')
    if not case.valuation_reviewed or not case.oci_treatment_reviewed:pending.append('须核实净资产、剩余权益估值、商誉及OCI按性质处理')
    if case.disposal_on.year>=2026 and case.original_common_control:
        if not case.original_common_origin_source_ref or case.original_common_capital_to_profit!=ZERO or case.original_common_capital_to_retained!=ZERO:pending.append('解释19号：原同控资本公积不得转损益或留存，须有取得档案和明确0的转出核对')
    if case.is_bundled_transaction and not case.bundle_accounting_reviewed:pending.append('一揽子分步处置须合并判断及先前累计OCI处理')
    if case.kind=='retained_control':
        if case.retained_interest_fair_value or case.reclassifiable_oci_to_profit:pending.append('未丧失控制的权益交易不得擅自重估剩余股权或转出OCI至损益')
        capital=_cent(case.proceeds-case.net_assets_excluding_goodwill*case.disposed_interest)
        result=dict(capital_reserve_change=_s(capital),disposal_gain='0',formula='未丧失控制：对价减处置净资产份额计权益，不确认投资收益')
    else:
        gain=_cent(case.proceeds+case.retained_interest_fair_value-case.prior_interest*case.net_assets_excluding_goodwill-case.goodwill+case.reclassifiable_oci_to_profit)
        result=dict(disposal_gain=_s(gain),retained_remeasurement=_s(case.retained_interest_fair_value-case.retained_interest_carrying),
            formula='丧失控制：对价＋剩余权益公允价值－原持股份额净资产－商誉＋应重分类OCI；剩余权益重估已包含，不重复计收益')
    return dict(key=case.key,date=case.disposal_on.isoformat(),kind=case.kind,**result,pending=pending,ready=not pending,source_ref=case.source_ref,source_url=SOURCES['control'])


def _multi_layer(payload,fx):
    errors=[];pending=[];entities={e.entity_id:e for e in payload.entities};parent=payload.parent_id
    rows_by_id={e.entity_id:[x.model_dump(mode='json') for x in e.balances] for e in payload.entities}
    translations={x.entity_id:x for x in payload.translations}
    if not payload.scope_complete:pending.append('须核实完整控制范围，包括低持股控制、结构化主体和投资性主体例外')
    for entity in payload.entities:
        if entity.year!=payload.year or entity.policy_id!=payload.policy_id:errors.append(entity.name+'年度或会计政策不一致，须先调整')
        if not entity.complete:pending.append(entity.name+'单体与期初调整来源未核定完整')
        if entity.entity_id!=parent and (not entity.control or not all([entity.control.power,entity.control.variable_returns,entity.control.ability_to_affect_returns])):
            errors.append(entity.name+'缺控制三要素证据，经济比例不能代替控制')
        if not entity.profit_excludes_closing_and_internal_returns:pending.append(entity.name+'损益须剔除结转和已重复的内部投资回报')
        if entity.currency!=payload.reporting_currency:
            case=translations.get(entity.entity_id);result=fx.get(entity.entity_id)
            if not case or case.source_currency!=entity.currency or case.target_currency!=payload.reporting_currency or not result or not result['ready']:
                errors.append(entity.name+'缺少已完成、币种匹配的境外报表折算');continue
            old={(x.account_name,x.category):(x.closing,x.movement) for x in entity.balances}
            source={(x.account_name,x.category):(x.closing,x.movement) for x in case.lines}
            if old!=source:errors.append(entity.name+'折算明细与输入原币试算不一致');continue
            rows_by_id[entity.entity_id]=result['rows']
        elif entity.entity_id in translations:errors.append(entity.name+'已为报告币种，不应再折算')
        if sum((Decimal(x['closing']) for x in rows_by_id[entity.entity_id]),ZERO):errors.append(entity.name+'单体试算不平衡')
        if any(x['category']=='equity' and x['account_name']=='其他综合收益' and Decimal(x['closing']) for x in rows_by_id[entity.entity_id]) and not entity.oci_excludes_internal_returns:
            pending.append(entity.name+'其他综合收益须核对并剔除内部投资重复，不能全部塞入未分配利润')
    children=defaultdict(list);owners=defaultdict(list);remaining=defaultdict(Decimal)
    for link in payload.ownership:
        if link.owner_id not in entities or link.child_id not in entities or link.child_id==parent or link.owner_id==link.child_id:
            errors.append('直接持股存在未知主体、母公司被反向持有或自持');continue
        children[link.owner_id].append(link);owners[link.child_id].append(link)
        if not link.complete or not link.measurement_adjusted:pending.append(link.owner_id+'→'+link.child_id+'投资成本、取得控制和计量调整来源待核定')
        account=next((x for x in rows_by_id[link.owner_id] if x['account_name']==link.investment_account and x['category']=='asset'),None)
        remaining[(link.owner_id,link.investment_account)]+=link.investment_carrying
        if not account or remaining[(link.owner_id,link.investment_account)]>Decimal(account['closing']):errors.append('内部投资抵销累计超出来源账面余额')
    for child,links in owners.items():
        if sum((x.share for x in links),ZERO)>1:errors.append(child+'集团内直接份额累计超过100%')
    order=[];temporary=set();visited=set();cyclic=False
    def visit(ident):
        nonlocal cyclic
        if ident in temporary:cyclic=True;return
        if ident in visited:return
        temporary.add(ident)
        for link in children[ident]:visit(link.child_id)
        temporary.remove(ident);visited.add(ident);order.append(ident)
    visit(parent)
    if visited!=set(entities):errors.append('存在不在母公司控制路径内的主体，不得直接并入')
    if errors:return dict(ready=False,errors=sorted(set(errors)),pending=pending,rows=[],effective_ownership=[],checks={})
    effective={ident:ZERO for ident in entities};effective[parent]=Decimal(1)
    if cyclic:
        if not payload.reciprocal_ordinary_rights_confirmed or not payload.reciprocal_rights_source_ref.strip():pending.append('互持结构需核实普通经济权利及资本层级来源，有优先权不套简单矩阵')
        from .group_linear import solve
        try:effective=solve(entities,[(l.owner_id,l.child_id,l.share) for l in payload.ownership],{parent:Decimal(1)},True)
        except ValueError as error:return dict(ready=False,errors=[str(error)],pending=pending,rows=[],effective_ownership=[],checks={})
    else:
        for ident in reversed(order):
            for link in children[ident]:effective[link.child_id]+=effective[ident]*link.share
    if any(v>1 or v<0 for v in effective.values()):errors.append('有效经济权益越界，请核实重复路径和交叉持股')
    combined=defaultdict(lambda:[ZERO,ZERO]);source_refs=defaultdict(list);profits={};net_assets={}
    for ident,rows in rows_by_id.items():
        net_assets[ident]=sum((Decimal(x['closing']) for x in rows if x['category'] in {'asset','cost','liability'}),ZERO)
        profits[ident]=-sum((Decimal(x['movement']) for x in rows if x['category']=='profit'),ZERO)
        for line in rows:
            key=(line['category'],line['account_name']);combined[key][0]+=Decimal(line['closing']);combined[key][1]+=Decimal(line['movement']);source_refs[key].append(dict(entity_id=ident,source_ref=line['source_ref']))
    applied=[];balance_remaining={(ident,x['account_name']):Decimal(x['closing']) for ident,rows in rows_by_id.items() for x in rows}
    for elimination in payload.eliminations:
        bad=[];delta_by_key=defaultdict(Decimal)
        if not elimination.basis.strip() or any(not ref.strip() for ref in elimination.evidence_refs):bad.append('抵销依据及证据编号不能只含空白')
        if elimination.kind not in {'internal_balance','internal_sales'}:bad.append('复杂投资权益由控制树桥接计算，其他抵销种类须专门核验')
        if sum((x.debit-x.credit for x in elimination.lines),ZERO):bad.append('借贷不平')
        if len({x.entity_id for x in elimination.lines})<2:bad.append('须关联至少两个内部主体')
        for line in elimination.lines:
            account=next((x for x in rows_by_id.get(line.entity_id,[]) if x['account_name']==line.account_name and x['category']==line.category),None)
            if not account:bad.append('抵销科目或主体无来源')
            delta_by_key[(line.entity_id,line.account_name)]+=line.debit-line.credit
        if elimination.kind=='internal_balance':
            if any(x.category not in {'asset','liability'} for x in elimination.lines):bad.append('内部往来抵销仅接受资产负债来源科目')
            for key,delta in delta_by_key.items():
                balance=balance_remaining.get(key,ZERO)
                if balance*delta>=0 or abs(delta)>abs(balance):bad.append('内部往来抵销累计超额或方向错误')
        if elimination.kind=='internal_sales':
            for line in elimination.lines:
                if line.category=='asset':
                    key=(line.entity_id,line.account_name);delta=delta_by_key[key];balance=balance_remaining.get(key,ZERO)
                    if delta<0 and abs(delta)>max(balance,ZERO):bad.append('内部未实现利润抵销累计超出库存等资产来源余额')
        if bad:errors.append('抵销'+elimination.key+'未应用：'+'；'.join(sorted(set(bad))));continue
        if elimination.kind=='internal_sales' and not elimination.tax_reviewed:pending.append('内部销售'+elimination.key+'未实现利润及递延税归属须核验')
        for line in elimination.lines:
            delta=line.debit-line.credit;key=(line.category,line.account_name);combined[key][0]+=delta
            balance_remaining[(line.entity_id,line.account_name)]+=delta
            if line.category=='profit':
                combined[key][1]+=delta;profits[line.entity_id]-=delta
                if elimination.kind=='internal_sales':net_assets[line.entity_id]-=delta
            source_refs[key].append(dict(entity_id=line.entity_id,source_ref='抵销'+elimination.key+'；'+elimination.basis))
        applied.append(elimination.key)
    for link in payload.ownership:
        combined[('asset',link.investment_account)][0]-=link.investment_carrying
        if link.recognized_goodwill:combined[('asset','商誉')][0]+=link.recognized_goodwill
    expanded={}
    if cyclic:
        from .group_linear import solve
        base={ident:net_assets[ident]+sum((-link.investment_carrying+link.recognized_goodwill for link in children[ident]),ZERO) for ident in entities}
        try:expanded=solve(entities,[(l.owner_id,l.child_id,l.share) for l in payload.ownership],base)
        except ValueError as error:return dict(ready=False,errors=[str(error)],pending=pending,rows=[],effective_ownership=[],checks={})
    else:
        for ident in order:
            expanded[ident]=net_assets[ident]+sum((link.share*expanded[link.child_id]-link.investment_carrying+link.recognized_goodwill for link in children[ident]),ZERO)
    group_net=sum((v[0] for k,v in combined.items() if k[0] in {'asset','liability','cost'}),ZERO)
    parent_equity=_cent(expanded[parent]);nci=_cent(group_net-parent_equity)
    minority_profit=_cent(sum((profits[i]*(1-effective[i]) for i in entities if i!=parent),ZERO))
    parent_book_equity=-sum((Decimal(x['closing']) for x in rows_by_id[parent] if x['category']=='equity'),ZERO)
    oci_by_entity={ident:-sum((Decimal(x['closing']) for x in rows if x['category']=='equity' and x['account_name']=='其他综合收益'),ZERO) for ident,rows in rows_by_id.items()}
    parent_oci=_cent(sum((oci_by_entity[i]*effective[i] for i in entities),ZERO))
    # 闭合工作底稿：保留母公司原权益科目，子公司权益及未结损益转入归属桥接，不重复累计。
    for key in list(combined):
        if key[0]=='equity':combined[key][0]=sum((Decimal(x['closing']) for x in rows_by_id[parent] if x['category']=='equity' and x['account_name']==key[1]),ZERO)
        if key[0]=='profit':combined[key][0]=ZERO
    combined[('equity','其他综合收益')][0]=-parent_oci
    combined[('equity','利润分配')][0]-=parent_equity-parent_book_equity-(parent_oci-oci_by_entity[parent])
    combined[('equity','少数股东权益')][0]-=nci
    rows=[dict(category=k[0],account_name=k[1],closing=_s(_cent(v[0])),movement=_s(_cent(v[1])),sources=source_refs[k]) for k,v in sorted(combined.items())]
    difference=sum((Decimal(x['closing']) for x in rows),ZERO)
    if difference:errors.append('多层合并桥接试算不平，不能用其他项目补差')
    return dict(ready=not pending and not errors,parent=entities[parent].name,rows=rows,
        effective_ownership=[dict(entity_id=i,economic_interest=_s(effective[i]),outside_interest=_s(1-effective[i]),source='按已核实直接持股矩阵求经济归属（含子公司相互持股），不代替控制判断') for i in order],
        group_net_assets=_s(_cent(group_net)),parent_equity=_s(parent_equity),minority_equity=_s(nci),minority_profit=_s(minority_profit),
        parent_oci_balance=_s(parent_oci),minority_oci_balance=_s(_cent(sum(oci_by_entity.values(),ZERO)-parent_oci)),
        parent_profit=_s(_cent(sum(profits.values(),ZERO)-minority_profit)),applied_eliminations=applied,
        checks={'trial_difference':_s(difference),'equity_attribution_difference':_s(_cent(group_net)-parent_equity-nci)},pending=sorted(set(pending)),errors=sorted(set(errors)),
        economic_attribution_method='直接份额矩阵联立求解' if cyclic else '无环持股路径',
        formula='子公司互持使用(I-S)联立求净资产及经济归属，内部投资抵销一次，总净资产减归母为少数权益' if cyclic else '母体归属净资产按控制树自底向上以直接份额替换内部投资账面；总净资产减母体归属为少数权益，防止直接加权导致多层投资重复')


def _build_complex(payload:ComplexConsolidationIn):
    fx={x.entity_id:translate_fx(x) for x in payload.translations};acquisitions=[measure_acquisition(x) for x in payload.acquisitions];disposals=[measure_disposal(x) for x in payload.disposals]
    group=_multi_layer(payload,fx) if payload.entities else None
    results=[*fx.values(),*acquisitions,*disposals]+([group] if group else [])
    pending=[p for x in results for p in x.get('pending',[])];errors=[e for x in results for e in x.get('errors',[])]
    for case in [*payload.acquisitions,*payload.disposals]:
        occurred=case.acquisition_on if isinstance(case,Acquisition) else case.disposal_on
        if occurred.year!=payload.year:errors.append('收购或处置日期不在当前年度，不能混入当期工作流')
    return dict(version=VERSION,year=payload.year,currency=payload.reporting_currency,multi_layer=group,fx=list(fx.values()),acquisitions=acquisitions,disposals=disposals,
        pending=sorted(set(pending)),errors=sorted(set(errors)),worksheet_ready=bool(results) and all(x['ready'] for x in results) and not errors,
        checks={**({'group_'+k:v for k,v in group['checks'].items()} if group else {}),
                **{'fx_'+x['entity_id']+'_trial_difference':x['checks']['translated_trial_difference'] for x in fx.values()}},
        filing_ready=False,sources=SOURCES,
        workflow=[dict(key='scope',label='先核实控制与完整范围',basis='CAS33第7—20条，持股比例只计算经济归属'),
                  dict(key='measurement',label='统一期间政策、PPA及境外报表折算',basis='CAS19第12条、CAS20第6/13条，税效估值须独立来源'),
                  dict(key='elimination',label='按主体及来源抵销并测算多层归属',basis='CAS33第26—39条，投资及内部利润不可重复'),
                  dict(key='change',label='按取得/保留/丧失控制分别处理范围变化',basis='CAS33第48—51条，保留控制不确认处置损益')],
        limitations=['本工作流不跨账套读取或修改原账，不自动批准估值、税务或控制判断',
                    '多层模块支持直接持股无环及子公司相互持股的普通权益矩阵；反向持有母公司股份、投资性主体及复杂优先权须另核',
                    '境外报表折算与单笔外币交易汇兑不同，现金流折算须另按逐笔现金来源核验',
                    '收购/处置测算是事项底稿，不自动把收购后的全年损益合入；须提供取得控制期间已调整的单体资料',
                    '多层归属桥接不等于完整合并四表与法定附注已签收；权益分项、比较期、现金和OCI仍须既有四表逐项证据'])


def build_complex(payload:ComplexConsolidationIn):
    # 输入金额和汇率各自有限，乘积/大组求和仍需要足够精度；不能依赖线程默认28位。
    with localcontext() as context:
        context.prec=64
        return _build_complex(payload)


def workspace_validate(raw_dict):return ComplexConsolidationIn.model_validate(raw_dict).model_dump(mode='json')
def workspace_preview(db,raw_dict):return build_complex(ComplexConsolidationIn.model_validate(raw_dict))


def complex_workbook(data):
    book=Workbook();cover=book.active;cover.title='范围与例外'
    cover.append(['年度',data['year']]);cover.append(['数值核验条件具备',str(data['worksheet_ready'])]);cover.append(['版本',data['version']])
    for kind in ('pending','errors','limitations'):
        for value in data[kind]:cover.append([kind,value])
    if data['multi_layer']:
        ws=book.create_sheet('多层归属及试算');ws.append(['项目','期末借正贷负','本期发生','来源'])
        for row in data['multi_layer']['rows']:ws.append([row['account_name'],row['closing'],row['movement'],str(row['sources'])])
        for row in data['multi_layer'].get('effective_ownership',[]):ws.append([row['entity_id'],'经济权益'+row['economic_interest'],'外部权益'+row['outside_interest'],row['source']])
    for key,title in [('fx','外币折算'),('acquisitions','收购计量'),('disposals','处置及范围变化')]:
        ws=book.create_sheet(title);ws.append(['事项','字段','值'])
        for row in data[key]:
            for field,value in row.items():ws.append([row.get('key',row.get('entity_id')),field,str(value)])
    for ws in book:
        ws.freeze_panes='A2'
        for cells in ws:
            for cell in cells:
                if isinstance(cell.value,str):cell.data_type='s'
    result=BytesIO();book.save(result);return result.getvalue()


router=APIRouter(prefix='/api/reports/consolidation/complex',tags=['complex-consolidation'],dependencies=[Depends(_read)])


@router.post('/preview')
def preview(payload:ComplexConsolidationIn):return build_complex(payload)


@router.post('/export-excel')
def export(payload:ComplexConsolidationIn):
    return StreamingResponse(iter([complex_workbook(build_complex(payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="complex-consolidation-review.xlsx"'})


@router.get('/template')
def template():
    def line(name,category,value,movement='0'):return dict(account_name=name,category=category,closing=value,movement=movement,source_ref='仅合成：试算来源')
    control=dict(power=True,variable_returns=True,ability_to_affect_returns=True,basis='仅合成：董事任免及控制协议')
    def entity(ident,rows):return dict(entity_id=ident,name='合成主体'+ident,year=2026,currency='CNY',policy_id='policy',source_ref='仅合成单体',complete=True,control=control,profit_excludes_closing_and_internal_returns=True,balances=rows)
    example=dict(year=2026,parent_id='P',scope_complete=True,entities=[entity('P',[line('银行存款','asset','1200'),line('长期股权投资','asset','800'),line('实收资本','equity','-2000')]),
        entity('A',[line('银行存款','asset','625'),line('长期股权投资','asset','375'),line('实收资本','equity','-1000')]),
        entity('B',[line('银行存款','asset','500'),line('实收资本','equity','-500')])],ownership=[
        dict(owner_id='P',child_id='A',share='.8',investment_account='长期股权投资',investment_carrying='800',measurement_adjusted=True,complete=True,source_ref='仅合成P-A投资协议'),
        dict(owner_id='A',child_id='B',share='.75',investment_account='长期股权投资',investment_carrying='375',measurement_adjusted=True,complete=True,source_ref='仅合成A-B投资协议')])
    fx_lines=[dict(account_name='银行存款',category='asset',closing='100',movement='0',basis='closing',source_ref='仅合成外币银行'),
        dict(account_name='实收资本',category='equity',closing='-80',basis='historical',rate='7',source_ref='仅合成资本历史汇率'),
        dict(account_name='主营业务收入',category='profit',closing='-20',movement='-20',basis='average',rate='7.1',source_ref='仅合成合理近似收入汇率')]
    foreign=entity('F',[{k:v for k,v in row.items() if k in {'account_name','category','closing','movement','source_ref'}} for row in fx_lines]);foreign.update(currency='USD',oci_excludes_internal_returns=True)
    fx_example=dict(year=2026,parent_id='P',scope_complete=True,entities=[entity('P',[line('长期股权投资','asset','560'),line('实收资本','equity','-560')]),foreign],
        ownership=[dict(owner_id='P',child_id='F',share='1',investment_account='长期股权投资',investment_carrying='560',measurement_adjusted=True,complete=True,source_ref='仅合成全资投资')],
        translations=[dict(entity_id='F',source_currency='USD',target_currency='CNY',closing_rate='7.2',average_rate_representative=True,cta_tax_effect='0',tax_treatment_reviewed=True,tax_effect_already_in_trial=True,source_ref='仅合成汇率来源',complete=True,lines=fx_lines)])
    purchase=dict(key='DEMO-ACQ',kind='non_common',acquisition_on='2026-07-01',ownership_after='.8',consideration='900',
        identifiable_assets_fair_value='1600',liabilities_fair_value='400',deferred_tax_assets='0',deferred_tax_liabilities='100',tax_reviewed=True,source_ref='仅合成购买价分摊',complete=True)
    sale=dict(key='DEMO-DISPOSE',kind='loss_of_control',disposal_on='2026-09-01',prior_interest='.8',disposed_interest='.7',proceeds='900',net_assets_excluding_goodwill='1000',goodwill='50',
        retained_interest_fair_value='120',retained_interest_carrying='100',reclassifiable_oci_to_profit='10',control_conclusion_reviewed=True,valuation_reviewed=True,oci_treatment_reviewed=True,source_ref='仅合成失控处置',complete=True)
    examples=dict(multi_layer=example,foreign_operation=fx_example,non_common_acquisition=dict(year=2026,acquisitions=[purchase]),
        common_acquisition=dict(year=2026,acquisitions=[dict(purchase,kind='common',ultimate_controller_book_net_assets='1000',available_capital_reserve='50',common_control_not_temporary=True,comparative_restatement_reviewed=True)]),
        loss_of_control=dict(year=2026,disposals=[sale]),retained_control=dict(year=2026,disposals=[dict(sale,kind='retained_control',disposed_interest='.1',proceeds='120',retained_interest_fair_value='0',reclassifiable_oci_to_profit='0')]))
    return dict(title='复杂合并工作流输入说明',synthetic=True,notice='以下只用于学习和隔离验证，不是企业实际数据。除原币折算明细外，估值/对价/净资产均应先统一为reporting_currency；汇率、控制、税效和比较期必须来自真实证据。',example=example,examples=examples,version=VERSION,sources=SOURCES,
        fields={'entities':'取得控制期间、同政策的单体试算及来源，不以全年总账替代收购后期间',
                'ownership':'显式直接投资链；经济路径相乘只算利益归属，控制三要素须另核实',
                'recognized_goodwill':'已核验且未在单体资产重复列示的合并商誉，必须有独立购买价分摊来源',
                'translations':'境外报表逐行汇率、历史权益、留存滚动与税效，不能单一汇率折全部项目',
                'acquisitions':'非同控成本及税后可辨认净资产、分步前持股重估；同控最终控制方账面及资本公积',
                'disposals':'明确是否丧失控制、剩余公允价值、商誉和按性质应转损益OCI',
                'measurement_adjusted':'须已核实历史PPA、期间及计量调整；本底稿不把收购测算自动塞回未调整的全年单体账',
                'worksheet_ready':'本次已提供事项的数值核验条件具备，不等于四表、法定附注或专业签署完成'})
