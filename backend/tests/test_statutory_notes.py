from copy import deepcopy
from datetime import date
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import ValidationError
from sqlalchemy import select

from app import models
from app.database import get_db
from app.report_package import package_data
from app.report_disclosures import FactIn,FactsIn,save_disclosures
from app.statutory_notes import VERSION,NotesInput,NoteEvidence,build_notes,catalog,notes_workbook,router,workspace_preview,workspace_validate
from app.tenant import set_current_tenant
from tests.test_report_disclosures import ledger
from tests.test_report_package import complete


def post_account(db,name,amount,category='asset',tenant=1,detail='合成明细'):
    account=models.Account(tenant_id=tenant,code='S-'+str(tenant)+'-'+name,name=name,category=category,direction='debit')
    revenue=db.scalar(select(models.Account).where(models.Account.tenant_id==1,models.Account.name=='主营业务收入'))
    db.add(account);db.flush()
    voucher=models.Voucher(tenant_id=tenant,voucher_no='NOTE-'+name,voucher_date=date(2025,2,1),status='posted',total_debit=amount,total_credit=amount)
    db.add(voucher);db.flush();db.add_all([
        models.VoucherEntry(tenant_id=tenant,voucher_id=voucher.id,account_id=account.id,line_no=1,sub_account=detail,debit=amount),
        models.VoucherEntry(tenant_id=tenant,voucher_id=voucher.id,account_id=revenue.id,line_no=2,credit=amount)])
    db.commit();return account


def evidence(ident='receivables',closing='100'):
    return dict(rule_id=ident,source_ref='隔离实际台账-A',narrative='合成已核定政策、账龄与减值分析',complete=True,
        rows=[dict(item='一年以内',closing=closing,source_ref='aging-A')])


def test_catalog_has_specific_financial_insurance_group_and_small_templates_with_authority():
    templates=catalog();assert len(templates)>=55
    assert len({t['id'] for t in templates})==len(templates)
    assert len([t for t in templates if t['standards']==['small']])==8
    assert {'credit_risk','insurance_csm','group_unconsolidated','new_presentation'}<={t['id'] for t in templates}
    assert all(t['fields'] and t['example']['synthetic'] and 'mof.gov.cn' in t['source']['url'] for t in templates)
    templates[0]['title']='changed';assert catalog()[0]['title']!='changed'


def test_read_only_automatic_ledger_and_subledger_sources_are_deterministic(ledger):
    db,_=ledger;before=db.query(models.OperationLog).count();first=build_notes(db,2025);second=build_notes(db,2025)
    assert first==second and first['templates_version']==VERSION and not first['requirements_ready']
    cash=next(n for n in first['notes'] if n['id']=='cash')
    bank=next(r for r in cash['subledger_rows'] if r['name']=='银行存款')
    assert bank['opening']=='1000.00' and bank['closing']=='1280.00'
    assert bank['sources'] and all(r['entry_id'] for r in bank['sources'])
    unknown=next(n for n in first['notes'] if n['id']=='receivables')
    assert unknown['status']=='scope_review' and not unknown['required']
    assert not db.new and db.query(models.OperationLog).count()==before


def test_company_specific_additional_disclosure_has_source_without_disabling_required_rules(ledger):
    db,_=ledger
    before=build_notes(db,2025)
    assert not next(n for n in before['notes'] if n['id']=='additional_disclosures')['required']
    payload=NotesInput(year=2025,evidence=[NoteEvidence(rule_id='additional_disclosures',source_ref='企业专项批准与明细A',
        narrative='此处填写本企业特有事项及适用政策，不豁免其他强制披露。',complete=True)])
    data=build_notes(db,2025,payload)
    additional=next(n for n in data['notes'] if n['id']=='additional_disclosures')
    assert additional['required'] and additional['status']=='prepared' and additional['source']['url']
    assert data['pending'] and not data['requirements_ready']


