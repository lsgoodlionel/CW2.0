"""SaaS单一持续服务：已核不含税预收按实际服务天数直线分配，按自然月形成草稿。"""
import calendar
import json
from datetime import date,timedelta
from decimal import Decimal
from pathlib import Path
from fastapi import HTTPException
from sqlalchemy import select,exists
from . import models,transaction_service as svc,transaction_platform as platform,financial_rules as rules
from .transaction_models import ExternalTransaction,TransactionDocument,TransactionStatement
from .payment_models import PaymentOrder,SubscriptionGrant
from .billing_models import PaymentRefund
from .tenant import tenant_get,get_current_tenant
from .intake_account_rules import Evidence

SIGNAL='支付宝订阅分月收入'
VERSION='2026.12.15-saas-monthly-1'
BASIS='企业收入准则第九、十一、十二、四十一条；小企业准则第六十二、六十三条及持续服务按月结算事实：持续服务按进度确认；按服务实际天数直线分摊并按自然月汇总，累计取整吸收分币尾差；不重复结转原已核税额'


def periods(start,end,cents):
    if end<start or (end-start).days>3660 or type(cents) is not int or cents<=0:
        raise ValueError('服务期或净收入总额无效')
    total=(end-start).days+1;cursor=start;previous=0;elapsed=0;out=[]
    while cursor<=end:
        last=min(end,date(cursor.year,cursor.month,calendar.monthrange(cursor.year,cursor.month)[1]))
        days=(last-cursor).days+1;elapsed+=days
        target=(2*cents*elapsed+total)//(2*total)
        out.append(dict(month=cursor.strftime('%Y-%m'),start=cursor.isoformat(),end=last.isoformat(),
            posting_date=date(cursor.year,cursor.month,calendar.monthrange(cursor.year,cursor.month)[1]).isoformat(),
            days=days,amount_fen=target-previous,cumulative_fen=target,remaining_fen=cents-target))
        previous=target;cursor=last+timedelta(days=1)
    return out


def policy(db):
    ev=Evidence('seller','service_fulfilled',(SIGNAL,),())
    chosen=rules.match_approved(db,ev)
    # 不允许多条批准规则或错税号版本退回系统默认。
    approved=list(db.scalars(select(rules.FinancialRule).where(rules.FinancialRule.tenant_id==get_current_tenant(),
        rules.FinancialRule.status=='approved',rules.FinancialRule.signal==SIGNAL)))
    if approved and not chosen:raise ValueError('订阅分月企业规则不唯一或企业身份已变化')
    if not chosen:
        if rules.system_pack_disabled(db,ev):raise ValueError('本企业已停用订阅分月规则，不自动恢复')
        chosen=rules.match_system_preset(db,ev,svc.cfg.company(db),allow_missing_details=True)
    if not chosen:raise ValueError('缺少唯一适配的订阅分月规则或收入科目，请核科目覆盖')
    lines=chosen.lines
    if len(lines)!=2 or {l['side'] for l in lines}!={'debit','credit'}:raise ValueError('分月规则必须为唯一预收借方与收入贷方，不猜多义务拆分')
    accounts=[]
    for line in lines:
        account=db.scalar(select(models.Account).where(models.Account.tenant_id==get_current_tenant(),models.Account.code==line['account_code'],models.Account.is_active.is_(True)))
        if not account:raise ValueError('分月规则科目停用或缺失')
        accounts.append((line,account))
    liability=next(a for l,a in accounts if l['side']=='debit');income=next(a for l,a in accounts if l['side']=='credit')
    if liability.name not in {'预收账款','预收款项','合同负债'} or liability.category!='liability' or liability.direction!='credit' or income.direction!='credit' or svc.reports_cn.report_key(income.name,income.category)!='6001':
        raise ValueError('分月规则须由本企业预收/合同负债转主营业务收入，不含资金或税费结转')
    return chosen,liability,income



