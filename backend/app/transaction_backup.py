"""租户ZIP保留原账单及账务来源，恢复后停用连接并清除复核结论。"""
import base64
from datetime import datetime
from sqlalchemy import select,delete
from . import models,transaction_config as cfg,transaction_service as svc
from .transaction_models import TransactionConnection,TransactionRun,TransactionStatement,ExternalTransaction,TransactionDocument
from .transaction_parsing import MAX_FILE
from .alipay_merchant_models import MerchantAttempt, MerchantGrant

TABLES={'connections':TransactionConnection,'runs':TransactionRun,'statements':TransactionStatement,'transactions':ExternalTransaction,'documents':TransactionDocument}

def export(db):
    result={}
    accounts={a.id:a.code for a in db.scalars(select(models.Account))}
    for key,cls in TABLES.items():
        rows=[]
        for obj in db.scalars(select(cls)):
            row={c.name:getattr(obj,c.name) for c in cls.__table__.columns}
            for k,value in row.items():
                if isinstance(value,datetime):row[k]=value.isoformat()
                if isinstance(value,bytes):row[k]=base64.b64encode(value).decode()
            if key=='connections':
                row['account_codes']={k:accounts.get(obj.settings_json.get(k),'') for k in ('funds_account_id','bank_account_id')}
                row['rule_codes']={r['key']:accounts.get(r.get('account_id'),'') for r in obj.rules}
            rows.append(row)
        result[key]=rows
    return result

def prepare(db,payload,scope):
    value=payload.get('tenant_transactions')
    if value is None:
        if db.scalar(select(TransactionConnection.id).limit(1)):raise ValueError('旧备份不含当前交易连接/资金来源，禁止覆盖，须先使用完整新备份或一致性PG恢复')
        return None
    if not isinstance(value,dict) or set(value)-set(TABLES) or not {'connections','runs','statements','transactions'}.issubset(value) or any(not isinstance(v,list) for v in value.values()):raise ValueError('企业交易备份结构不完整')
    value={key:value.get(key,[]) for key in TABLES}
    if scope is None:
        from .config import is_saas
        if is_saas() and any(value.values()):raise ValueError('含企业交易来源的SaaS全平台恢复须用停写PostgreSQL/附件一致性备份')
    for key,cls in TABLES.items():
        allowed=set(cls.__table__.columns.keys())|({'account_codes','rule_codes'} if key=='connections' else set())
        ids=set()
        for row in value[key]:
            if not isinstance(row,dict) or set(row)-allowed or not isinstance(row.get('id'),str) or row['id'] in ids:raise ValueError('交易备份字段/唯一标识无效')
            ids.add(row['id'])
            if scope is not None and row.get('tenant_id')!=payload.get('tenant_id'):raise ValueError('交易备份含其他企业记录')
            if key=='statements' or key=='documents' and (row.get('state')=='ready' or row.get('content')):
                try:raw=base64.b64decode(row['content'],validate=True)
                except Exception:raise ValueError('原账单编码无效') from None
                if len(raw)>MAX_FILE or svc.digest(raw)!=row.get('sha256'):raise ValueError('原账单哈希/大小不一致')
                if key=='documents' and row.get('kind')=='voucher_history':
                    import json
                    from .transaction_lifecycle import LABELS
                    try:
                        event=json.loads(raw)
                        if event['version']!=1 or event['action'] not in LABELS or not isinstance(event['voucher'],dict):raise ValueError()
                        source=next(r for r in value['transactions'] if r['id']==row['verification']['transaction_id'])
                        if (row['business_ref']!=source['id'] or row['connection_id']!=source['connection_id']
                            or source['external_key']!=event['external_key']):raise ValueError()
                    except (ValueError,KeyError,TypeError,StopIteration):raise ValueError('交易凭证历史内容或来源引用无效') from None
    for cls in (MerchantAttempt,MerchantGrant,TransactionDocument,ExternalTransaction,TransactionStatement,TransactionRun,TransactionConnection):
        db.execute(delete(cls))
    return value

