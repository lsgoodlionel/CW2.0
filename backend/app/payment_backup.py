"""支付配置/台账仅属于平台全量备份；租户财务恢复不能改支付或订阅。"""
from datetime import date,datetime
from sqlalchemy import select,delete
from .payment_models import PaymentConfig,PaymentChannel,PaymentOrder,PaymentEvent,SubscriptionGrant
from . import models,payment_crypto as crypto,payment_config as configs
from .renewal_models import SubscriptionRenewal,RenewalCycle
from .billing_models import PlatformBusinessConfig,PaymentRefund,SubscriptionInvoice,ProviderMessage,UserNotice,RefundSettlement
from .billing_models import DataRequest

TABLES={'configs':PaymentConfig,'channels':PaymentChannel,'orders':PaymentOrder,'events':PaymentEvent,'grants':SubscriptionGrant,'business':PlatformBusinessConfig,'refunds':PaymentRefund,'refund_settlements':RefundSettlement,'data_requests':DataRequest,'invoices':SubscriptionInvoice,'provider_messages':ProviderMessage,'notices':UserNotice,'renewals':SubscriptionRenewal,'renewal_cycles':RenewalCycle}

def export(db):
    result={}
    names={u.id:u.username for u in db.scalars(select(models.User))}
    for key,cls in TABLES.items():
        rows=[]
        for item in db.scalars(select(cls)):
            row={c.name:getattr(item,c.name) for c in cls.__table__.columns}
            for name,value in row.items():
                if isinstance(value,datetime):row[name]=value.isoformat()
            if key in ('orders','renewals'):row['creator_username']=names.get(row.pop('creator_id'), '')
            if key in ('notices','data_requests'):row['username']=names.get(row.pop('user_id'),'')
            if key=='refunds':
                row['creator_username']=names.get(row.pop('creator_id'),'');row['operator_username']=names.get(row.pop('operator_id'),'')
            rows.append(row)
        result[key]=rows
    return result

def prepare_restore(db,payload,scope):
    value=payload.get('platform_payments')
    if scope is not None:
        if value and (not isinstance(value,dict) or any(value.values())):raise ValueError('租户备份不得包含或覆盖平台支付配置和台账')
        return None
    if db.scalar(select(DataRequest.id).where(DataRequest.state=='held').limit(1)):
        raise ValueError('当前存在依法留存限制，禁止在线覆盖恢复')
    if payload.get('version',0)>=49 and value is None:
        raise ValueError('新版整站备份缺少平台台账')
    if isinstance(value,dict):
        for key,model in [('data_requests',DataRequest),('refund_settlements',RefundSettlement)]:
            if key not in value and db.scalar(select(model).limit(1)):
                raise ValueError('旧版备份缺少现存权利申请或退款核算，禁止整站覆盖')
    if value is None:
        if db.scalar(select(DataRequest.id).limit(1)) or db.scalar(select(RefundSettlement.refund_id).limit(1)):
            raise ValueError('现有退款或权利记录不能由缺失台账的旧备份覆盖')
        if db.scalar(select(PaymentOrder.order_no).limit(1)):
            raise ValueError('当前已有平台支付台账，旧备份不含支付数据，禁止整站覆盖；请使用完整平台备份或停机PostgreSQL一致性恢复')
        return None
    if not isinstance(value,dict) or set(value)-set(TABLES) or not {'configs','channels','orders','events','grants'}.issubset(value) or any(not isinstance(v,list) for v in value.values()):
        raise ValueError('平台支付备份结构不完整')
    if payload.get('version',0)>=49 and not {'refund_settlements','data_requests'}.issubset(value):
        raise ValueError('新版备份缺少退款核算书或数据权利记录')
    if any(row.get('state') in ('files_pending','completed') for row in value.get('data_requests',[]) if isinstance(row,dict)):
        raise ValueError('备份含已执行清理指令，须在独立持久卷保护下停机恢复')
    value={key:value.get(key,[]) for key in TABLES}
    for key,cls in TABLES.items():
        allowed=set(cls.__table__.columns.keys())|({'creator_username'} if key in ('orders','renewals') else {'username'} if key in ('notices','data_requests') else {'creator_username','operator_username'} if key=='refunds' else set())
        for row in value[key]:
            if not isinstance(row,dict) or set(row)-allowed:raise ValueError('平台支付备份字段无效')
    for cls in (RenewalCycle,SubscriptionRenewal,UserNotice,ProviderMessage,SubscriptionInvoice,RefundSettlement,DataRequest,PaymentRefund,SubscriptionGrant,PaymentEvent,PaymentOrder,PaymentChannel,PaymentConfig,PlatformBusinessConfig):db.execute(delete(cls))
    return value

