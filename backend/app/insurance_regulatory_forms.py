"""偿二代Ⅱ公司S01—S05官方主表、跨表核验与2023差异化资本规则。"""
import ast
from copy import deepcopy
from datetime import date
from decimal import Decimal,localcontext
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Literal

from fastapi import APIRouter,Depends,HTTPException,Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel,ConfigDict,Field,model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .database import get_db
from .financial_rules import _tenant
from .report_disclosures import _read
from .sector_reports import _sector
from .regulatory_workpapers import _ledger

VERSION='2026.12.4-insurance-regulatory-1'
CATALOG=json.loads(Path(__file__).with_name('insurance_regulatory_catalog.json').read_text())
SOURCE=CATALOG['source_page']
OPTIMIZATION='https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=1126915'
RULE2='https://www.nfra.gov.cn/chinese/docfile/2022/0923ff1e39384a72aeccca24930ad40d.pdf'
TABLES={t['code']:t for t in CATALOG['main_tables']}
ROWS={(t['code'],r['line']):r for t in TABLES.values() for r in t['rows']}
EXCEL={(t['code'],r['excel_row']):r for t in TABLES.values() for r in t['rows']}
SHEETS={t['sheet']:t['code'] for t in TABLES.values()}
ZERO=Decimal(0)


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False,str_strip_whitespace=True)


class InsuranceCell(Strict):
    table:Literal['S01','S02','S03','S04','S05']=Field(title='官方主表编号')
    line:str=Field(title='官方行次',min_length=1,max_length=20)
    column:Literal['value','book','adjustment','recognized']='value'
    value:Decimal|None=Field(default=None,title='人民币元；调整扣减按有符号金额',max_digits=24,decimal_places=6)
    source_ref:str=Field(default='',title='原始明细及监管认定依据',max_length=1000)
    complete:bool=Field(default=False,title='单项口径与完整性已核实')

    @model_validator(mode='after')
    def known(self):
        if (self.table,self.line) not in ROWS:raise ValueError('不是已核验官方主表行次')
        if (self.table=='S03')!=(self.column!='value'):raise ValueError('认可资产表须明确账面/有符号非认可调整/认可列，其他表只填数值列')
        return self


class InsurancePeriod(Strict):
    as_of:date|None=Field(default=None,title='季度报告期末')
    cells:list[InsuranceCell]=Field(default_factory=list,title='单项监管输入（未知留空）',max_length=1000)
    ledger_scope_confirmed:bool=Field(default=False,title='完整账簿与本保险法人范围一致')
    source_ref:str=Field(default='',title='账簿及主表口径依据',max_length=1000)
    risk_rating:Literal['A','B','C','D']|None=Field(default=None,title='本期监管风险综合评级')
    rating_as_of:date|None=Field(default=None,title='风险评级所属期末')
    rating_source_ref:str=Field(default='',title='监管评级原文依据',max_length=1000)
    size_factor_override:Literal['0.90','0.95','1.00']|None=Field(default=None,title='恰在规模分界时经核定的系数')
    size_factor_source_ref:str=Field(default='',title='规模边界口径核定依据',max_length=1000)

    @model_validator(mode='after')
    def unique(self):
        if len({(c.table,c.line,c.column) for c in self.cells})!=len(self.cells):raise ValueError('同一期同表行列不能重复')
        return self