def ledger_source(db,row,voucher,liability):
    from .voucher_corrections import has_adjustment
    if has_adjustment(db,voucher.id):raise ValueError('原收款已有关联更正，请财务核定调整后服务期及余额，不按旧原单自动分月')
    from .transaction_alipay import invoice_fact
    originals=list(voucher.entries);entries=[e for e in originals if e.account_id==liability.id]
    if len(entries)!=1 or entries[0].debit or entries[0].credit<=0:raise ValueError('原收款须有唯一预收/合同负债贷方，不重复已有收入')
    adjustments=[]
    for d in db.scalars(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,
        TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='invoice',TransactionDocument.state=='ready',TransactionDocument.business_ref==row.transaction_no)):
        aid=d.verification.get('adjustment_voucher_id')
        if not aid:continue
        adjustment=tenant_get(db,models.Voucher,aid)
        link=db.scalar(select(models.VoucherLink.id).where(models.VoucherLink.tenant_id==row.tenant_id,
            models.VoucherLink.source_id==aid,models.VoucherLink.target_id==voucher.id,models.VoucherLink.relation_type=='invoice_adjustment'))
        if not adjustment or not link or adjustment.status!='posted':raise ValueError('正式发票净税额调整尚未过账，先核原预收及调整草稿')
        if adjustment not in adjustments:adjustments.append(adjustment)
    all_entries=originals+[e for v in adjustments for e in v.entries]
    funds_id=svc.cfg.checked(db,row.connection_id).settings_json.get('funds_account_id')
    cash=[e for e in all_entries if e.account_id==funds_id]
    def vat(e):
        a=svc.account(db,e.account_id)
        return bool(a and svc.reports_cn.report_key(a.name,a.category)=='2221')
    if (len(cash)!=1 or cash[0].credit or cash[0].debit!=Decimal(row.amount_fen)/100 or
        any(e.account_id!=funds_id and e.account_id!=liability.id and not vat(e) for e in all_entries) or
        any(e.account_id==liability.id and e.sub_account!=entries[0].sub_account for e in all_entries)):
        raise ValueError('原收款及净税调整须仅含完整资金、唯一预收净额及对应税额，不含已确认收入或混合业务')
    net=sum((e.credit-e.debit for e in all_entries if e.account_id==liability.id),Decimal(0))*100
    tax=sum((e.credit-e.debit for e in all_entries if vat(e)),Decimal(0))*100
    if net<=0 or tax<0 or net+tax!=row.amount_fen or net!=net.to_integral_value() or tax!=tax.to_integral_value():
        raise ValueError('已记预收净额及税额未与原资金到分平衡')
    company=svc.cfg.company(db)
    stamp=svc.digest([svc.cfg.company_stamp(company),company.accounting_standard,company.taxpayer_kind,
        [(e.voucher_id,e.account_id,e.sub_account,str(e.debit),str(e.credit)) for e in all_entries]])
    return entries[0],all_entries,int(net),int(tax),stamp,[v.id for v in adjustments]


def tax_fact(db,row,entry_stamp):
    from .transaction_alipay import invoice_fact
    fact=invoice_fact(db,row)
    if fact:return {**fact,'tax_basis':'已核正式发票净额/税额'}
    doc=db.scalar(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,
        TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='subscription_tax',
        TransactionDocument.request_key==row.id,TransactionDocument.state=='ready'))
    if (doc and svc.digest(doc.content)==doc.sha256 and doc.verification.get('entry_stamp')==entry_stamp):
        return {**doc.verification['fact'],'tax_basis':'财务确认未开票服务税务口径（非发票事实）','tax_basis_sha256':doc.sha256}
    return None


