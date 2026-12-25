"""已验签资金记录→租户规则→可追溯待复核草稿；不自动过账。"""
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from sqlalchemy import select
from fastapi import HTTPException
from . import models, schemas, subscription, reports_cn, payment_providers as gateway
from . import transaction_config as cfg, transaction_provider as provider, transaction_parsing as parsing
from .transaction_models import TransactionConnection,TransactionRun,TransactionStatement,ExternalTransaction
from .tenant import get_current_tenant,tenant_get

def now():return datetime.now(timezone.utc).replace(tzinfo=None)
def today():return (now()+timedelta(hours=8)).date()
def digest(value):return hashlib.sha256(value if isinstance(value,bytes) else json.dumps(value,ensure_ascii=False,sort_keys=True,default=str).encode()).hexdigest()

def lock(db):
    if db.get_bind().dialect.name=='sqlite':
        c=db.connection()
        if not c.connection.driver_connection.in_transaction:c.exec_driver_sql('BEGIN IMMEDIATE')

def active(db,conn):
    tenant=db.get(models.Tenant,conn.tenant_id)
    if not tenant or subscription.usable_reason(tenant):raise HTTPException(409,'当前企业已停用或订阅不可用，自动交易处理已暂停')
    if not conn.enabled or conn.provider!='alipay':raise HTTPException(409,'交易连接未启用')
    if cfg.company_stamp(cfg.company(db))!=conn.company_fingerprint:raise HTTPException(409,'企业名称或税号已变化，请重新核对账户归属并验证连接')
    from . import alipay_merchant as merchant
    if merchant.managed(conn):
        grant,app=merchant.bound_grant(db,conn)
        if conn.verified_fingerprint!=cfg.signature(conn):raise HTTPException(409,'交易连接验证已失效，请重新扫码')
        identity,material=merchant.app_credentials(db,app)
        identity.merchant_id=grant.merchant_id
        identity.app_auth_token=None
        return identity,material
    material=cfg.unseal(conn);identity=cfg.identity(conn,material)
    if not identity.validation['ready'] or conn.verified_fingerprint!=cfg.signature(conn):raise HTTPException(409,'交易材料或接口验证已失效，请重新验证')
    return identity,material

def test(db,conn,day):
    if conn.provider!='alipay':raise HTTPException(409,'微信/银行仅预设，尚不能进行真实接口验证')
    from . import alipay_merchant as merchant
    if merchant.managed(conn):raise HTTPException(409,'扫码授权状态在企业支付宝设置中核对')
    material=cfg.unseal(conn);identity=cfg.identity(conn,material)
    if not identity.validation['ready']:raise HTTPException(409,'材料校验尚未通过，请补齐后测试')
    try:
        method='alipay.data.bill.accountlog.query' if conn.settings_json['sync_mode']=='accountlog' else 'alipay.data.dataservice.bill.downloadurl.query'
        biz=dict(start_time=day+' 00:00:00',end_time=day+' 23:59:59',page_no='1',page_size='1',bill_user_id=identity.merchant_id) if method.endswith('accountlog.query') else dict(bill_type='signcustomer',bill_date=day)
        result,_=provider.call(identity,material,method,biz)
        message='真实账务接口响应验签通过；连接测试不导入流水、不生成凭证'
    except provider.NoBill:
        message='真实接口已验签响应：所选期间无账单；不等于同步失败，未生成虚构记录'
    except (gateway.PaymentError,ValueError) as exc:
        conn.validation=dict(ok=False,message=str(exc),at=now().isoformat());conn.verified_fingerprint='';conn.enabled=False;db.commit();return conn.validation
    conn.validation=dict(ok=True,message=message,at=now().isoformat());conn.verified_fingerprint=cfg.signature(conn);db.commit();return conn.validation

