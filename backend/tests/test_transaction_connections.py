"""独立账务金标：费用/利息/混合类型拒绝、来源去重、租户隔离与过账保护。"""
import io
import json
import zipfile
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session,sessionmaker
from app import models,auth_svc,payment_providers as gateway,payment_crypto as crypto
from app import transaction_config as cfg,transaction_service as svc,transaction_provider as provider,transaction_parsing as parser
from app.transaction_models import TransactionConnection,TransactionRun,TransactionStatement,ExternalTransaction
from app.transaction_router import router
from app.tenant import set_current_tenant
from app.config import settings
from tests.test_payments import keys,ledger,http_app,signed_notice,APP,PID

@pytest.fixture()
def connected(ledger,keys,monkeypatch,tmp_path):
    db,t,user,engine=ledger;set_current_tenant(t.id)
    user.is_super_admin=False;db.add(models.TenantMembership(user_id=user.id,tenant_id=t.id,is_tenant_admin=True));db.commit()
    db.add_all([models.CompanyInfo(tenant_id=t.id,name='合成企业',tax_number='SYNTHETIC_TAX',accounting_standard='小企业会计准则',taxpayer_kind='small'),models.Account(tenant_id=t.id,code='1012',name='其他货币资金',category='asset',direction='debit'),models.Account(tenant_id=t.id,code='6603',name='财务费用',category='profit',direction='debit')]);db.commit()
    from app.seed_financial_rules import seed_financial_rule_presets
    seed_financial_rule_presets(db);db.commit()
    monkeypatch.setattr(settings,'upload_dir',str(tmp_path))
    payload=dict(settings=dict(app_id=APP,merchant_id=PID,public_origin='https://billing.example.test',owner_name='合成企业',ownership_confirmed=True),enabled=False,auto_draft=False)
    cfg.save(db,'alipay',payload,keys['material']);conn=cfg.get(db,'alipay')
    def fake_call(config,material,method,biz):return ({'code':'10000','detail_list':[]},'{}')
    monkeypatch.setattr(provider,'call',fake_call)
    assert svc.test(db,conn,'2026-12-08')['ok']
    cfg.save(db,'alipay',dict(expected_revision=conn.revision,enabled=True))
    yield db,t,user,engine,conn
    set_current_tenant(None)

def cash(**changes):
    return {'account_log_id':'LEDGER_001','alipay_order_no':'TRADE_001','merchant_order_no':'ORDER_001','trans_dt':'2026-12-08 12:00:00','direction':'out','trans_amount':'2.50','type':'手续费','trans_memo':'账户手续费','other_account':'支付宝',**changes}

def import_rows(c,rows):
    db,_,_,_,conn=c
    run=TransactionRun(tenant_id=conn.tenant_id,connection_id=conn.id,source='api',period='2026-12-08',status='completed');db.add(run);db.flush()
    svc.ingest(db,conn,run,json.dumps(rows,ensure_ascii=False).encode(),rows,'signed-api.json','application/json',True);db.commit()
    return list(db.scalars(select(ExternalTransaction).order_by(ExternalTransaction.id)))

def test_tenant_keys_not_platform_and_company_binding(connected,ledger,keys):
    db,t,_,_,conn=connected
    public=cfg.public(db,conn)
    assert public['enabled'] and all(k not in json.dumps(public) for k in [keys['material']['private_key'],keys['material']['aes_key']])
    assert not conn.encrypted_material.startswith('-----')
    with pytest.raises(HTTPException):cfg.save(db,'alipay',dict(expected_revision=conn.revision-1,enabled=False))
    db.rollback()
    set_current_tenant(t.id+1)
    with pytest.raises(HTTPException):cfg.checked(db,conn.id)
    set_current_tenant(t.id)
    company=cfg.company(db);company.tax_number='CHANGED';db.commit()
    with pytest.raises(HTTPException):svc.active(db,conn)