def confirm_unbilled(db,row,actor,basis):
    from .config import settings
    from . import attach_svc
    info=platform.context(db,row)
    if not info or info['kind']!='payment':raise HTTPException(403,'仅已验证并授权的同名运营企业自身订阅账套可核平台订单税务口径')
    from .transaction_alipay import invoice_fact
    if invoice_fact(db,row):raise HTTPException(409,'已有正式发票净额/税额，请沿用正式依据，不重复核定未开票口径')
    basis=basis.strip()
    if len(basis)<10:raise HTTPException(422,'请填写不少于10字的适用税务或零税额依据')
    voucher=tenant_get(db,models.Voucher,row.voucher_id) if row.voucher_id else None
    if not voucher:raise HTTPException(409,'先核收款预收凭证中的净额与税额')
    _,liability,_=policy(db)
    try:entry,all_entries,net,tax,stamp,adjustments=ledger_source(db,row,voucher,liability)
    except ValueError as exc:raise HTTPException(409,str(exc)) from None
    doc=db.scalar(select(TransactionDocument).where(TransactionDocument.connection_id==row.connection_id,
        TransactionDocument.kind=='subscription_tax',TransactionDocument.request_key==row.id))
    if doc and doc.state=='ready' and doc.verification.get('entry_stamp')==stamp and doc.verification.get('basis')==basis:
        return {'ok':True,'message':'相同未开票核定依据已留存，未重复创建附件'}
    if not doc:
        doc=TransactionDocument(tenant_id=row.tenant_id,connection_id=row.connection_id,kind='subscription_tax',period=row.occurred_at[:10],request_key=row.id,business_ref=row.transaction_no);db.add(doc)
    fact=dict(gross_fen=row.amount_fen,net_fen=net,tax_fen=tax,invoice_no='',unbilled=True)
    record=dict(source='财务核定未开票服务税务口径，不等于免税',basis=basis,actor_id=actor,at=svc.now().isoformat(),fact=fact,
        source_voucher_id=voucher.id,source_transaction_id=row.id,entry_stamp=stamp)
    raw=json.dumps(record,ensure_ascii=False,sort_keys=True,indent=2).encode();sha=svc.digest(raw)
    doc.state='ready';doc.content=raw;doc.sha256=sha;doc.filename='未开票税务依据-'+row.id[:12]+'-'+sha[:8]+'.json';doc.mime_type='application/json'
    doc.verification=record;doc.message='按财务明确核定的原单净额/税额，不因未开票延迟服务收入；档案不充当正式发票'
    root=Path(settings.upload_dir)/'subscription-revenue'/str(row.tenant_id);root.mkdir(parents=True,exist_ok=True,mode=0o700)
    path=root/(sha+'.json');path.write_bytes(raw);path.chmod(0o600)
    db.add(attach_svc.make_attachment(kind='payment_record',original_name=doc.filename,stored_path=path,mime_type='application/json',size_bytes=len(raw),voucher_id=voucher.id))
    if voucher.status=='draft':row.voucher_fingerprint='';row.reviewed_at=None
    db.add(models.OperationLog(tenant_id=row.tenant_id,action_type='voucher',action='未开票订阅税务口径核定',method='POST',path='/api/transaction-feed/subscription/tax',summary='已由财务明确核定原预收净额/税额，单独留存依据，不自动申报或过账',status_code=200))
    db.flush();monthly=generate(db,row);db.commit()
    return {'ok':True,'monthly':monthly,'message':'已保存未开票核定依据；新增当期月度草稿'+str(monthly['created'])+'；原收款须先过账，未发起开票、申报或自动过账'}


