"""财会〔2019〕16号非金融、一层同口径合并四表；完整事实驱动，禁止空值造零。"""
from collections import defaultdict
from decimal import Decimal
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import Field, model_validator

from .consolidated_reports import ConsolidationIn, Strict, consolidate, consolidation_template
from .enterprise_reports import GROUPS, INDEX, PL, FLOW, _balance, _profit
from .report_disclosures import _read

SOURCE='https://www.mof.gov.cn/zcsjtsgb/gfxwj/201909/t20190919_3583704.htm'
PDF_SOURCE='https://www.mof.gov.cn/zcsjtsgb/gfxwj/201909/P020200907399163049831.pdf'
ZERO=Decimal(0)
Amount=Decimal
CASH_ITEMS={item:(activity,sign) for activity,items in FLOW.items() for item,(sign,_) in items.items()}
EQ_COLUMNS=['实收资本（或股本）','其他权益工具-优先股','其他权益工具-永续债','其他权益工具-其他','资本公积','库存股','其他综合收益','专项储备','盈余公积','未分配利润','少数股东权益']
OPENING_KINDS=['会计政策变更','前期差错更正','其他期初调整']
CHANGE_KINDS=['综合收益总额','所有者投入和减少资本','利润分配','所有者权益内部结转','专项储备','其他变动']
OCI_NR=['重新计量设定受益计划变动额','权益法下不能转损益的其他综合收益','其他权益工具投资公允价值变动','企业自身信用风险公允价值变动','其他不能重分类项目']
OCI_R=['权益法下可转损益的其他综合收益','其他债权投资公允价值变动','金融资产重分类计入其他综合收益的金额','其他债权投资信用减值准备','现金流量套期储备','外币财务报表折算差额','其他可重分类项目']


class Evidence(Strict):
    source_ref:str=Field(min_length=1,max_length=500)
    complete:bool=False


class CashLine(Strict):
    item:str=Field(min_length=1,max_length=150)
    amount:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    source_ref:str=Field(min_length=1,max_length=500)


class EntityCash(Evidence):
    entity_id:str=Field(min_length=1,max_length=80)
    opening:Decimal=Field(max_digits=20,decimal_places=2)
    closing:Decimal=Field(max_digits=20,decimal_places=2)
    fx:Decimal=Field(max_digits=20,decimal_places=2)
    lines:list[CashLine]=Field(default_factory=list,max_length=1000)


class CashEliminationLine(Strict):
    entity_id:str=Field(min_length=1,max_length=80)
    item:str=Field(min_length=1,max_length=150)
    adjustment:Decimal=Field(lt=0,max_digits=20,decimal_places=2)


class CashElimination(Evidence):
    key:str=Field(min_length=1,max_length=80)
    lines:list[CashEliminationLine]=Field(min_length=2,max_length=100)


class CashPeriod(Evidence):
    entities:list[EntityCash]=Field(min_length=2,max_length=100)
    eliminations:list[CashElimination]=Field(default_factory=list,max_length=500)
    excluded_money:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    non_money_equivalents:Decimal=Field(ge=0,max_digits=20,decimal_places=2)
    # 核实内部现金往来已全部识别，与账务抵销相互独立。
    internal_flows_complete:bool=False


class OCI(Evidence):
    parent_nonreclassifiable:dict[str,Decimal]=Field(default_factory=dict)
    parent_reclassifiable:dict[str,Decimal]=Field(default_factory=dict)
    minority:Decimal=Field(max_digits=20,decimal_places=2)


class EPS(Evidence):
    applicable:bool
    ordinary_weighted_shares:Decimal|None=Field(default=None,gt=0,max_digits=24,decimal_places=6)
    preferred_dividends:Decimal|None=Field(default=None,ge=0,max_digits=20,decimal_places=2)
    potential_dilution:bool|None=None
    diluted_weighted_shares:Decimal|None=Field(default=None,gt=0,max_digits=24,decimal_places=6)
    dilution_profit_adjustment:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)


class ProfitFacts(Evidence):
    discontinued_profit:Decimal=Field(max_digits=20,decimal_places=2)
    line_details:dict[str,Decimal]=Field(default_factory=dict)
    oci:OCI|None=None
    eps:EPS|None=None


