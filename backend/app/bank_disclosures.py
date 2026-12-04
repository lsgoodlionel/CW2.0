"""公开附22/23核心第三支柱表，原行次、分档/期间及账簿桥接；不是G01/G4。"""
import calendar,json
from copy import deepcopy
from datetime import date
from decimal import Decimal,localcontext
from io import BytesIO
from pathlib import Path
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel,ConfigDict,Field,model_validator
from sqlalchemy import select
from . import models
from .database import get_db
from .financial_rules import _tenant
from .report_disclosures import _read
from .regulatory_workpapers import _ledger

VERSION='2026.12.4-bank-disclosures-1'
CATALOG=json.loads(Path(__file__).with_name('bank_disclosure_catalog.json').read_text())
Z=Decimal(0);O=Decimal(1)
SOURCE='https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1134197'
IMPLEMENTATION='https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1134198'
AUX_LABELS={'operational_rwa':'第三档操作风险加权资产','foreign_claims':'境外债权余额','foreign_liabilities':'境外债务余额','net_asset_adjustment':'除已分拆资本工具外净资产至扣除前核心一级资本的审慎调整净额','tier2_in_equity':'已计入财务净资产的二级/其他资本工具','leverage_exposure':'含临时豁免的调整后表内外资产余额','leverage_no_exemption':'不考虑临时豁免的调整后表内外资产余额','leverage_daily':'含豁免并采用季度证券融资日均的调整余额','leverage_daily_no_exemption':'不含豁免并采用证券融资日均的调整余额','hqla':'合格优质流动性资产（适用口径）','net_outflow':'现金净流出量（适用口径）','stable_available':'可用稳定资金','stable_required':'所需稳定资金','liquid_assets':'流动性资产','liquid_liabilities':'流动性负债','weighted_funding':'加权资金来源','weighted_application':'加权资金运用','short_outflow':'短期现金净流出','cet1_addon_pct':'经核定核心一级第二支柱/个别附加要求（百分点）','tier1_addon_pct':'经核定一级第二支柱/个别附加要求（百分点）','total_addon_pct':'经核定总资本第二支柱/个别附加要求（百分点）','leverage_addon_pct':'经核定杠杆率附加要求（百分点）','standard_credit_rwa':'权重法信用风险加权资产（超额准备限额基数）','irb_credit_rwa':'内部评级法信用风险加权资产（超额准备限额基数）'}
AUX_KEYS=set(AUX_LABELS)

class Strict(BaseModel):model_config=ConfigDict(extra='forbid',str_strip_whitespace=True,allow_inf_nan=False)
class Evidence(Strict):
    source_ref:str=Field(default='',max_length=1000,title='口径及明细来源')
    complete:bool=Field(default=False,title='资料与口径完整已核实')
class Cell(Evidence):
    table:Literal['CC1','OV1','KM1','T3','T4','AUX']=Field(title='官方表编号或补充计算参数')
    line:str=Field(min_length=1,max_length=80,title='原行次/补充参数编号')
    column:Literal['value','rwa','minimum']=Field(default='value',title='数据列')
    value:Decimal|None=Field(default=None,max_digits=28,decimal_places=6,title='人民币元或百分点（明确符号）')
class BankPeriod(Evidence):
    as_of:date=Field(title='监管数据期末')
    cells:list[Cell]=Field(default_factory=list,max_length=500,title='外部监管明细（未知预置为空）')
    ledger_scope_equal:bool|None=Field(default=None,title='本账簿是否等于监管并表范围')
    scope_source_ref:str=Field(default='',max_length=1000,title='监管并表范围、并表差异及主体清单依据')
    scope_entities:list[str]=Field(default_factory=list,max_length=200,title='监管范围主体标识（单一法人亦明确列出）')
    assets_scope_adjustment:Decimal|None=Field(default=None,max_digits=28,decimal_places=6,title='账内至监管范围资产调整净额')
    liabilities_scope_adjustment:Decimal|None=Field(default=None,max_digits=28,decimal_places=6,title='账内至监管范围负债调整净额')
    equity_scope_adjustment:Decimal|None=Field(default=None,max_digits=28,decimal_places=6,title='账内至监管范围权益调整净额')
    minimum_eight_percent_standard:bool|None=Field(default=None,title='OV1最低资本是否采用标准8%（特殊校准须填逐项实际值）')
    capital_requirement_source_ref:str=Field(default='',max_length=1000,title='OV1最低资本及个别校准依据')
    temporary_reserve_exemption:bool|None=Field(default=None,title='是否适用临时豁免存款准备金')
    liquidity_averaging:Literal['unconfirmed','end','daily']=Field(default='unconfirmed',title='流动性统计口径')
    liquidity_basis_source_ref:str=Field(default='',max_length=1000,title='流动性日均/期末及适用监管办法依据')
    @model_validator(mode='after')
    def unique(self):
        if len({(c.table,c.line,c.column) for c in self.cells})!=len(self.cells):raise ValueError('同一期同表行列不得重复')
        if len(set(self.scope_entities))!=len(self.scope_entities) or any(not x.strip() for x in self.scope_entities):raise ValueError('并表主体标识不得重复或为空')
        return self
class ClassificationPoint(Evidence):
    as_of:date|None=Field(default=None,title='分档监测或基准日期')
    adjusted_exposure:Decimal|None=Field(default=None,ge=0,max_digits=28,decimal_places=6,title='附19并表调整后表内外资产余额')
    foreign_claims:Decimal|None=Field(default=None,ge=0,max_digits=28,decimal_places=6,title='境外债权余额')
    foreign_liabilities:Decimal|None=Field(default=None,ge=0,max_digits=28,decimal_places=6,title='境外债务余额')