def plan(db,row):
    from .transaction_matching import view
    row=view(db,row)
    result=dict(ready=False,issues=[],lines=[],basis=BASIS,version=VERSION)
    try:
        info=platform.context(db,row)
        if not info or info['kind']!='payment':raise ValueError('未取得本运营企业已授权且唯一匹配的平台SaaS订单，不使用其他企业平台数据')
        import re
        if re.search('测试套餐|测试订阅|测试支付|test',info.get('plan_name',''),re.I):
            raise ValueError('测试用途订单须先核真实对外服务与会计归属，不自动确认正式订阅收入')
        if re.search('永久|一次性实施|硬件|按次|按量',info.get('plan_name','')):
            raise ValueError('套餐可能包含非均匀持续服务或独立履约义务，须先核合同及交易价格拆分，不按单一时间计划摊销')
        if info.get('name_conflict'):raise ValueError('下单与发票抬头有冲突，请先核合同客户身份')
        order=db.get(PaymentOrder,info['platform_order_no']);grant=db.get(SubscriptionGrant,order.order_no)
        owner=svc.cfg.company(db)
        if order.tenant_id==row.tenant_id or info['buyer_name'].strip()==owner.name.strip():
            raise ValueError('本企业自购/测试款不证明对外SaaS服务，须核往来/退款归属，不自行确认收入')
        if not grant or order.fulfillment!='applied':raise ValueError('订单权益尚未生效，缺少已核服务期，保留预收不确认收入')
        months=order.plan_snapshot.get('months')
        if type(months) is not int or not 1<=months<=120:raise ValueError('订单快照缺少明确订阅月数')
        start=(order.paid_at+timedelta(hours=8)).date()
        before=grant.before;after=grant.after
        if before.get('plan')==order.plan_code and before.get('expires_at') and before['expires_at']>=start.isoformat() and not order.plan_snapshot.get('replace_confirmed'):
            start=date.fromisoformat(before['expires_at'])+timedelta(days=1)
        from .payment_service import extend
        end=extend(start,months)
        if after.get('plan')!=order.plan_code or after.get('expires_at')!=end.isoformat():raise ValueError('权益快照与服务期推导不一致，请核变更/补偿服务期')
        buyer=db.get(models.Tenant,order.tenant_id)
        if not buyer or not buyer.is_active or buyer.status=='suspended':raise ValueError('客户服务被停用/暂停，须核实际终止期间及未履约余额，不按原计划盲目确认')
        later=list(db.scalars(select(PaymentOrder).join(SubscriptionGrant,SubscriptionGrant.order_no==PaymentOrder.order_no).where(
            PaymentOrder.tenant_id==order.tenant_id,PaymentOrder.order_no!=order.order_no,PaymentOrder.state=='paid',
            PaymentOrder.fulfillment=='applied',PaymentOrder.paid_at>=order.paid_at)))
        if any(o.plan_snapshot.get('replace_confirmed') and (o.paid_at+timedelta(hours=8)).date()<=end for o in later):
            raise ValueError('服务期内有套餐替换/升级/降级，须核合同变更和未履约余额，不重复沿用原计划')
        refunds=list(db.scalars(select(PaymentRefund).where(PaymentRefund.order_no==order.order_no,PaymentRefund.state.notin_(['failed','cancelled','rejected']))))
        if refunds:raise ValueError('原订阅存在退款或退订处理，先核剩余服务义务及红字/收入调整，不继续原计划结转')
        from .transaction_links import siblings
        from .transaction_scenarios import scenario
        if any(r.id!=row.id and r.direction=='out' and scenario(r)['key']=='refund' for r in siblings(db,row)):
            raise ValueError('官方资金已出现本订阅退款，先核退订及剩余服务，不继续原计划确认收入')
        chosen,liability,income=policy(db)
        voucher=tenant_get(db,models.Voucher,row.voucher_id) if row.voucher_id else None
        if not voucher:raise ValueError('请先生成收款预收草稿，不能直接把到账确认为收入')
        entry,all_entries,net,tax,entry_stamp,adjustments=ledger_source(db,row,voucher,liability)
        result.update(tax_confirmation_allowed=True,recorded_net_fen=net,recorded_tax_fen=tax)
        fact=tax_fact(db,row,entry_stamp)
        result['has_tax_fact']=bool(fact)
        if fact and fact.get('buyer_tax_no') and fact.get('buyer_tax_no')==owner.tax_number.strip().upper():
            raise ValueError('发票购销税号为本企业，须核自购/测试及更正，不能自动确认为对外收入')
        if not fact:raise ValueError('服务收入不能等开票才确认；当前缺已核不含税口径，请核原收款净额/税额后确认未开票税务依据，或关联正式发票；不能把未开票当免税')
        if net!=fact.get('net_fen') or tax!=fact.get('tax_fen') or fact.get('gross_fen')!=row.amount_fen:
            raise ValueError('原预收/净税调整与已核服务价款不一致，请核调整草稿是否已过账')
        from .transaction_documents import matches
        official=[d for d in db.scalars(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,
            TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='official_bill',TransactionDocument.state=='ready'))
            if svc.digest(d.content)==d.sha256 and matches(d,row)]
        if not official:raise ValueError('官方资金账单尚未按完整流水号核对关联，待账单到达再结转收入')
        statement=tenant_get(db,TransactionStatement,row.statement_id)
        if not statement or not statement.verification.get('signature_verified') or svc.digest(statement.content)!=statement.sha256 or row.issues:
            raise ValueError('原资金账单未核验、存在冲突或内容变化')
        # 同明细存在未归属的手工结转时不能再按原金额生成第二遍收入。
        e=models.VoucherEntry
        managed_month=exists(select(TransactionDocument.id).where(TransactionDocument.tenant_id==row.tenant_id,
            TransactionDocument.kind=='subscription_revenue',TransactionDocument.verification['voucher_id'].as_integer()==e.voucher_id)).correlate(e)
        invoice_adjustment=exists(select(TransactionDocument.id).where(TransactionDocument.tenant_id==row.tenant_id,
            TransactionDocument.kind=='invoice',TransactionDocument.verification['adjustment_voucher_id'].as_integer()==e.voucher_id)).correlate(e)
        other_refund=exists(select(ExternalTransaction.id).where(ExternalTransaction.tenant_id==row.tenant_id,
            ExternalTransaction.connection_id==row.connection_id,ExternalTransaction.voucher_id==e.voucher_id,
            ExternalTransaction.direction=='out',ExternalTransaction.kind.in_(['退款','退费','退订退款']),
            ExternalTransaction.order_no!='',ExternalTransaction.order_no!=order.order_no)).correlate(e)
        unknown=db.scalar(select(e.id).join(models.Voucher,models.Voucher.id==e.voucher_id).where(
            e.tenant_id==row.tenant_id,e.account_id==liability.id,e.sub_account==entry.sub_account,e.debit>0,
            models.Voucher.status=='posted',models.Voucher.voucher_date>=voucher.voucher_date,
            ~managed_month,~invoice_adjustment,~other_refund).limit(1))
        if unknown:raise ValueError('同预收明细有未归属本计划的手工结转，请核合同/订单和已确认金额，防止重复确认收入')
        details=periods(start,end,int(net))
        source=dict(transaction_id=row.id,alipay_trade_no=row.transaction_no,seller_name=owner.name,source_voucher_id=voucher.id,source_voucher_date=voucher.voucher_date.isoformat(),platform_order=order.order_no,
            official_statement_sha256=statement.sha256,official_bill_hashes=sorted({d.sha256 for d in official}),service_start=start.isoformat(),service_end=end.isoformat(),
            invoice_no=fact.get('invoice_no',''),net_fen=net,vat_fen=tax,tax_basis=fact['tax_basis'],tax_basis_sha256=fact.get('tax_basis_sha256',''),adjustment_voucher_ids=adjustments,
            liability_id=liability.id,income_id=income.id,sub_account=entry.sub_account,
            source_entries=[(e.account_id,e.sub_account,str(e.debit),str(e.credit)) for e in all_entries],
            rule_version=str(chosen.version) if isinstance(chosen,rules.FinancialRule) else chosen.pack_version)
        stamp=svc.digest(source)
        documents={d.period:d for d in db.scalars(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,
            TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='subscription_revenue',TransactionDocument.request_key.startswith(row.id+':')))}
        for line in details:
            doc=documents.get(line['month']);line.update(voucher_id=doc.verification.get('voucher_id') if doc else None,
                cancelled=bool(doc and doc.state=='cancelled'),reviewed=bool(doc and doc.state=='ready' and doc.verification.get('source_stamp')==stamp and doc.verification.get('reviewed_stamp')),due=line['posting_date']<=svc.today().isoformat())
        result.update(ready=True,lines=details,source=source,stamp=stamp,buyer=info['buyer_name'],liability_name=liability.name,
            income_name=income.name,source_status=voucher.status,rule_name=chosen.name,rule_href='/financial-rules?tab=catalog&q='+SIGNAL)
    except (ValueError,HTTPException,KeyError,TypeError) as exc:
        result['issues']=[str(exc.detail) if isinstance(exc,HTTPException) else str(exc)]
    return result