class InsuranceRegulatoryIn(Strict):
    year:int=Field(ge=2022,le=2100,title='季度报告年度')
    insurance_type:Literal['unconfirmed','property','life','reinsurance']='unconfirmed'
    organization_type:Literal['unconfirmed','company','mutual']='unconfirmed'
    organization_source_ref:str=Field(default='',title='保险公司或相互保险组织法律形式依据',max_length=1000)
    company_type_source_ref:str=Field(default='',title='保险业务许可类型依据',max_length=1000)
    unit:Literal['CNY_yuan']='CNY_yuan'
    scope:Literal['unconfirmed','company','group']='unconfirmed'
    scope_source_ref:str=Field(default='',title='公司/集团监管报告主体依据',max_length=1000)
    current:InsurancePeriod=Field(default_factory=InsurancePeriod,title='本季度末')
    previous:InsurancePeriod=Field(default_factory=InsurancePeriod,title='上季度可比期末')
    latest_rules_reviewed:bool=Field(default=False,title='已核实报告期适用规则及个别监管安排')
    latest_rules_source_ref:str=Field(default='',title='适用规则及个别安排依据',max_length=1000)


def _source_formula(table,row,col):
    formula=row['source_formulas'].get(col)
    if not formula and table=='S05' and row['line'] in {'1','1.1'} and col=='C':
        formula=row['source_formulas'].get('D','').replace('D','C')
    return formula


def required_inputs():
    out=[]
    for table,t in TABLES.items():
        for row in t['rows']:
            if table=='S01':continue
            if table=='S05' and row['line']=='1.5':continue # 规则第2号相关系数矩阵自动计算
            if table=='S02' and row['line']=='1.1':continue # 精确账内净资产
            for key,col in ([('book','C'),('adjustment','D')] if table=='S03' else [('value','C')]):
                if not _source_formula(table,row,col):out.append(dict(table=table,line=row['line'],column=key,item=row['item']))
    return out


def _safe_formula(formula,table,value):
    """仅解释已随源码核验的主表算术，不执行输入公式、宏、外链或Excel脚本。"""
    if formula.startswith('IF('):
        m=re.fullmatch(r'IF\(([CD]\d+)=0,"",(.+)\)',formula)
        if not m:return None
        den=value(table,m[1]);return None if den is None or den==0 else _safe_formula(m[2],table,value)
    refs={}
    def token(v):
        key=f'v{len(refs)}';refs[key]=v;return key
    def range_replace(m):
        c,a,d,b=m.groups()
        if c!=d:return token(None)
        return ','.join(token(value(table,c+str(i))) for i in range(int(a),int(b)+1))
    text=re.sub(r'([CD])([0-9]+):([CD])([0-9]+)',range_replace,formula)
    def cross(m):return token(value(SHEETS.get(m[1],''),m[2]))
    text=re.sub(r"'([^']+)'!([CDEFGH][0-9]+)",cross,text)
    text=re.sub(r'\b([CDEFGH][0-9]+)\b',lambda m:token(value(table,m[1])),text)
    def visit(n):
        if isinstance(n,ast.Expression):return visit(n.body)
        if isinstance(n,ast.Name):return refs.get(n.id)
        if isinstance(n,ast.Constant) and type(n.value) in (int,float):return Decimal(str(n.value))
        if isinstance(n,ast.UnaryOp) and isinstance(n.op,(ast.USub,ast.UAdd)):
            a=visit(n.operand);return None if a is None else -a if isinstance(n.op,ast.USub) else a
        if isinstance(n,ast.BinOp) and isinstance(n.op,(ast.Add,ast.Sub,ast.Mult,ast.Div)):
            a,b=visit(n.left),visit(n.right)
            if a is None or b is None:return None
            if isinstance(n.op,ast.Add):return a+b
            if isinstance(n.op,ast.Sub):return a-b
            if isinstance(n.op,ast.Mult):return a*b
            return None if b==0 else a/b
        if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id in {'SUM','MIN'}:
            vals=[visit(x) for x in n.args]
            return None if not vals or any(x is None for x in vals) else sum(vals,ZERO) if n.func.id=='SUM' else min(vals)
        return None
    try:return visit(ast.parse(text,mode='eval'))
    except (ValueError,SyntaxError,ArithmeticError):return None


