"""租户管理员维护连接，财务人员查看来源、批量制证及复核。"""
import hashlib
import json
import re
from datetime import date
from urllib.parse import parse_qsl
from . import schemas
from fastapi import APIRouter, Depends, Request, HTTPException, UploadFile, File, Form
from fastapi.responses import Response, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from . import models, auth_svc, payment_config, payment_crypto, payment_providers
from .database import get_db
from .auth_mw import current_user
from .tenant import get_current_tenant, set_current_tenant, tenant_get
from .payment_router import bounded_body
from . import transaction_config as cfg, transaction_service as svc, transaction_parsing as parsing
from .transaction_models import TransactionConnection,TransactionRun,TransactionStatement,ExternalTransaction

router=APIRouter(tags=['tenant-transactions'])


class ReviewRequestIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    employee_id:int|None=Field(default=None,gt=0)


class AmendIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    reason:str=Field(min_length=8,max_length=300)
    confirmed:bool=Field(default=False,strict=True)


class ReviewDecisionIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    instance_id:int=Field(gt=0)
    approved:bool=Field(strict=True)
    fingerprint:str=Field(default='',max_length=64)
    confirmed_sales_treatment:bool=Field(default=False,strict=True)
    confirmed_customer:bool=Field(default=False,strict=True)
    customer_stamp:str=Field(default='',max_length=64)
    comment:str=Field(default='',max_length=300)
    continue_after_review:bool=Field(default=False,strict=True)
    confirmed_posting:bool=Field(default=False,strict=True)


class ReviewContinueIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    fingerprint:str=Field(min_length=64,max_length=64)
    confirmed_posting:bool=Field(default=False,strict=True)

def admin(request:Request,user=Depends(current_user)):
    if get_current_tenant() is None:raise HTTPException(403,'请先选定企业')
    if not user or not (user.is_super_admin or getattr(user,'_is_tenant_admin',False)):raise HTTPException(403,'仅当前企业管理员可维护本企业交易连接')
    return user

def finance(user=Depends(current_user)):
    if get_current_tenant() is None or not user or not auth_svc.user_has(user,'voucher','view'):raise HTTPException(403,'需要当前企业凭证查看权限')
    return user

def writer(user=Depends(finance)):
    if not auth_svc.user_has(user,'voucher','create'):raise HTTPException(403,'需要当前企业凭证创建权限')
    return user


@router.get('/api/vouchers/{voucher_id}/transaction-review')
def voucher_review_context(voucher_id:int,db:Session=Depends(get_db),user=Depends(finance)):
    from .transaction_review import context
    voucher=tenant_get(db,models.Voucher,voucher_id)
    if not voucher:raise HTTPException(404,'凭证不存在')
    return context(db,voucher,user)


@router.post('/api/vouchers/{voucher_id}/transaction-review/request')
def request_voucher_review(voucher_id:int,payload:ReviewRequestIn,db:Session=Depends(get_db),user=Depends(finance)):
    from .transaction_review import request
    if not auth_svc.user_has(user,'voucher','edit'):raise HTTPException(403,'需要凭证编辑权限')
    voucher=tenant_get(db,models.Voucher,voucher_id)
    if not voucher:raise HTTPException(404,'凭证不存在')
    return request(db,voucher,user,payload.employee_id)


@router.get('/api/transaction-review/tasks')
def transaction_review_tasks(db:Session=Depends(get_db),user=Depends(finance)):
    from .transaction_review import BIZ,context,employee_for
    emp=employee_for(db,user)
    rows=[]
    for inst in db.scalars(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_type==BIZ,
            models.WorkflowInstance.status=='pending').order_by(models.WorkflowInstance.created_at.desc()).limit(200)):
        if not (getattr(user,'_is_tenant_admin',False) or auth_svc.user_has(user,'approval','edit') or
            (emp and any(t.approver_employee_id==emp.id for t in inst.tasks))):continue
        voucher=tenant_get(db,models.Voucher,inst.biz_id)
        if voucher:rows.append(context(db,voucher,user))
    return rows


