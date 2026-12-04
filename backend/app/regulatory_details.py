"""官方偿付能力明细、给定因子汇总、压力情景与集团原表核验；不写账。"""
import ast
from copy import deepcopy
from datetime import date
from decimal import Decimal,localcontext
from io import BytesIO
from functools import lru_cache
import hashlib,json,re,zipfile,calendar
from pathlib import Path
from typing import Literal
from fastapi import APIRouter,Depends,HTTPException,Query,UploadFile,File,Form
from fastapi.responses import StreamingResponse
from openpyxl import Workbook,load_workbook
from pydantic import BaseModel,ConfigDict,Field,model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session
from . import models
from .database import get_db
from .financial_rules import _tenant
from .report_disclosures import _read
from .sector_reports import _sector

VERSION='2026.12.4-regulatory-details-1'
CATALOG=json.loads(Path(__file__).with_name('regulatory_detail_catalog.json').read_text())
TABLES={t['id']:t for t in CATALOG['tables']};ZERO=Decimal(0)
STRESS_SOURCE='https://www.nfra.gov.cn/chinese/docfile/2022/298586353cd646098d6621078435258b.pdf'
TRANSITION='https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1191077&itemId=928'
ALM='https://www.nfra.gov.cn/cn/view/pages/rulesDetail.html?docId=1268952&itemId=4214'


def number(value):return None if value is None else value if isinstance(value,str) else format(value,'f')
def normalize(text):return str(text).replace('（','(').replace('）',')').replace('×','*').replace('－','-').replace('÷','/').replace('％','%').replace('［','[').replace('］',']')
def group_expressions(row):
    text=normalize(row.get('source_expression') or '')
    if '=' not in text:return []
    return [re.sub(r'\s+','',piece).replace('[','(').replace(']',')').replace('%','') for piece in text.split('=')[1:]]
def semantic_line(row):
    m=re.match(r'\s*\((\d+)\)',normalize(row.get('source_expression') or ''));return m[1] if m else row['line']

@lru_cache(maxsize=64)
def formulas(table):
    result={}
    for row in TABLES[table]['rows']:
        for cell in row['cells']:
            value=cell['formula']
            if TABLES[table]['scope']=='group' and group_expressions(row):value='SEMANTIC:'+group_expressions(row)[0]
            if value:result[cell['cell']]=value
    return result

@lru_cache(maxsize=64)
def coordinates(table):return {c['cell']:dict(c,item=r['item'],line=r['line']) for r in TABLES[table]['rows'] for c in r['cells']}


# 官方PDF核验基准因子；实际风险因子仍须核对特征系数和后续政策。
FACTOR_SOURCES={
 'credit':('https://www.nfra.gov.cn/chinese/docfile/2022/9085e32eeb92489d9f68b3f1e11ecd55.pdf','信用风险规则第9号'),
 'market':('https://www.nfra.gov.cn/chinese/docfile/2022/d4dc0f18dee64e5d8e7f4f5f7bb3ef6d.pdf','市场风险规则第8号'),
 'insurance':('https://www.nfra.gov.cn/chinese/docfile/2022/dd244c677f20430d9497a20e4b2fd6bc.pdf','非寿险保险风险规则第4号')}
FACTOR_HASHES={'credit': '09fd5d1ec3e5033d1f5da9f73738d09a530b15d61fe7e77ebee278fa5086a1d9', 'market': '62b70772e5a7bba59cd6b3f4f0a5c5b4c532ff577c16932caa79f3c1ce11ffae', 'insurance': 'e0fb2f841063234cdcae90c0e6a8f3cdc56810229a70232ccdc35328a285d25c'}
FACTOR_ROWS=[
 ('cash','credit','现金/买入返售及第20条其他','0','第20条','9'),
 ('interbank_lending','credit','拆出资金','0.03','第20条','9'),
 ('third_party_cash','credit','第三方支付机构账户资金','0.05','第20条','9'),
 ('deposit','credit','定期/协议/大额存单','dynamic','第21条','9'),
 ('nonprincipal_structured','credit','非保本结构性存款','0.5','第21条','10'),
 ('finance_company_deposit','credit','企业集团财务公司存款','0.1','第21条','10'),
 ('credit_spread','credit','其他境内标准债权利差风险','dynamic','第15条','6'),
 ('unlisted_equity','market','非控制共同控制重大影响的未上市股权','0.41','第27条','12'),
 ('foreign_money_fund','market','境外货币基金价格风险','0.01','第47条','20'),
]
for _kind,_title,_premium,_reserve,_p_article,_r_article in [
 ('motor','车险','.103','.123',10,23),('property','财产险','.391','.561',11,24),('marine','船货特险','.232','.604',12,25),('liability','责任险','.203','.433',13,26),('agriculture','农业险','.326','.441',14,27),('nonfin_credit','非融资性信用保证险','.467','.605',15,28),('short_accident','短期意外险','.122','.251',16,29),('short_health','短期健康险','.115','.269',17,30),('short_life','短期寿险','.085','.193',18,31)]:
 FACTOR_ROWS.extend([('premium_'+_kind,'insurance',_title+'保费风险',_premium,'第'+str(_p_article)+'条','3—13'),('reserve_'+_kind,'insurance',_title+'准备金风险',_reserve,'第'+str(_r_article)+'条','13—17')])
FACTOR_INDEX={r[0]:r for r in FACTOR_ROWS}
FACTOR_MAIN_LINES={'cash':'1.4.2','interbank_lending':'1.4.2','third_party_cash':'1.4.2','deposit':'1.4.2','nonprincipal_structured':'1.4.2','finance_company_deposit':'1.4.2','credit_spread':'1.4.1','unlisted_equity':'1.3.2','foreign_money_fund':'1.3.5'}

def factor_catalog():
 return [dict(source_sha256=FACTOR_HASHES[risk],s05_line=FACTOR_MAIN_LINES.get(key,''),key=key,risk=risk,title=label,base_factor=factor,source_url=FACTOR_SOURCES[risk][0]+'#page='+page.split('—')[0],article=article,effective_from='2022-01-01',condition='基础因子匹配后还须核实全部特征系数、后续调整和适用口径；不是直接通用最终因子') for key,risk,label,factor,article,page in FACTOR_ROWS]