class ClassificationProfile(Strict):
    baseline:ClassificationPoint=Field(default_factory=ClassificationPoint,title='首次2022年末基准或有明确监管认定的新基准')
    baseline_kind:Literal['unconfirmed','initial_2022','regulatory']='unconfirmed'
    baseline_regulatory_ref:str=Field(default='',max_length=1000,title='非2022基准的监管认定及适用日期依据')
    monitoring:list[ClassificationPoint]=Field(default_factory=list,max_length=40,title='连续季度分档监测（至少最近四季）')
    continuity_source_ref:str=Field(default='',max_length=1000,title='自有效基准以来监测及此前切档已完整处理依据')
    approved_class:Literal['unconfirmed','first','second','third']='unconfirmed'
    reported_on:date|None=Field(default=None,title='满足四季切换条件后的实际报告日期')
    effective_on:date|None=Field(default=None,title='监管确认新档实际适用日期')
    transition_source_ref:str=Field(default='',max_length=1000,title='切档报告、监管认定及衔接方案证据')

class BankIn(Strict):
    year:int=Field(ge=2024,le=2100,strict=True,title='披露年度')
    report_on:date=Field(title='本次披露期末')
    bank_class:Literal['unconfirmed','first','second','third']=Field(default='unconfirmed',title='银行分档')
    domestic_systemic:bool|None=Field(default=None,title='是否国内系统重要性银行')
    global_systemic:bool|None=Field(default=None,title='是否全球系统重要性银行')
    listed:bool|None=Field(default=None,title='是否上市银行')
    advanced_method:bool|None=Field(default=None,title='是否实施资本计量高级方法')
    classification_source_ref:str=Field(default='',max_length=1000,title='分档/重要性/上市与资本方法核定依据')
    classification:ClassificationProfile=Field(default_factory=ClassificationProfile,title='分档基准、季度监测及切换衔接')
    established_on:date|None=Field(default=None,title='银行设立日')
    first_new_rules_report_on:date|None=Field(default=None,title='按本办法首次披露报告期末')
    first_report_source_ref:str=Field(default='',max_length=1000,title='首次披露及新设机构依据')
    first_report_exemption_source_ref:str=Field(default='',max_length=1000,title='晚于法定首个期末的具体豁免依据')
    systemic_zero_exemption_source_ref:str=Field(default='',max_length=1000,title='重要性附加要求为零的个别监管豁免依据')
    special_rules_reviewed:bool=Field(default=False,title='已核对个别监管及当期生效规定')
    special_rules_source_ref:str=Field(default='',max_length=1000,title='当期个别监管要求及最新版本核验依据')
    unit:Literal['CNY_yuan']=Field(default='CNY_yuan',title='输入金额单位')
    periods:list[BankPeriod]=Field(default_factory=list,max_length=5,title='本期与法定追溯比较期间')
    @model_validator(mode='after')
    def validate(self):
        if self.year!=self.report_on.year:raise ValueError('披露年度与报告期末不一致')
        if len({p.as_of for p in self.periods})!=len(self.periods):raise ValueError('披露期末不得重复')
        variant=_variant(self)
        names=_tables(variant)
        formulas=_formulas(variant)
        rows={(code,r['line']) for code,t in names.items() for r in t['rows']}
        for p in self.periods:
            for c in p.cells:
                if c.table=='AUX':
                    if c.line not in AUX_KEYS or c.column!='value':raise ValueError('未知银行补充计算字段')
                elif (c.table,c.line) not in rows:raise ValueError('不是该分档生效原表行次')
                elif c.column!=('rwa' if c.table=='OV1' else 'value') and not(c.table=='OV1' and c.column=='minimum'):raise ValueError('表式数据列不匹配')
                if (c.table,c.line) in formulas or c.table in {'KM1','T3'}:raise ValueError('公式与跨表自动取数不接受手工覆盖')
        return self

def _variant(p):return 'third' if p.bank_class=='third' else 'systemic' if p.domestic_systemic or p.global_systemic else 'ordinary'
def _tables(v):return {t['code']:t for t in CATALOG['tables'].values() if t['variant']==v}
def _prev(day,months=3):
    m=day.year*12+day.month-1-months;y,m=divmod(m,12);m+=1
    return date(y,m,calendar.monthrange(y,m)[1])