def test_exact_rule_fee_interest_and_unknown_no_revenue_guess(connected):
    db,_,_,_,_=connected
    rows=import_rows(connected,[cash(),cash(account_log_id='I',direction='in',trans_amount='1.20',type='利息'),cash(account_log_id='R',direction='in',trans_amount='100',type='交易收款')])
    by_kind={row.kind:svc.proposal(db,row) for row in rows}
    fee=by_kind['手续费'];interest=by_kind['利息'];receipt=by_kind['交易收款']
    assert fee['ready'] and [(e['account_name'],e['debit'],e['credit']) for e in fee['entries']]==[('其他货币资金','0.00','2.50'),('财务费用','2.50','0.00')]
    assert interest['ready'] and [(e['debit'],e['credit']) for e in interest['entries']]==[('1.20','0.00'),('0.00','1.20')]
    assert not receipt['ready'] and not receipt['entries']

def test_draft_idempotent_proof_and_review_rejects_mutation(connected):
    db,t,u,_,_=connected;row=import_rows(connected,[cash()])[0]
    result=svc.generate(db,[row.id]);voucher=db.get(models.Voucher,result[0]['voucher_id'])
    assert voucher.status=='draft' and voucher.total_debit==voucher.total_credit==2.50
    shown=svc.proposal(db,row)
    assert not shown['ready'] and len(shown['entries'])==2 and shown['basis']
    assert svc.generate(db,[row.id])[0]['status']=='existing' and db.query(models.Voucher).count()==1
    from app.intake_guard import ensure_postable
    with pytest.raises(HTTPException):ensure_postable(db,voucher)
    svc.review(db,row,u.id);ensure_postable(db,voucher)
    voucher.note+=' changed';db.flush()
    with pytest.raises(HTTPException):ensure_postable(db,voucher)
    db.rollback();voucher=db.get(models.Voucher,voucher.id)
    proof=db.scalar(select(models.Attachment).where(models.Attachment.voucher_id==voucher.id))
    Path(proof.stored_path).write_text('{}')
    with pytest.raises(HTTPException):svc.review(db,row,u.id)

def test_unique_funds_serial_across_sources_and_conflict_retains_original(connected):
    db,_,u,_,_=connected;row=import_rows(connected,[cash()])[0]
    import_rows(connected,[cash(trans_memo='另一来源描述')]);assert db.query(ExternalTransaction).count()==1
    svc.generate(db,[row.id]);svc.review(db,row,u.id)
    import_rows(connected,[cash(trans_amount='4.00')]);db.refresh(row)
    assert row.amount_fen==250 and row.issues and not row.voucher_fingerprint
    with pytest.raises(HTTPException):svc.ensure_postable(db,db.get(models.Voucher,row.voucher_id))

@pytest.mark.parametrize('change',[{'trans_amount':'nan'},{'trans_amount':'1.001'},{'trans_dt':'invalid'},{'direction':'ambiguous'},{'trans_amount':'-1'}])
def test_invalid_input_is_not_silently_normalized(change):
    with pytest.raises(ValueError):parser.normalized(cash(**change))

def test_gb18030_zip_totals_and_negative_expense_column():
    text='# 支付宝账户编号：'+PID+'\n账务流水号,支付宝交易号,入账时间,收入金额（+元）,支出金额（-元）,账务类型,备注\nL1,T1,2026-12-08 12:00:00,0,-2.50,手续费,"费用,含逗号"\n# 合计,1,0,2.50\n'
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as z:z.writestr('../资金明细.csv',text.encode('gb18030'));z.writestr('说明.txt','账务流水号用于资金去重'.encode('gb18030'))
    rows=parser.statement_rows(buf.getvalue(),PID)
    assert len(rows)==1
    item=parser.normalized(rows[0]);assert item['amount_fen']==250 and item['direction']=='out' and item['description']=='费用,含逗号'
    with pytest.raises(ValueError):parser.statement_rows(buf.getvalue(),'2088000000000099')

