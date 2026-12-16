"""同企业已核支付连接的完整订单编号关联；关联不再生成会计金额。"""
from sqlalchemy import select,or_,and_
from . import models
from .transaction_models import ExternalTransaction
from .tenant import get_current_tenant


def siblings(db,row):
    from .transaction_refunds import original_number, same_original
    from .transaction_matching import view
    from .transaction_scenarios import scenario
    row=view(db,row)
    if getattr(row,'_matching_issues',[]):return []
    references={x for x in (row.transaction_no,original_number(row)) if x}
    is_refund=scenario(row)['key']=='refund'
    rows=list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==row.tenant_id,ExternalTransaction.connection_id==row.connection_id).order_by(ExternalTransaction.occurred_at,ExternalTransaction.id)))
    related=[]
    for candidate in rows:
        projected=view(db,candidate)
        if getattr(projected,'_matching_issues',[]):continue
        if projected.id==row.id:
            related.append(candidate)
        elif is_refund or scenario(projected)['key']=='refund':
            refund, original=(row,projected) if is_refund else (projected,row)
            if same_original(refund,original):related.append(candidate)
        elif (row.order_no and row.order_no==projected.order_no or
                references&{x for x in (projected.transaction_no,original_number(projected)) if x}):
            related.append(candidate)
    return related


def link_orders(db,rows):
    from .transaction_matching import view
    from .transaction_scenarios import scenario
    for row in rows:
        if not row.voucher_id:continue
        related_rows=siblings(db,row)
        for related in related_rows:
            if not related.voucher_id or related.voucher_id==row.voucher_id:continue
            existing=db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.tenant_id==get_current_tenant(),or_(and_(models.VoucherLink.source_id==row.voucher_id,models.VoucherLink.target_id==related.voucher_id),and_(models.VoucherLink.source_id==related.voucher_id,models.VoucherLink.target_id==row.voucher_id))))
            if not existing:
                current=view(db,row)
                orders={r.order_no for r in related_rows if r.direction=='in' and scenario(r)['key']!='refund' and r.order_no}
                original_order=next(iter(orders)) if len(orders)==1 else ''
                note='支付宝完整原交易关联：'+(current.transaction_no or row.order_no)+'；原商户订单：'+(original_order or '待核')+'；收款、扣费及退款各记各自资金，不重复计收入/税额'
                db.add(models.VoucherLink(tenant_id=row.tenant_id,source_id=row.voucher_id,target_id=related.voucher_id,relation_type='payment_order',note=note[:200]));db.flush()


def public(db,row):
    from .transaction_matching import view
    return [dict(id=r.id,kind=r.kind,occurred_at=r.occurred_at,amount_fen=r.amount_fen,direction=r.direction,voucher_id=r.voucher_id,transaction_no=view(db,r).transaction_no,order_no=r.order_no) for r in siblings(db,row)]