def resolve_factor(item,pending,errors):
 label=item.ident
 if item.factor_mode=='verified_custom':return item.factor if item.factor_source_ref else None,None
 row=FACTOR_INDEX.get(item.asset_category)
 if not row:pending.append(label+'未匹配到已核真默认因子类别');return None,None
 key,risk,_,base,article,page=row
 if item.risk!=risk:errors.append(label+'风险类型与默认因子类别不符');return None,None
 if not item.default_rule_applicability_confirmed or not item.characteristic_source_ref:pending.append(label+'须核实默认规则适用及特征系数');return None,None
 if item.characteristic_sum is None:pending.append(label+'缺核实全部适用特征系数之和；不假定为0');return None,None
 rf=None
 if key=='deposit':
  typ=item.bank_type;cap=item.bank_capital_ratio
  if typ in {'large_state','policy'}:rf=Decimal('.005')
  elif cap is None:pending.append(label+'缺存款银行资本充足率')
  elif typ=='joint_stock':rf=Decimal('.03') if cap>=Decimal('.12') else Decimal('.05')
  elif typ in {'city','foreign_A_or_above'}:
   if typ=='foreign_A_or_above' and item.rating not in {'AAA','AA+','AA','AA-','A+','A','A-'}:pending.append(label+'外资行国际评级不满足A级及以上')
   else:rf=next(Decimal(v) for bound,v in [('.135','.04'),('.125','.08'),('.12','.10'),('0','.15')] if cap>=Decimal(bound))
  elif typ=='rural':rf=next(Decimal(v) for bound,v in [('.145','.08'),('.135','.1'),('.125','.15'),('0','.18')] if cap>=Decimal(bound))
  elif typ=='other':rf=Decimal('.1') if cap>=Decimal('.135') else Decimal('.18')
  else:pending.append(label+'缺明确银行类别，不能只凭简称判定')
 elif key=='credit_spread':
  d=item.modified_duration;rating=item.rating
  rates={'AAA':('.0006','.012','.015'),'AA+':('.0007','.0165','.02'),'AA':('.0009','.025','.0295'),'AA-':('.001','.033','.038'),'A+':('.002','.04','.05'),'A':('.003','.045','.06'),'A-':('.004','.05','.07'),'BBB+':('.005','.05','.075'),'BBB':('.01','.05','.1'),'BBB-':('.01','.05','.1'),'unrated':('.01','.05','.1')}
  if d is None or rating not in rates:pending.append(label+'缺可比修正久期或从低使用的最新评级')
  else:
   a,b,c=map(Decimal,rates[rating]);rf=d*(a*d+b) if d<=5 else d*c
 else:rf=Decimal(base)
 if rf is not None:
  result=rf*(1+item.characteristic_sum)
  if item.factor is not None and item.factor!=result:errors.append(label+'手填因子与默认规则计算不一致')
  return result,dict(base_factor=number(rf),characteristic_sum=number(item.characteristic_sum),rule=article,source_url=FACTOR_SOURCES[risk][0]+'#page='+page.split('—')[0])
 return None,None


class Strict(BaseModel):model_config=ConfigDict(extra='forbid',allow_inf_nan=False,str_strip_whitespace=True)
class Evidence(Strict):
    source_ref:str=Field(default='',max_length=1000,title='来源与计算依据')
    complete:bool=Field(default=False,title='主体、期间与资料完整性已核验')
class GridCell(Evidence):
    table:str=Field(min_length=3,max_length=3,title='已核验表式编号')
    cell:str=Field(pattern=r'^[A-Z]{1,3}[1-9]\d{0,3}$',title='官方单元格坐标')
    value:Decimal|None=Field(default=None,max_digits=26,decimal_places=8,title='实际数值；未知留空')
    text_value:str|None=Field(default=None,max_length=2000,title='名称、日期或描述文本；仅文字列')
    @model_validator(mode='after')
    def valid(self):
        if self.table not in TABLES or self.cell not in coordinates(self.table):raise ValueError('不是核验目录的数据单元格')
        if self.cell in formulas(self.table):raise ValueError('公式单元格不能手工覆盖')
        if coordinates(self.table)[self.cell].get('kind')=='text' and self.value is not None:raise ValueError('文字列请填text_value，不得把描述填为数值')
        if coordinates(self.table)[self.cell].get('kind')!='text' and self.text_value is not None:raise ValueError('数值列不能填文字替代金额')
        return self
class RiskLine(Evidence):
    s05_line:str=Field(default='',max_length=10,title='关联主表的分散前子风险行；自定义因子须明确')
    factor_mode:Literal['catalog','verified_custom']=Field(default='catalog',title='默认规则匹配或经核实自定义因子')
    asset_category:str=Field(default='',title='业务/资产默认因子类别')
    bank_type:Literal['unconfirmed','large_state','policy','joint_stock','city','rural','foreign_A_or_above','other']='unconfirmed'
    bank_capital_ratio:Decimal|None=Field(default=None,ge=0,le=10,title='存款机构资本充足率（小数）')
    rating:str=Field(default='',max_length=30,title='已按从低原则核定的最新信用评级')
    modified_duration:Decimal|None=Field(default=None,gt=0,le=100,title='修正久期（年）')
    characteristic_sum:Decimal|None=Field(default=None,ge=Decimal('-.25'),le=Decimal('.25'),title='全部适用特征系数合计K（小数）')
    characteristic_source_ref:str=Field(default='',max_length=1000,title='特征系数及后续政策核验依据')
    default_rule_applicability_confirmed:bool=Field(default=False,title='已核实基准因子与当期全部政策适用')
    ident:str=Field(min_length=1,max_length=100,title='资产或业务唯一标识')
    risk:Literal['market','credit','insurance']=Field(title='风险类型')
    exposure:Decimal|None=Field(default=None,ge=0,max_digits=26,decimal_places=8,title='经核实风险暴露（元）')
    factor:Decimal|None=Field(default=None,ge=0,le=10,max_digits=14,decimal_places=10,title='适用风险因子（小数）')
    factor_effective_from:date|None=Field(default=None,title='因子生效日')
    factor_source_ref:str=Field(default='',max_length=1000,title='因子条文与校准来源')
class StressScenario(Evidence):
    forecast_date:date|None=Field(default=None,title='情景预测期末')
    key:str=Field(min_length=1,max_length=80,title='情景编号')
    kind:Literal['base','required','own']=Field(title='基本、必测或自测情景')
    actual_capital:Decimal|None=Field(default=None,max_digits=26,decimal_places=8,title='基本情景实际资本（元）')
    core_capital:Decimal|None=Field(default=None,max_digits=26,decimal_places=8,title='基本情景核心资本（元）')
    minimum_capital:Decimal|None=Field(default=None,gt=0,max_digits=26,decimal_places=8,title='基本情景最低资本（元）')
    actual_delta:Decimal|None=Field(default=None,max_digits=26,decimal_places=8,title='压力对实际资本有符号影响')
    core_delta:Decimal|None=Field(default=None,max_digits=26,decimal_places=8,title='压力对核心资本有符号影响')
    minimum_delta:Decimal|None=Field(default=None,max_digits=26,decimal_places=8,title='压力对最低资本有符号影响')
    shock_description:str=Field(default='',max_length=2000,title='风险因素及校准依据')
    management_action:bool=Field(default=False,title='包含管理措施影响')
    management_action_source_ref:str=Field(default='',max_length=1000,title='管理措施可执行性依据')
class ReverseStress(Evidence):
    actual_loss_per_unit:Decimal|None=Field(default=None,ge=0,max_digits=26,decimal_places=8,title='每单位压力的实际资本损失')
    core_loss_per_unit:Decimal|None=Field(default=None,ge=0,max_digits=26,decimal_places=8,title='每单位压力的核心资本损失')
    minimum_increase_per_unit:Decimal|None=Field(default=None,ge=0,max_digits=26,decimal_places=8,title='每单位压力的最低资本增加')
    linear_valid_to:Decimal|None=Field(default=None,gt=0,max_digits=26,decimal_places=8,title='经核实线性关系有效压力上限')
