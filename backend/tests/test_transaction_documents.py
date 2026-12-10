"""官方原始资金文件补件与非银行交易附件；全部合成，不访问网关。"""
from sqlalchemy import select,func
from tests.test_payments import keys,ledger
from tests.test_transaction_connections import connected,cash,import_rows
from app import models,transaction_service as svc,transaction_documents as documents,transaction_provider as provider
from app.transaction_models import TransactionDocument,ExternalTransaction,TransactionRun


def official_csv(amount='2.50',serial='LEDGER_001'):
    return ('账务流水号,支付宝交易号,商户订单号,入账时间,收支方向,发生金额,账务类型\n'+serial+',TRADE_001,ORDER_001,2026-12-08 12:00:00,支出,'+amount+',手续费\n').encode()


def test_official_bill_attached_without_duplicate_ledger_or_voucher(connected,monkeypatch):
    db,t,u,e,conn=connected;row=import_rows(connected,[cash()])[0]
    result=svc.generate(db,[row.id]);assert result[0]['status']=='draft'
    doc=db.scalar(select(TransactionDocument));assert doc and doc.state=='queued'
    original=list(db.scalars(select(models.Attachment)));assert len(original)==1 and original[0].kind=='payment_record'
    counts=[db.scalar(select(func.count()).select_from(c)) for c in (models.Voucher,ExternalTransaction,TransactionRun)]
    calls=[];monkeypatch.setattr(provider,'bill',lambda *a:(calls.append(a[-1]) or official_csv()))
    documents.fetch(db,doc.id);db.refresh(doc)
    assert doc.state=='ready' and doc.content==official_csv() and len(calls)==1
    attached=list(db.scalars(select(models.Attachment)));assert len(attached)==2 and all(a.kind=='payment_record' for a in attached)
    from pathlib import Path
    assert any(Path(a.stored_path).read_bytes()==official_csv() for a in attached)
    assert counts==[db.scalar(select(func.count()).select_from(c)) for c in (models.Voucher,ExternalTransaction,TransactionRun)]
    documents.fetch(db,doc.id);assert not documents.attach(db,doc,row) and len(calls)==1
    assert svc.generate(db,[row.id])[0]['status']=='existing'


def test_bill_waits_without_duplicate_attempt_and_does_not_guess_amount(connected,monkeypatch):
    db,t,u,e,conn=connected;row=import_rows(connected,[cash()])[0];svc.generate(db,[row.id]);doc=db.scalar(select(TransactionDocument))
    calls=[]
    def unavailable(*a):calls.append(1);raise provider.NoBill('合成账单未生成')
    monkeypatch.setattr(provider,'bill',unavailable);documents.fetch(db,doc.id);db.refresh(doc)
    assert doc.state=='awaiting' and doc.next_attempt_at and doc.attempts==1
    documents.fetch(db,doc.id);assert len(calls)==1
    documents.finish_bill(db,doc,official_csv(amount='9.99'));db.commit()
    assert documents.available(db,row)==[] and len(list(db.scalars(select(models.Attachment))))==1


def test_official_negative_out_and_manual_negative_are_distinct(connected):
    import pytest
    from app import transaction_parsing as parsing
    db,t,u,e,conn=connected;row=import_rows(connected,[cash()])[0]
    doc=documents.queue_bill(db,conn,'2026-12-08');documents.finish_bill(db,doc,official_csv(amount='-2.50'));db.flush()
    assert documents.matches(doc,row)
    with pytest.raises(ValueError):parsing.normalized(cash(trans_amount='-2.50'),source='statement')


def test_document_backup_pauses_tasks_checks_hash_and_preserves_originals(connected):
    import copy,pytest
    from app import transaction_backup as backup
    from app.transaction_models import TransactionConnection
    db,t,u,e,c=connected;row=import_rows(connected,[cash()])[0];svc.generate(db,[row.id])
    ready=db.scalar(select(TransactionDocument));documents.finish_bill(db,ready,official_csv());db.commit()
    pending=documents.queue_bill(db,c,'2026-12-09');db.commit()
    saved=backup.export(db);bad=copy.deepcopy(saved);bad['documents'][0]['sha256']='0'*64
    with pytest.raises(ValueError,match='哈希'):backup.prepare(db,{'tenant_id':t.id,'tenant_transactions':bad},t.id)
    assert db.scalar(select(TransactionDocument).where(TransactionDocument.id==ready.id))
    prepared=backup.prepare(db,{'tenant_id':t.id,'tenant_transactions':saved},t.id)
    accounts={a.code:a for a in db.scalars(select(models.Account))};vouchers={row.voucher_id:db.get(models.Voucher,row.voucher_id)}
    backup.restore(db,prepared,t.id,{},accounts,vouchers);db.commit()
    restored=list(db.scalars(select(TransactionDocument)))
    assert {d.state for d in restored}=={'ready','paused'}
    assert next(d for d in restored if d.state=='ready').content==official_csv()
    assert not db.scalar(select(TransactionConnection)).enabled
    assert not db.scalar(select(ExternalTransaction)).voucher_fingerprint


def test_shared_file_deleted_only_after_last_attachment(connected):
    from pathlib import Path
    from app.routers.attachments import delete_attachment
    from app import attach_svc
    db,t,u,e,c=connected;row=import_rows(connected,[cash()])[0];svc.generate(db,[row.id])
    doc=db.scalar(select(TransactionDocument));documents.finish_bill(db,doc,official_csv());db.commit()
    path=documents.path_for(doc)
    first=db.scalar(select(models.Attachment).where(models.Attachment.stored_path==str(path)))
    other=attach_svc.make_attachment(kind='payment_record',original_name=doc.filename,stored_path=path,mime_type=doc.mime_type,size_bytes=len(doc.content),voucher_id=row.voucher_id)
    db.add(other);db.commit();u.is_super_admin=True
    delete_attachment(first.id,db,u);assert path.is_file()
    delete_attachment(other.id,db,u);assert not path.exists()
    assert documents.path_for(doc).read_bytes()==official_csv()


def test_document_http_download_permissions_hash_and_retry(connected,ledger,monkeypatch):
    from tests.test_payments import http_app
    from app import auth_svc
    from app.transaction_router import router
    from app.tenant import set_current_tenant
    db,t,u,e,c=connected;row=import_rows(connected,[cash()])[0];svc.generate(db,[row.id])
    doc=db.scalar(select(TransactionDocument));documents.finish_bill(db,doc,official_csv());db.commit()
    client=http_app(ledger,monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    url='/api/transaction-documents/'+doc.id+'/download'
    assert client.get(url).status_code==401
    assert client.get(url,headers=headers).content==official_csv()
    listing=client.get('/api/transaction-feed/'+row.id+'/documents',headers=headers)
    assert listing.status_code==200 and listing.json()['items'][0]['matches_transaction']
    assert client.get(url,headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id+1)}).status_code==401
    set_current_tenant(t.id);doc.sha256='0'*64;db.commit()
    assert client.get(url,headers=headers).status_code==409
