"""v33真实备份恢复的跨底稿ID重映射；不接触真实账套。"""
from copy import deepcopy
from datetime import datetime
import io
import json
import zipfile
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from app import models
from app.config import settings
from app.database import get_db
from app.report_workspace import ReportingWorkspace
from app.routers import data_io
from app.tenant import set_current_tenant,install_tenant_isolation
from tests.test_regulatory_workpapers import db
from tests.test_insurance_regulatory_forms import example


def packed(payload):
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w') as archive:archive.writestr('data.json',json.dumps(payload,ensure_ascii=False))
    return stream.getvalue()


@pytest.fixture()
def source(db,tmp_path,monkeypatch):
    install_tenant_isolation();session,company=db;company.industry='保险'
    monkeypatch.setattr(settings,'upload_dir',str(tmp_path));monkeypatch.setattr(settings,'deploy_mode','saas');monkeypatch.setattr(settings,'admin_password','')
    session.add_all([models.Tenant(id=1,name='合成甲',code='a'),models.Tenant(id=2,name='合成乙',code='b')]);session.flush()
    def add(ident,tenant,kind,payload,title):
        event=dict(decision='accept',revision=1,fingerprint='a'*64,username='historical-actor',employee_id=None,name='历史合成人员',basis='历史隔离合成核验',at='2026-12-04T02:00:00+00:00',qualification_verified=False)
        archive=dict(revision=1,fingerprint='a'*64,engine_version='historical-engine',captured_by='historical-actor',captured_at='2026-12-04T01:00:00+00:00',payload=deepcopy(payload),result=dict(year=2026,source_note='历史合成结果不重写'))
        row=ReportingWorkspace(id=ident,tenant_id=tenant,title=title,kind=kind,year=2026,payload=payload,fingerprint='a'*64,engine_version='historical-engine',status='accepted',revision=1,created_by='historical-actor',events=[event],archives=[archive],synthetic=True,created_at=datetime(2026,12,4),updated_at=datetime(2026,12,4))
        session.add(row);return row
    set_current_tenant(1)
    add(501,1,'insurance_regulatory',example(),'保险主表')
    add(502,1,'regulatory_details',dict(year=2026,mode='risk_rollup',table_ids=[],cells=[],risks=[],insurance_source=dict(workspace_id=501,revision=1,fingerprint='a'*64,lines={'credit':['1.4.2']})),'风险明细')
    set_current_tenant(2);add(1000,2,'insurance_regulatory',example(),'别账套主表')
    session.commit();set_current_tenant(1)
    yield session
    set_current_tenant(1)


def payload_from(session):
    raw=data_io.build_backup_zip(session)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:return json.loads(archive.read('data.json'))


@pytest.mark.parametrize('reversed_order',[False,True])
def test_v33_real_roundtrip_remaps_live_source_but_not_history_or_fingerprint(source,reversed_order):
    payload=payload_from(source);assert payload['version']==42
    records=payload['reporting_workspaces'];assert {r['ref'] for r in records}=={501,502}
    original=deepcopy(next(r for r in records if r['kind']=='regulatory_details'))
    if reversed_order:records.reverse()
    with zipfile.ZipFile(io.BytesIO(packed(payload))) as archive:data_io._restore(source,archive,payload)
    rows={row.kind:row for row in source.scalars(select(ReportingWorkspace)).all()}
    main=rows['insurance_regulatory'];detail=rows['regulatory_details']
    assert main.id!=501 and detail.id!=502 and detail.payload['insurance_source']['workspace_id']==main.id
    assert detail.payload['insurance_source']['revision']==1 and detail.payload['insurance_source']['fingerprint']=='a'*64
    assert detail.fingerprint==original['fingerprint'] and detail.status=='accepted'
    assert detail.events==original['events'] and detail.archives==original['archives']
    assert detail.archives[0]['payload']['insurance_source']['workspace_id']==501
    assert main.needs_revalidation and detail.needs_revalidation
    set_current_tenant(2);assert source.get(ReportingWorkspace,1000).title=='别账套主表'