class EquityMovement(Evidence):
    kind:str=Field(min_length=1,max_length=100)
    cells:dict[str,Decimal]


class EquityPeriod(Evidence):
    # opening是上年年末；期初政策/差错调整单独列示，不覆盖比较期原数。
    opening:dict[str,Decimal]
    movements:list[EquityMovement]=Field(default_factory=list,max_length=1000)
    other_equity_split:dict[str,Decimal]|None=None


class StatementsIn(Strict):
    current:ConsolidationIn
    comparative:ConsolidationIn|None=None
    cash_current:CashPeriod|None=None
    cash_comparative:CashPeriod|None=None
    equity_current:EquityPeriod|None=None
    equity_comparative:EquityPeriod|None=None
    profit_current:ProfitFacts|None=None
    profit_comparative:ProfitFacts|None=None
    nonfinancial_group:bool=False
    # 保留2019格式适用年度，超出已核验年度不沿用旧格式。
    listing_status:Literal['unspecified','cross_listed','domestic_listed','nonlisted','early_adopter']='unspecified'


def _number(value):return None if value is None else str(value)


def map_statement_rows(rows,pending,label):
    """按已经核验的合并行归集，不构造或假定集团的控制结构。"""
    closing=defaultdict(Decimal);income=defaultdict(Decimal);sources=defaultdict(list)
    for row in rows:
        category,name=row['category'],row['account_name'];amount=Decimal(row['closing']);movement=Decimal(row['movement'])
        if name=='少数股东权益' and category=='equity':item='少数股东权益'
        elif category=='equity' and name in EQ_COLUMNS[1:4]:item='其他权益工具'
        else:
            item=INDEX.get((category,name))
            # 显式导入也可使用同类别的已核定报表项目名，不把未知名称归入“其他”。
            allowed=set(' '.join(v for k,v in GROUPS.items() if ('资产' in k and category=='asset') or ('负债' in k and category=='liability') or (k=='所有者权益' and category=='equity')).split())
            if not item and name in allowed:item=name
            if not item and category=='profit' and name in PL:item=name
        if not item:
            if amount or movement:pending.append(f'{label}：未映射科目{name}，不得直接编入其他项目')
            continue
        sources[item].extend(row['sources'])
        if category=='profit':income[item]+=movement;closing['未分配利润']+=amount
        else:closing[item]+=amount
    balance=_balance(closing)
    parent_equity=balance['所有者权益合计'];nci=-closing['少数股东权益']
    balance.update({'归属于母公司所有者权益合计':parent_equity,'少数股东权益':nci,'所有者权益合计':parent_equity+nci,
                    '负债和所有者权益总计':balance['负债合计']+parent_equity+nci})
    profit=_profit(income)
    profit['营业总收入']=profit['营业收入']
    profit['营业总成本']=sum((profit[k] for k in ('营业成本','税金及附加','销售费用','管理费用','研发费用','财务费用')),ZERO)
    return balance,profit,sources


def _period(payload,pending,label):
    data=consolidate(payload);pending.extend(f'{label}：{x}' for x in data['pending']+data['errors'])
    balance,profit,sources=map_statement_rows(data['rows'],pending,label)
    if any(not e.profit_movement_excludes_closing for e in payload.entities):
        pending.append(f'{label}：完整利润表须提供剔除结转的各损益科目发生额；仅有净利润不能还原营业收入及成本')
    minority=None if any(x['minority_profit'] is None for x in data['minority']) else sum((Decimal(x['minority_profit']) for x in data['minority']),ZERO)
    profit['少数股东损益']=minority
    profit['归属于母公司股东的净利润']=None if minority is None else profit['净利润']-minority
    declared=[]
    for entity in payload.entities:
        declared.append(entity.current_net_profit if entity.current_net_profit is not None and entity.net_profit_source.strip() else -sum((line.movement for line in entity.balances if line.category=='profit'),ZERO))
    adjustment=sum((line.debit-line.credit for elimination in payload.eliminations if elimination.key in data['applied_eliminations'] for line in elimination.lines if line.category=='profit'),ZERO)
    check_profit=profit['净利润']-(sum(declared,ZERO)-adjustment)
    if check_profit:pending.append(f'{label}：利润表与已核验净利润及抵销不符{check_profit}')
    bs_check=balance['资产总计']-balance['负债和所有者权益总计']
    if bs_check:pending.append(f'{label}：合并资产负债表不平{bs_check}')
    return dict(consolidation=data,balance=balance,profit=profit,sources=sources,checks={'资产负债差额':bs_check,'利润表与单体净利润及抵销差额':check_profit})


