"""显式导入同口径单体试算与证据的合并工作底稿，不跨租户读取，不改原账。"""
from collections import defaultdict
from decimal import Decimal
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .report_disclosures import _read

SOURCE='https://www.mof.gov.cn/gkml/caizhengwengao/wg2014/wg201405/201412/t20141217_1168564.htm'
FORMAT_SOURCE='https://www.mof.gov.cn/gkml/caizhengwengao/wg201901/2019wg03/201907/t20190709_3293037.htm'
ZERO=Decimal(0)
Category=Literal['asset','liability','equity','profit','cost']


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)


class TrialLine(Strict):
    account_name:str=Field(min_length=1,max_length=100)
    category:Category
    closing:Decimal=Field(max_digits=20,decimal_places=2)
    movement:Decimal=Field(default=Decimal(0),max_digits=20,decimal_places=2)
    source_ref:str=Field(min_length=1,max_length=300)


class Control(Strict):
    power:bool
    variable_returns:bool
    ability_to_affect_returns:bool
    basis:str=Field(min_length=1,max_length=2000)


class Entity(Strict):
    entity_id:str=Field(min_length=1,max_length=80)
    name:str=Field(min_length=1,max_length=200)
    year:int=Field(ge=2019,le=2100)
    currency:str=Field(min_length=1,max_length=20)
    standard:Literal['企业会计准则']
    policy_id:str=Field(min_length=1,max_length=100)
    ownership:Decimal=Field(ge=0,le=1,max_digits=10,decimal_places=8)
    control:Control|None=None
    balances:list[TrialLine]=Field(min_length=1,max_length=2000)
    acquisition_reviewed:bool=False
    profit_movement_excludes_closing:bool=False
    current_net_profit:Decimal|None=Field(default=None,max_digits=20,decimal_places=2)
    net_profit_source:str=Field(default='',max_length=300)

    @model_validator(mode='after')
    def unique_accounts(self):
        if len({x.account_name for x in self.balances})!=len(self.balances):raise ValueError('单体科目名称重复，请先按语义合并或明确明细')
        return self


class EliminationLine(Strict):
    entity_id:str=Field(min_length=1,max_length=80)
    account_name:str=Field(min_length=1,max_length=100)
    category:Category
    debit:Decimal=Field(default=Decimal(0),ge=0,max_digits=20,decimal_places=2)
    credit:Decimal=Field(default=Decimal(0),ge=0,max_digits=20,decimal_places=2)

    @model_validator(mode='after')
    def one_side(self):
        if not ((self.debit>0) != (self.credit>0)):raise ValueError('抵销每行必须且只能填写一个正数方向')
        return self


class Elimination(Strict):
    key:str=Field(min_length=1,max_length=80)
    kind:Literal['internal_balance','internal_sales','investment_equity','other']
    basis:str=Field(min_length=1,max_length=2000)
    evidence_refs:list[str]=Field(min_length=1,max_length=100)
    lines:list[EliminationLine]=Field(min_length=2,max_length=100)
    tax_reviewed:bool=False


class ConsolidationIn(Strict):
    parent_id:str=Field(min_length=1,max_length=80)
    entities:list[Entity]=Field(min_length=2,max_length=100)
    eliminations:list[Elimination]=Field(default_factory=list,max_length=500)
    scope_complete:bool=False
    source_data_complete:bool=False
    # 复杂合并事项不根据持股比例猜测会计处理。
    complex_acquisition:bool=False
    foreign_currency_translation:bool=False
    scope_basis:str=Field(default='',max_length=2000)

    @model_validator(mode='after')
    def unique_ids(self):
        ids=[x.entity_id for x in self.entities]
        if len(ids)!=len(set(ids)) or self.parent_id not in ids:raise ValueError('主体ID须唯一且含母公司')
        keys=[x.key for x in self.eliminations]
        if len(keys)!=len(set(keys)):raise ValueError('抵销批次号重复')
        return self


