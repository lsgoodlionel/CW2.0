"""租户财务工作底稿：保存证据输入、修订、动态来源校验与主管复核。"""
import hashlib
import importlib
import json
import io
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from openpyxl import load_workbook
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Boolean, DateTime, Integer, JSON, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import models
from .company_staff import resolve
from .config import settings
from .database import Base, get_db
from .financial_rules import _tenant
from .report_disclosures import _read
from .tenant import TenantMixin

KINDS={'statutory_notes':'statutory_notes','sector_statements':'sector_statements',
       'complex_consolidation':'complex_consolidation','complex_statements':'complex_statements','valuation':'valuation_workpapers','regulatory':'regulatory_workpapers','insurance_regulatory':'insurance_regulatory_forms','advanced_measurement':'advanced_measurement','regulatory_details':'regulatory_details','bank_disclosures':'bank_disclosures'}
LABELS={'statutory_notes':'法定附注','sector_statements':'金融保险专表','complex_consolidation':'复杂合并事项','complex_statements':'复杂合并两期四表','valuation':'精算估值测算','regulatory':'监管专表核验','insurance_regulatory':'保险偿付主表','advanced_measurement':'高级计量与信用回收','regulatory_details':'监管明细与集团表','bank_disclosures':'银行公开监管披露'}
READY_KEYS={'statutory_notes':'requirements_ready','sector_statements':'statements_ready','complex_consolidation':'worksheet_ready','complex_statements':'statements_ready','valuation':'valuation_ready','regulatory':'regulatory_ready','insurance_regulatory':'insurance_ready','advanced_measurement':'measurement_ready','regulatory_details':'details_ready','bank_disclosures':'bank_ready'}
Kind=Literal['statutory_notes','sector_statements','complex_consolidation','complex_statements','valuation','regulatory','insurance_regulatory','advanced_measurement','regulatory_details','bank_disclosures']


class ReportingWorkspace(Base,TenantMixin):
    __tablename__='reporting_workspaces'
    id:Mapped[int]=mapped_column(Integer,primary_key=True)
    title:Mapped[str]=mapped_column(String(200))
    kind:Mapped[str]=mapped_column(String(40))
    year:Mapped[int]=mapped_column(Integer,index=True)
    payload:Mapped[dict]=mapped_column(JSON)
    fingerprint:Mapped[str]=mapped_column(String(64))
    engine_version:Mapped[str]=mapped_column(String(100))
    status:Mapped[str]=mapped_column(String(20),default='draft')
    revision:Mapped[int]=mapped_column(Integer,default=1)
    created_by:Mapped[str]=mapped_column(String(50))
    events:Mapped[list]=mapped_column(JSON,default=list)
    needs_revalidation:Mapped[bool]=mapped_column(Boolean,default=False)
    synthetic:Mapped[bool]=mapped_column(Boolean,default=False)
    archives:Mapped[list]=mapped_column(JSON,default=list)
    created_at:Mapped[datetime]=mapped_column(DateTime,default=lambda:datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at:Mapped[datetime]=mapped_column(DateTime,default=lambda:datetime.now(timezone.utc).replace(tzinfo=None))


def _module(kind):return importlib.import_module('.'+KINDS[kind],package='app')


def _json(value):return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def validate_payload(kind,payload):
    if kind not in KINDS or not isinstance(payload,dict):raise ValueError('底稿类型或输入格式不正确')
    try:raw=_json(payload)
    except (TypeError,ValueError):raise ValueError('输入须为有限数值的JSON对象')
    if len(raw.encode())>2*1024*1024:raise ValueError('底稿输入不能超过2MB，请拆分证据明细')
    def inspect(value):
        if isinstance(value,dict):
            if any(str(k).lower() in {'api_key','password','authorization','private_key','secret','token'} for k in value):
                raise ValueError('工作底稿不得保存密码或模型密钥')
            for item in value.values():inspect(item)
        elif isinstance(value,list):
            for item in value:inspect(item)
    inspect(payload)
    return _module(kind).workspace_validate(payload)


def _calculate(db,kind,payload,year):
    try:
        normalized=validate_payload(kind,payload)
        module=_module(kind);result=module.workspace_preview(db,normalized)
    except ValidationError as error:raise HTTPException(422,error.errors(include_input=False,include_context=False))
    except ValueError as error:raise HTTPException(422,str(error))
    if result.get('year')!=year:raise HTTPException(422,'底稿年度与计算资料年度不一致')
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant()))
    if company is None:raise HTTPException(409,'请先保存企业基本信息')
    supervisor=resolve(db,company,'accountant')
    identity=dict(name=company.name,tax_number=company.tax_number,standard=company.accounting_standard,
        industry=company.industry,currency=company.currency,
        accountant=dict(employee_id=supervisor.id,name=supervisor.name) if supervisor else None)
    version=module.VERSION
    fingerprint=hashlib.sha256(_json(dict(kind=kind,payload=normalized,result=result,version=version,company=identity)).encode()).hexdigest()
    ready=result.get(READY_KEYS[kind]) is True
    ready=ready and not any(result.get(key) for key in ('pending','errors','blockers'))
    return normalized,result,version,fingerprint,ready