def _quarter(day):return day.month in {3,6,9,12} and day.day==calendar.monthrange(day.year,day.month)[1]
def _first_period(start,months):
    month=((start.month-1)//months+1)*months
    return date(start.year,month,calendar.monthrange(start.year,month)[1])
def _requirements(p,pending):
    step=6 if p.bank_class=='third' else 3
    if not _quarter(p.report_on) or (step==6 and p.report_on.month not in {6,12}):pending.append('披露期末须为季度末；第三档关键表为半年末')
    first=p.first_new_rules_report_on
    if first is None or not p.first_report_source_ref or p.established_on is None:pending.append('缺银行设立及首次新办法披露期末依据')
    elif not _quarter(first) or (step==6 and first.month not in {6,12}) or not date(2024,1,1)<=first<=p.report_on:pending.append('首次披露起点不在生效后正确频率范围')
    else:
        earliest=_first_period(max(p.established_on,date(2024,1,1)),step)
        if first<earliest or (first>earliest and not p.first_report_exemption_source_ref):pending.append('首次披露起点与法定首个期末不一致，不能反复选择首次以免比较期')
    required=[];day=p.report_on
    for _ in range(2 if step==6 else 5):
        if first is None or day>=first:required.append(day)
        day=_prev(day,step)
    supplied={s.as_of for s in p.periods}
    if supplied!=set(required):pending.append('应逐期披露且不得丢弃/混入期末：'+','.join(d.isoformat() for d in required))
    return required

def _formulas(v):
    if v=='third':return {('T4','2'):('sum',['2a','2b','2c']),('T4','4'):('sum',['1','2','3']),('T4','12'):('sum',[str(i) for i in range(5,12)]),('T4','13'):('diff',['4','12']),('T4','16'):('sum',['14','15']),('T4','20'):('sum',['17','18','19']),('T4','21'):('diff',['16','20']),('T4','22'):('sum',['13','21'])}
    f={('CC1','2'):('sum',['2a','2b','2c']),('CC1','5'):('sum',['1','2','3','4']),('CC1','20'):('sum',['21','22']),('CC1','25'):('sum',[str(i) for i in range(6,21)]+['23','24']),('CC1','26'):('diff',['5','25']),('CC1','27'):('sum',['28','29']),('CC1','31'):('sum',['27','30']),('CC1','38'):('sum',[str(i) for i in range(32,38)]),('CC1','39'):('diff',['31','38']),('CC1','40'):('sum',['26','39']),('CC1','44'):('sum',['41','42','43']),('CC1','50'):('sum',['45','46','47','48','49']+(['47a','48a'] if v=='systemic' else [])),('CC1','51'):('diff',['44','50']),('CC1','52'):('sum',['40','51']),('CC1','53'):('rwa',[]),('CC1','54'):('ratio',['26','53']),('CC1','55'):('ratio',['40','53']),('CC1','56'):('ratio',['52','53']),('CC1','57'):('sum',['58','59','60']),('CC1','61'):('free',[]),('CC1','62'):('constant',['5']),('CC1','63'):('constant',['6']),('CC1','64'):('constant',['8']),('CC1','69'):('allowance_standard',[])}
    if v=='systemic':f[('CC1','71')]=('allowance_irb',[])
    if v=='ordinary':f[('OV1','5')]=('sum',['1','2','3','4'])
    else:
        f.update({('OV1','1'):('sum',['2','9','13','14','18']),('OV1','2'):('sum',['3','6','7','8']),('OV1','9'):('sum',['10','11','12']),('OV1','14'):('sum',['15','16','17']),('OV1','18'):('sum',['19','20','21']),('OV1','22'):('sum',['23','24','25']),('OV1','29'):('sum',['1','22','26','27','28'])})
    return f


def _text(v):return None if v is None else format(v,'f')
class Engine:
    def __init__(self,db,payload,period,pending,failures):
        self.p=payload;self.period=period;self.variant=_variant(payload);self.pending=pending;self.failures=failures;self.cache={};self.formulas=_formulas(self.variant)
        self.inputs={(c.table,c.line,c.column):c for c in period.cells};self.label=period.as_of.isoformat();self.ledger=_ledger(db,period.as_of);self.scope=None
        if not period.complete or not period.source_ref:self.pending.append(self.label+'监管明细完整性/来源未确认')
        if period.ledger_scope_equal is None or not period.scope_source_ref or not period.scope_entities:self.pending.append(self.label+'缺监管范围主体与账簿桥接依据')
        raw=self.ledger
        if raw['assets'] is None:self.pending.append(self.label+'无已过账账簿，不能默认零资产')
        elif raw.get('difference',Z)!=0:self.pending.append(self.label+'账簿不平衡')
        else:
            adjusts=[period.assets_scope_adjustment,period.liabilities_scope_adjustment,period.equity_scope_adjustment]
            if period.ledger_scope_equal:
                if any(x not in (None,Z) for x in adjusts):self.pending.append(self.label+'声称无并表差异却有已知调整，须核对')
                self.scope=(raw['assets'],raw['liabilities'],raw['net_assets'])
            elif period.ledger_scope_equal is False:
                if any(x is None for x in adjusts):self.pending.append(self.label+'监管并表与本账簿不同须有三类调整净额')
                else:self.scope=tuple(a+b for a,b in zip((raw['assets'],raw['liabilities'],raw['net_assets']),adjusts))
            if self.scope and abs(self.scope[0]-self.scope[1]-self.scope[2])>Decimal('.01'):self.pending.append(self.label+'监管并表调整后资产负债权益不平衡')
        if period.temporary_reserve_exemption is None:self.pending.append(self.label+'临时存款准备金豁免适用性未知')
        if period.liquidity_averaging=='unconfirmed' or not period.liquidity_basis_source_ref:self.pending.append(self.label+'流动性期末/日均与适用办法未核定')
        expected='daily' if self.variant=='systemic' and payload.advanced_method else 'end'
        if period.liquidity_averaging!=expected:self.pending.append(self.label+'流动性口径应为'+('季度日均' if expected=='daily' else '期末数'))
        if period.minimum_eight_percent_standard is None and self.variant!='third':self.pending.append(self.label+'OV1最低资本8%或特殊校准口径未知')
        if self.variant!='third' and not period.capital_requirement_source_ref:self.pending.append(self.label+'最低资本要求缺来源')
    def input(self,t,line,column='value'):
        key=(t,line,column);c=self.inputs.get(key)
        if c is None or c.value is None or not c.complete or not c.source_ref:
            self.pending.append(self.label+f' {t}.{line}/{column}缺核实数值及来源');return None
        if t=='OV1' and c.value<0:self.pending.append(self.label+'风险加权资产/最低资本不能为负');return None
        if t=='AUX' and line!='net_asset_adjustment' and c.value<0:self.pending.append(self.label+f' {line}不得为负');return None
        return c.value
    def add(self,t,line):return self.value(t,line)
    def ratio(self,a,b,label):
        if a is None or b is None:return None
        if b<=0:self.pending.append(self.label+' '+label+'分母非正，不把0/0当作零');return None
        return a/b*100
    def value(self,t,line):
        key=(t,line)
        if key in self.cache:return self.cache[key]
        v=None
        if t=='AUX':
            if line=='leverage_no_exemption' and self.period.temporary_reserve_exemption is False:
                v=self.value('AUX','leverage_exposure');raw=self.inputs.get(('AUX',line,'value'))
                if raw and raw.value is not None and v is not None and raw.value!=v:self.pending.append(self.label+'无豁免时两种杠杆余额存在已知矛盾')
            elif line=='irb_credit_rwa' and self.p.advanced_method is False:
                v=Z;raw=self.inputs.get(('AUX',line,'value'))
                if raw and raw.value not in (None,Z):self.pending.append(self.label+'未实施高级法却存在已知IRB风险资产')
            else:v=self.input(t,line)
        elif self.variant=='third' and t=='T3':v=self.third(line)
        elif t=='KM1':v=self.km(line)
        elif key in self.formulas:
            kind,parts=self.formulas[key]
            if kind in {'sum','diff','ratio'}:
                values=[self.value(t,i) for i in parts]
                if all(x is not None for x in values):v=sum(values,Z) if kind=='sum' else values[0]-values[1] if kind=='diff' else self.ratio(*values,f'{t}.{line}')
            elif kind=='constant':v=Decimal(parts[0])
            elif kind=='rwa':v=self.value('OV1','29' if self.variant=='systemic' else '5')
            elif kind=='free':
                nums=[self.value('CC1',n) for n in ['26','40','52','53']]
                if all(x is not None for x in nums) and nums[-1]>0:v=max(Z,min(nums[0]-nums[3]*Decimal('.05'),nums[1]-nums[3]*Decimal('.06'),nums[2]-nums[3]*Decimal('.08')))/nums[3]*100
                elif nums[-1] is not None:self.pending.append(self.label+'可用核心资本分母非正')
            elif kind.startswith('allowance_'):
                standard=kind=='allowance_standard';amount=self.value('CC1','68' if standard else '70');rwa=self.value('AUX','standard_credit_rwa' if standard else 'irb_credit_rwa')
                if amount is not None and rwa is not None:v=min(amount,rwa*Decimal('.0125' if standard else '.006'))
        elif self.variant=='systemic' and line in {'47a','48a','65a'} and t=='CC1' and not self.p.global_systemic:v=Z
        elif self.variant=='systemic' and line=='70' and t=='CC1' and self.p.advanced_method is False:v=Z
        elif self.variant=='systemic' and t=='OV1' and line=='28' and self.p.advanced_method is False:v=Z
        else:v=self.input(t,line,'rwa' if t=='OV1' else 'value')
        self.cache[key]=v;return v
    def km(self,line):
        direct={'1':'26','2':'40','3':'52','4':'53','5':'54','6':'55','7':'56','8':'58','9':'59','10':'60','11':'57','12':'61'}
        if line in direct:return self.value('CC1',direct[line])
        if line=='4a':
            a=self.value('CC1','53');b=self.value('OV1','28');return a-b if a is not None and b is not None else None
        if line in {'5a','6a','7a'}:return self.ratio(self.value('CC1',{'5a':'26','6a':'40','7a':'52'}[line]),self.value('KM1','4a'),'底线前比率')
        if line=='13':return self.value('AUX','leverage_exposure')
        if line in {'14','14a','14b','14c'}:
            den={'14':'leverage_exposure','14a':'leverage_no_exemption','14b':'leverage_daily','14c':'leverage_daily_no_exemption'}[line]
            return self.ratio(self.value('CC1','40'),self.value('AUX',den),'杠杆率')
        liquidity=self.scope is not None and self.scope[0]>=Decimal(200000000000)
        if line in {'15','16','17','18','19','20'} and not liquidity:
            if self.scope is None:self.pending.append(self.label+'未取得监管资产，不能判断流动性适用性')
            return None
        directaux={'15':'hqla','16':'net_outflow','18':'stable_available','19':'stable_required'}
        if line in directaux:return self.value('AUX',directaux[line])
        ratios={'17':('hqla','net_outflow'),'20':('stable_available','stable_required'),'21':('liquid_assets','liquid_liabilities')}
        if line in ratios:return self.ratio(*(self.value('AUX',n) for n in ratios[line]),'流动性指标')
    def third(self,line):
        direct={'1':('T4','13'),'2':('T4','22'),'3':('AUX','standard_credit_rwa'),'4':('AUX','operational_rwa'),'8':('AUX','leverage_exposure')}
        if line in direct:return self.value(*direct[line])
        if line=='5':
            a,b=self.value('T3','3'),self.value('T3','4');return a+b if a is not None and b is not None else None
        if line in {'6','7'}:return self.ratio(self.value('T4','13' if line=='6' else '22'),self.value('T3','5'),'第三档资本率')
        if line in {'9','10'}:return self.ratio(self.value('T4','13'),self.value('AUX','leverage_exposure' if line=='9' else 'leverage_no_exemption'),'第三档核心一级杠杆率')
        ratios={'11':('hqla','short_outflow'),'12':('liquid_assets','liquid_liabilities'),'13':('weighted_funding','weighted_application')}
        if line in ratios:return self.ratio(*(self.value('AUX',n) for n in ratios[line]),'第三档流动性指标')
    def mincapital(self,line):
        t='OV1';kind,parts=self.formulas.get((t,line),('leaf',[]))
        if kind=='sum':
            vals=[self.mincapital(i) for i in parts];return sum(vals,Z) if all(v is not None for v in vals) else None
        rwa=self.value(t,line)
        if self.period.minimum_eight_percent_standard:
            value=rwa*Decimal('.08') if rwa is not None else None;given=self.inputs.get(('OV1',line,'minimum'))
            if given and given.value is not None and value is not None and abs(given.value-value)>Decimal('.01'):self.pending.append(self.label+'已给最低资本与所选8%标准矛盾')
            return value
        return self.input(t,line,'minimum')
    def verify(self):
        if self.scope:
            if self.variant=='third':pre=self.value('T4','4');tool=self.value('AUX','tier2_in_equity')
            else:
                pre=self.value('CC1','5');at1=self.value('CC1','28');t2=self.value('AUX','tier2_in_equity');tool=at1+t2 if at1 is not None and t2 is not None else None
            adj=self.value('AUX','net_asset_adjustment')
            if pre is not None and tool is not None and adj is not None and abs(pre-(self.scope[2]-tool+adj))>Decimal('.01'):self.pending.append(self.label+'扣除前核心一级与账面权益/资本工具/审慎调整桥接不符')
        if self.period.temporary_reserve_exemption is False:
            a=self.value('AUX','leverage_exposure');b=self.value('AUX','leverage_no_exemption')
            if a is not None and b is not None and a!=b:self.pending.append(self.label+'无临时豁免却含/不含豁免余额不相等')
        if self.variant=='third':ratios=[('T3','6',Decimal('7.5'),'cet1_addon_pct'),('T3','7',Decimal('8.5'),'total_addon_pct'),('T3','9',Decimal('4'),'leverage_addon_pct')]
        else:
            buffer=self.value('CC1','57');ratios=[('KM1','5',Decimal('5')+(buffer or Z),'cet1_addon_pct'),('KM1','6',Decimal('6')+(buffer or Z),'tier1_addon_pct'),('KM1','7',Decimal('8')+(buffer or Z),'total_addon_pct'),('KM1','14',Decimal('4'),'leverage_addon_pct')]
        for t,line,base,extra in ratios:
            rate=self.value(t,line);addon=self.value('AUX',extra)
            if rate is not None and addon is not None and rate<base+addon:self.failures.append(self.label+f' {t}.{line}低于适用最低及附加要求')
        if self.variant!='third':
            reserve=self.value('CC1','58');cyc=self.value('CC1','59');sys=self.value('CC1','60')
            if reserve is not None and reserve!=Decimal('2.5'):self.pending.append(self.label+'第一二档储备资本应为2.5%，不能套第三档零储备')
            if cyc is not None and cyc<0 or sys is not None and sys<0:self.pending.append(self.label+'逆周期/重要性附加要求不能为负')
            if (self.p.domestic_systemic or self.p.global_systemic) and sys==0 and not self.p.systemic_zero_exemption_source_ref:self.pending.append(self.label+'重要性银行附加资本为零缺个别豁免依据')
            if not self.p.domestic_systemic and not self.p.global_systemic and sys not in (None,Z):self.pending.append(self.label+'非重要性属性与已给重要性资本要求不一致')
            for t,line,condition in [('CC1','47a',not self.p.global_systemic),('CC1','48a',not self.p.global_systemic),('CC1','65a',not self.p.global_systemic),('CC1','70',self.p.advanced_method is False),('OV1','28',self.p.advanced_method is False)]:
                given=self.inputs.get((t,line,'rwa' if t=='OV1' else 'value'))
                if condition and given and given.value not in (None,Z):self.pending.append(self.label+'不适用分类存在已知非零监管输入 '+t+'.'+line)
            if self.variant=='ordinary':
                liquid_ratio=self.value('KM1','21')
                if liquid_ratio is not None and liquid_ratio<25:self.failures.append(self.label+'流动性比例不足25%')
            standard=self.value('CC1','68')
            if standard is not None and standard<0:self.pending.append(self.label+'超额损失准备不能为负')
            liquidity=self.scope and self.scope[0]>=Decimal(200000000000)
            if liquidity:
                for line in ['17','20']:
                    value=self.value('KM1',line)
                    if value is not None and value<100:self.failures.append(self.label+'流动性覆盖率/净稳定资金不足100%')
        else:
            for line,base in [('11',100),('12',25),('13',100)]:
                value=self.value('T3',line)
                if value is not None and value<base:self.failures.append(self.label+'第三档流动性指标低于适用要求')
        return self


def quantitative_class(adjusted,claims,liabilities):
    """资本办法第6条：海外合计双门槛，分母不是财务资产。"""
    overseas=claims+liabilities
    if adjusted>=Decimal('500000000000') or (overseas>=Decimal('30000000000') and adjusted>0 and overseas/adjusted>=Decimal('.1')):return 'first'
    return 'second' if adjusted>=Decimal('10000000000') or overseas>0 else 'third'

def _classification(p,engines,pending):
    profile=p.classification;baseline=profile.baseline
    def point(x,label):
        if not x.complete or not x.source_ref or x.as_of is None or any(v is None for v in [x.adjusted_exposure,x.foreign_claims,x.foreign_liabilities]):
            pending.append(label+'缺附19调整后表内外余额、海外债权债务及真实来源');return None
        if x.adjusted_exposure<=0:pending.append(label+'调整后表内外余额应为正');return None
        return quantitative_class(x.adjusted_exposure,x.foreign_claims,x.foreign_liabilities)
    base=point(baseline,'分档基准')
    if profile.baseline_kind=='initial_2022':
        if baseline.as_of!=date(2022,12,31):pending.append('首次分档须采用2022年末数据（实施通知三（一））')
        if p.established_on and p.established_on>date(2022,12,31):pending.append('2022年后新设银行须明确监管认定基准')
    elif profile.baseline_kind!='regulatory' or not profile.baseline_regulatory_ref:pending.append('分档基准类型及监管认定依据未核实')
    if baseline.as_of and baseline.as_of>p.report_on:pending.append('分档基准不能晚于报告日')
    if not profile.continuity_source_ref:pending.append('缺自有效基准以来季度监测及此前切档处理连续性依据')
    observations=sorted(profile.monitoring,key=lambda x:x.as_of or date.min)
    if len({x.as_of for x in observations})!=len(observations):pending.append('分档监测季度不得重复')
    classes={}
    for x in observations:
        c=point(x,'季度分档监测')
        if x.as_of is not None:
            if not _quarter(x.as_of) or x.as_of>p.report_on:pending.append('分档监测必须为报告日前实际季末')
            classes[x.as_of]=c
    recent=[p.report_on];recent.extend(_prev(p.report_on,n*3) for n in range(1,4))
    if any(d not in classes for d in recent):pending.append('分档须有最近连续四个季度监测，不能凭单季财务资产切档')
    decision=profile.approved_class!='unconfirmed'
    if decision:
        if not profile.transition_source_ref or profile.effective_on is None or profile.effective_on>p.report_on:pending.append('所选新档缺已生效监管认定及衔接证据')
        if profile.approved_class!=p.bank_class:pending.append('所选分档与监管认定档次不同')
    elif base is not None and base!=p.bank_class:pending.append('所选分档与有效基准不符，须监管切档认定及衔接依据')
    # 对每一已提供连续四季度核验；当前变动不自动覆盖历史档次。
    for day,c in classes.items():
        previous=[_prev(day,n*3) for n in range(4)]
        if c and all(classes.get(d)==c for d in previous) and base and c!=base:
            if not decision or profile.approved_class!=c or not profile.transition_source_ref:pending.append('连续四季度达到新档条件，须完成一个月内报告及监管切档衔接')
            if profile.reported_on is None or not day<=profile.reported_on<=_prev(day,-1):pending.append('连续四季度切档的实际报告日期缺失或超过一个月')
            if profile.effective_on and profile.reported_on and profile.effective_on<profile.reported_on:pending.append('切档生效日期早于实际报告，须核对监管依据')
            break
    current=next((x for x in observations if x.as_of==p.report_on),None);engine=engines.get(p.report_on)
    if current and engine:
        # 相同报告日的附19监测与实际杠杆分母/海外明细必须一致。
        for value,line in [(current.adjusted_exposure,'leverage_exposure'),(current.foreign_claims,'foreign_claims'),(current.foreign_liabilities,'foreign_liabilities')]:
            measured=engine.value('AUX',line)
            if value is not None and measured is not None and abs(value-measured)>Decimal('.01'):pending.append('分档本期附19监测与实际杠杆/海外明细不一致：'+line)
    return dict(baseline_class=base,baseline_on=baseline.as_of.isoformat() if baseline.as_of else None,observed_classes={d.isoformat():c for d,c in classes.items()},applied_class=p.bank_class,source_url=IMPLEMENTATION,notice='首次基准2022年末；连续四季变化后一个月内报告。比较期不按单季账面资产强行改档。')

def build_bank(db,p):
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant()))
    if not company or company.accounting_standard!='企业会计准则' or not any(s in (company.industry or '').lower() for s in ['银行','bank']):raise HTTPException(409,'银行第三支柱仅适用于已核实银行行业及企业会计准则账套')
    if company.currency not in ['CNY','RMB','人民币']:raise HTTPException(409,'银行披露底稿目前仅人民币元')
    with localcontext() as ctx:
        ctx.prec=60;pending=[];failures=[]
        if p.year>2026:pending.append('公开生效版本核验至2026，未来年度须先核对新规定')
        if p.bank_class=='unconfirmed' or not p.classification_source_ref or any(x is None for x in [p.domestic_systemic,p.global_systemic,p.listed,p.advanced_method]):pending.append('须确认分档/重要性/上市和资本方法，不能按名称猜测')
        if p.bank_class=='third' and (p.domestic_systemic or p.global_systemic or p.advanced_method):pending.append('第三档不能套用系统重要性或高级计量方法')
        if not p.special_rules_reviewed or not p.special_rules_source_ref:pending.append('须核实本期最新版本及个别监管要求')
        dates=_requirements(p,pending);variant=_variant(p);tables=_tables(variant)
        engines={period.as_of:Engine(db,p,period,pending,failures) for period in p.periods}
        for eng in engines.values():
            for code,table in tables.items():
                for r in table['rows']:eng.value(code,r['line'])
            eng.verify()
        classification_result=_classification(p,engines,pending)
        sheets=[]
        for code,table in tables.items():
            columns=[d.isoformat() for d in dates] if code in {'KM1','T3'} else [p.report_on.isoformat()]
            if code=='OV1':columns=[p.report_on.isoformat()+' 风险加权资产',(_prev(p.report_on)).isoformat()+' 风险加权资产',p.report_on.isoformat()+' 最低资本']
            rows=[]
            for r in table['rows']:
                cells={}
                for col in columns:
                    day=date.fromisoformat(col[:10]);eng=engines.get(day)
                    v=eng.mincapital(r['line']) if eng and '最低资本' in col else eng.value(code,r['line']) if eng else None
                    cells[col]=_text(v)
                    if eng and code=='KM1' and r['line'] in {'15','16','17','18','19','20'} and eng.scope and eng.scope[0]<Decimal(200000000000):cells[col]='不适用（监管资产小于2000亿元）'
                    if eng and code=='CC1' and r['line'] in {'47a','48a','65a'} and not p.global_systemic:cells[col]='不适用（非全球系统重要性）'
                rows.append(dict(line=r['line'],item=r['item'],cells=cells,unit='%' if '率' in r['item'] or (code=='CC1' and r['line'] in [str(n) for n in range(54,65)]) else '人民币元',formula=str(_formulas(variant).get((code,r['line']),'跨表/已核实外部明细，见原文行次')),source_url=table['source_url']))
            sheets.append(dict(title=table['title'],code=code,columns=columns,rows=rows,frequency='半年' if code in {'CC1','T3'} else '年度' if code=='T4' else '季度',source_sha256=table['source_sha256'],layout_note=table.get('layout_note','')))
        transition_end=date(2026 if p.domestic_systemic or p.global_systemic else 2029 if p.bank_class=='second' and p.listed is False else 2027,1,1) if p.bank_class!='third' else date(2024,1,1)
        pending=list(dict.fromkeys(pending));failures=list(dict.fromkeys(failures))
        return dict(classification=classification_result,year=p.year,company=company.name,version=VERSION,variant=variant,title='银行第三支柱核心表及资本桥接',report_on=p.report_on.isoformat(),bank_ready=not pending and not failures,filing_ready=False,pending=pending,errors=failures,failures=failures,checks={'不满足最低标准项数':str(len(failures))},sheets=sheets,periods_required=[d.isoformat() for d in dates],transition=dict(end_on=transition_end.isoformat(),active=p.report_on<transition_end,notice='过渡期不取消KM1/CC1；本工作底稿同时保留OV1。其他到期表仍须另报'),ledger_sources={d.isoformat():e.ledger['sources'] for d,e in engines.items()},sources=[dict(title='资本管理办法及生效附22/23',url=SOURCE),dict(title='实施通知（金规〔2023〕9号）',url=IMPLEMENTATION),*[dict(title='附'+key+'官方原文DOCX',url=s['url'],sha256=s['sha256']) for key,s in CATALOG['sources'].items()]],limitations=['这是官方KM1/CC1/OV1及第三档表3/4的数值核验，不是G01/G4或全部第三支柱报告；其他定性/专项表仍需完成。','监管净资产通过实际账簿及有来源并表调整桥接，不跨租户读取其他企业。风险加权资产、审慎扣减、个别附加等仍需合规明细。','KM1按原文要求保留T至T-4五期，非系统银行原图仅两列的差异已明示；首次披露以后逐期积累，不能反复豁免。','CC1半年/第三档资本年度披露；非到期季度内用于资本计算的底稿不自动作为到期正式报送。'])

