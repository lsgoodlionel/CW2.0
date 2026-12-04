from datetime import date
from decimal import Decimal
import hashlib
import pytest
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from app import models,schemas
from app.database import Base
from app.intake_models import IntakeDocument
from app.contract_accounting import calculate
from app.intake_service import extract_xml_fields,extract_text_fields,recognize
from app.intake_draft_proposal import draft_proposal
from app.intake_vouchers import create_draft
from app.tenant import set_current_tenant,get_current_tenant

@pytest.fixture
def contract_db(tmp_path):
    previous=get_current_tenant();set_current_tenant(1)
    engine=create_engine('sqlite://');Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(models.CompanyInfo(tenant_id=1,name='合成企业',tax_number='OUR',accounting_standard='企业会计准则',bank_name='合成银行',bank_account='100000000001'))
        db.add(models.Customer(tenant_id=1,name='合成客户',tax_number='THEIR'))
        for code,name,category,direction in [('SETTLE','合同结算','asset','debit'),('REVENUE','主营业务收入','profit','credit'),('COST','主营业务成本','profit','debit'),('PERFORM','合同履约成本','asset','debit'),('PROVISION','预计负债','liability','credit'),('LIABLE','合同负债','liability','credit'),('PAYABLE','其他应付款','liability','credit'),('BANK','银行存款','asset','debit')]:
            db.add(models.Account(tenant_id=1,code=code,name=name,category=category,direction=direction))
        db.commit();yield db,tmp_path
    set_current_tenant(previous);engine.dispose()

def fields(operation='revenue'):
    return dict(attachment_type='合同',contract_no='PUBLIC-EXAMPLE',seller_name='合成企业',seller_tax_id='OUR',buyer_name='合成客户',buyer_tax_id='THEIR',contract_operation=operation,recognition_on='2026-11-20',contract_price='7000',cumulative_cost='3000',remaining_cost='2000',prior_revenue='2100',prior_cumulative_cost='2000',prior_loss_provision='0',progress_method='cost_to_cost',performance_pattern='over_time',progress_evidence_no='PROGRESS-1',cost_evidence_no='COST-1',prior_balance_evidence_no='LEDGER-1',tax_basis='no_tax_in_scope')

def document(db,path,values,tenant=1,suffix='a'):
    raw=('<?xml version="1.0" encoding="UTF-8"?><Evidence>'+''.join(f'<{k}>{v}</{k}>' for k,v in values.items())+'</Evidence>').encode()
    source=path/(suffix+'.xml');source.write_bytes(raw)
    extracted,kind,warnings=recognize(source,'xml')
    row=IntakeDocument(tenant_id=tenant,sha256=hashlib.sha256(raw).hexdigest(),original_name=source.name,stored_path=str(source),mime_type='application/xml',size_bytes=len(raw),document_type=kind,extracted_fields=extracted,warnings=warnings)
    db.add(row);db.flush();return row

def test_actual_xml_to_balanced_contract_draft_preserves_posting_review(contract_db):
    db,path=contract_db;doc=document(db,path,fields());proposal=draft_proposal(db,[doc.id],allow_model=False)
    assert proposal['ready_to_save'],proposal['missing']
    assert proposal['contract_calculation']['calculations']['current_revenue']=='2100.00'
    assert sum(Decimal(e['debit']) for e in proposal['entries'])==sum(Decimal(e['credit']) for e in proposal['entries'])==2100
    assert proposal['voucher_date']=='2026-11-20' and proposal['customer_id']
    voucher=create_draft(db,[doc.id],schemas.VoucherCreate(voucher_date=date(2026,11,20),note=proposal['note'],customer_id=proposal['customer_id'],entries=proposal['entries'],status='draft'))
    assert voucher.status=='draft' and len(voucher.entries)==2
    from app.intake_guard import IntakePostingReview
    review=db.scalar(select(IntakePostingReview).where(IntakePostingReview.voucher_id==voucher.id))
    assert review is not None and review.fingerprint=='' and review.reviewed_at is None
    assert all(e.sub_account=='PUBLIC-EXAMPLE' for e in voucher.entries)