def consolidate(payload:ConsolidationIn):
    entities={x.entity_id:x for x in payload.entities};parent=entities[payload.parent_id]
    pending=[];errors=[];combined=defaultdict(lambda:[ZERO,ZERO]);by_entity={};sources=defaultdict(list);remaining={}
    if not payload.scope_complete or not payload.scope_basis.strip():pending.append('须确认控制范围完整并保留控制判断依据，持股比例不能单独代替控制')
    if not payload.source_data_complete:pending.append('须核实全部单体数据及比较期完整性')
    if payload.complex_acquisition:pending.append('复杂取得/处置控制权、同一控制及购买价分摊尚需专门调整，不在当前一层合并范围')
    if payload.foreign_currency_translation:pending.append('外币折算及折算差额须先完成并核验，本底稿不推断汇率')
    if parent.ownership!=1:errors.append('母公司自身持有比例须为1')
    for entity in payload.entities:
        if (entity.year,entity.currency,entity.policy_id)!=(parent.year,parent.currency,parent.policy_id):
            errors.append(f'{entity.name}与母公司期间、币种或会计政策不一致，先完成转换再合并')
        if entity.entity_id!=parent.entity_id:
            control=entity.control
            if not control or not (control.power and control.variable_returns and control.ability_to_affect_returns):
                errors.append(f'{entity.name}缺少完整控制证据，不得仅因持股比例纳入合并')
            if not entity.acquisition_reviewed:pending.append(f'{entity.name}取得控制权日期、购买价分摊及期初调整尚未核验')
        accounts={x.account_name:x for x in entity.balances};by_entity[entity.entity_id]=accounts
        for x in entity.balances:remaining[(entity.entity_id,x.account_name)]=x.closing
        closing=sum((x.closing for x in entity.balances),ZERO)
        if closing:errors.append(f'{entity.name}单体试算不平衡：{closing}')
        if entity.current_net_profit is not None and entity.profit_movement_excludes_closing:
            derived=-sum((x.movement for x in entity.balances if x.category=='profit'),ZERO)
            if derived!=entity.current_net_profit:errors.append(f'{entity.name}净利润来源与已确认剔除结转的损益发生额不一致')
        for line in entity.balances:
            key=(line.category,line.account_name);combined[key][0]+=line.closing;combined[key][1]+=line.movement
            sources[key].append(dict(entity_id=entity.entity_id,source_ref=line.source_ref,closing=str(line.closing),movement=str(line.movement)))
    adjustments=defaultdict(lambda:[ZERO,ZERO]);accepted=[];seen_investments=set()
    for elimination in payload.eliminations:
        invalid=[]
        if not all(ref.strip() for ref in elimination.evidence_refs):invalid.append('来源证据编号不能为空')
        if sum((x.debit-x.credit for x in elimination.lines),ZERO):invalid.append('抵销借贷不平衡')
        line_entities={x.entity_id for x in elimination.lines}
        if len(line_entities)<2:invalid.append('抵销须标明至少两个内部主体')
        for line in elimination.lines:
            account=by_entity.get(line.entity_id,{}).get(line.account_name)
            nci=line.account_name=='少数股东权益' and line.category=='equity' and elimination.kind=='investment_equity'
            if line.entity_id not in entities or (not account and not nci):invalid.append('抵销主体或科目不在输入来源中')
            elif account and account.category!=line.category:invalid.append('抵销科目类别与单体来源不一致')
        if elimination.kind=='internal_balance':
            batch_delta=defaultdict(Decimal)
            for line in elimination.lines:
                if line.category not in {'asset','liability'}:invalid.append('内部往来仅接受资产负债来源科目')
                batch_delta[(line.entity_id,line.account_name)]+=line.debit-line.credit
            for key,delta in batch_delta.items():
                balance=remaining.get(key,ZERO)
                if balance*delta>=0 or abs(delta)>abs(balance):
                    invalid.append('内部往来抵销超出来源余额、方向不反向或科目非往来资产负债')
        if invalid:
            errors.append(f'抵销{elimination.key}未应用：'+ '；'.join(sorted(set(invalid))));continue
        if elimination.kind=='internal_sales' and not elimination.tax_reviewed:pending.append(f'内部交易{elimination.key}须核对未实现利润、递延所得税及归属方')
        if elimination.kind=='investment_equity':seen_investments.update(line_entities-{payload.parent_id})
        for line in elimination.lines:
            key=(line.category,line.account_name);delta=line.debit-line.credit;combined[key][0]+=delta
            remaining[(line.entity_id,line.account_name)]=remaining.get((line.entity_id,line.account_name),ZERO)+delta
            # 本期利润抵销影响当期发生额；余额项目不当作当期收益。
            if line.category=='profit':combined[key][1]+=delta
            if elimination.kind!='investment_equity':
                adjustments[line.entity_id][0]+=delta if line.category=='equity' else ZERO
                adjustments[line.entity_id][1]+=delta if line.category=='profit' else ZERO
            sources[key].append(dict(entity_id=line.entity_id,elimination=elimination.key,basis=elimination.basis,evidence_refs=elimination.evidence_refs,closing=str(delta)))
        accepted.append(elimination.key)
    minority=[]
    for entity in payload.entities:
        if entity.entity_id==parent.entity_id:continue
        if entity.entity_id not in seen_investments:pending.append(f'{entity.name}尚无经核验的投资与权益抵销')
        share=Decimal(1)-entity.ownership
        equity=-sum((x.closing for x in entity.balances if x.category=='equity'),ZERO)-adjustments[entity.entity_id][0]
        profit=None
        if entity.current_net_profit is not None and entity.net_profit_source.strip():
            profit=entity.current_net_profit-adjustments[entity.entity_id][1]
        elif entity.profit_movement_excludes_closing:
            profit=-sum((x.movement for x in entity.balances if x.category=='profit'),ZERO)-adjustments[entity.entity_id][1]
        else:pending.append(f'{entity.name}须提供已核验净利润及来源，或确认损益发生额已剔除结转，不能以结转后的零额测算少数损益')
        retained_profit=-sum((x.closing for x in entity.balances if x.category=='profit'),ZERO)-adjustments[entity.entity_id][1]
        minority.append(dict(entity_id=entity.entity_id,ownership=str(entity.ownership),minority_ratio=str(share),closing_net_assets=str(equity+retained_profit),minority_equity=str((equity+retained_profit)*share),minority_profit=str(profit*share) if profit is not None else None,formula='调整后的子公司净资产/当期净利润×非控制权益比例；本底稿仅支持母公司直接持有的一层结构'))
    expected_nci=sum((Decimal(x['minority_equity']) for x in minority),ZERO)
    recorded_nci=-combined[('equity','少数股东权益')][0]
    if abs(expected_nci-recorded_nci)>Decimal('.01'):pending.append(f'少数股东权益抵销记录{recorded_nci}与测算{expected_nci}不符')
    rows=[dict(category=k[0],account_name=k[1],closing=str(v[0]),movement=str(v[1]),sources=sources[k]) for k,v in sorted(combined.items())]
    check=sum((v[0] for v in combined.values()),ZERO)
    return dict(year=parent.year,parent=parent.name,currency=parent.currency,rows=rows,minority=minority,applied_eliminations=accepted,pending=sorted(set(pending)),errors=errors,
        checks={'合并试算借贷差额':str(check),'少数股东权益差额':str(recorded_nci-expected_nci)},
        worksheet_ready=not errors and not pending and not check,filing_ready=False,review_only=True,
        source_url=SOURCE,format_source=FORMAT_SOURCE,
        limitations=['仅合并工作底稿，不替代合并四表和完整附注','输入单体资料仅在本请求计算，不读取其他租户，不写回任何原账','目前支持同准则同币种同年度、母公司直接控制的一层结构；现金流抵销、政策转换和复杂合并事项须另外核验'])


