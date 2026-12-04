import io
from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select
from app import models
from app.database import get_db
from app.report_package import package_data, router, workbook
from app.report_disclosures import FactsIn,FactIn,save_disclosures,disclosure_data
from app.company_staff import apply_staff,resolve,options
from app.tenant import set_current_tenant
from tests.test_report_disclosures import ledger


def complete(db):
    facts=[]
    for fact in disclosure_data(db,2025)['facts']:
        if not fact['required']:continue
        value=True if fact['kind']=='boolean' else '已核对合成业务明细及准则披露要求'
        if fact['key'] in {'eps_applicable','opening_adjustments_applicable'}:value=False
        if fact['key']=='approval_date':value='2026-03-31'
        facts.append(FactIn(key=fact['key'],value=value,status='confirmed',basis='合成完整事实及全年台账核验'))
    save_disclosures(FactsIn(facts=facts),year=2025,db=db)
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==1))
    employee=models.Employee(tenant_id=1,name='合成主管',employee_no='TEST-001',status='active')
    employee.positions.append(models.EmployeePosition(tenant_id=1,position='会计主管',role_type='management'))
    db.add(employee);db.flush();company.accountant=employee.name;company.accountant_employee_id=employee.id;db.commit()
    return company,employee


def client(db,employee):
    app=FastAPI();app.include_router(router);app.dependency_overrides[get_db]=lambda:db
    @app.middleware('http')
    async def user(request,call_next):
        set_current_tenant(1)
        reviewer=request.headers.get('X-Actor')=='reviewer'
        # 超管权限也不能替代企业主管本人绑定；测试额外验证未绑定管理员403。
        request.state.user=SimpleNamespace(id=2 if reviewer else 1,username='supervisor' if reviewer else 'preparer',
            display_name='主管' if reviewer else '制表人',employee_id=employee.id if reviewer else None,
            is_super_admin=not reviewer,is_active=True,
            roles=[SimpleNamespace(permissions=[SimpleNamespace(perm='report:view')])])
        return await call_next(request)
    return TestClient(app)


def test_package_has_nine_statutory_chapters_sources_and_unknowns_not_blank_zero(ledger):
    db,_=ledger;data=package_data(db,2025)
    assert len(data['sections'])==9 and not data['can_submit'] and not data['filing_ready']
    assert any('会计主管' in b for b in data['blockers'])
    assert any(f['value'] is None for s in data['sections'] for f in s.get('facts',[]))
    assert all(s['source_url'].startswith('https://kjs.mof.gov.cn/') for s in data['sections'])
    assert data['fingerprint']==package_data(db,2025)['fingerprint']
    book=load_workbook(io.BytesIO(workbook(data)))
    assert '附注章节' in book.sheetnames and '项目数值与来源' in book.sheetnames


def test_authenticated_two_person_supervisor_review_and_snapshot_invalidation(ledger):
    db,post=ledger;company,employee=complete(db)
    with client(db,employee) as http:
        data=http.get('/api/reports/package?year=2025').json();assert data['can_submit']
        body=dict(fingerprint=data['fingerprint'],decision='submit',responsibility='制表',evidence='合成凭证与全年明细已逐项核对')
        assert http.post('/api/reports/package/reviews?year=2025',json=body).status_code==200
        body['decision']='accept'
        # 未绑定员工的超管也不能冒充主管签收。
        assert http.post('/api/reports/package/reviews?year=2025',json=body).status_code==403
        response=http.post('/api/reports/package/reviews?year=2025',json=body,headers={'X-Actor':'reviewer'})
        assert response.status_code==200,response.text
        assert response.json()['employee_id']==employee.id and not response.json()['qualification_verified']
        rows=http.get('/api/reports/package?year=2025').json()['reviews']
        assert [r['decision'] for r in rows]==['accept','submit'] and all(r['current'] for r in rows)
        post(2025,'管理费用','银行存款',1);db.commit()
        data=http.get('/api/reports/package?year=2025').json()
        assert all(not r['current'] for r in data['reviews']) and not data['filing_ready']
        assert http.post('/api/reports/package/reviews?year=2025',json=body,headers={'X-Actor':'reviewer'}).status_code==409


def test_staff_matching_requires_unique_active_same_tenant_and_actual_position(ledger):
    db,_=ledger;company,employee=complete(db)
    assert resolve(db,company,'accountant').id==employee.id
    assert options(db,company)['roles'][0]['matched']
    company.accountant_employee_id=None;db.commit()
    assert resolve(db,company,'accountant').id==employee.id  # 历史唯一姓名及任职可只读匹配，无需初始化。
    duplicate=models.Employee(tenant_id=1,name=employee.name,status='active',position='会计主管')
    other=models.Employee(tenant_id=2,name='异租户主管',status='active',position='会计主管')
    db.add_all([duplicate,other]);db.commit()
    assert resolve(db,company,'accountant') is None
    values=apply_staff(db,company,dict(accountant=employee.name))
    assert not values.get('accountant_employee_id')
    from fastapi import HTTPException
    with pytest.raises(HTTPException):apply_staff(db,company,dict(accountant='异租户主管',accountant_employee_id=other.id))
    employee.status='left';db.commit();assert resolve(db,company,'accountant') is None
    assert any('会计主管' in b for b in package_data(db,2025)['blockers'])


def test_export_neutralizes_formula_text_and_no_fake_approval(ledger):
    db,_=ledger;company,_=complete(db);company.name='=HYPERLINK("https://example.com")';db.commit()
    data=package_data(db,2025);book=load_workbook(io.BytesIO(workbook(data)))
    assert book['核验状态']['B1'].data_type=='s'
    assert len(list(book['人工复核记录'].values))==1


def test_small_enterprise_selects_all_eight_article_86_notes_instead_of_general_format(ledger):
    db,_=ledger;company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==1))
    company.accounting_standard='小企业会计准则';db.commit()
    data=package_data(db,2025)
    sections=[s for s in data['sections'] if s['key'].startswith('small_')]
    assert len(sections)==8 and all('第86条' in s['basis'] for s in sections)
    assert all('201111' in s['source_url'] for s in sections)
    assert any('纳税调整过程' in s['title'] for s in sections)
    assert not data['can_submit'] and not data['filing_ready']