def ingest(db,conn,run,raw,rows,filename,mime,verified,*,source='statement'):
    if source in {parsing.ALIPAY_ACCOUNTLOG,parsing.ALIPAY_BILL} and (not verified or conn.provider!='alipay'):
        raise ValueError('支付宝有符号账务协议仅适用于已验签的支付宝账务接口')
    if len(raw)>parsing.MAX_FILE:raise ValueError('原始资金响应或账单超过8MB，未导入部分记录；请缩小查询期间或拆分原始账单')
    sha=digest(raw)
    items=[parsing.normalized(row,source=source,row_index=i,digest=sha) for i,row in enumerate(rows)]
    if len(items)>parsing.MAX_ROWS:raise ValueError('交易明细超限')
    # 全部格式先校验，异常文件不会留下半份账单/部分流水。
    statement=TransactionStatement(tenant_id=conn.tenant_id,connection_id=conn.id,run_id=run.id,sha256=sha,content=raw,filename=filename,mime_type=mime,
        verification={'signature_verified':verified,'app_id':conn.settings_json['app_id'],'merchant_hash':digest(conn.settings_json['merchant_id']),'received_at':now().isoformat(),'connection_revision':conn.revision})
    db.add(statement);db.flush()
    for item in items:
        old=db.scalar(select(ExternalTransaction).where(ExternalTransaction.tenant_id==conn.tenant_id,ExternalTransaction.connection_id==conn.id,ExternalTransaction.external_key==item['external_key']).with_for_update())
        if old:
            same=all(getattr(old,k)==item[k] for k in ('amount_fen','direction','occurred_at','currency'))
            if not same:
                old.issues=list(dict.fromkeys([*old.issues,'同一资金流水号的金额、方向、时间或币种与已留存记录冲突；原值保留，请核对原账单']))
                old.voucher_fingerprint='';old.reviewed_at=None;run.exceptions+=1
            run.duplicate+=1;continue
        if not verified:item['issues'].append('人工文件尚未取得接口验签来源证明，需人工核原件后处理')
        item['issues']=list(dict.fromkeys(item['issues']))
        row=ExternalTransaction(tenant_id=conn.tenant_id,connection_id=conn.id,statement_id=statement.id,**item)
        db.add(row);run.imported+=1
        if row.issues:run.exceptions+=1
    return statement