@router.post('/api/vouchers/{voucher_id}/transaction-review/decision')
def decide_voucher_review(voucher_id:int,payload:ReviewDecisionIn,db:Session=Depends(get_db),user=Depends(finance)):
    from .transaction_review import decide
    if not auth_svc.user_has(user,'approval','approve'):raise HTTPException(403,'需要审批审核权限')
    voucher=tenant_get(db,models.Voucher,voucher_id)
    if not voucher:raise HTTPException(404,'凭证不存在')
    return decide(db,voucher,user,payload)


@router.post('/api/vouchers/{voucher_id}/transaction-review/continue')
def continue_voucher_review(voucher_id:int,payload:ReviewContinueIn,db:Session=Depends(get_db),user=Depends(finance)):
    from .voucher_approval import continue_entry
    if not (auth_svc.user_has(user,'voucher','edit') or auth_svc.user_has(user,'approval','approve')):raise HTTPException(403,'需要凭证编辑或指定审批权限')
    voucher=tenant_get(db,models.Voucher,voucher_id)
    if not voucher:raise HTTPException(404,'凭证不存在')
    result=continue_entry(db,voucher,user,payload.confirmed_posting,payload.fingerprint)
    db.commit();return result

@router.get('/api/vouchers/{voucher_id}/amend-state')
def amendment_state(voucher_id:int,db:Session=Depends(get_db),user=Depends(finance)):
    from .transaction_amend import state
    from .transaction_customer import state as customer_state
    voucher=tenant_get(db,models.Voucher,voucher_id)
    if not voucher:raise HTTPException(404,'凭证不存在')
    return dict(**state(db,voucher,user),customer=customer_state(db,voucher))


@router.post('/api/vouchers/{voucher_id}/withdraw-for-edit')
def amendment_withdraw(voucher_id:int,payload:AmendIn,db:Session=Depends(get_db),user=Depends(finance)):
    from .transaction_amend import withdraw
    voucher=tenant_get(db,models.Voucher,voucher_id)
    if not voucher:raise HTTPException(404,'凭证不存在')
    result=withdraw(db,voucher,user,payload.reason,payload.confirmed)
    db.commit();return result


class CounterpartyChangeIn(BaseModel):
    customer_id: int = Field(gt=0)
    reason: str = Field(min_length=8, max_length=300)


@router.post('/api/vouchers/{voucher_id}/counterparty-correction', status_code=201)
def counterparty_correction(voucher_id: int, payload: CounterpartyChangeIn,
                           db: Session = Depends(get_db), user=Depends(finance)):
    from .voucher_corrections import submit_counterparty
    voucher = tenant_get(db, models.Voucher, voucher_id)
    if not voucher:
        raise HTTPException(404, '凭证不存在')
    instance = submit_counterparty(db, voucher, user, payload.customer_id, payload.reason)
    db.commit()
    return {'instance_id': instance.id}



class VoucherRevisionIn(BaseModel):
    target: schemas.VoucherCreate
    attachment_ids: list[int] | None = None
    staged_file_ids: list[str] = Field(default_factory=list, max_length=20)
    reason: str = Field(min_length=8, max_length=300)



@router.post('/api/vouchers/{voucher_id}/revision-attachments', status_code=201)
async def upload_revision_attachment(voucher_id: int, kind: str = Form(...), file: UploadFile = File(...),
                                     db: Session = Depends(get_db), user=Depends(finance)):
    from .routers.attachments import read_upload
    from .voucher_revision import stage
    voucher = tenant_get(db, models.Voucher, voucher_id)
    if not voucher:
        raise HTTPException(404, '凭证不存在')
    content = await read_upload(file, kind)
    document = stage(db, voucher, user, kind=kind, filename=file.filename or '更正资料',
                     mime=file.content_type or 'application/octet-stream', content=content)
    db.commit()
    return {'id':document.id, 'filename':document.filename}



@router.delete('/api/vouchers/{voucher_id}/revision-attachments/{file_id}', status_code=204)
def discard_revision_attachment(voucher_id: int, file_id: str, db: Session = Depends(get_db), user=Depends(finance)):
    from .voucher_revision import discard_staged
    voucher = tenant_get(db, models.Voucher, voucher_id)
    if not voucher:
        raise HTTPException(404, '凭证不存在')
    discard_staged(db, voucher, user, file_id)
    db.commit()


