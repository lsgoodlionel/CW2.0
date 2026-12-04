"""附注章节、可追溯核验包与真人复核记录；不替代外部审计意见。"""
import hashlib
import io
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal,Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .database import get_db
from .financial_rules import _tenant
from .report_disclosures import _read, disclosure_data
from .report_applicability import profile
from .company_staff import resolve

SOURCE = 'https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46218.htm'
SMALL_SOURCE='https://kjs.mof.gov.cn/zhengcefabu/201111/P020111118325852319878.pdf#page=32'
ACTION = '财务核验包复核记录'
router = APIRouter(prefix='/api/reports/package', tags=['report-package'])


def package_data(db, year, listing_status='unspecified',notes_input=None):
    tenant = _tenant()
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    data = disclosure_data(db, year)
    accountant=resolve(db,company,'accountant')
    facts = {f['key']: f for f in data['facts']}
    def fact(key):
        row = facts.get(key)
        return dict(key=key, label=row['label'], value=row['value'], status=row['status'],
                    basis=row['basis']) if row else dict(key=key, status='pending', value=None)
    sections = [
        dict(key='entity', title='一、企业基本情况', basis='第39条（一）', status='derived',
             content=dict(name=company.name, registered_address=company.reg_address,
                          established=company.establish_date, industry=company.industry,
                          standard=company.accounting_standard, currency=company.currency,
                          period=f'{year}-01-01 至 {year}-12-31',
                          accounting_supervisor=dict(employee_id=accountant.id,name=accountant.name)
                              if accountant else None)),
        dict(key='basis', title='二、编制基础与遵循准则声明', basis='第38—40条',
             facts=[fact(k) for k in ('going_concern','compliance_statement','reporting_basis')]),
        dict(key='policies', title='三、重要政策、估计与判断', basis='第39、41条',
             facts=[fact(k) for k in ('accounting_policies','material_judgements','asset_measurement_policy')]),
        dict(key='changes', title='四、政策估计变更与差错更正', basis='第39条、准则第28号',
             facts=[fact(k) for k in ('opening_adjustments_applicable','policy_estimate_changes')]),
        dict(key='items', title='五、报表重要项目及比较数据', basis='第39、42条',
             facts=[fact(k) for k in ('comparative_complete','material_item_explanations')],
             rows=data['numeric_notes']),
        dict(key='expenses', title='六、费用性质与现金流量补充说明', basis='第42—43条、准则第31号',
             facts=[fact(k) for k in ('expenses_by_nature','cash_scope_complete','cashflow_supplement')]),
        dict(key='related', title='七、关联方、承诺与或有事项', basis='第39条、准则第13、36号',
             facts=[fact(k) for k in ('related_parties','contingencies')]),
        dict(key='events', title='八、资产负债表日后事项', basis='第39条、准则第29号',
             facts=[fact('subsequent_events')]),
        dict(key='approval', title='九、批准报出', basis='第39条（七）',
             facts=[fact('approval_authority'),fact('approval_date')]),
    ]
    small=company.accounting_standard=='小企业会计准则'
    if small:
        # 第86条八项，保留基本情况及批准报出作为附加核验信息。
        sections=[sections[0],*[
            dict(key=key,title=title,basis='小企业会计准则第86条',facts=[fact(k) for k in keys])
            for key,title,keys in [
                ('small_compliance','一、遵循小企业会计准则声明',['compliance_statement']),
                ('small_assets','二、短期投资、应收账款、存货及固定资产',['small_asset_notes']),
                ('small_payroll_tax','三、职工薪酬与应交税费',['small_payroll_tax_notes']),
                ('small_distribution','四、利润分配',['small_distribution_notes']),
                ('small_guarantee','五、担保与诉讼仲裁',['small_guarantee_litigation']),
                ('small_continuing','六、严重亏损持续经营计划',['small_continuing_plan']),
                ('small_tax','七、所得税纳税调整过程',['small_tax_difference']),
                ('small_other','八、其他事项',['small_other_notes']),
            ]],dict(key='items',title='账内项目及来源',basis='小企业会计准则第86条',rows=data['numeric_notes'],status='derived')]
    for section in sections:
        section['source_url'] = SMALL_SOURCE if small else SOURCE
        if 'facts' in section:
            section['status'] = 'pending' if any(f['status']=='pending' for f in section['facts'] if
                f['key'] not in {'asset_measurement_policy','small_continuing_plan'} or facts[f['key']]['required']) else 'confirmed'
    applicability = profile(company, year, listing_status)
    # 附注工作底稿与基本报表的可报送资格分开，不因填满文本即可发出法定意见。
    blockers = list(applicability['blockers']) if not small else []
    blockers += [p['label']+'：'+p['reason'] for p in data['pending']]
    blockers += data['issues']
    if not accountant:blockers.append('企业信息的会计主管尚未关联有效在职员工及匹配任职，请到人员与审批设置')
    if not data['equity']['complete']: blockers.append('权益矩阵仍有未分类事项或勾稽差异')
    for label, amount in data['report_checks'].items():
        if amount and Decimal(amount): blockers.append(label+'勾稽不平')
    from .statutory_notes import build_notes,NotesInput
    if notes_input is not None and not isinstance(notes_input,NotesInput):notes_input=NotesInput.model_validate(notes_input)
    statutory=build_notes(db,year,notes_input,listing_status)
    quantitative_ids={note['id'] for note in statutory['notes'] if note['required'] and note['check_rules']}
    statutory_blockers=list(statutory['errors'])+[p['title']+'：'+p['reason'] for p in statutory['pending'] if p['rule_id'] in quantitative_ids]
    blockers.extend(statutory_blockers)
    # 明示业务特定准则需要的明细，不能把通用附注章节称作所有企业完整法定披露。
    limits = ['行业及业务专用准则披露仍须逐项核对，通用章节并非所有法定附注的穷尽清单',
              '核验记录仅证明系统账号确认过该快照，不认证执业资格，不替代审计或正式报送批准']
    snapshot = dict(schema='cw-report-package-v1', year=year, standard=company.accounting_standard,
        company=company.name, industry=company.industry, listing_status=listing_status,
        sections=sections, equity=data['equity'], eps=data['eps'], tax_checks=data['tax_depreciation_checks'],
        report_checks=data['report_checks'], blockers=sorted(set(blockers)), limitations=limits,
        statutory_notes=statutory,statutory_blockers=statutory_blockers,statutory_ready=statutory['requirements_ready'],
        filing_ready=False)
    raw = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(',',':'))
    return dict(snapshot, fingerprint=hashlib.sha256(raw.encode()).hexdigest(),
                can_submit=not blockers and data['can_confirm'])