def sync(db,conn,day):
    date.fromisoformat(day)
    if date.fromisoformat(day)>today():raise HTTPException(422,'不能同步未来日期')
    identity,material=active(db,conn)
    lock(db)
    conn=db.scalar(select(TransactionConnection).where(TransactionConnection.id==conn.id).with_for_update().execution_options(populate_existing=True))
    if conn.lease_until and conn.lease_until>now():raise HTTPException(409,'该连接正在同步，请查看任务记录；不要重复提交')
    identity,material=active(db,conn)
    for interrupted in db.scalars(select(TransactionRun).where(TransactionRun.connection_id==conn.id,TransactionRun.status=='running',TransactionRun.created_at<now()-timedelta(minutes=5))):
        interrupted.status='interrupted';interrupted.message='上次任务中断，未导入半份账单；现按唯一流水编号安全续办'
    conn.lease_until=now()+timedelta(minutes=5)
    run=TransactionRun(tenant_id=conn.tenant_id,connection_id=conn.id,source='api',period=day,created_at=now());db.add(run);db.commit()
    from . import alipay_merchant as merchant
    try:
        if conn.settings_json['sync_mode']=='bill' and date.fromisoformat(day)>=today():
            raise provider.BillNotReady('支付宝不支持下载当日资金账单；请求已保留，次日北京时间09:30后自动续办。当前平台付款/退款提示不是官方资金流水')
        if merchant.managed(conn):
            lock(db)
            conn=db.scalar(select(TransactionConnection).where(TransactionConnection.id==conn.id).with_for_update().execution_options(populate_existing=True))
            active(db,conn)
            identity,material=merchant.verified_credentials(db,conn)
            db.commit()
        if conn.settings_json['sync_mode']=='accountlog':
            rows,raw=provider.account_logs(identity,material,day);filename='alipay-accountlog-'+day+'.json';mime='application/json'
        else:
            raw=provider.bill(identity,material,day)
            rows=parsing.statement_rows(raw,identity.merchant_id,allow_empty=True)
            filename='alipay-funds-'+day+'.zip';mime='application/zip'
        if merchant.managed(conn):
            lock(db)
            conn=db.scalar(select(TransactionConnection).where(TransactionConnection.id==conn.id).with_for_update().execution_options(populate_existing=True))
            active(db,conn)
        if not rows:run.status='no_data';run.message='接口验签成功，当前日期无资金流水；未生成空凭证'
        else:
            source=parsing.ALIPAY_ACCOUNTLOG if conn.settings_json['sync_mode']=='accountlog' else parsing.ALIPAY_BILL
            ingest(db,conn,run,raw,rows,filename,mime,True,source=source)
            from . import transaction_documents as documents
            doc=documents.queue_bill(db,conn,day,run.id)
            if conn.settings_json['sync_mode']=='bill':documents.finish_bill(db,doc,raw)
            run.status='completed';run.message='原账单已留存，资金流水已按唯一编号去重'
        from . import transaction_platform
        for existing in db.scalars(select(ExternalTransaction).where(ExternalTransaction.connection_id==conn.id,
            ExternalTransaction.tenant_id==conn.tenant_id,ExternalTransaction.occurred_at.startswith(day),
            ExternalTransaction.state=='draft',ExternalTransaction.voucher_id.is_not(None)).limit(100)):
            transaction_platform.supplement(db,existing)
        conn.last_sync_at=now();conn.lease_until=None;run.finished_at=now();db.commit()
    except provider.BillNotReady as exc:
        run.status='awaiting_bill';run.message=str(exc);run.finished_at=now();conn.lease_until=None;db.commit()
    except provider.NoBill as exc:
        run.status='no_data';run.message=str(exc);run.finished_at=now();conn.lease_until=None;conn.last_sync_at=now();db.commit()
    except Exception as exc:
        db.rollback();run=db.get(TransactionRun,run.id);conn=db.get(TransactionConnection,conn.id)
        if isinstance(exc,merchant.GrantRejected):
            lock(db)
            conn=db.scalar(select(TransactionConnection).where(TransactionConnection.id==conn.id).with_for_update().execution_options(populate_existing=True))
            grant=merchant.grant_for(db,conn.tenant_id)
            if grant and grant.status=='active':merchant.pause(db,grant,conn,exc.status,str(exc))
        run.status='failed';run.message=str(exc.detail) if isinstance(exc,HTTPException) else str(exc) if isinstance(exc,(ValueError,gateway.PaymentError)) else '同步未完成，已回滚该次明细，请核对接口/文件后重试'
        run.finished_at=now();conn.lease_until=None;db.commit()
    if run.status=='completed' and conn.auto_draft:
        ids=list(db.scalars(select(ExternalTransaction.id).where(ExternalTransaction.connection_id==conn.id,ExternalTransaction.voucher_id.is_(None),ExternalTransaction.state=='pending').limit(100)))
        if ids:
            try:
                results=generate(db,ids)
                run=db.get(TransactionRun,run.id)
                run.message=f"原账单及资金已留存；按企业财务模板新增草稿{sum(r['status']=='draft' for r in results)}，待补证{sum(r['status']=='needs_review' for r in results)}；草稿须复核，暂记归属未核实不能过账"
                db.commit()
            except (HTTPException,ValueError):db.rollback();run=db.get(TransactionRun,run.id);run.message='原账单及资金已导入，自动草稿未完成；请在交易核对页查看配置、原件和规则例外';db.commit()
    return run

def associations(db,row):
    from .intake_models import IntakeDocument
    from .intake_grouping import field
    keys={row.transaction_no,row.order_no}-{''}
    if not keys:return []
    out=[]
    for doc in db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id==row.tenant_id).order_by(IntakeDocument.id.desc()).limit(3000)):
        matches=keys & {field(doc,'transaction_no'),field(doc,'order_no'),field(doc,'receipt_no')}
        if matches:out.append({'document_id':doc.id,'voucher_id':doc.voucher_id,'reason':'完整交易号/商户订单号一致；仍需核资金分录，不能仅按金额关联'})
        if len(out)>=20:break
    return out

def account(db,ident):
    a=tenant_get(db,models.Account,ident) if ident else None
    return a if a and a.is_active else None