@router.get('/api/vouchers/{voucher_id}/revision-attachments/{file_id}')
def revision_attachment(voucher_id: int, file_id: str, db: Session = Depends(get_db), user=Depends(finance)):
    from urllib.parse import quote
    from .voucher_revision import KIND, staged_file
    from .transaction_review import employee_for
    voucher = tenant_get(db, models.Voucher, voucher_id)
    if not voucher:
        raise HTTPException(404, '凭证不存在')
    row = staged_file(db, voucher, file_id)
    employee = employee_for(db, user)
    if row.verification.get('actor_id') != user.id:
        if not employee or not auth_svc.user_has(user, 'approval', 'approve'):
            raise HTTPException(403, '需要此凭证的更正审核权限')
        instances = db.scalars(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_id == voucher_id,
            models.WorkflowInstance.biz_type == KIND, models.WorkflowInstance.status == 'pending'))
        if not any(any(task.approver_employee_id == employee.id for task in inst.tasks)
                   and any(item['id'] == file_id for item in inst.counterparty_change.get('staged_files', []))
                   for inst in instances):
            raise HTTPException(403, '当前未指派核对此资料')
    return Response(row.content, media_type='application/octet-stream', headers={
        'Content-Disposition':"attachment; filename*=UTF-8''"+quote(row.filename),
        'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
    })

@router.post('/api/vouchers/{voucher_id}/revision', status_code=201)
def voucher_revision(voucher_id: int, payload: VoucherRevisionIn,
                     db: Session = Depends(get_db), user=Depends(finance)):
    from .voucher_revision import submit
    voucher = tenant_get(db, models.Voucher, voucher_id)
    if not voucher:
        raise HTTPException(404, '凭证不存在')
    if len(payload.reason.strip()) < 8:
        raise HTTPException(422, '请填写至少8字的更正原因')
    instance = submit(db, voucher, user, payload.target, payload.reason, payload.attachment_ids, payload.staged_file_ids)
    db.commit()
    return {'instance_id':instance.id, 'accounting':instance.counterparty_change['accounting']}


@router.post('/api/vouchers/{voucher_id}/correction-draft', status_code=201)
def correction_draft(voucher_id:int,payload:AmendIn,db:Session=Depends(get_db),user=Depends(writer)):
    from .voucher_corrections import create
    voucher=tenant_get(db,models.Voucher,voucher_id)
    if not voucher:raise HTTPException(404,'凭证不存在')
    result=create(db,voucher,user,payload.reason,payload.confirmed)
    db.commit();return dict(voucher_id=result.id)


@router.get('/api/company/transaction-connections')
def connections(db:Session=Depends(get_db),_=Depends(admin)):
    return [dict(provider=p,label=label,implemented=p=='alipay',settings=cfg.public(db,cfg.get(db,p)),defaults=cfg.defaults(db,p)[0]) for p,label in cfg.PROVIDERS.items()]

@router.put('/api/company/transaction-connections/{source}')
async def save_connection(source:str,request:Request,db:Session=Depends(get_db),_=Depends(admin)):
    try:
        payload=payment_crypto.json_unique(await bounded_body(request,131072))
        if not isinstance(payload,dict) or set(payload)-{'settings','expected_revision','enabled','auto_sync','auto_draft','rules'}:raise ValueError()
        for name in ('enabled','auto_sync','auto_draft'):
            if name in payload and type(payload[name]) is not bool:raise ValueError()
        return cfg.save(db,source,payload)
    except (ValueError,TypeError):raise HTTPException(422,'配置格式无效；密钥请使用材料上传，不在JSON错误中回显') from None

@router.post('/api/company/transaction-connections/{source}/materials/{kind}')
async def upload_material(source:str,kind:str,file:UploadFile=File(...),expected_revision:int=Form(...),db:Session=Depends(get_db),_=Depends(admin)):
    if kind not in payment_config.MATERIALS:raise HTTPException(404,'未知材料类型')
    raw=await file.read(64001)
    if len(raw)>64000:raise HTTPException(413,'单份材料限64KB')
    try:text=raw.decode('utf-8-sig').strip()
    except UnicodeError:raise HTTPException(422,'材料须为UTF-8 PEM或密钥文本') from None
    if not text:raise HTTPException(422,'材料为空')
    return cfg.save(db,source,dict(expected_revision=expected_revision,enabled=False),{kind:text})

class RetireLegacyIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:int=Field(ge=1)


@router.post('/api/company/transaction-connections/alipay/retire-legacy')
def retire_legacy(payload:RetireLegacyIn,db:Session=Depends(get_db),_=Depends(admin)):
    return cfg.retire_legacy(db,payload.expected_revision)


class DayIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    day:date

@router.post('/api/company/transaction-connections/{number}/test')
def test_connection(number:str,payload:DayIn,db:Session=Depends(get_db),_=Depends(admin)):
    if payload.day>svc.today():raise HTTPException(422,'不能查询未来日期')
    return svc.test(db,cfg.checked(db,number),payload.day.isoformat())

@router.post('/api/company/transaction-connections/{number}/sync',status_code=202)
def synchronize(number:str,payload:DayIn,db:Session=Depends(get_db),_=Depends(admin)):
    conn=cfg.checked(db,number);svc.active(db,conn)
    if payload.day>svc.today():raise HTTPException(422,'不能同步未来日期')
    svc.lock(db)
    db.scalar(select(TransactionConnection).where(TransactionConnection.id==number).with_for_update())
    run=db.scalar(select(TransactionRun).where(TransactionRun.connection_id==number,TransactionRun.period==payload.day.isoformat(),TransactionRun.source=='request',TransactionRun.status.in_(['queued','awaiting_bill'])).order_by(TransactionRun.created_at.desc()))
    if run and run.status=='awaiting_bill' and payload.day<svc.today():
        run.status='queued';run.message='已按本人请求续办原日账单，按流水号去重';db.commit()
    if not run:
        run=TransactionRun(tenant_id=conn.tenant_id,connection_id=number,source='request',period=payload.day.isoformat(),status='queued',message='同步请求已保存，后台处理；可切页后回来查看进度');db.add(run);db.commit()
    return run_out(run)

def run_out(run):return {k:getattr(run,k) for k in ('id','connection_id','source','period','status','imported','duplicate','exceptions','message','created_at','finished_at')}

@router.get('/api/company/transaction-scenarios')
def scenarios(_=Depends(admin)):
    from .transaction_scenarios import CATALOG
    return CATALOG

@router.get('/api/company/transaction-rule-library')
def rule_library(db:Session=Depends(get_db),_=Depends(admin)):
    from .transaction_rules import catalog
    return catalog(db)

@router.get('/api/transaction-feed')
def feed(page:int=1,page_size:int=20,connection_id:str|None=None,state:str|None=None,db:Session=Depends(get_db),_=Depends(finance)):
    if not 1<=page or not 1<=page_size<=100:raise HTTPException(422,'分页参数无效')
    query=select(ExternalTransaction).where(ExternalTransaction.tenant_id==get_current_tenant())
    if connection_id:query=query.where(ExternalTransaction.connection_id==connection_id)
    if state:query=query.where(ExternalTransaction.state==state)
    total=db.scalar(select(func.count()).select_from(query.subquery()))
    rows=list(db.scalars(query.order_by(ExternalTransaction.occurred_at.desc(),ExternalTransaction.id).offset((page-1)*page_size).limit(page_size)))
    items=[]
    for row in rows:
        item=svc.row_out(row)
        p=svc.proposal(db,row)
        from .transaction_lifecycle import summary as lifecycle_summary
        item['lifecycle']=lifecycle_summary(db,row)
        item.update({key:p.get(key) for key in ('warnings','provisional','rule_source','rule_name','rule_version','rule_href','platform_context','matching')})
        if not row.voucher_id:
            item['issues']=p['issues'];item['ready']=p['ready'];item['scenario']=p.get('scenario')
        items.append(item)
    runs_query=select(TransactionRun).where(TransactionRun.tenant_id==get_current_tenant())
    counts_query=select(ExternalTransaction.state,func.count()).where(ExternalTransaction.tenant_id==get_current_tenant())
    if connection_id:
        runs_query=runs_query.where(TransactionRun.connection_id==connection_id)
        counts_query=counts_query.where(ExternalTransaction.connection_id==connection_id)
    counts=dict(db.execute(counts_query.group_by(ExternalTransaction.state)).all())
    from .transaction_platform import activity, available
    return dict(total=total,items=items,state_counts=counts,platform_activity=activity(db,connection_id),platform_evidence_available=available(db),runs=[run_out(r) for r in db.scalars(runs_query.order_by(TransactionRun.created_at.desc(),TransactionRun.id.desc()).limit(30))])