class InsuranceSource(Strict):
    workspace_id:int=Field(gt=0,strict=True,title='主表工作底稿编号')
    revision:int=Field(gt=0,strict=True,title='明确来源修订')
    fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$',title='明确来源快照')
    lines:dict[Literal['market','credit'],list[str]]=Field(default_factory=dict,title='S05分散前子风险行次')
    @model_validator(mode='after')
    def valid(self):
        allowed={'market':{f'1.3.{i}' for i in range(1,7)},'credit':{'1.4.1','1.4.2'}}
        if any(not rows or len(rows)!=len(set(rows)) or not set(rows)<=allowed[risk] for risk,rows in self.lines.items()):raise ValueError('主表只允许明确分散前市场/信用子风险行，保险风险须另行矩阵')
        return self

class DetailsIn(Strict):
    year:int=Field(ge=2022,le=2100,title='报告年度')
    as_of:date|None=Field(default=None,title='报告期末')
    mode:Literal['official_grid','risk_rollup','stress']=Field(default='official_grid',title='核验方式')
    unit:Literal['CNY_yuan']=Field(default='CNY_yuan',title='风险汇总和压力参数用元；官方表格字段保持列明原单位')
    table_ids:list[str]=Field(default_factory=lambda:['C18'],max_length=5,title='选择官方明细或集团表（最多五张）')
    cells:list[GridCell]=Field(default_factory=list,max_length=8000,title='有来源的叶子输入')
    insurance_source:InsuranceSource|None=Field(default=None,title='显式关联同主体同期保险主表底稿')
    risks:list[RiskLine]=Field(default_factory=list,max_length=2000,title='核实因子的风险明细')
    expected_risk_totals:dict[str,Decimal]=Field(default_factory=dict,title='独立主表对应风险汇总（元）')
    risk_totals_source_ref:str=Field(default='',max_length=1000,title='主表汇总来源及同主体同期依据')
    stress_frequency:Literal['quarterly','annual']=Field(default='quarterly',title='季度或年度三年预测')
    required_stress_keys:list[str]=Field(default_factory=list,max_length=20,title='年度核实方案规定的必测情景编号前缀')
    risk_totals_as_of:date|None=Field(default=None,title='独立主表期末日期')
    risk_totals_scope:Literal['unconfirmed','company','group']='unconfirmed'
    scenarios:list[StressScenario]=Field(default_factory=list,max_length=20,title='下季度压力情景')
    reverse:ReverseStress|None=Field(default=None,title='给定线性敏感度的反向压力阈值')
    import_sha256:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$',title='导入源文件SHA-256')
    scope:Literal['unconfirmed','company','group']='unconfirmed'
    scope_source_ref:str=Field(default='',max_length=1000,title='法人或集团监管范围依据')
    scope_complete:bool=Field(default=False,title='已核实选定底稿范围内资料完整')
    current_rules_source_ref:str=Field(default='',max_length=1000,title='现行政策和一司一策适用依据')
    group_net_assets:Decimal|None=Field(default=None,max_digits=26,decimal_places=8,title='同主体同期合并财报净资产（原集团表万元）')
    group_prudential_adjustment:Decimal|None=Field(default=None,max_digits=26,decimal_places=8,title='净资产至实际资本有符号审慎调整（原集团表万元）')
    group_statement_source_ref:str=Field(default='',max_length=1000,title='已核验集团合并财报和调整底稿来源')
    @model_validator(mode='after')
    def valid(self):
        if self.mode!='official_grid' and (self.cells or self.table_ids):raise ValueError('非官方表模式不能保留未使用的表式或单元格')
        if self.insurance_source and self.mode!='risk_rollup':raise ValueError('只有风险汇总模式可引用保险主表')
        if self.insurance_source and (self.expected_risk_totals or self.risk_totals_source_ref or self.risk_totals_as_of or self.risk_totals_scope!='unconfirmed'):raise ValueError('主表引用与手工独立汇总不得同时提供')
        if self.mode!='risk_rollup' and (self.risks or self.expected_risk_totals or self.risk_totals_source_ref or self.risk_totals_as_of or self.risk_totals_scope!='unconfirmed'):raise ValueError('当前模式不能保留未使用的风险明细或主表汇总')
        if self.mode!='stress' and (self.scenarios or self.reverse or self.required_stress_keys or self.stress_frequency!='quarterly'):raise ValueError('当前模式不能保留未使用的压力情景')
        if self.mode!='official_grid' and (self.group_statement_source_ref or any(v is not None for v in (self.group_net_assets,self.group_prudential_adjustment))):raise ValueError('当前模式未使用集团资本桥接')
        if self.as_of and self.as_of.year!=self.year:raise ValueError('报告日期与年度不同')
        if len(set(self.table_ids))!=len(self.table_ids) or any(t not in TABLES for t in self.table_ids):raise ValueError('未知或重复表式')
        if len({(c.table,c.cell) for c in self.cells})!=len(self.cells):raise ValueError('同一单元格不得重复')
        if any(c.table not in self.table_ids for c in self.cells):raise ValueError('输入不属于选定表式')
        if len({(r.risk,r.ident) for r in self.risks})!=len(self.risks):raise ValueError('同风险类型同业务不得重复')
        if len({s.key for s in self.scenarios})!=len(self.scenarios):raise ValueError('情景编号重复')
        if set(self.expected_risk_totals)-{'market','credit','insurance'}:raise ValueError('未知风险汇总类别')
        if set(self.expected_risk_totals)-{r.risk for r in self.risks}:raise ValueError('存在没有明细的独立汇总类别')
        return self


def evidence(item,label,pending):
    if not item.complete or not item.source_ref:pending.append(label+'缺已核实来源或完整性依据')

def evaluate_formula(text,resolve,nested=None):
    """只计算随代码固化的公开公式，不接受用户公式。"""
    text=text.replace('$','').strip();refs={}
    def token(value):key='v'+str(len(refs));refs[key]=value;return key
    if text.startswith('SUBTOTAL('):
        m=re.fullmatch(r'SUBTOTAL\((9|109),([A-Z]+)(\d+):([A-Z]+)(\d+)\)',text)
        if not m or m[2]!=m[4]:return None
        values=[resolve(m[2]+str(i)) for i in range(int(m[3]),int(m[5])+1) if not nested or not nested(m[2]+str(i))]
        return None if any(v is None for v in values) else sum(values,ZERO)
    if text.startswith('IF('):
        m=re.fullmatch(r'IF\(([A-Z]+\d+)=0,"",(.+)\)',text)
        if not m:return None
        v=resolve(m[1]);return None if v is None or v==0 else evaluate_formula(m[2],resolve,nested)
    def range_ref(m):
        if m[1]!=m[3]:return token(None)
        return ','.join(token(resolve(m[1]+str(i))) for i in range(int(m[2]),int(m[4])+1))
    text=re.sub(r'([A-Z]+)(\d+):([A-Z]+)(\d+)',range_ref,text)
    text=re.sub(r'\b([A-Z]+\d+)\b',lambda m:token(resolve(m[1])),text)
    def walk(node):
        if isinstance(node,ast.Expression):return walk(node.body)
        if isinstance(node,ast.Name):return refs.get(node.id)
        if isinstance(node,ast.Constant) and type(node.value) in (int,float):return Decimal(str(node.value))
        if isinstance(node,ast.UnaryOp) and isinstance(node.op,(ast.USub,ast.UAdd)):
            v=walk(node.operand);return None if v is None else -v if isinstance(node.op,ast.USub) else v
        if isinstance(node,ast.BinOp) and isinstance(node.op,(ast.Add,ast.Sub,ast.Mult,ast.Div)):
            a,b=walk(node.left),walk(node.right)
            if a is None or b is None:return None
            if isinstance(node.op,ast.Add):return a+b
            if isinstance(node.op,ast.Sub):return a-b
            if isinstance(node.op,ast.Mult):return a*b
            return a/b if b!=0 else None
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id in {'SUM','MIN','MAX'}:
            values=[walk(x) for x in node.args]
            if not values or any(x is None for x in values):return None
            return sum(values,ZERO) if node.func.id=='SUM' else min(values) if node.func.id=='MIN' else max(values)
        return None
    try:return walk(ast.parse(text,mode='eval'))
    except (ValueError,ArithmeticError,SyntaxError,TypeError):return None