def proposal(db,row,*,allow_deleted=False):
    from .transaction_matching import view,evidence
    row=view(db,row)
    conn=cfg.checked(db,row.connection_id)
    from . import transaction_platform
    platform_context=transaction_platform.context(db,row,conn)
    issues=[*row.issues,*getattr(row,'_matching_issues',[])]
    if row.voucher_id:
        from .transaction_rules import resolve
        policy=resolve(db,conn,row)
        voucher=tenant_get(db,models.Voucher,row.voucher_id)
        from .transaction_scenarios import scenario as detect_scenario,refund_proposal as generic_refund
        matching=evidence(row,row,voucher)
        if detect_scenario(row)['key']=='refund':
            from .transaction_refunds import proposal as match_refund
            refund_match=match_refund(db,row,conn)
            if refund_match is None:refund_match=generic_refund(db,row,conn)
            matching=(refund_match or {}).get('matching') or evidence(row)
            if refund_match:policy={**policy,**refund_match}
        entries=[]
        if voucher:
            for e in voucher.entries:
                a=account(db,e.account_id)
                entries.append(dict(account_id=e.account_id,account_name=a.name if a else '科目已失效',account_code=a.code if a else '',sub_account=e.sub_account,summary=e.summary,debit=str(e.debit),credit=str(e.credit)))
        return dict(transaction_id=row.id,ready=False,issues=[*issues,*policy.get('issues',[]),'已关联凭证，不再重复生成'],voucher_id=row.voucher_id,entries=entries,platform_context=platform_context,matching=matching,
            warnings=policy['warnings'],review_issues=policy.get('review_issues',[]),provisional=policy['provisional'],sales_confirmation_required=policy.get('sales_confirmation_required',False),rule_source=policy['rule_source'],rule_name=policy['rule_name'],rule_version=policy['rule_version'],rule_href=policy['rule_href'],
            basis='以下展示已保存凭证的当前分录；企业模板版本或分录变更后须重新复核，不重复生成')
    if row.state!='pending' and not allow_deleted:issues.append('该记录已有处理历史，不自动重新生成；请核对删除或人工处置记录')
    if conn.company_fingerprint!=cfg.company_stamp(cfg.company(db)):issues.append('企业身份已变化，请重新验证连接')
    funds=account(db,conn.settings_json.get('funds_account_id'))
    if not funds:issues.append('缺少本企业支付宝余额会计科目或科目已停用')
    from .transaction_scenarios import scenario,refund_proposal
    predicted=scenario(row)
    from .transaction_alipay import classification
    business=classification(row,db)
    if business:predicted=dict(key=business,name='支付宝订阅预收' if business=='advance' else '支付宝销售收款（履约/税务待复核）',require='服务期间、是否本期履约、适用税率及发票/未开票处理',basis='统一支付宝规则自动预填，确认事实后复核，不按到账直接过账')
    from .transaction_refunds import proposal as detailed_refund
    detailed=detailed_refund(db,row,conn)
    refund=detailed if detailed is not None else refund_proposal(db,row,conn)
    from .transaction_rules import resolve
    resolved=resolve(db,conn,row)
    rules=[]
    if detailed is not None:
        issues.extend(detailed['issues']);resolved={**resolved,**detailed}
    elif refund is not None:
        issues.extend(refund['issues'])
        if not refund['issues']:
            rules=[refund['rule']]
            resolved=dict(resolved,issues=[],entries=[],provisional=False,rule_source='original_voucher',warnings=[])
    else:
        issues.extend(resolved['issues'])
        if resolved.get('legacy_rule'):rules=[resolved['legacy_rule']]
    other=account(db,rules[0].get('account_id')) if len(rules)==1 else None
    if len(rules)==1 and not other:issues.append('规则对应科目缺失、停用或不属于本企业')
    if funds and other and funds.id==other.id:issues.append('资金科目与对方科目不能相同')
    related=associations(db,row)
    if classification(row,db) is not None and any(v['voucher_id'] for v in related):issues.append('存在相同交易/订单号的已制证原件；请先核对已有凭证，避免重复记账')
    entries=[]
    if not issues:
        if rules:
            r=rules[0];n=format(Decimal(row.amount_fen)/100,'.2f')
            summary=(('支付宝收款：' if row.direction=='in' else '支付宝付款：')+(row.description or row.kind))[:180]
            for a,sub,debit in [(funds,conn.settings_json.get('funds_sub_account',''),row.direction=='in'),(other,r.get('sub_account',''),row.direction!='in')]:
                entries.append(dict(account_id=a.id,account_name=a.name,account_code=a.code,sub_account=sub,summary=summary,debit=n if debit else '0.00',credit='0.00' if debit else n))
        else:entries=resolved['entries']
    if business=='advance' and any((a:=account(db,e['account_id'])) and a.category=='profit' and Decimal(e['credit'])>0 for e in entries):
        issues.append('SaaS订阅收款须先记预收/合同负债，不能按收款当天确认收入；请调整该企业例外模板')
        entries=[]
    if conn.provider=='alipay':
        for entry in entries:entry['summary']=transaction_platform.summary(platform_context,row)
    return dict(transaction_id=row.id,ready=not issues,issues=issues,entries=entries,associations=related,platform_context=platform_context,matching=(refund or {}).get('matching') or evidence(row),
        scenario=predicted,warnings=resolved['warnings'],review_issues=resolved.get('review_issues',[]),provisional=resolved['provisional'],sales_confirmation_required=resolved.get('sales_confirmation_required',False),
        rule_source=resolved['rule_source'],rule_name=resolved['rule_name'],rule_version=resolved['rule_version'],rule_href=resolved['rule_href'],
        voucher_date=row.occurred_at[:10],basis=(refund or {}).get('basis') or resolved.get('basis') or '本企业交易例外；不推断税额、履约或跨期')