def _preparer(request,db):
    user=request.state.user
    if not user.is_active:raise HTTPException(403,'账号已停用')
    if user.is_super_admin or getattr(user,'_is_tenant_admin',False):return
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant()))
    if company and any(employee and employee.id==user.employee_id for employee in
        [resolve(db,company,key) for key in ('bookkeeper','recorder')]):return
    raise HTTPException(403,'仅企业制表责任人或账套管理员可保存和提交底稿')


def _row(db,ident,lock=False):
    if lock:
        connection=db.connection()
        if connection.dialect.name=='sqlite' and not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql('BEGIN IMMEDIATE')
    statement=select(ReportingWorkspace).where(ReportingWorkspace.tenant_id==_tenant(),ReportingWorkspace.id==ident)
    row=db.scalar(statement.with_for_update() if lock else statement)
    if row is None:raise HTTPException(404,'工作底稿不存在')
    return row


def _view(db,row,include_result=True):
    result=None;ready=False;error=None;current_fingerprint=None;current_version=None
    try:
        _,result,version,fingerprint,ready=_calculate(db,row.kind,row.payload,row.year)
        current_fingerprint=fingerprint;current_version=version
        stale=row.needs_revalidation or version!=row.engine_version or fingerprint!=row.fingerprint
    except HTTPException as exc:
        stale=True;error=exc.detail
    return dict(id=row.id,title=row.title,kind=row.kind,kind_label=LABELS[row.kind],year=row.year,
        payload=row.payload,revision=row.revision,status=row.status,
        status_label='来源已变，须重新核验' if stale else {'draft':'草稿','submitted':'待主管复核','accepted':'主管已复核','rejected':'已退回'}[row.status],
        fingerprint=row.fingerprint,engine_version=row.engine_version,stale=stale,
        current_fingerprint=current_fingerprint,current_engine_version=current_version,
        ready=ready and not stale,result=result if include_result else None,error=error,
        created_by=row.created_by,events=row.events,filing_ready=False,
        synthetic=row.synthetic,
        revisions=[dict(revision=item['revision'],fingerprint=item['fingerprint'],engine_version=item['engine_version'],
                        captured_at=item['captured_at'],captured_by=item['captured_by']) for item in row.archives],
        created_at=row.created_at.isoformat(),updated_at=row.updated_at.isoformat())


