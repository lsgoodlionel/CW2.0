"""平台发票只是补件信号；销售企业以自身授权查询并归档，不写入购买租户。"""
from decimal import Decimal, InvalidOperation
from sqlalchemy import select
from fastapi import HTTPException
from . import models, transaction_config as cfg, transaction_service as svc, transaction_provider as provider
from .transaction_models import TransactionConnection, TransactionDocument, ExternalTransaction
from .tenant import get_current_tenant, set_current_tenant, tenant_get

METHOD='alipay.commerce.ec.industryinvoice.invoiceapply.query'


def queue_owned_invoice(db, invoice, order):
    issuer=invoice.issuer_snapshot
    owners=[]
    for conn in db.scalars(select(TransactionConnection).where(TransactionConnection.provider=='alipay',TransactionConnection.enabled.is_(True)).execution_options(skip_tenant=True)):
        company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==conn.tenant_id).execution_options(skip_tenant=True))
        if (company and company.name.strip()==issuer.get('seller_name') and company.tax_number.strip().upper()==issuer.get('tax_no')
            and conn.settings_json.get('app_id')==issuer.get('app_id') and conn.settings_json.get('merchant_id')==issuer.get('merchant_id')
            and conn.company_fingerprint==cfg.company_stamp(company) and conn.verified_fingerprint==cfg.signature(conn)):
            owners.append(conn)
    if len(owners)!=1:return  # 多主体/未独立授权不向任一租户复制发票。
    conn=owners[0]
    previous=get_current_tenant()
    try:
        set_current_tenant(conn.tenant_id)
        key='subscription:'+invoice.id
        existing=db.scalar(select(TransactionDocument).where(TransactionDocument.connection_id==conn.id,TransactionDocument.kind=='invoice',TransactionDocument.request_key==key))
        if existing:
            if existing.state in {'blocked','awaiting'}:existing.next_attempt_at=svc.now()
            return
        doc=TransactionDocument(tenant_id=conn.tenant_id,connection_id=conn.id,kind='invoice',period=svc.today().isoformat(),request_key=key,business_ref=order.provider_trade_no,
            verification={'request':{'outer_apply_id':invoice.id,'invoice_apply_id':invoice.provider_apply_id,'product_id':issuer['product_id'],'seller_name':issuer['seller_name'],'seller_tax_no':issuer['tax_no'],
                'buyer_name':invoice.buyer['name'],'buyer_tax_no':invoice.buyer['tax_no'],'invoice_no':invoice.invoice_no,'gross_fen':invoice.amount_fen,'trade_no':order.provider_trade_no,'order_no':order.order_no}},
            message='已收到正式开票信号；等待销售企业自己的授权连接重新查询和下载，未复制平台密钥')
        db.add(doc);db.flush()
    finally:set_current_tenant(previous)


def fen(value):
    try:amount=Decimal(str(value))*100
    except InvalidOperation:raise ValueError('发票金额格式无效') from None
    if not amount.is_finite() or amount<0 or amount!=amount.to_integral_value():raise ValueError('发票金额须为非负分精度')
    return int(amount)