@pytest.mark.parametrize(('details','status'), [
    ('# 收入合计：0.00元\n# 支出合计：0.00元\n', 'no_data'),
    (None, 'failed'),
    ('BROKEN-FUNDS-ROW\n', 'failed'),
])
def test_signed_funds_sync_distinguishes_empty_detail_from_wrong_file(connected,monkeypatch,details,status):
    db,_,_,_,conn=connected
    conn.settings_json={**conn.settings_json,'sync_mode':'bill'}
    conn.auto_draft=True
    db.commit()
    assert svc.test(db,conn,'2026-12-22')['ok']
    raw=io.BytesIO()
    with zipfile.ZipFile(raw,'w') as archive:
        archive.writestr('统计.csv','业务类型,收入笔数,收入金额,支出笔数,支出金额,备注\n合计,0,0,0,0,')
        if details is not None:
            header='账务流水号,业务流水号,商户订单号,商品名称,发生时间,对方账号,收入金额（+元）,支出金额（-元）,账户余额（元）,资金渠道,业务类型,备注'
            body=f'# 支付宝账务明细查询\n# 支付宝账户编号：{PID}\n{header}\n{details}'
            archive.writestr('明细.csv',body.encode('gb18030'))
    payload=raw.getvalue()
    monkeypatch.setattr(provider,'bill',lambda *_:payload)
    if status=='no_data':
        with pytest.raises(ValueError,match='文件不含可识别'):
            parser.statement_rows(payload,PID)
        with pytest.raises(ValueError,match='账单商户与当前连接不一致'):
            parser.statement_rows(payload,'2088000000000099',allow_empty=True)
    run=svc.sync(db,conn,'2026-12-22')
    assert run.status==status
    assert (run.imported,run.duplicate,run.exceptions)==(0,0,0)
    assert db.query(TransactionStatement).count()==db.query(ExternalTransaction).count()==db.query(models.Voucher).count()==0


def test_download_ssrf_and_archive_limits():
    for url in ['http://127.0.0.1/bill','https://dwbillcenter.alipay.com.evil.test/x','https://dwbillcenter.alipay.com@127.0.0.1/x','file:///tmp/x']:
        with pytest.raises(ValueError):provider.safe_download(url)
    with pytest.raises(ValueError):parser.statement_rows(b'x'*(parser.MAX_FILE+1),PID)

def test_oversized_api_source_is_atomic_and_remains_backup_compatible(connected):
    db,_,_,_,conn=connected
    run=TransactionRun(tenant_id=conn.tenant_id,connection_id=conn.id,source='api',period='2026-12-08');db.add(run);db.flush()
    with pytest.raises(ValueError):svc.ingest(db,conn,run,b'x'*(parser.MAX_FILE+1),[cash()],'api.json','application/json',True)
    assert db.query(TransactionStatement).count()==db.query(ExternalTransaction).count()==0

def test_sync_empty_is_not_failure_and_page_dedup(connected,monkeypatch):
    db,_,_,_,conn=connected
    monkeypatch.setattr(provider,'account_logs',lambda *a:([],b'[]'))
    run=svc.sync(db,conn,'2026-12-08');assert run.status=='no_data' and db.query(ExternalTransaction).count()==0
    monkeypatch.setattr(provider,'account_logs',lambda *a:([cash(trans_amount='-2.50')],b'raw-synthetic-verified'))
    first=svc.sync(db,conn,'2026-12-08');second=svc.sync(db,conn,'2026-12-08')
    assert first.imported==1 and second.duplicate==1 and db.query(ExternalTransaction).count()==1
    assert db.query(models.Voucher).count()==0

@pytest.mark.parametrize('direction,amount', [('收入','-5.00'),('支出','0.03'),('收入','0'),('unknown','-0.03'),('','5.00')])
def test_signed_accountlog_rejects_missing_direction_zero_and_conflicting_sign(direction,amount):
    with pytest.raises(ValueError):
        parser.normalized(cash(direction=direction,trans_amount=amount),source=parser.ALIPAY_ACCOUNTLOG)

