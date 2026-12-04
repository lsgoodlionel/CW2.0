"""有版本与适用范围的金融监管核验底稿；不生成未经取得的官方全量报送表。"""
from copy import deepcopy
from datetime import date
from decimal import Decimal, localcontext
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .database import get_db
from .financial_rules import _tenant
from .report_disclosures import _read
from .sector_reports import _sector

VERSION='2026.12.4-regulatory-2'
SECURITIES_SOURCE='https://www.csrc.gov.cn/csrc/c101954/c7507765/content.shtml'
SECURITIES_PDF='https://www.gov.cn/zhengce/zhengceku/202409/P020240924491899644116.pdf'
SECURITIES_RULE='https://www.csrc.gov.cn/csrc/c106256/c1653957/content.shtml'
BANK_SOURCE='https://www.nfra.gov.cn/cn/view/pages/rulesDetail.html?docId=1134197'
INSURANCE_SOURCE='https://www.beijing.gov.cn/zhengce/zhengcefagui/qtwj/202204/t20220413_2675700.html'
ZERO=Decimal(0)

# 所有金额采用人民币元。监管净资本、RWA等不是会计净资产的别名。
LABELS={
 'third_other_capital':'第三档其他资本净额（已扣规定扣减）','third_cet1_addon_pct':'第三档核心一级个别附加要求（百分点）','third_total_addon_pct':'第三档总资本个别附加要求（百分点）',
 'asset_adjustment':'账面资产至监管认可资产调整净额','liability_adjustment':'账面负债至监管认可负债调整净额',
 'core_capital':'保险核心资本','minimum_capital':'保险最低资本',
 'cet1':'银行核心一级资本净额','tier1':'银行一级资本净额','total_capital':'银行总资本净额',
 'rwa':'银行风险加权资产','leverage_exposure':'杠杆率调整后表内外资产余额',
 'countercyclical_pct':'适用逆周期资本附加要求（百分点）','systemic_pct':'适用系统重要性资本附加要求（百分点）',
 'pillar2_cet1_pct':'适用第二支柱核心一级附加要求（百分点）','pillar2_tier1_pct':'适用第二支柱一级资本附加要求（百分点）','pillar2_total_pct':'适用第二支柱总资本附加要求（百分点）',
 'cet1_adjustment':'账面净资产至核心一级资本的审慎调整净额','additional_tier1':'其他一级资本合格净额','tier2':'二级资本合格净额',
 'preferred_deduction':'优先股及永续次级债等扣减','asset_risk_deduction':'资产项目风险调整扣减',
 'contingent_deduction':'或有负债风险调整扣减','approved_core_addition':'证监会认可核心资本增加项',
 'approved_core_deduction':'证监会认可核心资本其他扣减项','subordinated_eligible':'按核准比例可计入的次级债',
 'approved_supplementary':'证监会认可附属净资本其他项目','client_liabilities':'须剔除的客户负债',
 'client_assets':'须剔除的客户资产','off_balance_assets':'表外资产监管折算金额',
 'risk_capital':'各项风险资本准备之和','hqla':'优质流动性资产','outflow30':'未来30日现金净流出',
 'available_stable':'可用稳定资金','required_stable':'所需稳定资金',
 'equity_position':'自营权益类证券及衍生品监管折算规模','nonequity_position':'自营非权益类证券及衍生品监管折算规模',
 'margin_financing':'融资含融券业务监管规模',
}
BANK_KEYS={'cet1','tier1','total_capital','rwa','leverage_exposure','countercyclical_pct','systemic_pct','pillar2_cet1_pct','pillar2_tier1_pct','pillar2_total_pct','cet1_adjustment','additional_tier1','tier2'}
BANK_GENERAL_KEYS=set(BANK_KEYS)
BANK_THIRD_KEYS={'cet1','total_capital','cet1_adjustment','third_other_capital','rwa','leverage_exposure','third_cet1_addon_pct','third_total_addon_pct'}
BANK_KEYS|=BANK_THIRD_KEYS
INSURANCE_KEYS={'asset_adjustment','liability_adjustment','core_capital','minimum_capital'}
SECURITIES_KEYS=set(LABELS)-BANK_KEYS-INSURANCE_KEYS
RANKS={
 'equity_cost':(16,17,'持有一种权益类证券成本/净资本','30','24'),
 'equity_market':(22,23,'持有一种权益类证券市值/该证券总市值','5','4'),
 'nonequity_scale':(28,29,'持有一种非权益类证券规模/该证券总规模','20','16'),
 'managed_plan':(34,35,'本公司及子公司自有资金参与单个集合资管计划/该计划总规模','50','40'),
 'single_client':(41,42,'单一客户融资含融券规模/净资本','5','4'),
 'collateral_stock':(47,48,'接受单只担保股票市值/该股票总市值','20','16'),
}