def _history(db, year, fingerprint):
    rows = db.scalars(select(models.OperationLog).where(models.OperationLog.tenant_id == _tenant(),
        models.OperationLog.action == ACTION, models.OperationLog.entity_id == str(year))
        .order_by(models.OperationLog.id.desc())).all()
    output = []
    for row in rows:
        try: record = json.loads(row.detail)
        except (ValueError,TypeError): continue
        output.append(dict(record, id=row.id, current=record.get('fingerprint')==fingerprint))
    return output


def _selected_notes(db,year,listing_status,ident):
    if ident is None:return None,None
    from .report_workspace import ReportingWorkspace,_view
    from .statutory_notes import NotesInput
    row=db.scalar(select(ReportingWorkspace).where(ReportingWorkspace.tenant_id==_tenant(),ReportingWorkspace.id==ident))
    if row is None or row.kind!='statutory_notes' or row.year!=year:raise HTTPException(404,'本年度附注工作底稿不存在')
    if row.synthetic:raise HTTPException(409,'合成演示底稿不能作为企业核验包依据')
    if _view(db,row)['stale']:raise HTTPException(409,'所选附注底稿来源已变化，请先重新计算')
    payload=NotesInput.model_validate(row.payload)
    if payload.listing_status!=listing_status:raise HTTPException(409,'所选附注与核验包的准则执行类别不一致')
    return payload,dict(id=row.id,title=row.title,revision=row.revision,status=row.status)


@router.get('', dependencies=[Depends(_read)])
def read_package(year:int=Query(ge=2019,le=2100), listing_status:Literal[
    'unspecified','nonlisted','domestic_listed','cross_listed','early_adopter']='unspecified',
    db:Session=Depends(get_db),notes_workspace_id:Annotated[int|None,Query(gt=0)]=None):
    notes,source=_selected_notes(db,year,listing_status,notes_workspace_id)
    result = package_data(db,year,listing_status,notes_input=notes)
    result['notes_source']=source
    result['reviews'] = _history(db,year,result['fingerprint'])
    result['professional_signoff'] = '未核验专业签署资格；请由实际负责财务人员完成复核'
    return result


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra='forbid',str_strip_whitespace=True)
    fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    decision: Literal['submit','accept','reject']
    responsibility: str = Field(min_length=2,max_length=100)
    evidence: str = Field(min_length=5,max_length=2000)
    listing_status: Literal['unspecified','nonlisted','domestic_listed','cross_listed','early_adopter']='unspecified'
    notes_workspace_id:int|None=Field(default=None,gt=0,strict=True)