@pytest.mark.parametrize('change,reason',[
    ({'progress_evidence_no':''},'证据编号'),({'tax_basis':''},'税务影响'),({'seller_tax_id':'OTHER'},'本企业'),({'performance_pattern':'point_in_time'},'时段履约'),({'prior_revenue':'6000'},'低于前期'),({'recognition_on':''},'实际履约'),
])
def test_contract_only_or_missing_facts_do_not_confirm_revenue(contract_db,change,reason):
    db,path=contract_db;values=fields();values.update(change);doc=document(db,path,values)
    result=draft_proposal(db,[doc.id],allow_model=False)
    assert not result['ready_to_save']
    assert reason in '；'.join(result['missing'])
    assert db.scalar(select(models.Voucher.id)) is None

def test_plain_contract_never_treated_as_performance_report(contract_db):
    db,path=contract_db;values=fields();values.pop('contract_operation');doc=document(db,path,values)
    result=draft_proposal(db,[doc.id],allow_model=False)
    assert not result['ready_to_save'] and not result['entries']

def test_small_standard_and_semantic_conflicts_are_blocked(contract_db):
    db,path=contract_db;doc=document(db,path,fields());company=db.scalar(select(models.CompanyInfo))
    company.accounting_standard='小企业会计准则';db.flush()
    result=draft_proposal(db,[doc.id],allow_model=False);assert not result['ready_to_save']
    company.accounting_standard='企业会计准则';db.scalar(select(models.Account).where(models.Account.name=='合同结算')).direction='credit';db.flush()
    result=draft_proposal(db,[doc.id],allow_model=False)
    assert not result['ready_to_save'] and any('余额方向' in x for x in result['missing'])

def test_cost_and_loss_generic_arithmetic_does_not_depend_on_gold_case_ids():
    cost=calculate('cost',dict(fields('cost'),cumulative_cost='1234.56',prior_cumulative_cost='1000.00'));assert cost['lines'][0]['amount']=='234.56'
    loss=calculate('loss_adjustment',dict(fields(),contract_price='4000',cumulative_cost='3000',remaining_cost='2000',prior_loss_provision='600'))
    assert loss['lines']==[dict(account_name='预计负债',side='debit',amount='200.00'),dict(account_name='主营业务成本',side='credit',amount='200.00')]
    with pytest.raises(ValueError):calculate('revenue',dict(fields(),remaining_cost='NaN'))

def test_platform_partial_result_never_invents_cash_or_bank(contract_db):
    db,path=contract_db;values=dict(fields('agent_card'),card_receipts='250000',commission_rate='0.04',agent_judgment='agent')
    doc=document(db,path,values);result=draft_proposal(db,[doc.id],allow_model=False)
    assert result['contract_calculation']['calculations']['commission']=='10000.00'
    assert not result['ready_to_save'] and not result['entries']
    assert any('实际收款回单' in x for x in result['missing'])

def test_chinese_labeled_report_keeps_source_and_does_not_guess_contract_event():
    extracted=extract_text_fields('合同会计事件：收入确认\n履约义务模式：时段履约\n进度计量方法：成本法\n累计实际成本：3000\n相关税费口径：不考虑相关税费','synthetic:contract')
    assert extracted['contract_operation']['value']=='revenue'
    assert extracted['contract_operation']['source']=='synthetic:contract' and extracted['contract_operation']['position']
    assert extracted['performance_pattern']['value']=='over_time'
    split=calculate('agent_card',dict(agent_judgment='agent',card_receipts='200000',commission_rate='5%'))
    assert split['calculations']['commission']=='10000.00'
    assert 'contract_operation' not in extract_text_fields('合同总价7000元，预计项目完工。','synthetic:contract')
    xml=extract_xml_fields(b'<Report><contract_operation>cost</contract_operation><contract_price>7000</contract_price></Report>')
    assert xml['contract_operation']['value']=='cost'


