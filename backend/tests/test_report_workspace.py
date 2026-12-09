import io
import json
import zipfile
from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app import models
from app.config import settings
from app.database import Base,get_db
from app.report_workspace import ReportingWorkspace,router,validate_payload
from app.routers import data_io
from app.tenant import set_current_tenant,install_tenant_isolation


@pytest.fixture()
def workspace(tmp_path,monkeypatch):
    install_tenant_isolation();engine=create_engine('sqlite://',poolclass=StaticPool,connect_args={'check_same_thread':False})
    Base.metadata.create_all(engine);set_current_tenant(1)
    monkeypatch.setattr(settings,'upload_dir',str(tmp_path));monkeypatch.setattr(settings,'deploy_mode','saas')
    with Session(engine) as db:
        db.add_all([models.Tenant(id=1,name='甲',code='A'),models.Tenant(id=2,name='乙',code='B')]);db.flush()
        employee=models.Employee(tenant_id=1,name='合成主管',position='会计主管',status='active');db.add(employee);db.flush()
        db.add_all([models.CompanyInfo(tenant_id=1,name='甲',accountant='合成主管',accountant_employee_id=employee.id),
                    models.CompanyInfo(tenant_id=2,name='乙')]);db.commit()
        # 工作流使用确定性代用计算器；真实会计引擎在各模块另有HTTP/公式验证。
        def validate(raw):
            if set(raw)!={'year','complete','amount'} or type(raw['complete']) is not bool:raise ValueError('证据输入不正确')
            return raw
        module=SimpleNamespace(VERSION='test-engine-1',workspace_validate=validate,
            workspace_preview=lambda db,raw:dict(year=raw['year'],statements_ready=raw['complete'],pending=[] if raw['complete'] else ['缺少依据'],amount=raw['amount']))
        monkeypatch.setattr('app.report_workspace._module',lambda kind:module)
        app=FastAPI();app.include_router(router);app.dependency_overrides[get_db]=lambda:db
        @app.middleware('http')
        async def actor(request,call_next):
            set_current_tenant(int(request.headers.get('X-Tenant','1')))
            role=request.headers.get('X-Actor','preparer')
            request.state.user=SimpleNamespace(username=role,display_name=role,employee_id=employee.id if role=='supervisor' else None,
                is_super_admin=role in {'preparer','otheradmin'},is_active=True,
                roles=[SimpleNamespace(permissions=[SimpleNamespace(perm='report:view')])])
            return await call_next(request)
        with TestClient(app) as http:yield db,http,module
    set_current_tenant(None);engine.dispose()


def create(http,complete=True):
    response=http.post('/api/reports/workspaces',json=dict(title='合成财务底稿',kind='sector_statements',year=2026,
        payload=dict(year=2026,complete=complete,amount='100')))
    assert response.status_code==201,response.text
    return response.json()


def decision(http,row,kind,actor='preparer'):
    return http.post(f'/api/reports/workspaces/{row["id"]}/decisions',headers={'X-Actor':actor},json=dict(
        expected_revision=row['revision'],fingerprint=row['fingerprint'],decision=kind,basis='合成测试已核对数据与证据'))


def test_save_reload_submit_and_supervisor_identity_without_self_review(workspace):
    db,http,_=workspace;row=create(http)
    assert not row['stale'] and row['ready'] and row['revision']==1
    assert http.get(f'/api/reports/workspaces/{row["id"]}').json()['payload']['amount']=='100'
    assert decision(http,row,'submit').status_code==200
    assert decision(http,row,'accept','otheradmin').status_code==403
    accepted=decision(http,row,'accept','supervisor');assert accepted.status_code==200,accepted.text
    assert accepted.json()['status']=='accepted' and not accepted.json()['filing_ready']
    assert [event['decision'] for event in accepted.json()['events']]==['submit','accept']
    assert not any(e['qualification_verified'] for e in accepted.json()['events'])


def test_incomplete_cannot_submit_and_reader_cannot_save(workspace):
    _,http,_=workspace;row=create(http,False)
    assert decision(http,row,'submit').status_code==409
    assert http.post('/api/reports/workspaces',headers={'X-Actor':'reader'},json=dict(
        title='无权保存',kind='sector_statements',year=2026,payload=dict(year=2026,complete=True,amount='1'))).status_code==403


def test_optimistic_revision_and_rule_change_invalidate_old_approval(workspace):
    _,http,module=workspace;row=create(http);assert decision(http,row,'submit').status_code==200
    assert decision(http,row,'accept','supervisor').status_code==200
    module.VERSION='test-engine-2'
    stale=http.get(f'/api/reports/workspaces/{row["id"]}').json();assert stale['stale'] and not stale['ready']
    assert decision(http,row,'submit').status_code==409
    fresh=decision(http,row,'refresh');assert fresh.status_code==200
    assert fresh.json()['revision']==2 and fresh.json()['status']=='draft'
    assert decision(http,row,'submit').status_code==409


