"""事项触发的版本化附注模板及定量核验。读取不写库，不把示例当企业事实。"""
from collections import defaultdict
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .database import get_db
from .financial_rules import _tenant, _industry
from .report_disclosures import _read, disclosure_data
from .report_applicability import PRESENTATION_SOURCE

VERSION='2026.12.4-notes-3'
SOURCES={
 'small':('小企业会计准则第86条','https://kjs.mof.gov.cn/zhengcefabu/201111/P020111118325852319878.pdf#page=32'),
 'general':('企业会计准则第30号第38—43条','https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46218.htm'),
 'financial':('企业会计准则第37号（2017修订）金融工具列报','https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170907_2694118.htm'),
 'insurance':('企业会计准则第25号第82—96条（2020修订）','https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/202202/t20220224_3790240.htm'),
 'group':('企业会计准则第41号在其他主体中权益的披露','https://www.mof.gov.cn/gkml/caizhengwengao/wg2014/wg201406/201501/t20150116_1180711.htm'),
 'revenue':('企业会计准则第14号第42—44条','https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201709/t20170907_2694006.htm'),
 'lease':('企业会计准则第21号第53—59条','https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/201910/t20191028_3411190.htm'),
 'tax':('企业会计准则第18号第25条','https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46230.htm'),
 'related':('企业会计准则第36号第9—12条及相关解释','https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46245.htm'),
 'annual':('财政部关于严格执行准则做好2024年年报工作通知','https://kjs.mof.gov.cn/gongzuotongzhi/202501/t20250106_3951168.htm'),
 'new':('财会〔2026〕11号第62—69条及分批实施','https://kjs.mof.gov.cn/zhengcefabu/202608/t20260805_3994927.htm'),
}


def _rule(ident,title,*,standards=('enterprise',),accounts=(),facts=(),source='general',industry=(),
          always=False,group=False,checks=(),narrative=False):
    return dict(id=ident,title=title,standards=list(standards),accounts=list(accounts),fact_keys=list(facts),
        source=dict(title=SOURCES[source][0],url=SOURCES[source][1]),industries=list(industry),always=always,
        consolidated=group,checks=list(checks),needs_narrative=narrative,
        fields=[dict(key='narrative',label='适用政策、业务事实与判断',kind='text',required=narrative),
                dict(key='rows',label='明细及调节表（借正贷负）',kind='table',required=bool(checks)),
                dict(key='source_ref',label='合同、台账或批准文件来源',kind='text',required=True)],
        example=dict(synthetic=True,notice='仅为填写结构，不得作为企业事实',
            rows=[dict(item='合成项目',opening='100.00',changes='20.00',closing='120.00',source_ref='合成台账')]),
        guidance='已过账金额与凭证来源自动带入；缺失事实保留待核实。不因科目余额为零推断业务不适用。')


