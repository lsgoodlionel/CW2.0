"""运营企业自身账套的订阅交易补充证据；不复制其他租户财务，不创造资金流水。"""
import json
from datetime import timedelta
from pathlib import Path
from sqlalchemy import select, or_, exists
from fastapi import HTTPException

from . import models, transaction_config as cfg
from .tenant import get_current_tenant, tenant_get
from .payment_models import PaymentOrder, PaymentConfig, PaymentEvent
from .billing_models import PaymentRefund, SubscriptionInvoice, PlatformBusinessConfig
from .transaction_models import TransactionConnection, ExternalTransaction, TransactionStatement


def owner_configs(db, conn):
    from . import transaction_service as svc, alipay_merchant as merchant
    if not conn or conn.tenant_id != get_current_tenant() or not conn.enabled or not merchant.managed(conn):
        return []
    operator=db.get(PlatformBusinessConfig,'operator')
    if not operator or not operator.value.get('company_name') or not operator.value.get('credit_code'):
        return []
    try:
        owner=cfg.company(db)
    except HTTPException:
        return []
    tenant=db.get(models.Tenant,conn.tenant_id)
    if not tenant or tenant.name.strip()!=str(operator.value['company_name']).strip():
        return []
    pid=conn.settings_json.get('merchant_id','')
    if not merchant.verified_operator_ledger(db,conn,owner,pid):
        return []
    try:
        grant,app=merchant.bound_grant(db,conn)
        if (merchant.application_issue(app) or not grant.encrypted_tokens or
            (grant.access_expires_at<=svc.now() and grant.refresh_expires_at<=svc.now())):
            return []
        identity,_=svc.active(db, conn)  # 本地当前企业/授权绑定核对，不向网关请求。
        if not identity.validation['ready']:
            return []
    except HTTPException:
        return []
    return list(db.scalars(select(PaymentConfig.id).where(PaymentConfig.provider == 'alipay',
        PaymentConfig.environment == 'production', PaymentConfig.merchant_id == pid)))


def available(db):
    return any(owner_configs(db,conn) for conn in db.scalars(select(TransactionConnection).where(
        TransactionConnection.tenant_id==get_current_tenant(),TransactionConnection.provider=='alipay')))


def paid_orders(config_ids):
    return select(PaymentOrder).where(PaymentOrder.provider == 'alipay',
        PaymentOrder.config_id.in_(config_ids), PaymentOrder.state == 'paid', PaymentOrder.currency == 'CNY',
        PaymentOrder.paid_at.is_not(None), PaymentOrder.provider_trade_no.is_not(None),
        exists(select(PaymentEvent.id).where(PaymentEvent.order_no == PaymentOrder.order_no,
            PaymentEvent.result.in_(['TRADE_SUCCESS', 'TRADE_FINISHED']))))


def order_info(db, order):
    snapshot = order.plan_snapshot.get('buyer_identity', {})
    name = str(snapshot.get('company_name', '')).strip()[:200]
    basis = '下单时本企业抬头快照'
    invoice = db.scalar(select(SubscriptionInvoice).where(SubscriptionInvoice.order_no == order.order_no,
        SubscriptionInvoice.tenant_id == order.tenant_id))
    invoice_name=str(invoice.buyer.get('name','')).strip()[:200] if invoice else ''
    conflict=bool(name and invoice_name and name!=invoice_name)
    if not name:
        if invoice:
            name = invoice_name
            basis = '原订单开票申请抬头（不等于已开具）'
    legal = bool(name) and not conflict
    if conflict:basis='下单抬头与开票申请不一致，请财务核对，不自动建立往来单位'
    if not name:
        # 租户名称是运营目录，不读取该租户CompanyInfo/人员/账户/凭证。
        tenant = db.get(models.Tenant, order.tenant_id)
        name = tenant.name[:200] if tenant else ''
        basis = '当前平台租户名称，仅显示标签，法定抬头待补'
    return dict(source='platform_verified_order', platform_order_no=order.order_no,
        alipay_trade_no=order.provider_trade_no, plan_name=order.plan_snapshot.get('name', ''),
        buyer_name=name, legal_name_available=legal, name_basis=basis, name_conflict=conflict,
        invoice_buyer_name=invoice_name, amount_fen=order.amount_fen,
        payment_state=order.state, subscription_fulfillment=order.fulfillment,
        paid_at=order.paid_at.isoformat(),
        notice='平台订阅订单为补充业务证据，不代替支付宝资金账单或履约/税务复核')