def test_platform_with_actual_matching_receipt_generates_balanced_three_lines(contract_db):
    db,path=contract_db
    bank=db.scalar(select(models.Account).where(models.Account.name=='银行存款'))
    db.add(models.SubAccount(tenant_id=1,account_id=bank.id,code='BANK-1',name='合成银行'));db.flush()
    source=document(db,path,dict(fields('agent_card'),card_receipts='250000',commission_rate='0.04',agent_judgment='agent'))
    receipt=document(db,path,dict(attachment_type='银行回单',contract_no='PUBLIC-EXAMPLE',payer_name='合成客户',payer_tax_id='THEIR',payee_name='合成企业',payee_tax_id='OUR',payee_account='100000000001',payee_bank='合成银行',transaction_on='2026-11-20',transaction_amount='250000',transaction_status='成功',transaction_no='TX-1',receipt_no='R-1'),suffix='receipt')
    result=draft_proposal(db,[source.id,receipt.id],allow_model=False)
    assert result['ready_to_save'],result['missing']
    assert len(result['entries'])==3
    assert sum(Decimal(e['debit']) for e in result['entries'])==sum(Decimal(e['credit']) for e in result['entries'])==250000
    assert next(e for e in result['entries'] if e['account_id']==bank.id)['sub_account']=='合成银行'
    receipt.extracted_fields={**receipt.extracted_fields,'transaction_amount':{'value':'200000'}}
    result=draft_proposal(db,[source.id,receipt.id],allow_model=False)
    assert not result['ready_to_save'] and any('金额不一致' in x for x in result['missing'])


def test_duplicate_contract_event_and_other_tenant_source_do_not_save(contract_db):
    from fastapi import HTTPException
    db,path=contract_db;doc=document(db,path,fields());result=draft_proposal(db,[doc.id],allow_model=False)
    create_draft(db,[doc.id],schemas.VoucherCreate(voucher_date=date(2026,11,20),note=result['note'],customer_id=result['customer_id'],entries=result['entries'],status='draft'))
    duplicate=document(db,path,dict(fields(),spmc='副本附件'),suffix='copy')
    result=draft_proposal(db,[duplicate.id],allow_model=False)
    assert not result['ready_to_save'] and any('已有凭证' in x for x in result['missing'])
    other=document(db,path,dict(fields(),contract_no='OTHER-TENANT'),tenant=2,suffix='other')
    with pytest.raises(HTTPException) as exc:draft_proposal(db,[other.id],allow_model=False)
    assert exc.value.status_code==404


def test_inactive_existing_contract_detail_is_preserved_and_blocked(contract_db):
    db,path=contract_db;account=db.scalar(select(models.Account).where(models.Account.name=='合同结算'))
    db.add(models.SubAccount(tenant_id=1,account_id=account.id,name='PUBLIC-EXAMPLE',code='EXISTING',is_active=False));db.flush()
    doc=document(db,path,fields());result=draft_proposal(db,[doc.id],allow_model=False)
    assert not result['ready_to_save'] and any('合同明细停用' in x for x in result['missing'])


def test_contract_algorithm_upgrade_invalidates_existing_review(contract_db,monkeypatch):
    from fastapi import HTTPException
    from app import contract_accounting
    from app.intake_guard import review_voucher,ensure_postable
    db,path=contract_db;doc=document(db,path,fields());proposal=draft_proposal(db,[doc.id],allow_model=False)
    voucher=create_draft(db,[doc.id],schemas.VoucherCreate(voucher_date=date(2026,11,20),note=proposal['note'],customer_id=proposal['customer_id'],entries=proposal['entries'],status='draft'))
    review=review_voucher(db,voucher.id,7);old=review.fingerprint
    ensure_postable(db,voucher)
    monkeypatch.setattr(contract_accounting,'VERSION','future-contract-rule')
    with pytest.raises(HTTPException) as exc:ensure_postable(db,voucher)
    assert exc.value.status_code==409 and review.fingerprint==old
    review_voucher(db,voucher.id,7)
    assert review.fingerprint!=old
    ensure_postable(db,voucher)