@router.get('/api/transaction-feed/{number}/preview')
def preview(number:str,db:Session=Depends(get_db),_=Depends(finance)):
    row=tenant_get(db,ExternalTransaction,number)
    if not row:raise HTTPException(404,'资金记录不存在')
    from .transaction_links import public as order_chain
    from .transaction_lifecycle import history,summary
    return {**svc.row_out(row),'history':history(db,row),'lifecycle':summary(db,row),'order_chain':order_chain(db,row),'proposal':svc.proposal(db,row),'source':dict(statement_id=row.statement_id,sha256=tenant_get(db,TransactionStatement,row.statement_id).sha256),
        'review_hint':'仅按规则生成草稿；核对原账单、业务凭据、税额及归期后在本页确认复核，之后按现有凭证流程过账。'}

class GenerateIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    ids:list[str]=Field(min_length=1,max_length=100)


@router.post('/api/transaction-feed/platform-evidence')
def supplement_platform_evidence(payload:GenerateIn,db:Session=Depends(get_db),user=Depends(writer)):
    if not auth_svc.user_has(user,'voucher','edit'):raise HTTPException(403,'需要凭证编辑权限')
    if len(set(payload.ids))!=len(payload.ids):raise HTTPException(422,'请选择不重复的流水')
    from .transaction_platform import supplement, available
    if not available(db):raise HTTPException(403,'仅租户名称与运营单位一致、支付宝企业身份已核验且商家授权有效的本企业可使用平台订单补充')
    rows=[tenant_get(db,ExternalTransaction,i) for i in payload.ids]
    if any(r is None for r in rows):raise HTTPException(404,'流水不存在或不属于当前企业')
    svc.lock(db)
    db.scalar(select(models.Tenant).where(models.Tenant.id==get_current_tenant()).with_for_update())
    stats={'summaries':0,'attachments':0}
    affected=sum(supplement(db,r,actor=user,stats=stats) for r in rows)
    db.commit()
    return {'added':stats['attachments'],'updated_summaries':stats['summaries'],'affected':affected,'message':'已核订单补件及旧系统摘要按本次格式补全；人工摘要、科目、金额、已复核/审批/过账记录不改写'}

@router.post('/api/transaction-feed/generate')
def generate(payload:GenerateIn,db:Session=Depends(get_db),user=Depends(writer)):
    return svc.generate(db,payload.ids,actor=user)


class RegenerateIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    deletion_event_id:str=Field(min_length=1,max_length=80)
    reason:str=Field(min_length=8,max_length=300)
    confirmed:bool=Field(strict=True)


@router.post('/api/transaction-feed/{number}/regenerate')
def regenerate(number:str,payload:RegenerateIn,db:Session=Depends(get_db),user=Depends(writer)):
    if not payload.confirmed or len(payload.reason.strip())<8:raise HTTPException(422,'请核对删除历史并填写至少8字重新生成依据')
    if not auth_svc.user_has(user,'voucher','edit'):raise HTTPException(403,'需要凭证编辑权限')
    row=tenant_get(db,ExternalTransaction,number)
    if not row:raise HTTPException(404,'资金记录不存在')
    from .transaction_lifecycle import regenerate as rebuild
    return rebuild(db,row,payload.deletion_event_id,payload.reason.strip(),user)

class TransactionReviewIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    confirmed_sales_treatment:bool=Field(default=False,strict=True)
    confirmed_customer:bool=Field(default=False,strict=True)
    customer_stamp:str=Field(default='',max_length=64)