def generate(db,row):
    result=plan(db,row)
    if not result['ready']:return dict(created=0,issues=result['issues'])
    if result['source_status']!='posted':return dict(created=0,issues=[],waiting='原收款预收草稿待复核过账；已计算服务期计划，不提前建立当期收入')
    from .routers.vouchers import _next_voucher_no,_build_entries
    from . import schemas,attach_svc
    from .config import settings
    created=0
    for line in result['lines']:
        if line['voucher_id'] or line['cancelled'] or not line['amount_fen'] or not line['due']:continue
        source=result['source'];amount=format(Decimal(line['amount_fen'])/100,'.2f')
        summary=f"SaaS订阅{line['month']}履约收入 {result['buyer'][:45]} 订单{source['platform_order']} 支付宝{row.transaction_no}"[:180]
        entries=[dict(account_id=source['liability_id'],sub_account=source['sub_account'],summary=summary,debit=amount,credit='0.00'),
            dict(account_id=source['income_id'],sub_account='',summary=summary,debit='0.00',credit=amount)]
        payload=schemas.VoucherCreate(voucher_date=date.fromisoformat(line['posting_date']),note=summary+'；按月草稿，须月末及人工复核后过账',status='draft',required_attachment_kinds=['payment_record'],entries=entries)
        from .voucher_revision import effective
        parent = tenant_get(db,models.Voucher,row.voucher_id)
        voucher=models.Voucher(tenant_id=row.tenant_id,customer_id=effective(db,parent)['customer_id'],
            voucher_no=_next_voucher_no(db,payload.voucher_date),voucher_date=payload.voucher_date,note=payload.note,status='draft',
            required_attachment_kinds='payment_record',total_debit=Decimal(amount),total_credit=Decimal(amount))
        _build_entries(db,voucher,payload);db.add(voucher);db.flush()
        proof=dict(version=VERSION,basis=BASIS,source=source,period=line,formula='累计目标=四舍五入(净收入分×累计已服务天数÷总服务天数)，本月=本期累计−上期累计',source_stamp=result['stamp'])
        raw=json.dumps(proof,ensure_ascii=False,sort_keys=True,indent=2).encode();sha=svc.digest(raw)
        doc=TransactionDocument(tenant_id=row.tenant_id,connection_id=row.connection_id,kind='subscription_revenue',period=line['month'],
            request_key=row.id+':'+line['month'],business_ref=str(voucher.id),state='ready',content=raw,sha256=sha,
            filename='订阅分月收入依据-'+str(voucher.id)+'.json',mime_type='application/json',
            verification=dict(voucher_id=voucher.id,source_voucher_id=row.voucher_id,source_transaction_id=row.id,source_stamp=result['stamp'],reviewed_stamp=''),
            message='服务期自动分月草稿；未来月份、原收款未过账或未复核均禁止过账')
        db.add(doc)
        root=Path(settings.upload_dir)/'subscription-revenue'/str(row.tenant_id);root.mkdir(parents=True,exist_ok=True,mode=0o700)
        path=root/(sha+'.json');path.write_bytes(raw);path.chmod(0o600)
        db.add(attach_svc.make_attachment(kind='payment_record',original_name=doc.filename,stored_path=path,mime_type='application/json',size_bytes=len(raw),voucher_id=voucher.id))
        db.add(models.VoucherLink(tenant_id=row.tenant_id,source_id=row.voucher_id,target_id=voucher.id,relation_type='write_off',note='SaaS按服务期分月履约结转；非新增收款，不重复资金/税额'))
        created+=1;db.flush()
    if created:
        db.add(models.OperationLog(tenant_id=row.tenant_id,action_type='voucher',action='SaaS按月收入草稿',method='POST',path='/api/transaction-feed/subscription',summary=f'按已核服务期建立{created}张月度净收入草稿；不新增资金、不重复税额、不自动过账',status_code=200))
    return dict(created=created,issues=[])