class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False,str_strip_whitespace=True)


class Fact(Strict):
    key:str=Field(title='监管字段',min_length=1,max_length=80)
    value:Decimal|None=Field(default=None,title='金额或百分点',max_digits=24,decimal_places=6)
    source_ref:str=Field(default='',title='明细计算、监管核准或外部底稿依据',max_length=1000)
    complete:bool=Field(default=False,title='已核实监管口径及完整性')


class RankItem(Strict):
    ident:str=Field(title='证券、计划或客户唯一标识',min_length=1,max_length=100)
    amount:Decimal|None=Field(default=None,title='期末监管规模',ge=0,max_digits=24,decimal_places=6)
    denominator:Decimal|None=Field(default=None,title='期末证券或计划总规模',ge=0,max_digits=24,decimal_places=6)
    opening_amount:Decimal|None=Field(default=None,title='同一标识期初监管规模',ge=0,max_digits=24,decimal_places=6)
    opening_denominator:Decimal|None=Field(default=None,title='同一标识期初证券或计划总规模',ge=0,max_digits=24,decimal_places=6)
    source_ref:str=Field(default='',title='持仓、穿透合并、排除条款依据',max_length=1000)


class RankedGroup(Strict):
    key:Literal['equity_cost','equity_market','nonequity_scale','managed_plan','single_client','collateral_stock']=Field(title='集中度类型')
    items:list[RankItem]=Field(default_factory=list,title='全部适用持仓或客户（系统选前五）',max_length=2000)
    complete:bool=Field(default=False,title='完整性、穿透合并及排除条件已核实')
    source_ref:str=Field(default='',title='全量清单和不适用/排除事项依据',max_length=1000)

    @model_validator(mode='after')
    def ids(self):
        if len({v.ident for v in self.items})!=len(self.items):raise ValueError('同一集中度清单不得重复证券/客户标识，应先按监管口径合并')
        return self


class RegulatoryPeriod(Strict):
    as_of:date|None=Field(default=None,title='监管数据日期')
    facts:list[Fact]=Field(default_factory=list,title='监管调整及外部数据',max_length=50)
    risk_rating:Literal['A','B','C','D']|None=Field(default=None,title='保险风险综合评级')
    rating_source_ref:str=Field(default='',title='与本报告期一致的风险评级依据',max_length=1000)
    rating_as_of:date|None=Field(default=None,title='评级所属期末')
    ledger_scope_confirmed:bool=Field(default=False,title='账簿完整且与本监管主体范围相同')
    source_ref:str=Field(default='',title='账簿及报告期口径依据',max_length=1000)

    @model_validator(mode='after')
    def keys(self):
        if len({v.key for v in self.facts})!=len(self.facts):raise ValueError('同一期监管字段不得重复')
        return self


class RegulatoryIn(Strict):
    year:int=Field(ge=2021,le=2100,title='报告年度')
    sector:Literal['bank','securities','insurance']=Field(title='持牌金融行业')
    unit:Literal['CNY_yuan']='CNY_yuan'
    current:RegulatoryPeriod=Field(default_factory=RegulatoryPeriod,title='期末')
    previous:RegulatoryPeriod=Field(default_factory=RegulatoryPeriod,title='期初')
    ranked_groups:list[RankedGroup]=Field(default_factory=list,title='证券集中度全量清单',max_length=6)
    scope:Literal['unconfirmed','solo','parent','approved_consolidated']='unconfirmed'
    scope_source_ref:str=Field(default='',title='法人、母公司或监管批准并表口径依据',max_length=1000)
    securities_businesses:list[Literal['brokerage','underwriting','proprietary','asset_management','other']]=Field(default_factory=list,title='证券经营业务许可范围',max_length=5)
    securities_businesses_source_ref:str=Field(default='',title='经营证券业务许可证及范围依据',max_length=1000)
    bank_class:Literal['unconfirmed','first','second','third']='unconfirmed'
    bank_class_source_ref:str=Field(default='',title='银行分档与资本计量方法依据',max_length=1000)
    special_rules_reviewed:bool=Field(default=False,title='已核实本机构个别监管要求和最新版本')
    special_rules_source_ref:str=Field(default='',title='个别监管要求及版本适用核查依据',max_length=1000)

    @model_validator(mode='after')
    def fields(self):
        allowed={'bank':BANK_KEYS,'insurance':INSURANCE_KEYS,'securities':SECURITIES_KEYS}[self.sector]
        for period in (self.current,self.previous):
            if any(f.key not in allowed for f in period.facts):raise ValueError('监管字段不属于所选行业')
        if len({g.key for g in self.ranked_groups})!=len(self.ranked_groups):raise ValueError('集中度类型不可重复')
        if len(set(self.securities_businesses))!=len(self.securities_businesses):raise ValueError('证券业务范围不可重复')
        if self.sector!='securities' and self.ranked_groups:raise ValueError('集中度清单仅用于证券附件6')
        return self