class WorkspaceIn(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    title:str=Field(min_length=1,max_length=200)
    kind:Kind
    year:int=Field(ge=2019,le=2100,strict=True)
    payload:dict
    synthetic:bool=Field(default=False,strict=True)


class WorkspaceUpdate(WorkspaceIn):
    expected_revision:int=Field(ge=1,strict=True)


class DecisionIn(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    expected_revision:int=Field(ge=1,strict=True)
    fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$')
    decision:Literal['submit','accept','reject','refresh']
    basis:str=Field(min_length=5,max_length=2000)


class WorkspaceEvent(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    decision:Literal['submit','accept','reject','refresh']
    revision:int=Field(ge=1,strict=True)
    fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$')
    username:str=Field(min_length=1,max_length=50)
    employee_id:int|None=Field(default=None,gt=0,strict=True)
    name:str=Field(min_length=1,max_length=100)
    basis:str=Field(min_length=5,max_length=2000)
    at:datetime
    qualification_verified:Literal[False]=False


class WorkspaceArchive(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1,strict=True)
    fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$')
    engine_version:str=Field(min_length=1,max_length=100)
    captured_by:str=Field(min_length=1,max_length=50)
    captured_at:datetime
    payload:dict
    result:dict


class WorkspaceBackup(WorkspaceIn):
    fingerprint:str=Field(pattern=r'^[a-f0-9]{64}$')
    engine_version:str=Field(min_length=1,max_length=100)
    status:Literal['draft','submitted','accepted','rejected']
    revision:int=Field(ge=1,strict=True)
    created_by:str=Field(min_length=1,max_length=50)
    events:list[WorkspaceEvent]=Field(default_factory=list,max_length=5000)
    needs_revalidation:bool=False
    created_at:datetime
    updated_at:datetime
    archives:list[WorkspaceArchive]=Field(default_factory=list,max_length=10000)


def _archive(row,result,user):
    if len(row.archives)>=settings.max_report_workspace_revisions:raise HTTPException(409,'本底稿已达修订保存上限，请按业务年度或事项另存；管理员可配置修订上限')
    row.archives=[*row.archives,dict(revision=row.revision,fingerprint=row.fingerprint,
        engine_version=row.engine_version,captured_by=user.username,captured_at=datetime.now(timezone.utc).isoformat(),
        payload=json.loads(_json(row.payload)),result=json.loads(_json(result)))]


def _audit(db,row,user,action):
    db.add(models.OperationLog(tenant_id=_tenant(),action_type='report',action='财务工作底稿'+action,
        method='POST',path='/api/reports/workspaces',entity_id=str(row.id),operator=user.username,
        summary=f'{LABELS[row.kind]} #{row.id} 修订{row.revision}',status_code=200,
        detail=_json(dict(revision=row.revision,fingerprint=row.fingerprint,status=row.status))))


router=APIRouter(prefix='/api/reports/workspaces',tags=['report-workspaces'],dependencies=[Depends(_read)])


@router.get('')
def list_workspaces(year:int|None=Query(default=None,ge=2019,le=2100),db:Session=Depends(get_db)):
    statement=select(ReportingWorkspace).where(ReportingWorkspace.tenant_id==_tenant())
    if year is not None:statement=statement.where(ReportingWorkspace.year==year)
    rows=db.scalars(statement.order_by(ReportingWorkspace.updated_at.desc(),ReportingWorkspace.id.desc()).limit(200)).all()
    # 列表不执行所有大型报表计算；打开单份底稿再核对来源及快照。
    return [dict(id=row.id,title=row.title,kind=row.kind,kind_label=LABELS[row.kind],year=row.year,
        revision=row.revision,status=row.status,requires_open_recheck=True,updated_at=row.updated_at.isoformat()) for row in rows]


@router.get('/{ident}')
def read_workspace(ident:int,db:Session=Depends(get_db)):return _view(db,_row(db,ident))


@router.get('/{ident}/revisions/{revision}')
def read_revision(ident:int,revision:int,db:Session=Depends(get_db)):
    row=_row(db,ident)
    archive=next((item for item in row.archives if item['revision']==revision),None)
    if archive is None:raise HTTPException(404,'底稿归档修订不存在')
    return dict(archive,title=row.title,kind=row.kind,year=row.year,historical=True,filing_ready=False,
        notice='此为当时归档结果，来源编号按当时档案读取，不代表当前账务；恢复后仍须重新核验。')


@router.get('/{ident}/export')
def export_workspace(ident:int,revision:int|None=Query(default=None,ge=1),db:Session=Depends(get_db)):
    row=_row(db,ident)
    if revision is not None:
        archive=read_revision(ident,revision,db);result=archive['result'];fingerprint=archive['fingerprint'];version=archive['engine_version']
        notice=archive['notice']
    else:
        current=_view(db,row)
        if current['result'] is None:raise HTTPException(409,'当前输入不能计算，请查看历史修订或补充资料')
        result=current['result'];fingerprint=current['current_fingerprint'];version=current['current_engine_version']
        notice='按当前来源重新计算；来源已变时历史签收不适用于本次金额。' if current['stale'] else '当前保存修订；核验记录不等于正式法定报送批准。'
    module=_module(row.kind)
    exporter=getattr(module,{'statutory_notes':'notes_workbook','sector_statements':'statements_workbook','complex_consolidation':'complex_workbook','complex_statements':'statements_workbook','valuation':'valuation_workbook','regulatory':'regulatory_workbook','insurance_regulatory':'insurance_workbook','advanced_measurement':'measurement_workbook','regulatory_details':'details_workbook','bank_disclosures':'bank_workbook'}[row.kind])
    book=load_workbook(io.BytesIO(exporter(result)))
    meta=book.create_sheet('底稿修订与签收',0)
    for values in [('底稿',row.title),('类型',LABELS[row.kind]),('年度',row.year),('修订',revision or row.revision),
                   ('本次结果规则版本',version),('本次结果快照',fingerprint),('保存快照',row.fingerprint),
                   ('说明',notice),('合成演示',str(row.synthetic))]:meta.append(values)
    meta.append(['决定','人员','修订','依据','快照','记录时间'])
    for event in row.events:meta.append([event['decision'],event['name'],event['revision'],event['basis'],event['fingerprint'],event['at']])
    for cells in meta:
        for cell in cells:
            if isinstance(cell.value,str):cell.data_type='s'
    stream=io.BytesIO();book.save(stream)
    return StreamingResponse(iter([stream.getvalue()]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition':f'attachment; filename="report-workspace-{ident}-r{revision or row.revision}.xlsx"'})


@router.post('',status_code=201)
def create_workspace(payload:WorkspaceIn,request:Request,db:Session=Depends(get_db)):
    _preparer(request,db)
    normalized,result,version,fingerprint,_=_calculate(db,payload.kind,payload.payload,payload.year)
    row=ReportingWorkspace(tenant_id=_tenant(),title=payload.title,kind=payload.kind,year=payload.year,
        payload=normalized,engine_version=version,fingerprint=fingerprint,created_by=request.state.user.username,synthetic=payload.synthetic)
    db.add(row);db.flush();_archive(row,result,request.state.user);_audit(db,row,request.state.user,'保存');db.commit();db.refresh(row)
    return _view(db,row)


@router.put('/{ident}')
def update_workspace(ident:int,payload:WorkspaceUpdate,request:Request,db:Session=Depends(get_db)):
    _preparer(request,db);row=_row(db,ident,True)
    if payload.expected_revision!=row.revision:raise HTTPException(409,'底稿已在其他页面更新，请重新打开后调整')
    if (payload.kind,payload.year)!=(row.kind,row.year):raise HTTPException(422,'调整底稿不能改变类型或年度，请另存新底稿')
    if row.synthetic and not payload.synthetic:raise HTTPException(422,'演示底稿不能改成业务底稿，请用实际证据另存新底稿')
    normalized,result,version,fingerprint,_=_calculate(db,row.kind,payload.payload,row.year)
    row.title=payload.title;row.payload=normalized;row.engine_version=version;row.fingerprint=fingerprint;row.synthetic=payload.synthetic
    row.revision+=1;row.status='draft';row.needs_revalidation=False;row.updated_at=datetime.now(timezone.utc).replace(tzinfo=None)
    _archive(row,result,request.state.user);_audit(db,row,request.state.user,'修订');db.commit();return _view(db,row)


@router.post('/{ident}/decisions')
def decide_workspace(ident:int,payload:DecisionIn,request:Request,db:Session=Depends(get_db)):
    row=_row(db,ident,True);user=request.state.user
    if row.revision!=payload.expected_revision or row.fingerprint!=payload.fingerprint:
        raise HTTPException(409,'底稿修订或快照不一致，请重新打开')
    try:
        _,result,version,fingerprint,ready=_calculate(db,row.kind,row.payload,row.year)
        stale=row.needs_revalidation or fingerprint!=row.fingerprint or version!=row.engine_version
    except HTTPException:
        if payload.decision!='reject':raise
        version=row.engine_version;fingerprint=row.fingerprint;ready=False;stale=True
    if payload.decision in {'submit','refresh'}:_preparer(request,db)
    else:
        company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==_tenant()))
        supervisor=resolve(db,company,'accountant') if company else None
        if not user.is_active or not supervisor or user.employee_id!=supervisor.id:
            raise HTTPException(403,'须由企业信息关联的会计主管本人账号复核')
    if payload.decision=='refresh':
        row.revision+=1;row.fingerprint=fingerprint;row.engine_version=version;row.status='draft';row.needs_revalidation=False
        _archive(row,result,user)
    else:
        if stale and payload.decision!='reject':raise HTTPException(409,'规则或来源已变化，请制表人员先重新计算底稿')
        if payload.decision=='submit':
            if row.synthetic:raise HTTPException(409,'合成演示底稿不能提交实际财务签收')
            if not ready:raise HTTPException(409,'底稿仍有缺证、差异或未核验事项')
            if row.status=='submitted':raise HTTPException(409,'底稿已提交，等待主管处理')
            row.status='submitted'
        else:
            if row.status!='submitted':raise HTTPException(409,'当前底稿尚未提交主管复核')
            submission=next((e for e in reversed(row.events) if e['decision']=='submit' and e['revision']==row.revision),None)
            if not submission or submission['username']==user.username or (user.employee_id and submission.get('employee_id')==user.employee_id):
                raise HTTPException(409,'提交人与主管复核人必须为不同人员')
            if payload.decision=='accept' and not ready:raise HTTPException(409,'核验事项尚未全部解决')
            row.status='accepted' if payload.decision=='accept' else 'rejected'
    event=dict(decision=payload.decision,revision=row.revision,fingerprint=row.fingerprint,username=user.username,
        employee_id=user.employee_id,name=user.display_name or user.username,basis=payload.basis,
        at=datetime.now(timezone.utc).isoformat(),qualification_verified=False)
    row.events=[*row.events,event];row.updated_at=datetime.now(timezone.utc).replace(tzinfo=None)
    _audit(db,row,user,{'submit':'提交','refresh':'重新计算','accept':'主管通过','reject':'主管退回'}[payload.decision])
    db.commit();return _view(db,row)
