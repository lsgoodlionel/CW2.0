import io
import json
import zipfile
import pytest
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from app import models
from app.config import settings
from app.database import Base
from app.report_disclosures import ReportFact
from app.llm_settings import LlmSettings
from app.routers import data_io
from app.tenant import install_tenant_isolation,set_current_tenant


def test_v31_disclosures_timeout_and_legacy_v30_restore_are_tenant_scoped(tmp_path,monkeypatch):
    install_tenant_isolation();engine=create_engine('sqlite://');Base.metadata.create_all(engine)
    monkeypatch.setattr(settings,'upload_dir',str(tmp_path));monkeypatch.setattr(settings,'deploy_mode','saas')
    monkeypatch.setattr(settings,'admin_password','')
    set_current_tenant(None)
    try:
        with Session(engine) as db:
            db.add_all([models.Tenant(id=1,name='甲',code='a'),models.Tenant(id=2,name='乙',code='b')]);db.commit()
            for tenant in (1,2):
                set_current_tenant(tenant)
                db.add(models.CompanyInfo(tenant_id=tenant,name='合成企业'))
                db.add(ReportFact(tenant_id=tenant,year=2026,key='data_complete',value=True,status='confirmed',basis='合成完整性说明'))
            set_current_tenant(1)
            employee=models.Employee(id=40,tenant_id=1,name='合成主管',position='会计主管',status='active')
            db.add(employee);db.flush()
            company=db.scalar(select(models.CompanyInfo));company.accountant=employee.name;company.accountant_employee_id=employee.id
            set_current_tenant(2)
            db.add(models.Employee(id=80,tenant_id=2,name='其他账套员工',status='active'));db.flush()
            set_current_tenant(1)
            db.add(LlmSettings(tenant_id=1,model='test',enabled=False,timeout_seconds=45));db.commit()
            raw=data_io.build_backup_zip(db)
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                payload=json.loads(archive.read('data.json'))
                assert payload['version']==37 and len(payload['report_facts'])==1
                assert payload['llm_settings'][0]['timeout_seconds']==45
                data_io._restore(db,archive,payload)
            row=db.scalar(select(ReportFact));assert row.value is True and row.basis=='合成完整性说明'
            assert db.scalar(select(LlmSettings)).timeout_seconds==45
            company=db.scalar(select(models.CompanyInfo))
            restored=db.scalar(select(models.Employee))
            assert company.accountant_employee_id==restored.id and restored.name=='合成主管'
            assert restored.id!=40  # 另一账套保留的ID使恢复重新编号，必须按引用关联。
            legacy=dict(payload,version=30);legacy.pop('report_facts')
            for item in legacy['llm_settings']:item.pop('timeout_seconds',None)
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:data_io._restore(db,archive,legacy)
            assert db.scalar(select(ReportFact)) is None
            assert db.scalar(select(LlmSettings)).timeout_seconds==20
            set_current_tenant(2)
            assert db.scalar(select(ReportFact)).value is True
    finally:set_current_tenant(None);engine.dispose()