def catalog():
    rules=[]
    small=[('small_compliance','遵循小企业准则声明','compliance_statement'),
        ('small_assets','短期投资、应收账款、存货及固定资产说明','small_asset_notes'),
        ('small_payroll_tax','职工薪酬与应交税费明细','small_payroll_tax_notes'),
        ('small_distribution','利润分配说明','small_distribution_notes'),
        ('small_guarantee','担保资产、未决诉讼仲裁','small_guarantee_litigation'),
        ('small_going_concern','严重亏损持续经营计划','small_continuing_plan'),
        ('small_tax','账税差异纳税调整过程','small_tax_difference'),('small_other','其他附注事项','small_other_notes')]
    small_accounts={'small_assets':('短期投资','应收账款','存货','原材料','库存商品','固定资产','累计折旧'),
        'small_payroll_tax':('应付职工薪酬','应交税费'),'small_distribution':('利润分配','盈余公积','本年利润'),
        'small_tax':('所得税费用','应交税费')}
    for ident,title,fact in small:rules.append(_rule(ident,title,standards=('small',),facts=(fact,),source='small',always=True,accounts=small_accounts.get(ident,())))
    for ident,title,facts in [
        ('basis','编制基础与遵循准则声明',('reporting_basis','compliance_statement','going_concern')),
        ('policies','重要会计政策、估计与重大判断',('accounting_policies','material_judgements')),
        ('changes','政策估计变更、差错及比较信息',('policy_estimate_changes','opening_adjustments_applicable','comparative_complete')),
        ('related','关联方关系、交易及关键管理人员',('related_parties',)),
        ('contingencies','承诺、诉讼及或有事项',('contingencies',)),
        ('subsequent','资产负债表日后事项',('subsequent_events',)),
        ('approval','批准报出者及日期',('approval_authority','approval_date')),
        ('expense_nature','费用按性质分类及现金流量补充',('expenses_by_nature','cashflow_supplement','cash_scope_complete'))]:
        rules.append(_rule(ident,title,facts=facts,always=True,source='related' if ident=='related' else 'general'))
    ordinary=[
        ('cash','货币资金与受限资金',('库存现金','银行存款','其他货币资金'),('cash_scope_complete',),(),False),
        ('receivables','应收账款、票据及其他应收明细',('应收账款','应收票据','其他应收款'),(),('sum_closing',),True),
        ('inventory','存货分类、计价与跌价',('存货','原材料','库存商品','生产成本','周转材料','存货跌价准备'),(),('sum_closing',),True),
        ('fixed_assets','固定资产原值、折旧、减值与变动',('固定资产','累计折旧','固定资产减值准备'),('asset_measurement_policy',),('rollforward','sum_closing'),True),
        ('construction_in_progress','在建工程、工程物资与减值',('在建工程','工程物资'),(),('rollforward','sum_closing'),True),
        ('investment_property','投资性房地产计量与变动',('投资性房地产','投资性房地产累计折旧','投资性房地产累计摊销'),(),('rollforward','sum_closing'),True),
        ('intangibles','无形资产、开发支出与研发资本化',('无形资产','累计摊销','开发支出','研发支出'),('asset_measurement_policy',),('rollforward','sum_closing'),True),
        ('biological','生物资产分类及折旧减值',('生产性生物资产','消耗性生物资产','公益性生物资产'),('industry_agriculture',),('rollforward','sum_closing'),True),
        ('oil_gas','油气资产、折耗与弃置义务',('油气资产','累计折耗','油气资产累计折耗'),(),('rollforward','sum_closing'),True),
        ('goodwill','商誉分摊、测试与减值',('商誉','商誉减值准备'),(),('sum_closing',),True),
        ('payables','应付及其他应付款明细',('应付账款','应付票据','其他应付款'),(),('sum_closing',),True),
        ('payroll','职工薪酬组成与变动',('应付职工薪酬',),(),('rollforward','sum_closing'),True),
        ('taxes','应交税费与所得税费用',('应交税费','所得税费用','递延所得税资产','递延所得税负债'),(),('sum_closing',),True),
        ('borrowing','借款、债券、利率及到期结构',('短期借款','长期借款','应付债券'),(),('sum_closing',),True),
        ('provisions','预计负债与主要估计',('预计负债',),('contingencies',),('rollforward','sum_closing'),True),
        ('government_grants','政府补助分类、条件与变动',('递延收益','其他收益'),(),('sum_closing',),True),
        ('equity','股本、其他权益工具及利润分配',('实收资本','股本','资本公积','盈余公积','利润分配','库存股','其他综合收益'),(),(),False),
        ('revenue','收入及分部、履约义务说明',('主营业务收入','其他业务收入'),('material_item_explanations',),(),False),
        ('contract','合同资产负债、结算、合同成本及减值',('合同资产','合同负债','合同结算','合同履约成本','合同取得成本'),('material_item_explanations',),('sum_closing',),True),
        ('lease','使用权资产、租赁负债及未折现到期分析',('使用权资产','租赁负债'),(),('rollforward','sum_closing'),True),
        ('investment','长期股权投资、投资收益与减值',('长期股权投资',),(),('rollforward','sum_closing'),True),
        ('fair_value','公允价值层次、估值技术及调节',('交易性金融资产','其他权益工具投资','衍生金融资产','交易性金融负债'),(),('sum_closing',),True),
        ('held_for_sale','持有待售及终止经营',('持有待售资产','持有待售负债'),(),('sum_closing',),True),
    ]
    for ident,title,accounts,facts,checks,narrative in ordinary:
        source='revenue' if ident in {'revenue','contract'} else 'lease' if ident=='lease' else 'tax' if ident=='taxes' else 'general'
        rules.append(_rule(ident,title,accounts=accounts,facts=facts,checks=checks,narrative=narrative,source=source))
    for ident,title in [
        ('financial_categories','金融工具分类与计量基础'),('credit_risk','信用风险、分期及预期信用损失'),
        ('liquidity_risk','金融负债合同未折现到期分析'),('market_risk','市场风险敞口与敏感性分析'),
        ('financial_transfer','转移、终止确认与继续涉入'),('offsetting','抵销权、净额结算与总额披露'),
        ('hedging','套期关系、有效性与储备调节'),('capital_management','资本管理目标、政策与监管要求')]:
        rules.append(_rule(ident,title,source='financial',industry=('finance','insurance'),narrative=True,checks=('structured',)))
    for ident,title,checks in [
        ('insurance_groups','保险合同组、签发与再保险及亏损组分类',('structured',)),
        ('insurance_rollforward','保险/再保险合同余额、履约现金流与CSM调节',('rollforward',)),
        ('insurance_acquisition','保险获取现金流资产与减值调节',('rollforward',)),
        ('insurance_service','保险服务收入费用、投资成分剔除及财务变动',('structured',)),
        ('insurance_csm','CSM剩余摊销期限及责任单元',('structured',)),
        ('insurance_judgements','精算估计、折现、风险调整及敏感性',('structured',))]:
        rules.append(_rule(ident,title,source='insurance',industry=('insurance',),narrative=True,checks=checks))
    for ident,title in [('group_scope','控制判断、范围变化及合并政策'),('group_nci','重大少数股东权益与子公司汇总信息'),
        ('group_restrictions','对子公司资产资金使用限制及支持承诺'),('group_unconsolidated','联营合营及未合并结构化主体风险'),
        ('group_acquisition','取得/丧失控制权、商誉及购买价分配')]:
        rules.append(_rule(ident,title,source='group',group=True,narrative=True,checks=('structured',)))
    rules.append(_rule('new_presentation','新列报分类、管理层业绩指标及首次执行调节',source='new',narrative=True,checks=('structured',)))
    rules.append(_rule('additional_disclosures','企业特有及其他必要披露事项',standards=('small','enterprise'),narrative=True))
    return deepcopy(rules)


