"""匿名回放不能改变账套科目含义，不能把真实识别警告或资金角色丢掉。"""
from datetime import date
from decimal import Decimal
from pathlib import Path
import json
import os
import runpy
from unittest.mock import patch

with patch.dict(os.environ):
    REPLAY=runpy.run_path(str(Path(__file__).with_name('replay-new-business.py')))


def payload():
    return dict(company=dict(name='秘密企业名称',tax_number='SECRET-TAX',accounting_standard='小企业会计准则',bank_name='秘密银行分支',bank_account='123456789'),
        customers=[],accounts=[
            dict(code='5602',name='管理费用',category='profit',direction='debit',is_active=True),
            dict(code='5402',name='其他业务成本',category='profit',direction='debit',is_active=False),
            dict(code='9999-SECRET',name='秘密项目科目',category='asset',direction='credit',is_active=True)],
        sub_accounts=[dict(account_code='5602',name='办公费',is_active=False,sort_no=8),
                      dict(account_code='9999-SECRET',name='秘密项目明细',is_active=True)])


def test_current_official_chart_and_custom_relationships_survive_masking():
    mask=REPLAY['Mask']()
    original=payload()
    original['customers']=[dict(name='秘密项目明细',tax_number='SECRET-PARTY')]
    company,customers,accounts,subs=REPLAY['build_master'](original,mask)
    assert accounts[0]==dict(code='5602',name='管理费用',category='profit',direction='debit',is_active=True)
    assert accounts[1]==dict(code='5402',name='其他业务成本',category='profit',direction='debit',is_active=False)
    assert accounts[2]['category']=='asset' and accounts[2]['direction']=='credit' and accounts[2]['is_active']
    assert accounts[2]['code']!='9999-SECRET' and accounts[2]['name']!='秘密项目科目'
    assert subs[1]['account_code']==accounts[2]['code']
    assert not subs[0]['is_active'] and subs[0]['sort_no']==8
    assert subs[1]['name']==customers[0]['name']==mask.value('payee_name','秘密项目明细')
    assert company['bank_name']==mask.value('payer_bank','秘密银行分支')
    assert company['bank_account']==mask.value('payee_account','123456789')
    weak=REPLAY['entries']([dict(account_code='5602',sub_account='办公费',debit='20',credit='0'),
        dict(account_code='9999-SECRET',sub_account='秘密项目明细',debit='0',credit='20')],mask)
    assert weak[0][0]=='5602' and weak[1][0]==accounts[2]['code']
    assert weak[1][1]==subs[1]['name']
    assert '秘密' not in json.dumps([company,accounts,subs,weak],ensure_ascii=False,default=str)
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app import models
    from app.tenant import set_current_tenant
    engine=create_engine('sqlite://');set_current_tenant(1)
    try:
        REPLAY['seed'](engine,(company,[],accounts,subs))
        with Session(engine) as db:
            assert not db.query(models.SubAccount).filter_by(name='办公费').one().is_active
            assert db.query(models.SubAccount).filter_by(name='办公费').one().sort_no==8
            custom=db.query(models.SubAccount).filter_by(name=subs[1]['name']).one()
            assert db.get(models.Account,custom.account_id).code==accounts[2]['code']
    finally:
        set_current_tenant(None);engine.dispose()


def test_tax_rate_roles_settlement_and_warnings_are_not_dropped_or_fabricated():
    mask=REPLAY['Mask']()
    raw={k:{'value':v,'original_text':'不要输出原文'} for k,v in dict(
        principal_name='秘密企业名称',principal_tax_id='SECRET-TAX',agent_name='秘密代理',agent_tax_id='SECRET-AGENT',
        tax_rate='0.13',net_amount='100',tax_amount='13',total_amount='113',
        settlement_origin='原凭证001',settlement_kind='分次付款',settlement_line='2',
        difference_type='本期结算差价').items()}
    masked=mask.fields(raw)
    assert masked['principal_tax_id']['value']==mask.alias('TAX','SECRET-TAX')
    assert masked['principal_name']['value']==mask.alias('单位','秘密企业名称')
    assert masked['tax_rate']['value']=='0.13'
    assert Decimal(masked['net_amount']['value'])+Decimal(masked['tax_amount']['value'])==Decimal(masked['total_amount']['value'])
    assert masked['settlement_kind']['value']=='分次付款' and masked['settlement_line']['value']=='2'
    assert '不要输出原文' not in json.dumps(masked,ensure_ascii=False)
    warns=REPLAY['warning_types'](['价税合计与未税金额、税额不一致，请核对原件','SECRET-SENSITIVE-WARNING'])
    assert warns[0]=='价税合计与未税金额、税额不一致，请核对原件'
    assert 'SECRET' not in json.dumps(warns)