def workspace_validate(raw):return BankIn.model_validate(raw).model_dump(mode='json')
def workspace_preview(db,raw):return build_bank(db,BankIn.model_validate(raw))
def bank_workbook(data):
    book=Workbook();ws=book.active;ws.title='状态及来源'
    for k in ['company','year','report_on','variant','version','bank_ready','filing_ready']:ws.append([k,str(data[k])])
    for text in data['pending']+data['errors']+data['limitations']:ws.append(['核验',text])
    for s in data['sources']:ws.append([s['title'],s['url'],s.get('sha256','')])
    for sheet in data['sheets']:
        tab=book.create_sheet(sheet['code']);tab.append([sheet['title'],sheet['frequency'],sheet.get('layout_note','')]);tab.append(['行次','项目',*sheet['columns'],'单位','原文'])
        for r in sheet['rows']:tab.append([r['line'],r['item'],*[r['cells'].get(c) for c in sheet['columns']],r['unit'],r['source_url']])
    for sheet in book:
        sheet.freeze_panes='C3'
        for row in sheet:
            for c in row:
                if isinstance(c.value,str):c.data_type='s'
    out=BytesIO();book.save(out);return out.getvalue()

def template(year=2026,db=None,bank_class='unconfirmed',systemic=None,include_examples=True):
    variant='third' if bank_class=='third' else 'systemic' if systemic else 'ordinary';tables=_tables(variant);formulas=_formulas(variant)
    period=BankPeriod(as_of=date(year,12,31)).model_dump(mode='json');cells=[]
    for code,table in tables.items():
        if code in {'KM1','T3'}:continue
        for r in table['rows']:
            if (code,r['line']) not in formulas:cells.append(dict(table=code,line=r['line'],column='rwa' if code=='OV1' else 'value',value=None,source_ref='',complete=False))
    cells.extend(dict(table='AUX',line=key,column='value',value=None,source_ref='',complete=False) for key in sorted(AUX_KEYS));period['cells']=cells
    periods=[];day=date(year,12,31)
    for _ in range(2 if bank_class=='third' else 5):
        item=dict(period,as_of=day.isoformat());periods.append(BankPeriod(**item));day=_prev(day,6 if bank_class=='third' else 3)
    blank=BankIn(year=year,report_on=date(year,12,31),bank_class=bank_class,domestic_systemic=systemic,global_systemic=None,periods=periods).model_dump(mode='json')
    return dict(version=VERSION,title='银行第三支柱核心披露表',blank=blank,input_schema=BankIn.model_json_schema(),synthetic=False,notice='按银行真实分档及重要性选原式；默认叶子未知，不能把未填零值看作满足披露。',field_labels={code+'.'+r['line']:r['item'] for code,t in tables.items() for r in t['rows']}|{'AUX.'+k:v for k,v in AUX_LABELS.items()},enum_labels={'first':'第一档','second':'第二档','third':'第三档','unconfirmed':'待核实','end':'期末数','daily':'季度日均','value':'金额/比率','rwa':'风险加权资产','minimum':'最低资本要求','CNY_yuan':'人民币元','initial_2022':'首次2022年末基准','regulatory':'有监管认定的新基准'},sources=[dict(title='资本办法及生效原附件',url=SOURCE),dict(title='实施通知',url=IMPLEMENTATION)],catalog=list(CATALOG['tables'].values()),examples=bank_examples(year) if include_examples else [])
