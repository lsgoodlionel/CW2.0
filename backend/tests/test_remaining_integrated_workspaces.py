"""新计量/银行/监管明细在真实统一底稿路由的生命周期。仅隔离合成数据。"""
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.database import get_db
from app.report_workspace import router
from app.tenant import set_current_tenant
from app.advanced_measurement import examples as measurement_examples
from app.regulatory_details import examples as detail_examples
from tests.test_bank_disclosures import db,example as bank_example


def test_new_workspaces_save_reload_export_and_preserve_earlier_revision(db):
    session,company=db
    app=FastAPI();app.include_router(router);app.dependency_overrides[get_db]=lambda:session
    @app.middleware('http')
    async def actor(request,call_next):
        set_current_tenant(1)
        request.state.user=SimpleNamespace(username='isolated-preparer',display_name='隔离制表',employee_id=None,is_super_admin=True,is_active=True)
        return await call_next(request)
    with TestClient(app) as http:
        samples=[('advanced_measurement',case['input'],case['expected']) for case in measurement_examples(2026)]
        samples += [('bank_disclosures',bank_example(tier),{}) for tier in ['first','second','third']]
        for kind,raw,expected in samples:
            response=http.post('/api/reports/workspaces',json=dict(title='隔离合成验收-'+kind,kind=kind,year=2026,payload=deepcopy(raw),synthetic=True))
            assert response.status_code==201,response.text
            saved=response.json();assert saved['ready'],saved['result']
            assert not saved['filing_ready']
            for key,value in expected.items():assert Decimal(saved['result']['measures'][key])==Decimal(value)
            base=f'/api/reports/workspaces/{saved["id"]}'
            assert http.get(base).json()['fingerprint']==saved['fingerprint']
            assert http.get(base+'/export').content.startswith(b'PK')
            assert http.get(base+'/revisions/1').json()['result']==saved['result']
            denied=http.post(base+'/decisions',json=dict(decision='submit',expected_revision=1,fingerprint=saved['fingerprint'],basis='合成数据不能提交实际主管签收'))
            assert denied.status_code==409 and '演示' in denied.text
        company.industry='保险';session.commit()
        for case in detail_examples(2026):
            response=http.post('/api/reports/workspaces',json=dict(title='隔离监管明细-'+case['title'],kind='regulatory_details',year=2026,payload=case['input'],synthetic=True))
            assert response.status_code==201,response.text
            saved=response.json();assert saved['ready'],saved['result']
            assert http.get(f'/api/reports/workspaces/{saved["id"]}/export').content.startswith(b'PK')


def test_regulatory_display_keeps_physical_columns_instead_of_one_column_per_cell():
    from app.regulatory_details import template,workspace_preview
    output=workspace_preview(None,template(2026)['blank'])
    sheet=output['sheets'][0]
    assert len(sheet['columns'])==6
    assert max(len(row['cells']) for row in sheet['rows'])==6
    first=sheet['rows'][0]
    assert set(first['column_coordinates'].values())=={'C6','D6','E6','F6','G6','H6'}
    # LT01 has 202 input leaves plus 92 formula cells, displayed in 49 physical rows.
    assert len(sheet['rows'])==49
    assert len(set(address for row in sheet['rows'] for address in row['column_coordinates'].values()))==294