@router.post('/api/transaction-feed/{number}/review')
def review(number:str,payload:TransactionReviewIn|None=None,db:Session=Depends(get_db),user=Depends(writer)):
    row=tenant_get(db,ExternalTransaction,number)
    if not row:raise HTTPException(404,'资金记录不存在')
    raise HTTPException(409,'交易来源复核已改为指定人员核对，请打开 /approvals?review_voucher_id='+str(row.voucher_id or '')+'，申请并由指定人员审核；旧接口不再直接复核')

@router.get('/api/transaction-feed/statements/{number}/download')
def download(number:str,db:Session=Depends(get_db),_=Depends(admin)):
    row=tenant_get(db,TransactionStatement,number)
    if not row:raise HTTPException(404,'原始账单不存在')
    if svc.digest(row.content)!=row.sha256:raise HTTPException(409,'原始账单哈希不一致')
    ext={'application/zip':'zip','text/csv':'csv','text/plain':'txt'}.get(row.mime_type,'json')
    return Response(row.content,media_type=row.mime_type,headers={'Content-Disposition':'attachment; filename="statement-'+row.id+'.'+ext+'"'})

@router.post('/api/company/transaction-connections/{number}/statements')
async def import_statement(number:str,file:UploadFile=File(...),db:Session=Depends(get_db),_=Depends(admin)):
    conn=cfg.checked(db,number)
    if conn.provider!='alipay':raise HTTPException(409,'当前仅支持支付宝资金账单；银行/微信不得伪装成支付宝文件')
    raw=await file.read(parsing.MAX_FILE+1)
    try:
        rows=parsing.statement_rows(raw,conn.settings_json['merchant_id'])
        run=TransactionRun(tenant_id=conn.tenant_id,connection_id=conn.id,source='file',period=svc.today().isoformat(),status='completed');db.add(run);db.flush()
        statement=svc.ingest(db,conn,run,raw,rows,'alipay-import.zip' if raw[:2]==b'PK' else 'alipay-import.csv','application/zip' if raw[:2]==b'PK' else 'text/csv',False)
        run.finished_at=svc.now();run.message='人工上传原账单已留存；需核对来源后确认，不能冒充接口验签';db.commit()
        return dict(run=run_out(run),statement_id=statement.id,sha256=statement.sha256)
    except (ValueError,KeyError):db.rollback();raise HTTPException(422,'账单结构、账户归属或金额校验未通过，未导入部分记录') from None

class ConfirmIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    note:str=Field(min_length=8,max_length=300)

@router.post('/api/company/transaction-statements/{number}/confirm')
def confirm_source(number:str,payload:ConfirmIn,db:Session=Depends(get_db),user=Depends(admin)):
    statement=tenant_get(db,TransactionStatement,number)
    if not statement:raise HTTPException(404,'账单不存在')
    if len(payload.note.strip())<8 or statement.sha256!=payload.sha256 or svc.digest(statement.content)!=payload.sha256:raise HTTPException(409,'请核原件哈希并填写真实核验依据')
    statement.verification={**statement.verification,'manually_confirmed_by':user.id,'manual_note':payload.note.strip(),'manual_confirmed_at':svc.now().isoformat()}
    for row in db.scalars(select(ExternalTransaction).where(ExternalTransaction.statement_id==number)):
        row.issues=[i for i in row.issues if i!='人工文件尚未取得接口验签来源证明，需人工核原件后处理']
    db.commit();return {'confirmed':True,'signature_verified':False}

