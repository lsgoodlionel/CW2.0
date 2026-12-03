"""逐来源行累计结算。草稿占用余额，过账后已结算；主键重排后按凭证号和行号追溯。"""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
import json
from fastapi import HTTPException
from sqlalchemy import select, or_
from . import models
from .intake_models import IntakeDocument
from .intake_guard import write_off_stamp

MARKER = '_settlement_operations'
NOTE = '智能分次核销'
ZERO = Decimal(0)


def money(value):
    try:
        n=Decimal(str(value))
        if n.is_finite() and n>0 and n.as_tuple().exponent>=-2 and n<Decimal('10000000000000000'):
            return n
    except (InvalidOperation,ValueError,TypeError):
        pass
    raise HTTPException(422,'结算金额必须为正数，最多两位小数')


def find_line(db, tenant, voucher_no, line_no):
    origins=db.scalars(select(models.Voucher).where(models.Voucher.tenant_id==tenant,
        models.Voucher.voucher_no==voucher_no).with_for_update().execution_options(populate_existing=True)).all()
    if len(origins)!=1 or origins[0].status!='posted':
        raise HTTPException(409,'未找到唯一已过账原凭证')
    origin=origins[0]
    matches=[e for e in origin.entries if e.line_no==line_no and e.tenant_id==tenant]
    if len(matches)!=1:
        raise HTTPException(409,'原凭证分录不唯一或已变化')
    line=matches[0]
    if (line.debit<0 or line.credit<0 or bool(line.debit)==bool(line.credit) or not line.account.is_active
            or line.account.tenant_id!=tenant or origin.total_debit!=origin.total_credit):
        raise HTTPException(409,'原凭证余额、方向或科目不可用')
    return origin,line


def record(origin,line,amount):
    return dict(origin_no=origin.voucher_no,line_no=line.line_no,side='credit' if line.credit else 'debit',
                amount=str(money(amount)),fingerprint=write_off_stamp(origin,line))


def source_records(db,voucher):
    docs=db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id==voucher.tenant_id,
                                                IntakeDocument.voucher_id==voucher.id)).all()
    markers=[d.extracted_fields.get(MARKER) for d in docs if d.extracted_fields.get(MARKER)]
    if not markers or any(m!=markers[0] for m in markers):
        raise HTTPException(409,'核销来源记录缺失或冲突，请核对原结算凭证')
    return markers[0]


def used(db,tenant,origin,line,exclude=None):
    posted,pending=ZERO,ZERO
    links=db.scalars(select(models.VoucherLink).where(models.VoucherLink.tenant_id==tenant,
        or_(models.VoucherLink.source_id==origin.id,models.VoucherLink.target_id==origin.id),
        models.VoucherLink.relation_type.in_(('write_off','reversal')))).all()
    seen=set()
    for link in links:
        if link.source_id==exclude:
            continue
        if link.note!=NOTE or link.target_id!=origin.id or link.relation_type!='write_off':
            raise HTTPException(409,'原凭证已有其他核销或冲销，请先核对原关联及余额')
        if link.source_id in seen:
            continue
        seen.add(link.source_id)
        voucher=db.get(models.Voucher,link.source_id)
        if not voucher or voucher.tenant_id!=tenant or voucher.status not in ('posted','draft'):
            raise HTTPException(409,'已有核销凭证状态不明，请核对')
        records=source_records(db,voucher)
        for r in records:
            if r['origin_no']==origin.voucher_no and r['line_no']==line.line_no:
                if r['fingerprint']!=write_off_stamp(origin,line):
                    raise HTTPException(409,'原往来凭证已变化，需重新核对全部结算')
                if voucher.status=='posted':posted+=money(r['amount'])
                else:pending+=money(r['amount'])
    # 旧账未标明来源的反向往来不能当作从未结算；保留明确的核对入口。
    entries,vouchers=models.VoucherEntry,models.Voucher
    opposite=entries.debit if line.credit else entries.credit
    query=select(vouchers).join(entries,entries.voucher_id==vouchers.id).where(
        vouchers.tenant_id==tenant,entries.tenant_id==tenant,vouchers.id!=origin.id,
        vouchers.voucher_date>=origin.voucher_date,vouchers.status.in_(("draft","posted")),
        entries.account_id==line.account_id,entries.sub_account==line.sub_account,opposite>0,
        or_(vouchers.customer_id==origin.customer_id,vouchers.customer_id.is_(None)))
    if exclude is not None:query=query.where(vouchers.id!=exclude)
    for other in db.scalars(query).unique():
        known=db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.tenant_id==tenant,
            models.VoucherLink.source_id==other.id,models.VoucherLink.relation_type=="write_off",
            models.VoucherLink.note.in_((NOTE,"智能收集整笔核销"))))
        if not known:
            raise HTTPException(409,'同往来明细已有未明确来源的反向记录，请先核对旧账人工结算和原凭证关系')
    return posted,pending