def _grid(payload,pending,errors):
    inputs={(c.table,c.cell):c for c in payload.cells};sheets=[];all_values={}
    for tid in payload.table_ids:
        table=TABLES[tid];meta=coordinates(tid);forms=formulas(tid);cache={};active=set()
        semantic={semantic_line(r):r for r in table['rows']}
        if table['scope']!=payload.scope:pending.append(table['sheet']+'与已核实公司/集团范围不符')
        if tid=='G02':pending.append('集团实际资本原表核心一级资本算式含重复合计及排号歧义，须取得正式口径解释；不自动改写')
        def value(cell):
            if cell in cache:return cache[cell]
            if cell in active:pending.append(table['sheet']+'公式循环：'+cell);return None
            active.add(cell);out=None
            if cell in forms:
                formula=forms[cell]
                if formula.startswith('SEMANTIC:'):
                    col=re.match('[A-Z]+',cell)[0];expr=formula.split(':',1)[1]
                    refs={}
                    def replace(m):
                        key='z'+m[1];row=semantic.get(m[1]);refs[key]=value(col+str(row['row'])) if row else None
                        if row is None:pending.append(table['sheet']+'原表算式引用不存在行次'+m[1])
                        return key
                    converted=re.sub(r'\((\d+)\)',replace,expr)
                    # semantic placeholders use uppercase letter + row identifier so the same limited parser can consume them.
                    converted=re.sub(r'\bz(\d+)\b',r'Z\1',converted)
                    out=evaluate_formula(converted,lambda ref:refs.get('z'+ref[1:]))
                else:out=evaluate_formula(formula,value,lambda ref:forms.get(ref,'').startswith('SUBTOTAL('))
                if out is None:pending.append(table['sheet']+' '+cell+'公式依赖缺失、零分母或原式未支持')
            else:
                raw=inputs.get((tid,cell))
                if raw and raw.complete and raw.source_ref and (raw.text_value is not None if meta.get(cell,{}).get('kind')=='text' else raw.value is not None):out=raw.text_value if meta.get(cell,{}).get('kind')=='text' else raw.value
                else:pending.append(table['sheet']+' '+cell+'缺实际值或已核实来源')
            active.remove(cell);cache[cell]=out;return out
        for cell in meta:value(cell)
        if table['sheet'].startswith('LT01'):
            for row in table['rows']:
                children=[r for r in table['rows'] if r['line'].startswith(row['line']+'.') and r['line'].count('.')==row['line'].count('.')+1]
                if not children:continue
                for col in 'CDEFGH':
                    parent=cache.get(col+str(row['row']));parts=[cache.get(col+str(r['row'])) for r in children]
                    if parent is not None and all(v is not None for v in parts) and parent!=sum(parts,ZERO):errors.append('LT01 '+col+str(row['row'])+'与直接下级明细合计不一致')
        # 非保险控股/混合集团原表两条实际资本等式必须一致，不能只取第一条。
        if tid=='G03':
            primary=cache.get('D5');secondary=[cache.get('D'+str(semantic[k]['row'])) if k in semantic else None for k in ('6','7','8','9')]
            if primary is not None and all(v is not None for v in secondary) and primary!=sum(secondary,ZERO):errors.append('混合集团实际资本与核心/附属资本分类合计不一致')
            if payload.group_net_assets is None or payload.group_prudential_adjustment is None or not payload.group_statement_source_ref:pending.append('集团实际资本缺同期合并净资产、审慎调整和来源桥接（原表万元）')
            elif primary is not None and primary!=payload.group_net_assets+payload.group_prudential_adjustment:errors.append('集团实际资本与财报净资产加审慎调整不一致')
        # Generic row display includes all columns, with current/previous value for standard workbench compatibility.
        rows=[]
        column_descriptions={}
        for source_row in table['rows']:
            for cell in source_row['cells']:
                letter=re.match(r'[A-Z]+',cell['cell']).group()
                column_descriptions.setdefault(letter,set()).add(cell['column'])
        column_titles={letter:letter+'列 · '+(next(iter(descriptions)) if len(descriptions)==1 else '按原表分项') for letter,descriptions in column_descriptions.items()}
        for row in table['rows']:
            columns={column_titles[re.match(r'[A-Z]+',c['cell']).group()]:number(cache.get(c['cell'])) for c in row['cells']}
            column_coordinates={column_titles[re.match(r'[A-Z]+',c['cell']).group()]:c['cell'] for c in row['cells']}
            column_labels={column_titles[re.match(r'[A-Z]+',c['cell']).group()]:c['column'] for c in row['cells']}
            first=row['cells'][0]['cell'] if row['cells'] else ''
            second=row['cells'][1]['cell'] if len(row['cells'])>1 else ''
            rows.append(dict(item=row['line']+' '+row['item']+('（%）' if '%' in (row.get('source_expression') or '') else '（万元）' if table['scope']=='group' else ''),cells=columns,column_coordinates=column_coordinates,column_labels=column_labels,current=number(cache.get(first)),previous=number(cache.get(second)) if table['scope']=='group' else None,unit=('%' if '%' in (row.get('source_expression') or '') else '万元（官方集团原表）') if table['scope']=='group' else '见原表列名；金额为元、比例为小数',formula='；'.join(c['cell']+'='+forms[c['cell']] for c in row['cells'] if c['cell'] in forms),source_ref=CATALOG['group_xlsx'] if table['scope']=='group' else CATALOG['company_xlsx']))
        sheets.append(dict(title=table['sheet'],rows=rows,columns=list(dict.fromkeys(k for row in rows for k in row['cells']))))
        all_values[tid]={k:number(v) for k,v in cache.items()}
    return sheets,all_values