def row_out(row):return {k:getattr(row,k) for k in ('id','connection_id','transaction_no','order_no','occurred_at','direction','amount_fen','currency','kind','description','counterparty','issues','state','voucher_id','reviewed_at','reviewer_id')}

def evidence_blob(row,statement):
    return json.dumps({'source':'支付宝已验签账务接口' if statement.verification.get('signature_verified') else '人工核验支付宝原账单','statement_sha256':statement.sha256,'transaction':row.raw},ensure_ascii=False,indent=2).encode()

def generate(db,ids,*,commit=True,actor=None):
    if not ids or len(ids)>100 or len(set(ids))!=len(ids):raise HTTPException(422,'请选择1至100条不重复的交易记录')
    lock(db)
    db.scalar(select(models.Tenant).where(models.Tenant.id==get_current_tenant()).with_for_update())
    rows=list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==get_current_tenant(),ExternalTransaction.id.in_(ids)).order_by(ExternalTransaction.occurred_at,ExternalTransaction.id).with_for_update().execution_options(populate_existing=True)))
    from .transaction_scenarios import scenario
    rows.sort(key=lambda r:(r.occurred_at,scenario(r)['key']=='refund',r.id))
    if len(rows)!=len(ids):raise HTTPException(404,'所选资金记录不存在或不属于当前企业')
    results=[]
    from .routers.vouchers import _build_entries,_next_voucher_no
    from . import attach_svc
    from .config import settings
    for row in rows:
        if row.voucher_id:
            results.append(dict(id=row.id,status='existing',voucher_id=row.voucher_id));continue
        conn=cfg.checked(db,row.connection_id);active(db,conn)
        p=proposal(db,row)
        if not p['ready']:results.append(dict(id=row.id,status='needs_review',issues=p['issues']));continue
        note='交易接口草稿；来源流水 '+row.external_key[:120]+'；规则 '+p.get('rule_name','')+' '+p.get('rule_version','')
        if p.get('provisional'):note+='；收入履约/适用税务待复核，禁止直接过账' if p.get('sales_confirmation_required') else '；暂记归属待核，禁止直接过账'
        from . import transaction_platform
        from .transaction_matching import view as transaction_view
        if conn.provider=='alipay':note=transaction_platform.voucher_summary(p.get('platform_context'),transaction_view(db,row))
        payload=schemas.VoucherCreate(voucher_date=date.fromisoformat(p['voucher_date']),note=note,status='draft',required_attachment_kinds=['payment_record'],entries=[{k:v for k,v in e.items() if k not in ('account_name','account_code')} for e in p['entries']])
        amount=Decimal(row.amount_fen)/100
        party_id=transaction_platform.customer(db,p.get('platform_context'))
        voucher=models.Voucher(tenant_id=row.tenant_id,customer_id=party_id,voucher_no=_next_voucher_no(db,payload.voucher_date),voucher_date=payload.voucher_date,note=payload.note,status='draft',required_attachment_kinds='payment_record',total_debit=amount,total_credit=amount)
        _build_entries(db,voucher,payload);db.add(voucher);db.flush()
        # 每份凭证只附本笔资金原文及来源摘要，不把整月其他交易泄漏进单张凭证附件。
        proof=evidence_blob(row,tenant_get(db,TransactionStatement,row.statement_id))
        root=Path(settings.upload_dir)/'transaction-evidence'/str(row.tenant_id);root.mkdir(parents=True,exist_ok=True,mode=0o700)
        path=root/(row.id+'.json');path.write_bytes(proof);path.chmod(0o600)
        db.add(attach_svc.make_attachment(kind='payment_record',original_name='支付宝资金依据-'+row.id[:8]+'.json',stored_path=path,mime_type='application/json',size_bytes=len(proof),voucher_id=voucher.id))
        row.voucher_id=voucher.id;row.state='draft';row.voucher_fingerprint='';row.reviewed_at=None
        db.flush()
        from .transaction_matching import attach as attach_matching
        attach_matching(db,row,voucher,p.get('matching'))
        transaction_platform.supplement(db,row)
        from . import transaction_documents as documents
        original=tenant_get(db,TransactionStatement,row.statement_id)
        documents.queue_bill(db,conn,row.occurred_at[:10],original.run_id)
        for doc in documents.available(db,row):documents.attach(db,doc,row)
        from . import transaction_subscription
        monthly=transaction_subscription.generate(db,row)
        results.append(dict(id=row.id,status='draft',voucher_id=voucher.id,subscription=monthly))
        from .transaction_lifecycle import record
        record(db,row,'generated',voucher,actor,accounting_rule={k:p.get(k) for k in ('rule_source','rule_name','rule_version','provisional','basis')})
        db.flush()
    from .transaction_links import link_orders
    link_orders(db,rows)
    if commit:db.commit()
    return results