class _Engine:
    def __init__(self,db,p,kind,label,pending,errors):
        self.p=p;self.kind=kind;self.label=label;self.pending=pending;self.errors=errors
        self.ledger=_ledger(db,p.as_of);self.inputs={(c.table,c.line,c.column):c for c in p.cells}
        self.cache={};self.active=set();self.rows=[]
        if not p.as_of or p.as_of<date(2022,1,1):pending.append(label+'须明确规则Ⅱ适用的2022年后季度期末')
        if p.as_of and (p.as_of.month,p.as_of.day) not in {(3,31),(6,30),(9,30),(12,31)}:pending.append(label+'不是季度期末日期')
        if not p.ledger_scope_confirmed or not p.source_ref:pending.append(label+'须确认完整账簿及监管主体')
        if self.ledger['assets'] is None:pending.append(label+'缺完整已过账账簿，不补零')
        if self.ledger.get('difference',ZERO)!=0:errors.append(label+'账簿资产负债权益不平衡')
        if not p.risk_rating or not p.rating_source_ref or p.rating_as_of!=p.as_of:pending.append(label+'缺本季度监管评级及原文')
        if p.risk_rating in {'C','D'}:errors.append(label+'风险综合评级低于B，偿付能力不达标')
        self.factor=self._factor()

    def _factor(self):
        assets=self.ledger['assets']
        if not self.p.as_of or self.p.as_of<date(2023,9,10):return Decimal(1)
        if assets is None or self.kind=='unconfirmed':return None
        low,high=(Decimal(50_000_000_000),Decimal(500_000_000_000)) if self.kind=='life' else (Decimal(10_000_000_000),Decimal(200_000_000_000))
        if assets in (low,high):
            if self.p.size_factor_override is None or not self.p.size_factor_source_ref:
                self.pending.append(self.label+'总资产恰处2023规模分界，须核定边界口径');return None
            allowed={Decimal('.90'),Decimal('.95')} if assets==low else {Decimal('.95'),Decimal('1.00')}
            chosen=Decimal(self.p.size_factor_override)
            if chosen not in allowed:
                self.errors.append(self.label+'规模边界核定系数只能选该边界相邻区间，不能跨档降低资本')
                return None
            return chosen
        expected=Decimal('.90') if assets<low else Decimal('.95') if assets<high else Decimal(1)
        if self.p.size_factor_override is not None and Decimal(self.p.size_factor_override)!=expected:
            self.errors.append(self.label+'规模系数人工值与自动适用区间不一致')
        return expected

    def input(self,t,row,column):
        c=self.inputs.get((t,row['line'],column))
        if not c or c.value is None or not c.complete or not c.source_ref:
            self.pending.append(self.label+' '+t+' '+row['line']+' '+row['item']+' '+column+'缺单项金额及来源');return None
        if t=='S03' and column=='adjustment' and c.value>0:
            self.errors.append(self.label+' S03非认可调整按原式账面+调整填有符号扣减，不能正数增加认可资产')
        if t=='S02' and row['line'] in {'1.2.1','1.2.3','1.2.4','2.4','3.8','4.3'} and c.value>0:
            self.errors.append(self.label+' S02 '+row['line']+'扣减项须按原SUM公式填负数')
        if t in {'S04','S05'} and c.value<0:self.errors.append(self.label+' '+t+' '+row['line']+'风险/负债金额不能为负数')
        return c.value

    def cell(self,t,ref):
        key=t,ref
        if key in self.cache:return self.cache[key]
        if key in self.active:self.errors.append('主表公式循环引用');return None
        self.active.add(key);col=ref[0];row=EXCEL.get((t,int(ref[1:])))
        if not row:self.active.remove(key);return None
        line=row['line'];formula=_source_formula(t,row,col);v=None
        if t=='S01' and line in {'1','2','3','3.1','3.2','3.3','3.4','4','4.1','4.1.1'}:
            dest={'1':('S03','E53'),'2':('S04','C33'),'3':('S02','C34'),'3.1':('S02','C5'),'3.2':('S02','C16'),'3.3':('S02','C21'),'3.4':('S02','C30'),'4':('S05','C37'),'4.1':('S05','C5'),'4.1.1':('S05','C6')}[line];v=self.cell(*dest)
        elif t=='S02' and line=='1.1':v=self.ledger['net_assets']
        elif t=='S05' and line=='1.5':
            refs=['C6','C11','C15','C23'] if self.kind in {'life','reinsurance'} else ['C11','C15','C23']
            matrix=([[1,'.2','.3','.15'],['.2',1,'.1','.1'],['.3','.1',1,'.35'],['.15','.1','.35',1]] if self.kind=='life' else [[1,'.1','.3','.15'],['.1',1,'.1','.15'],['.3','.1',1,'.27'],['.15','.15','.27',1]] if self.kind=='reinsurance' else [[1,'.1','.15'],['.1',1,'.27'],['.15','.27',1]])
            parts=[self.cell('S05',r) for r in refs]
            if all(x is not None for x in parts) and self.kind!='unconfirmed':
                quadratic=sum((a*b*Decimal(str(matrix[i][j])) for i,a in enumerate(parts) for j,b in enumerate(parts)),ZERO)
                if quadratic>=0:v=sum(parts,ZERO)-quadratic.sqrt()
                else:self.errors.append(self.label+'风险相关矩阵二次型为负')
        elif formula:v=_safe_formula(formula,t,self.cell)
        elif t=='S03' and col=='E':
            a,b=self.cell(t,'C'+str(row['excel_row'])),self.cell(t,'D'+str(row['excel_row']))
            v=None if a is None or b is None else a+b
        else:v=self.input(t,row,{'C':'book','D':'adjustment','E':'recognized'}[col] if t=='S03' else 'value')
        if t=='S05' and line=='1' and col=='C':
            self.raw_quantified=v
            v=None if v is None or self.factor is None else v*self.factor
        # 以推导值为准；输入汇总只用于对照，禁止覆盖账内/公式。
        column={'C':'book','D':'adjustment','E':'recognized'}[col] if t=='S03' else 'value'
        supplied=self.inputs.get((t,line,column))
        if (formula or (t=='S05' and line=='1.5') or t=='S01' or (t=='S02' and line=='1.1') or (t=='S03' and col=='E')) and supplied and supplied.value is not None:
            if not supplied.complete or not supplied.source_ref:self.pending.append(self.label+' '+t+' '+line+'汇总对照缺依据')
            if v is not None and abs(v-supplied.value)>Decimal('.01'):self.errors.append(self.label+' '+t+' '+line+'填报值与账内/公式不一致，未覆盖计算值')
        if v is not None and (t in {'S03','S04','S05'}) and col in {'C','E'} and v<0:self.errors.append(self.label+' '+t+' '+line+'认可/风险结果为负，需核验明细')
        self.cache[key]=v;self.active.remove(key);return v

    def run(self):
        for t,tab in TABLES.items():
            for row in tab['rows']:
                for col in ('C','D','E') if t=='S03' else ('C',):self.cell(t,col+str(row['excel_row']))
        def check(a,b,title):
            if a is None or b is None:self.pending.append(self.label+' '+title+'缺勾稽数据')
            elif abs(a-b)>Decimal('.01'):self.errors.append(self.label+' '+title+'差额 '+str(a-b))
        check(self.cell('S03','C53'),self.ledger['assets'],'S03账面资产合计与总账')
        a,b=self.cell('S03','E53'),self.cell('S04','C33')
        check(None if a is None or b is None else a-b,self.cell('S02','C34'),'S03认可资产减S04认可负债与S02实际资本')
        mincap=self.cell('S05','C37');core1,core2=self.cell('S02','C5'),self.cell('S02','C16');capital=self.cell('S02','C34')
        if mincap is None or mincap<=0:self.pending.append(self.label+'最低资本缺失或非正，0/0不能标达标')
        else:
            if core1 is not None and core2 is not None and (core1+core2)/mincap<Decimal('.5'):self.errors.append(self.label+'核心偿付能力低于50%')
            if capital is not None and capital/mincap<1:self.errors.append(self.label+'综合偿付能力低于100%')
        return self


