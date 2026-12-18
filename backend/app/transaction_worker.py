"""单连接租约保证多进程不重复同步；用户开启后每日北京时间09:30拉昨日账务。"""
from datetime import timedelta
import threading
from fastapi import HTTPException
from sqlalchemy import delete, select, update, func
from .database import SessionLocal
from .tenant import set_current_tenant
from .transaction_models import TransactionConnection,TransactionRun
from . import transaction_service as svc

def tick():
    from .upgrade_guard import active
    if active():return
    set_current_tenant(None)
    with SessionLocal() as db:
        from .alipay_merchant_models import MerchantAttempt
        now=svc.now()
        db.execute(update(MerchantAttempt).where(MerchantAttempt.expires_at<=now,MerchantAttempt.encrypted_result!='')
                   .values(encrypted_result='',status='expired'))
        db.execute(delete(MerchantAttempt).where(MerchantAttempt.expires_at<=now-timedelta(days=1)))
        db.commit()
        ids=list(db.scalars(select(TransactionConnection.id).where(TransactionConnection.enabled.is_(True))))
    for number in ids:
        try:
            with SessionLocal() as db:
                conn=db.get(TransactionConnection,number)
                if not conn or not conn.enabled:continue
                set_current_tenant(conn.tenant_id)
                from . import alipay_merchant
                if not alipay_merchant.enforce_current_binding(db,conn):continue
                cst=svc.now()+timedelta(hours=8)
                yesterday=(cst-timedelta(days=1)).date().isoformat()
                # 昨日未生成账单可按小时有界续办；当日不反复请求T+1接口。
                waiting=db.scalar(select(TransactionRun).where(TransactionRun.connection_id==number,
                    TransactionRun.status=='awaiting_bill',TransactionRun.source.in_(['notify','platform_signal','request']),
                    TransactionRun.period<=yesterday,TransactionRun.finished_at<=svc.now()-timedelta(hours=1))
                    .order_by(TransactionRun.created_at)) if (cst.hour,cst.minute)>=(9,30) else None
                queued=db.scalar(select(TransactionRun).where(TransactionRun.connection_id==number,TransactionRun.source.in_(['notify','platform_signal','request']),TransactionRun.status=='queued').order_by(TransactionRun.created_at))
                if queued is None and waiting:
                    attempts=db.scalar(select(func.count()).select_from(TransactionRun).where(
                        TransactionRun.connection_id==number,TransactionRun.source=='api',TransactionRun.period==waiting.period,
                        TransactionRun.created_at>=svc.now()-timedelta(days=1)))
                    if attempts<3:queued=waiting
                if queued:
                    try:
                        result=svc.sync(db,conn,queued.period)
                    except HTTPException as exc:
                        db.rollback()
                        # 企业资料、订阅或验证变化不能让请求永久停在“排队”。
                        # 同步租约竞争保持排队，下一次调度安全续办。
                        conn=db.get(TransactionConnection,number)
                        if conn and conn.lease_until and conn.lease_until>svc.now():continue
                        queued=db.get(TransactionRun,queued.id)
                        queued.status='needs_revalidation';queued.message=str(exc.detail)
                        queued.finished_at=svc.now();db.commit();continue
                    queued.status='awaiting_bill' if result.status=='no_data' and queued.source!='request' else result.status
                    queued.message='通知已核验，资金明细尚未生成；每日同步或手动续办后制证' if result.status=='no_data' and queued.source!='request' else result.message
                    queued.imported=result.imported;queued.duplicate=result.duplicate;queued.exceptions=result.exceptions
                    queued.finished_at=svc.now();db.commit()
                from . import transaction_documents as documents
                from .transaction_models import TransactionDocument
                pending=db.scalar(select(TransactionDocument.id).where(TransactionDocument.connection_id==number,TransactionDocument.state.in_(['queued','awaiting']),((TransactionDocument.next_attempt_at.is_(None))|(TransactionDocument.next_attempt_at<=svc.now()))).order_by(TransactionDocument.created_at).limit(1))
                if pending:documents.fetch(db,pending)
                from .transaction_subscription import scan as scan_subscription
                scan_subscription(db,conn)
                cst=svc.now()+timedelta(hours=8)
                if conn.auto_sync and (cst.hour,cst.minute)>=(9,30):
                    day=(cst-timedelta(days=1)).date().isoformat()
                    completed=db.scalar(select(TransactionRun.id).where(TransactionRun.connection_id==number,TransactionRun.source=='api',TransactionRun.period==day,TransactionRun.status.in_(['completed','no_data'])).limit(1))
                    # 失败不每分钟无限重试，保留界面续办；最多每小时一次。
                    recent=db.scalar(select(TransactionRun.id).where(TransactionRun.connection_id==number,TransactionRun.source=='api',TransactionRun.created_at>svc.now()-timedelta(hours=1)).limit(1))
                    attempts=db.scalar(select(func.count()).select_from(TransactionRun).where(
                        TransactionRun.connection_id==number,TransactionRun.source=='api',TransactionRun.period==day,
                        TransactionRun.created_at>=svc.now()-timedelta(days=1)))
                    if not completed and not recent and attempts<3:svc.sync(db,conn,day)
        except Exception:
            # 同步服务持久化业务错误；调度器不输出带账户/下载URL的异常对象。
            continue
        finally:set_current_tenant(None)

def start():
    stop=threading.Event()
    def loop():
        while not stop.wait(30):
            try:tick()
            except Exception:pass
    worker=threading.Thread(target=loop,name='cw-transaction-sync',daemon=True);worker.start()
    return stop,worker

def queue_owned_account(db,app_id,merchant_id,trade_no,day):
    """平台收款只作为查询信号，决不把订阅订单当企业账务或跨租户复制凭证。"""
    for conn in db.scalars(select(TransactionConnection).where(TransactionConnection.provider=='alipay',TransactionConnection.enabled.is_(True)).execution_options(skip_tenant=True)):
        if conn.settings_json.get('access_mode')=='alipay_merchant':continue
        if conn.settings_json.get('app_id')!=app_id or conn.settings_json.get('merchant_id')!=merchant_id:continue
        event_key=svc.digest(['platform',trade_no,day])
        exists=db.scalar(select(TransactionRun.id).where(TransactionRun.connection_id==conn.id,TransactionRun.event_key==event_key).execution_options(skip_tenant=True))
        if not exists:db.add(TransactionRun(tenant_id=conn.tenant_id,connection_id=conn.id,source='platform_signal',period=day,event_key=event_key,status='queued',message='已验签平台支付通知触发本企业资金查询；未复制套餐订单为会计收入'))
    db.commit()