def _profit_facts(data,facts,pending,label):
    profit=data['profit'];extra={key:None for key in OCI_NR+OCI_R+['不能重分类进损益的其他综合收益','将重分类进损益的其他综合收益']}
    if facts is None or not facts.complete:
        pending.append(f'{label}：须提供持续/终止经营、OCI及每股收益适用事实和来源')
    extra['终止经营净利润']=facts.discontinued_profit if facts and facts.complete else None
    extra['持续经营净利润']=profit['净利润']-extra['终止经营净利润'] if extra['终止经营净利润'] is not None else None
    oci=facts.oci if facts and facts.complete else None
    parent_oci=minority_oci=None
    if oci and oci.complete:
        if set(oci.parent_nonreclassifiable)-set(OCI_NR) or set(oci.parent_reclassifiable)-set(OCI_R):pending.append(f'{label}：OCI分类不在已支持目录')
        else:
            parent_oci=sum(oci.parent_nonreclassifiable.values(),ZERO)+sum(oci.parent_reclassifiable.values(),ZERO);minority_oci=oci.minority
            extra['不能重分类进损益的其他综合收益']=sum(oci.parent_nonreclassifiable.values(),ZERO)
            extra['将重分类进损益的其他综合收益']=sum(oci.parent_reclassifiable.values(),ZERO)
            extra.update({key:oci.parent_nonreclassifiable.get(key,ZERO) for key in OCI_NR})
            extra.update({key:oci.parent_reclassifiable.get(key,ZERO) for key in OCI_R})
    else:pending.append(f'{label}：OCI构成及母公司/少数股东归属待核实；不默认为零')
    extra['归属于母公司所有者的其他综合收益税后净额']=parent_oci
    extra['归属于少数股东的其他综合收益税后净额']=minority_oci
    extra['其他综合收益的税后净额']=None if parent_oci is None else parent_oci+minority_oci
    extra['综合收益总额']=None if parent_oci is None else profit['净利润']+parent_oci+minority_oci
    extra['归属于母公司所有者的综合收益总额']=None if parent_oci is None or profit['归属于母公司股东的净利润'] is None else profit['归属于母公司股东的净利润']+parent_oci
    extra['归属于少数股东的综合收益总额']=None if minority_oci is None or profit['少数股东损益'] is None else profit['少数股东损益']+minority_oci
    eps=facts.eps if facts and facts.complete else None
    extra.update({'基本每股收益':None,'稀释每股收益':None})
    if eps is None or not eps.complete:pending.append(f'{label}：每股收益适用性及股数、分子来源待核实')
    elif eps.applicable:
        if eps.ordinary_weighted_shares is None or eps.preferred_dividends is None or eps.potential_dilution is None or profit['归属于母公司股东的净利润'] is None:
            pending.append(f'{label}：每股收益缺少加权股数、优先股股利或稀释性事实')
        else:
            numerator=profit['归属于母公司股东的净利润']-eps.preferred_dividends
            basic=numerator/eps.ordinary_weighted_shares;extra['基本每股收益']=basic
            if not eps.potential_dilution:extra['稀释每股收益']=basic
            elif eps.diluted_weighted_shares is None or eps.dilution_profit_adjustment is None:pending.append(f'{label}：稀释每股收益缺少分子调整与稀释股数')
            elif eps.diluted_weighted_shares<eps.ordinary_weighted_shares:pending.append(f'{label}：稀释股数不得少于基本加权股数')
            else:extra['稀释每股收益']=min(basic,(numerator+eps.dilution_profit_adjustment)/eps.diluted_weighted_shares)
    for parent,details in [('财务费用',['其中：利息费用','其中：利息收入']),('投资收益',['对联营企业和合营企业投资收益','以摊余成本计量的金融资产终止确认收益'])]:
        for key in details:
            if facts and facts.complete and key in facts.line_details:extra[key]=facts.line_details[key]
            elif profit[parent]:
                extra[key]=None;pending.append(f'{label}：{key}缺少已核验明细')
            else:extra[key]=ZERO
    profit.update(extra)