def test_actual_receivable_triggers_numeric_evidence_cannot_be_replaced_by_generic_text(ledger):
    db,_=ledger;complete(db);post_account(db,'应收账款',100)
    data=build_notes(db,2025);row=next(n for n in data['notes'] if n['id']=='receivables')
    assert row['required'] and row['status']=='pending' and row['ledger_rows']
    assert any('明细' in p['reason'] for p in data['pending'] if p['rule_id']=='receivables')
    package=package_data(db,2025)
    assert package['statutory_blockers'] and not package['can_submit'] and not package['statutory_ready']
    payload=NotesInput(year=2025,scope_complete=True,evidence=[evidence()])
    result=build_notes(db,2025,payload);note=next(n for n in result['notes'] if n['id']=='receivables')
    assert note['status']=='prepared' and note['checks'][0]['passed']
    assert result['requirements_ready'] and not result['filing_ready']
    supplied=package_data(db,2025,notes_input=payload)
    assert supplied['statutory_ready'] and not supplied['statutory_blockers'] and supplied['can_submit']


def test_mismatched_rollforward_and_total_never_pass_readiness(ledger):
    db,_=ledger;complete(db);post_account(db,'固定资产',100)
    wrong=dict(rule_id='fixed_assets',source_ref='固定资产台账',complete=True,narrative='成本计量',
               rows=[dict(item='设备',opening='0',changes='80',closing='90')])
    result=workspace_preview(db,dict(year=2025,scope_complete=True,evidence=[wrong]))
    note=next(n for n in result['notes'] if n['id']=='fixed_assets')
    assert len([c for c in note['checks'] if not c['passed']])>=2
    assert not result['requirements_ready']
    fixed=deepcopy(wrong);fixed['rows']=[dict(item='设备',opening='0',changes='100',closing='100')]
    # 数值归集正确不替代资产政策事实；新增固定资产后须确认原先未适用的政策。
    assert not workspace_preview(db,dict(year=2025,scope_complete=True,evidence=[fixed]))['requirements_ready']
    save_disclosures(FactsIn(facts=[FactIn(key='asset_measurement_policy',value='合成设备按成本计量并已核验使用寿命及折旧方法',status='confirmed',basis='已核对资产卡片及董事会政策')]),year=2025,db=db)
    assert workspace_preview(db,dict(year=2025,scope_complete=True,evidence=[fixed]))['requirements_ready']
    false_opening=deepcopy(fixed);false_opening['rows']=[dict(item='设备',opening='500',changes='-400',closing='100')]
    numeric=workspace_preview(db,dict(year=2025,scope_complete=True,evidence=[false_opening]))
    assert not numeric['requirements_ready'] and any('期初' in p['reason'] for p in numeric['pending'])


def test_current_complete_scope_is_required_even_when_all_known_ledger_notes_prepared(ledger):
    db,_=ledger;complete(db);result=build_notes(db,2025)
    assert not result['requirements_ready'] and any(p['rule_id']=='scope' for p in result['pending'])
    assert build_notes(db,2025,NotesInput(year=2025,scope_complete=True))['requirements_ready']


def test_financial_insurance_and_consolidated_scope_cannot_be_filled_by_narrative_only(ledger):
    db,_=ledger;company,_=complete(db);company.industry='保险业';db.commit()
    result=build_notes(db,2025,NotesInput(year=2025,consolidated=True,scope_complete=True))
    required={n['id'] for n in result['notes'] if n['required']}
    assert {'credit_risk','liquidity_risk','insurance_rollforward','insurance_judgements','group_scope','group_nci'}<=required
    assert not result['requirements_ready']
    body=evidence('credit_risk');body['rows']=[dict(item='只有名称')]
    result=build_notes(db,2025,NotesInput(year=2025,scope_complete=True,evidence=[body]))
    credit=next(n for n in result['notes'] if n['id']=='credit_risk')
    assert any('定量字段' in text for text in credit['missing'])