def _text(v):return None if v is None else str(v)


def _ledger(db,as_of):
    if as_of is None:return dict(assets=None,liabilities=None,net_assets=None,sources=[])
    rows=db.execute(select(models.VoucherEntry,models.Voucher,models.Account).join(models.Voucher,models.Voucher.id==models.VoucherEntry.voucher_id).join(models.Account,models.Account.id==models.VoucherEntry.account_id).where(
        models.VoucherEntry.tenant_id==_tenant(),models.Voucher.tenant_id==_tenant(),models.Account.tenant_id==_tenant(),models.Voucher.status=='posted',models.Voucher.voucher_date<=as_of)).all()
    if not rows:return dict(assets=None,liabilities=None,net_assets=None,sources=[])
    assets=sum((e.debit-e.credit for e,v,a in rows if a.category=='asset'),ZERO)
    liabilities=sum((e.credit-e.debit for e,v,a in rows if a.category=='liability'),ZERO)
    equity=sum((e.credit-e.debit for e,v,a in rows if a.category in {'equity','profit'}),ZERO)
    return dict(assets=assets,liabilities=liabilities,net_assets=equity,
        sources=[dict(voucher_id=v.id,voucher_no=v.voucher_no,entry_id=e.id,account_id=a.id,account_name=a.name,debit=str(e.debit),credit=str(e.credit)) for e,v,a in rows],difference=assets-liabilities-equity)


def _period(period,sector,ledger,pending,label,bank_class=None):
    facts={f.key:f for f in period.facts};values={}
    if not period.ledger_scope_confirmed or not period.source_ref:pending.append(f'{label}：须确认账簿完整性和监管主体范围')
    if period.as_of is None:pending.append(f'{label}：缺监管数据日期')
    if ledger['assets'] is None:pending.append(f'{label}：无可取的已过账账簿，不能补零')
    if ledger.get('difference',ZERO)!=ZERO:pending.append(f'{label}：账簿资产负债权益不平衡')
    def val(key):
        f=facts.get(key)
        if not f or f.value is None or not f.complete or not f.source_ref:
            pending.append(f'{label}：{LABELS[key]}缺已核实金额和依据');return None
        if key not in {'asset_adjustment','liability_adjustment','core_capital','cet1','tier1','total_capital','cet1_adjustment'} and f.value<0:
            pending.append(f'{label}：{LABELS[key]}不能为负数');return None
        return f.value
    def calc(key,items,fn):
        values[key]=None if any(v is None for v in items) else fn(*items);return values[key]
    if sector=='bank':
        for key in (BANK_THIRD_KEYS if bank_class=='third' else BANK_GENERAL_KEYS):values[key]=val(key)
        if bank_class=='third':
            if values['cet1'] is not None and values['total_capital'] is not None and values['cet1']>values['total_capital']:pending.append(label+'：第三档核心一级资本超过总资本')
            for target,parts in [('cet1',[ledger['net_assets'],values['cet1_adjustment']]),('total_capital',[values['cet1'],values['third_other_capital']])]:
                if values[target] is not None and all(x is not None for x in parts) and values[target]!=sum(parts,ZERO):pending.append(label+'：第三档资本与账面净资产/其他资本净额桥接不一致')
            return values
        if all(values[k] is not None for k in ('cet1','tier1','total_capital')) and not values['cet1']<=values['tier1']<=values['total_capital']:
            pending.append(f'{label}：核心一级≤一级≤总资本的层次关系不成立')
        for num,parts in [('cet1',[ledger['net_assets'],values['cet1_adjustment']]),('tier1',[values['cet1'],values['additional_tier1']]),('total_capital',[values['tier1'],values['tier2']])]:
            if values[num] is not None and all(x is not None for x in parts) and values[num]!=sum(parts,ZERO):
                pending.append(f'{label}：{LABELS[num]}与账面净资产/资本分层审慎桥接不一致')
    elif sector=='insurance':
        for key in INSURANCE_KEYS:values[key]=val(key)
        calc('eligible_assets',[ledger['assets'],values['asset_adjustment']],lambda a,b:a+b)
        calc('recognized_liabilities',[ledger['liabilities'],values['liability_adjustment']],lambda a,b:a+b)
        calc('actual_capital',[values['eligible_assets'],values['recognized_liabilities']],lambda a,b:a-b)
        if values['core_capital'] is not None and values['actual_capital'] is not None and values['core_capital']>values['actual_capital']:
            pending.append(f'{label}：核心资本大于实际资本，须核实分层及认可口径')
        if period.risk_rating is None or not period.rating_source_ref or period.rating_as_of!=period.as_of:
            pending.append(f'{label}：缺本报告期风险综合评级及来源，不能仅凭充足率判达标')
        values['risk_rating']=period.risk_rating
    else:
        for key in SECURITIES_KEYS:values[key]=val(key)
        deductions=[values[k] for k in ['preferred_deduction','asset_risk_deduction','contingent_deduction','approved_core_deduction']]
        calc('core_net_capital',[ledger['net_assets'],values['approved_core_addition'],*deductions],lambda a,b,*d:a+b-sum(d,ZERO))
        calc('supplementary_eligible',[values['subordinated_eligible'],values['approved_supplementary']],lambda a,b:a+b)
        calc('supplementary_net_capital',[values['supplementary_eligible'],values['core_net_capital']],lambda a,b:min(a,max(b,ZERO)))
        calc('net_capital',[values['core_net_capital'],values['supplementary_net_capital']],lambda a,b:a+b)
        calc('leverage_core',[values['core_net_capital'],values['contingent_deduction']],lambda a,b:a+b)
        calc('own_liabilities',[ledger['liabilities'],values['client_liabilities']],lambda a,b:a-b)
        calc('own_assets',[ledger['assets'],values['client_assets']],lambda a,b:a-b)
        calc('total_exposure',[values['own_assets'],values['off_balance_assets']],lambda a,b:a+b)
        for key in ('own_assets','own_liabilities'):
            if values[key] is not None and values[key]<0:pending.append(f'{label}：客户资金剔除超过账面总额')
    values['net_assets']=ledger['net_assets'];return values