def build_details(db,payload):
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant())) if db is not None else None
    if db is not None and (not company or company.accounting_standard!='企业会计准则' or _sector(company)!='insurance'):raise HTTPException(409,'保险监管明细只适用于企业准则且行业明确为保险的账套')
    if company and company.currency not in {'人民币','RMB','CNY'}:raise HTTPException(409,'监管明细金额以人民币口径核验，不能隐含换汇')
    pending=[];errors=[];warnings=[];rows=[];checks={};sheets=[];values={};metrics=[];source_summary=None
    if payload.as_of is None:pending.append('缺报告期末')
    if not payload.scope_complete or not payload.scope_source_ref:pending.append('缺所选底稿完整范围和主体依据')
    if not payload.current_rules_source_ref:pending.append('缺报告期现行规则及一司一策核查依据')
    if payload.year>2026:pending.append('当前核真规则至2026年，未来年度须核验新版本')
    if payload.mode=='official_grid':
        if not payload.table_ids:pending.append('至少选择一张官方表')
        sheets,values=_grid(payload,pending,errors)
    elif payload.mode=='risk_rollup':
        totals={k:ZERO for k in {r.risk for r in payload.risks}}
        expected_totals=payload.expected_risk_totals
        if payload.insurance_source:
            expected_totals,source_summary=linked_insurance_source(db,payload,pending)
        else:
            if payload.risk_totals_as_of!=payload.as_of or payload.risk_totals_as_of is None:pending.append('独立主表与风险明细日期不同或未明确')
            if payload.risk_totals_scope!=payload.scope or payload.risk_totals_scope=='unconfirmed':pending.append('独立主表与风险明细监管主体范围不同或未明确')
        if not payload.risks:pending.append('缺风险明细')
        for item in payload.risks:
            evidence(item,item.ident,pending);valid=True
            factor,match=resolve_factor(item,pending,errors)
            if item.exposure is None or factor is None:pending.append(item.ident+'缺风险暴露或适用因子');valid=False
            if item.factor_mode=='verified_custom' and (not item.factor_source_ref or item.factor_effective_from is None):pending.append(item.ident+'缺报告期有效自定义因子来源');valid=False
            if payload.as_of and ((item.factor_effective_from and item.factor_effective_from>payload.as_of) or payload.as_of<date(2022,1,1)):pending.append(item.ident+'因子尚未在报告期生效');valid=False
            amount=item.exposure*factor if valid else None
            if amount is None:totals[item.risk]=None
            elif totals[item.risk] is not None:totals[item.risk]+=amount
            rows.append(dict(item=item.ident,current=number(amount),previous=None,unit='人民币元',formula='核实风险暴露×报告期适用风险因子；不自行估计因子',source_ref=item.source_ref,factor_match=match,applied_factor=number(factor)))
        for key in {r.risk for r in payload.risks}:
            expected=expected_totals.get(key)
            if expected is None or (not payload.insurance_source and not payload.risk_totals_source_ref):pending.append(key+'缺同期同主体独立主表风险汇总')
            elif totals[key] is None:pending.append(key+'存在缺失明细，不能计算主表差额')
            else:
                difference=totals[key]-expected;checks[key+'明细与主表差额']=number(difference)
                if difference:errors.append(key+'风险明细与主表汇总不一致')
        sheets=[dict(title='风险明细计算与独立汇总',rows=rows)];values={k:number(v) for k,v in totals.items()}
    else:
        bases=[s for s in payload.scenarios if s.kind=='base']
        if payload.stress_frequency=='annual':
            expected_dates={date(payload.year+i,12,31) for i in (1,2,3)}
            if not payload.required_stress_keys:pending.append('年度压力缺已核实现行方案的必测情景列表')
            if payload.as_of!=date(payload.year,12,31):pending.append('年度三年压力须以报告年末为基准')
        elif payload.as_of and payload.as_of.month in {3,6,9,12} and payload.as_of.day==calendar.monthrange(payload.as_of.year,payload.as_of.month)[1]:
            quarter=payload.as_of.month//3;month=3 if quarter==4 else (quarter+1)*3
            expected_dates={date(payload.as_of.year+(quarter==4),month,30 if month in (6,9) else 31)}
        else:expected_dates=set();pending.append('季度压力基准日须为明确季度末')
        if {s.forecast_date for s in payload.scenarios}!=expected_dates:pending.append('压力预测期末缺失或不覆盖规定下季度/未来三年，不能混用期间')
        for day in expected_dates:
            if len([s for s in bases if s.forecast_date==day])!=1:pending.append(str(day)+'须唯一基本情景')
            required=[s for s in payload.scenarios if s.kind=='required' and s.forecast_date==day]
            if payload.stress_frequency=='quarterly' and len(required)!=2:pending.append('ST01须两个有依据的必测风险情景')
            if payload.stress_frequency=='annual' and {s.key.split('/')[0] for s in required}!=set(payload.required_stress_keys):pending.append(str(day)+'年度必测列表与实际情景不一致')
        reverse_anchor=next((s for s in bases if s.forecast_date==min(expected_dates)),None) if expected_dates else None
        if payload.stress_frequency=='annual' and reverse_anchor and reverse_anchor.actual_capital is not None and reverse_anchor.minimum_capital and 1<=reverse_anchor.actual_capital/reverse_anchor.minimum_capital<=Decimal('1.5') and payload.reverse is None:pending.append('未来首年综合偿付率100%—150%须反向压力证据')
        for scenario in payload.scenarios:
            anchor=next((s for s in bases if s.forecast_date==scenario.forecast_date),None)
            evidence(scenario,scenario.key,pending)
            if not scenario.shock_description:pending.append(scenario.key+'缺风险因素及压力校准依据')
            if scenario.management_action and not scenario.management_action_source_ref:pending.append(scenario.key+'缺管理措施可执行性依据')
            values0=[scenario.actual_capital,scenario.core_capital,scenario.minimum_capital]
            if scenario.kind=='base':actual,core,minimum=values0
            elif anchor and all(v is not None for v in [anchor.actual_capital,anchor.core_capital,anchor.minimum_capital,scenario.actual_delta,scenario.core_delta,scenario.minimum_delta]):
                actual=anchor.actual_capital+scenario.actual_delta;core=anchor.core_capital+scenario.core_delta;minimum=anchor.minimum_capital+scenario.minimum_delta
                if any(v is not None for v in values0):errors.append(scenario.key+'压力情景不得同时手填结果与增量')
            else:actual=core=minimum=None;pending.append(scenario.key+'缺基本值或已核验压力增量')
            if any(v is None for v in [actual,core,minimum]) or minimum<=0:pending.append(scenario.key+'缺有效资本或正数最低资本');cr=tr=None
            else:
                cr=core/minimum;tr=actual/minimum
                if cr<Decimal('.5') or tr<1:warnings.append(str(scenario.forecast_date)+' '+scenario.key+'预测偿付比率低于监管底线，须落实风险管理方案')
            rows.append(dict(item=str(scenario.forecast_date)+' '+scenario.key,current=number(tr),previous=number(cr),unit='比值；综合/核心',formula='(基本资本+有符号压力影响)/(基本最低资本+有符号压力影响)',source_ref=scenario.source_ref,actual_capital=number(actual),core_capital=number(core),minimum_capital=number(minimum),core_surplus=number(core-minimum*Decimal('.5')) if core is not None and minimum is not None else None,total_surplus=number(actual-minimum) if actual is not None and minimum is not None else None))
        if payload.reverse:
            anchor=reverse_anchor
            reverse=payload.reverse;evidence(reverse,'反向压力',pending)
            if not anchor or any(v is None for v in [anchor.actual_capital,anchor.core_capital,anchor.minimum_capital,reverse.actual_loss_per_unit,reverse.core_loss_per_unit,reverse.minimum_increase_per_unit,reverse.linear_valid_to]):pending.append('反向压力缺基本值、线性敏感度或有效范围')
            else:
                for name,capital,loss,threshold in [('综合',anchor.actual_capital,reverse.actual_loss_per_unit,Decimal(1)),('核心',anchor.core_capital,reverse.core_loss_per_unit,Decimal('.5'))]:
                    denominator=loss+threshold*reverse.minimum_increase_per_unit
                    boundary=(capital-threshold*anchor.minimum_capital)/denominator if denominator>0 else None
                    if boundary is None or boundary<0 or boundary>reverse.linear_valid_to:pending.append(name+'反向压力在给定有效范围内没有可证阈值')
                    metrics.append(dict(label=name+'比率触及底线的线性压力幅度',value=number(boundary),formula='(基本资本−底线×基本最低资本)/(单位资本损失+底线×单位最低资本增加)',source_ref=reverse.source_ref))
        sheets=[dict(title='年度未来三年情景压力预测' if payload.stress_frequency=='annual' else 'ST01下季度压力预测',rows=rows)]
    pending=list(dict.fromkeys(pending));errors=list(dict.fromkeys(errors))
    return dict(year=payload.year,company=company.name if company else '未绑定企业的参数核验',version=VERSION,source_summary=source_summary,details_ready=not pending and not errors,filing_ready=False,whole_report_ready=False,scope='选定底稿',sheets=sheets,metrics=metrics,pending=pending,errors=errors,warnings=warnings,checks=checks,values=values,sources=[dict(title='规则Ⅱ官方公司及集团样表',url=CATALOG['source_page']),dict(title='2025一司一策过渡安排',url=TRANSITION),dict(title='压力测试附件（官网目录第10号，PDF原题第9号）',url=STRESS_SOURCE)],limitations=['就绪仅指当前选定表式/给定参数核验，不等同于全量C-ROSS或正式报送。','没有公开公式的明细仅保存核实输入；风险因子、巨灾模型、寿险风险情景和管理措施需外部核准底稿。','原集团表有缺失行号和重复合计歧义时保持待核实，不悄悄修正文义。','官方样表无宏执行或外链求值，缺失叶子不会作为零参与SUM。','集团原表金额单位为万元，公司明细按列名；风险汇总及压力参数采用人民币元。','本次未取得可核真的银行G01/G4全量表式，不以自编表替代。','2027资产负债管理办法届时生效，当前不提前套用；年度三年预测所用底层风险及非线性反向压力仍须完整专项资料。'])


