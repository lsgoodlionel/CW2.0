from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.database import get_db
from app.report_workspace import router
from app.report_package import router as package_router
from app.tenant import set_current_tenant
from tests.test_sector_statements import ledger,valid_input


def test_actual_financial_and_notes_engines_save_reload_and_detect_new_ledger_source(ledger):
    db,_,post=ledger
    app=FastAPI();app.include_router(router);app.include_router(package_router);app.dependency_overrides[get_db]=lambda:db
    @app.middleware('http')
    async def actor(request,call_next):
        set_current_tenant(1)
        request.state.user=SimpleNamespace(username='isolated-preparer',display_name='隔离制表',employee_id=None,is_super_admin=True,is_active=True)
        return await call_next(request)
    with TestClient(app) as http:
        response=http.post('/api/reports/workspaces',json=dict(title='银行实际引擎合成验证',kind='sector_statements',year=2026,payload=valid_input(db)))
        assert response.status_code==201,response.text
        row=response.json();assert row['ready'] and not row['stale']
        actual=http.get(f'/api/reports/workspaces/{row["id"]}').json()
        assert not actual['stale'] and actual['fingerprint']==row['fingerprint']
        assert actual['result']['statements_ready']
        exported=http.get(f'/api/reports/workspaces/{row["id"]}/export')
        assert exported.status_code==200 and exported.content.startswith(b'PK')
        response=http.post('/api/reports/workspaces',json=dict(title='动态附注',kind='statutory_notes',year=2026,
            payload=dict(year=2026,evidence=[],scope_complete=False)))
        assert response.status_code==201,response.text
        notes=response.json();assert not notes['ready'] and not notes['stale'] and notes['result']['notes']
        assert not http.get(f'/api/reports/workspaces/{notes["id"]}').json()['stale']
        package=http.get('/api/reports/package',params=dict(year=2026,notes_workspace_id=notes['id']))
        assert package.status_code==200,package.text
        assert package.json()['notes_source']['id']==notes['id']
        assert http.get('/api/reports/package?year=2026').json()['notes_source'] is None
        assert http.get('/api/reports/package',params=dict(year=2026,notes_workspace_id=row['id'])).status_code==404
        post(2026,'存放中央银行款项','利息收入',5);db.commit()
        changed=http.get(f'/api/reports/workspaces/{row["id"]}').json()
        assert changed['stale'] and not changed['ready']
        archived=http.get(f'/api/reports/workspaces/{row["id"]}/revisions/1').json()
        assert archived['result']['statements_ready'] and archived['historical']
        assert http.get(f'/api/reports/workspaces/{row["id"]}/export?revision=1').status_code==200