def test_signed_accountlog_keeps_fee_and_receipt_separate_and_deduplicates(connected,monkeypatch):
    db,_,user,_,conn=connected
    rows=[cash(direction='支出',trans_amount='-0.03'),
          cash(account_log_id='RECEIPT',direction='收入',trans_amount='+5.00',type='交易收款')]
    raw=json.dumps(rows,ensure_ascii=False).encode()
    monkeypatch.setattr(provider,'account_logs',lambda *a:(rows,raw))
    conn.auto_draft=True;db.commit()
    first=svc.sync(db,conn,'2026-12-08')
    assert (first.status,first.imported,first.duplicate)==('completed',2,0)
    records={r.external_key:r for r in db.scalars(select(ExternalTransaction))}
    assert {key:(r.direction,r.amount_fen) for key,r in records.items()}=={
        'ledger:LEDGER_001':('out',3),'ledger:RECEIPT':('in',500)}
    assert records['ledger:LEDGER_001'].raw['trans_amount']=='-0.03'
    assert db.scalar(select(TransactionStatement)).content==raw
    # 费用生成待复核草稿；收款不凭资金到账推定履约收入，也不净额为4.97元。
    fee,receipt=records['ledger:LEDGER_001'],records['ledger:RECEIPT']
    voucher=db.get(models.Voucher,fee.voucher_id)
    assert voucher.status=='draft' and str(voucher.total_debit)=='0.03'
    assert not receipt.voucher_id and not svc.proposal(db,receipt)['ready']
    with pytest.raises(HTTPException):svc.ensure_postable(db,voucher)
    svc.review(db,fee,user.id);svc.ensure_postable(db,voucher)
    second=svc.sync(db,conn,'2026-12-08')
    assert (second.status,second.imported,second.duplicate)==('completed',0,2)
    assert db.query(ExternalTransaction).count()==2 and db.query(models.Voucher).count()==1

def test_signed_accountlog_conflict_rolls_back_entire_batch(connected,monkeypatch):
    db,_,_,_,conn=connected
    rows=[cash(direction='收入',trans_amount='5.00'),cash(account_log_id='BAD',direction='收入',trans_amount='-0.03')]
    monkeypatch.setattr(provider,'account_logs',lambda *a:(rows,b'synthetic rejected batch'))
    run=svc.sync(db,conn,'2026-12-08')
    assert run.status=='failed' and run.imported==0
    assert db.query(TransactionStatement).count()==db.query(ExternalTransaction).count()==0

def test_manual_file_cannot_opt_into_verified_signed_api(connected):
    db,_,_,_,conn=connected
    run=TransactionRun(tenant_id=conn.tenant_id,connection_id=conn.id,source='upload',period='2026-12-08')
    with pytest.raises(ValueError):
        svc.ingest(db,conn,run,b'[]',[cash(trans_amount='-0.03')],'manual.json','application/json',False,source=parser.ALIPAY_ACCOUNTLOG)
    assert db.query(TransactionStatement).count()==db.query(ExternalTransaction).count()==0

def test_http_notify_signature_identity_and_no_double_cash(connected,ledger,keys,monkeypatch):
    db,t,_,_,conn=connected;client=http_app(ledger,monkeypatch);client.app.include_router(router)
    url='/api/transaction-feed/alipay/notify/'+conn.id
    assert client.post(url,content='invalid').status_code==400
    data=signed_notice(keys,dict(app_id=APP,seller_id=PID,trade_no='TRADE-NOTIFY',trade_status='TRADE_SUCCESS',gmt_payment='2026-12-08 12:00:00',total_amount='100.00'))
    assert client.post(url,content=urlencode(data)).text=='success'
    assert client.post(url,content=urlencode(data)).text=='success'
    set_current_tenant(t.id);db.expire_all()
    assert db.query(ExternalTransaction).count()==0 and db.query(models.Voucher).count()==0
    assert db.query(TransactionRun).filter_by(source='notify').count()==1
    data['total_amount']='200';assert client.post(url,content=urlencode(data)).status_code==400