def _cash(payload,data,facts,pending,label):
    blank_keys=[*CASH_ITEMS,*[group+tail for group in FLOW for tail in ('活动流入小计','活动流出小计','活动产生的现金流量净额')],'汇率变动对现金及现金等价物的影响','现金及现金等价物净增加额','期初现金及现金等价物余额','期末现金及现金等价物余额']
    values={item:None for item in blank_keys};sources=defaultdict(list)
    if facts is None or not facts.complete:
        pending.append(f'{label}：缺少完整逐主体现金流、现金范围及内部抵销来源');return values,{},sources
    ids={e.entity_id for e in payload.entities};seen=[e.entity_id for e in facts.entities]
    if set(seen)!=ids or len(seen)!=len(set(seen)):
        pending.append(f'{label}：现金流主体范围与合并范围不一致或重复');return values,{},sources
    values=defaultdict(Decimal);opening=closing=fx=ZERO;remaining=defaultdict(Decimal)
    for entity in facts.entities:
        if not entity.complete:pending.append(f'{label}：主体{entity.entity_id}现金流未核实完整')
        net=ZERO
        for line in entity.lines:
            if line.item not in CASH_ITEMS:pending.append(f'{label}：未知现金流分类{line.item}');continue
            values[line.item]+=line.amount;remaining[(entity.entity_id,line.item)]+=line.amount
            net+=line.amount*CASH_ITEMS[line.item][1];sources[line.item].append(dict(entity_id=entity.entity_id,source_ref=line.source_ref))
        if net+entity.fx!=entity.closing-entity.opening:pending.append(f'{label}：主体{entity.entity_id}现金流与现金首尾不符')
        opening+=entity.opening;closing+=entity.closing;fx+=entity.fx
    keys=[e.key for e in facts.eliminations]
    if len(keys)!=len(set(keys)):pending.append(f'{label}：现金流抵销批次重复')
    for elimination in facts.eliminations:
        deltas=defaultdict(Decimal);net=ZERO;invalid=not elimination.complete
        for line in elimination.lines:
            if line.entity_id not in ids or line.item not in CASH_ITEMS:invalid=True;continue
            deltas[(line.entity_id,line.item)]+=line.adjustment;net+=line.adjustment*CASH_ITEMS[line.item][1]
        if net or len({key[0] for key in deltas})<2:invalid=True
        if any(remaining[key]+amount<0 for key,amount in deltas.items()):invalid=True
        if invalid:pending.append(f'{label}：现金抵销{elimination.key}未应用，须同组内部流入流出相抵、来源完整且不超额');continue
        for key,amount in deltas.items():
            remaining[key]+=amount;values[key[1]]+=amount;sources[key[1]].append(dict(entity_id=key[0],elimination=elimination.key,source_ref=elimination.source_ref))
    if not facts.internal_flows_complete:pending.append(f'{label}：内部现金流尚未确认全部抵销')
    for group,items in FLOW.items():
        for sign,word in [(1,'流入'),(-1,'流出')]:values[group+'活动'+word+'小计']=sum((values[k] for k,(s,_) in items.items() if s==sign),ZERO)
        values[group+'活动产生的现金流量净额']=sum((values[k]*s for k,(s,_) in items.items()),ZERO)
    net=sum((values[group+'活动产生的现金流量净额'] for group in FLOW),ZERO)
    values.update({'汇率变动对现金及现金等价物的影响':fx,'现金及现金等价物净增加额':net+fx,'期初现金及现金等价物余额':opening,'期末现金及现金等价物余额':closing})
    checks={'现金首尾勾稽差额':opening+net+fx-closing,'现金范围与货币资金调节差额':data['balance']['货币资金']-facts.excluded_money+facts.non_money_equivalents-closing}
    for name,value in checks.items():
        if value:pending.append(f'{label}：{name}{value}')
    return values,checks,sources