router=APIRouter(prefix='/api/reports/bank-disclosures',tags=['bank-disclosures'],dependencies=[Depends(_read)])
@router.get('/template')
def read_template(year:int=Query(default=2026,ge=2024,le=2100),bank_class:Literal['unconfirmed','first','second','third']=Query(default='unconfirmed',title='银行分档'),systemic:bool|None=None,db=Depends(get_db)):return template(year,db,bank_class,systemic)
@router.post('/preview')
def preview(payload:BankIn,db=Depends(get_db)):return build_bank(db,payload)
@router.post('/export-excel')
def export(payload:BankIn,db=Depends(get_db)):
    return StreamingResponse(iter([bank_workbook(build_bank(db,payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="bank-pillar3.xlsx"'})


def _synthetic_input(tier='second',systemic=False,year=2026):
    raw=template(year,bank_class=tier,systemic=systemic,include_examples=False)['blank'];raw.update(domestic_systemic=systemic,global_systemic=False,listed=False,advanced_method=False,classification_source_ref='SYN-官方分档及计量方法',established_on='2020-01-01',first_new_rules_report_on='2024-06-30' if tier=='third' else '2024-03-31',first_report_source_ref='SYN-新办法首期',special_rules_reviewed=True,special_rules_source_ref='SYN-个别监管要求已核定')
    scale=Decimal(1000000000 if tier=='first' else 1000000)
    day=date(year,12,31);raw['periods']=[]
    base=template(year,bank_class=tier,systemic=systemic,include_examples=False)['blank']['periods'][0]
    for i in range(2 if tier=='third' else 5):
        if day<date.fromisoformat(raw['first_new_rules_report_on']):break
        p=deepcopy(base);p.update(as_of=day.isoformat(),source_ref='SYN-完整监管输入',complete=True,ledger_scope_equal=True,scope_source_ref='SYN-单一法人账簿与监管范围相同',scope_entities=['SYN-BANK'],minimum_eight_percent_standard=True,capital_requirement_source_ref='SYN-无特殊校准8%',temporary_reserve_exemption=False,liquidity_averaging='end',liquidity_basis_source_ref='SYN-期末口径')
        if tier=='first':p.update(ledger_scope_equal=False,assets_scope_adjustment=str(2500*scale-2500000000),liabilities_scope_adjustment=str(1500*scale-1500000000),equity_scope_adjustment=str(1000*scale-1000000000),scope_entities=['SYN-P','SYN-SUB'],scope_source_ref='SYN-完整集团调整试算与抵销')
        values={}
        for cell in p['cells']:cell.update(value='0',source_ref='SYN-逐项真实口径合成，确无业务',complete=True)
        def setv(t,line,value):values[(t,line)]=str(Decimal(value)*scale)
        for t,line,value in [('AUX','foreign_claims',0 if tier!='second' else 100),('AUX','foreign_liabilities',0),('AUX','leverage_exposure',5000 if tier=='third' else 20000),('AUX','leverage_no_exemption',5000 if tier=='third' else 20000),('AUX','leverage_daily',20000),('AUX','leverage_daily_no_exemption',20000),('AUX','standard_credit_rwa',9000),('AUX','operational_rwa',1000),('AUX','hqla',1200),('AUX','net_outflow',1000),('AUX','short_outflow',1000),('AUX','stable_available',1200),('AUX','stable_required',1000),('AUX','liquid_assets',1000),('AUX','liquid_liabilities',1000),('AUX','weighted_funding',1200),('AUX','weighted_application',1000)]:setv(t,line,value)
        if tier=='third':
            for line,v in [('1',1000),('5',100),('14',100)]:setv('T4',line,v)
        else:
            for line,v in [('1',1000),('7',100),('29',100),('41',200),('58',Decimal('2.5')/scale),('60',Decimal('.25')/scale if systemic else 0)]:setv('CC1',line,v)
            if systemic:
                for line,v in [('3',9000),('27',1000)]:setv('OV1',line,v)
            else:
                for line,v in [('1',9000),('3',1000)]:setv('OV1',line,v)
        for cell in p['cells']:
            if (cell['table'],cell['line']) in values:cell['value']=values[(cell['table'],cell['line'])]
        raw['periods'].append(p);day=_prev(day,6 if tier=='third' else 3)
    exposure=Decimal(5000 if tier=='third' else 20000)*scale
    overseas=Decimal(100)*scale if tier=='second' else Z
    baseline=dict(as_of='2022-12-31',adjusted_exposure=str(exposure),foreign_claims=str(overseas),foreign_liabilities='0',source_ref='SYN-附19实际并表余额及海外合计',complete=True)
    monitoring=[]
    for n in range(4):monitoring.append(dict(baseline,as_of=_prev(date(year,12,31),3*n).isoformat()))
    raw['classification']=dict(baseline=baseline,baseline_kind='initial_2022',monitoring=monitoring,continuity_source_ref='SYN-自2022基准持续监测，无遗漏的历史切档')
    return raw


def bank_examples(year=2026):
    result=[]
    for tier,systemic,title in [('first',True,'第一档重要性银行五期三表'),('second',False,'第二档非重要性银行五期三表'),('third',False,'第三档半年关键表及年度资本')]:
        result.append(dict(title=title,synthetic=True,input=_synthetic_input(tier,systemic,year),expected={'cet1_ratio':'9','capital_ratio':'10' if tier=='third' else '12','leverage_ratio':'18' if tier=='third' else '5'},manual_answer='核心资本900/风险资产10000=9%；第三档总资本1000/10000=10%、杠杆900/5000=18%；一般总资本1200/10000=12%、杠杆1000/20000=5%',notice='合成明细仅供隔离学习，须对应源账资产25亿、负债15亿、权益10亿；第一档示例另给监管并表调整。不得覆盖真实总账或当作本企业披露。'))
    return result