def test_company_supervisor_change_and_cross_tenant_are_not_hidden(workspace):
    db,http,_=workspace;row=create(http)
    assert http.get(f'/api/reports/workspaces/{row["id"]}',headers={'X-Tenant':'2'}).status_code==404
    assert http.get('/api/reports/workspaces',headers={'X-Tenant':'2'}).json()==[]
    set_current_tenant(1);company=db.scalar(select(models.CompanyInfo));company.accountant='已变更';company.accountant_employee_id=None;db.commit()
    assert http.get(f'/api/reports/workspaces/{row["id"]}').json()['stale']


def test_update_resets_to_draft_and_preserves_historical_events(workspace):
    _,http,_=workspace;row=create(http);assert decision(http,row,'submit').status_code==200
    assert decision(http,row,'accept','supervisor').status_code==200
    update=dict(title='修改金额后',kind=row['kind'],year=2026,expected_revision=1,
        payload=dict(year=2026,complete=True,amount='200'))
    response=http.put(f'/api/reports/workspaces/{row["id"]}',json=update)
    assert response.status_code==200,response.text
    assert response.json()['status']=='draft' and response.json()['revision']==2 and len(response.json()['events'])==2
    archived=http.get(f'/api/reports/workspaces/{row["id"]}/revisions/1').json()
    assert archived['historical'] and archived['payload']['amount']=='100' and archived['result']['amount']=='100'
    assert http.get(f'/api/reports/workspaces/{row["id"]}/revisions/2').json()['result']['amount']=='200'
    assert http.put(f'/api/reports/workspaces/{row["id"]}',json=update).status_code==409


def test_payload_credential_and_year_mismatch_rejected(workspace):
    _,http,_=workspace
    with pytest.raises(ValueError):validate_payload('sector_statements',{'api_key':'synthetic-sensitive'})
    response=http.post('/api/reports/workspaces',json=dict(title='错年',kind='sector_statements',year=2025,payload=dict(year=2026,complete=True,amount='1')))
    assert response.status_code==422


def test_synthetic_example_cannot_be_promoted_or_submitted_for_business_signoff(workspace):
    _,http,_=workspace
    body=dict(title='演示',kind='sector_statements',year=2026,synthetic=True,payload=dict(year=2026,complete=True,amount='100'))
    row=http.post('/api/reports/workspaces',json=body).json()
    assert decision(http,row,'submit').status_code==409
    body.update(synthetic=False,expected_revision=row['revision'])
    assert http.put(f'/api/reports/workspaces/{row["id"]}',json=body).status_code==422


def test_supervisor_can_return_stale_submission_without_approving_it(workspace):
    _,http,module=workspace;row=create(http);assert decision(http,row,'submit').status_code==200
    module.VERSION='changed-rules'
    assert decision(http,row,'accept','supervisor').status_code==409
    response=decision(http,row,'reject','supervisor')
    assert response.status_code==200 and response.json()['status']=='rejected'
    assert response.json()['stale']


def test_v32_backup_roundtrip_keeps_evidence_history_but_requires_revalidation(workspace,monkeypatch):
    db,http,_=workspace;row=create(http);assert decision(http,row,'submit').status_code==200
    assert decision(http,row,'accept','supervisor').status_code==200
    set_current_tenant(2)
    other=ReportingWorkspace(tenant_id=2,title='其他账套',kind=row['kind'],year=2026,payload=row['payload'],
        fingerprint='b'*64,engine_version='test-engine-1',status='draft',created_by='other')
    db.add(other);db.commit();set_current_tenant(1)
    monkeypatch.setattr(settings,'admin_password','')
    raw=data_io.build_backup_zip(db)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        payload=json.loads(archive.read('data.json'));assert payload['version']==35
        assert len(payload['reporting_workspaces'])==1
        data_io._restore(db,archive,payload)
    set_current_tenant(1);restored=db.scalar(select(ReportingWorkspace))
    assert restored.payload==row['payload'] and len(restored.events)==2 and restored.status=='accepted'
    assert len(restored.archives)==1 and restored.archives[0]['result']['amount']=='100'
    assert restored.needs_revalidation
    assert http.get(f'/api/reports/workspaces/{restored.id}').json()['stale']
    set_current_tenant(2);assert db.scalar(select(ReportingWorkspace)).title=='其他账套'