def _eq_closing(data,facts,pending,label):
    bs=data['balance'];values={c:bs.get(c,ZERO) for c in EQ_COLUMNS};other=bs['其他权益工具']
    if other:
        split=facts.other_equity_split if facts else None
        if split is None or set(split)!=set(EQ_COLUMNS[1:4]) or sum(split.values(),ZERO)!=other:
            pending.append(f'{label}：其他权益工具须分优先股、永续债、其他并与总账勾稽')
            for c in EQ_COLUMNS[1:4]:values[c]=None
        else:values.update(split)
    return values


def _eq_total(cells):
    if any(v is None for v in cells.values()):return None
    return sum((v*(-1 if k=='库存股' else 1) for k,v in cells.items()),ZERO)


def _equity(data,facts,comparative,pending,label):
    closing=_eq_closing(data,facts,pending,label);result=[];checks={}
    def add(item,cells,source=None):
        result.append(dict(item=item,cells={**{k:_number(v) for k,v in cells.items()},'所有者权益合计':_number(_eq_total(cells))},source_ref=source))
    unknown={c:None for c in EQ_COLUMNS}
    if facts is None or not facts.complete or set(facts.opening)!=set(EQ_COLUMNS):
        pending.append(f'{label}：缺少完整权益期初列及变动事项来源')
        add('上年年末余额',unknown);add('本年年初余额',unknown);add('本年增减变动金额',unknown);add('本年年末余额',closing);return result,checks
    add('上年年末余额',facts.opening,facts.source_ref);initial=dict(facts.opening);changes={kind:{c:ZERO for c in EQ_COLUMNS} for kind in OPENING_KINDS+CHANGE_KINDS}
    for movement in facts.movements:
        if movement.kind not in changes or set(movement.cells)-set(EQ_COLUMNS) or not movement.complete:
            pending.append(f'{label}：未知/未核实权益变动分类或列{movement.kind}');continue
        for column,value in movement.cells.items():changes[movement.kind][column]+=value
    for kind in OPENING_KINDS:
        add(kind,changes[kind]);initial={c:initial[c]+changes[kind][c] for c in EQ_COLUMNS}
    add('本年年初余额',initial)
    movement_total={c:sum((changes[k][c] for k in CHANGE_KINDS),ZERO) for c in EQ_COLUMNS};add('本年增减变动金额',movement_total)
    for kind in CHANGE_KINDS:add(kind,changes[kind])
    add('本年年末余额',closing)
    for column in EQ_COLUMNS:
        if closing[column] is not None:
            delta=initial[column]+movement_total[column]-closing[column];checks[column+'变动差额']=delta
            if delta:pending.append(f'{label}：权益{column}期初加变动不等于期末，差额{delta}')
    if comparative is not None:
        prior=_eq_closing(comparative,None,[],label)
        # 其他权益工具拆分在比较期专门核验；总额单独核对避免缺拆分误当零。
        for column in EQ_COLUMNS:
            if prior[column] is not None and facts.opening[column]!=prior[column]:pending.append(f'{label}：权益期初{column}与比较期期末不一致')
    comprehensive=data['profit'].get('综合收益总额')
    if comprehensive is not None:
        delta=_eq_total(changes['综合收益总额'])-comprehensive;checks['权益综合收益与利润表差额']=delta
        if delta:pending.append(f'{label}：权益综合收益与合并利润表不符{delta}')
        parent_net=data['profit'].get('归属于母公司股东的净利润');minority_net=data['profit'].get('归属于少数股东的综合收益总额')
        if parent_net is not None and changes['综合收益总额']['未分配利润']!=parent_net:pending.append(f'{label}：综合收益行母公司未分配利润与归母净利润不符')
        parent_oci=data['profit'].get('归属于母公司所有者的其他综合收益税后净额')
        if parent_oci is not None and changes['综合收益总额']['其他综合收益']!=parent_oci:pending.append(f'{label}：综合收益行OCI与归母OCI不符')
        if minority_net is not None and changes['综合收益总额']['少数股东权益']!=minority_net:pending.append(f'{label}：综合收益行少数权益与少数综合收益不符')
    return result,checks