def catalog():
    return [dict(key='securities_annex6',title='证券公司风险控制指标计算表',sector='securities',version='证监会公告〔2024〕13号附件6',effective_from='2025-01-01',source_url=SECURITIES_SOURCE,pdf_url=SECURITIES_PDF,pages='20—22',coverage='52行期初期末数值结构及指标核验；资本、衍生品折算和排名全量清单须来自已核实底稿',official_layout=True),
        dict(key='bank_capital',title='商业银行资本充足与杠杆率核验底稿',sector='bank',version='国家金融监督管理总局令2023年第4号',effective_from='2024-01-01',source_url=BANK_SOURCE,coverage='资本比率、储备与附加要求核验；不是G01/G4正式表式',official_layout=False),
        dict(key='insurance_solvency',title='保险偿付能力三指标核验底稿',sector='insurance',version='中国银保监会令2021年第1号',effective_from='2021-03-01',source_url=INSURANCE_SOURCE,coverage='认可资产负债桥接、核心/综合偿付率和评级；不是C-ROSS全量报告',official_layout=False),
        dict(key='bank_g01',title='G01资产负债项目统计表',sector='bank',version=None,effective_from=None,source_url=BANK_SOURCE,coverage='尚未取得适用年度官方全表及完整填报说明，不提供自制替代报送文件',official_layout=False,supported=False),
        dict(key='bank_g4',title='资本充足率监管报表（G4系列）',sector='bank',version=None,effective_from=None,source_url=BANK_SOURCE,coverage='未取得完整适用分档/年度表式，不将资本核验冒称完整G4',official_layout=False,supported=False)]