def build_insurance(db,payload):
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant()))
    if not company or company.accounting_standard!='企业会计准则' or _sector(company)!='insurance':raise HTTPException(409,'仅适用于企业准则且行业明确为保险的账套')
    if company.currency not in ('人民币','RMB','CNY'):raise HTTPException(409,'保险监管主表仅接受人民币元')
    pending=[];errors=[]
    if payload.year>2026:pending.append('官方样表及叠加规则已核验至2026年度，未来版本须补核')
    if payload.organization_type=='unconfirmed' or not payload.organization_source_ref:pending.append('须确认保险公司/相互保险组织法律形式及资本限额适用')
    if payload.insurance_type=='unconfirmed' or not payload.company_type_source_ref:pending.append('须确认财产险/人身险/再保险许可类型')
    if payload.scope!='company' or not payload.scope_source_ref:pending.append('当前计算仅公司S01—S05；集团附件10使用不同口径，不以公司表替代')
    if not payload.latest_rules_reviewed or not payload.latest_rules_source_ref:pending.append('缺报告期适用规则、过渡与个别安排核验')
    a,b=payload.current.as_of,payload.previous.as_of
    if a and a.year!=payload.year:pending.append('报告年度与本季度日期不一致')
    if a and b:
        previous_month=(a.month-3) or 12;previous_year=a.year-1 if a.month==3 else a.year
        last_day={3:31,6:30,9:30,12:31}[previous_month] if previous_month in {3,6,9,12} else None
        if last_day is None or b!=date(previous_year,previous_month,last_day):pending.append('第18号规则要求上季度可比数，当前日期不是相邻季度')
    with localcontext() as ctx:
        ctx.prec=40
        engines={k:_Engine(db,p,payload.insurance_type,label,pending,errors).run() for k,p,label in [('current',payload.current,'本季度'),('previous',payload.previous,'上季度')]}
    # 第1号第41条资本限额与2023通知的未来盈余40%上限；相互保险组织另有核心二级豁免。
    for label,eng in engines.items():
        c1,c2,s1,s2=[eng.cell('S02',ref) for ref in ['C5','C16','C21','C30']]
        if all(v is not None for v in [c1,c2,s1,s2]):
            core=c1+c2
            if s1+s2>core:errors.append(label+'附属资本超过核心资本100%')
            if payload.organization_type!='mutual' and c2>core*Decimal('.30'):errors.append(label+'核心二级资本超过核心资本30%')
            if s2>core*Decimal('.25'):errors.append(label+'附属二级资本超过核心资本25%')
            future=[eng.cell('S02',ref) for ref in ['C13','C18']]
            cap=Decimal('.40') if eng.p.as_of and eng.p.as_of>=date(2023,9,10) else Decimal('.35')
            if all(v is not None for v in future) and sum(future,ZERO)>core*cap:errors.append(label+'计入核心资本的保单未来盈余超过'+str(cap*100)+'%上限')
    sheets=[]
    for t,tab in TABLES.items():
        rows=[]
        for row in tab['rows']:
            n=row['excel_row'];r=dict(item=row['item'],line=row['line'],source_excel_row=n,source_formulas=row['source_formulas'],formula='官方Excel主表公式；2023系数仅作用S05量化风险最低资本',source_ref=CATALOG['company_xlsx'])
            for k,eng in engines.items():r[k]=None if eng.cache.get((t,('E' if t=='S03' else 'C')+str(n))) is None else str(eng.cache[(t,('E' if t=='S03' else 'C')+str(n))])
            if t=='S03':
                for k,eng in engines.items():r[k+'_columns']={name:None if eng.cache.get((t,col+str(n))) is None else str(eng.cache[(t,col+str(n))]) for name,col in [('book','C'),('adjustment','D'),('recognized','E')]}
            if t=='S01' and row['line'] in {'6','8'}:
                r['unit']='比值（页面百分比需×100）'
            else:r['unit']='人民币元'
            rows.append(r)
        sheets.append(dict(title=tab['sheet'],code=t,rows=rows))
    return dict(year=payload.year,company=company.name,version=VERSION,sheets=sheets,pending=list(dict.fromkeys(pending)),errors=list(dict.fromkeys(errors)),
        insurance_ready=not pending and not errors,filing_ready=False,catalog=CATALOG['tables'],
        size_factors={k:None if e.factor is None else str(e.factor) for k,e in engines.items()},
        raw_quantified_capital={k:None if getattr(e,'raw_quantified',None) is None else str(e.raw_quantified) for k,e in engines.items()},
        ledger_sources={k:e.ledger['sources'] for k,e in engines.items()},
        sources=[dict(title='偿二代Ⅱ公司Excel样表',url=CATALOG['company_xlsx']),dict(title='2023优化通知（仅量化部分适用规模折减）',url=OPTIMIZATION),dict(title='第2号最低资本规则',url=RULE2)],
        source_hash=CATALOG['company_sha256'],limitations=['公司官方64张业务表已建立目录，本版计算S01—S05五主表161行，其他明细表和集团3张表仍须专门资料，不声称全量报告就绪',
          '原样表S02扣减项置于SUM、S03认可价值=账面+非认可调整，须使用有符号扣减；不执行缓存零值、隐藏插件或外部链接',
          '原S01核心偿付能力溢额公式为核心资本减最低资本，原式保留；50%法定比率另行独立核验，不暗改原样表',
          'S05量化风险分散按第2号第16—18条相关系数矩阵计算，不能由任意手填分散额降低资本；各风险子项仍需合规计量底稿',
          '原样表缺的本期S05量化/寿险汇总公式按相邻期结构补齐并明示；未知明细不会被SUM忽略为零',
          '2023规模折减仅作用第2号第15条量化资本，控制风险及附加资本不随整体打折；风险因子明细优化仍需对应外部核验底稿'])