def build_statements(payload:StatementsIn):
    pending=[];current=_period(payload.current,pending,'本期');previous=None
    year=current['consolidation']['year']
    if not payload.nonfinancial_group:pending.append('须确认集团全部业务为当前支持的非金融范围，金融保险混合集团应使用行业专项格式')
    if not 2019<=year<=2026 or payload.listing_status=='early_adopter':pending.append('当前核验仅支持2019—2026非金融合并格式，后续年度/提前执行新列报准则需重新适配')
    if payload.comparative is None:pending.append('缺少比较期完整合并数据，比较栏保留空值')
    else:
        previous=_period(payload.comparative,pending,'比较期')
        if previous['consolidation']['year']!=year-1:pending.append('比较期必须为上一个会计年度')
        if previous['consolidation']['currency']!=current['consolidation']['currency']:pending.append('比较期币种与本期不一致')
        if {e.entity_id:e.ownership for e in payload.current.entities}!={e.entity_id:e.ownership for e in payload.comparative.entities}:pending.append('本期与比较期范围或持股发生变化，须专门处理取得/处置控制权和少数权益变动，不在当前恒定范围支持内')
    _profit_facts(current,payload.profit_current,pending,'本期')
    if previous:_profit_facts(previous,payload.profit_comparative,pending,'比较期')
    cash,cash_checks,cash_sources=_cash(payload.current,current,payload.cash_current,pending,'本期')
    prior_cash={};prior_cash_checks={}
    if previous:prior_cash,prior_cash_checks,_=_cash(payload.comparative,previous,payload.cash_comparative,pending,'比较期')
    if previous and payload.cash_current and payload.cash_comparative:
        if sum((x.opening for x in payload.cash_current.entities),ZERO)!=sum((x.closing for x in payload.cash_comparative.entities),ZERO):pending.append('本期现金期初与比较期期末不一致')
    equity,eq_checks=_equity(current,payload.equity_current,previous,pending,'本期');prior_equity=[];prior_eq_checks={}
    if previous:prior_equity,prior_eq_checks=_equity(previous,payload.equity_comparative,None,pending,'比较期')
    def sheet(title,values,old,sources):
        return dict(title=title,rows=[dict(item=k,current=_number(v),previous=_number(old.get(k)),sources=sources.get(k,[]),formula='合并试算及证据确认后的同口径金额；借贷方向按项目列报',source_url=PDF_SOURCE) for k,v in values.items()])
    sheets=[sheet('合并资产负债表',current['balance'],previous['balance'] if previous else {},current['sources']),sheet('合并利润表',current['profit'],previous['profit'] if previous else {},current['sources']),sheet('合并现金流量表',cash,prior_cash,cash_sources)]
    prior_eq_by_name={r['item']:r for r in prior_equity}
    for row in equity:row['previous_cells']=prior_eq_by_name.get(row['item'],{}).get('cells',{c:None for c in [*EQ_COLUMNS,'所有者权益合计']})
    sheets.append(dict(title='合并所有者权益变动表',columns=[*EQ_COLUMNS,'所有者权益合计'],rows=equity))
    checks={}
    for label,items in [('本期',current['checks']),('比较期',previous['checks'] if previous else {}),('本期现金',cash_checks),('比较期现金',prior_cash_checks),('本期权益',eq_checks),('比较期权益',prior_eq_checks)]:
        checks.update({label+'-'+k:str(v) for k,v in items.items()})
    return dict(year=year,company=current['consolidation']['parent'],currency=current['consolidation']['currency'],format='财会〔2019〕16号非金融合并四表',sheets=sheets,checks=checks,pending=sorted(set(pending)),statements_ready=not pending,filing_ready=False,review_only=True,
        source_url=SOURCE,pdf_source=PDF_SOURCE,
        limitations=['仅限母公司直接控制的一层、同准则同币种同年度、已核验取得控制和政策调整的非金融集团','报表金额核对条件具备不等于完整法定附注、审计或财务负责人已签收','本请求不抓取其他租户数据，不修改单体账及已过账凭证'])


