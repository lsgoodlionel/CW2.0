"""将真实多层/折算后的复杂试算接入两期非金融四表；没有伪造一层主体。"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator

from .complex_consolidation import ComplexConsolidationIn, Strict, Evidence, build_complex, template as complex_template
from .consolidated_statements import (CashPeriod,EntityCash,EquityPeriod,ProfitFacts,EQ_COLUMNS,CASH_ITEMS,FLOW,
    map_statement_rows,_profit_facts,_equity,_number,statements_workbook as _base_statements_workbook,SOURCE,PDF_SOURCE)
from .consolidated_reports import TrialLine
from .report_disclosures import _read
from .consolidation_bundles import BundledDisposal,validate_bundles
from .consolidation_periods import OwnershipPeriod,OwnershipTransaction,CommonRestatement,validate_common,apply_periods,apply_reclassification

VERSION='2026.12.4-complex-statements-3'
ZERO=Decimal(0)


class PeriodBridge(Evidence):
    event_key:str=Field(min_length=1,max_length=80)
    kind:Literal['acquisition','disposal']
    entity_id:str=Field(min_length=1,max_length=80)
    owner_id:str=Field(min_length=1,max_length=80)
    period_from:date
    period_to:date
    adjusted_trial_source_ref:str=Field(min_length=1,max_length=500)
    opening_net_assets:Decimal=Field(max_digits=20,decimal_places=2)
    change_to_event:Decimal=Field(max_digits=20,decimal_places=2)
    event_net_assets:Decimal=Field(max_digits=20,decimal_places=2)
    change_after_event:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    ending_net_assets:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    asset_change_after_event:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    liability_change_after_event:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    deferred_tax_asset_change:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    deferred_tax_liability_change:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    cash_at_change:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    goodwill_impairment:Decimal=Field(default=ZERO,ge=0,max_digits=20,decimal_places=2)
    adjustments_source_ref:str=Field(min_length=1,max_length=500)
    # 处置损益在真实调整后试算中核对，不能将测算收益再次加进利润表。
    gain_account:str=Field(default='投资收益',min_length=1,max_length=100)
    other_gain_in_same_account:Decimal=Field(default=ZERO,max_digits=20,decimal_places=2)
    comparative_restatement_source_ref:str=Field(default='',max_length=500)

    @model_validator(mode='after')
    def period(self):
        if self.period_from>self.period_to:raise ValueError('控制期间起日不能晚于止日')
        return self


class DepartedResults(Evidence):
    entity_id:str=Field(min_length=1,max_length=80)
    period_from:date
    period_to:date
    net_profit:Decimal=Field(max_digits=20,decimal_places=2)
    internal_returns_eliminated:bool=False
    lines:list[TrialLine]=Field(default_factory=list,max_length=2000)


class ComplexCashPeriod(CashPeriod):
    entities:list[EntityCash]=Field(min_length=1,max_length=100)
    currency:str=Field(min_length=1,max_length=20)


class ComplexStatementsIn(Strict):
    current:ComplexConsolidationIn
    comparative:ComplexConsolidationIn|None=None
    bridges:list[PeriodBridge]=Field(default_factory=list,max_length=200)
    departed_results:list[DepartedResults]=Field(default_factory=list,max_length=100)
    cash_current:ComplexCashPeriod|None=None
    cash_comparative:ComplexCashPeriod|None=None
    equity_current:EquityPeriod|None=None
    equity_comparative:EquityPeriod|None=None
    profit_current:ProfitFacts|None=None
    profit_comparative:ProfitFacts|None=None
    ownership_periods:list[OwnershipPeriod]=Field(default_factory=list,max_length=500,title='持股期间与实际损益分段')
    ownership_transactions:list[OwnershipTransaction]=Field(default_factory=list,max_length=200,title='保留控制的权益交易')
    common_restatements:list[CommonRestatement]=Field(default_factory=list,max_length=50,title='同控合并追溯重述证据')
    bundled_disposals:list[BundledDisposal]=Field(default_factory=list,max_length=50,title='一揽子分步处置及累计OCI证据')
    nonfinancial_group:bool=False
    listing_status:Literal['unspecified','cross_listed','domestic_listed','nonlisted','early_adopter']='unspecified'

    @model_validator(mode='after')
    def valid(self):
        if len({r.disposal_key for r in self.bundled_disposals})!=len(self.bundled_disposals):raise ValueError('同一最终处置不得重复提交一揽子证据')
        if len({r.key for r in self.ownership_transactions})!=len(self.ownership_transactions):raise ValueError('持股交易标识重复')
        if len({r.equity_movement_source_ref for r in self.ownership_transactions})!=len(self.ownership_transactions):raise ValueError('各笔权益交易须关联独立变动行，不能重复使用同一来源')
        if len({r.entity_id for r in self.common_restatements})!=len(self.common_restatements):raise ValueError('同一主体同年重复同控合并须先核定一揽子或分步处理，不能重复追溯')
        if len({r.event_key for r in self.common_restatements})!=len(self.common_restatements):raise ValueError('同控重述事项重复')
        if not self.current.entities:raise ValueError('四表必须提供真实集团试算，收购/处置测算请使用事项工作流')
        if self.comparative and not self.comparative.entities:raise ValueError('比较期必须提供真实集团试算')
        if len({(b.kind,b.event_key) for b in self.bridges})!=len(self.bridges):raise ValueError('事项期间桥接重复')
        if len({r.entity_id for r in self.departed_results})!=len(self.departed_results):raise ValueError('处置前损益来源重复')
        for period in (self.cash_current,self.cash_comparative,self.equity_current,self.equity_comparative,self.profit_current,self.profit_comparative):
            if period and not period.source_ref.strip():raise ValueError('期间核验来源不能只含空白')
        for cash in (self.cash_current,self.cash_comparative):
            if cash and any(not row.source_ref.strip() for row in [*cash.entities,*cash.eliminations,*[line for entity in cash.entities for line in entity.lines]]):
                raise ValueError('现金逐笔与范围来源不能只含空白')
        return self


def _period(payload,pending,label):
    full=build_complex(payload);group=full['multi_layer']
    pending.extend(label+'：'+x for x in full['pending']+full['errors'])
    balance,profit,sources=map_statement_rows(group['rows'],pending,label)
    nci=Decimal(group.get('minority_profit','0'));profit['少数股东损益']=nci;profit['归属于母公司股东的净利润']=profit['净利润']-nci
    declared=Decimal(group.get('parent_profit','0'))+nci
    difference=profit['净利润']-declared
    if difference:pending.append(label+'：利润表与多层归属来源不符'+str(difference))
    bs_difference=balance['资产总计']-balance['负债和所有者权益总计']
    if bs_difference:pending.append(label+'：资产负债不平'+str(bs_difference))
    return dict(complex=full,consolidation=dict(year=payload.year,parent=group.get('parent','待核对集团'),currency=payload.reporting_currency),
        balance=balance,profit=profit,sources=sources,checks={'资产负债差额':bs_difference,'损益归属核对差额':difference},rows=group['rows'])


def _entity_rows(payload,result,ident):
    translated=next((x['rows'] for x in result['complex']['fx'] if x['entity_id']==ident),None)
    if translated is not None:return translated
    entity=next((x for x in payload.entities if x.entity_id==ident),None)
    return [x.model_dump(mode='json') for x in entity.balances] if entity else []


def _net(rows):return sum((Decimal(x['closing']) for x in rows if x['category'] in {'asset','liability','cost'}),ZERO)


def _bridge(payload,current,previous,pending,common_valid=None,bundle_valid=None):
    """证明已计入的期间/计量，不将独立收购测算伪装为调整后总账。"""
    now={e.entity_id:e for e in payload.current.entities};old={e.entity_id:e for e in payload.comparative.entities} if payload.comparative else {}
    acq={x.key:x for x in payload.current.acquisitions};disposed={x.key:x for x in payload.current.disposals}
    bridges={(b.kind,b.event_key):b for b in payload.bridges};departed={x.entity_id:x for x in payload.departed_results}
    justified_add=set();justified_drop=set();cash_changes=[]
    for key,case in acq.items():
        if case.kind=='common':
            if not (common_valid or {}).get(key):pending.append('同控收购'+key+'缺已通过的三时点追溯及入账核验')
            else:
                added={next(r.entity_id for r in payload.common_restatements if r.event_key==key)}
                changed=True
                while changed:
                    expanded=added|{r.child_id for r in payload.current.ownership if r.owner_id in added};changed=expanded!=added;added=expanded
                justified_add.update(added)
            continue
        bridge=bridges.get(('acquisition',key));measurement=next(x for x in current['complex']['acquisitions'] if x['key']==key)
        if not bridge:
            pending.append('收购'+key+'只有测算，缺取得控制期间和PPA已调整试算桥接');continue
        if not bridge.complete or bridge.entity_id not in now or bridge.owner_id not in now:
            pending.append('收购'+key+'期间桥接不完整或主体不在当前范围');continue
        child=now[bridge.entity_id]
        if bridge.period_from!=case.acquisition_on or bridge.period_to!=date(payload.current.year,12,31) or child.source_ref!=bridge.adjusted_trial_source_ref:
            pending.append('收购'+key+'损益须仅纳入取得控制日至期末的实际调整后来源')
        if bridge.opening_net_assets+bridge.change_to_event!=bridge.event_net_assets:pending.append('收购'+key+'购买日前净资产衔接不符')
        if bridge.change_after_event is None or bridge.ending_net_assets is None or bridge.event_net_assets+bridge.change_after_event!=bridge.ending_net_assets or bridge.ending_net_assets!=_net(_entity_rows(payload.current,current,bridge.entity_id)):
            pending.append('收购'+key+'购买日到期末净资产变动与已调整试算不符')
        link=next((x for x in payload.current.ownership if x.owner_id==bridge.owner_id and x.child_id==bridge.entity_id),None)
        if not link or link.share!=case.ownership_after:pending.append('收购'+key+'取得份额与实际投资关系不符')
        elif case.kind=='non_common':
            if bridge.event_net_assets!=Decimal(measurement.get('fair_net_assets','0')) or link.investment_carrying!=Decimal(measurement.get('combination_cost','0')):
                pending.append('收购'+key+'PPA税后净资产或实际成本未衔接已调整来源')
            if link.recognized_goodwill!=Decimal(measurement.get('goodwill','0'))-bridge.goodwill_impairment:pending.append('收购'+key+'实际商誉与测算减已核实减值不一致')
            changes=[bridge.asset_change_after_event,bridge.liability_change_after_event,bridge.deferred_tax_asset_change,bridge.deferred_tax_liability_change]
            if any(x is None for x in changes):pending.append('收购'+key+'缺资产、负债及递延税分项到期末的桥接，不能只比较净资产净额')
            else:
                rows=_entity_rows(payload.current,current,bridge.entity_id)
                actual=[sum((Decimal(x['closing']) for x in rows if x['category']=='asset' and x['account_name']!='递延所得税资产'),ZERO),
                        -sum((Decimal(x['closing']) for x in rows if x['category']=='liability' and x['account_name']!='递延所得税负债'),ZERO),
                        sum((Decimal(x['closing']) for x in rows if x['category']=='asset' and x['account_name']=='递延所得税资产'),ZERO),
                        -sum((Decimal(x['closing']) for x in rows if x['category']=='liability' and x['account_name']=='递延所得税负债'),ZERO)]
                expected=[case.identifiable_assets_fair_value+changes[0],case.liabilities_fair_value+changes[1],case.deferred_tax_assets+changes[2],case.deferred_tax_liabilities+changes[3]]
                if actual!=expected or bridge.change_after_event!=changes[0]-changes[1]+changes[2]-changes[3]:pending.append('收购'+key+'PPA资产负债/递延税分项与实际调整后试算不符')
            if any(x.owner_id==bridge.entity_id for x in payload.current.ownership):pending.append('收购'+key+'含下层收购组，PPA须逐层穿透后另核验，不能用单体净资产替代')
            if measurement.get('bargain_gain') and Decimal(measurement['bargain_gain']):pending.append('廉价购买收益尚须逐项衔接合并损益调整，不自动塞入全年损益')
        else:
            if not bridge.comparative_restatement_source_ref or bridge.entity_id not in old:pending.append('同控收购'+key+'缺比较报表范围重述来源')
            if bridge.event_net_assets!=case.ultimate_controller_book_net_assets:pending.append('同控收购'+key+'最终控制方账面价值来源不符')
            pending.append('同控资本公积及留存收益调整须衔接逐笔合并分录，当前四表不自动代作权益调整')
        justified_add.add(bridge.entity_id);cash_changes.append((bridge,'acquisition'))
    for key,case in disposed.items():
        bridge=bridges.get(('disposal',key));measurement=next(x for x in current['complex']['disposals'] if x['key']==key)
        if case.kind=='retained_control':
            matched=[t for t in payload.ownership_transactions if t.key==key and t.changed_on==case.disposal_on and t.share_before==case.prior_interest and t.share_after==case.prior_interest-case.disposed_interest and t.consideration==case.proceeds and t.net_assets_at_change==case.net_assets_excluding_goodwill]
            if len(matched)!=1:pending.append('保留控制处置'+key+'须按变更日分段核验少数损益及资本公积，不能用期末持股率分摊全年利润')
            continue
        if not bridge:
            pending.append('处置'+key+'只有收益测算，缺处置前损益、现金与净资产桥接');continue
        if not bridge.complete or bridge.entity_id not in old or bridge.entity_id in now or bridge.owner_id not in now:
            pending.append('失控处置'+key+'范围退出及桥接来源不一致');continue
        if bridge.period_from!=date(payload.current.year,1,1) or bridge.period_to!=case.disposal_on:pending.append('处置'+key+'损益须包含期初至丧失控制日')
        if bridge.opening_net_assets!=_net(_entity_rows(payload.comparative,previous,bridge.entity_id)) or bridge.opening_net_assets+bridge.change_to_event!=bridge.event_net_assets or bridge.event_net_assets!=case.net_assets_excluding_goodwill:
            pending.append('处置'+key+'比较期至丧失控制日净资产未衔接')
        income=departed.get(bridge.entity_id)
        if not income or not income.complete or not income.internal_returns_eliminated or income.source_ref!=bridge.adjusted_trial_source_ref or (income.period_from,income.period_to)!=(bridge.period_from,bridge.period_to):
            pending.append('处置'+key+'缺实际退出前期间损益来源（即使为零也须确认）')
        else:
            if any(x.category!='profit' or x.closing or not x.source_ref.strip() for x in income.lines) or -sum((x.movement for x in income.lines),ZERO)!=income.net_profit:
                pending.append('处置'+key+'退出前损益明细与净利润不符')
            else:
                added=[dict(account_name=x.account_name,category='profit',closing='0',movement=str(x.movement),sources=[dict(entity_id=income.entity_id,source_ref=x.source_ref)]) for x in income.lines]
                _,extra,sources=map_statement_rows(added,pending,'处置前')
                # 重新归集全部真实损益行，利润合计只算一次。
                current['rows']+=added
                balance,profit,all_sources=map_statement_rows(current['rows'],pending,'本期含退出前期间')
                effective=next((Decimal(x['economic_interest']) for x in previous['complex']['multi_layer'].get('effective_ownership',[]) if x['entity_id']==bridge.entity_id),None)
                if effective is None:pending.append('处置前经济归属比例缺来源')
                else:
                    bundled=(bundle_valid or {}).get(key)
                    nci=current['profit']['少数股东损益']+(Decimal(bundled['minority_operating_profit']) if bundled else income.net_profit*(1-effective))
                    profit['少数股东损益']=nci;profit['归属于母公司股东的净利润']=profit['净利润']-nci
                    current.update(profit=profit,sources=all_sources)
        owner_rows=_entity_rows(payload.current,current,bridge.owner_id)
        actual=-sum((Decimal(x['movement']) for x in owner_rows if x['category']=='profit' and x['account_name']==bridge.gain_account),ZERO)-bridge.other_gain_in_same_account
        if actual!=Decimal(measurement['disposal_gain']):pending.append('处置'+key+'计算损益尚未衔接实际调整后试算，不能再次加测算值')
        justified_drop.add(bridge.entity_id);cash_changes.append((bridge,'disposal'))
    if old:
        if set(now)-set(old)-justified_add:pending.append('新增范围没有已核验取得控制桥接')
        if set(old)-set(now)-justified_drop:pending.append('退出范围没有已核验处置期间桥接')
        old_links={(x.owner_id,x.child_id):x.share for x in payload.comparative.ownership};new_links={(x.owner_id,x.child_id):x.share for x in payload.current.ownership}
        for pair in set(old_links)|set(new_links):
            if set(pair).issubset(set(now)&set(old)) and old_links.get(pair,ZERO)!=new_links.get(pair,ZERO) and not any(s.year==payload.current.year for s in payload.ownership_periods):pending.append('持续范围持股比例变化须分段利润及权益交易调整，不能只用期末比例')
    expected={(b.kind,b.event_key) for b in payload.bridges};known={('acquisition',k) for k in acq}|{('disposal',k) for k in disposed}
    if expected-known:pending.append('存在无对应实际收购/处置事项的桥接，不能混用其他年度资料')
    expected_departed={b.entity_id for b in payload.bridges if b.kind=='disposal' and b.event_key in disposed and disposed[b.event_key].kind=='loss_of_control'}
    if set(departed)-expected_departed:pending.append('存在无失控处置事项对应的退出前损益，不能静默忽略或混入当期')
    for ident in set(now)&set(old):
        if now[ident].currency!=old[ident].currency:pending.append(ident+'记账本位币变更须另核转换日及期初调整，不能当作普通境外报表折算')
    return cash_changes


def _cash(payload,data,facts,pending,label,changes=()):
    blank={k:None for k in [*CASH_ITEMS,*[group+tail for group in FLOW for tail in ('活动流入小计','活动流出小计','活动产生的现金流量净额')],'汇率变动对现金及现金等价物的影响','期初现金及现金等价物余额','期末现金及现金等价物余额','现金及现金等价物净增加额']}
    if not facts or not facts.complete:pending.append(label+'：缺完整报告币种现金流与现金范围来源');return blank,{},{}
    if facts.currency!=payload.reporting_currency:pending.append(label+'：现金流来源不是已折算报告币种')
    ids={e.entity_id for e in payload.entities}|{b.entity_id for b,kind in changes if kind=='disposal'}
    seen=[e.entity_id for e in facts.entities]
    if set(seen)!=ids or len(seen)!=len(set(seen)):pending.append(label+'：现金流主体必须覆盖实际在期内受控主体，含已退出主体');return blank,{},{}
    values=defaultdict(Decimal);sources=defaultdict(list);remaining=defaultdict(Decimal);opening=closing=fx=ZERO;by_id={x.entity_id:x for x in facts.entities}
    for entity in facts.entities:
        if not entity.complete:pending.append(label+'：'+entity.entity_id+'现金流来源未完整核验')
        net=ZERO
        for line in entity.lines:
            if line.item not in CASH_ITEMS:pending.append(label+'：未知现金流分类'+line.item);continue
            values[line.item]+=line.amount;remaining[(entity.entity_id,line.item)]+=line.amount;net+=line.amount*CASH_ITEMS[line.item][1]
            sources[line.item].append(dict(entity_id=entity.entity_id,source_ref=line.source_ref))
        if net+entity.fx!=entity.closing-entity.opening:pending.append(label+'：'+entity.entity_id+'期间现金流与首尾不符')
        opening+=entity.opening;closing+=entity.closing;fx+=entity.fx
    keys=set()
    for elimination in facts.eliminations:
        delta=defaultdict(Decimal);invalid=not elimination.complete or elimination.key in keys;keys.add(elimination.key)
        for line in elimination.lines:
            if line.entity_id not in ids or line.item not in CASH_ITEMS:invalid=True;continue
            delta[(line.entity_id,line.item)]+=line.adjustment
        if len({k[0] for k in delta})<2 or sum((v*CASH_ITEMS[k[1]][1] for k,v in delta.items()),ZERO):invalid=True
        if any(remaining[k]+v<0 for k,v in delta.items()):invalid=True
        if invalid:pending.append(label+'：内部现金抵销'+elimination.key+'无效或超额');continue
        for key,value in delta.items():remaining[key]+=value;values[key[1]]+=value;sources[key[1]].append(dict(entity_id=key[0],source_ref=elimination.source_ref))
    for bridge,kind in changes:
        entity=by_id.get(bridge.entity_id)
        if not entity:continue
        item='取得子公司及其他营业单位支付的现金净额' if kind=='acquisition' else '处置子公司及其他营业单位收到的现金净额'
        expected=entity.opening if kind=='acquisition' else entity.closing
        if expected!=bridge.cash_at_change or values[item]<bridge.cash_at_change:
            pending.append(label+'：'+bridge.event_key+'取得/丧失控制现金与逐笔来源不符，或净额为负须另作分类');continue
        values[item]-=bridge.cash_at_change
        if kind=='acquisition':opening-=bridge.cash_at_change
        else:closing-=bridge.cash_at_change
        sources[item].append(dict(entity_id=bridge.entity_id,source_ref=bridge.adjustments_source_ref,scope_cash=str(bridge.cash_at_change)))
    if not facts.internal_flows_complete:pending.append(label+'：内部现金流完整性尚未核定')
    for group,items in FLOW.items():
        for sign,word in [(1,'流入'),(-1,'流出')]:values[group+'活动'+word+'小计']=sum((values[k] for k,(s,_) in items.items() if s==sign),ZERO)
        values[group+'活动产生的现金流量净额']=sum((values[k]*s for k,(s,_) in items.items()),ZERO)
    net=sum((values[group+'活动产生的现金流量净额'] for group in FLOW),ZERO)
    values.update({'汇率变动对现金及现金等价物的影响':fx,'现金及现金等价物净增加额':net+fx,'期初现金及现金等价物余额':opening,'期末现金及现金等价物余额':closing})
    checks={'现金首尾差额':opening+net+fx-closing,'现金范围与货币资金差额':data['balance']['货币资金']-facts.excluded_money+facts.non_money_equivalents-closing}
    for key,value in checks.items():
        if value:pending.append(label+'：'+key+str(value))
    return values,checks,sources


def _build(payload):
    pending=[];current=_period(payload.current,pending,'本期');year=payload.current.year;previous=None
    if not payload.nonfinancial_group:pending.append('须明确集团属于非金融范围，混合金融保险集团不套用一般企业格式')
    if not 2019<=year<=2026 or payload.listing_status=='early_adopter':pending.append('当前格式仅核验2019—2026年度，提前执行及新年度须适配新列报准则')
    if payload.comparative:
        previous=_period(payload.comparative,pending,'比较期')
        if payload.comparative.year!=year-1 or payload.current.reporting_currency!=payload.comparative.reporting_currency or payload.current.policy_id!=payload.comparative.policy_id:pending.append('两期年度、报告币种或政策不一致')
        if payload.comparative.parent_id!=payload.current.parent_id:pending.append('两期母公司变更须另核重组/反向购买及比较期重述，不能直接并列')
    else:pending.append('缺完整比较期，比较栏保留待核验')
    common_valid,restatement_details,reclass=validate_common(payload,current,previous,pending)
    apply_reclassification(current,reclass.get('current_closing',ZERO),'同控追溯资本及留存分类',pending,'本期')
    if previous:apply_reclassification(previous,reclass.get('comparative_closing',ZERO),'同控追溯资本及留存分类',pending,'比较期')
    bundle_valid,bundle_details=validate_bundles(payload,pending)
    changes=_bridge(payload,current,previous,pending,common_valid,bundle_valid)
    period_details=apply_periods(payload,current,previous,pending)
    _profit_facts(current,payload.profit_current,pending,'本期')
    if previous:_profit_facts(previous,payload.profit_comparative,pending,'比较期')
    cash,cash_checks,cash_sources=_cash(payload.current,current,payload.cash_current,pending,'本期',changes)
    old_cash={};old_cash_checks={}
    if previous:old_cash,old_cash_checks,_=_cash(payload.comparative,previous,payload.cash_comparative,pending,'比较期')
    if previous and cash.get('期初现金及现金等价物余额') is not None and old_cash.get('期末现金及现金等价物余额') is not None and cash['期初现金及现金等价物余额']!=old_cash['期末现金及现金等价物余额']:
        pending.append('两期现金范围衔接不符，收购/处置现金不能挪入其他主体掩盖')
    equity,eq_checks=_equity(current,payload.equity_current,previous,pending,'本期');prior_equity=[];prior_eq_checks={}
    if previous:prior_equity,prior_eq_checks=_equity(previous,payload.equity_comparative,None,pending,'比较期')
    def sheet(title,values,old,sources):return dict(title=title,rows=[dict(item=k,current=_number(v),previous=_number(old.get(k)),sources=sources.get(k,[]),formula='实际多层合并及折算后试算归集，期间变化按已核验桥接调整',source_url=PDF_SOURCE) for k,v in values.items()])
    sheets=[sheet('合并资产负债表',current['balance'],previous['balance'] if previous else {},current['sources']),sheet('合并利润表',current['profit'],previous['profit'] if previous else {},current['sources']),sheet('合并现金流量表',cash,old_cash,cash_sources)]
    prior_by_name={r['item']:r for r in prior_equity}
    for row in equity:row['previous_cells']=prior_by_name.get(row['item'],{}).get('cells',{c:None for c in [*EQ_COLUMNS,'所有者权益合计']})
    sheets.append(dict(title='合并所有者权益变动表',columns=[*EQ_COLUMNS,'所有者权益合计'],rows=equity))
    checks={}
    for label,items in [('本期',current['checks']),('比较期',previous['checks'] if previous else {}),('本期现金',cash_checks),('比较期现金',old_cash_checks),('本期权益',eq_checks),('比较期权益',prior_eq_checks)]:checks.update({label+'-'+k:str(v) for k,v in items.items()})
    return dict(version=VERSION,year=year,company=current['consolidation']['parent'],currency=payload.current.reporting_currency,format='财会〔2019〕16号多层/境外折算合并四表',
        sheets=sheets,checks=checks,pending=sorted(set(pending)),errors=[],worksheet_ready=not pending,statements_ready=not pending,filing_ready=False,review_only=True,source_url=SOURCE,pdf_source=PDF_SOURCE,
        calculations=dict(current=current['complex'],comparative=previous['complex'] if previous else None,common_restatements=restatement_details,ownership_periods=period_details,bundled_disposals=bundle_details),
        limitations=['支持完整来源的无环多层、子公司互持矩阵及境外折算；反向持有母公司股份需库存股专门来源','收购须实际控制期间、PPA及现金桥接；处置须退出前损益和来源，测算结果不自动重复入账','同控追溯须最终共同控制起点、三时点原数/重述试算及事件入账；持股变化用真实分段利润而非按天均摊，复杂组PPA、跨年一揽子处置及特殊优先权仍需专门核验','数值具备不等于完整法定附注、审计或专业签收'])


def build_complex_statements(payload:ComplexStatementsIn):
    with localcontext() as context:
        context.prec=64
        return _build(payload)


def workspace_validate(raw_dict):return ComplexStatementsIn.model_validate(raw_dict).model_dump(mode='json')
def workspace_preview(db,raw_dict):return build_complex_statements(ComplexStatementsIn.model_validate(raw_dict))


def statements_workbook(data):
    from io import BytesIO
    from openpyxl import load_workbook
    book=load_workbook(BytesIO(_base_statements_workbook(data)))
    details=data.get('calculations',{})
    if details.get('common_restatements'):
        sheet=book.create_sheet('同控追溯对照')
        sheet.append(['事项','最终控制方','共同控制起点','时点','年度','科目类别','科目','原数','重述数','调整差额','期间发生调整','来源'])
        for event in details['common_restatements']:
            for point in event['snapshots']:
                for row in point['adjustments']:sheet.append([event['event_key'],event['ultimate_controller'],event['common_control_from'],point['point'],point['year'],row['category'],row['account_name'],row['original'],row['restated'],row['difference'],row['movement_difference'],point['source_ref']])
    if details.get('ownership_periods'):
        sheet=book.create_sheet('持股期间归属')
        sheet.append(['年度','项目','起日或交易日','止日','主体/交易','经济比例','归母净利润','少数损益','资本变动','留存变动','少数权益变动','来源'])
        for period in details['ownership_periods']:
            sheet.append([period['year'],'期间合计','','','','',period['parent_profit'],period['minority_profit'],'','','','实际分段损益计算；不按天数平均'])
            for row in period['segments']:
                if 'transaction' in row:sheet.append([period['year'],'保控权益交易',row['date'],'',row['transaction'],'','','',row['capital_reserve_change'],row['retained_earnings_change'],row['minority_equity_change'],'与权益变动逐笔衔接；处置损益0'])
                else:
                    for ident,share in row['effective_ownership'].items():sheet.append([period['year'],'经济归属',row['period_from'],row['period_to'],ident,share,'','','','','',row['source_ref']])
    if details.get('bundled_disposals'):
        sheet=book.create_sheet('一揽子处置OCI')
        sheet.append(['事项','交割日','本步对价','持续计算净资产','本步OCI','累计OCI','来源'])
        for event in details['bundled_disposals']:
            for stage in event['stages']:sheet.append([event['disposal_key'],stage['date'],stage['proceeds'],stage['net_assets'],stage['oci_change'],stage['cumulative_oci'],stage['source_ref']])
            presentation=event['presentation']
            sheet.append([event['disposal_key'],'列报核对','前步OCI','失控重分类OCI','转入净利润','当期净OCI','依据'])
            sheet.append([event['disposal_key'],'综合收益总额',presentation['bundle_oci_recognized'],presentation['reclassification_oci'],presentation['reclassification_in_net_profit'],presentation['net_current_oci'],presentation['basis']])
            sheet.append([event['disposal_key'],'少数权益转移单列所有者交易','','','','',event['presentation_source_url']])
    for sheet in book:
        for cells in sheet:
            for cell in cells:
                if isinstance(cell.value,str):cell.data_type='s'
    out=BytesIO();book.save(out);return out.getvalue()


router=APIRouter(prefix='/api/reports/consolidation/complex/statements',tags=['complex-statements'],dependencies=[Depends(_read)])


@router.post('/preview')
def preview(payload:ComplexStatementsIn):return build_complex_statements(payload)


@router.post('/export-excel')
def export(payload:ComplexStatementsIn):
    return StreamingResponse(iter([statements_workbook(build_complex_statements(payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="complex-consolidated-statements.xlsx"'})


@router.get('/template')
def template():
    from copy import deepcopy
    current=complex_template()['example'];prior=deepcopy(current);prior['year']=2025
    for entity in prior['entities']:entity['year']=2025
    for entity,value in [(current['entities'][1],100),(current['entities'][2],200)]:
        entity['balances'][0]['closing']=str(Decimal(entity['balances'][0]['closing'])+value)
        entity['balances'].append(dict(account_name='主营业务收入',category='profit',closing=str(-value),movement=str(-value),source_ref='仅合成：当期对外收入'))
    def cash(ident,opening,closing,amount):return dict(entity_id=ident,source_ref='仅合成现金逐笔核验',complete=True,opening=str(opening),closing=str(closing),fx='0',lines=[dict(item='销售商品、提供劳务收到的现金',amount=str(amount),source_ref='仅合成现金回款')] if amount else [])
    cash_old=dict(currency='CNY',complete=True,source_ref='仅合成比较现金',internal_flows_complete=True,excluded_money='0',non_money_equivalents='0',entities=[cash('P',1200,1200,0),cash('A',625,625,0),cash('B',500,500,0)])
    cash_now=dict(cash_old,entities=[cash('P',1200,1200,0),cash('A',625,725,100),cash('B',500,700,200)])
    profit=dict(source_ref='仅合成利润说明',complete=True,discontinued_profit='0',oci=dict(source_ref='仅合成无OCI',complete=True,parent_nonreclassifiable={},parent_reclassifiable={},minority='0'),eps=dict(source_ref='仅合成每股收益不适用',complete=True,applicable=False))
    opening={c:'0' for c in EQ_COLUMNS};opening.update({'实收资本（或股本）':'2000','少数股东权益':'325'})
    eq_old=dict(source_ref='仅合成比较权益',complete=True,opening=opening,movements=[])
    eq_now=dict(eq_old,movements=[dict(kind='综合收益总额',complete=True,source_ref='仅合成归母200少数100',cells={'未分配利润':'200','少数股东权益':'100'})])
    example=dict(current=current,comparative=prior,cash_current=cash_now,cash_comparative=cash_old,equity_current=eq_now,equity_comparative=eq_old,profit_current=deepcopy(profit),profit_comparative=deepcopy(profit),nonfinancial_group=True)
    examples=json.loads(Path(__file__).with_name('complex_statement_examples.json').read_text())
    examples.update(json.loads(Path(__file__).with_name('consolidation_period_examples.json').read_text()))
    examples.update(json.loads(Path(__file__).with_name('group_remaining_examples.json').read_text()))
    return dict(input_schema=ComplexStatementsIn.model_json_schema(),synthetic=True,title='多层及境外折算两期合并四表',notice='仅合成示例；不得将测算商誉/处置收益直接作为已调整单体账，须保留取得控制期间、现金与比较桥接。',example=example,examples=examples,version=VERSION,source_url=SOURCE,pdf_source=PDF_SOURCE,
        fields={'current/comparative':'两期真实复杂集团资料，控制树可多层，境外报表按CAS19折算；没有虚构一层主体',
                'bridges':'收购/处置的真实控制期间、PPA净资产、商誉、现金和试算来源衔接',
                'departed_results':'已退出主体期初至丧失控制日损益，即使0也须有已核验来源',
                'cash_current/cash_comparative':'报告币种实际期间现金，覆盖在期内受控但已退出主体；收购/处置现金按来源调整范围和净额',
                'common_restatements':'同控三时点原范围/重述/最终控制方账面试算、共同控制起点和法律合并日实际资本及留存入账；系统保留原数与差额',
                'ownership_periods':'全年无缺口闭区间，各主体真实分段利润和OCI、完整直接持股图，不能按天均摊',
                'bundled_disposals':'当年一揽子各步OCI、净资产及实际分段损益、失控时重分类行和原同控资本保留依据',
                'ownership_transactions':'与分段边界一一对应的保控交易、交易日持续计算净资产试算、逐笔权益变动来源；不确认处置损益',
                'equity_current/profit_current':'两期权益事项及OCI/EPS等明细来源，缺失保留待核验'})