CATALOG={r['id']:r for r in catalog()}


class NoteEvidence(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    rule_id:str
    source_ref:str=Field(min_length=2,max_length=500)
    narrative:str=Field(default='',max_length=5000)
    rows:list[dict[str,Any]]=Field(default_factory=list,max_length=500)
    complete:bool=Field(default=False,strict=True)

    @model_validator(mode='after')
    def validate_rows(self):
        if self.rule_id not in CATALOG:raise ValueError('未知附注模板')
        if not self.source_ref.strip():raise ValueError('附注须有实际来源')
        allowed={'item','opening','changes','closing','amount','period','party','risk','tenor','rate','source_ref'}
        for row in self.rows:
            if not row or set(row)-allowed:raise ValueError('附注明细列无效')
            if not isinstance(row.get('item'),str) or not 1<=len(row['item'].strip())<=150:raise ValueError('附注明细须有项目名称')
            for key,value in row.items():
                if key in {'opening','changes','closing','amount','rate'}:
                    if type(value) is bool or not isinstance(value,(str,int,Decimal)):raise ValueError('金额须为十进制字符串或整数')
                    try:number=Decimal(value)
                    except (InvalidOperation,ValueError):raise ValueError('明细金额无效')
                    if not number.is_finite() or abs(number)>Decimal('1000000000000000000') or number.as_tuple().exponent<-6:raise ValueError('明细金额须有限且最多6位小数')
                    row[key]=str(number)
                elif not isinstance(value,str) or len(value)>500:raise ValueError('明细说明须为文本且最多500字')
        return self


class NotesInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    year:int=Field(ge=2019,le=2100,strict=True)
    listing_status:Literal['unspecified','nonlisted','domestic_listed','cross_listed','early_adopter']='unspecified'
    consolidated:bool=Field(default=False,strict=True)
    scope_complete:bool=Field(default=False,strict=True)
    evidence:list[NoteEvidence]=Field(default_factory=list,max_length=100)

    @model_validator(mode='after')
    def unique(self):
        if len({e.rule_id for e in self.evidence})!=len(self.evidence):raise ValueError('同一模板不能重复提交证据')
        return self


def _ledger(db,year):
    tenant=_tenant();e,v,a=models.VoucherEntry,models.Voucher,models.Account
    rows=db.execute(select(e.id,e.sub_account_id,e.sub_account,e.debit,e.credit,v.id.label('voucher_id'),v.voucher_no,
        v.voucher_date,a.id.label('account_id'),a.code,a.name,a.category).select_from(e).join(v,v.id==e.voucher_id).join(a,a.id==e.account_id)
        .where(e.tenant_id==tenant,v.tenant_id==tenant,a.tenant_id==tenant,v.status=='posted',v.voucher_date<=date(year,12,31))
        .order_by(a.code,e.id)).all()
    details={}
    for row in rows:
        key=(row.account_id,row.sub_account_id or row.sub_account or '')
        item=details.setdefault(key,dict(account_id=row.account_id,code=row.code,name=row.name,sub_account=row.sub_account or '未指定明细',
            opening=Decimal(0),debit=Decimal(0),credit=Decimal(0),closing=Decimal(0),sources=[]))
        delta=row.debit-row.credit;item['closing']+=delta
        if row.voucher_date.year<year:item['opening']+=delta
        else:item['debit']+=row.debit;item['credit']+=row.credit
        item['sources'].append(dict(voucher_id=row.voucher_id,voucher_no=row.voucher_no,entry_id=row.id))
    return [{**r,**{key:str(r[key]) for key in ('opening','debit','credit','closing')}} for r in details.values()]


def build_notes(db,year,payload=None,listing_status='unspecified',consolidated=False):
    if payload is None:payload=NotesInput(year=year,listing_status=listing_status,consolidated=consolidated)
    if payload.year!=year:raise HTTPException(422,'附注年度与工作底稿年度不一致')
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant()))
    if not company:raise HTTPException(409,'请先填写企业信息')
    if company.accounting_standard not in {'小企业会计准则','企业会计准则'}:raise HTTPException(409,'当前执行准则尚无已核验附注模板')
    standard='small' if company.accounting_standard=='小企业会计准则' else 'enterprise'
    industry=_industry(company)
    if any(w in (company.industry or '').lower() for w in ('银行','证券','金融','bank','securit','finance')):industry='finance'
    if any(w in (company.industry or '').lower() for w in ('保险','insurance')):industry='insurance'
    data=disclosure_data(db,year);facts={f['key']:f for f in data['facts']};details=_ledger(db,year)
    evidence={e.rule_id:e for e in payload.evidence};notes=[];pending=[];errors=[];applied=[]
    effective={'cross_listed':2027,'domestic_listed':2029,'nonlisted':2030}.get(payload.listing_status)
    new_format=standard=='enterprise' and (payload.listing_status=='early_adopter' or effective is not None and year>=effective)
    if standard=='enterprise' and year>=2027 and payload.listing_status=='unspecified':errors.append('须核实上市/提前执行类别，不能猜测附注适用的列报版本')
    for template in catalog():
        if standard not in template['standards']:continue
        if template['id']=='additional_disclosures' and standard=='small':
            template['source']=dict(title=SOURCES['small'][0],url=SOURCES['small'][1])
        ident=template['id'];matched=[r for r in details if r['name'] in template['accounts']]
        has_activity=any(Decimal(r['opening']) or Decimal(r['debit']) or Decimal(r['credit']) for r in matched)
        required=template['always'] or has_activity or industry in template['industries'] or template['consolidated'] and payload.consolidated
        if ident=='new_presentation':required=new_format
        if ident=='small_going_concern':required=any(f['key']=='small_continuing_plan' and f['required'] for f in data['facts'])
        submitted=evidence.get(ident)
        if submitted:required=True;applied.append(ident)
        trigger='执行准则常规披露' if template['always'] else '已过账科目发生额或期初余额' if has_activity else '企业行业匹配' if industry in template['industries'] else '合并范围/新列报版本' if required else '当前账内未触发，仍需完整业务范围核验'
        missing=[];checks=[]
        if required:
            for key in template['fact_keys']:
                fact=facts[key]
                if fact['status']=='pending':missing.append(fact['label']+'尚未核定')
                if fact['kind']=='boolean' and key in {'going_concern','cash_scope_complete','comparative_complete'} and fact['value'] is not True:
                    missing.append(fact['label']+'条件未满足')
            if template['needs_narrative'] and not (submitted and submitted.narrative):missing.append('缺少该事项的业务、计量政策或关键判断，通用政策文本不能替代')
            if template['checks'] and not (submitted and submitted.rows):missing.append('缺少来源完整的事项级明细/调节表')
            if submitted:
                if not submitted.complete:missing.append('该来源明细尚未核验完整性')
                if 'structured' in template['checks'] and any(not ({'amount','opening','closing','rate'}&row.keys()) for row in submitted.rows):
                    missing.append('事项级明细须有可核对的定量字段，只有项目名称不构成完整披露')
                if 'rollforward' in template['checks']:
                    for index,row in enumerate(submitted.rows,start=1):
                        if not {'opening','changes','closing'}<=row.keys():missing.append(f'第{index}行缺期初、变动或期末')
                        else:
                            delta=Decimal(row['opening'])+Decimal(row['changes'])-Decimal(row['closing'])
                            checks.append(dict(item=row['item'],formula='期初＋本期变动－期末',difference=str(delta),passed=delta==0))
                            if delta:missing.append(f'第{index}行期初变动与期末不一致')
                    if matched and submitted.rows and all({'opening','changes'}<=row.keys() for row in submitted.rows):
                        for field,label in [('opening','明细期初与账内期初'),('changes','明细变动与账内净发生')]:
                            actual=sum((Decimal(row[field]) for row in submitted.rows),Decimal(0))
                            expected=sum((Decimal(row['opening']) if field=='opening' else Decimal(row['debit'])-Decimal(row['credit']) for row in matched),Decimal(0))
                            delta=actual-expected
                            checks.append(dict(item=label,formula='事项明细合计－匹配总账借方净额',difference=str(delta),passed=delta==0))
                            if delta:missing.append(label+'不一致')
                if 'sum_closing' in template['checks']:
                    if any('closing' not in row for row in submitted.rows):missing.append('明细缺期末借方净额，不能与账内项目勾稽')
                    elif submitted.rows:
                        expected=sum((Decimal(r['closing']) for r in matched),Decimal(0));actual=sum((Decimal(r['closing']) for r in submitted.rows),Decimal(0));delta=actual-expected
                        checks.append(dict(item='明细与总账',formula='明细期末借方净额合计－匹配科目期末借方净额',difference=str(delta),passed=delta==0))
                        if delta:missing.append('事项明细合计与账内匹配科目不一致')
        status='pending' if required and missing else 'prepared' if required else 'scope_review'
        pending.extend(dict(rule_id=ident,title=template['title'],reason=reason) for reason in sorted(set(missing)))
        notes.append(dict(template,required=required,status=status,trigger_reason=trigger,check_rules=template['checks'],
            ledger_rows=[r for r in data['numeric_notes'] if r['name'] in template['accounts']],subledger_rows=matched,
            confirmed_facts=[facts[k] for k in template['fact_keys']],checks=checks,missing=sorted(set(missing)),
            evidence=submitted.model_dump(mode='json') if submitted else None,
            suggested_text='已自动归集相关科目及来源，请补充清单中证据。' if required else '账内未见该事项并不代表不存在表外事项；确认完整业务范围后可保持未触发。'))
    if standard=='small' and industry in {'finance','insurance'}:errors.append('金融保险企业不能直接套用小企业准则模板，请先核实准则适用性')
    if not payload.scope_complete:pending.append(dict(rule_id='scope',title='披露事项范围',reason='须核实完整业务、表外及期后事项；不能仅凭现有科目推断未发生'))
    unused=set(evidence)-{r['id'] for r in notes}
    if unused:errors.append('证据模板与企业执行准则不匹配：'+','.join(sorted(unused)))
    return dict(year=year,company=company.name,standard=company.accounting_standard,industry=industry,
        listing_status=payload.listing_status,consolidated=payload.consolidated,templates_version=VERSION,
        presentation_version='财会〔2026〕11号' if new_format else '小企业第86条' if standard=='small' else '财会〔2014〕7号',
        notes=notes,pending=pending,errors=errors,requirements_ready=not pending and not errors,filing_ready=False,
        scope_complete=payload.scope_complete,coverage=dict(catalog=len(CATALOG),applicable=sum(r['required'] for r in notes),
            prepared=sum(r['status']=='prepared' for r in notes),pending=sum(r['status']=='pending' for r in notes)),
        limitations=['模板覆盖常规及已列专项披露，不代表法规或企业业务的穷尽清单；特别监管要求须核实',
            '自动金额来自已过账凭证；未过账、表外、精算估计、合同条款及期后事实不能从总账恢复',
            'requirements_ready仅指当前已核验输入及模板条件具备，不代替会计主管签收、审计或正式报送批准'],
        source_url=PRESENTATION_SOURCE if new_format else SOURCES['small' if standard=='small' else 'general'][1])