def restore(db,value,scope,tenant_refs,accounts,vouchers):
    if value is None:return
    refs={key:{} for key in TABLES}
    old_transactions={row['id']:row for row in value['transactions']}
    for key,cls in TABLES.items():
        for source in value[key]:
            row=dict(source);old_id=row.pop('id');old_tid=row['tenant_id'];row['tenant_id']=scope or tenant_refs.get(old_tid)
            if row['tenant_id'] is None:raise ValueError('交易来源所属企业不存在')
            for name in ('created_at','finished_at','reviewed_at','last_sync_at','lease_until','next_attempt_at','updated_at'):
                if row.get(name):row[name]=datetime.fromisoformat(row[name])
            if key=='connections':
                codes=row.pop('account_codes');rule_codes=row.pop('rule_codes')
                settings=dict(row['settings_json'])
                for name,code in codes.items():settings[name]=accounts[code].id if code in accounts else None
                row['settings_json']=settings
                row['rules']=[{**r,'account_id':accounts[rule_codes.get(r['key'])].id if rule_codes.get(r['key']) in accounts else None} for r in row['rules']]
                row['secret_scope']=row.get('secret_scope') or old_tid
                if row['secret_scope']!=row['tenant_id']:
                    # 业务备份可迁至新账套，但不得借恢复接口代解其他租户密文。
                    row['encrypted_material']='';row['secret_scope']=row['tenant_id']
                row.update(enabled=False,auto_sync=False,auto_draft=False,lease_until=None,verified_fingerprint='',validation={'ok':False,'message':'恢复后须重新核账户、科目与权限并验证接口；原始账单保留'})
            else:
                conn=refs['connections'].get(row['connection_id'])
                if not conn or conn.tenant_id!=row['tenant_id']:raise ValueError('交易来源连接引用不属于同企业')
                row['connection_id']=conn.id
            if key=='runs' and row['status'] in ('running','queued'):row['status']='needs_revalidation';row['message']='恢复中断任务，需核原件后显式续办'
            if key=='statements':
                run=refs['runs'].get(row['run_id'])
                if not run or run.tenant_id!=row['tenant_id'] or run.connection_id!=row['connection_id']:raise ValueError('原账单任务引用无效')
                row['run_id']=run.id;row['content']=base64.b64decode(row['content'],validate=True)
            if key=='documents':
                run=refs['runs'].get(row.get('run_id'))
                if row.get('run_id') and (not run or run.tenant_id!=row['tenant_id'] or run.connection_id!=row['connection_id']):raise ValueError('交易凭据任务引用无效')
                row['run_id']=run.id if run else None;row['content']=base64.b64decode(row.get('content',''),validate=True)
                row['lease_until']=None
                verification=dict(row.get('verification',{}))
                old_adjustment=verification.get('adjustment_voucher_id')
                if old_adjustment is not None:
                    adjustment=vouchers.get(old_adjustment)
                    if not adjustment or adjustment.tenant_id!=row['tenant_id']:raise ValueError('发票调整凭证引用不属于同企业')
                    verification['adjustment_voucher_id']=adjustment.id
                if row['kind']=='voucher_revision_file':
                    linked = vouchers.get(int(row['business_ref']))
                    if not linked or linked.tenant_id != row['tenant_id']:
                        raise ValueError('凭证补充资料关联不属于同企业')
                    verification = {'kind':verification.get('kind','other')}
                    row.update(business_ref=str(linked.id), state='archived', request_key=old_id,
                               message='备份恢复的更正资料仅保留审计，不复用原审批')
                if row['kind']=='subscription_revenue':
                    cancelled=row['state']=='cancelled'
                    monthly=vouchers.get(verification.get('voucher_id'));parent=vouchers.get(verification.get('source_voucher_id'))
                    source_transaction=refs['transactions'].get(verification.get('source_transaction_id'))
                    if ((not monthly and not cancelled) or not parent or not source_transaction or
                        (monthly and monthly.tenant_id!=row['tenant_id']) or parent.tenant_id!=row['tenant_id'] or
                        source_transaction.connection_id!=row['connection_id'] or source_transaction.voucher_id!=parent.id):
                        raise ValueError('订阅分月来源或凭证不属于同企业同连接')
                    verification.update(voucher_id=monthly.id if monthly else None,source_voucher_id=parent.id,source_transaction_id=source_transaction.id,
                        reviewed_stamp='',reviewer_id=None,reviewed_at=None)
                    row.update(business_ref=str(monthly.id) if monthly else '',request_key=source_transaction.id+':'+row['period'],state='cancelled' if cancelled else 'paused',
                        message='恢复后分月依据保留归档原文，须重新授权、核服务期与来源并按期复核')
                if row['kind']=='subscription_tax':
                    parent=vouchers.get(verification.get('source_voucher_id'));source_transaction=refs['transactions'].get(verification.get('source_transaction_id'))
                    if (not parent or not source_transaction or parent.tenant_id!=row['tenant_id'] or source_transaction.connection_id!=row['connection_id'] or source_transaction.voucher_id!=parent.id):
                        raise ValueError('未开票税务依据引用不属于同企业同连接')
                    verification.update(source_voucher_id=parent.id,source_transaction_id=source_transaction.id,entry_stamp='',actor_id=None)
                    row.update(request_key=source_transaction.id,state='paused',message='恢复后未开票税务依据须财务重新核定')
                if row['kind']=='subscription_scan':verification={}
                if row['kind']=='voucher_history':
                    source_transaction=refs['transactions'].get(verification.get('transaction_id'))
                    if (not source_transaction or source_transaction.tenant_id!=row['tenant_id'] or
                        source_transaction.connection_id!=row['connection_id'] or row.get('business_ref')!=verification.get('transaction_id')):
                        raise ValueError('交易删除历史引用不属于同企业同连接')
                    # 原文旧凭证号/ID保持历史快照及哈希，不把旧ID当当前可访问对象。
                    import json
                    event=json.loads(row['content'])
                    archived=event['voucher']
                    old_source=old_transactions[verification['transaction_id']]
                    archived_binding=[event['transaction_id'],event['connection_id'],archived['id']]
                    old_binding=[old_source['id'],old_source['connection_id'],old_source.get('voucher_id')]
                    mapping=verification.get('restored_source')
                    verification={'transaction_id':source_transaction.id,'voucher_number':archived['number'],'voucher_month':str(archived['date'])[:7]}
                    if (event['action'] in {'generated','summary_updated'} and source_transaction.voucher_id
                        and (archived_binding==old_binding or mapping=={'archived':archived_binding,'current':old_binding})):
                        verification['restored_source']={'archived':archived_binding,
                            'current':[source_transaction.id,source_transaction.connection_id,source_transaction.voucher_id]}
                    row.update(business_ref=source_transaction.id,state='ready',next_attempt_at=None)
                row['verification']=verification
                if row['state'] not in {'ready','cancelled'} or row['kind']=='business_context':row.update(state='paused',next_attempt_at=None,message='恢复后凭据补件暂停，请核原连接后显式续办')
            if key=='transactions':
                statement=refs['statements'].get(row['statement_id'])
                if not statement or statement.tenant_id!=row['tenant_id'] or statement.connection_id!=row['connection_id']:raise ValueError('资金明细原账单引用无效')
                row['statement_id']=statement.id
                old_voucher=row.get('voucher_id');voucher=vouchers.get(old_voucher) if old_voucher is not None else None
                if old_voucher is not None and (not voucher or voucher.tenant_id!=row['tenant_id']):raise ValueError('资金记录凭证引用无效')
                row['voucher_id']=voucher.id if voucher else None
                row.update(voucher_fingerprint='',reviewed_at=None,reviewer_id=None)
                if type(row.get('amount_fen')) is not int or not 0<row['amount_fen']<=2000000000 or row.get('direction') not in ('in','out'):raise ValueError('资金记录金额或方向无效')
            obj=cls(**row);db.add(obj);db.flush();refs[key][old_id]=obj
