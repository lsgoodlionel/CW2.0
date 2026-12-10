"""同企业已核支付连接的完整订单编号关联；关联不再生成会计金额。"""
from sqlalchemy import select,or_,and_
from . import models
from .transaction_models import ExternalTransaction
from .tenant import get_current_tenant


def siblings(db,row):
    from .transaction_refunds import original_number
    references={x for x in (row.transaction_no,original_number(row)) if x}
    rows=list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==row.tenant_id,ExternalTransaction.connection_id==row.connection_id).order_by(ExternalTransaction.occurred_at,ExternalTransaction.id)))
    return [r for r in rows if r.id==row.id or row.order_no and row.order_no==r.order_no or references&{x for x in (r.transaction_no,original_number(r)) if x}]


def link_orders(db,rows):
    for row in rows:
        if not row.voucher_id:continue
        for related in siblings(db,row):
            if not related.voucher_id or related.voucher_id==row.voucher_id:continue
            existing=db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.tenant_id==get_current_tenant(),or_(and_(models.VoucherLink.source_id==row.voucher_id,models.VoucherLink.target_id==related.voucher_id),and_(models.VoucherLink.source_id==related.voucher_id,models.VoucherLink.target_id==row.voucher_id))))
            if not existing:db.add(models.VoucherLink(tenant_id=row.tenant_id,source_id=row.voucher_id,target_id=related.voucher_id,relation_type='payment_order',note=('支付宝完整原订单关联：'+(row.order_no or row.transaction_no)+'；收款、扣费及退款各记各自实际资金，不重复计收入/税额')[:200]));db.flush()


def public(db,row):
    return [dict(id=r.id,kind=r.kind,occurred_at=r.occurred_at,amount_fen=r.amount_fen,direction=r.direction,voucher_id=r.voucher_id,transaction_no=r.transaction_no,order_no=r.order_no) for r in siblings(db,row)]