def evidence_document(db,voucher):
    return db.scalar(select(TransactionDocument).where(TransactionDocument.tenant_id==voucher.tenant_id,
        TransactionDocument.kind=='subscription_revenue',TransactionDocument.business_ref==str(voucher.id)))


def checked(db,voucher,doc,payload=None,*,revalidating=False):
    row=tenant_get(db,ExternalTransaction,doc.verification.get('source_transaction_id'))
    if not row:raise HTTPException(409,'订阅分月来源不存在或不属于当前企业')
    result=plan(db,row)
    if not result['ready']:raise HTTPException(409,'；'.join(result['issues']))
    line=next((v for v in result['lines'] if v['month']==doc.period),None)
    if not line or not line['amount_fen']:raise HTTPException(409,'分月期次/金额不在当前已核计划内')
    if result['source_status']!='posted':raise HTTPException(409,'原收款预收凭证须先复核过账，不将未生效原单结转收入')
    if not line['due']:raise HTTPException(409,'服务月份尚未结束，禁止提前确认本月或未来月份收入')
    source=payload or voucher
    parent=tenant_get(db,models.Voucher,row.voucher_id)
    if parent.voucher_date>date.fromisoformat(line['posting_date']):raise HTTPException(409,'原预收记账晚于本期收入，请核跨期调整，不能倒挂结转')
    from .voucher_revision import effective
    if source.customer_id!=effective(db,parent)['customer_id']:raise HTTPException(409,'月度凭证往来须与原收款合同客户一致')
    if str(source.voucher_date)!=line['posting_date']:raise HTTPException(409,'分月凭证日期须为对应服务月末')
    expected=sorted([(result['source']['liability_id'],result['source']['sub_account'],Decimal(line['amount_fen'])/100,Decimal(0)),
        (result['source']['income_id'],'',Decimal(0),Decimal(line['amount_fen'])/100)])
    actual=sorted((e.account_id,e.sub_account,Decimal(e.debit),Decimal(e.credit)) for e in source.entries)
    if actual!=expected:raise HTTPException(409,'分月分录、净额或预收明细与服务计划不符')
    if svc.digest(doc.content)!=doc.sha256:raise HTTPException(409,'分月计算依据内容变化')
    try:
        archive=json.loads(doc.content)
        if not isinstance(archive,dict) or not isinstance(archive.get('source'),dict):raise ValueError()
    except (ValueError,TypeError):raise HTTPException(409,'分月计算依据格式无效') from None
    if any(archive['source'].get(k)!=result['source'].get(k) for k in ('platform_order','service_start','service_end','net_fen','vat_fen','official_statement_sha256')):
        raise HTTPException(409,'原归档服务期、净额、税额或账单与当前依据不一致，请核订阅变更/退款调整')
    if not revalidating and doc.state!='paused' and doc.verification.get('source_stamp')!=result['stamp']:
        raise HTTPException(409,'原收款分录或分月规则发生变化，请先核原计划，不静默改写月度收入')
    files=[]
    for a in db.scalars(select(models.Attachment).where(models.Attachment.tenant_id==voucher.tenant_id,models.Attachment.voucher_id==voucher.id)):
        path=Path(a.stored_path)
        if not path.is_file():raise HTTPException(409,'分月依据附件缺失')
        files.append(svc.digest(path.read_bytes()))
    if doc.sha256 not in files:raise HTTPException(409,'分月原计算依据未附入当前凭证')
    return svc.digest([result['stamp'],doc.sha256,sorted(files),actual,str(source.voucher_date),source.note,source.customer_id,source.voucher_no]),result