def test_http_tenant_admin_and_cross_tenant_feed(connected,ledger,monkeypatch):
    db,t,u,_,conn=connected;client=http_app(ledger,monkeypatch);client.app.include_router(router)
    row=import_rows(connected,[cash()])[0]
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    assert client.get('/api/company/transaction-connections').status_code==401
    assert client.get('/api/company/transaction-connections',headers=headers).status_code==200
    wrong={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id+1)}
    assert client.get('/api/transaction-feed/'+row.id+'/preview',headers=wrong).status_code==401
    assert client.post('/api/transaction-feed/generate',headers=wrong,json={'ids':[row.id]}).status_code==401
    assert client.get('/api/transaction-feed/'+row.id+'/preview',headers=headers).status_code==200

def test_backup_references_and_disabled_restore(connected):
    from app import transaction_backup as backup
    db,t,_,_,conn=connected;row=import_rows(connected,[cash()])[0];svc.generate(db,[row.id])
    saved=backup.export(db);old_voucher=row.voucher_id
    prepared=backup.prepare(db,{'tenant_id':t.id,'tenant_transactions':saved},t.id)
    accounts={a.code:a for a in db.scalars(select(models.Account))};vouchers={old_voucher:db.get(models.Voucher,old_voucher)}
    backup.restore(db,prepared,t.id,{},accounts,vouchers);db.commit()
    restored=db.scalar(select(TransactionConnection));new_row=db.scalar(select(ExternalTransaction))
    assert restored.id!=conn.id and not restored.enabled and not restored.auto_sync and not restored.verified_fingerprint
    assert new_row.voucher_id==old_voucher and not new_row.voucher_fingerprint
    assert cfg.unseal(restored)['private_key']
    restored.secret_scope=t.id+1
    with pytest.raises(HTTPException):cfg.unseal(restored)
    db.rollback()
    with pytest.raises(ValueError):backup.prepare(db,{'version':37,'tenant_id':t.id},t.id)