def validate(db,tenant,records,entries,when,exclude=None):
    grouped=defaultdict(lambda:ZERO)
    lines={}
    if not records or len(records)>100:
        raise HTTPException(409,'结算来源为空或过多')
    for r in records:
        origin,line=find_line(db,tenant,r['origin_no'],r['line_no'])
        if origin.voucher_date>when or r['fingerprint']!=write_off_stamp(origin,line):
            raise HTTPException(409,'原凭证日期或内容变化，请重新读取结算方案')
        key=(origin.id,line.id)
        grouped[key]+=money(r['amount'])
        lines[key]=(origin,line)
    required=defaultdict(lambda:ZERO)
    overview=[]
    for key,total in grouped.items():
        origin,line=lines[key]
        posted,pending=used(db,tenant,origin,line,exclude)
        initial=line.credit+line.debit
        if total>initial-posted-pending:
            raise HTTPException(409,'结算金额超过原分录剩余额度，含其他未过账草稿占用')
        required[(line.account_id,line.sub_account,'debit' if line.credit else 'credit')]+=total
        overview.append(dict(origin_no=origin.voucher_no,line_no=line.line_no,original=format(initial,".2f"),
                             posted=format(posted,".2f"),reserved=format(pending,".2f"),current=format(total,".2f"),remaining=format(initial-posted-pending-total,".2f")))
    for (account_id,detail,side),total in required.items():
        actual=sum((getattr(e,side) for e in entries if e.account_id==account_id and e.sub_account==detail),ZERO)
        if actual!=total:
            raise HTTPException(409,'结算分录与来源金额、方向或明细不一致')
    return overview


def plan_stamp(db,source):
    rows=[]
    for e in source.entries:
        account=db.get(models.Account,e.account_id)
        rows.append([account.code,account.name,e.sub_account,format(e.debit,".2f"),format(e.credit,".2f"),e.summary])
    party=db.get(models.Customer,source.customer_id) if source.customer_id else None
    data=[source.voucher_date.isoformat(),source.note,[party.name,party.tax_number] if party else None,rows]
    import hashlib
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def save(db,ids,proposal):
    from .intake_vouchers import create_draft, _load_documents
    from .intake_reconcile import verify_sources
    from .schemas import VoucherCreate
    from sqlalchemy.orm import Session
    from .tenant import get_current_tenant
    tenant=get_current_tenant() or 1
    connection=db.connection()
    if connection.dialect.name=='sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    db.scalar(select(models.CompanyInfo.id).where(models.CompanyInfo.tenant_id==tenant).with_for_update())
    docs=_load_documents(db,ids)
    verify_sources(docs)
    payload=VoucherCreate(voucher_date=proposal['voucher_date'],customer_id=proposal['customer_id'],
                         note=proposal['note'],status='draft',entries=proposal['entries'])
    records=[]
    origins=set()
    for op in proposal['settlement_operations']:
        line=db.scalar(select(models.VoucherEntry).where(models.VoucherEntry.tenant_id==tenant,
            models.VoucherEntry.id==op['source_entry_id']))
        origin=db.get(models.Voucher,op['origin_voucher_id'])
        if not origin or origin.tenant_id!=tenant or not line or line.voucher_id!=origin.id:
            raise HTTPException(409,'核销来源不属于本账套')
        records.append(record(origin,line,op['amount']))
        origins.add(origin.id)
    overview=validate(db,tenant,records,payload.entries,payload.voucher_date)
    with Session(bind=connection,join_transaction_mode='create_savepoint') as work:
        ident=create_draft(work,ids,payload).id
    for doc in docs:
        doc.extracted_fields={**doc.extracted_fields,MARKER:records,'_settlement_plan':plan_stamp(db,payload)}
    for origin_id in origins:
        db.add(models.VoucherLink(tenant_id=tenant,source_id=ident,target_id=origin_id,
                                 relation_type='write_off',note=NOTE))
    db.commit()
    return dict(voucher_id=ident,status='draft',settlements=overview)


def guard(db,voucher,docs,payload=None):
    source=payload or voucher
    tagged=any(d.extracted_fields.get(MARKER) for d in docs)
    links=db.scalars(select(models.VoucherLink).where(models.VoucherLink.tenant_id==voucher.tenant_id,
        models.VoucherLink.source_id==voucher.id,models.VoucherLink.note==NOTE)).all()
    if not tagged and not links:return None
    if not links:raise HTTPException(409,'结算关联已丢失，请核对原业务')
    records=source_records(db,voucher)
    stamps=[d.extracted_fields.get('_settlement_plan') for d in docs if d.extracted_fields.get(MARKER)]
    if not stamps or any(stamp!=plan_stamp(db,source) for stamp in stamps):
        raise HTTPException(409,'核销方案的日期、往来或分录已变化，请重新核对结算方案')
    origin_ids={find_line(db,voucher.tenant_id,r['origin_no'],r['line_no'])[0].id for r in records}
    if origin_ids!={l.target_id for l in links}:
        raise HTTPException(409,'核销关联与原始来源不一致')
    validate(db,voucher.tenant_id,records,source.entries,source.voucher_date,voucher.id)
    from .intake_tax_mixed import verify_mixed_tax
    verify_mixed_tax(db,voucher,docs,payload,records)
    return records