def review(db,voucher,actor_id):
    if voucher.status!='draft' or voucher.workflow_instance_id:raise HTTPException(409,'仅未提交审批的分月草稿可复核')
    doc=evidence_document(db,voucher)
    if not doc:raise HTTPException(404,'未找到本企业分月依据')
    stamp,result=checked(db,voucher,doc,revalidating=True)
    if doc.verification.get('source_stamp')!=result['stamp'] or doc.state=='paused':
        from . import attach_svc
        from .config import settings
        proof=dict(source=result['source'],original_archive_sha256=doc.sha256,reviewer_id=actor_id,at=svc.now().isoformat(),
            note='原金融金额及服务期不变，追加最新票面/财务核定依据供本期复核，不覆盖历史附件')
        raw=json.dumps(proof,ensure_ascii=False,sort_keys=True,indent=2).encode();sha=svc.digest(raw)
        root=Path(settings.upload_dir)/'subscription-revenue'/str(voucher.tenant_id);root.mkdir(parents=True,exist_ok=True,mode=0o700)
        path=root/(sha+'.json');path.write_bytes(raw);path.chmod(0o600)
        db.add(attach_svc.make_attachment(kind='payment_record',original_name='订阅分月复核补充-'+sha[:12]+'.json',stored_path=path,mime_type='application/json',size_bytes=len(raw),voucher_id=voucher.id))
        db.flush()
        stamp,_=checked(db,voucher,doc,revalidating=True)
    doc.state='ready';doc.verification={**doc.verification,'source_stamp':result['stamp'],'reviewed_stamp':stamp,
        'reviewer_id':actor_id,'reviewed_at':svc.now().isoformat()};db.commit()
    return {'ok':True,'message':'已核当月服务、原预收净额及依据；仍须按凭证审批/过账流程完成'}