def workspace_validate(raw_dict):return DetailsIn.model_validate(raw_dict).model_dump(mode='json')
def workspace_preview(db,raw_dict):
    with localcontext() as context:context.prec=60;return build_details(db,DetailsIn.model_validate(raw_dict))


def details_workbook(data):
    book=Workbook();first=book.active;first.title='范围与来源'
    for key in ('year','company','version','scope','details_ready','whole_report_ready','filing_ready'):first.append([{'year':'报告年度','company':'账套企业','version':'规则版本','scope':'本次范围','details_ready':'本底稿核验就绪','whole_report_ready':'全量监管报告就绪','filing_ready':'正式报送批准'}[key],str(data[key])])
    if data.get('source_summary'):
        for key,label in [('workspace_id','主表底稿编号'),('revision','主表修订'),('fingerprint','明确主表快照'),('current_fingerprint','当前主表快照'),('status_label','来源历史状态'),('stale','主表来源已变化'),('lines','核对子风险行次')]:first.append([label,str(data['source_summary'].get(key,''))])
    for text in data['pending']+data['errors']+data.get('warnings',[])+data['limitations']:first.append(['说明',text])
    for source in data['sources']:first.append([source['title'],source['url']])
    for index,sheet in enumerate(data['sheets']):
        ws=book.create_sheet((str(index+1)+' '+sheet['title'])[:31]);columns=sheet.get('columns')
        if columns:
            ws.append(['项目',*columns,'原表坐标','计算式','来源'])
            for row in sheet['rows']:ws.append([row['item'],*[row['cells'].get(c) for c in columns],'；'.join(row.get('column_coordinates',{}).values()),row['formula'],row['source_ref']])
        else:
            ws.append(['项目','本期/综合','比较期/核心','单位','计算式','来源'])
            for row in sheet['rows']:ws.append([row['item'],row.get('current'),row.get('previous'),row.get('unit'),row.get('formula'),row.get('source_ref')])
        ws.freeze_panes='B2'
    for sheet in book:
        for row in sheet:
            for cell in row:
                if isinstance(cell.value,str):cell.data_type='s'
    out=BytesIO();book.save(out);return out.getvalue()


def blank_inputs(ids):return [dict(table=tid,cell=cell,value=None,source_ref='',complete=False) for tid in ids for cell in coordinates(tid) if cell not in formulas(tid)]
def template(year=2026,db=None):
    default=next(t['id'] for t in TABLES.values() if t['sheet'].startswith('LT01'))
    blank=DetailsIn(year=year,table_ids=[default],cells=blank_inputs([default])).model_dump(mode='json')
    schema=DetailsIn.model_json_schema();schema['properties']['table_ids']['items']['enum']=list(TABLES)
    schema['$defs']['RiskLine']['properties']['asset_category']['enum']=list(FACTOR_INDEX)
    schema['$defs']['RiskLine']['properties']['s05_line']['enum']=['']+[f'1.3.{i}' for i in range(1,7)]+['1.4.1','1.4.2']
    return dict(active_fields={'official_grid':['table_ids','cells','import_sha256','group_net_assets','group_prudential_adjustment','group_statement_source_ref'],'risk_rollup':['insurance_source','risks','expected_risk_totals','risk_totals_source_ref','risk_totals_as_of','risk_totals_scope'],'stress':['scenarios','reverse','stress_frequency','required_stress_keys']},version=VERSION,title='保险监管明细、集团原表与压力底稿',blank=blank,input_schema=schema,synthetic=False,field_labels={**{t['id']:t['sheet'] for t in TABLES.values()},**{r[0]:r[2] for r in FACTOR_ROWS}},enum_labels={'official_grid':'官方明细及集团原表','risk_rollup':'给定因子风险明细汇总','stress':'ST01压力预测','company':'保险公司法人','group':'保险集团','market':'市场风险','credit':'信用风险','insurance':'保险风险','base':'基本情景','required':'必测风险因素','own':'自测风险因素'},importable_tables=[dict(value=t['id'],label=t['sheet']) for t in TABLES.values()],sources=[dict(title='官方公司及集团样表目录',url=CATALOG['source_page'])],factor_catalog=factor_catalog(),catalog=[dict(id=t['id'],title=t['sheet'],scope=t['scope'],rows=len(t['rows']),formula_count=t['formula_count'],source_sha256=t['source_sha256']) for t in TABLES.values()],examples=examples(year),notice='官方原文件被动外链在导入时忽略，外部依赖公式和宏仍拒绝；也可下载安全填写模板。官方59张公司明细及3张集团表可按已核真行列录入与受限公式计算；就绪仅限所选底稿。缺因子或原式歧义仍待补证。')


