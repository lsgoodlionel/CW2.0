"""以合成支付宝业务验证统一模板、历史覆盖、暂记复核及备份引用，无真实调用。"""
import io
import json
import zipfile
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from app import models, transaction_rules as policies, transaction_service as svc, transaction_config as cfg
from app import transaction_provider as provider
from app.financial_rules import FinancialRule, FinancialRulePresetOverride, FinancialRulePreset
from app.transaction_models import ExternalTransaction
from app.tenant import set_current_tenant
from tests.test_transaction_connections import connected, cash, import_rows, keys, ledger


def business_accounts(db,tenant):
    for code,name,category,direction in [('2241','其他应付款','liability','credit'),('1221','其他应收款','asset','debit'),
            ('2203','预收账款','liability','credit'),('1002','银行存款','asset','debit')]:
        db.add(models.Account(tenant_id=tenant.id,code=code,name=name,category=category,direction=direction))
    db.commit()


def approved_fee(db,tenant,*,name='企业支付费用政策',version=1,detail='支付费用专用',status='approved'):
    row=FinancialRule(tenant_id=tenant.id,name=name,version=version,status=status,
        company_tax_id='SYNTHETIC_TAX',signal='银行手续费',role='neutral',event='bank_transaction_confirmed',
        rationale='合成企业费用归属政策，已由测试主管确认',lines=[
            dict(side='debit',account_code='6603',amount_basis='gross',sub_account_name=detail),
            dict(side='credit',account_code='1002',amount_basis='gross',sub_account_name='')])
    db.add(row);db.commit();return row


def test_actual_fee_alias_and_generic_receipt_make_complete_drafts_without_initializing_local_rules(connected,monkeypatch):
    db,t,user,_,conn=connected;business_accounts(db,t)
    assert conn.rules==[]
    rows=[cash(type='服务费',direction='支出',trans_amount='-0.03'),
          cash(account_log_id='RECEIPT',type='交易',direction='收入',trans_amount='+5.00',trans_memo='')]
    monkeypatch.setattr(provider,'account_logs',lambda *a:(rows,json.dumps(rows).encode()))
    conn.auto_draft=True;db.commit()
    run=svc.sync(db,conn,'2026-12-08')
    assert run.status=='completed' and run.imported==2
    records={r.kind:r for r in db.scalars(select(ExternalTransaction))}
    fee,receipt=records['服务费'],records['交易']
    vouchers={kind:db.get(models.Voucher,r.voucher_id) for kind,r in records.items()}
    assert all(v and v.status=='draft' and len(v.entries)==2 for v in vouchers.values())
    assert str(vouchers['服务费'].total_debit)=='0.03' and str(vouchers['交易'].total_credit)=='5.00'
    assert all(e.summary and e.account_id for v in vouchers.values() for e in v.entries)
    with pytest.raises(HTTPException):svc.ensure_postable(db,vouchers['服务费'])
    svc.review(db,fee,user.id);svc.ensure_postable(db,vouchers['服务费'])
    with pytest.raises(HTTPException,match='业务归属尚未核实'):svc.review(db,receipt,user.id)
    assert not receipt.voucher_fingerprint
    # 人工在普通凭证编辑页核实预收性质后，仍须显式复核；并非按到账确认收入。
    advance=db.scalar(select(models.Account).where(models.Account.code=='2203'))
    for e in vouchers['交易'].entries:
        if e.account_id!=conn.settings_json['funds_account_id']:e.account_id=advance.id;e.sub_account='已核实客户预收'
    db.commit();svc.review(db,receipt,user.id);svc.ensure_postable(db,vouchers['交易'])
    repeat=svc.sync(db,conn,'2026-12-08')
    assert repeat.imported==0 and repeat.duplicate==2 and db.query(models.Voucher).count()==2


