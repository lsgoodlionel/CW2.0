"""支付宝官方账单可靠补件；独立凭据任务不重复导入资金流水、不自动过账。"""
from datetime import datetime,timedelta
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from fastapi import HTTPException
from . import models,transaction_provider as provider,transaction_parsing as parsing
from .transaction_models import TransactionDocument,TransactionConnection,ExternalTransaction
from .tenant import tenant_get,get_current_tenant


def queue_bill(db,conn,period,run_id=None,retry=False):
    from . import transaction_service as svc
    row=db.scalar(select(TransactionDocument).where(TransactionDocument.connection_id==conn.id,TransactionDocument.kind=='official_bill',TransactionDocument.request_key==period))
    if row:
        if retry and row.state in {'blocked','paused','awaiting'} and not(row.lease_until and row.lease_until>svc.now()):
            row.state='queued';row.next_attempt_at=svc.now();row.message='已安排核对原期间官方账单，不重复导入流水'
        return row
    due=svc.now() if period<svc.today().isoformat() else datetime.combine(svc.today()+timedelta(days=1),datetime.min.time())+timedelta(hours=1,minutes=30)
    # UTC次日01:30 = 北京时间09:30；当日文件未生成时保留任务，不宣称同步失败。
    row=TransactionDocument(tenant_id=conn.tenant_id,connection_id=conn.id,run_id=run_id,kind='official_bill',period=period,request_key=period,next_attempt_at=due)
    try:
        with db.begin_nested():db.add(row);db.flush()
    except IntegrityError:
        row=db.scalar(select(TransactionDocument).where(TransactionDocument.connection_id==conn.id,TransactionDocument.kind=='official_bill',TransactionDocument.request_key==period))
    return row


def matches(doc,row):
    claim=doc.verification.get('rows',{}).get(row.external_key)
    return bool(claim and len(claim)==5 and claim[0]==row.amount_fen and claim[1]==row.direction and claim[4]==row.occurred_at and (not claim[2] or not row.transaction_no or claim[2]==row.transaction_no) and (not claim[3] or not row.order_no or claim[3]==row.order_no))


def rows_for_document(db,doc):
    from .transaction_service import digest
    if doc.state!='ready' or digest(doc.content)!=doc.sha256:return []
    return [r for r in db.scalars(select(ExternalTransaction).where(ExternalTransaction.connection_id==doc.connection_id,ExternalTransaction.tenant_id==doc.tenant_id,ExternalTransaction.occurred_at.startswith(doc.period))) if matches(doc,r)]


def path_for(doc):
    from .config import settings
    root=Path(settings.upload_dir)/'transaction-documents'/str(doc.tenant_id)
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    ext={'application/zip':'.zip','application/pdf':'.pdf','text/csv':'.csv'}.get(doc.mime_type,'.bin')
    path=root/(doc.id+ext)
    from .transaction_service import digest
    if not path.is_file() or digest(path.read_bytes())!=doc.sha256:
        path.write_bytes(doc.content);path.chmod(0o600)
    return path


def attach(db,doc,row):
    from . import transaction_service as svc,attach_svc
    if not row.voucher_id:return False
    if not doc.content or svc.digest(doc.content)!=doc.sha256:raise HTTPException(409,'官方凭据内容哈希不一致，未附入凭证')
    voucher=tenant_get(db,models.Voucher,row.voucher_id)
    if not voucher:return False
    for old_file in db.scalars(select(models.Attachment).where(models.Attachment.tenant_id==doc.tenant_id,models.Attachment.voucher_id==voucher.id,models.Attachment.original_name==doc.filename)):
        file=Path(old_file.stored_path)
        if file.is_file() and svc.digest(file.read_bytes())==doc.sha256:return False
    path=path_for(doc)
    old=db.scalar(select(models.Attachment.id).where(models.Attachment.tenant_id==doc.tenant_id,models.Attachment.voucher_id==voucher.id,models.Attachment.stored_path==str(path)))
    if old:return False
    db.add(attach_svc.make_attachment(kind='invoice' if doc.kind=='invoice' else 'payment_record',original_name=doc.filename,stored_path=path,mime_type=doc.mime_type,size_bytes=len(doc.content),voucher_id=voucher.id))
    if voucher.status!='posted':row.voucher_fingerprint='';row.reviewed_at=None
    db.flush();return True


def available(db,row):
    out=[]
    for doc in db.scalars(select(TransactionDocument).where(TransactionDocument.connection_id==row.connection_id,TransactionDocument.tenant_id==row.tenant_id,TransactionDocument.state=='ready')):
        if doc.kind=='official_bill' and matches(doc,row):out.append(doc)
        elif doc.kind=='invoice' and invoice_matches(doc,row,db):out.append(doc)
    return out