@router.post('/reviews', dependencies=[Depends(_read)])
def review_package(payload:ReviewIn,request:Request,year:int=Query(ge=2019,le=2100),db:Session=Depends(get_db)):
    tenant = _tenant()
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant).with_for_update())
    notes,source=_selected_notes(db,year,payload.listing_status,payload.notes_workspace_id)
    result = package_data(db,year,payload.listing_status,notes_input=notes)
    if payload.fingerprint != result['fingerprint']: raise HTTPException(409,'账务或披露已变化，请重新读取核验包')
    actor = request.state.user
    if not actor.is_active: raise HTTPException(403,'当前账号已停用')
    if payload.decision=='submit':
        allowed=actor.is_super_admin or getattr(actor,'_is_tenant_admin',False) or any(
            employee and employee.id==actor.employee_id for employee in
            [resolve(db,company,'bookkeeper'),resolve(db,company,'recorder')])
        if not allowed:raise HTTPException(403,'仅企业记账/录入责任人或账套管理员可以提交核验包')
    else:
        supervisor=resolve(db,company,'accountant')
        if not supervisor or actor.employee_id!=supervisor.id:
            raise HTTPException(403,'须由企业信息中已关联的在职会计主管使用本人绑定账号复核')
    history = _history(db,year,result['fingerprint'])
    latest = next((r for r in history if r['current']),None)
    if payload.decision=='submit':
        if not result['can_submit']: raise HTTPException(409,'核验包仍有待核对事项，不能提交签收')
        if latest and latest['decision']=='submit': raise HTTPException(409,'当前快照已提交，等待另一位人员复核')
    else:
        if not latest or latest['decision']!='submit': raise HTTPException(409,'请先提交当前快照，再由另一位人员复核')
        if latest['actor_id']==actor.id or (actor.employee_id and latest.get('employee_id')==actor.employee_id):
            raise HTTPException(409,'提交人与复核人须为不同人员，不能使用本人另一账号复核')
        if payload.decision=='accept' and not result['can_submit']: raise HTTPException(409,'当前仍有未解决核验项')
    record = dict(year=year,fingerprint=result['fingerprint'],decision=payload.decision,
        responsibility=payload.responsibility,evidence=payload.evidence,actor_id=actor.id,
        actor_name=actor.display_name or actor.username,username=actor.username,
        recorded_at=datetime.now(timezone.utc).isoformat(),listing_status=payload.listing_status,
        employee_id=actor.employee_id,qualification_verified=False,filing_ready=False,notes_source=source)
    db.add(models.OperationLog(tenant_id=tenant,action_type='report',action=ACTION,entity_id=str(year),
        method='POST',path='/api/reports/package/reviews',operator=actor.username,
        summary='财务核验快照'+{'submit':'提交','accept':'复核通过','reject':'退回'}[payload.decision],
        status_code=200,detail=json.dumps(record,ensure_ascii=False)))
    db.commit()
    return record


def workbook(data):
    book=Workbook();book.remove(book.active)
    def cell(value):
        text = str(value) if value is not None else '待核对'
        return "'"+text if text.startswith(('=','+','-','@')) else text
    summary=book.create_sheet('核验状态');summary.append(['企业',cell(data['company'])]);summary.append(['年度',data['year']])
    summary.append(['快照SHA256',data['fingerprint']]);summary.append(['正式可报送', '否'])
    for item in [*data['blockers'],*data['limitations']]: summary.append(['待核验或边界',cell(item)])
    notes=book.create_sheet('附注章节');notes.append(['章节','状态','项目','内容','确认依据','原文'])
    for section in data['sections']:
        for fact in section.get('facts',[]):
            notes.append([cell(section['title']),fact['status'],cell(fact.get('label',fact['key'])),
                          cell(fact['value']),cell(fact.get('basis')),section['source_url']])
        for key,value in section.get('content',{}).items(): notes.append([cell(section['title']),'自动取值',key,cell(value),'企业设置',SOURCE])
    amounts=book.create_sheet('项目数值与来源');amounts.append(['科目','期初借方净额','本期借方','本期贷方','期末借方净额','凭证来源'])
    for section in data['sections']:
        for row in section.get('rows',[]): amounts.append([cell(row['name']),row['opening'],row['debit'],row['credit'],row['closing'],cell(', '.join(s['voucher_no'] for s in row['sources']))])
    reviews=book.create_sheet('人工复核记录');reviews.append(['时间','人员','岗位责任','决定','快照是否当前','依据'])
    for record in data.get('reviews',[]): reviews.append([record['recorded_at'],cell(record['actor_name']),cell(record['responsibility']),record['decision'],record['current'],cell(record['evidence'])])
    if 'statutory_notes' in data:
        statutory=book.create_sheet('事项附注核验');statutory.append(['模板','触发依据','状态','缺失事项','原文依据'])
        for note in data['statutory_notes']['notes']:
            statutory.append([cell(note['title']),cell(note['trigger_reason']),cell(note['status']),cell('；'.join(note['missing'])),note['source']['url']])
    for sheet in book:
        sheet.freeze_panes='A2'
        for col in sheet.columns: sheet.column_dimensions[col[0].column_letter].width=30
    stream=io.BytesIO();book.save(stream);return stream.getvalue()


@router.get('/export', dependencies=[Depends(_read)])
def export_package(year:int=Query(ge=2019,le=2100),listing_status:Literal[
    'unspecified','nonlisted','domestic_listed','cross_listed','early_adopter']='unspecified',db:Session=Depends(get_db),
    notes_workspace_id:Annotated[int|None,Query(gt=0)]=None):
    data=read_package(year,listing_status,db,notes_workspace_id)
    return StreamingResponse(iter([workbook(data)]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition':f'attachment; filename="report-review-package-{year}.xlsx"'})