def examples(year):
    source='合成独立手算参数，不是企业实际报送'
    def yes(**items):return dict(source_ref=source,complete=True,**items)
    base=dict(year=year,as_of=f'{year}-12-31',scope='company',scope_source_ref=source,scope_complete=True,current_rules_source_ref=source,table_ids=[])
    risk=dict(base,mode='risk_rollup',risks=[yes(ident='SYN-A',factor_mode='verified_custom',risk='market',exposure='1000',factor='.1',factor_effective_from=f'{year}-01-01',factor_source_ref=source)],expected_risk_totals={'market':'100'},risk_totals_source_ref=source,risk_totals_as_of=f'{year}-12-31',risk_totals_scope='company')
    stress=dict(base,mode='stress',scenarios=[yes(key='基本',kind='base',actual_capital='150',core_capital='80',minimum_capital='100',shock_description=source),yes(key='必测一',kind='required',actual_delta='-20',core_delta='-10',minimum_delta='10',shock_description=source),yes(key='必测二',kind='required',actual_delta='-60',core_delta='-40',minimum_delta='0',shock_description=source)],reverse=yes(actual_loss_per_unit='1',core_loss_per_unit='1',minimum_increase_per_unit='0',linear_valid_to='100'))
    for scenario in stress['scenarios']:scenario['forecast_date']=f'{year+1}-03-31'
    return [dict(title='风险暴露1000乘已核实因子0.1',synthetic=True,input=risk,expected={'market':'100'},manual_answer='1000×0.1=100；独立主表风险资本100，差额0'),dict(title='两个季度必测压力与线性阈值',synthetic=True,input=stress,expected={'required1_total':'130/110','reverse_core':'30','reverse_total':'50'},manual_answer='必测一综合130/110、核心70/110；核心阈值(80−50)/1=30，综合(150−100)/1=50')]