def workspace_validate(raw_dict):return InsuranceRegulatoryIn.model_validate(raw_dict).model_dump(mode='json')
def workspace_preview(db,raw_dict):return build_insurance(db,InsuranceRegulatoryIn.model_validate(raw_dict))


def insurance_workbook(data):
    book=Workbook();ws=book.active;ws.title='口径与版本'
    for row in [('企业',data['company']),('年度',data['year']),('版本',data['version']),('官方源SHA256',data['source_hash']),('范围','公司S01—S05核验底稿，非全量监管报送')]:ws.append(row)
    for s in data['sources']:ws.append([s['title'],s['url']])
    for sheet in data['sheets']:
        w=book.create_sheet(sheet['title']);w.append(['官方行次','项目','本季度','上季度','单位','原始Excel公式','本期账面','本期有符号调整','本期认可','上期账面','上期有符号调整','上期认可'])
        for r in sheet['rows']:
            w.append([r['line'],r['item'],r['current'],r['previous'],r['unit'],json.dumps(r['source_formulas'],ensure_ascii=False),*[r.get(k+'_columns',{}).get(n) for k in ['current','previous'] for n in ['book','adjustment','recognized']]])
    w=book.create_sheet('明细表目录');w.append(['主体','表名','可计算','公开公式数量'])
    for t in data['catalog']:w.append([t['scope'],t['sheet'],str(t['supported']),t['formula_count']])
    w=book.create_sheet('缺证及差异')
    for key in ('pending','errors','limitations'):
        for v in data[key]:w.append([key,v])
    for sheet in book:
        for cells in sheet:
            for cell in cells:
                if isinstance(cell.value,str):cell.data_type='s'
    stream=BytesIO();book.save(stream);return stream.getvalue()