def statements_workbook(data):
    book=Workbook();cover=book.active;cover.title='范围与勾稽'
    for row in [('企业',data['company']),('年度',data['year']),('格式',data['format']),('数值条件具备',str(data['statements_ready'])),('法定报送验收','未完成，不得视为专业签收'),('原文',data['pdf_source'])]:cover.append(row)
    for key,value in data['checks'].items():cover.append((key,value))
    for text in data['pending']+data['limitations']:cover.append(('待核对/范围',text))
    for sheet in data['sheets']:
        ws=book.create_sheet(sheet['title'])
        if 'columns' in sheet:
            ws.append(['项目',*['本期-'+c for c in sheet['columns']],*['比较期-'+c for c in sheet['columns']]])
            for row in sheet['rows']:ws.append([row['item'],*[Decimal(row['cells'][c]) if row['cells'].get(c) is not None else None for c in sheet['columns']],*[Decimal(row['previous_cells'][c]) if row['previous_cells'].get(c) is not None else None for c in sheet['columns']]])
        else:
            ws.append(['项目','本期/期末','比较期','取数说明','来源'])
            for row in sheet['rows']:ws.append([row['item'],Decimal(row['current']) if row['current'] is not None else None,Decimal(row['previous']) if row['previous'] is not None else None,row['formula'],str(row['sources'])])
    for ws in book:
        for cells in ws:
            for cell in cells:
                if isinstance(cell.value,str):cell.data_type='s'
    output=BytesIO();book.save(output);return output.getvalue()


router=APIRouter(prefix='/api/reports/consolidation/statements',tags=['consolidated-statements'],dependencies=[Depends(_read)])


@router.post('/preview')
def preview_statements(payload:StatementsIn):return build_statements(payload)


@router.post('/export-excel')
def export_statements(payload:StatementsIn):
    return StreamingResponse(iter([statements_workbook(build_statements(payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="consolidated-statements-review.xlsx"'})


@router.get('/template')
def statements_template():
    current=consolidation_template()['example'];import copy
    previous=copy.deepcopy(current)
    for entity in previous['entities']:entity['year']=2025
    facts=dict(source_ref='合成已核验事实：无终止经营、OCI或EPS义务',complete=True,discontinued_profit='0',oci=dict(source_ref='合成OCI核验',complete=True,parent_nonreclassifiable={},parent_reclassifiable={},minority='0'),eps=dict(source_ref='合成非适用EPS',complete=True,applicable=False))
    cash=dict(source_ref='合成现金范围核验',complete=True,internal_flows_complete=True,excluded_money='0',non_money_equivalents='0',entities=[dict(entity_id='DEMO-P',source_ref='合成母公司现金源',complete=True,opening='1200',closing='1200',fx='0',lines=[]),dict(entity_id='DEMO-S',source_ref='合成子公司现金源',complete=True,opening='1000',closing='1000',fx='0',lines=[])])
    opening={c:'0' for c in EQ_COLUMNS};opening['实收资本（或股本）']='2000';opening['少数股东权益']='200'
    equity=dict(source_ref='合成权益完整核验',complete=True,opening=opening,movements=[])
    example=dict(current=current,comparative=previous,nonfinancial_group=True,cash_current=cash,cash_comparative=copy.deepcopy(cash),equity_current=equity,equity_comparative=copy.deepcopy(equity),profit_current=facts,profit_comparative=copy.deepcopy(facts))
    return dict(synthetic=True,title='非金融一层合并四表输入模板',notice='全为合成数据，仅演示完整输入；不自动读取其他企业账套，不代替财务签收。上传前请用真实已核定来源替换。',example=example,
        fields={'current/comparative':'本期及比较期显式单体试算及账务抵销；比较期须为上一年度','cash_current/cash_comparative':'逐主体现金流与现金范围来源；抵销调整按原项目正负填，内部流入流出净额须相抵','equity_current/equity_comparative':'上年年末各列、期初调整、本期变动事项；每项留来源且须勾稽期末','profit_current/profit_comparative':'持续经营、终止经营、OCI归属及EPS事实，未知保留空，不填造零','complete':'仅据已核实完整来源确认，不能以勾选代替业务证据'},source_url=SOURCE,pdf_source=PDF_SOURCE)
