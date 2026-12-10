"""原件对应原往来的可复核结算方案。"""
import hashlib
import json
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from . import models
from .auth_mw import current_user
from .database import get_db
from .intake_installment import build
from .intake_vouchers import _load_documents
from .intake_reconcile import verify_sources

router=APIRouter()


class SettlementRequest(BaseModel):
    origin_no: str=Field(min_length=1,max_length=40)
    line_no: int|None=Field(default=None,ge=1,le=10000)
    kind: Literal['分次付款','分次收款','预付退款','预收退款','预付结转','差额结算']
    document_ids: list[int]=Field(min_length=1,max_length=100)


class SettlementConfirmation(SettlementRequest):
    token: str=Field(min_length=64,max_length=64)


def prepare(db,user,document_id,payload):
    from .intake_router import _guard, _tenant_id, _save_reconciled_draft
    _guard(user,'view');_guard(user,'create');_tenant_id()
    if document_id not in payload.document_ids:raise HTTPException(422,'当前原件须在本次结算资料中')
    docs=_load_documents(db,payload.document_ids)
    verify_sources(docs)
    proposal,balances=build(db,docs,payload.origin_no,payload.kind,payload.line_no)
    displayed=[]
    for line in proposal['entries']:
        account=db.get(models.Account,line['account_id'])
        displayed.append({**line,'account_name':f'{account.code} {account.name}'})
    token=hashlib.sha256(json.dumps([payload.model_dump(),proposal,balances,
         [(d.id,d.sha256,d.extracted_fields) for d in docs]],sort_keys=True,default=str).encode()).hexdigest()
    return dict(token=token,proposal={**proposal,'entries':displayed},balances=balances)


@router.post('/documents/{document_id}/settlement-plan')
def settlement_plan(document_id:int,payload:SettlementRequest,db:Session=Depends(get_db),user=Depends(current_user)):
    try:return prepare(db,user,document_id,payload)
    except HTTPException as exc:
        if exc.status_code!=409:raise
        return dict(token='',proposal=dict(ready_to_save=False,missing=[exc.detail],entries=[],note=''),balances=[])


@router.post('/documents/{document_id}/settlement-confirm')
def settlement_confirm(document_id:int,payload:SettlementConfirmation,db:Session=Depends(get_db),user=Depends(current_user)):
    from .intake_router import _guard, _tenant_id, _save_reconciled_draft
    _guard(user,'view');_guard(user,'create');_tenant_id()
    # SQLite 的 FOR UPDATE 不加锁。先取得写事务，避免预览重算沿用并发提交前的原件缓存。
    connection = db.connection()
    if connection.dialect.name == 'sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    docs=_load_documents(db,payload.document_ids)
    if document_id not in payload.document_ids:raise HTTPException(422,'当前原件须包含在本次资料中')
    linked={d.voucher_id for d in docs}
    if len(linked)==1 and None not in linked:
        voucher=db.get(models.Voucher,next(iter(linked)))
        from .settlement_operations import MARKER
        if (voucher.status=='draft' and voucher.note.startswith(payload.kind+' ·')
                and all(d.extracted_fields.get(MARKER) for d in docs)
                and all(r['origin_no']==payload.origin_no and (payload.line_no is None or r['line_no']==payload.line_no)
                        for r in docs[0].extracted_fields[MARKER])):
            return dict(voucher_id=voucher.id,status='draft',existing=True)
    request=SettlementRequest(**payload.model_dump(exclude={'token'}))
    result=prepare(db,user,document_id,request)
    if result['token']!=payload.token:raise HTTPException(409,'原件、原往来或余额已变化，请重新预览')
    proposal=result['proposal']
    for line in proposal['entries']:line.pop('account_name',None)
    return _save_reconciled_draft(db,payload.document_ids,proposal)