def verified_fact(data, request):
    invoice_type = request.get('invoice_type', 'BLUE')
    if invoice_type == 'RED':
        import re
        if (data.get('invoice_type') != 'RED' or data.get('related_blue_invoice_no') != request['original_invoice_no']
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', data.get('invoice_no') or '') or not data.get('invoice_apply_id')):
            raise ValueError('红票类型、号码或原蓝票不一致')
        request = dict(request, invoice_no=data['invoice_no'], invoice_apply_id=data['invoice_apply_id'])
        fields = ('invoice_amount','invoice_amount_without_tax','invoice_tax_amount')
        values = [Decimal(str(data[k])) for k in fields]
        if any(v < 0 for v in values) and any(v > 0 for v in values):
            raise ValueError('红票金额符号不一致')
        normalized = dict(data, **{k:str(abs(v)) for k,v in zip(fields,values)})
        if isinstance(data.get('trade_list'), list):
            normalized['trade_list'] = [dict(t, invoice_amount=str(abs(Decimal(str(t['invoice_amount'])))))
                if 'invoice_amount' in t else t for t in data['trade_list']]
        data = normalized
    for key,wanted in [('outer_apply_id',request['outer_apply_id']),('invoice_apply_id',request['invoice_apply_id']),('product_id',request['product_id']),
        ('seller_name',request['seller_name']),('seller_tax_no',request['seller_tax_no']),('tax_no',request['seller_tax_no']),('buyer_name',request['buyer_name']),('buyer_tax_no',request['buyer_tax_no']),('invoice_no',request['invoice_no']),('invoice_status','INVOICE_SUCCESS'),('invoice_type',invoice_type)]:
        if not wanted or data.get(key)!=wanted:raise ValueError('发票主体、原申请或正式号码不一致')
    gross,net,tax=(fen(data.get(k)) for k in ('invoice_amount','invoice_amount_without_tax','invoice_tax_amount'))
    if gross!=request['gross_fen'] or net+tax!=gross:raise ValueError('正式发票净额/税额/总额不一致')
    trades=data.get('trade_list')
    if not isinstance(trades,list) or len(trades)!=1 or not isinstance(trades[0],dict) or trades[0].get('trade_no')!=request['trade_no'] or ('invoice_amount' in trades[0] and fen(trades[0]['invoice_amount'])!=gross):raise ValueError('正式发票原交易及分配金额不一致')
    fact = dict(invoice_type=invoice_type,identity_verified=True,invoice_no=request['invoice_no'],seller_name=request['seller_name'],seller_tax_no=request['seller_tax_no'],buyer_tax_no=request['buyer_tax_no'],gross_fen=gross,net_fen=net,tax_fen=tax,trade_no=request['trade_no'])
    if invoice_type == 'RED':
        fact.update(original_invoice_no=request['original_invoice_no'], refund_external_key=request['refund_external_key'],
                    invoice_apply_id=data['invoice_apply_id'])
    return fact


def fetch_invoice(db,doc,conn,identity,material,expected):
    request=doc.verification['request']
    data,_=provider.call(identity,material,METHOD,dict(outer_apply_id=request['outer_apply_id'],tax_no=request['seller_tax_no'],product_id=request['product_id']))
    fact=verified_fact(data,request)
    raw=provider.invoice_pdf(data.get('pdf_file_url',''))
    # 下载期间可能停用或换主体，重新取锁，不用旧连接的验签结果落入新主体。
    svc.lock(db)
    conn=db.scalar(select(TransactionConnection).where(TransactionConnection.id==conn.id).with_for_update().execution_options(populate_existing=True))
    svc.active(db,conn)
    if cfg.signature(conn)!=expected:raise ValueError('发票下载期间企业授权变化')
    doc=db.scalar(select(TransactionDocument).where(TransactionDocument.id==doc.id).with_for_update().execution_options(populate_existing=True))
    if doc.state=='ready':return
    from .transaction_rules import resolve
    rows=list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==conn.tenant_id,ExternalTransaction.connection_id==conn.id,ExternalTransaction.transaction_no==request['trade_no'],ExternalTransaction.order_no==request['order_no'],ExternalTransaction.direction=='in',ExternalTransaction.amount_fen==fact['gross_fen']).with_for_update()))
    from .transaction_alipay import classification
    rows=[r for r in rows if classification(r) in {'sale','advance'}]
    if len(rows)>1:raise ValueError('同单收款不唯一，未猜测发票归属')
    old=resolve(db,conn,rows[0]) if rows and fact['invoice_type']=='BLUE' else None
    doc.content=raw;doc.sha256=svc.digest(raw);doc.filename='支付宝正式发票-'+fact['invoice_no']+'.pdf';doc.mime_type='application/pdf';doc.state='ready'
    doc.verification={'request':request,'invoice':fact,'source':'tenant_independent_signed_query','connection_fingerprint':expected}
    doc.updated_at=svc.now();doc.lease_until=None;doc.next_attempt_at=None;doc.message='已使用本销售企业独立授权验签；净额、税额、总额、原交易及官方PDF已核对'
    db.flush()
    if fact['invoice_type']=='RED':return archive_red(db,doc,conn,request,fact)
    for row in rows:apply_to_row(db,doc,row,old)
    db.commit()


