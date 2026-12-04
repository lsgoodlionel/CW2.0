"""非金融单体报告事实与数值附注。账面金额自动归集，缺失披露保持待核实。"""
from collections import defaultdict
import json
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import DateTime, Integer, JSON, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models, auth_svc
from .database import Base, get_db
from .financial_rules import _admin, _tenant, _industry
from .enterprise_reports import INDEX, _period
from .tenant import TenantMixin
from .report_applicability import GENERAL_SOURCE, BIOLOGICAL_SOURCE


class ReportFact(Base, TenantMixin):
    __tablename__ = 'report_facts'
    __table_args__ = (UniqueConstraint('tenant_id', 'year', 'key', name='uq_report_fact_period_key'),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    year: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    key: Mapped[str] = mapped_column(String(80), nullable=False)
    value: Mapped[Any] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    basis: Mapped[str] = mapped_column(String(2000), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=lambda:datetime.now(timezone.utc).replace(tzinfo=None))


FACT_FIELDS = {
    'data_complete': ('boolean', '本年及期初账务数据完整'),
    'comparative_complete': ('boolean', '比较期账务数据完整'),
    'going_concern': ('boolean', '持续经营编制基础适用'),
    'cash_scope_complete': ('boolean', '现金及现金等价物范围已核定，含受限资金'),
    'opening_adjustments_applicable': ('boolean', '存在政策变更或前期差错引起的期初调整'),
    'accounting_policies': ('text', '重要会计政策及估计'),
    'compliance_statement': ('text', '遵循准则声明及适用准则范围'),
    'reporting_basis': ('text', '编制基础、会计期间及列报单位'),
    'material_judgements': ('text', '重大判断、重要估计及不确定性'),
    'policy_estimate_changes': ('text', '政策估计变更、差错及比较重述说明'),
    'material_item_explanations': ('text', '重要项目明细、账龄、受限及减值说明'),
    'expenses_by_nature': ('text', '按性质分类的费用补充资料'),
    'cashflow_supplement': ('text', '现金等价物构成及现金流量补充资料'),
    'small_asset_notes': ('text', '短期投资、应收账款、存货及固定资产说明'),
    'small_payroll_tax_notes': ('text', '应付职工薪酬及应交税费明细说明'),
    'small_distribution_notes': ('text', '利润分配说明'),
    'small_guarantee_litigation': ('text', '担保资产、未决诉讼仲裁及对外担保说明'),
    'small_continuing_plan': ('text', '严重亏损情况下持续经营计划及未来方案'),
    'small_tax_difference': ('text', '账面与所得税差异的纳税调整过程'),
    'small_other_notes': ('text', '其他应在附注说明的事项'),
    'asset_measurement_policy': ('text', '资产计量、折旧摊销、减值及受限情况'),
    'related_parties': ('text', '关联方及交易'),
    'contingencies': ('text', '或有及承诺事项'),
    'subsequent_events': ('text', '期后事项'),
    'approval_authority': ('text', '批准报出者'),
    'approval_date': ('text', '批准报出日期'),
    'oci_applicable': ('boolean', '本期存在其他综合收益事项'),
    'oci_nonreclassifiable': ('decimal', '不能重分类的其他综合收益税前额'),
    'oci_reclassifiable': ('decimal', '可重分类的其他综合收益税前额'),
    'oci_tax_effect': ('decimal', '其他综合收益所得税影响（税费填正数）'),
    'oci_reclassification': ('decimal', '本期重分类进入损益金额'),
    'oci_description': ('text', '其他综合收益组成及重分类说明'),
    'eps_applicable': ('boolean', '每股收益列报适用'),
    'eps_dilution_applicable': ('boolean', '存在稀释性潜在普通股'),
    'eps_weighted_shares': ('decimal', '发行在外普通股加权平均数'),
    'eps_ordinary_profit': ('decimal', '归属于普通股股东的净利润'),
    'eps_diluted_shares': ('decimal', '稀释后普通股加权平均数'),
    'eps_diluted_profit': ('decimal', '稀释后归属普通股净利润'),
    'industry_agriculture': ('text', '农业生物资产分类、折旧减值、变动及补助说明'),
    'industry_construction': ('text', '施工合同履约、合同成本、结算及减值说明'),
    'industry_logistics': ('text', '物流收入、运输设备及租赁说明'),
    'industry_trade': ('text', '商贸存货计价、跌价及主要责任人判断'),
    'industry_technology': ('text', '科技研发资本化、服务履约及无形资产说明'),
}
NA_ALLOWED = {'asset_measurement_policy','related_parties','contingencies','subsequent_events',
              'material_judgements','policy_estimate_changes',
              'small_guarantee_litigation','small_continuing_plan','small_other_notes',
              *(k for k in FACT_FIELDS if k.startswith('industry_'))}


class FactIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: str
    value: Any = None
    status: Literal['confirmed', 'not_applicable']
    basis: str = Field(min_length=1, max_length=2000)

    @model_validator(mode='after')
    def valid(self):
        if self.key not in FACT_FIELDS: raise ValueError('不支持的披露事实字段')
        self.basis=self.basis.strip()
        if not self.basis: raise ValueError('请填写核定依据')
        if self.status=='not_applicable':
            if self.key not in NA_ALLOWED: raise ValueError('本字段必须明确确认，不能用不适用代替')
            if self.value not in (None, ''): raise ValueError('不适用事实不应带有数值或文本值')
            self.value=None;return self
        kind=FACT_FIELDS[self.key][0]
        if kind=='boolean':
            if type(self.value) is not bool:raise ValueError('本字段须为布尔值')
        elif kind=='text':
            if not isinstance(self.value,str) or not self.value.strip() or len(self.value)>5000:
                raise ValueError('本字段须为非空文本，最多5000字')
            self.value=self.value.strip()
            if self.key=='approval_date':
                try:date.fromisoformat(self.value)
                except ValueError:raise ValueError('批准报出日须为YYYY-MM-DD')
        else:
            if isinstance(self.value,bool) or not isinstance(self.value,(str,int,Decimal)):
                raise ValueError('金额/股数须以十进制字符串或整数传入')
            try:number=Decimal(self.value)
            except (InvalidOperation,ValueError):raise ValueError('无效十进制数值')
            if not number.is_finite() or abs(number)>Decimal('1000000000000000000') or number.as_tuple().exponent < -6:
                raise ValueError('数值须有限且最多6位小数')
            if self.key in {'eps_weighted_shares','eps_diluted_shares'} and number<=0:
                raise ValueError('适用每股收益时股数必须大于零')
            self.value=format(number,'f')
        return self


def validate_fact(payload):
    return FactIn.model_validate(payload)


class FactsIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    facts: list[FactIn] = Field(min_length=1,max_length=50)

    @model_validator(mode='after')
    def no_duplicates(self):
        if len({f.key for f in self.facts})!=len(self.facts):raise ValueError('同一字段不能重复提交')
        return self


def _read(request: Request):
    user=getattr(request.state,'user',None)
    if user is None:raise HTTPException(401,'未登录')
    if not (user.is_super_admin or getattr(user,'_is_tenant_admin',False) or auth_svc.user_has(user,'report','view')):
        raise HTTPException(403,'无权查看财务报表附注')


router=APIRouter(prefix='/api/reports/disclosures',tags=['report-disclosures'])

EQUITY_COLUMNS = ['实收资本（或股本）','其他权益工具-优先股','其他权益工具-永续债','其他权益工具-其他',
                  '资本公积','库存股','其他综合收益','专项储备','盈余公积','未分配利润']
EQUITY_ROWS = [
    ('prior_closing','上年年末余额'),('policy_change','会计政策变更'),('prior_error','前期差错更正'),
    ('opening','本年年初余额'),('comprehensive','综合收益总额'),('net_profit','其中：净利润'),
    ('oci','其中：其他综合收益'),('contribution','所有者投入资本'),('capital_reduction','所有者减少资本'),
    ('share_payment','股份支付计入所有者权益'),('surplus_appropriation','提取盈余公积'),
    ('distribution','对所有者分配利润'),('capital_transfer','资本公积转增资本'),
    ('surplus_transfer','盈余公积转增资本'),('loss_cover','盈余公积弥补亏损'),
    ('oci_transfer','其他综合收益结转留存收益'),('reserve_withdrawal','专项储备提取'),
    ('reserve_usage','专项储备使用'),('other','其他变动'),('unclassified','待分类权益变动'),('closing','本年年末余额')]


def _equity(rows, year, net_profit):
    amounts={key:defaultdict(Decimal) for key,_ in EQUITY_ROWS};sources=defaultdict(set);groups=defaultdict(list)
    unclassified=[]
    def column(r):
        item=INDEX.get((r.category,r.name))
        if item=='其他权益工具':return '其他权益工具-'+(r.sub_account if r.sub_account in {'优先股','永续债'} else '其他')
        return item if item in EQUITY_COLUMNS else None
    for r in rows:
        groups[r.voucher_id].append(r)
        key=column(r)
        if r.category=='profit':key='未分配利润'
        if key:
            value=(r.debit-r.credit) if key=='库存股' else (r.credit-r.debit)
            amounts['closing'][key]+=value
            if r.voucher_date.year<year:
                amounts['prior_closing'][key]+=value;amounts['opening'][key]+=value
                sources['prior_closing'].add(r.id);sources['opening'].add(r.id)
            sources['closing'].add(r.id)
    amounts['net_profit']['未分配利润']=net_profit
    for ident, entries in groups.items():
        if entries[0].voucher_date.year!=year:continue
        independent_transfer=any(r.name=='本年利润' for r in entries) and all(r.name=='本年利润' or r.category=='profit' for r in entries)
        if not independent_transfer:sources['net_profit'].update(r.id for r in entries if r.category=='profit')
        eq=[r for r in entries if r.category=='equity']
        if not eq:continue
        # 独立损益结转已包含在净利润，不再次计入权益交易。
        if independent_transfer:continue
        cols={column(r) for r in eq}
        positive={column(r) for r in eq if r.credit>r.debit}
        negative={column(r) for r in eq if r.debit>r.credit}
        other=[r for r in entries if r.category!='equity']
        event=None
        if cols=={'资本公积','实收资本（或股本）'} and not other and negative=={'资本公积'}:event='capital_transfer'
        elif cols=={'盈余公积','实收资本（或股本）'} and not other and negative=={'盈余公积'}:event='surplus_transfer'
        elif cols=={'盈余公积','未分配利润'} and not other:
            event='surplus_appropriation' if positive=={'盈余公积'} else 'loss_cover'
        elif cols=={'其他综合收益'} and other and all(r.category=='asset' or r.name=='递延所得税负债' for r in other):event='oci'
        elif cols=={'实收资本（或股本）'} and other and all(INDEX.get((r.category,r.name))=='货币资金' for r in other):
            event='contribution' if positive else 'capital_reduction'
        if not event:
            event='unclassified';unclassified.append(dict(voucher_id=ident,entry_ids=[r.id for r in eq],reason='缺少唯一权益事项分类，不能从科目净变动恢复政策调整或分配事实'))
        for r in eq:
            col=column(r)
            if col:amounts[event][col]+=(r.debit-r.credit) if col=='库存股' else (r.credit-r.debit)
            sources[event].add(r.id)
    for key in EQUITY_COLUMNS:amounts['comprehensive'][key]=amounts['net_profit'][key]+amounts['oci'][key]
    sources['comprehensive']=sources['net_profit']|sources['oci']
    event_keys=[k for k,_ in EQUITY_ROWS if k not in {'prior_closing','policy_change','prior_error','opening','comprehensive','closing'}]
    difference={key:amounts['closing'][key]-amounts['opening'][key]-sum(amounts[k][key] for k in event_keys) for key in EQUITY_COLUMNS}
    def total(values):return sum(v*(-1 if k=='库存股' else 1) for k,v in values.items())
    output=[]
    for key,label in EQUITY_ROWS:
        cells={col:format(amounts[key][col],'.2f') for col in EQUITY_COLUMNS};cells['所有者权益合计']=format(total(amounts[key]),'.2f')
        output.append(dict(key=key,label=label,cells=cells,source_entry_ids=sorted(sources[key]),
                           status='pending' if key in {'policy_change','prior_error','other'} else 'derived'))
    return dict(columns=[*EQUITY_COLUMNS,'所有者权益合计'],rows=output,unclassified=unclassified,
                checks={key:format(value,'.2f') for key,value in difference.items()},
                basis=GENERAL_SOURCE,complete=not unclassified and not any(difference.values()))


def disclosure_data(db, year):
    tenant=_tenant();company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    if not company:raise HTTPException(409,'请先填写企业信息')
    industry=_industry(company)
    v,e,a=models.Voucher,models.VoucherEntry,models.Account
    records=db.execute(select(e.id,e.voucher_id,e.sub_account,e.debit,e.credit,a.id.label('account_id'),a.code,a.name,a.category,v.voucher_date,v.voucher_no)
        .select_from(e).join(v,v.id==e.voucher_id).join(a,a.id==e.account_id)
        .where(v.tenant_id==tenant,e.tenant_id==tenant,a.tenant_id==tenant,v.status=='posted',v.voucher_date<=date(year,12,31))
        .order_by(v.id,e.line_no,e.id)).all()
    notes={}
    for r in records:
        row=notes.setdefault(r.account_id,dict(account_id=r.account_id,code=r.code,name=r.name,category=r.category,
            opening=Decimal(0),debit=Decimal(0),credit=Decimal(0),closing=Decimal(0),source_entry_ids=[],sources=[]))
        delta=r.debit-r.credit;row['closing']+=delta;row['source_entry_ids'].append(r.id)
        row['sources'].append(dict(voucher_id=r.voucher_id,voucher_no=r.voucher_no,entry_id=r.id))
        if r.voucher_date.year<year:row['opening']+=delta
        else:row['debit']+=r.debit;row['credit']+=r.credit
    numeric=[]
    for row in notes.values():
        numeric.append({**row,**{key:format(row[key],'.2f') for key in ('opening','debit','credit','closing')},
                        'formula':'期末借方净额＝期初借方净额＋本期借方－本期贷方','basis':GENERAL_SOURCE})
    issues=set();period=_period(db,tenant,date(year,12,31),issues)
    equity=_equity(records,year,period[2]['净利润'])
    stored={r.key:r for r in db.scalars(select(ReportFact).where(ReportFact.tenant_id==tenant,ReportFact.year==year))}
    required={'data_complete','comparative_complete','going_concern','cash_scope_complete','accounting_policies','opening_adjustments_applicable',
              'related_parties','contingencies','subsequent_events','approval_authority','approval_date','eps_applicable'}
    if company.accounting_standard=='企业会计准则':
        required.update({'compliance_statement','reporting_basis','material_judgements','policy_estimate_changes',
                         'material_item_explanations','expenses_by_nature','cashflow_supplement'})
    elif company.accounting_standard=='小企业会计准则':
        required.update({'compliance_statement','small_asset_notes','small_payroll_tax_notes','small_distribution_notes',
                         'small_guarantee_litigation','small_tax_difference','small_other_notes'})
        if period[2]['净利润']<0 or Decimal(equity['rows'][-1]['cells']['所有者权益合计'])<0:
            required.add('small_continuing_plan')
    if 'industry_'+industry in FACT_FIELDS:required.add('industry_'+industry)
    if any(r.category=='asset' and any(w in r.name for w in ('固定资产','无形资产','生物资产','油气资产','投资性房地产')) for r in records):required.add('asset_measurement_policy')
    def confirmed(key):return key in stored and stored[key].status=='confirmed' and stored[key].value is True
    oci_movement=sum((r.credit-r.debit for r in records if r.voucher_date.year==year and r.name=='其他综合收益'),Decimal(0))
    oci_activity=any(r.name=='其他综合收益' and r.voucher_date.year==year and (r.debit or r.credit) for r in records)
    if oci_activity or confirmed('oci_applicable'):
        required.update({'oci_applicable','oci_nonreclassifiable','oci_reclassifiable','oci_tax_effect','oci_reclassification','oci_description'})
    if confirmed('eps_applicable'):
        required.update({'eps_weighted_shares','eps_ordinary_profit','eps_dilution_applicable'})
        if confirmed('eps_dilution_applicable'):required.update({'eps_diluted_shares','eps_diluted_profit'})
    facts=[];pending=[]
    for key,(kind,label) in FACT_FIELDS.items():
        fact=stored.get(key);status=fact.status if fact else 'pending';value=fact.value if fact else None
        if key=='oci_applicable' and not oci_activity and not fact:status='derived';value=False
        facts.append(dict(key=key,label=label,kind=kind,required=key in required,value=value,status=status,
            basis=fact.basis if fact else '',updated_at=fact.updated_at.isoformat() if fact and fact.updated_at else None,
            editable=True,source=f'已确认披露事实 #{fact.id}' if fact else '已过账账务' if status=='derived' else None))
        if key in required and (not fact or (kind=='boolean' and value is not True and key in {'data_complete','comparative_complete','going_concern','cash_scope_complete'})):
            pending.append(dict(key=key,label=label,reason='缺少已核定事实或当前确认条件未满足'))
    if oci_activity and not confirmed('oci_applicable'):pending.append(dict(key='oci_applicable',label='其他综合收益',reason='账内存在其他综合收益发生额，不能确认本期无此事项'))
    if confirmed('opening_adjustments_applicable'):
        pending.append(dict(key='opening_adjustments',label='期初追溯调整',reason='存在政策变更或前期差错，需要期初调整矩阵及比较期重述，当前净变动表不能自动补造'))
    if (oci_activity or confirmed('oci_applicable')) and all(k in stored for k in ('oci_nonreclassifiable','oci_reclassifiable','oci_tax_effect','oci_reclassification')):
        expected=Decimal(stored['oci_nonreclassifiable'].value)+Decimal(stored['oci_reclassifiable'].value)-Decimal(stored['oci_tax_effect'].value)-Decimal(stored['oci_reclassification'].value)
        if expected!=oci_movement:pending.append(dict(key='oci_reconciliation',label='其他综合收益勾稽',reason='分项税后额与本期其他综合收益科目净变动不一致，核对重分类及内部结转'))
    eps=dict(applicable=confirmed('eps_applicable'),basic=None,diluted=None,source='已确认普通股利润及加权平均股数')
    if confirmed('eps_applicable') and all(k in stored for k in ('eps_weighted_shares','eps_ordinary_profit')):
        basic=Decimal(stored['eps_ordinary_profit'].value)/Decimal(stored['eps_weighted_shares'].value)
        eps['basic']=format(basic,'.6f')
        if confirmed('eps_dilution_applicable') and all(k in stored for k in ('eps_diluted_shares','eps_diluted_profit')):
            diluted=Decimal(stored['eps_diluted_profit'].value)/Decimal(stored['eps_diluted_shares'].value)
            eps['diluted']=format(diluted,'.6f')
            if diluted>basic:pending.append(dict(key='eps_diluted',label='稀释每股收益',reason='列入了使每股收益增加或每股亏损减少的潜在股份，须核对反稀释性'))
        elif 'eps_dilution_applicable' in stored:eps['diluted']=eps['basic']
    tax=[]
    for item in db.scalars(select(models.TaxAssetDepreciation).where(models.TaxAssetDepreciation.tenant_id==tenant,models.TaxAssetDepreciation.report_year==year).order_by(models.TaxAssetDepreciation.line_no)):
        tax.append(dict(id=item.id,line_no=item.line_no,label='A105080 第'+item.line_no+'行',original_value=str(item.orig_value),
                        book_amount=str(item.book_dep),tax_amount=str(item.tax_dep),difference=str(item.book_dep-item.tax_dep),
                        tax_basis=str(item.tax_basis),source='tax_asset_depreciations#'+str(item.id),
                        status='仅账税交叉核验',reason='按年税务底稿，不能替代逐项会计资产卡片、期初累计数及处置明细'))
    all_checks=not any(Decimal(x) for x in period[5].values())
    data_complete=confirmed('data_complete') and confirmed('comparative_complete')
    return dict(year=year,industry=industry,standard=company.accounting_standard,facts=facts,pending=pending,
        numeric_notes=numeric,balance_convention='数值附注采用借方为正、贷方为负的净额口径，期末＝期初＋借方发生额－贷方发生额。权益矩阵按列报方向，库存股正数作扣减。',
        equity=equity,eps=eps,tax_depreciation_checks=tax,report_checks={k:str(v) for k,v in period[5].items()},
        issues=sorted(issues),data_complete=data_complete,can_confirm=data_complete and not pending and equity['complete'] and all_checks and not issues,
        filing_ready=False,source_note='金额来自已过账凭证，缺失披露事实不默认为零；税务数据仅用于交叉核验')


@router.get('',dependencies=[Depends(_read)])
def read_disclosures(request:Request,year:int=Query(ge=2019,le=2100),db:Session=Depends(get_db)):
    data=disclosure_data(db,year)
    user=getattr(request.state,'user',None)
    data['can_edit']=bool(user and (user.is_super_admin or getattr(user,'_is_tenant_admin',False)))
    return data


@router.put('',dependencies=[Depends(_admin)])
def save_disclosures(payload:FactsIn,year:int=Query(ge=2019,le=2100),db:Session=Depends(get_db)):
    tenant=_tenant()
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant).with_for_update())
    if not company:raise HTTPException(409,'请先填写企业信息')
    existing={r.key:r for r in db.scalars(select(ReportFact).where(ReportFact.tenant_id==tenant,ReportFact.year==year).with_for_update())}
    changes=[]
    for item in payload.facts:
        row=existing.get(item.key)
        before={k:getattr(row,k) for k in ('value','status','basis')} if row else None
        changes.append(dict(key=item.key,before=before,after=item.model_dump()))
        if row is None:row=ReportFact(tenant_id=tenant,year=year,key=item.key);db.add(row)
        row.value=item.value;row.status=item.status;row.basis=item.basis
        row.updated_at=datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(models.OperationLog(tenant_id=tenant,action_type='report',action='更新财务报表披露事实',method='PUT',path='/api/reports/disclosures',
        summary=f'{year}年确认{len(payload.facts)}项披露事实，保留账面取数',detail=json.dumps(changes,ensure_ascii=False),status_code=200))
    db.commit()
    return {**disclosure_data(db,year),'can_edit':True}
