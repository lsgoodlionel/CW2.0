"""验签成功记录补齐时间后可续办，但不能重复发权益或重开其他异常。"""
from datetime import timedelta
import pytest
from app import payment_service as svc,payment_providers as gateway
from app.payment_models import SubscriptionGrant
from tests.test_payments import ledger,keys,order,paid,http_app,signed_notice

@pytest.fixture(autouse=True)
def production_session_semantics(ledger):
    ledger[0].autoflush=False


@pytest.mark.parametrize('provider',['alipay','wechat'])
def test_late_verified_timestamp_recovers_once(ledger,provider):
    db,t,_,_=ledger;o=order(ledger,provider)
    data=paid(o,provider);field='gmt_payment' if provider=='alipay' else 'success_time'
    stamp=data.pop(field)
    svc.accept(db,o,data,'query','first-without-time')
    assert o.state=='paid' and o.paid_at is None and svc.order_out(o)['awaiting_payment_time']
    assert db.query(SubscriptionGrant).count()==0
    data['send_pay_date' if provider=='alipay' else field]=stamp
    svc.accept(db,o,data,'query','later-with-time')
    assert o.fulfillment=='applied' and o.paid_at and not svc.order_out(o)['awaiting_payment_time']
    expiry=t.expires_at;moment=o.paid_at
    data.pop('send_pay_date' if provider=='alipay' else field)
    svc.accept(db,o,data,'query','late-without-time-again')
    assert db.query(SubscriptionGrant).count()==1 and t.expires_at==expiry and o.paid_at==moment


@pytest.mark.parametrize('change',['amount','trade','future','stale_plan','manual'])
def test_recovery_preserves_other_payment_guards(ledger,change):
    db,t,_,_=ledger;o=order(ledger);data=paid(o);data.pop('gmt_payment')
    svc.accept(db,o,data,'query','without-time')
    good=paid(o)
    if change=='amount':good['total_amount']='0.01'
    elif change=='trade':good['trade_no']='different-transaction'
    elif change=='future':good['gmt_payment']=(svc.now()+timedelta(days=1,hours=8)).isoformat()
    elif change=='stale_plan':t.plan='changed-by-operator';db.commit()
    else:o.fulfillment='manual_resolved';o.issue='已人工处理';db.commit()
    if change in {'amount','trade'}:
        with pytest.raises(gateway.PaymentError):svc.accept(db,o,good,'query','guarded-recovery')
        db.rollback()
    else:svc.accept(db,o,good,'query','guarded-recovery')
    assert db.query(SubscriptionGrant).count()==0
    if change=='manual':assert o.fulfillment=='manual_resolved' and o.paid_at is None


def test_recovery_does_not_override_double_paid_replacement(ledger):
    db,_,u,_=ledger;old=order(ledger);old.expires_at=svc.now()-timedelta(minutes=1);db.commit()
    new=svc.create_order(db,ledger[1],u,'alipay','standard','replacement',False,replacement_for=old.order_no)
    missing=paid(old);missing.pop('gmt_payment');svc.accept(db,old,missing,'query','old-missing')
    svc.accept(db,new,paid(new),'notify','new-paid')
    svc.accept(db,old,paid(old),'notify','old-time-arrived')
    assert old.fulfillment==new.fulfillment=='needs_review'
    assert '替代订单' in old.issue and db.query(SubscriptionGrant).count()==0


def test_valid_alternative_time_and_timezone_are_normalized(ledger):
    db,_,_,_=ledger;o=order(ledger);data=paid(o)
    stamp=data.pop('gmt_payment');data.update(gmt_payment='invalid',send_pay_date=stamp+'+08:00')
    svc.accept(db,o,data,'query','alternate-time')
    assert o.fulfillment=='applied' and o.paid_at.tzinfo is None


def test_http_notify_commits_payment_and_entitlement_in_production_session(ledger,keys,monkeypatch):
    from urllib.parse import urlencode
    from app.payment_models import PaymentOrder
    db,t,_,_=ledger;o=order(ledger);number=o.order_no
    http=http_app(ledger,monkeypatch)
    notice=signed_notice(keys,paid(o))
    assert http.post('/api/payments/alipay/notify',content=urlencode(notice)).text=='success'
    db.expire_all();stored=db.get(PaymentOrder,number)
    assert stored.state=='paid' and stored.paid_at and stored.provider_trade_no
    assert stored.fulfillment=='applied' and db.query(SubscriptionGrant).count()==1
    expiry=t.expires_at
    assert http.post('/api/payments/alipay/notify',content=urlencode(notice)).text=='success'
    db.expire_all();assert t.expires_at==expiry and db.query(SubscriptionGrant).count()==1


def test_legacy_pending_time_error_is_resumable_without_new_checkout(ledger):
    db,_,_,_=ledger;o=order(ledger)
    o.fulfillment='needs_review';o.issue=svc.MISSING_PAYMENT_TIME;db.commit()
    assert svc.order_out(o)['awaiting_payment_time']
    data=paid(o);data['send_pay_date']=data.pop('gmt_payment')
    svc.accept(db,o,data,'query','repair-old-pending')
    assert o.state=='paid' and o.fulfillment=='applied'
    assert not svc.order_out(o)['awaiting_payment_time'] and db.query(SubscriptionGrant).count()==1


def test_query_timestamp_survives_relock_and_throttles_duplicate_query(ledger,monkeypatch):
    db,_,_,_=ledger;o=order(ledger);calls=[]
    def query(*args):
        calls.append(True)
        return dict(code='10000',**paid(o))
    monkeypatch.setattr(gateway,'query',query)
    svc.refresh(db,o);db.refresh(o)
    assert o.last_query_at and o.fulfillment=='applied'
    svc.refresh(db,o)
    assert len(calls)==1 and db.query(SubscriptionGrant).count()==1


def test_postgres_query_and_notify_concurrently_grant_once(ledger,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy.orm import Session
    from app.payment_models import PaymentOrder
    from app.tenant import set_current_tenant
    db,_,_,engine=ledger
    if engine.dialect.name!='postgresql':pytest.skip('dedicated PostgreSQL required')
    o=order(ledger);number=o.order_no;data=dict(code='10000',**paid(o));barrier=Barrier(2)
    monkeypatch.setattr(gateway,'query',lambda *args:data)
    def run(source):
        set_current_tenant(None)
        try:
            with Session(engine,autoflush=False,expire_on_commit=False) as session:
                item=session.get(PaymentOrder,number);barrier.wait(timeout=5)
                if source=='query':svc.refresh(session,item)
                else:svc.accept(session,item,data,'notify','parallel-notify')
        finally:set_current_tenant(None)
    with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(run,['query','notify']))
    db.expire_all();stored=db.get(PaymentOrder,number)
    assert stored.state=='paid' and stored.fulfillment=='applied' and stored.last_query_at
    assert db.query(SubscriptionGrant).count()==1