def ensure_postable(db,voucher,payload=None):
    doc=evidence_document(db,voucher)
    if not doc:return
    stamp,_=checked(db,voucher,doc,payload)
    if doc.state!='ready' or not doc.verification.get('reviewed_stamp') or doc.verification['reviewed_stamp']!=stamp:
        raise HTTPException(409,'订阅分月草稿须在交易页按期复核，来源/服务期/分录变化须重新核对')



def on_delete(db,voucher):
    doc=evidence_document(db,voucher)
    related=db.scalar(select(TransactionDocument.id).where(TransactionDocument.tenant_id==voucher.tenant_id,
        TransactionDocument.kind=='subscription_revenue',TransactionDocument.verification['source_voucher_id'].as_integer()==voucher.id).limit(1))
    if related or (doc and voucher.status!='draft'):
        raise HTTPException(409,'该凭证为订阅已核来源或已入账月度收入，请核原单及红字调整，不能直接删除')
    if doc:
        doc.state='cancelled';doc.business_ref=''
        doc.verification={**doc.verification,'cancelled_voucher_id':voucher.id,'voucher_id':None,'reviewed_stamp':'','cancelled_at':svc.now().isoformat()}
        doc.message='本人删除月度草稿，保留计算依据及取消标记，不自动重建；后续需财务核调整'
        db.flush()


def scan(db,conn):
    """完整worker每日分批核本运营企业已过账来源；每批100，不调用网关、不自动过账。"""
    if not conn.auto_draft or not platform.owner_configs(db,conn):return
    svc.lock(db);db.scalar(select(models.Tenant).where(models.Tenant.id==conn.tenant_id).with_for_update())
    day=svc.today().isoformat()
    marker=db.scalar(select(TransactionDocument).where(TransactionDocument.connection_id==conn.id,
        TransactionDocument.kind=='subscription_scan',TransactionDocument.request_key==day).with_for_update())
    if marker and marker.state=='completed':return
    if marker is None:
        marker=TransactionDocument(tenant_id=conn.tenant_id,connection_id=conn.id,kind='subscription_scan',period=day,request_key=day,state='processing',message='本企业服务期月度草稿例行检查，不请求外部接口')
        db.add(marker);db.flush()
    cursor=marker.verification.get('cursor',0)
    rows=list(db.scalars(select(ExternalTransaction).join(models.Voucher,models.Voucher.id==ExternalTransaction.voucher_id).where(
        ExternalTransaction.tenant_id==conn.tenant_id,ExternalTransaction.connection_id==conn.id,ExternalTransaction.direction=='in',
        models.Voucher.status=='posted',models.Voucher.id>cursor).order_by(models.Voucher.id).limit(100)))
    for row in rows:generate(db,row)
    marker.verification={'cursor':rows[-1].voucher_id if rows else cursor}
    marker.state='completed' if len(rows)<100 else 'processing';marker.updated_at=svc.now()
    db.commit()



def protect_source_update(db,voucher,payload):
    related=db.scalar(select(TransactionDocument.id).where(TransactionDocument.tenant_id==voucher.tenant_id,
        TransactionDocument.kind=='subscription_revenue',TransactionDocument.verification['source_voucher_id'].as_integer()==voucher.id).limit(1))
    if not related:return
    signature=lambda entries:sorted((e.account_id,e.sub_account,Decimal(e.debit),Decimal(e.credit)) for e in entries)
    if (signature(voucher.entries)!=signature(payload.entries) or voucher.voucher_date!=payload.voucher_date
            or voucher.customer_id!=payload.customer_id or voucher.status!=payload.status):
        raise HTTPException(409,'原收款已关联分月收入，不能直接改科目金额、客户或日期状态；请核原单及红字/跨期调整，不覆盖历史')