def _example(raw):
    ex=deepcopy(raw)
    ex.update(insurance_type='property',company_type_source_ref='SYN-财险法人许可',organization_type='company',organization_source_ref='SYN-保险公司法人设立文件',
        scope='company',scope_source_ref='SYN-保险法人范围',latest_rules_reviewed=True,latest_rules_source_ref='SYN-2026适用及2023优化核查')
    for p in [ex['current'],ex['previous']]:
        p.update(ledger_scope_confirmed=True,source_ref='SYN-完整隔离账簿',risk_rating='A',rating_as_of=p['as_of'],rating_source_ref='SYN-季度监管评级')
        for c in p['cells']:c.update(value='0',source_ref='SYN-该单项无业务已逐项核对',complete=True)
        cells={(x['table'],x['line'],x['column']):x for x in p['cells']}
        for key,value in [(('S03','1.2','book'),'2500000000'),(('S04','2.4','value'),'1500000000'),(('S05','1.3.1','value'),'200000000'),(('S05','2','value'),'10000000'),(('S05','3.4','value'),'5000000')]:cells[key]['value']=value
    return dict(title='官方S01—S05独立手算合成案例',synthetic=True,input=ex,
        expected=dict(required_ledger='两期资产2500000000、负债1500000000、净资产1000000000且日期范围一致',unadjusted_quantified='200000000',size_factor='0.90',minimum_capital='195000000',actual_capital='1000000000',comprehensive_ratio='1000000000/195000000'),
        notice='只用于隔离验证；全零项仅在此合成例有逐项标准答案，业务空白模板保留未知，不将例子写入真实账簿。')