def test_reads_do_not_initialize_accounts_or_local_rules_and_approved_template_is_reused(connected):
    db,t,_,_,conn=connected
    business_accounts(db,t);rule=approved_fee(db,t)
    row=import_rows(connected,[cash(type='服务费')])[0]
    count=db.query(models.SubAccount).count()
    p=svc.proposal(db,row)
    assert p['ready'] and p['rule_source']=='tenant_template' and p['rule_name']==rule.name
    assert any(e['sub_account']=='支付费用专用' for e in p['entries'])
    assert db.query(models.SubAccount).count()==count and conn.rules==[]
    svc.generate(db,[row.id]);assert db.query(models.SubAccount).count()>count


def test_semantic_mapping_survives_official_account_renumbering(connected):
    db,_,_,_,_=connected
    finance=db.scalar(select(models.Account).where(models.Account.name=='财务费用'));finance.code='5603';db.commit()
    row=import_rows(connected,[cash(type='服务费')])[0]
    p=svc.proposal(db,row)
    assert p['ready'] and any(e['account_code']=='5603' and e['debit']=='2.50' for e in p['entries'])


def test_existing_buyer_payment_fee_template_is_reused_without_copying(connected):
    db,t,_,_,_=connected;business_accounts(db,t)
    rule=approved_fee(db,t);rule.role='buyer';rule.event='payment_confirmed';db.commit()
    row=import_rows(connected,[cash(type='服务费')])[0]
    p=svc.proposal(db,row)
    assert p['ready'] and p['rule_source']=='tenant_template' and p['rule_name']==rule.name
    assert any(v['key']==rule.name for v in policies.catalog(db)['template_options'])


def test_buyer_policy_disabled_does_not_escape_through_neutral_default(connected):
    db,t,_,_,_=connected;row=import_rows(connected,[cash(type='服务费')])[0]
    code=db.scalar(select(FinancialRulePreset.code).where(FinancialRulePreset.standard=='small',FinancialRulePreset.signal=='银行手续费',FinancialRulePreset.role=='buyer'))
    db.add(FinancialRulePresetOverride(tenant_id=t.id,preset_code=code,disabled=True));db.commit()
    assert not svc.proposal(db,row)['ready']


def test_company_standard_change_selects_corresponding_shared_pack(connected):
    db,_,_,_,conn=connected
    row=import_rows(connected,[cash(type='服务费')])[0]
    before=svc.proposal(db,row)
    owner=cfg.company(db);owner.accounting_standard='企业会计准则';db.commit()
    after=svc.proposal(db,row)
    assert before['ready'] and after['ready'] and before['rule_href']!=after['rule_href']


def test_disabled_shared_policy_and_legacy_disable_are_not_silently_reenabled(connected):
    db,t,_,_,conn=connected;row=import_rows(connected,[cash(type='服务费')])[0]
    code=db.scalar(select(FinancialRulePreset.code).where(FinancialRulePreset.standard=='small',FinancialRulePreset.signal=='银行手续费',FinancialRulePreset.role=='neutral'))
    disabled=FinancialRulePresetOverride(tenant_id=t.id,preset_code=code,disabled=True);db.add(disabled);db.commit()
    assert not svc.proposal(db,row)['ready']
    db.delete(disabled);conn.rules=[dict(key='alipay_fee',name='历史默认',kind='手续费',direction='out',sub_account='手续费',enabled=False)];db.commit()
    assert not svc.proposal(db,row)['ready']


def test_shared_reference_follows_valid_enterprise_version_and_rejects_tax_split(connected):
    db,t,_,_,conn=connected;business_accounts(db,t)
    first=approved_fee(db,t)
    binding=dict(key='shared_fee',name='引用既有企业政策',kind='专用服务费',direction='out',enabled=True,template_source='tenant',template_key=first.name)
    cfg.save(db,'alipay',dict(expected_revision=conn.revision,rules=[binding]))
    row=import_rows(connected,[cash(type='专用服务费')])[0]
    assert svc.proposal(db,row)['rule_version']=='1'
    first.status='retired';db.commit();second=approved_fee(db,t,version=2,detail='新版企业费用明细')
    p=svc.proposal(db,row)
    assert p['ready'] and p['rule_version']=='2' and any(e['sub_account']=='新版企业费用明细' for e in p['entries'])
    second.lines=[*second.lines,dict(side='debit',account_code='2221',amount_basis='tax')];db.commit()
    assert not svc.proposal(db,row)['ready']
    with pytest.raises(HTTPException):cfg.save(db,'alipay',dict(expected_revision=conn.revision,rules=[binding]))