def apply_to_row(db,doc,row,old=None):
    """只替换未人工变更的草稿；已过账仅补件，差异另建待复核调整草稿。"""
    from . import transaction_documents as documents
    from .transaction_rules import resolve
    voucher=tenant_get(db,models.Voucher,row.voucher_id) if row.voucher_id else None
    if not voucher:return
    documents.attach(db,doc,row)
    conn=cfg.checked(db,row.connection_id);new=resolve(db,conn,row)
    if voucher.status!='posted':row.voucher_fingerprint='';row.reviewed_at=None
    if new['issues']:
        doc.message='正式发票已归档；企业模板待核，请手工核对收入/预收和税额';return
    signature=lambda entries:sorted((e['account_id'],e['sub_account'],Decimal(e['debit']),Decimal(e['credit'])) for e in entries)
    current=[dict(account_id=e.account_id,sub_account=e.sub_account,debit=e.debit,credit=e.credit) for e in voucher.entries]
    if voucher.status=='draft' and not voucher.workflow_instance_id and old and not old['issues'] and signature(current)==signature(old['entries']):
        from .routers.vouchers import _build_entries
        from .schemas import VoucherCreate
        payload=VoucherCreate(voucher_date=voucher.voucher_date,status='draft',entries=[{k:v for k,v in e.items() if k not in {'account_name','account_code'}} for e in new['entries']])
        voucher.entries.clear();db.flush();_build_entries(db,voucher,payload)
        doc.message='正式发票已附入原草稿，净额/税额及VAT摘要票号已更新，须重新人工复核';return
    if voucher.status!='posted':
        doc.message='正式发票已附入；草稿分录已有人工变更或正在审批，已清除复核，请核票面税额和摘要票号后复核';return
    funds=conn.settings_json['funds_account_id']
    def balances(entries):
        out={}
        for e in entries:
            if e['account_id']==funds:continue
            key=(e['account_id'],e['sub_account']);out[key]=out.get(key,Decimal(0))+Decimal(e['credit'])-Decimal(e['debit'])
        return out
    actual=balances(current);wanted=balances(new['entries']);deltas={k:wanted.get(k,Decimal(0))-actual.get(k,Decimal(0)) for k in set(actual)|set(wanted)}
    if not any(deltas.values()):
        doc.message='已过账凭证仅补官方发票依据；原分录及摘要保持，净税额无差异';return
    if sum(deltas.values())!=0:raise ValueError('发票调整差额不平衡，未修改原凭证')
    from .routers.vouchers import _next_voucher_no,_build_entries
    from .schemas import VoucherCreate
    day=svc.today();number=_next_voucher_no(db,day)
    entries=[dict(account_id=aid,sub_account=sub,summary=('发票 '+doc.verification['invoice']['invoice_no']+'；原凭证 '+voucher.voucher_no+' 净税差异调整')[:180],debit=max(-v,Decimal(0)),credit=max(v,Decimal(0))) for (aid,sub),v in sorted(deltas.items()) if v]
    total=sum(e['debit'] for e in entries)
    payload=VoucherCreate(voucher_date=day,status='draft',entries=entries)
    adjustment=models.Voucher(tenant_id=row.tenant_id,voucher_no=number,voucher_date=day,status='draft',note='正式发票净税额差异，须人工核对归期及复核后按既有审批流程过账',required_attachment_kinds='invoice',total_debit=total,total_credit=total)
    _build_entries(db,adjustment,payload);db.add(adjustment);db.flush()
    db.add(models.VoucherLink(tenant_id=row.tenant_id,source_id=adjustment.id,target_id=voucher.id,relation_type='invoice_adjustment',note='正式发票净额/税额差异；原资金及已过账历史不变'))
    from . import attach_svc
    path=documents.path_for(doc)
    db.add(attach_svc.make_attachment(kind='invoice',original_name=doc.filename,stored_path=path,mime_type=doc.mime_type,size_bytes=len(doc.content),voucher_id=adjustment.id))
    doc.verification={**doc.verification,'adjustment_voucher_id':adjustment.id}
    doc.message='已过账原凭证仅补官方原件；已另生成净税额差异调整草稿，须人工复核归期与税额'