router=APIRouter(prefix='/api/reports/regulatory-details',tags=['regulatory-details'],dependencies=[Depends(_read)])
@router.get('/template')
def get_template(year:int=Query(default=2026,ge=2022,le=2100)):return template(year)
@router.post('/preview')
def preview(payload:DetailsIn,db:Session=Depends(get_db)):return workspace_preview(db,payload.model_dump(mode='json'))
@router.post('/export-excel')
def export(payload:DetailsIn,db:Session=Depends(get_db)):
    return StreamingResponse(iter([details_workbook(workspace_preview(db,payload.model_dump(mode='json')))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="regulatory-details.xlsx"'})


@router.post('/import-excel')
async def import_excel(file:UploadFile=File(...),year:int=Form(...),table_ids:str=Form(...)):
    """只读取核真表式的数据叶子；不读取缓存公式值，不保存或确认事实。"""
    try:ids=json.loads(table_ids)
    except (TypeError,ValueError):raise HTTPException(422,'table_ids须为表式编号JSON数组')
    if not isinstance(ids,list) or not 1<=len(ids)<=5 or any(not isinstance(t,str) or t not in TABLES for t in ids) or len(set(ids))!=len(ids):raise HTTPException(422,'一次请选择1—5张不同的已核真表式')
    if not 2022<=year<=2100:raise HTTPException(422,'报告年度不正确')
    raw=await file.read(12*1024*1024+1)
    if len(raw)>12*1024*1024:raise HTTPException(413,'XLSX不能超过12MB，请按表式拆分')
    if not (file.filename or '').lower().endswith('.xlsx'):raise HTTPException(422,'仅支持已核真结构的xlsx，不接受xls/xlsm')
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            files=archive.infolist()
            if len(files)>600 or sum(i.file_size for i in files)>100*1024*1024 or any(i.file_size>30*1024*1024 or i.file_size>max(i.compress_size,1)*250 for i in files):raise ValueError('压缩包大小或压缩比异常')
            if any(i.flag_bits&1 or '..' in i.filename.split('/') or i.filename.startswith('/') or 'vbaproject' in i.filename.lower()  or i.filename.lower().endswith('.bin') for i in files):raise ValueError('不接受加密、宏、外部链接或异常路径')
        ignored_external_links=sum(bool(re.fullmatch(r'xl/externalLinks/externalLink[0-9]+\.xml',i.filename)) for i in files)
        book=load_workbook(BytesIO(raw),data_only=False,keep_links=False)
        from .insurance_regulatory_forms import TABLES as MAIN_TABLES
        allowed={t['sheet'] for t in TABLES.values()}|{t['sheet'] for t in MAIN_TABLES.values()}|{'Database','AceSol','目录'}
        if any(name not in allowed for name in book.sheetnames):raise ValueError('存在未核真工作表，请使用官方结构或按表拆分')
        digest=hashlib.sha256(raw).hexdigest();inputs=[];date_candidates=set();entity_candidates=set()
        for tid in ids:
            table=TABLES[tid]
            if table['sheet'] not in book.sheetnames:raise ValueError('缺核验工作表：'+table['sheet'])
            ws=book[table['sheet']];expected=coordinates(tid);forms=formulas(tid)
            for row in table['rows']:
                label=ws.cell(row['row'],2).value
                actual_line=ws.cell(row['row'],1).value
                if actual_line is None or str(actual_line).strip()!=row['line']:raise ValueError('官方行次缺失或被改变：'+table['sheet']+' A'+str(row['row']))
                if not row['item'].startswith('待填明细') and (label is None or str(label).strip()!=row['item']):raise ValueError('项目名称或行次被改变：'+table['sheet']+' B'+str(row['row']))
            for cell,metadata in expected.items():
                data=ws[cell];known=forms.get(cell)
                if known and not known.startswith('SEMANTIC:'):
                    if data.data_type!='f' or data.value.lstrip('=').replace('$','').replace(' ','')!=known.replace('$','').replace(' ',''):raise ValueError('官方计算公式被改写：'+table['sheet']+' '+cell)
                    continue
                if known:continue
                if data.data_type=='f':raise ValueError('数值叶子不得含输入公式：'+table['sheet']+' '+cell)
                if data.data_type=='e':raise ValueError('输入含Excel错误：'+cell)
                value=None;text=None
                if data.value not in (None,''):
                    if metadata.get('kind')=='text':text=data.value.isoformat() if hasattr(data.value,'isoformat') else str(data.value)
                    else:
                        if isinstance(data.value,bool):raise ValueError('数值列不得为布尔值')
                        value=str(Decimal(str(data.value)))
                inputs.append(dict(table=tid,cell=cell,value=value,text_value=text,source_ref='导入SHA256:'+digest+'；'+table['sheet']+'!'+cell,complete=False))
            for row in ws.iter_rows(min_row=1,max_row=6,max_col=min(ws.max_column,12)):
                for cell in row:
                    if cell.value is not None:
                        found=re.search(r'(?:公司|集团|报告单位)名称[：:]\s*([^\n]+)',str(cell.value))
                        if found:
                            entity=re.split(r'\s{2,}|20\d{2}[-年/]',found[1])[0].strip(' _＿-')
                            if len(entity)>1 and not re.fullmatch(r'[ _＿年月日—-]+',entity):entity_candidates.add(entity)
                        for match in re.findall(r'(20\d{2})[-年/](\d{1,2})[-月/](\d{1,2})',str(cell.value)):
                            try:date_candidates.add(date(*map(int,match)).isoformat())
                            except ValueError:pass
        if len(entity_candidates)>1:raise ValueError('选定工作表含不同公司/集团名称，须拆分核对')
        scope='group' if all(TABLES[t]['scope']=='group' for t in ids) else 'company' if all(TABLES[t]['scope']=='company' for t in ids) else 'unconfirmed'
        if scope=='unconfirmed':raise ValueError('公司与集团表不得合并导入同一底稿')
        payload=DetailsIn(year=year,table_ids=ids,cells=inputs,scope=scope,import_sha256=digest).model_dump(mode='json')
        if len(json.dumps(payload).encode())>2*1024*1024:raise ValueError('导入资料超过2MB，请拆分更少表式')
        return dict(payload=payload,synthetic=False,source_sha256=digest,ignored_external_links=ignored_external_links,date_candidates=sorted(date_candidates),entity_candidates=sorted(entity_candidates),notice=('已在内存忽略'+str(ignored_external_links)+'条被动外链元数据，不跟随URL、不用外链缓存。' if ignored_external_links else '')+'已提取实际叶子，未采用公式缓存；报告日期、主体和叶子完整性均未自动确认，请按原文件核验。')
    except (ValueError,zipfile.BadZipFile,KeyError,TypeError,ArithmeticError) as error:raise HTTPException(422,'无法导入官方表式：'+str(error))


def template_workbook(ids):
    """生成同坐标安全填写副本；不复制官方文件的外链/缓存/插件。"""
    book=Workbook();book.remove(book.active)
    for tid in ids:
        table=TABLES[tid];ws=book.create_sheet(table['sheet'])
        ws['A1']='已核真官方结构安全填写模板；表式 '+tid+'；来源SHA256 '+table['source_sha256']
        ws['A2']='官方名称：'+table['sheet']
        ws['A3']='原集团表：万元及百分比' if table['scope']=='group' else '公司明细：金额为人民币元，比例为小数；日期及文字按列名'
        header=min(r['row'] for r in table['rows'])-1
        ws.cell(header,1,'行次');ws.cell(header,2,'项目')
        for row in table['rows']:
            ws.cell(row['row'],1,row['line']);ws.cell(row['row'],2,row['item'])
            if table['scope']=='group':ws.cell(row['row'],3,row.get('source_expression') or '')
            for item in row['cells']:
                target=ws[item['cell']]
                ws.cell(header,target.column,item['column'])
                if item['formula']:target.value='='+item['formula']
                else:target.number_format='0.########' if item['kind']=='number' else '@'
        ws.freeze_panes='C'+str(header+1);ws.column_dimensions['A'].width=12;ws.column_dimensions['B'].width=55
        for col in 'CDEFGHIJKLMNOPQRSTUVWXYZ':ws.column_dimensions[col].width=24
    out=BytesIO();book.save(out);return out.getvalue()


@router.get('/template-excel')
def safe_template_excel(table_ids:str=Query(...)):
    try:ids=json.loads(table_ids)
    except (ValueError,TypeError):raise HTTPException(422,'table_ids须为表式编号JSON数组')
    if not isinstance(ids,list) or not 1<=len(ids)<=5 or any(not isinstance(t,str) or t not in TABLES for t in ids) or len(set(ids))!=len(ids):raise HTTPException(422,'请选择1—5张不同已核验表式')
    return StreamingResponse(iter([template_workbook(ids)]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="safe-regulatory-input.xlsx"'})


def linked_insurance_source(db,payload,pending):
    from .report_workspace import ReportingWorkspace,_view
    ref=payload.insurance_source
    if db is None:pending.append('主表引用须在实际账套核验');return {},None
    row=db.scalar(select(ReportingWorkspace).where(ReportingWorkspace.tenant_id==_tenant(),ReportingWorkspace.id==ref.workspace_id))
    if row is None or row.kind!='insurance_regulatory' or row.year!=payload.year:
        pending.append('关联主表不存在、非本账套/年度或类型不符');return {},dict(workspace_id=ref.workspace_id,available=False)
    data=_view(db,row)
    summary=dict(workspace_id=row.id,revision=row.revision,fingerprint=row.fingerprint,current_fingerprint=data.get('current_fingerprint'),stale=data['stale'],synthetic=row.synthetic,status=row.status,status_label=data['status_label'],lines=ref.lines)
    if row.revision!=ref.revision or row.fingerprint!=ref.fingerprint:pending.append('关联主表修订或快照已变化，请重新选择来源');return {},summary
    if row.synthetic or data['stale'] or not data['ready']:pending.append('关联主表为演示、过期或尚未完成核验');return {},summary
    raw=row.payload
    if raw.get('scope')!='company' or payload.scope!='company' or raw.get('current',{}).get('as_of')!=(payload.as_of.isoformat() if payload.as_of else None):
        pending.append('关联主表与风险明细的实际报告期或主体范围不符');return {},summary
    for item in payload.risks:
        mapped=(FACTOR_MAIN_LINES.get(item.asset_category) if item.factor_mode=='catalog' else item.s05_line)
        if item.factor_mode=='catalog' and item.s05_line and item.s05_line!=mapped:pending.append(item.ident+'手填主表子风险行与默认类别不一致');return {},summary
        if not mapped or mapped not in ref.lines.get(item.risk,[]):pending.append(item.ident+'的实际子风险类别未与关联S05行次一致，不能仅凭金额相等核销');return {},summary
    result=data['result'];sheet=next((s for s in result['sheets'] if s.get('code')=='S05'),None)
    if sheet is None:pending.append('关联主表缺S05实际计算');return {},summary
    rows={r['line']:r for r in sheet['rows']};expected={}
    for risk in {r.risk for r in payload.risks}:
        lines=ref.lines.get(risk)
        if not lines:pending.append(risk+'缺分散前具体子风险行次；保险风险不能直接对净额');continue
        amounts=[rows[line].get('current') if line in rows else None for line in lines]
        if any(v is None for v in amounts):pending.append(risk+'关联主表子风险金额尚未具备');continue
        expected[risk]=sum((Decimal(v) for v in amounts),ZERO)
    if set(ref.lines)-{r.risk for r in payload.risks}:pending.append('关联主表包含未参与明细核验的子风险类别')
    return expected,summary


def source_options(db,year):
    from .report_workspace import ReportingWorkspace,_view
    rows=db.scalars(select(ReportingWorkspace).where(ReportingWorkspace.tenant_id==_tenant(),ReportingWorkspace.kind=='insurance_regulatory',ReportingWorkspace.year==year).order_by(ReportingWorkspace.id.desc()).limit(100)).all()
    output=[]
    for row in rows:
        data=_view(db,row)
        output.append(dict(line_labels={r['line']:r['item'] for sheet in (data.get('result') or {}).get('sheets',[]) if sheet.get('code')=='S05' for r in sheet['rows'] if r['line'] in {'1.3.1','1.3.2','1.3.3','1.3.4','1.3.5','1.3.6','1.4.1','1.4.2'}},workspace_id=row.id,title=row.title,revision=row.revision,fingerprint=row.fingerprint,stale=data['stale'],ready=data['ready'] and not row.synthetic,synthetic=row.synthetic,as_of=row.payload.get('current',{}).get('as_of'),scope=row.payload.get('scope'),allowed_lines={'market':[f'1.3.{i}' for i in range(1,7)],'credit':['1.4.1','1.4.2']}))
    return output


@router.get('/insurance-sources')
def insurance_sources(year:int=Query(default=2026,ge=2022,le=2100),db:Session=Depends(get_db)):return source_options(db,year)