def test_duplicate_approved_rules_block_instead_of_falling_back(connected):
    db,t,_,_,_=connected;business_accounts(db,t)
    approved_fee(db,t,name='政策甲');approved_fee(db,t,name='政策乙')
    row=import_rows(connected,[cash(type='服务费')])[0]
    assert not svc.proposal(db,row)['ready'] and not svc.proposal(db,row)['entries']


def test_policy_change_invalidates_previous_review(connected):
    db,t,u,_,_=connected;row=import_rows(connected,[cash(type='服务费')])[0]
    result=svc.generate(db,[row.id]);voucher=db.get(models.Voucher,result[0]['voucher_id'])
    svc.review(db,row,u.id);svc.ensure_postable(db,voucher)
    approved_fee(db,t)
    with pytest.raises(HTTPException,match='规则'):svc.ensure_postable(db,voucher)


def test_catalog_and_reference_are_tenant_scoped_and_backup_keeps_stable_keys(connected):
    from app.routers import data_io
    db,t,_,_,conn=connected;business_accounts(db,t);rule=approved_fee(db,t)
    options=policies.catalog(db)['template_options']
    assert any(r['source']=='tenant' and r['key']==rule.name for r in options)
    set_current_tenant(t.id+1)
    assert not any(r['key']==rule.name for r in policies.catalog(db)['template_options'])
    set_current_tenant(t.id)
    binding=dict(key='shared',name='不复制分录',kind='服务费',direction='out',enabled=True,template_source='tenant',template_key=rule.name)
    cfg.save(db,'alipay',dict(expected_revision=conn.revision,rules=[binding]))
    raw=data_io.build_backup_zip(db)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        payload=json.loads(archive.read('data.json'));assert payload['version']==41
        data_io._restore(db,archive,payload)
    from app.transaction_models import TransactionConnection
    restored=db.scalar(select(TransactionConnection))
    assert restored.rules[0]['template_key']==rule.name and not restored.enabled
    assert not any('lines' in r for r in restored.rules)


def test_http_shared_library_preview_bulk_drafts_and_unresolved_review_guard(connected,ledger,monkeypatch):
    from tests.test_payments import http_app
    from app import auth_svc
    from app.transaction_router import router
    db,t,u,_,conn=connected;business_accounts(db,t)
    client=http_app(ledger,monkeypatch);client.app.include_router(router)
    headers={'Authorization':'Bearer '+auth_svc.make_token(u.id,t.id)}
    assert client.get('/api/company/transaction-rule-library').status_code==401
    library=client.get('/api/company/transaction-rule-library',headers=headers)
    assert library.status_code==200 and library.json()['copy_required'] is False
    records={r.kind:r for r in import_rows(connected,[cash(type='服务费'),cash(account_log_id='receipt-http',type='交易',direction='in',trans_amount='5')])}
    preview=client.get('/api/transaction-feed/'+records['服务费'].id+'/preview',headers=headers)
    assert preview.status_code==200 and preview.json()['proposal']['ready']
    generated=client.post('/api/transaction-feed/generate',headers=headers,json={'ids':[r.id for r in records.values()]})
    assert generated.status_code==200 and all(r['status']=='draft' for r in generated.json())
    assert client.post('/api/transaction-feed/'+records['交易'].id+'/review',headers=headers).status_code==409
    assert client.post('/api/transaction-feed/'+records['服务费'].id+'/review',headers=headers).status_code==200
    feed=client.get('/api/transaction-feed',headers=headers)
    assert feed.status_code==200 and all(r['rule_href'].startswith('/financial-rules?') for r in feed.json()['items'])