def queue_red(db, row, outer_id, actor):
    from .transaction_refunds import original_number, proposal
    svc.lock(db)
    conn = db.scalar(select(TransactionConnection).where(TransactionConnection.id == row.connection_id,
        TransactionConnection.tenant_id == row.tenant_id).with_for_update().execution_options(populate_existing=True))
    if not conn:
        raise HTTPException(404, '交易连接不存在')
    svc.active(db, conn)
    if row.direction != 'out' or not row.voucher_id or not proposal(db, row, conn):
        raise HTTPException(409, '请先生成已关联原销售的退款草稿')
    docs = list(db.scalars(select(TransactionDocument).where(
        TransactionDocument.tenant_id == row.tenant_id, TransactionDocument.connection_id == conn.id,
        TransactionDocument.kind == 'invoice', TransactionDocument.business_ref == original_number(row,db))))
    blues = [d for d in docs if d.state == 'ready' and d.verification.get('source') == 'tenant_independent_signed_query'
             and d.verification['invoice']['invoice_type'] == 'BLUE' and svc.digest(d.content) == d.sha256]
    if len(blues) != 1:
        raise HTTPException(409, '须先取得唯一的原蓝票及官方文件')
    blue = blues[0]
    req = blue.verification['request']
    if req['order_no'] != row.order_no:
        raise HTTPException(409, '退款订单与蓝票不符')
    for d in docs:
        r = d.verification.get('request', {})
        if r.get('refund_external_key') == row.external_key and d.state in ('ready','queued','awaiting'):
            raise HTTPException(409, '本笔退款已有红票或查询任务')
    key = 'red:' + svc.digest(outer_id)
    if db.scalar(select(TransactionDocument.id).where(TransactionDocument.connection_id == conn.id,
            TransactionDocument.request_key == key)):
        raise HTTPException(409, '此红票申请已登记，请检查原任务')
    request = dict(req, outer_apply_id=outer_id, invoice_type='RED', original_invoice_no=req['invoice_no'],
                   refund_external_key=row.external_key, gross_fen=row.amount_fen, linked_by=actor)
    del request['invoice_no'], request['invoice_apply_id']
    doc = TransactionDocument(tenant_id=row.tenant_id, connection_id=conn.id, kind='invoice',
        period=svc.today().isoformat(), request_key=key, business_ref=blue.business_ref,
        verification={'request':request}, message='财务人员指定退款，等待销售企业独立查询红票')
    db.add(doc)
    db.commit()
    return doc


def archive_red(db, doc, conn, request, fact):
    from .transaction_refunds import proposal, original_number
    from .transaction_documents import attach
    row = db.scalar(select(ExternalTransaction).where(ExternalTransaction.tenant_id == conn.tenant_id,
        ExternalTransaction.connection_id == conn.id, ExternalTransaction.external_key == request['refund_external_key']).with_for_update())
    if not row or not row.voucher_id or original_number(row,db) != doc.business_ref or row.order_no != request['order_no']:
        raise ValueError('退款原单不符')
    for other in db.scalars(select(TransactionDocument).where(TransactionDocument.tenant_id == conn.tenant_id,
            TransactionDocument.kind == 'invoice', TransactionDocument.state == 'ready', TransactionDocument.id != doc.id)):
        old = other.verification.get('invoice', {})
        if old.get('invoice_no') == fact['invoice_no'] or (other.connection_id == conn.id and
                old.get('refund_external_key') == row.external_key):
            raise ValueError('重复红票或退款')
    blues = [d for d in db.scalars(select(TransactionDocument).where(TransactionDocument.connection_id == conn.id,
        TransactionDocument.business_ref == doc.business_ref, TransactionDocument.kind == 'invoice', TransactionDocument.state == 'ready'))
        if d.verification.get('invoice', {}).get('invoice_type') == 'BLUE']
    if len(blues) != 1 or blues[0].verification['invoice']['invoice_no'] != fact['original_invoice_no'] or svc.digest(blues[0].content) != blues[0].sha256:
        raise ValueError('原蓝票缺失或不唯一')
    result = proposal(db, row, conn)
    if not result or result['issues'] or result['review_issues'] or not result['rule_source']=='original_voucher':
        raise ValueError('须核对原凭证、红票净额、税额和累计余额')
    if not attach(db, doc, row):
        raise ValueError('未能附入退款凭证')
    doc.message = '已验签并核对红票与原蓝票、退款净税额及累计余额，退款归属由财务人员指定，仍须人工复核'
    db.commit()