def context(db, row, conn=None, *, project=True):
    if row.currency not in {'CNY','人民币','RMB'}:
        return None
    conn = conn or tenant_get(db, TransactionConnection, row.connection_id)
    ids = owner_configs(db, conn)
    if not ids:
        return None
    if project:
        from .transaction_matching import view
        row=view(db,row)
        if getattr(row,'_matching_issues',[]):return None
    from .transaction_scenarios import scenario
    kind = scenario(row)['key']
    reference = str(row.raw.get('refund_request_no') or row.raw.get('out_request_no') or '').strip()
    from .transaction_refunds import original_number
    references = {v for v in (row.transaction_no, original_number(row)) if v}
    if not references and not row.order_no and not reference:
        return None
    clauses = []
    if references:
        clauses.append(PaymentOrder.provider_trade_no.in_(references))
    if row.order_no:
        clauses.append(PaymentOrder.order_no == row.order_no)
    if kind=='refund':
        refund_refs={v for v in (reference,row.order_no) if v}
        if refund_refs:
            clauses.append(PaymentOrder.order_no.in_(select(PaymentRefund.order_no).where(
                PaymentRefund.state=='succeeded',or_(PaymentRefund.id.in_(refund_refs),PaymentRefund.provider_refund_no.in_(refund_refs)))))
    if not clauses:return None
    orders = list(db.scalars(paid_orders(ids).where(or_(*clauses)).limit(2)))
    if len(orders) != 1:
        return None
    order = orders[0]
    if row.order_no and row.order_no != order.order_no:
        if kind!='refund':return None
        exact=db.scalar(select(PaymentRefund.id).where(PaymentRefund.order_no==order.order_no,
            PaymentRefund.tenant_id==order.tenant_id,PaymentRefund.state=='succeeded',
            or_(PaymentRefund.id==row.order_no,PaymentRefund.provider_refund_no==row.order_no)))
        if not exact:return None
    if references and order.provider_trade_no not in references:
        return None
    result = order_info(db, order)
    if kind == 'refund':
        if row.direction != 'out':
            return None
        refunds = list(db.scalars(select(PaymentRefund).where(PaymentRefund.order_no == order.order_no,
            PaymentRefund.tenant_id == order.tenant_id, PaymentRefund.state == 'succeeded',
            PaymentRefund.amount_fen == row.amount_fen)))
        if not reference and row.order_no!=order.order_no:reference=row.order_no
        if reference:
            refunds = [r for r in refunds if reference in {r.id, r.provider_refund_no}]
        if len(refunds) != 1:
            return None
        refund = refunds[0]
        result.update(kind='refund', amount_fen=refund.amount_fen, refund_request_no=refund.id,
                      provider_refund_no=refund.provider_refund_no, refund_state=refund.state)
        if getattr(row,'_matching',None):result['reference_evidence']=row._matching
    elif kind == 'fee':
        if row.direction != 'out' or row.amount_fen > order.amount_fen:
            return None
        result.update(kind='fee', amount_fen=row.amount_fen)
    elif row.direction == 'in' and row.amount_fen == order.amount_fen and kind in {'ordinary','subscription'}:
        result['kind'] = 'payment'
    else:
        return None
    return result


def activity(db, connection_id=None):
    """显示已核验平台事件提示，不并入资金条数、不允许直接制证。"""
    from . import transaction_service as svc
    out = []
    query = select(TransactionConnection).where(TransactionConnection.tenant_id == get_current_tenant(),
        TransactionConnection.provider == 'alipay')
    if connection_id:
        query = query.where(TransactionConnection.id == connection_id)
    for conn in db.scalars(query):
        ids = owner_configs(db, conn)
        if not ids:
            continue
        orders = list(db.scalars(paid_orders(ids).where(PaymentOrder.paid_at >= svc.now()-timedelta(days=7))
            .order_by(PaymentOrder.paid_at.desc()).limit(50)))
        refunds_for_orders=list(db.scalars(select(PaymentRefund).where(PaymentRefund.order_no.in_([o.order_no for o in orders]),PaymentRefund.state=='succeeded')))
        refs=[o.order_no for o in orders]+[r.id for r in refunds_for_orders]+[r.provider_refund_no for r in refunds_for_orders if r.provider_refund_no]
        rows = list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id == conn.tenant_id,
            ExternalTransaction.connection_id == conn.id,or_(
                ExternalTransaction.transaction_no.in_([o.provider_trade_no for o in orders]),
                ExternalTransaction.order_no.in_(refs))).limit(2000)))
        contexts=[v for r in rows if (v:=context(db,r,conn))]
        for order in orders:
            info = order_info(db, order)
            out.append(dict(info, id='payment:'+order.order_no, kind='payment',
                recorded_at=order.paid_at.isoformat(), direction='in',
                ledger_matched=any(v['platform_order_no']==order.order_no and v['kind']=='payment' for v in contexts)))
            for refund in db.scalars(select(PaymentRefund).where(PaymentRefund.order_no == order.order_no,
                PaymentRefund.tenant_id == order.tenant_id, PaymentRefund.state == 'succeeded')):
                out.append(dict(info, id='refund:'+refund.id, kind='refund', direction='out',
                    amount_fen=refund.amount_fen, recorded_at=refund.updated_at.isoformat(),
                    refund_request_no=refund.id, provider_refund_no=refund.provider_refund_no,refund_state=refund.state,
                    ledger_matched=any(v['platform_order_no']==order.order_no and v['kind']=='refund' and
                        v.get('refund_request_no')==refund.id for v in contexts)))
    return out