def fingerprint(db,voucher,payload=None):
    rows=list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==voucher.tenant_id,ExternalTransaction.voucher_id==voucher.id)))
    if not rows:return ''
    source=payload or voucher
    facts=[];expected_proofs=set()
    for row in rows:
        if row.issues:raise HTTPException(409,'交易来源存在冲突或待核事项，不能直接过账')
        statement=tenant_get(db,TransactionStatement,row.statement_id)
        if not statement or digest(statement.content)!=statement.sha256:raise HTTPException(409,'原始资金账单缺失或哈希变化，请恢复后核对')
        from .transaction_alipay import classification
        if classification(row,db)=='advance' and any((a:=account(db,e.account_id)) and a.category=='profit' and Decimal(e.credit)>0 for e in source.entries):
            raise HTTPException(409,'订阅收款凭证不能直接确认收入，请先按预收/合同负债记录并按服务期分月结转')
        conn=cfg.checked(db,row.connection_id)
        if conn.company_fingerprint!=cfg.company_stamp(cfg.company(db)):raise HTTPException(409,'企业身份变化，请重新核原始交易归属')
        funds_id=conn.settings_json.get('funds_account_id')
        net=sum((Decimal(e.debit)-Decimal(e.credit) for e in source.entries if e.account_id==funds_id),Decimal(0))
        expected=Decimal(row.amount_fen)/100*(1 if row.direction=='in' else -1)
        if net!=expected:raise HTTPException(409,'凭证资金科目、方向或金额与原始流水不一致')
        from .transaction_rules import policy_stamp
        from .transaction_models import TransactionDocument
        confirmation=db.scalar(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='business_context',TransactionDocument.request_key==row.external_key,TransactionDocument.state=='ready'))
        from .transaction_refunds import proposal as detailed_refund
        refund=detailed_refund(db,row,conn)
        facts.append([refund.get('source_stamp') if refund else None,row.id,row.external_key,row.amount_fen,row.direction,statement.sha256,row.raw,policy_stamp(db,conn),confirmation.verification if confirmation else None])
        expected_proofs.add(digest(evidence_blob(row,statement)))
    attachments=[]
    for a in db.scalars(select(models.Attachment).where(models.Attachment.voucher_id==voucher.id,models.Attachment.tenant_id==voucher.tenant_id)):
        p=Path(a.stored_path)
        if not p.is_file():raise HTTPException(409,'交易凭证附件缺失')
        attachments.append([a.id,digest(p.read_bytes())])
    if not attachments:raise HTTPException(409,'交易原始依据附件缺失')
    if not expected_proofs.issubset({a[1] for a in attachments}):raise HTTPException(409,'本笔资金来源依据未作为当前凭证附件留存')
    from .voucher_attachments import parse_required_attachment_kinds
    kinds=sorted(source.required_attachment_kinds if payload else parse_required_attachment_kinds(voucher.required_attachment_kinds))
    return digest({'date':str(source.voucher_date),'note':source.note,'number':source.voucher_no or voucher.voucher_no,'customer':source.customer_id,'required_kinds':kinds,'entries':[(e.account_id,e.sub_account,str(Decimal(e.debit).quantize(Decimal('.01'))),str(Decimal(e.credit).quantize(Decimal('.01'))),e.summary) for e in source.entries],'source':facts,'attachments':attachments,'company':cfg.company_stamp(cfg.company(db))})