@router.post('/api/transaction-feed/alipay/notify/{number}')
async def notify(number:str,request:Request,db:Session=Depends(get_db)):
    # 仅此精确回调路径公开；连接ID是定位符，绝不代替RSA2验签。
    set_current_tenant(None)
    conn=db.get(TransactionConnection,number)
    if not conn or not conn.enabled or conn.provider!='alipay':return PlainTextResponse('failure',status_code=400)
    if conn.settings_json.get('access_mode')=='alipay_merchant':return PlainTextResponse('failure',status_code=400)
    set_current_tenant(conn.tenant_id)
    try:
        identity,material=svc.active(db,conn)
        raw=await bounded_body(request,65536)
        pairs=parse_qsl(raw.decode('utf-8'),keep_blank_values=True,max_num_fields=100);data=dict(pairs)
        if len(data)!=len(pairs):raise ValueError()
        payment_providers.alipay_notify(identity,material,data)
        if data.get('app_id')!=identity.app_id or data.get('seller_id')!=identity.merchant_id or data.get('trade_status') not in ('TRADE_SUCCESS','TRADE_FINISHED'):raise ValueError()
        if not data.get('trade_no') or len(data['trade_no'])>100 or parsing.fen(data.get('total_amount'))<=0:raise ValueError()
        day=date.fromisoformat(str(data.get('gmt_payment',''))[:10]).isoformat()
        if date.fromisoformat(day)>svc.today():raise ValueError()
        svc.lock(db)
        db.scalar(select(TransactionConnection).where(TransactionConnection.id==number).with_for_update())
        event_key=svc.digest([data.get('trade_no'),data.get('trade_status')])
        existing=db.scalar(select(TransactionRun.id).where(TransactionRun.connection_id==number,TransactionRun.event_key==event_key))
        if not existing:
            run=TransactionRun(tenant_id=conn.tenant_id,connection_id=number,source='notify',period=day,event_key=event_key,status='queued',message='签名通知已接收，将查询权威资金明细；通知金额不另记第二笔资金');db.add(run);db.flush()
            db.add(TransactionStatement(tenant_id=conn.tenant_id,connection_id=number,run_id=run.id,sha256=svc.digest(raw),content=raw,filename='alipay-notify.txt',mime_type='text/plain',verification={'signature_verified':True}))
        db.commit();return PlainTextResponse('success')
    except (ValueError,TypeError,HTTPException):db.rollback();return PlainTextResponse('failure',status_code=400)
    finally:set_current_tenant(None)


@router.get('/api/transaction-feed/{number}/documents')
def documents_for_transaction(number:str,db:Session=Depends(get_db),_=Depends(finance)):
    from . import transaction_documents as documents
    from .transaction_models import TransactionDocument
    row=tenant_get(db,ExternalTransaction,number)
    if not row:raise HTTPException(404,'资金记录不存在')
    from .transaction_refunds import original_number
    from .transaction_scenarios import scenario
    ref=original_number(row,db)
    candidates=list(db.scalars(select(TransactionDocument).where(TransactionDocument.connection_id==row.connection_id,((TransactionDocument.kind=='official_bill')&(TransactionDocument.period==row.occurred_at[:10]))|((TransactionDocument.kind=='invoice')&(TransactionDocument.business_ref==ref)))))
    return dict(can_red=bool(row.direction=='out' and row.voucher_id and scenario(row)['key']=='refund' and auth_svc.user_has(_,'voucher','create')),can_retry=auth_svc.user_has(_,'voucher','create'),items=[{**documents.public(d),'matches_transaction':documents.matches(d,row) if d.kind=='official_bill' else documents.invoice_matches(d,row,db),'integrity_ok':d.state=='ready' and svc.digest(d.content)==d.sha256} for d in candidates if d.kind=='official_bill' or d.kind in {'invoice','ereceipt'} and ref and d.business_ref==ref],explanation='官方文件按完整流水号、金额、方向与时间核对；当日资金账单通常次日生成，已有原接口依据不会冒充单笔官方PDF。')


@router.post('/api/transaction-feed/{number}/documents',status_code=202)
def queue_transaction_documents(number:str,db:Session=Depends(get_db),_=Depends(writer)):
    from . import transaction_documents as documents
    row=tenant_get(db,ExternalTransaction,number)
    if not row:raise HTTPException(404,'资金记录不存在')
    conn=cfg.checked(db,row.connection_id);svc.active(db,conn)
    statement=tenant_get(db,TransactionStatement,row.statement_id)
    doc=documents.queue_bill(db,conn,row.occurred_at[:10],statement.run_id,retry=True)
    from .transaction_models import TransactionDocument
    from .transaction_refunds import original_number
    ref=original_number(row,db)
    for pending in db.scalars(select(TransactionDocument).where(TransactionDocument.connection_id==conn.id,TransactionDocument.kind=='invoice',TransactionDocument.business_ref==ref,TransactionDocument.state.in_(['blocked','paused','awaiting']))):
        if documents.invoice_matches(pending,row,db) and not (pending.lease_until and pending.lease_until>svc.now()):pending.state='queued';pending.next_attempt_at=svc.now();pending.message='已按本企业独立授权安排原开票申请续办'
    db.commit()
    return documents.public(doc)


