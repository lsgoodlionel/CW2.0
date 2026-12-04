"""CAS33同控追溯与期间持股证据。只计算显式来源，不重写单体账。"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal
from pydantic import ConfigDict,Field, model_validator
from .complex_consolidation import Strict,Evidence,ComplexConsolidationIn,GroupEntity,build_complex
from .consolidated_reports import TrialLine

ZERO=Decimal(0)
SOURCE='https://www.mof.gov.cn/gkml/caizhengwengao/wg2014/wg201405/201412/t20141217_1168564.htm'
GUIDANCE='https://www.csrc.gov.cn/csrc/c100038/c1570917/content.shtml'
def cent(v):return v.quantize(Decimal('.01'),rounding=ROUND_HALF_UP)

LABELS={'source_ref':'来源文件或底稿编号','complete':'证据已核实完整','year':'会计年度','period_from':'本段开始日（含）','period_to':'本段结束日（含）','owner_id':'直接持股方标识','child_id':'被投资方标识','share':'直接持股比例（0—1）','entity_id':'主体标识','net_profit':'该段实际净利润（已抵销）','oci':'该段实际其他综合收益','ownership':'该段完整直接持股图','results':'逐主体真实期间损益','profits_after_internal_eliminations':'已剔除内部利润及重复回报','control_scope_reviewed':'该段控制范围已核定','key':'权益交易唯一编号','changed_on':'股比生效日','share_before':'交易前直接比例','share_after':'交易后直接比例','consideration':'支付或收到的对价','net_assets_at_change':'交易日持续计算归属净资产','capital_reserve_available':'可冲减或用于恢复的资本公积','net_assets_trial':'交易日持续计算净资产平衡试算（含下层少数权益）','counterparty_scope':'交易对方范围','control_retained':'交易后仍保留控制','bundled_transaction':'属于一揽子交易','equity_movement_source_ref':'对应权益变动行的来源编号','point':'重述时点','income_included_from':'从最终共同控制起点纳入的期间首日','income_included_to':'纳入期间末日','original':'该时点原范围档案试算','restated':'该时点重述后的完整范围试算','ultimate_controller_entities':'最终控制方同政策账面试算','event_key':'对应同控合并事项编号','ultimate_controller':'最终共同控制方','common_control_from':'最终共同控制开始日','common_control_not_temporary':'同一控制并非暂时性','owner_before_event':'合并方事件前实际试算','owner_after_event':'合并方事件后实际试算','owner_posting_source_ref':'合并方同控入账分录来源','snapshots':'比较期期初、比较期末、本期末三时点'}
class PeriodEvidence(Evidence):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False,str_strip_whitespace=True,field_title_generator=lambda name,info:LABELS.get(name,name))

class PeriodShare(PeriodEvidence):
    owner_id:str=Field(min_length=1,max_length=80)
    child_id:str=Field(min_length=1,max_length=80)
    share:Decimal=Field(gt=0,le=1,max_digits=10,decimal_places=8)

class PeriodProfit(PeriodEvidence):
    entity_id:str=Field(min_length=1,max_length=80)
    net_profit:Decimal=Field(max_digits=20,decimal_places=2)
    oci:Decimal=Field(max_digits=20,decimal_places=2)

class OwnershipPeriod(PeriodEvidence):
    year:int=Field(ge=2019,le=2100)
    period_from:date
    period_to:date
    ownership:list[PeriodShare]=Field(default_factory=list,max_length=300)
    results:list[PeriodProfit]=Field(min_length=1,max_length=100)
    profits_after_internal_eliminations:bool=False
    control_scope_reviewed:bool=False
    @model_validator(mode='after')
    def order(self):
        if not self.period_from<=self.period_to or self.period_from.year!=self.year or self.period_to.year!=self.year:raise ValueError('持股分段须为同一年度的有效闭区间')
        if len({(r.owner_id,r.child_id) for r in self.ownership})!=len(self.ownership) or len({r.entity_id for r in self.results})!=len(self.results):raise ValueError('分段持股或主体损益重复')
        return self

class OwnershipTransaction(PeriodEvidence):
    key:str=Field(min_length=1,max_length=80)
    changed_on:date
    owner_id:str=Field(min_length=1,max_length=80)
    child_id:str=Field(min_length=1,max_length=80)
    share_before:Decimal=Field(ge=0,le=1,max_digits=10,decimal_places=8)
    share_after:Decimal=Field(ge=0,le=1,max_digits=10,decimal_places=8)
    consideration:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    net_assets_at_change:Decimal=Field(max_digits=20,decimal_places=2)
    capital_reserve_available:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    net_assets_trial:list[TrialLine]=Field(min_length=1,max_length=2000)
    counterparty_scope:Literal['external','within_group']='external'
    control_retained:bool=False
    bundled_transaction:bool=False
    equity_movement_source_ref:str=Field(min_length=1,max_length=500)
    owner_equity_before:list[TrialLine]=Field(default_factory=list,max_length=2000,title='冲减资本公积时持股方交易前实际权益试算')
    intraday_order:int|None=Field(default=None,ge=1,le=1000,title='同日生效先后序号')
    intraday_order_source_ref:str=Field(default='',max_length=500,title='日内交割先后及净资产时点依据')

    @model_validator(mode='after')
    def trial_sources(self):
        if any(not r.account_name.strip() or not r.source_ref.strip() for r in self.net_assets_trial):raise ValueError('交易日试算科目和来源不能为空白')
        if len({r.account_name for r in self.net_assets_trial})!=len(self.net_assets_trial):raise ValueError('交易日净资产须先按科目汇总，不能重复列入来源')
        return self

class RestatedSnapshot(PeriodEvidence):
    point:Literal['comparative_opening','comparative_closing','current_closing']
    income_included_from:date
    income_included_to:date
    original:ComplexConsolidationIn
    restated:ComplexConsolidationIn
    ultimate_controller_entities:list[GroupEntity]=Field(default_factory=list,max_length=100)
    ultimate_controller_group:ComplexConsolidationIn|None=Field(default=None,title='最终控制方合并层面被合并子集团及全部内部投资抵销')
    capital_reserve_available:Decimal=Field(ge=0,max_digits=20,decimal_places=2)

class CommonRestatement(PeriodEvidence):
    event_key:str=Field(min_length=1,max_length=80)
    entity_id:str=Field(min_length=1,max_length=80)
    owner_id:str=Field(min_length=1,max_length=80)
    ultimate_controller:str=Field(min_length=1,max_length=200)
    common_control_from:date
    common_control_not_temporary:bool=False
    owner_before_event:list[TrialLine]=Field(min_length=1,max_length=2000)
    owner_after_event:list[TrialLine]=Field(min_length=1,max_length=2000)
    owner_posting_source_ref:str=Field(min_length=1,max_length=500)
    snapshots:list[RestatedSnapshot]=Field(min_length=1,max_length=3)
    @model_validator(mode='after')
    def unique(self):
        if len({s.point for s in self.snapshots})!=len(self.snapshots):raise ValueError('同控重述时点重复')
        if any(not r.account_name.strip() or not r.source_ref.strip() for r in [*self.owner_before_event,*self.owner_after_event]):raise ValueError('同控入账前后试算科目和来源不能为空白')
        return self


def _effective(parent,shares,ids,pending,label):
    children=defaultdict(list);indeg=defaultdict(int);fractions=defaultdict(Decimal)
    for edge in shares:
        if not edge.complete or edge.owner_id not in ids or edge.child_id not in ids or edge.child_id==parent or edge.owner_id==edge.child_id:
            pending.append(label+'持股范围/来源无效');return None
        children[edge.owner_id].append(edge);indeg[edge.child_id]+=1;fractions[edge.child_id]+=edge.share
    if any(v>1 for v in fractions.values()):pending.append(label+'集团直接份额超过100%');return None
    reachable=set();stack=[parent]
    while stack:
        node=stack.pop()
        if node in reachable:continue
        reachable.add(node);stack.extend(e.child_id for e in children[node])
    if reachable!=set(ids):pending.append(label+'持股主体不在受控路径');return None
    from .group_linear import solve
    try:values=solve(sorted(ids),[(e.owner_id,e.child_id,e.share) for e in shares],{parent:Decimal(1)},True)
    except ValueError as error:pending.append(label+str(error));return None
    if any(v<0 or v>1 for v in values.values()):pending.append(label+'经济权益比例越界');return None
    return values


def _rows_signature(entity):
    return sorted((r.account_name,r.category,r.closing,r.movement) for r in entity.balances)
def _scope_signature(group):
    return group.model_dump(mode='json',exclude={'acquisitions','disposals'})
def _equity(rows,name):return -sum((r.closing for r in rows if r.category=='equity' and r.account_name==name),ZERO)
def _capital(rows):return _equity(rows,'资本公积')
def _retained(rows):return _equity(rows,'利润分配')+_equity(rows,'未分配利润')
def _net(rows):return sum((r.closing for r in rows if r.category in {'asset','liability','cost'}),ZERO)


def validate_common(payload,current,previous,pending):
    """核验最终控制方账面值、三时点原数与重述数，返回可应用的资本分类调整。"""
    cases={a.key:a for a in payload.current.acquisitions if a.kind=='common'}
    facts={r.event_key:r for r in payload.common_restatements};valid={};details=[];classifications=defaultdict(Decimal)
    for unknown in set(facts)-set(cases):pending.append('同控重述'+unknown+'没有对应的当期同控合并事项')
    for key,case in cases.items():
        label='同控'+key+'：';local=[];fact=facts.get(key)
        if not fact:pending.append(label+'缺三时点原报表、最终控制方账面和追溯来源');continue
        if not fact.complete or not fact.common_control_not_temporary or not case.common_control_not_temporary or fact.common_control_from>case.acquisition_on:local.append('最终共同控制起点/非暂时性尚未证实')
        if fact.owner_id!=payload.current.parent_id:local.append('同控重述目前须直接合并方；下层集团须先完成其逐层重述再导入')
        points={s.point:s for s in fact.snapshots}
        required={'comparative_opening','comparative_closing','current_closing'}
        if set(points)!=required:local.append('须有比较期期初、比较期末及本期末三时点，不能只提供合并日净资产')
        original_current=None;opening_group=None;reclass={};snap_results=[]
        for point,snap in points.items():
            expected_year=payload.current.year-2 if point=='comparative_opening' else payload.current.year-1 if point=='comparative_closing' else payload.current.year
            if not snap.complete or (snap.original.year,snap.restated.year)!=(expected_year,expected_year):local.append(point+'年度或来源未核实');continue
            if snap.original.reporting_currency!=snap.restated.reporting_currency or snap.restated.reporting_currency!=payload.current.reporting_currency or snap.original.policy_id!=snap.restated.policy_id or snap.restated.policy_id!=payload.current.policy_id:local.append(point+'政策/币种不一致')
            actual=payload.current if point=='current_closing' else payload.comparative if point=='comparative_closing' else None
            if actual is not None and _scope_signature(actual)!=_scope_signature(snap.restated):local.append(point+'重述来源与实际四表试算不一致')
            before={e.entity_id:e for e in snap.original.entities};after={e.entity_id:e for e in snap.restated.entities};ultimate={e.entity_id:e for e in snap.ultimate_controller_entities}
            descendants={fact.entity_id};stack=[fact.entity_id]
            while stack:
                owner=stack.pop()
                for relation in snap.restated.ownership:
                    if relation.owner_id==owner and relation.child_id not in descendants:descendants.add(relation.child_id);stack.append(relation.child_id)
            active=fact.common_control_from<=date(expected_year,12,31)
            if active and (snap.income_included_from!=max(date(expected_year,1,1),fact.common_control_from) or snap.income_included_to!=date(expected_year,12,31)):local.append(point+'损益/现金纳入区间不得早于最终共同控制起点')
            proof_group=snap.ultimate_controller_group
            if proof_group:
                ultimate={e.entity_id:e for e in proof_group.entities}
                if proof_group.parent_id!=fact.entity_id or proof_group.year!=expected_year or proof_group.policy_id!=snap.restated.policy_id or proof_group.reporting_currency!=snap.restated.reporting_currency or proof_group.acquisitions or proof_group.disposals:local.append(point+'最终控制方子集团报告主体/年度/政策/币种或事项范围不符')
                if snap.ultimate_controller_entities:local.append(point+'子集团证据不能与另一套单体证明同时混用')
            if set(ultimate)!=(descendants if active else set()) or (not proof_group and len(ultimate)!=len(snap.ultimate_controller_entities)):local.append(point+'最终控制方试算主体重复或范围不符')
            if set(after)-set(before)!=(descendants if active else set()) or set(before)-set(after):local.append(point+'重述范围必须只增加自最终共同控制起点纳入的主体')
            for ident in set(before)&set(after):
                if _rows_signature(before[ident])!=_rows_signature(after[ident]):local.append(point+'原范围试算被改写，调整须先以单独来源核定')
            old_links=[r.model_dump(mode='json') for r in snap.original.ownership]
            unchanged_links=[r.model_dump(mode='json') for r in snap.restated.ownership if r.child_id not in descendants and r.owner_id not in descendants]
            if old_links!=unchanged_links:local.append(point+'原范围持股关系不得借同控追溯改写')
            old_elims={r.key:r.model_dump(mode='json') for r in snap.original.eliminations}
            new_elims={r.key:r.model_dump(mode='json') for r in snap.restated.eliminations}
            if any(new_elims.get(k)!=v for k,v in old_elims.items()):local.append(point+'原抵销档案被删除或改写')
            if any(not descendants.intersection({r.entity_id for r in e.lines}) for e in snap.restated.eliminations if e.key not in old_elims):local.append(point+'新增抵销须与此次纳入主体相关，其他差错须独立调整')
            if active:
                child=after.get(fact.entity_id);proof=ultimate.get(fact.entity_id)
                if not child or not proof or not proof.complete or proof.year!=expected_year or proof.policy_id!=snap.restated.policy_id or _rows_signature(child)!=_rows_signature(proof) or child.currency!=proof.currency:local.append(point+'被合并方未衔接最终控制方同政策账面明细')
                links=[l for l in snap.restated.ownership if l.child_id==fact.entity_id and l.owner_id==fact.owner_id]
                if len(links)!=1:local.append(point+'缺唯一合并方持股份额/历史投资成本');continue
                link=links[0]
                if link.share!=case.ownership_after:local.append(point+'同控追溯持股份额须按本次取得份额核定，第三方股权交易应分开处理')
                if link.recognized_goodwill:local.append(point+'同控新增不能以公允价值重新生成商誉')
                subgroup_result=None
                if len(descendants)>1:
                    if not proof_group:local.append(point+'缺最终控制方完整子集团及内部投资抵销证明')
                    else:
                        internal=[r.model_dump(mode='json') for r in snap.restated.ownership if r.owner_id in descendants and r.child_id in descendants]
                        if internal!=[r.model_dump(mode='json') for r in proof_group.ownership]:local.append(point+'子集团内部持股/投资成本与最终控制方来源不符')
                        for ident in descendants:
                            a=after.get(ident);b=ultimate.get(ident)
                            if not a or not b or _rows_signature(a)!=_rows_signature(b) or not b.complete:local.append(point+'子集团穿透单体与最终控制方账面不符')
                        subgroup_result=build_complex(proof_group)
                        if not subgroup_result['worksheet_ready']:local.append(point+'子集团控制、抵销或计量来源未通过核验')
                        sub_elims={r.key:r.model_dump(mode='json') for r in proof_group.eliminations}
                        actual_sub={r.key:r.model_dump(mode='json') for r in snap.restated.eliminations if {l.entity_id for l in r.lines}.issubset(descendants)}
                        if sub_elims!=actual_sub:local.append(point+'子集团既有抵销须完整保留，不能重复或遗漏')
                # 原多层算法将未抵销差额先列留存；同控中资本性投入需按最终账面权益成分重分类。
                capital=sum((-r.closing for r in child.balances if r.category=='equity' and r.account_name not in {'利润分配','未分配利润','其他综合收益','本年利润'}),ZERO)
                if subgroup_result and subgroup_result.get('multi_layer'):
                    capital=sum((-Decimal(r['closing']) for r in subgroup_result['multi_layer']['rows'] if r['category']=='equity' and r['account_name'] not in {'利润分配','未分配利润','其他综合收益','本年利润','少数股东权益'}),ZERO)
                delta=cent(capital*link.share-link.investment_carrying)
                if delta<0 and -delta>snap.capital_reserve_available:local.append(point+'恢复历史留存所需资本公积不足，须补充依法可恢复范围依据')
                reclass[point]=delta
            else:reclass[point]=ZERO
            original=build_complex(snap.original);restated=build_complex(snap.restated)
            if not original['worksheet_ready'] or not restated['worksheet_ready']:local.append(point+'原数或重述试算尚未通过控制/抵销核验')
            if point=='current_closing':original_current=snap.original
            if point=='comparative_opening':opening_group=restated
            oldrows={ (r['category'],r['account_name']):(Decimal(r['closing']),Decimal(r['movement'])) for r in original['multi_layer']['rows']} if original.get('multi_layer') else {}
            newrows={ (r['category'],r['account_name']):(Decimal(r['closing']),Decimal(r['movement'])) for r in restated['multi_layer']['rows']} if restated.get('multi_layer') else {}
            if active:
                k=('equity','资本公积');c,m=newrows.get(k,(ZERO,ZERO));newrows[k]=(c-reclass[point],m)
                k=('equity','利润分配');c,m=newrows.get(k,(ZERO,ZERO));newrows[k]=(c+reclass[point],m)
            snap_results.append(dict(point=point,year=expected_year,source_ref=snap.source_ref,adjustments=[dict(category=k[0],account_name=k[1],original=str(oldrows.get(k,(ZERO,ZERO))[0]),restated=str(newrows.get(k,(ZERO,ZERO))[0]),difference=str(newrows.get(k,(ZERO,ZERO))[0]-oldrows.get(k,(ZERO,ZERO))[0]),movement_difference=str(newrows.get(k,(ZERO,ZERO))[1]-oldrows.get(k,(ZERO,ZERO))[1])) for k in sorted(set(oldrows)|set(newrows))]))
        # 法律合并日入账先由单体底稿证明，不用期末净值猜合并日差额。
        for rows in (fact.owner_before_event,fact.owner_after_event):
            if sum((r.closing for r in rows),ZERO) or len({r.account_name for r in rows})!=len(rows) or any(not r.source_ref.strip() for r in rows):local.append('合并方事件前后试算须平衡、科目唯一并有来源')
        share=case.ultimate_controller_book_net_assets*case.ownership_after if case.ultimate_controller_book_net_assets is not None else None
        if (case.available_capital_reserve or ZERO)>max(_capital(fact.owner_before_event),ZERO):local.append('合并日可冲减资本公积超过实际事件前来源')
        if share is None:local.append('缺合并日最终控制方净资产')
        else:
            difference=cent(share-case.consideration);cap=difference if difference>=0 else -min(-difference,case.available_capital_reserve or ZERO);ret=min(difference-cap,ZERO)
            if _capital(fact.owner_after_event)-_capital(fact.owner_before_event)!=cap or _retained(fact.owner_after_event)-_retained(fact.owner_before_event)!=ret:local.append('合并方实际资本/留存入账与账面份额减对价不符')
            investment=sum((r.closing for r in fact.owner_after_event if r.category=='asset' and r.account_name=='长期股权投资'),ZERO)-sum((r.closing for r in fact.owner_before_event if r.category=='asset' and r.account_name=='长期股权投资'),ZERO)
            if investment!=cent(share):local.append('合并方长期投资增量须按最终控制方净资产份额入账')
            actual_link=next((r for r in payload.current.ownership if r.owner_id==fact.owner_id and r.child_id==fact.entity_id),None)
            if not actual_link or actual_link.share!=case.ownership_after or actual_link.investment_carrying!=cent(share):local.append('当前投资成本/份额须衔接同控合并日账面份额，后续变动须另提供期间核验')
        if previous and 'comparative_opening' in points and opening_group and opening_group.get('multi_layer'):
            from .consolidated_statements import map_statement_rows,EQ_COLUMNS
            rows=[dict(r) for r in opening_group['multi_layer']['rows']];delta=reclass.get('comparative_opening',ZERO)
            for name,change in [('资本公积',-delta),('利润分配',delta)]:
                row=next((r for r in rows if r['category']=='equity' and r['account_name']==name),None)
                if row:row['closing']=str(Decimal(row['closing'])+change)
                elif change:rows.append(dict(category='equity',account_name=name,closing=str(change),movement='0',sources=[dict(source_ref=fact.source_ref)]))
            balance,_,_=map_statement_rows(rows,local,'重述比较期初')
            eq=payload.equity_comparative
            if not eq:local.append('比较期权益首期未与重述期初衔接')
            else:
                for col in EQ_COLUMNS:
                    if col in balance and eq.opening.get(col)!=balance[col]:local.append('比较期权益期初'+col+'未采用重述数')
            # 比较期现金从最终控制起点纳入，不能把合并日现金重新减去。
            cash=payload.cash_comparative
            if cash:
                aggregate=sum((e.opening for e in cash.entities),ZERO)
                if aggregate!=balance.get('货币资金',ZERO)-cash.excluded_money+cash.non_money_equivalents:local.append('比较期现金期初与重述范围不一致')
        if local:pending.extend(label+v for v in local)
        else:
            valid[key]=True
            for point,value in reclass.items():classifications[point]+=value
        details.append(dict(event_key=key,entity_id=fact.entity_id,ultimate_controller=fact.ultimate_controller,common_control_from=fact.common_control_from.isoformat(),ready=not local,pending=local,snapshots=snap_results,source_url=SOURCE,guidance_url=GUIDANCE))
    return valid,details,classifications


def apply_reclassification(data,amount,source,pending,label):
    if not amount:return
    for name,delta in [('资本公积',-amount),('利润分配',amount)]:
        row=next((r for r in data['rows'] if r['category']=='equity' and r['account_name']==name),None)
        if row:row['closing']=str(Decimal(row['closing'])+delta)
        else:data['rows'].append(dict(category='equity',account_name=name,closing=str(delta),movement='0',sources=[dict(source_ref=source)]))
    from .consolidated_statements import map_statement_rows
    balance,_,sources=map_statement_rows(data['rows'],pending,label);data.update(balance=balance,sources=sources)


def _cyclic(direct):
    graph=defaultdict(list)
    for owner,child in direct:graph[owner].append(child)
    done=set();active=set()
    def visit(node):
        if node in active:return True
        if node in done:return False
        active.add(node)
        if any(visit(child) for child in graph[node]):return True
        active.remove(node);done.add(node);return False
    return any(visit(node) for node in list(graph))


def apply_periods(payload,current,previous,pending):
    """按实际期间损益分配，不能以日期天数均摊利润或沿用期末股比。"""
    details=[];transactions={t.key:t for t in payload.ownership_transactions};used=set()
    for group,data,label in [(payload.current,current,'本期'),(payload.comparative,previous,'比较期')]:
        if not group or not data:continue
        periods=sorted((s for s in payload.ownership_periods if s.year==group.year),key=lambda s:s.period_from)
        if not periods:continue
        local=[];lower_capital_reclass=ZERO;ids={e.entity_id for e in group.entities};totals=defaultdict(Decimal);parent_profit=minority=oci_parent=oci_minority=ZERO;effective_before=None;direct_before=None;last_day=None;segment_results=[]
        rows_by_id={ident:[] for ident in ids}
        for entity in group.entities:
            translated=next((f['rows'] for f in data['complex']['fx'] if f['entity_id']==entity.entity_id),None)
            rows_by_id[entity.entity_id]=translated or [r.model_dump(mode='json') for r in entity.balances]
        expected_oci={ident:-sum((Decimal(r['movement']) for r in rows if r['category']=='equity' and r['account_name']=='其他综合收益'),ZERO) for ident,rows in rows_by_id.items()}
        oci_totals=defaultdict(Decimal)
        expected_profit={ident:-sum((Decimal(r['movement']) for r in rows if r['category']=='profit'),ZERO) for ident,rows in rows_by_id.items()}
        for elim in group.eliminations:
            if elim.key in data['complex']['multi_layer']['applied_eliminations']:
                for r in elim.lines:
                    if r.category=='profit':expected_profit[r.entity_id]-=r.debit-r.credit
        for segment in periods:
            if not segment.complete or not segment.profits_after_internal_eliminations or not segment.control_scope_reviewed or any(not r.complete for r in segment.results):local.append('分段实际利润、内部抵销或控制范围未核定')
            if segment.period_from!=(last_day+timedelta(days=1) if last_day else date(group.year,1,1)):local.append('分段须覆盖全年且无缺口/重叠')
            last_day=segment.period_to
            segment_ids={r.entity_id for r in segment.results}
            # 范围取得和丧失由原四表桥接处理，此分段引擎不把退出主体悄悄当作期末受控。
            if segment_ids!=ids:local.append('分段主体须覆盖持续受控范围；变动范围须先提供独立期间试算，不混入本段');continue
            effective=_effective(group.parent_id,segment.ownership,ids,local,'分段')
            direct={(e.owner_id,e.child_id):e.share for e in segment.ownership}
            if effective is None:continue
            if direct_before is not None:
                changed={pair for pair in set(direct_before)|set(direct) if direct_before.get(pair)!=direct.get(pair)}
                boundary=[t for t in transactions.values() if t.changed_on==segment.period_from]
                ordered=sorted(boundary,key=lambda t:(t.intraday_order or 0,t.key))
                if boundary and (_cyclic(direct_before) or _cyclic(direct)):local.append('循环持股结构交易需同步投资净资产矩阵桥接；静态经济归属不直接代替处置测算')
                current_direct=dict(direct_before)
                if len(boundary)>1:
                    if any(t.intraday_order is None or not t.intraday_order_source_ref for t in boundary) or len({t.intraday_order for t in boundary})!=len(boundary):local.append('同日多笔交易须唯一先后序号及独立交割来源，不得猜日内顺序')
                if changed and not boundary:local.append('股比变化必须与唯一交易及分段生效日衔接')
                for t in ordered:
                    pair=(t.owner_id,t.child_id);used.add(t.key)
                    if current_direct.get(pair,ZERO)!=t.share_before:local.append('日内交易前股比未衔接上一步实际持股');continue
                    before_edges=[PeriodShare(owner_id=o,child_id=c,share=v,source_ref=t.source_ref,complete=t.complete) for (o,c),v in current_direct.items()]
                    factors=_effective(group.parent_id,before_edges,ids,local,'交易前')
                    if factors is None:continue
                    if t.share_after:current_direct[pair]=t.share_after
                    else:current_direct.pop(pair,None)
                    if t.counterparty_scope!='external':local.append('集团内部权益重组需另核内部投资和现金双边，不能套用外部少数股权交易')
                    if sum((r.closing for r in t.net_assets_trial),ZERO) or _net(t.net_assets_trial)-_equity(t.net_assets_trial,'少数股东权益')!=t.net_assets_at_change or any(not r.source_ref.strip() for r in t.net_assets_trial):local.append('交易日持续计算净资产须与平衡试算勾稽，不能输入公允价值或期末净额替代')
                    if not t.complete or not t.control_retained or t.bundled_transaction:local.append('保控股权交易必须有控制结论，且非待处理一揽子处置')
                    delta=t.share_after-t.share_before
                    if not delta:local.append('保控交易前后股比不能相同')
                    external_cash=-t.consideration if delta>0 else t.consideration
                    difference=delta*t.net_assets_at_change+external_cash
                    if difference<0:
                        proof=t.owner_equity_before
                        if not proof or sum((r.closing for r in proof),ZERO) or any(not r.source_ref.strip() for r in proof) or t.capital_reserve_available>max(_capital(proof),ZERO):local.append('资本公积不足分配须核对持股方交易前真实权益试算')
                    cap=difference if difference>=0 else -min(-difference,t.capital_reserve_available);retained=difference-cap
                    owner_factor=factors.get(t.owner_id,ZERO)
                    eq=payload.equity_current if group.year==payload.current.year else payload.equity_comparative
                    entries=[m for m in eq.movements if m.source_ref==t.equity_movement_source_ref] if eq else []
                    expected={'资本公积':cent(cap*owner_factor),'未分配利润':cent(retained*owner_factor),'少数股东权益':cent(external_cash-difference*owner_factor)}
                    if len(entries)!=1 or entries[0].kind not in {'所有者投入和减少资本','其他变动'} or not entries[0].complete or any(entries[0].cells.get(k,ZERO)!=v for k,v in expected.items()) or set(entries[0].cells)-set(expected):local.append('保控交易须逐笔衔接资本、留存及少数权益变动行，不能确认投资收益或重估')
                    if t.owner_id!=group.parent_id:lower_capital_reclass+=expected['资本公积']
                    segment_results.append(dict(transaction=t.key,date=t.changed_on.isoformat(),intraday_order=t.intraday_order,owner_economic_interest=str(owner_factor),capital_reserve_change=str(expected['资本公积']),retained_earnings_change=str(expected['未分配利润']),minority_equity_change=str(expected['少数股东权益']),disposal_gain='0'))
                if current_direct!=direct:local.append('同日交易逐步持股未衔接分段末图，存在遗漏或额外交易')
            for r in segment.results:
                totals[r.entity_id]+=r.net_profit;oci_totals[r.entity_id]+=r.oci
                parent_profit+=r.net_profit*effective[r.entity_id];minority+=r.net_profit*(1-effective[r.entity_id]);oci_parent+=r.oci*effective[r.entity_id];oci_minority+=r.oci*(1-effective[r.entity_id])
            segment_results.append(dict(period_from=segment.period_from.isoformat(),period_to=segment.period_to.isoformat(),effective_ownership={k:str(v) for k,v in effective.items()},source_ref=segment.source_ref))
            direct_before=direct;effective_before=effective
        if last_day!=date(group.year,12,31):local.append('分段没有覆盖年末')
        if direct_before!={(r.owner_id,r.child_id):r.share for r in group.ownership}:local.append('最后分段持股须与期末实际控制树一致')
        if dict(oci_totals)!=expected_oci:local.append('逐主体分段OCI合计与实际OCI发生明细不符，不能只填列报结论')
        if dict(totals)!=expected_profit:local.append('逐主体分段利润合计与已抵销实际全年试算不符，禁止按天数摊派或遗漏内部利润')
        if cent(parent_profit+minority)!=data['profit']['净利润']:local.append('分段合计与合并净利润不符')
        facts=payload.profit_current if group.year==payload.current.year else payload.profit_comparative
        oci=facts.oci if facts else None
        rounded_minority_oci=cent(oci_minority);rounded_parent_oci=oci_parent+oci_minority-rounded_minority_oci
        if not oci or not oci.complete or rounded_parent_oci!=sum(oci.parent_nonreclassifiable.values(),ZERO)+sum(oci.parent_reclassifiable.values(),ZERO) or rounded_minority_oci!=oci.minority:local.append('分段OCI归属与本期列报证据不符')
        # 有比较期时首段持股必须接续上年末，不能将交易日期悄悄提前到期初。
        if group.year==payload.current.year and payload.comparative:
            first={(r.owner_id,r.child_id):r.share for r in periods[0].ownership};prior={(r.owner_id,r.child_id):r.share for r in payload.comparative.ownership}
            if first!=prior:local.append('第一分段持股与比较期期末不一致，期初交易也须保留明确前后时点')
        if local:pending.extend(label+'持股期间：'+p for p in local)
        else:
            apply_reclassification(data,lower_capital_reclass,'下层保控权益交易资本分类',pending,label)
            data['profit']['少数股东损益']=cent(minority);data['profit']['归属于母公司股东的净利润']=data['profit']['净利润']-cent(minority)
        details.append(dict(year=group.year,ready=not local,parent_profit=str(data['profit']['净利润']-cent(minority)),minority_profit=str(cent(minority)),parent_oci=str(rounded_parent_oci),minority_oci=str(rounded_minority_oci),segments=segment_results,pending=local,source_url=SOURCE))
    knownyears={payload.current.year}|({payload.comparative.year} if payload.comparative else set())
    if any(s.year not in knownyears for s in payload.ownership_periods):pending.append('分段存在本期/比较期以外的年度')
    if set(transactions)-used:pending.append('存在未与有效分段边界衔接的持股交易，不得静默忽略')
    return details