def build_regulatory(db,payload):
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant()))
    if not company or company.accounting_standard!='企业会计准则':raise HTTPException(409,'监管底稿须选择企业会计准则及持牌金融行业')
    if _sector(company)!=payload.sector:raise HTTPException(409,'监管行业与企业信息不一致')
    if company.currency not in ('人民币','CNY','RMB'):raise HTTPException(409,'监管底稿仅支持人民币元，不能直接混用万元或其他币种')
    pending=[];failures=[];warnings=[]
    if payload.year>2026:pending.append('本目录已核验至2026报告年度，未来年度须补适用版本，不能仅凭确认沿用')
    effective={'bank':date(2024,1,1),'securities':date(2025,1,1),'insurance':date(2021,3,1)}[payload.sector]
    for name,p in [('期末',payload.current),('期初',payload.previous)]:
        if p.as_of and p.as_of<effective:pending.append(f'{name}早于本监管版本生效日，须用适用的历史版本重算')
    if payload.current.as_of and payload.current.as_of.year!=payload.year:pending.append('期末日期与报告年度不一致')
    if payload.current.as_of and payload.previous.as_of and payload.previous.as_of>=payload.current.as_of:pending.append('期初日期必须早于期末日期')
    if payload.scope=='unconfirmed' or not payload.scope_source_ref:pending.append('须确认报告主体范围及依据')
    if payload.sector=='securities' and payload.scope=='solo':pending.append('证券原则上采用母公司口径，单体是否等同母公司须另行确认')
    if payload.scope=='approved_consolidated':pending.append('本版账内自动取数仅当前账套，监管并表须另行接入完整集团口径，不自动视为当前账套')
    if payload.sector=='bank' and (payload.bank_class=='unconfirmed' or not payload.bank_class_source_ref):pending.append('银行资本分档与计量方法须核实')
    if not payload.special_rules_reviewed or not payload.special_rules_source_ref:pending.append('须核实本机构个别监管要求、过渡安排及报告日版本')
    periods={};ledgers={}
    for key,p in [('current',payload.current),('previous',payload.previous)]:
        ledgers[key]=_ledger(db,p.as_of);periods[key]=_period(p,payload.sector,ledgers[key],pending,'期末' if key=='current' else '期初',payload.bank_class)
    rows=[]
    def amount(row,item,key,formula='已核实监管输入或账内取数'):
        rows.append(dict(row=row,item=item,current=_text(periods['current'].get(key)),previous=_text(periods['previous'].get(key)),formula=formula,unit='元'))
    def ratio(row,item,num,den,minimum=None,maximum=None,warning=None):
        values={};status={}
        for when,p in periods.items():
            a=p.get(num);b=p.get(den)
            if a is None or b is None or b<=0:
                values[when]=None;status[when]='pending';pending.append(f'{"期末" if when=="current" else "期初"}：{item}缺正数分母或完整分子，不能把0/0当达标');continue
            with localcontext() as ctx:ctx.prec=40;v=a/b*100
            values[when]=str(v);status[when]='pass'
            low=minimum(p) if callable(minimum) else minimum
            if callable(minimum) and low is None:
                status[when]='pending';pending.append(f'{when} {item}附加资本要求缺失，已计算比率不能标为符合')
            elif (low is not None and v<Decimal(low)) or (maximum is not None and v>Decimal(maximum)):
                status[when]='breach';failures.append(f'{when} {item}不符合监管底线')
            elif warning is not None and ((maximum is None and v<Decimal(warning)) or (maximum is not None and v>Decimal(warning))):
                status[when]='warning';warnings.append(f'{when} {item}进入管理规定第23条重点核查区间' if payload.sector=='insurance' else f'{when} {item}达到预警区间')
        rows.append(dict(row=row,item=item,**values,warning_kind='重点核查阈值（管理规定第23条，非最低充足率）' if payload.sector=='insurance' else '证券附件6预警标准' if payload.sector=='securities' else None,formula=f'{num}/{den}×100%',unit='%',minimum=minimum if not callable(minimum) else '第三档7.5/8.5+经核实个别附加（不默认储备2.5）' if payload.bank_class=='third' else '基础最低+2.5+逆周期+系统重要性+第二支柱',maximum=maximum,warning=warning,status=status))
    if payload.sector=='bank' and payload.bank_class=='third':
        for key,label,base,extra in [('cet1','第三档核心一级资本充足率','7.5','third_cet1_addon_pct'),('total_capital','第三档资本充足率','8.5','third_total_addon_pct')]:
            ratio(key,label,key,'rwa',minimum=base)
            def third_target(p,base=Decimal(base),extra=extra):return base+p[extra] if p.get(extra) is not None else None
            ratio(key+'_individual',label+'（个别要求后）',key,'rwa',minimum=third_target)
        ratio('leverage','第三档杠杆率（核心一级资本净额作分子）','cet1','leverage_exposure',minimum='4')
    elif payload.sector=='bank':
        for k,label,minimal in [('cet1','核心一级资本充足率','5'),('tier1','一级资本充足率','6'),('total_capital','资本充足率','8')]:
            ratio(k,label,k,'rwa',minimum=minimal)
            def target(p,base=Decimal(minimal),k=k):
                extras=[p.get(n) for n in ('countercyclical_pct','systemic_pct',{'cet1':'pillar2_cet1_pct','tier1':'pillar2_tier1_pct','total_capital':'pillar2_total_pct'}[k])]
                return base+Decimal('2.5')+sum(extras,ZERO) if all(x is not None for x in extras) else None
            ratio(k+'_buffers',label+'（储备及附加要求后）',k,'rwa',minimum=target)
        ratio('leverage','杠杆率','tier1','leverage_exposure',minimum='4')
    elif payload.sector=='insurance':
        for i,k in enumerate(('eligible_assets','recognized_liabilities','actual_capital','core_capital','minimum_capital'),1):amount(i,{'eligible_assets':'认可资产','recognized_liabilities':'认可负债','actual_capital':'实际资本','core_capital':'核心资本','minimum_capital':'最低资本'}[k],k)
        ratio(6,'核心偿付能力充足率','core_capital','minimum_capital',minimum='50',warning='60')
        ratio(7,'综合偿付能力充足率','actual_capital','minimum_capital',minimum='100',warning='120')
        rows.append(dict(row=8,item='风险综合评级',current=payload.current.risk_rating,previous=payload.previous.risk_rating,formula='须采用对应期末监管评级，不能由财务比率推断',unit='等级'))
        for label,p in [('期末',payload.current),('期初',payload.previous)]:
            if p.risk_rating in {'C','D'}:failures.append(label+'风险评级低于B，偿付能力不达标')
    else:
        businesses=set(payload.securities_businesses)
        required_capital=None
        if not businesses or not payload.securities_businesses_source_ref:pending.append('须核实证券经营许可业务组合及第16条最低净资本')
        else:
            other_count=len(businesses-{'brokerage'})
            required_capital=Decimal(200_000_000 if other_count>=2 else 100_000_000 if other_count==1 and 'brokerage' in businesses else 50_000_000 if other_count else 20_000_000)
            for label,p in [('期末',periods['current']),('期初',periods['previous'])]:
                if p['net_capital'] is not None and p['net_capital']<required_capital:failures.append(label+'净资本低于经营许可组合所需最低金额'+str(required_capital)+'元')
        for i,k in enumerate(('core_net_capital','supplementary_net_capital','net_capital','net_assets','risk_capital','total_exposure'),1):amount(i,('核心净资本','附属净资本','净资本','净资产','各项风险资本准备之和','表内外资产总额')[i-1],k)
        ratio(7,'风险覆盖率','net_capital','risk_capital','100',warning='120')
        ratio(8,'资本杠杆率','leverage_core','total_exposure','8',warning='9.6')
        ratio(9,'流动性覆盖率','hqla','outflow30','100',warning='120')
        ratio(10,'净稳定资金率','available_stable','required_stable','100',warning='120')
        ratio(11,'净资本/净资产','net_capital','net_assets','20',warning='24')
        ratio(12,'净资本/负债','net_capital','own_liabilities','8',warning='9.6')
        ratio(13,'净资产/负债','net_assets','own_liabilities','10',warning='12')
        ratio(14,'自营权益类证券及其衍生品/净资本','equity_position','net_capital',maximum='100',warning='80')
        ratio(15,'自营非权益类证券及其衍生品/净资本','nonequity_position','net_capital',maximum='500',warning='400')
        ratio(40,'融资含融券金额/净资本','margin_financing','net_capital',maximum='400',warning='320')
        groups={g.key:g for g in payload.ranked_groups}
        for key,(summary,first,title,maximum,warning) in RANKS.items():
            group=groups.get(key);ranking=[]
            if group is None or not group.complete or not group.source_ref:pending.append(title+'：须提供全量穿透清单及排除事项依据')
            if group:
                for item in group.items:
                    den=periods['current']['net_capital'] if key in {'equity_cost','single_client'} else item.denominator
                    old_den=periods['previous']['net_capital'] if key in {'equity_cost','single_client'} else item.opening_denominator
                    a=item.amount;b=item.opening_amount
                    if a is None or b is None or den is None or old_den is None or den<=0 or old_den<=0 or not item.source_ref:
                        pending.append(title+' '+item.ident+'：缺完整期初期末规模、正数分母或来源');ranking.append((None,None,item.ident));continue
                    ranking.append((a/den*100,b/old_den*100,item.ident))
                ranking.sort(key=lambda r:(r[0] is not None,r[0] if r[0] is not None else ZERO,r[2]),reverse=True)
            maxcur=max((r[0] for r in ranking if r[0] is not None),default=ZERO if group and group.complete and not group.items else None)
            maxold=max((r[1] for r in ranking if r[1] is not None),default=ZERO if group and group.complete and not group.items else None)
            rows.append(dict(row=summary,item=title,current=None,previous=None,unit='%',maximum=maximum,warning=warning,formula='官方前五名分类标题行；下列明细按期末排名且期初保持相同标识'))
            for idx in range(5):
                r=ranking[idx] if idx<len(ranking) else (None,None,'')
                rows.append(dict(row=first+idx,item=r[2] or '其中（不足五项留空）',current=_text(r[0]),previous=_text(r[1]),unit='%',maximum=maximum,warning=warning,formula='期末同一标识对应期初，不按期初另排前五'))
            # 门槛检查基于全量，期初也检查全量，不能只检查期末五名。
            for cur,old,ident in ranking:
                for when,v in [('期末',cur),('期初',old)]:
                    if v is not None and v>Decimal(maximum):failures.append(when+' '+title+' '+ident+'超监管比例')
                    elif v is not None and v>Decimal(warning):warnings.append(when+' '+title+' '+ident+'达到预警区间')
    rows.sort(key=lambda r:str(r['row']).zfill(3))
    period_details={k:{n:(_text(v) if isinstance(v,Decimal) else v) for n,v in values.items()} for k,values in periods.items()}
    return dict(year=payload.year,company=company.name,sector=payload.sector,version=VERSION,unit=payload.unit,scope=payload.scope,
        rows=rows,sheets=[dict(title='监管指标数值核验',rows=rows)],sources=[dict(title=r['title'],url=r['source_url']) for r in catalog() if r['sector']==payload.sector and r.get('supported',True)],pending=list(dict.fromkeys(pending)),failures=list(dict.fromkeys(failures)),warnings=list(dict.fromkeys(warnings)),
        checks={'监管底线不满足项数':str(len(failures))},period_details=period_details,
        ledger_sources={k:v['sources'] for k,v in ledgers.items()},catalog=[r for r in catalog() if r['sector']==payload.sector],
        regulatory_ready=not pending and not failures,filing_ready=False,
        limitations=['这是监管数值核验底稿，正式报送还须核对最新完整表式、个别监管要求及签字资格',
                    '证券资本及衍生品折算、银行RWA、保险最低资本均须引用已核实底稿，系统不凭净资产猜算',
                    '证券集中度阈值判定是提示，不自动豁免被动超标、做市等例外；需依原文履行报告义务',
                    '银行G01/G4完整表式与保险C-ROSS全量报告未实现，不以本核验底稿冒充'])