def test_persistent_queue_worker_and_http_posting_guard(connected,ledger,monkeypatch):
    from app import transaction_worker as worker
    from app.routers.vouchers import router as vouchers_router
    db,t,u,engine,conn=connected
    client=http_app(ledger,monkeypatch);client.app.include_router(router);client.app.include_router(vouchers_router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    conn.auto_draft=True;db.commit()
    first=client.post('/api/company/transaction-connections/'+conn.id+'/sync',headers=headers,json={'day':'2026-12-08'})
    second=client.post('/api/company/transaction-connections/'+conn.id+'/sync',headers=headers,json={'day':'2026-12-08'})
    assert first.status_code==202 and first.json()['id']==second.json()['id']
    monkeypatch.setattr(worker,'SessionLocal',sessionmaker(bind=engine))
    monkeypatch.setattr(provider,'account_logs',lambda *a:([cash(trans_amount='-2.50')],b'verified synthetic source'))
    worker.tick();set_current_tenant(t.id);db.expire_all()
    row=db.scalar(select(ExternalTransaction));voucher=db.get(models.Voucher,row.voucher_id)
    assert voucher and voucher.status=='draft' and db.query(models.Voucher).count()==1
    payload=dict(voucher_no=voucher.voucher_no,voucher_date=str(voucher.voucher_date),note=voucher.note,status='posted',required_attachment_kinds=['payment_record'],entries=[dict(account_id=e.account_id,sub_account=e.sub_account,summary=e.summary,debit=str(e.debit),credit=str(e.credit)) for e in voucher.entries])
    assert client.put('/api/vouchers/'+str(voucher.id),headers=headers,json=payload).status_code==409
    assert client.post('/api/transaction-feed/'+row.id+'/review',headers=headers).status_code==409
    reviewer=models.Employee(name='合成队列审核员',employee_no='QUEUE_REVIEW',status='active',position='财务审核')
    db.add(reviewer);db.flush()
    member=db.scalar(select(models.TenantMembership).where(models.TenantMembership.user_id==u.id));member.employee_id=reviewer.id
    cfg.company(db).auditor_employee_id=reviewer.id;db.commit()
    url='/api/vouchers/'+str(voucher.id)+'/transaction-review'
    assert client.post(url+'/request',headers=headers,json={}).status_code==200
    state=client.get(url,headers=headers).json()
    assert client.post(url+'/decision',headers=headers,json={'instance_id':state['instance_id'],'approved':True,'fingerprint':state['fingerprint']}).status_code==200
    assert client.put('/api/vouchers/'+str(voucher.id),headers=headers,json=payload).status_code==409
    state=client.get(url,headers=headers).json()
    assert state['reviewed']
    posted=client.post(url+'/continue',headers=headers,json={'fingerprint':state['fingerprint'],'confirmed_posting':True})
    assert posted.status_code==200 and posted.json()['status']=='posted',posted.text
    set_current_tenant(t.id);db.expire_all()
    assert db.get(models.Voucher,voucher.id).status=='posted'

def test_suspended_connection_queue_is_paused(connected,ledger,monkeypatch):
    db,t,u,_,conn=connected;client=http_app(ledger,monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    result=client.post('/api/company/transaction-connections/'+conn.id+'/sync',headers=headers,json={'day':'2026-12-08'})
    assert result.status_code==202
    cfg.save(db,'alipay',dict(expected_revision=conn.revision,enabled=False));db.expire_all()
    assert db.get(TransactionRun,result.json()['id']).status=='paused'

def test_full_tenant_zip_preserves_raw_bill_proofs_and_maps_accounts(connected):
    from app.routers import data_io
    db,t,_,_,conn=connected;row=import_rows(connected,[cash()])[0];svc.generate(db,[row.id])
    raw_hash=db.scalar(select(TransactionStatement.sha256));secret=cfg.unseal(conn)['private_key']
    payload_bytes=data_io.build_backup_zip(db)
    with zipfile.ZipFile(io.BytesIO(payload_bytes)) as archive:
        payload=json.loads(archive.read('data.json'));assert payload['version']==52
        assert len(payload['tenant_transactions']['transactions'])==1
        data_io._restore(db,archive,payload)
    db.expire_all()
    restored=db.scalar(select(TransactionConnection));transaction=db.scalar(select(ExternalTransaction))
    assert cfg.unseal(restored)['private_key']==secret and not restored.enabled
    assert db.get(models.Account,restored.settings_json['funds_account_id']).name=='其他货币资金'
    voucher=db.get(models.Voucher,transaction.voucher_id)
    assert voucher.status=='draft' and not transaction.voucher_fingerprint
    assert svc.fingerprint(db,voucher) and db.scalar(select(TransactionStatement.sha256))==raw_hash

def test_foreign_rule_account_and_bad_settings_are_rejected(connected):
    db,t,_,_,conn=connected
    foreign=models.Account(tenant_id=t.id+1,code='1111',name='其他企业账户',category='asset',direction='debit');db.add(foreign);db.commit()
    with pytest.raises(HTTPException):cfg.save(db,'alipay',dict(expected_revision=conn.revision,settings={'funds_account_id':foreign.id}))
    db.rollback()
    with pytest.raises(HTTPException):cfg.save(db,'alipay',dict(expected_revision=conn.revision,settings={'ownership_confirmed':'true'}))

def test_company_changed_queued_job_finishes_with_actionable_exception(connected,ledger,monkeypatch):
    from app import transaction_worker as worker
    db,t,u,engine,conn=connected
    client=http_app(ledger,monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    request=client.post('/api/company/transaction-connections/'+conn.id+'/sync',headers=headers,json={'day':'2026-12-08'})
    cfg.company(db).tax_number='CHANGED_AFTER_QUEUE';db.commit()
    monkeypatch.setattr(worker,'SessionLocal',sessionmaker(bind=engine));worker.tick()
    set_current_tenant(t.id);db.expire_all();run=db.get(TransactionRun,request.json()['id'])
    assert run.status=='needs_revalidation' and run.finished_at and run.message
    assert db.query(ExternalTransaction).count()==0

def test_multiple_funds_rows_bulk_generate_only_ready_and_remain_idempotent(connected):
    db,_,_,_,_=connected
    rows=import_rows(connected,[cash(),cash(account_log_id='INTEREST',direction='in',trans_amount='1.20',type='利息'),cash(account_log_id='UNKNOWN',direction='in',type='交易收款')])
    result=svc.generate(db,[row.id for row in rows])
    assert sum(bool(v.get('voucher_id')) for v in result)==2
    assert db.query(models.Voucher).count()==2
    assert all(v.status=='draft' for v in db.scalars(select(models.Voucher)))
    svc.generate(db,[row.id for row in rows]);assert db.query(models.Voucher).count()==2

def test_restore_cannot_proxy_decrypt_another_tenants_material(connected):
    from app import transaction_backup as backup
    db,t,_,_,conn=connected
    saved=backup.export(db);saved['connections'][0]['secret_scope']=t.id+1
    prepared=backup.prepare(db,{'tenant_id':t.id,'tenant_transactions':saved},t.id)
    accounts={a.code:a for a in db.scalars(select(models.Account))}
    backup.restore(db,prepared,t.id,{},accounts,{});db.commit()
    restored=db.scalar(select(TransactionConnection))
    assert restored.secret_scope==t.id and restored.encrypted_material=='' and cfg.unseal(restored)=={}
    assert not restored.enabled and not restored.verified_fingerprint

def test_subscription_refund_reuses_posted_advance_not_revenue(connected):
    db,t,_,_,conn=connected
    prepay=models.Account(tenant_id=t.id,code='1123',name='预付账款',category='asset',direction='debit');db.add(prepay);db.flush()
    conn.rules=[*conn.rules,dict(key='subscription-prepayment',name='已核服务预付',kind='订阅预付',direction='out',account_id=prepay.id,sub_account='合成订阅独立订单',enabled=True)];db.commit()
    original=import_rows(connected,[cash(account_log_id='PREPAY-001',alipay_order_no='ORIGINAL-SUB',type='订阅预付',trans_amount='100.00')])[0]
    result=svc.generate(db,[original.id]);voucher=db.get(models.Voucher,result[0]['voucher_id'])
    # 本用例的独立已过账金标；真实HTTP复核/过账门槛另有覆盖。
    voucher.status='posted';db.commit()
    import_rows(connected,[cash(account_log_id='REFUND-001',alipay_order_no='REFUND-TRADE',orig_trade_no='ORIGINAL-SUB',type='退款',direction='in',trans_amount='35.00')])
    refund=db.scalar(select(ExternalTransaction).where(ExternalTransaction.external_key=='ledger:REFUND-001'))
    p=svc.proposal(db,refund)
    assert p['ready'] and p['scenario']['key']=='refund'
    assert next(e for e in p['entries'] if e['account_id']==prepay.id)['credit']=='35.00'
    assert svc.generate(db,[refund.id])[0]['status']=='draft'
    import_rows(connected,[cash(account_log_id='REFUND-002',alipay_order_no='REFUND-TRADE-2',orig_trade_no='ORIGINAL-SUB',type='退款',direction='in',trans_amount='70.00')])
    excess=db.scalar(select(ExternalTransaction).where(ExternalTransaction.external_key=='ledger:REFUND-002'))
    assert not svc.proposal(db,excess)['ready']
    assert any('累计退款' in i for i in svc.proposal(db,excess)['issues'])

def test_subscription_prediction_does_not_invent_fulfillment_or_tax(connected):
    db,_,_,_,_=connected
    row=import_rows(connected,[cash(account_log_id='SUB-RECEIPT',type='交易收款',trans_memo='年度SaaS会员续费',direction='in',trans_amount='1200.00')])[0]
    p=svc.proposal(db,row)
    assert p['scenario']['key']=='advance' and not p['ready'] and not p['entries']
    assert '履约' in p['scenario']['require']


def test_app_registration_follows_only_current_online_fingerprint(connected):
 db,_,_,_,conn=connected
 def registration():return next(c for c in cfg.public(db,conn)['validation']['checks'] if c['label']=='应用证书与AppID平台登记关系')
 assert registration()['ok']
 conn.settings_json={**conn.settings_json,'app_id':'2026000000000001'}
 assert not registration()['ok']
