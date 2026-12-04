"""自动默认方案使用真实SQL事务；全覆盖核验与可直接制证的模板分别计数。"""
from hashlib import sha256
from types import SimpleNamespace
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app.database import Base, get_db
from app import models, schemas
from app.financial_rules import (router, FinancialRule, FinancialRulePresetOverride, list_rule_packs,
                                 account_rule_coverage, match_system_preset)
from app.financial_automation import overview, prepare_defaults
from app.intake_account_rules import Evidence
from app.intake_models import IntakeDocument
from app.intake_router import complete_upload, UploadSelection
from app.routers.company import update_company, router as company_router
from app.seed_accounts import ACCOUNTS
from app.seed_financial_rules import seed_financial_rule_presets
from app.tenant import set_current_tenant, get_current_tenant


@pytest.fixture()
def ledger():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    previous = get_current_tenant(); set_current_tenant(1)
    try:
        with Session(engine) as db:
            company = models.CompanyInfo(tenant_id=1, name='合成测试企业', tax_number='TEST123',
                industry='软件信息技术', accounting_standard='小企业会计准则', taxpayer_kind='general')
            db.add(company)
            db.add_all(models.Account(tenant_id=1, code=c, name=n, category=k, direction=d) for c,n,k,d in ACCOUNTS)
            seed_financial_rule_presets(db); db.commit()
            yield db, company
    finally:
        set_current_tenant(previous);engine.dispose()


def count(db, table):
    return db.scalar(select(func.count()).select_from(table))


def test_read_only_baseline_exists_without_tenant_rule_initialization(ledger):
    db, _ = ledger
    before = (count(db, models.SubAccount), count(db, FinancialRule), count(db, models.OperationLog))
    first = overview(db); second = overview(db)
    assert first == second and first['ready'] and first['summary']['pending'] > 0
    assert first['version'].startswith(first['pack_version'])
    assert before == (count(db, models.SubAccount), count(db, FinancialRule), count(db, models.OperationLog))
    assert not db.new and not db.dirty


def test_safe_defaults_make_rules_usable_without_approving_copies_and_are_idempotent(ledger):
    db, company = ledger
    company.bank_name = '合成银行'; company.bank_account = '1000000000000001'; db.flush()
    account_ids = [(a.id,a.code,a.name) for a in db.scalars(select(models.Account))]
    result = prepare_defaults(db, 1, '/test'); assert result['created'] > 0
    db.commit()
    assert not prepare_defaults(db, 1, '/test')['created']
    assert count(db, FinancialRule) == 0
    assert [(a.id,a.code,a.name) for a in db.scalars(select(models.Account))] == account_ids
    rule = match_system_preset(db, Evidence('buyer','payment_confirmed',('办公用品',),()))
    assert rule and rule.lines[0]['sub_account_name'] == '办公费'
    assert overview(db)['summary']['pending'] == 0
    assert db.scalar(select(models.SubAccount).where(models.SubAccount.name=='合成银行'))
    assert count(db, models.OperationLog) == 1


def test_all_accounts_and_custom_children_have_real_controls_not_invented_journals(ledger):
    db, _ = ledger
    custom = models.Account(tenant_id=1,code='C001',name='企业专项暂记',category='asset',direction='debit')
    db.add(custom);db.flush()
    db.add(models.SubAccount(tenant_id=1,account_id=custom.id,code='C00101',name='项目甲'));db.commit()
    result = account_rule_coverage(db)
    assert result['policy_covered_count'] == result['account_count']
    assert result['policy_subaccount_count'] == result['subaccount_count']
    row = next(r for r in result['accounts'] if r['code']=='C001')
    assert row['rule_count'] == 0 and not row['auto_candidate']
    assert not row['policy']['auto_posting'] and row['policy']['checks']
    assert '尚无报表语义映射' in row['policy']['guidance']
    assert row['subaccounts'][0]['policy']['checks']


def test_stopped_details_and_disabled_packs_are_never_reenabled(ledger):
    db, _ = ledger
    parent = db.scalar(select(models.Account).where(models.Account.code=='6602'))
    stopped = models.SubAccount(tenant_id=1,account_id=parent.id,code='660201',name='办公费',is_active=False)
    db.add(stopped);prepare_defaults(db,1,'/test');db.commit()
    rule = next(r for r in list_rule_packs(db)['rules'] if r['signal']=='办公用品' and r['event']=='payment_confirmed')
    assert rule['activation_state']=='blocked'
    db.add(FinancialRulePresetOverride(tenant_id=1,preset_code=rule['code'],disabled=True));db.commit()
    version = overview(db)['version'];prepare_defaults(db,1,'/test');db.commit()
    assert not stopped.is_active
    assert count(db, FinancialRule) == 0 and overview(db)['version']==version
    assert next(r for r in list_rule_packs(db)['rules'] if r['code']==rule['code'])['activation_state']=='disabled'


def test_company_save_updates_scheme_and_vat_defaults_without_renumbering_old_chart(ledger):
    db, company = ledger
    old = overview(db)['version']; codes = [a.code for a in db.scalars(select(models.Account))]
    update_company(schemas.CompanyUpdate.model_validate({**schemas.CompanyOut.model_validate(company).model_dump(),
        'accounting_standard':'企业会计准则','taxpayer_kind':'small','industry':'批发和零售业'}),db)
    now = overview(db)
    assert now['version'] != old and now['standard']=='enterprise' and now['industry']=='trade'
    assert codes == [a.code for a in db.scalars(select(models.Account))]
    names = set(db.scalars(select(models.SubAccount.name)))
    assert '应交增值税' in names and '应交增值税（进项税额）' not in names
    assert count(db, FinancialRule)==0
    assert db.scalar(select(models.OperationLog.id).where(models.OperationLog.action=='企业自动财务方案更新'))