def workspace_validate(raw_dict):return RegulatoryIn.model_validate(raw_dict).model_dump(mode='json')
def workspace_preview(db,raw_dict):return build_regulatory(db,RegulatoryIn.model_validate(raw_dict))


def regulatory_workbook(data):
    book=Workbook();ws=book.active;ws.title='适用范围'
    for row in [('企业',data['company']),('年度',data['year']),('行业',data['sector']),('版本',data['version']),('单位','人民币元；比率为百分数'),('正式报送','尚需专业核验，不自动批准')]:ws.append(row)
    for item in data['catalog']:ws.append([item['title'],item['version'],item['source_url'],item['coverage']])
    table=book.create_sheet('监管指标核验');table.append(['行次','项目','期初','期末','单位','下限','上限','预警','公式'])
    for r in data['rows']:table.append([r['row'],r['item'],r.get('previous'),r.get('current'),r['unit'],str(r.get('minimum') or ''),str(r.get('maximum') or ''),str(r.get('warning') or ''),r['formula']])
    exceptions=book.create_sheet('缺证与监管提示')
    for kind in ('pending','failures','warnings','limitations'):
        for text in data[kind]:exceptions.append([kind,text])
    ledger=book.create_sheet('账内来源')
    for period,refs in data['ledger_sources'].items():
        for row in refs:ledger.append([period,row['voucher_no'],row['account_name'],row['debit'],row['credit'],row['voucher_id'],row['entry_id']])
    for sheet in book:
        for cells in sheet:
            for cell in cells:
                if isinstance(cell.value,str):cell.data_type='s'
    stream=BytesIO();book.save(stream);return stream.getvalue()