def test_contract_complete_upload_real_http_idempotent_and_unreviewed_post_blocked(tmp_path,monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.config import settings
    from app.database import get_db
    from app.intake_router import router as intake_router
    from app.routers.vouchers import router as voucher_router
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine);sessions=sessionmaker(bind=engine)
    app=FastAPI();app.include_router(intake_router);app.include_router(voucher_router)
    app.dependency_overrides[get_db]=lambda:sessions()
    monkeypatch.setattr(settings,'upload_dir',str(tmp_path))
    with sessions() as db:
        db.add(models.CompanyInfo(tenant_id=1,name='合成企业',tax_number='OUR',accounting_standard='企业会计准则',industry='建筑业',taxpayer_kind='general'))
        db.add(models.Customer(tenant_id=1,name='合成客户',tax_number='THEIR'))
        db.add_all([models.Account(tenant_id=1,code='SETTLE',name='合同结算',category='asset',direction='debit'),models.Account(tenant_id=1,code='REVENUE',name='主营业务收入',category='profit',direction='credit'),models.Account(tenant_id=1,code='COST',name='主营业务成本',category='profit',direction='debit'),models.Account(tenant_id=1,code='PERFORM',name='合同履约成本',category='asset',direction='debit'),models.Account(tenant_id=1,code='PROVISION',name='预计负债',category='liability',direction='credit')]);db.commit()
    client=TestClient(app)
    def upload(values,name):
        raw=('<?xml version="1.0" encoding="UTF-8"?><Evidence>'+''.join(f'<{k}>{v}</{k}>' for k,v in values.items())+'</Evidence>').encode()
        response=client.post('/api/intake/documents',files={'file':(name,raw,'application/xml')})
        assert response.status_code==201,response.text
        return response.json()['id']
    ident=upload(fields(),'contract.xml')
    result=client.post('/api/intake/groups/complete-upload',json={'document_ids':[ident]})
    assert result.status_code==200,result.text
    body=result.json();assert body['status']=='draft',body
    voucher_id=body['voucher_id']
    again=client.post('/api/intake/groups/complete-upload',json={'document_ids':[ident]})
    assert again.json()['voucher_id']==voucher_id and again.json()['existing'] is True
    # 使用已有凭证接口，未明确复核不可改成过账状态。
    with sessions() as db:
        voucher=db.get(models.Voucher,voucher_id)
        assert voucher.status=='draft' and voucher.total_debit==Decimal('2100')
        payload=dict(voucher_date='2026-11-20',note=voucher.note,status='posted',customer_id=voucher.customer_id,
            entries=[dict(account_id=e.account_id,sub_account=e.sub_account,summary=e.summary,debit=str(e.debit),credit=str(e.credit)) for e in voucher.entries])
    blocked=client.put(f'/api/vouchers/{voucher_id}',json=payload)
    assert blocked.status_code==409,blocked.text
    review=client.post(f'/api/intake/vouchers/{voucher_id}/review')
    assert review.status_code==200,review.text
    posted=client.put(f'/api/vouchers/{voucher_id}',json=payload)
    assert posted.status_code==200 and posted.json()['status']=='posted',posted.text
    incomplete=upload(dict(fields(),contract_no='MISSING-PROGRESS',progress_evidence_no=''),'missing.xml')
    partial=client.post('/api/intake/groups/complete-upload',json={'document_ids':[incomplete]})
    assert partial.status_code==200 and partial.json()['status']!='draft'
    assert any('证据编号' in x for x in partial.json()['issues'])
    with sessions() as db:assert len(list(db.scalars(select(models.Voucher))))==1
    bulk_ids=[upload(dict(fields('cost'),contract_no='COST-C'), 'cost.xml'),
        upload(dict(fields('loss_adjustment'),contract_no='LOSS-C',contract_price='4000',prior_loss_provision='600'),'loss.xml')]
    bulk=client.post('/api/intake/groups/complete-upload',json={'document_ids':bulk_ids})
    assert bulk.status_code==200 and bulk.json()['draft_count']==2,bulk.text
    assert all(x['status']=='draft' for x in bulk.json()['items'])
    repeated=client.post('/api/intake/groups/complete-upload',json={'document_ids':bulk_ids})
    assert repeated.json()['draft_count']==2 and all(x['existing'] for x in repeated.json()['items'])
    with sessions() as db:assert len(list(db.scalars(select(models.Voucher))))==3
    engine.dispose()