def finish_bill(db,doc,raw):
    from . import transaction_service as svc
    conn=tenant_get(db,TransactionConnection,doc.connection_id)
    rows=parsing.statement_rows(raw,conn.settings_json['merchant_id'])
    claims={}
    for i,r in enumerate(rows):
        item=parsing.normalized(r,source=parsing.ALIPAY_BILL,row_index=i,digest=svc.digest(raw))
        if not item['external_key'].startswith('ledger:'):continue
        claim=[item['amount_fen'],item['direction'],item['transaction_no'],item['order_no'],item['occurred_at']]
        if not item['occurred_at'].startswith(doc.period):raise ValueError('官方文件包含其他期间资金，未混合关联')
        if item['external_key'] in claims and claims[item['external_key']]!=claim:raise ValueError('官方账单同一资金流水号存在冲突，未关联文件')
        claims[item['external_key']]=claim
    if not claims:raise ValueError('官方账单没有可逐笔核对的资金流水号，未凭金额猜配')
    doc.content=raw;doc.sha256=svc.digest(raw);doc.filename='支付宝官方资金账单-'+doc.period+('.zip' if raw[:2]==b'PK' else '.csv');doc.mime_type='application/zip' if raw[:2]==b'PK' else 'text/csv'
    doc.verification={'source':'alipay_official_download','gateway_url_signature_verified':True,'download_origin':'https://dwbillcenter.alipay.com','rows':claims,'received_at':svc.now().isoformat()}
    doc.state='ready';doc.message='官方下载地址响应已验签、文件经官方HTTPS取得并留存哈希；只按完整资金流水号及金额方向关联，不宣称文件本身具有数字签章'
    doc.updated_at=svc.now();db.flush()
    for row in rows_for_document(db,doc):attach(db,doc,row)


def fetch(db,ident):
    from . import transaction_service as svc
    from . import alipay_merchant as merchant
    svc.lock(db)
    doc_query=select(TransactionDocument).where(TransactionDocument.id==ident,TransactionDocument.tenant_id==get_current_tenant())
    doc=db.scalar(doc_query)
    if not doc or doc.state not in {'queued','awaiting'}:return
    conn=db.scalar(select(TransactionConnection).where(TransactionConnection.id==doc.connection_id).with_for_update().execution_options(populate_existing=True))
    if not conn:return
    doc=db.scalar(doc_query.with_for_update().execution_options(populate_existing=True))
    if not doc or doc.state not in {'queued','awaiting'}:return
    if doc.lease_until and doc.lease_until>svc.now() or doc.next_attempt_at and doc.next_attempt_at>svc.now():return
    try:
        identity,material=svc.active(db,conn)
        if merchant.managed(conn):
            if doc.kind!='official_bill':
                raise HTTPException(409,'商家授权仅支持资金账单，请人工补充发票原件')
            identity,material=merchant.verified_credentials(db,conn)
    except HTTPException:
        doc.state='blocked';doc.message='企业身份、订阅或连接验证已变化，请重新核验后续办官方凭据';db.commit();return
    from . import transaction_config as cfg
    expected=cfg.signature(conn)
    doc.lease_until=svc.now()+timedelta(minutes=5);doc.attempts+=1;db.commit()
    try:
        if doc.kind=='invoice':
            from .transaction_invoices import fetch_invoice
            fetch_invoice(db,doc,conn,identity,material,expected);return
        raw=provider.bill(identity,material,doc.period)
        svc.lock(db)
        conn=db.scalar(select(TransactionConnection).where(TransactionConnection.id==conn.id).with_for_update().execution_options(populate_existing=True))
        doc=db.scalar(doc_query.with_for_update().execution_options(populate_existing=True))
        if cfg.signature(conn)!=expected:raise ValueError('凭据取得期间连接归属或材料变化，未自动关联')
        if merchant.managed(conn):svc.active(db,conn)
        finish_bill(db,doc,raw);doc.lease_until=None;doc.next_attempt_at=None;db.commit()
    except provider.NoBill:
        db.rollback();doc=db.get(TransactionDocument,ident);doc.state='awaiting';doc.message='官方账单尚未生成，已保留补件任务；不重复导入资金、不生成假回单';doc.next_attempt_at=svc.now()+timedelta(hours=6);doc.lease_until=None;db.commit()
    except Exception:
        db.rollback();doc=db.get(TransactionDocument,ident);doc.state='blocked' if doc.attempts>=3 else 'awaiting';doc.message='官方文件获取或逐笔核验未完成；资金来源仍保留，请核连接权限、账单生成日期及原流水后续办';doc.next_attempt_at=svc.now()+timedelta(hours=1);doc.lease_until=None;db.commit()


def public(doc):
    return {k:getattr(doc,k) for k in ('id','kind','period','state','filename','mime_type','sha256','message','attempts','next_attempt_at','updated_at')}


def invoice_matches(doc,row,db=None):
    if db is not None:
        from .transaction_matching import view
        row=view(db,row)
    request=doc.verification.get('request',{})
    if request.get('invoice_type') == 'RED':
        from .transaction_refunds import original_number
        return (row.direction == 'out' and request.get('refund_external_key') == row.external_key
                and doc.business_ref == original_number(row) and request.get('gross_fen') == row.amount_fen
                and request.get('order_no') == row.order_no)
    return bool(row.direction=='in' and row.transaction_no and doc.business_ref==row.transaction_no and request.get('order_no')==row.order_no and request.get('gross_fen')==row.amount_fen)
