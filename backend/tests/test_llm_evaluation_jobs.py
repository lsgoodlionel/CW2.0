from unittest.mock import patch
import pytest
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.database import Base
from app import models
from app.llm_settings import LlmSettings
from app.llm_evaluation_jobs import start_job,run_job,job_result,latest_result
from app.tenant import set_current_tenant


def test_background_job_returns_before_inference_and_reuses_pending_job():
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add_all([models.CompanyInfo(tenant_id=1,name='合成企业'),LlmSettings(tenant_id=1,model='test',enabled=True,encrypted_api_key='cipher')]);db.commit()
            bg=BackgroundTasks()
            with patch('app.llm_settings.evaluate_saved_model') as evaluate:
                job=start_job(bg,db);assert job['status']=='pending' and not evaluate.called
                again=start_job(BackgroundTasks(),db);assert again['job_id']==job['job_id']
                evaluate.return_value={'model':'test','total':4,'correct':4}
                run_job(engine,1,job['job_id'])
                assert evaluate.call_count==1
            db.expire_all();result=job_result(job['job_id'],db)
            assert result['status']=='complete' and result['result']['correct']==4
            assert latest_result(db)['job_id']==job['job_id']
            set_current_tenant(2)
            with pytest.raises(HTTPException):job_result(job['job_id'],db)
            assert db.query(models.Voucher).count()==0
    finally:set_current_tenant(None);engine.dispose()


def test_background_failure_is_sanitized_and_preserved():
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(LlmSettings(tenant_id=1,model='test',enabled=True,encrypted_api_key='cipher'));db.commit()
            job=start_job(BackgroundTasks(),db)
            with patch('app.llm_settings.evaluate_saved_model',side_effect=RuntimeError('private-value-not-for-response')):
                run_job(engine,1,job['job_id'])
            db.expire_all();result=job_result(job['job_id'],db)
            assert result['status']=='failed' and 'private-value' not in str(result)
    finally:set_current_tenant(None);engine.dispose()