@pytest.mark.parametrize('defect',['missing_source','cross_tenant','wrong_kind','wrong_year','duplicate_ref','missing_ref','bool_ref','unknown_tenant','source_payload_year','target_payload_year'])
def test_invalid_reference_fails_before_any_restore_writes_and_has_no_id_fallback(source,defect):
    if defect=='cross_tenant':set_current_tenant(None)
    payload=payload_from(source)
    detail=next(r for r in payload['reporting_workspaces'] if r['kind']=='regulatory_details')
    main=next(r for r in payload['reporting_workspaces'] if r['ref']==501)
    if defect=='missing_source':detail['payload']['insurance_source']['workspace_id']=999999
    elif defect=='cross_tenant':detail['payload']['insurance_source']['workspace_id']=1000
    elif defect=='wrong_kind':detail['payload']['insurance_source']['workspace_id']=502
    elif defect=='wrong_year':main['year']=2025
    elif defect=='duplicate_ref':main['ref']=502
    elif defect=='missing_ref':main.pop('ref')
    elif defect=='bool_ref':main['ref']=True
    elif defect=='source_payload_year':main['payload']['year']=2025
    elif defect=='target_payload_year':detail['payload']['year']=2025
    else:main['tenant_ref']=999
    before=[(r.id,r.kind,deepcopy(r.payload)) for r in source.scalars(select(ReportingWorkspace).order_by(ReportingWorkspace.id)).all()]
    with zipfile.ZipFile(io.BytesIO(packed(payload))) as archive:
        with pytest.raises(ValueError):data_io._restore(source,archive,payload)
    after=[(r.id,r.kind,r.payload) for r in source.scalars(select(ReportingWorkspace).order_by(ReportingWorkspace.id)).all()]
    assert after==before


def test_old_v32_no_references_still_restores_existing_workspace(source):
    payload=payload_from(source);payload['version']=32
    payload['reporting_workspaces']=[r for r in payload['reporting_workspaces'] if r['kind']=='insurance_regulatory']
    for record in payload['reporting_workspaces']:record.pop('ref')
    with zipfile.ZipFile(io.BytesIO(packed(payload))) as archive:data_io._restore(source,archive,payload)
    row=source.scalar(select(ReportingWorkspace));assert row.kind=='insurance_regulatory' and row.needs_revalidation


def test_legacy_version_cannot_silently_reuse_numeric_source_ids(source):
    payload=payload_from(source);payload['version']=32
    for record in payload['reporting_workspaces']:record.pop('ref')
    with zipfile.ZipFile(io.BytesIO(packed(payload))) as archive:
        with pytest.raises(ValueError,match='旧版本'):data_io._restore(source,archive,payload)
    assert len(source.scalars(select(ReportingWorkspace)).all())==2


def test_invalid_reference_http_400_rolls_back_and_preserves_scoped_business(source):
    payload=payload_from(source);next(r for r in payload['reporting_workspaces'] if r['kind']=='regulatory_details')['payload']['insurance_source']['workspace_id']=1000
    app=FastAPI();app.include_router(data_io.router);app.dependency_overrides[get_db]=lambda:source
    with TestClient(app) as client:
        response=client.post('/api/data/import',files={'file':('synthetic.zip',packed(payload),'application/zip')})
        assert response.status_code==400,response.text
    assert {r.id for r in source.scalars(select(ReportingWorkspace)).all()}=={501,502}


def test_real_http_zip_import_reconnects_reference_after_source_id_reallocation(source):
    payload=payload_from(source);payload['reporting_workspaces'].reverse()
    prior=deepcopy(next(r for r in payload['reporting_workspaces'] if r['kind']=='regulatory_details'))
    app=FastAPI();app.include_router(data_io.router);app.dependency_overrides[get_db]=lambda:source
    with TestClient(app) as client:
        response=client.post('/api/data/import',files={'file':('synthetic-v33.zip',packed(payload),'application/zip')})
        assert response.status_code==200,response.text
        assert response.json()['success'] and response.json()['reporting_workspaces']==2
    rows={r.kind:r for r in source.scalars(select(ReportingWorkspace)).all()}
    assert rows['insurance_regulatory'].id!=501
    assert rows['regulatory_details'].payload['insurance_source']['workspace_id']==rows['insurance_regulatory'].id
    assert rows['regulatory_details'].events==prior['events'] and rows['regulatory_details'].archives==prior['archives']
    assert all(r.needs_revalidation for r in rows.values())
