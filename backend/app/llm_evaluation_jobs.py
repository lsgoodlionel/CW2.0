"""公开评估后台执行，持久化状态保留在租户操作日志，不持久化解密密钥。"""
import json
from datetime import datetime, timezone
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from . import models
from .database import get_db
from .financial_rules import _tenant
from .llm_settings import require_admin, _get
from .tenant import set_current_tenant, get_current_tenant

ACTION='模型公开评估后台任务'
router=APIRouter(prefix='/api/llm-settings/evaluations',dependencies=[Depends(require_admin)])


def _state(row):
    try:state=json.loads(row.detail)
    except (ValueError,TypeError):raise HTTPException(409,'评估任务记录格式无效')
    if state.get('status')=='pending':
        started=datetime.fromisoformat(state['requested_at'])
        if (datetime.now(timezone.utc)-started).total_seconds()>360:
            return dict(job_id=row.id,status='failed',message='任务已超时或服务已重启，可重新发起；财务账未改变')
    return dict(job_id=row.id,**state)


def run_job(engine,tenant,job_id):
    previous=get_current_tenant();set_current_tenant(tenant)
    try:
        with Session(engine) as db:
            row=db.scalar(select(models.OperationLog).where(models.OperationLog.tenant_id==tenant,
                models.OperationLog.id==job_id,models.OperationLog.action==ACTION))
            if row is None:return
            try:
                from .llm_settings import evaluate_saved_model
                result=evaluate_saved_model(db)
                state=dict(status='complete',result=result)
                summary=f'模型公开评估完成{result["total"]}例，正确{result["correct"]}'
            except Exception:
                db.rollback()
                state=dict(status='failed',message='模型评估未完成，请核对模型配置和服务状态；未写入财务账')
                summary='模型公开评估未完成'
            row=db.scalar(select(models.OperationLog).where(models.OperationLog.tenant_id==tenant,
                models.OperationLog.id==job_id,models.OperationLog.action==ACTION))
            if row is not None:
                row.detail=json.dumps(state,ensure_ascii=False);row.summary=summary;db.commit()
    finally:set_current_tenant(previous)


@router.post('',status_code=202)
def start_job(background:BackgroundTasks,db:Session=Depends(get_db)):
    tenant=_tenant();config=_get(db)
    if not config or not config.enabled or not config.encrypted_api_key or not config.model:
        raise HTTPException(409,'请先启用并保存模型与密钥')
    # 同一账套的创建串行化，重复点击复用在途任务，不重复请求模型。
    connection=db.connection()
    if connection.dialect.name=='sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    db.scalar(select(models.CompanyInfo.id).where(models.CompanyInfo.tenant_id==tenant).with_for_update())
    recent=db.scalars(select(models.OperationLog).where(models.OperationLog.tenant_id==tenant,
        models.OperationLog.action==ACTION).order_by(models.OperationLog.id.desc()).limit(8)).all()
    for row in recent:
        state=_state(row)
        if state['status']=='pending':return state
    state=dict(status='pending',requested_at=datetime.now(timezone.utc).isoformat())
    row=models.OperationLog(tenant_id=tenant,action_type='account',action=ACTION,method='POST',
        path='/api/llm-settings/evaluations',summary='模型公开案例评估已排队',detail=json.dumps(state),status_code=202)
    db.add(row);db.commit();db.refresh(row)
    background.add_task(run_job,db.get_bind(),tenant,row.id)
    return dict(job_id=row.id,**state)


@router.get('/latest')
def latest_result(db:Session=Depends(get_db)):
    tenant=_tenant()
    row=db.scalar(select(models.OperationLog).where(models.OperationLog.tenant_id==tenant,
        models.OperationLog.action==ACTION).order_by(models.OperationLog.id.desc()).limit(1))
    if row:return _state(row)
    old=db.scalar(select(models.OperationLog).where(models.OperationLog.tenant_id==tenant,
        models.OperationLog.action=='公开案例模型评估').order_by(models.OperationLog.id.desc()).limit(1))
    return dict(status='complete',result=json.loads(old.detail)) if old else dict(status='none')


@router.get('/{job_id}')
def job_result(job_id:int,db:Session=Depends(get_db)):
    row=db.scalar(select(models.OperationLog).where(models.OperationLog.tenant_id==_tenant(),
        models.OperationLog.id==job_id,models.OperationLog.action==ACTION))
    if row is None:raise HTTPException(404,'评估任务不存在')
    return _state(row)