def summary(info, row, *, legacy=False, empty_memo='无'):
    """与平台订单补充JSON复用同一已核上下文；CSV按列名取值，不硬编码列位。"""
    info = info or {}
    text = lambda value: str(value or '').strip()
    prefix = ('' if legacy else '-').join(v for v in (text(info.get('buyer_name')), text(info.get('plan_name'))) if v)
    raw = row.raw or {}
    kind = text(raw['type'] if 'type' in raw else row.kind)
    memo = text(raw['trans_memo'] if 'trans_memo' in raw else row.description)
    # 缺平台证据时不猜买方/套餐；当前摘要将空备注显示为“无”，旧格式用于识别历史草稿。
    return ((prefix + '-' if prefix else '') + kind + '-' + (memo or ('' if legacy else empty_memo)))[:200]


def voucher_summary(info, row, *, empty_memo='无'):
    """凭证摘要共用真实字段，保留200字限制和完整渠道标记。"""
    suffix = '（自动交易接口）'
    return summary(info, row, empty_memo=empty_memo)[:200-len(suffix)] + suffix


def refresh_summary(db, row, voucher, info, actor=None):
    """只补系统旧摘要，不覆盖人工或已复核/审批记录；由现有补全流程调用。"""
    if voucher.status!='draft' or voucher.workflow_instance_id or row.reviewed_at or row.state!='draft':return False
    from .transaction_matching import view
    projected=view(db,row)
    if getattr(projected,'_matching_issues',[]):return False
    before=summary(info,projected,legacy=True)
    previous=summary(info,projected,empty_memo='')
    after=summary(info,projected)
    new_note=voucher_summary(info,projected)
    old_marker='交易接口草稿；来源流水 '+row.external_key[:120]+'；规则 '
    if not voucher.note.startswith(old_marker) and voucher.note!=voucher_summary(info,projected,empty_memo=''):return False
    if not voucher.entries or any(e.summary not in {before,previous,after} for e in voucher.entries):return False
    if voucher.note==new_note and all(e.summary==after for e in voucher.entries):return False
    from .transaction_lifecycle import has_voucher_source, record
    statement=tenant_get(db,TransactionStatement,row.statement_id)
    if not has_voucher_source(db,row,voucher,statement):return False
    record(db,row,'summary_updated',voucher,actor,reason='依据原账单与平台订单补全系统摘要',new_note=new_note,new_entry_summary=after)
    for entry in voucher.entries:entry.summary=after
    voucher.note=new_note;row.voucher_fingerprint=''
    db.flush();return True


def customer(db, info):
    if not info or info['kind'] == 'fee' or not info['legal_name_available']:
        return None
    name = info['buyer_name']
    if name == cfg.company(db).name:
        return None  # 自身测试付款不能自动建立自身客户。
    candidates = list(db.scalars(select(models.Customer).where(models.Customer.tenant_id == get_current_tenant(),
        models.Customer.name == name).limit(2)))
    if len(candidates) == 1:
        return candidates[0].id if candidates[0].is_active else None
    if candidates:
        return None
    row = models.Customer(tenant_id=get_current_tenant(), name=name, party_type='enterprise',
        note='平台订单抬头补充生成，名称来源：'+info['name_basis']+'；待财务复核')
    db.add(row); db.flush()
    return row.id


def supplement(db, row, *, actor=None, stats=None):
    """补未复核系统草稿附件/旧格式摘要；不改人工内容、科目或金额。"""
    from . import transaction_service as svc, attach_svc
    from .config import settings
    voucher = db.scalar(select(models.Voucher).where(models.Voucher.id==row.voucher_id,models.Voucher.tenant_id==row.tenant_id).with_for_update().execution_options(populate_existing=True)) if row.voucher_id else None
    if not voucher or voucher.status != 'draft' or voucher.workflow_instance_id or row.reviewed_at or row.state != 'draft':
        return False
    info = context(db, row)
    if not info:
        return False
    changed=refresh_summary(db,row,voucher,info,actor)
    if changed and stats is not None:stats['summaries']+=1
    raw = json.dumps(info, ensure_ascii=False, sort_keys=True, indent=2).encode()
    digest = svc.digest(raw)
    name = '平台订单补充-'+row.id[:12]+'-'+digest[:12]+'.json'
    if db.scalar(select(models.Attachment.id).where(models.Attachment.tenant_id == row.tenant_id,
        models.Attachment.voucher_id == voucher.id, models.Attachment.original_name == name)):
        return changed
    root = Path(settings.upload_dir)/'transaction-evidence'/str(row.tenant_id)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root/(row.id+'-'+digest+'.json'); path.write_bytes(raw); path.chmod(0o600)
    db.add(attach_svc.make_attachment(kind='payment_record', original_name=name, stored_path=path,
        mime_type='application/json', size_bytes=len(raw), voucher_id=voucher.id))
    if stats is not None:stats['attachments']+=1
    row.voucher_fingerprint = ''; db.flush()
    return True