@router.get('/api/transaction-documents/{ident}/download')
def transaction_document_download(ident:str,db:Session=Depends(get_db),_=Depends(finance)):
    from .transaction_models import TransactionDocument
    doc=tenant_get(db,TransactionDocument,ident)
    if not doc:raise HTTPException(404,'交易凭据不存在')
    if doc.state!='ready' or svc.digest(doc.content)!=doc.sha256:raise HTTPException(409,'官方凭据尚未取得或哈希变化，请查看补件进度')
    ext={'application/zip':'zip','application/pdf':'pdf','text/csv':'csv'}.get(doc.mime_type,'bin')
    return Response(doc.content,media_type=doc.mime_type,headers={'Content-Disposition':'attachment; filename="transaction-document-'+doc.id+'.'+ext+'"'})


class RedInvoiceRequest(BaseModel):
    outer_apply_id: str = Field(pattern=r'^[A-Za-z0-9_-]{1,100}$')


@router.post('/api/transaction-feed/{number}/red-invoice', status_code=202)
def request_red(number: str, payload: RedInvoiceRequest, db: Session = Depends(get_db), user=Depends(writer)):
    from .transaction_invoices import queue_red
    from .transaction_documents import public
    row = tenant_get(db, ExternalTransaction, number)
    if not row:
        raise HTTPException(404, '资金记录不存在')
    return public(queue_red(db, row, payload.outer_apply_id, user.username))


@router.get('/api/transaction-feed/{number}/subscription')
def subscription_plan(number:str,db:Session=Depends(get_db),_=Depends(finance)):
    row=tenant_get(db,ExternalTransaction,number)
    if not row:raise HTTPException(404,'资金记录不存在')
    from .transaction_subscription import plan
    return plan(db,row)


@router.post('/api/transaction-feed/{number}/subscription')
def subscription_generate(number:str,db:Session=Depends(get_db),user=Depends(writer)):
    if not auth_svc.user_has(user,'voucher','edit'):raise HTTPException(403,'需要凭证编辑权限')
    row=tenant_get(db,ExternalTransaction,number)
    if not row:raise HTTPException(404,'资金记录不存在')
    svc.lock(db);db.scalar(select(models.Tenant).where(models.Tenant.id==get_current_tenant()).with_for_update())
    from .transaction_subscription import generate
    result=generate(db,row);db.commit();return result


@router.post('/api/transaction-feed/subscription-vouchers/{voucher_id}/review')
def subscription_review(voucher_id:int,db:Session=Depends(get_db),user=Depends(writer)):
    if not auth_svc.user_has(user,'voucher','edit'):raise HTTPException(403,'需要凭证编辑权限')
    voucher=tenant_get(db,models.Voucher,voucher_id)
    if not voucher:raise HTTPException(404,'凭证不存在')
    svc.lock(db);db.scalar(select(models.Tenant).where(models.Tenant.id==get_current_tenant()).with_for_update())
    from .transaction_subscription import review
    return review(db,voucher,user.id)


class SubscriptionTaxIn(BaseModel):
    model_config=ConfigDict(extra='forbid')
    basis:str=Field(min_length=10,max_length=1000)
    confirmed:bool


@router.post('/api/transaction-feed/{number}/subscription/tax')
def subscription_tax_confirm(number:str,payload:SubscriptionTaxIn,db:Session=Depends(get_db),user=Depends(writer)):
    if not payload.confirmed:raise HTTPException(422,'请先核原预收净额/税额及未开票适用税务依据，不把未开票当免税')
    if not auth_svc.user_has(user,'voucher','edit'):raise HTTPException(403,'需要凭证编辑权限')
    row=tenant_get(db,ExternalTransaction,number)
    if not row:raise HTTPException(404,'资金记录不存在')
    svc.lock(db);db.scalar(select(models.Tenant).where(models.Tenant.id==get_current_tenant()).with_for_update())
    from .transaction_subscription import confirm_unbilled
    return confirm_unbilled(db,row,user.id,payload.basis.strip())