def workspace_preview(db,raw_dict):
    payload=NotesInput.model_validate(raw_dict)
    return build_notes(db,payload.year,payload,payload.listing_status,payload.consolidated)


def workspace_validate(raw_dict):
    return NotesInput.model_validate(raw_dict).model_dump(mode='json')


def notes_workbook(data):
    book=Workbook();index=book.active;index.title='适用范围与例外'
    index.append(['年度',data['year']]);index.append(['模板版本',VERSION]);index.append(['列报版本',data['presentation_version']])
    for item in [*data['errors'],*(p['title']+'：'+p['reason'] for p in data['pending']),*data['limitations']]:index.append(['待核验',item])
    notes=book.create_sheet('事项附注模板');notes.append(['模板','触发','状态','缺失','依据','来源'])
    detail=book.create_sheet('自动明细与凭证');detail.append(['模板','科目','明细','期初借方净额','本期借方','本期贷方','期末借方净额','凭证'])
    checks=book.create_sheet('定量核验');checks.append(['模板','核验','公式','差额','通过'])
    for note in data['notes']:
        notes.append([note['title'],note['trigger_reason'],note['status'],'；'.join(note['missing']),note['source']['title'],note['source']['url']])
        for row in note['subledger_rows']:detail.append([note['title'],row['name'],row['sub_account'],row['opening'],row['debit'],row['credit'],row['closing'],', '.join(r['voucher_no'] for r in row['sources'])])
        for row in note['checks']:checks.append([note['title'],row['item'],row['formula'],row['difference'],row['passed']])
    for sheet in book:
        sheet.freeze_panes='A2'
        for cells in sheet:
            for cell in cells:
                if isinstance(cell.value,str):cell.data_type='s'
    result=BytesIO();book.save(result);return result.getvalue()


router=APIRouter(prefix='/api/reports/statutory-notes',tags=['statutory-notes'],dependencies=[Depends(_read)])


@router.get('/catalog')
def read_catalog():return dict(version=VERSION,templates=catalog(),sources=[dict(title=t,url=u) for t,u in SOURCES.values()])


@router.get('')
def read_notes(year:int=Query(ge=2019,le=2100),listing_status:Literal['unspecified','nonlisted','domestic_listed','cross_listed','early_adopter']='unspecified',
               consolidated:bool=False,db:Session=Depends(get_db)):
    return build_notes(db,year,None,listing_status,consolidated)


@router.post('/preview')
def preview_notes(payload:NotesInput,db:Session=Depends(get_db)):
    return workspace_preview(db,payload.model_dump(mode='json'))


@router.post('/export-excel')
def export_notes(payload:NotesInput,db:Session=Depends(get_db)):
    data=workspace_preview(db,payload.model_dump(mode='json'))
    return StreamingResponse(iter([notes_workbook(data)]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition':f'attachment; filename="statutory-notes-{payload.year}.xlsx"'})