def _synthetic_example(blank):
    """手算案例要求的账簿在expected中列出；绝不向真实账套写入示例余额。"""
    raw=deepcopy(blank);sector=raw['sector'];scale=Decimal(1000000)
    raw.update(scope='parent' if sector=='securities' else 'solo',scope_source_ref='SYN-法人监管范围证据',
        special_rules_reviewed=True,special_rules_source_ref='SYN-许可和适用版本核验')
    if sector=='securities':
        raw.update(securities_businesses=['brokerage'],securities_businesses_source_ref='SYN-经纪许可证')
        values={k:ZERO for k in SECURITIES_KEYS}
        values.update(asset_risk_deduction=100,contingent_deduction=50,subordinated_eligible=200,client_assets=500,client_liabilities=500,
            off_balance_assets=100,risk_capital=500,hqla=1200,outflow30=1000,available_stable=1300,required_stable=1000,
            equity_position=500,nonequity_position=2000,margin_financing=500)
        raw['ranked_groups']=[dict(key=k,items=[],complete=True,source_ref='SYN-全量清单确认无适用持仓') for k in RANKS]
        expected=dict(core_net_capital='850000000',net_capital='1050000000',risk_coverage_percent='210',leverage_percent='42.857142857142857',row_count=52)
    elif sector=='bank':
        raw.update(bank_class='first',bank_class_source_ref='SYN-分档和计量方法')
        values={k:ZERO for k in BANK_KEYS};values.update(cet1=900,tier1=1000,total_capital=1200,cet1_adjustment=-100,additional_tier1=100,tier2=200,rwa=10000,leverage_exposure=20000)
        expected=dict(cet1_percent='9',tier1_percent='10',capital_percent='12',leverage_percent='5')
    else:
        values=dict(asset_adjustment=-100,liability_adjustment=100,core_capital=600,minimum_capital=500)
        expected=dict(actual_capital='800000000',core_solvency_percent='120',comprehensive_solvency_percent='160',risk_rating='B')
    for key in ('current','previous'):
        p=raw[key];p.update(ledger_scope_confirmed=True,source_ref='SYN-完整合成账簿和监管范围',
            facts=[dict(key=k,value=str(Decimal(v) if k.endswith('_pct') else Decimal(v)*scale),complete=True,source_ref='SYN-独立监管调整底稿-'+k) for k,v in sorted(values.items())])
        if sector=='insurance':p.update(risk_rating='B',rating_as_of=p['as_of'],rating_source_ref='SYN-当期评级通知')
    return dict(title='监管指标合成手算案例',synthetic=True,input=raw,
        expected=dict(required_ledger=dict(assets='2500000000',liabilities='1500000000',net_assets='1000000000',as_of='必须在期初及期末均存在且范围一致'),**expected),
        notice='合成案例不是企业实际资料；没有对应隔离账簿时保留差异，不能将示例数值覆盖真实账内数值。')