def test_mixed_tax_identifiers_and_amount_invariants_remain_consistent():
    mask=REPLAY['Mask']()
    raw=json.dumps([dict(tax_type='印花税',period='2026-01',amount='12.00',origin_no='SECRET-ORIGIN'),
                    dict(tax_type='税收滞纳金',period='2026-01',amount='1.00',origin_no='')])
    rows=json.loads(mask.value('tax_items',raw))
    assert rows[0]['period']=='2054-01'
    assert sum(Decimal(r['amount']) for r in rows)==REPLAY['money']('13')
    assert rows[0]['origin_no']==mask.value('accrual_voucher_no','SECRET-ORIGIN')
    assert rows[1]['origin_no']==''


def test_saved_completeness_is_computed_from_real_saved_voucher_fields(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.database import Base
    from app import models
    from app.tenant import set_current_tenant
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            assert REPLAY['draft_integrity'](db)==[]
            voucher=models.Voucher(tenant_id=1,voucher_no='CHECK',voucher_date=date(2026,1,1),status='draft')
            db.add(voucher);db.flush()
            result=REPLAY['draft_integrity'](db)[0]
            assert not result['complete'] and not result['checks']['summary']
            assert not result['checks']['accounts'] and not result['checks']['attachments']
    finally:
        set_current_tenant(None);engine.dispose()


def test_prior_ledger_excludes_target_shared_source_unposted_same_day_and_future():
    docs={'D':dict(extracted_fields={'transaction_on':{'value':'2026-01-15'}})}
    def row(ref,**changes):
        return dict(ref=ref,group=ref,date='2026-01-01',status='posted',hashes=['prior-'+ref],hashes_complete=True,**changes)
    target=row('target');target['group']='G-TARGET'
    shared=row('shared');shared['hashes']=['current-source']
    same=row('same');same['date']='2026-01-15'
    future=row('future');future['date']='2026-01-16'
    draft=row('draft');draft['status']='draft'
    missing=row('missing');missing['hashes_complete']=False
    context=dict(document_hashes={'D':'current-source'},vouchers=[row('valid'),target,shared,same,future,draft,missing])
    selected,audit=REPLAY['select_prior_ledger'](context,docs,['D'],'G-TARGET')
    assert [r['ref'] for r in selected]==['valid']
    assert audit['excluded']==dict(target=1,shared_source=1,same_day_or_future=2,not_posted=1,incomplete_source=1)
    # 仅有开票日不足以获得历史窗口，不能把已知历史答案倒灌进来。
    docs['D']['extracted_fields']={'issued_on':{'value':'2026-01-15'}}
    assert REPLAY['select_prior_ledger'](context,docs,['D'],'G-TARGET')[0]==[]


def test_prior_context_imports_only_past_masked_ledger_and_never_saves_target(tmp_path,monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app import models
    from app.tenant import set_current_tenant
    engine=create_engine('sqlite://');set_current_tenant(1)
    mask=REPLAY['Mask']();original=payload()
    original['accounts'].extend([dict(code='1002',name='银行存款',category='asset',direction='debit',is_active=True),
                                dict(code='4001',name='实收资本',category='equity',direction='credit',is_active=True)])
    master=REPLAY['build_master'](original,mask)
    try:
        REPLAY['seed'](engine,master)
        context=dict(document_hashes={'D':'CURRENT'},links=[],vouchers=[dict(ref='V-PRIOR',group='G-PRIOR',
            date='2026-01-01',status='posted',hashes=['OTHER'],hashes_complete=True,voucher_no='REF000001',
            note='股东出资',customer_name=None,entries=[dict(line_no=1,account_code='1002',sub_account='',debit='7.00',credit='0',summary='股东出资'),
                dict(line_no=2,account_code='4001',sub_account='',debit='0',credit='7.00',summary='股东出资')])])
        docs={'D':dict(document_type='payment',warnings=[],extracted_fields={'transaction_on':{'value':'2026-01-15'},
            'transaction_amount':{'value':'7.00'},'payer_name':{'value':master[0]['name']}})}
        # 该函数的所有命名空间均在runpy返回字典内，禁止普通自动保存入口。
        globals_=REPLAY['prior_ledger_preview'].__globals__
        monkeypatch.setitem(globals_,'complete_upload',lambda *a,**k:(_ for _ in ()).throw(AssertionError('cannot save')))
        with Session(engine) as db:
            result=REPLAY['prior_ledger_preview'](db,tmp_path,docs,['D'],'G-TARGET',context)
            assert result['status']=='context_preview' and result['context']['preview_only']
            assert result['context']['prior_count']==1 and result['saved_drafts']==[]
            assert db.query(models.Voucher).filter_by(status='draft').count()==0
            prior=db.query(models.Voucher).filter_by(status='posted').one()
            assert prior.voucher_no=='REF000001' and len(prior.entries)==2
    finally:
        set_current_tenant(None);engine.dispose()
