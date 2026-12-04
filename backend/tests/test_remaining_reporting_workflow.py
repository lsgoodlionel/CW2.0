"""新测算接入真实统一底稿API；仅隔离合成输入，不代表专业签收。"""
from copy import deepcopy
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.database import get_db
from app.report_workspace import router
from app.tenant import set_current_tenant
from app.valuation_workpapers import examples
from tests.test_consolidation_periods import common,segmented
from tests.test_regulatory_workpapers import db,example


def test_real_new_kinds_save_revision_export_and_regulatory_source_staleness(db):
    session,company=db
    app=FastAPI();app.include_router(router);app.dependency_overrides[get_db]=lambda:session
    @app.middleware('http')
    async def actor(request,call_next):
        set_current_tenant(1)
        request.state.user=SimpleNamespace(username='isolated-preparer',display_name='隔离制表',employee_id=None,is_super_admin=True,is_active=True)
        return await call_next(request)
    with TestClient(app) as http:
        for kind,payload in [('valuation',deepcopy(next(e['input'] for e in examples(2026) if e['input']['kind']=='dcf'))),('complex_statements',common()),('complex_statements',segmented()),('regulatory',example())]:
            response=http.post('/api/reports/workspaces',json=dict(title='合成隔离验收-'+kind,kind=kind,year=2026,payload=payload,synthetic=True))
            assert response.status_code==201,response.text
            row=response.json();assert row['ready'] and not row['stale'],row
            assert not row['filing_ready']
            base=f'/api/reports/workspaces/{row["id"]}'
            assert http.get(base).json()['current_fingerprint']==row['fingerprint']
            assert http.get(base+'/export').content.startswith(b'PK')
            update=http.put(base,json=dict(title=row['title'],kind=kind,year=2026,payload=payload,synthetic=True,expected_revision=1))
            assert update.status_code==200,update.text
            revised=update.json();assert revised['revision']==2 and len(revised['revisions'])==2
            assert http.get(base+'/revisions/1').json()['payload']==row['payload']
            assert http.get(base+'/export?revision=1').content.startswith(b'PK')
            submit=http.post(base+'/decisions',json=dict(decision='submit',expected_revision=2,fingerprint=revised['fingerprint'],basis='合成演示不得替代实际签收'))
            assert submit.status_code==409 and '演示' in submit.text
            if kind=='regulatory':
                company.industry='保险';session.commit()
                stale=http.get(base).json();assert stale['stale'] and not stale['ready']
                assert http.get(base+'/export?revision=1').status_code==200


def test_insurance_official_forms_join_saved_workspace_and_excel(db):
    from tests.test_insurance_regulatory_forms import example as insurance_example
    session,company=db;company.industry='保险';session.commit()
    app=FastAPI();app.include_router(router);app.dependency_overrides[get_db]=lambda:session
    @app.middleware('http')
    async def actor(request,call_next):
        set_current_tenant(1)
        request.state.user=SimpleNamespace(username='isolated-preparer',display_name='隔离制表',employee_id=None,is_super_admin=True,is_active=True)
        return await call_next(request)
    with TestClient(app) as http:
        response=http.post('/api/reports/workspaces',json=dict(title='保险五主表隔离验证',kind='insurance_regulatory',year=2026,payload=insurance_example(),synthetic=True))
        assert response.status_code==201,response.text
        row=response.json();assert row['ready'],row['result']
        assert len(row['result']['sheets'])==5 and not row['filing_ready']
        base=f'/api/reports/workspaces/{row["id"]}'
        assert not http.get(base).json()['stale']
        assert http.get(base+'/export').content.startswith(b'PK')
        assert http.get(base+'/revisions/1').json()['result']==row['result']