def consolidation_workbook(data):
    book=Workbook();ws=book.active;ws.title='合并试算底稿'
    ws.append(['科目类别','科目','期末借正贷负','本期借正贷负','来源'])
    for row in data['rows']:ws.append([row['category'],row['account_name'],row['closing'],row['movement'],str(row['sources'])])
    nci=book.create_sheet('少数股东权益');nci.append(['主体','少数权益','少数损益','公式'])
    for row in data['minority']:nci.append([row['entity_id'],row['minority_equity'],row['minority_profit'],row['formula']])
    check=book.create_sheet('适用范围与例外');check.append(['状态','合并工作底稿，未完成法定报送验收']);check.append(['准则',data['source_url']])
    for kind in ('pending','errors','limitations'):
        for message in data[kind]:check.append([kind,message])
    for ws in book:
        for cells in ws:
            for cell in cells:
                if isinstance(cell.value,str):cell.data_type='s'
    result=BytesIO();book.save(result);return result.getvalue()


router=APIRouter(prefix='/api/reports/consolidation',tags=['consolidation'],dependencies=[Depends(_read)])


@router.get('/template')
def consolidation_template():
    def line(name,category,closing):return dict(account_name=name,category=category,closing=str(closing),movement='0',source_ref='合成试算来源-示例')
    common=dict(year=2026,currency='CNY',standard='企业会计准则',policy_id='合成政策2026',acquisition_reviewed=True,profit_movement_excludes_closing=True)
    example=dict(parent_id='DEMO-P',scope_complete=True,source_data_complete=True,scope_basis='仅合成示例：已核验控制协议',entities=[
        dict(**common,entity_id='DEMO-P',name='合成母公司',ownership='1',balances=[line('银行存款','asset','1200'),line('长期股权投资','asset','800'),line('实收资本','equity','-2000')]),
        dict(**common,entity_id='DEMO-S',name='合成子公司',ownership='0.8',control=dict(power=True,variable_returns=True,ability_to_affect_returns=True,basis='仅合成：控制权协议'),balances=[line('银行存款','asset','1000'),line('实收资本','equity','-1000')])],eliminations=[
        dict(key='DEMO-INV',kind='investment_equity',basis='仅合成：购买日净资产和投资成本',evidence_refs=['DEMO-AGREEMENT'],tax_reviewed=False,lines=[
            dict(entity_id='DEMO-S',account_name='实收资本',category='equity',debit='1000',credit='0'),dict(entity_id='DEMO-P',account_name='长期股权投资',category='asset',debit='0',credit='800'),dict(entity_id='DEMO-P',account_name='少数股东权益',category='equity',debit='0',credit='200')])])
    return dict(title='合并工作底稿导入模板',synthetic=True,notice='全部为合成示例，不得作为真实账套报送；删除示例并填写已核定单体来源和控制证据。系统不会抓取其他账套。',
        fields={'parent_id':'母公司唯一标识','entities':'每个主体的同年度、同币种、同政策试算及来源','control':'权力、可变回报、影响回报能力三要素及证据','ownership':'母公司直接持有的比例，0到1；不等于是否控制','closing':'期末试算：借方正数、贷方负数','movement':'本期发生净额：借方正数、贷方负数','profit_movement_excludes_closing':'仅经核验剔除结转后才能确认true；否则须提供current_net_profit与net_profit_source','source_ref':'导出批次或已核实来源编号','eliminations':'单独抵销分录，不写原账；每批次须借贷相等并附证据','scope_complete':'核实全部受控主体均纳入，不以多数股权代替控制判断','source_data_complete':'完整性确认，不能用空数据冒充完整','acquisition_reviewed':'核实取得控制权时点及期初/购买价调整','tax_reviewed':'内部销售须核对递延所得税与利润归属'},
        example=example,response_fields={'rows':'科目合并净额及逐项来源','minority':'少数权益和损益计算','pending':'须补充核验事项','errors':'不能使用的输入或抵销','checks':'试算与少数权益差额','worksheet_ready':'当前有限工作底稿核验条件具备','filing_ready':'始终false；不表示法定报表已验收'},source_url=SOURCE)


@router.post('/preview')
def preview_consolidation(payload:ConsolidationIn):return consolidate(payload)


@router.post('/export-excel')
def export_consolidation(payload:ConsolidationIn):
    return StreamingResponse(iter([consolidation_workbook(consolidate(payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="consolidation-review.xlsx"'})