def test_small_standard_and_serious_loss_select_eight_items_and_guard_financial_misuse(ledger):
    db,post=ledger;company,_=complete(db);company.accounting_standard='小企业会计准则';db.commit()
    ordinary=build_notes(db,2025)
    assert len([n for n in ordinary['notes'] if n['id'].startswith('small_')])==8
    assert not next(n for n in ordinary['notes'] if n['id']=='additional_disclosures')['required']
    assert not next(n for n in ordinary['notes'] if n['id']=='small_going_concern')['required']
    post(2025,'管理费用','银行存款',200);db.commit()
    serious=build_notes(db,2025)
    assert next(n for n in serious['notes'] if n['id']=='small_going_concern')['required']
    company.industry='银行业';db.commit()
    assert any('小企业' in error for error in build_notes(db,2025)['errors'])


@pytest.mark.parametrize('listing,year,expected',[('nonlisted',2029,False),('nonlisted',2030,True),('domestic_listed',2029,True),('cross_listed',2027,True),('early_adopter',2026,True)])
def test_new_presentation_disclosure_rules_follow_effective_cohort(ledger,listing,year,expected):
    db,_=ledger
    result=build_notes(db,year,NotesInput(year=year,listing_status=listing))
    assert next(n for n in result['notes'] if n['id']=='new_presentation')['required']==expected
    assert result['presentation_version']==('财会〔2026〕11号' if expected else '财会〔2014〕7号')
    if expected:assert not result['requirements_ready']


def test_unspecified_future_listing_and_cross_tenant_amounts_do_not_silently_pass(ledger):
    db,_=ledger;post_account(db,'应收账款',100);post_account(db,'应收账款',999,tenant=2)
    result=build_notes(db,2025);row=next(n for n in result['notes'] if n['id']=='receivables')
    assert sum(float(r['closing']) for r in row['subledger_rows'])==100
    assert build_notes(db,2027)['errors']


@pytest.mark.parametrize('bad',[
    dict(year=2025,scope_complete='yes'),dict(year=2025,ready=True),dict(year=2025,api_key='secret'),
    dict(year=2025,evidence=[dict(rule_id='unknown',source_ref='docs')]),
    dict(year=2025,evidence=[dict(rule_id='receivables',source_ref='docs',rows=[dict(item='A',closing='NaN')])]),
    dict(year=2025,evidence=[dict(rule_id='receivables',source_ref='docs',rows=[dict(item='A',closing=True)])]),
])
def test_backup_workspace_schema_validation_is_strict_and_does_not_read_db(bad):
    with pytest.raises(ValidationError):workspace_validate(bad)


def test_real_http_preview_export_and_anonymous_guard(ledger):
    db,_=ledger;complete(db);app=FastAPI();app.include_router(router);app.dependency_overrides[get_db]=lambda:db
    @app.middleware('http')
    async def context(request,call_next):
        set_current_tenant(1)
        if request.headers.get('X-Test-Auth'):request.state.user=SimpleNamespace(is_super_admin=True)
        return await call_next(request)
    with TestClient(app) as http:
        assert http.get('/api/reports/statutory-notes/catalog').status_code==401
        response=http.get('/api/reports/statutory-notes/catalog',headers={'X-Test-Auth':'yes'})
        assert response.status_code==200 and len(response.json()['templates'])>=55
        payload=dict(year=2025,scope_complete=True)
        preview=http.post('/api/reports/statutory-notes/preview',json=payload,headers={'X-Test-Auth':'yes'})
        assert preview.status_code==200 and preview.json()['requirements_ready']
        download=http.post('/api/reports/statutory-notes/export-excel',json=payload,headers={'X-Test-Auth':'yes'})
        book=load_workbook(BytesIO(download.content));assert '事项附注模板' in book.sheetnames and '自动明细与凭证' in book.sheetnames


def test_workbook_external_text_is_never_an_executable_formula(ledger):
    db,_=ledger;result=build_notes(db,2025)
    result['notes'][0]['title']='=HYPERLINK("https://example.invalid")'
    book=load_workbook(BytesIO(notes_workbook(result)))
    assert book['事项附注模板']['A2'].data_type=='s'