def template(year=2026,db=None,sector=None,bank_class='unconfirmed'):
    applicability_notice=None
    if sector is None and db is not None:
        company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant()))
        if company:
            try:sector=_sector(company)
            except HTTPException as error:
                if error.status_code!=409:raise
                applicability_notice='本企业尚不适用持牌金融监管口径；目录仅供查阅，不能据此生成可用监管底稿。'
    sector=sector or 'bank';keys={'bank':BANK_THIRD_KEYS if bank_class=='third' else BANK_GENERAL_KEYS,'securities':SECURITIES_KEYS,'insurance':INSURANCE_KEYS}[sector]
    blank=RegulatoryIn(year=year,sector=sector,bank_class=bank_class if sector=='bank' else 'unconfirmed').model_dump(mode='json')
    for name,day in [('current',date(year,12,31)),('previous',date(year-1,12,31))]:
        blank[name]['as_of']=day.isoformat();blank[name]['facts']=[dict(key=k,value=None,source_ref='',complete=False) for k in sorted(keys)]
    if sector=='securities':blank['ranked_groups']=[dict(key=k,items=[],complete=False,source_ref='') for k in RANKS]
    return dict(version=VERSION,title='金融监管指标及官方表式目录',catalog=catalog(),blank=blank,input_schema=RegulatoryIn.model_json_schema(),field_labels=LABELS,
        examples=[_synthetic_example(blank)],sources=[dict(title=r['title'],url=r['source_url']) for r in catalog() if r.get('supported',True)],synthetic=False,notice=(applicability_notice or '')+'请按企业行业选用。空白模板可保存；未确认的金额、全量清单和口径不会自动补零。证券附件6为官方52行数值结构，银行和保险仅监管指标底稿。')


router=APIRouter(prefix='/api/reports/regulatory',tags=['regulatory-workpapers'],dependencies=[Depends(_read)])
@router.get('/template')
def read_template(year:int=Query(default=2026,ge=2021,le=2100),sector:Literal['bank','securities','insurance']|None=None,bank_class:Literal['unconfirmed','first','second','third']='unconfirmed',db:Session=Depends(get_db)):return template(year,db,sector,bank_class)
@router.post('/preview')
def preview(payload:RegulatoryIn,db:Session=Depends(get_db)):return build_regulatory(db,payload)
@router.post('/export-excel')
def export(payload:RegulatoryIn,db:Session=Depends(get_db)):
    return StreamingResponse(iter([regulatory_workbook(build_regulatory(db,payload))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="regulatory-review.xlsx"'})