def restore(db,value):
    if value is None:return
    names={u.username:u.id for u in db.scalars(select(models.User))}
    tids={t.id for t in db.scalars(select(models.Tenant))}
    restored={}
    for key,cls in TABLES.items():
        restored[key]=[]
        for source in value[key]:
            row=dict(source)
            if key=='refunds':
                row['creator_id']=names.get(row.pop('creator_username',''));row['operator_id']=names.get(row.pop('operator_username',''))
            if key in ('notices','data_requests'):
                row['user_id']=names.get(row.pop('username',''))
                if not row['user_id']:raise ValueError('平台记录引用的账号不存在')
                if key=='data_requests' and row.get('tenant_id') is not None and row['tenant_id'] not in tids:raise ValueError('申请引用的企业不存在')
            if key=='renewals':
                row['creator_id']=names.get(row.pop('creator_username',''))
                if row['creator_id'] is None or row.get('tenant_id') not in tids:raise ValueError('自动续费记录的企业或操作人不存在')
                row.update(state='restored',message='备份恢复后自动续费已暂停，请重新确认授权')
            if key=='orders':
                row['creator_id']=names.get(row.pop('creator_username',''))
                if row.get('tenant_id') not in tids:raise ValueError('支付订单引用不存在的租户')
                if type(row.get('amount_fen')) is not int or not 1<=row['amount_fen']<=100000000 or row.get('currency')!='CNY':raise ValueError('支付订单金额或币种无效')
            for column in cls.__table__.columns:
                if column.type.python_type is datetime and row.get(column.name):row[column.name]=datetime.fromisoformat(row[column.name])
            item=cls(**row)
            if key=='configs':
                try:
                    item.validation=configs.validate(item,crypto.unseal(item.encrypted_material))
                    item.enabled=bool(item.enabled and item.validation['ready'])
                except Exception:item.enabled=False;item.validation={'ready':False,'checks':[{'label':'恢复凭据核验','ok':False,'message':'需要原AUTH_SECRET或重新配置支付凭据'}]}
            if key=='provider_messages':
                item.lease_until=None
                if item.state=='received':item.state='needs_review';item.result='备份恢复后暂停待处理消息，请运营方核验原业务，不自动续办'
            if key=='business' and item.key=='alipay_renewal':item.value={**item.value,'enabled':False}
            if key=='business' and item.key.startswith('invoice_'):
                item.value={**item.value,'enabled':False,'verification':{}}
            db.add(item);restored[key].append(item)
        db.flush()
    config_ids={c.id for c in restored['configs']};order_ids={o.order_no for o in restored['orders']}
    by_number={o.order_no:o for o in restored['orders']}
    for order in by_number.values():
        seen={order.order_no};parent=order.replaces_order_no
        while parent:
            if parent in seen or parent not in by_number or by_number[parent].tenant_id!=order.tenant_id:raise ValueError('替代支付订单引用无效、跨企业或形成循环')
            seen.add(parent);parent=by_number[parent].replaces_order_no
    if any(c.config_id not in config_ids for c in restored['channels']) or any(o.config_id not in config_ids for o in restored['orders']) or any(e.order_no not in order_ids for k in ('events','grants') for e in restored[k]):
        raise ValueError('支付备份的配置、订单或发放引用缺失')

    for key in ('refunds','invoices'):
        for item in restored[key]:
            order=by_number.get(item.order_no)
            if not order or item.tenant_id!=order.tenant_id or type(item.amount_fen) is not int or not 0<item.amount_fen<=order.amount_fen or key=='invoices' and item.amount_fen!=order.amount_fen:raise ValueError('售后记录订单、企业或金额不一致')

    renewal_ids={r.id:r for r in restored['renewals']}
    if any(r.config_id not in config_ids for r in renewal_ids.values()):raise ValueError('续费授权配置引用缺失')
    for cycle in restored['renewal_cycles']:
        row=renewal_ids.get(cycle.renewal_id);order=by_number.get(cycle.order_no)
        if not row or not order or order.tenant_id!=row.tenant_id:raise ValueError('续费周期记录跨企业或订单引用缺失')

    refunds={r.id:r for r in restored['refunds']}
    for item in restored['refund_settlements']:
        row=refunds.get(item.refund_id)
        calculation=item.calculation
        if not row or not isinstance(calculation,dict) or calculation.get('amount_fen')!=row.amount_fen:raise ValueError('退款核算书引用或金额无效')
        from .billing_aftercare import calculate_refund
        order=by_number[row.order_no]
        grant=db.get(SubscriptionGrant,order.order_no)
        reserved=calculation.get('previous_refunded_fen')
        if type(reserved) is not int or not 0<=reserved<=order.amount_fen:raise ValueError('原单已退金额无效')
        day=calculation.get('termination_date')
        expected=calculate_refund(order,grant,reserved,date.fromisoformat(day) if day else date.min,calculation.get('requested_date'))
        if expected!=calculation:raise ValueError('退款核算书与原单服务期不符')
    for number,order in by_number.items():
        reserved=sum(r.amount_fen for r in refunds.values() if r.order_no==number and r.state in ('requested','processing','unknown','succeeded'))
        if reserved>order.amount_fen:raise ValueError('累计退款超过原订单金额')