def test_approved_exception_stays_priority_and_changed_identity_requires_review(ledger):
    db, company = ledger
    prepare_defaults(db,1,'/test')
    preset = next(r for r in list_rule_packs(db)['rules'] if r['signal']=='办公用品' and r['event']=='payment_confirmed')
    exception = FinancialRule(tenant_id=1,name='企业办公例外',version=1,status='approved',signal=preset['signal'],
        role=preset['role'],event=preset['event'],lines=preset['lines'],rationale='企业已核定口径',company_tax_id='TEST123')
    db.add(exception);db.commit()
    assert next(r for r in list_rule_packs(db)['rules'] if r['code']==preset['code'])['activation_state']=='overridden'
    assert match_system_preset(db,Evidence('buyer','payment_confirmed',('办公用品',),())) is None
    company.tax_number='TEST456';db.commit()
    assert next(r for r in list_rule_packs(db)['rules'] if r['code']==preset['code'])['activation_state']=='blocked'
    assert exception.status=='approved' and exception.company_tax_id=='TEST123'


def test_tenant_scoped_and_unknown_profile_does_not_create_defaults(ledger):
    db, company = ledger
    with pytest.raises(HTTPException):prepare_defaults(db,2,'/test')
    company.accounting_standard='未选择';db.commit()
    assert not prepare_defaults(db,1,'/test')['created']
    result=overview(db)
    assert not result['ready'] and result['missing_profile'] and not result['summary']['rules']
    assert count(db,models.SubAccount)==0


def test_complete_upload_prepares_and_commits_defaults_even_when_business_is_exception(ledger,tmp_path):
    db, _ = ledger
    path=tmp_path/'synthetic.pdf';path.write_bytes(b'synthetic, not a real invoice')
    doc=IntakeDocument(tenant_id=1,sha256=sha256(path.read_bytes()).hexdigest(),original_name='synthetic.pdf',
        stored_path=str(path),mime_type='application/pdf',size_bytes=path.stat().st_size,document_type='unknown',
        extracted_fields={},status='needs_review',warnings=['合成未识别业务'])
    db.add(doc);db.commit()
    result=complete_upload(UploadSelection(document_ids=[doc.id]),db,SimpleNamespace(is_super_admin=True))
    assert result['status']!='draft' and count(db,models.Voucher)==0
    assert count(db,models.SubAccount)>0
    db.rollback()
    assert count(db,models.SubAccount)>0  # 单据仍为例外，安全明细准备已持久化。


def test_http_overview_then_company_save_requires_no_initialization_endpoint(ledger):
    db, company=ledger
    app=FastAPI();app.include_router(router);app.include_router(company_router)
    @app.middleware('http')
    async def user(request,call_next):
        set_current_tenant(1);request.state.user=SimpleNamespace(is_super_admin=True)
        return await call_next(request)
    app.dependency_overrides[get_db]=lambda:db
    with TestClient(app) as client:
        first=client.get('/api/financial-rules/automation');assert first.status_code==200
        assert first.json()['summary']['pending']>0 and count(db,models.SubAccount)==0
        payload=schemas.CompanyOut.model_validate(company).model_dump(mode='json')
        assert client.put('/api/company',json=payload).status_code==200
        final=client.get('/api/financial-rules/automation').json()
        assert final['summary']['pending']==0 and final['summary']['active']>0
        assert not client.get('/api/financial-rules').json()


@pytest.mark.parametrize('change', ['industry', 'taxpayer_kind', 'disabled'])
def test_effective_policy_changes_invalidate_old_intake_review(ledger,tmp_path,change):
    from datetime import date
    from app.intake_vouchers import create_draft
    from app.intake_guard import review_voucher, ensure_postable
    db, company=ledger
    path=tmp_path/'synthetic.dat';path.write_bytes(b'non-invoice synthetic source')
    doc=IntakeDocument(tenant_id=1,sha256=sha256(path.read_bytes()).hexdigest(),original_name='synthetic.dat',
        stored_path=str(path),mime_type='application/octet-stream',size_bytes=path.stat().st_size,
        document_type='unknown',extracted_fields={},warnings=[])
    db.add(doc);db.commit()
    debit=db.scalar(select(models.Account).where(models.Account.code=='6602'))
    credit=db.scalar(select(models.Account).where(models.Account.code=='2202'))
    voucher=create_draft(db,[doc.id],schemas.VoucherCreate(voucher_date=date(2026,12,4),status='draft',note='合成规则守卫验证',
        entries=[schemas.EntryIn(account_id=debit.id,debit=10),schemas.EntryIn(account_id=credit.id,credit=10)]))
    review=review_voucher(db,voucher.id,1)
    original_fingerprint=review.fingerprint
    ensure_postable(db,voucher)
    if change=='disabled':
        rule=next(r for r in list_rule_packs(db)['rules'] if r['activation_state']=='enabled')
        db.add(FinancialRulePresetOverride(tenant_id=1,preset_code=rule['code'],disabled=True))
    else:setattr(company,change,'商贸' if change=='industry' else 'small')
    db.commit()
    if change=='disabled':
        assert next(r for r in list_rule_packs(db)['rules'] if r['code']==rule['code'])['activation_state']=='disabled'
    with pytest.raises(HTTPException) as error:ensure_postable(db,voucher)
    assert error.value.status_code==409
    assert review.fingerprint==original_fingerprint
    assert voucher.status=='draft'
    renewed=review_voucher(db,voucher.id,2)
    assert renewed.fingerprint!=original_fingerprint and renewed.reviewer_id==2
    ensure_postable(db,voucher)