def template(year=2026,db=None):
    raw=InsuranceRegulatoryIn(year=year).model_dump(mode='json')
    for period,day in [('current',date(year,12,31)),('previous',date(year,9,30))]:
        raw[period]['as_of']=day.isoformat();raw[period]['cells']=[dict(table=x['table'],line=x['line'],column=x['column'],value=None,source_ref='',complete=False) for x in required_inputs()]
    return dict(title='保险公司偿付能力季度报告官方主表',version=VERSION,blank=raw,input_schema=InsuranceRegulatoryIn.model_json_schema(),field_labels={t+'.'+r['line']:r['item'] for t,tab in TABLES.items() for r in tab['rows']},
        catalog=CATALOG['tables'],table_titles={t:tab['sheet'] for t,tab in TABLES.items()},column_labels={'value':'监管金额','book':'账面金额','adjustment':'有符号非认可调整','recognized':'认可金额'},sources=[dict(title='规则Ⅱ实施通知及附件9、10',url=SOURCE),dict(title='官方公司Excel样表',url=CATALOG['company_xlsx']),dict(title='2023优化通知',url=OPTIMIZATION)],examples=[_example(raw)],
        notice='先确认保险法人类型和季度范围，再补主表单项明细来源。金额为人民币元，官方S01比率按比值存储。扣减按原SUM公式填负数，未知留空。64张公司业务表当前仅计算S01—S05，未把目录等同全量报送。')


router=APIRouter(prefix='/api/reports/insurance-regulatory',tags=['insurance-regulatory'],dependencies=[Depends(_read)])
@router.get('/template')
def read_template(year:int=Query(default=2026,ge=2022,le=2100),db:Session=Depends(get_db)):return template(year,db)
@router.post('/preview')
def preview(payload:InsuranceRegulatoryIn,db:Session=Depends(get_db)):return build_insurance(db,payload)
@router.post('/export-excel')
def export(payload:InsuranceRegulatoryIn,db:Session=Depends(get_db)):
    return StreamingResponse(iter([insurance_workbook(build_insurance(db,payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="insurance-s01-s05-review.xlsx"'})