def review(db,row,actor_id,confirmed_business=False,*,commit=True,assigned_review_id=None):
    lock(db)
    db.scalar(select(models.Tenant).where(models.Tenant.id==row.tenant_id).with_for_update())
    voucher=db.scalar(select(models.Voucher).where(models.Voucher.id==row.voucher_id,models.Voucher.tenant_id==row.tenant_id).with_for_update().execution_options(populate_existing=True)) if row.voucher_id else None
    if not voucher or voucher.status!='draft' or voucher.workflow_instance_id:raise HTTPException(409,'仅未提交审批的草稿可复核')
    from .transaction_review import guard_direct
    guard_direct(db,voucher,actor_id,assigned_review_id)
    from .transaction_rules import resolve
    if confirmed_business:
        from .transaction_alipay import confirm_review
        confirm_review(db,row,actor_id)
    for item in db.scalars(select(ExternalTransaction).where(ExternalTransaction.voucher_id==voucher.id)):
        conn=cfg.checked(db,item.connection_id)
        from .transaction_scenarios import refund_proposal
        from .transaction_refunds import proposal as detailed_refund
        detailed=detailed_refund(db,item,conn)
        refund=refund_proposal(db,item,conn) if detailed is None else None
        policy=detailed if detailed is not None else (dict(issues=[],provisional=False) if refund is not None and not refund['issues'] else resolve(db,conn,item))
        if policy.get('review_issues'):raise HTTPException(409,'；'.join(policy['review_issues']))
        if policy['issues']:raise HTTPException(409,'当前企业财务规则待核：'+'；'.join(policy['issues']))
        if detailed is not None:
            signature=lambda entries:sorted((e['account_id'],e['sub_account'],Decimal(e['debit']),Decimal(e['credit'])) for e in entries)
            current=[dict(account_id=e.account_id,sub_account=e.sub_account,debit=e.debit,credit=e.credit) for e in voucher.entries]
            if signature(current)!=signature(detailed['entries']):raise HTTPException(409,'退款草稿与原单累计净额/税额分摊不一致，请核对原单，不直接复核过账')
        funds_id=conn.settings_json.get('funds_account_id')
        unresolved={(e['account_id'],e['sub_account']) for e in policy.get('entries',[]) if e['account_id']!=funds_id}
        still_pending=False
        for entry in voucher.entries:
            a=account(db,entry.account_id)
            if (policy['provisional'] and (entry.account_id,entry.sub_account) in unresolved) or (a and reports_cn.report_key(a.name,a.category) in {'1221','2241'} and entry.sub_account in {'暂收款项','代垫款项'}):
                still_pending=True
        if still_pending:
            raise HTTPException(409,'本笔已预填暂记草稿，但业务归属尚未核实；请先调整真实科目及往来明细，核对依据后再复核，不得直接过账')
    stamp=fingerprint(db,voucher)
    for item in db.scalars(select(ExternalTransaction).where(ExternalTransaction.voucher_id==voucher.id)):
        item.voucher_fingerprint=stamp;item.reviewed_at=now();item.reviewer_id=actor_id
        from .transaction_lifecycle import record
        record(db,item,'reviewed',voucher,db.get(models.User,actor_id))
    if commit:db.commit()

def ensure_postable(db,voucher,payload=None):
    from .transaction_subscription import ensure_postable as subscription_guard
    subscription_guard(db,voucher,payload)
    rows=list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==voucher.tenant_id,ExternalTransaction.voucher_id==voucher.id)))
    if not rows:return
    if any(not r.voucher_fingerprint for r in rows):raise HTTPException(409,'交易接口草稿须先在交易核对页复核原账单与分录')
    from .transaction_customer import ensure_current
    ensure_current(db,voucher)
    stamp=fingerprint(db,voucher,payload)
    if any(r.voucher_fingerprint!=stamp for r in rows):raise HTTPException(409,'分录、原账单、附件或企业财务规则/账户设置变化，请重新复核交易来源')
