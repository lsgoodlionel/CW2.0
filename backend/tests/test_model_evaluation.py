"""真实推理评估固定公开输入、保持分母和不写业务数据的边界。"""
from unittest.mock import patch
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.database import Base
from app.llm_settings import LlmSettings, evaluate_saved_model
from app.tenant import set_current_tenant
from app import models


def test_model_evaluation_reports_all_outcomes_without_raw_answers_or_secrets():
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(LlmSettings(tenant_id=1,base_url='https://example.com/',model='test',enabled=True,encrypted_api_key='cipher'))
            db.commit()
            def answer(*args, **kwargs):
                expected={'办公用品':'6602','广告推广':'6601','借款利息':'6603','技术服务':'6001'}[args[3]]
                if args[3]=='广告推广':return None
                if args[3]=='借款利息':raise TimeoutError()
                match=next(a for a in args[5] if a['code']==expected)
                return dict(account_id=match['account_id'],confidence=0.9,reason='untrusted raw model text')
            with patch('app.llm_settings._public_gateway',return_value=True),patch('app.llm_settings._fernet') as f,patch('app.intake_llm._ask_model',side_effect=answer) as ask:
                f.return_value.decrypt.return_value=b'private-test-key'
                result=evaluate_saved_model(db)
                assert result['total']==4 and result['correct']==2 and result['abstained']==1 and result['error']==1
                assert result['accuracy']==0.5 and ask.call_count==4
                assert 'private-test-key' not in str(result) and 'untrusted raw' not in str(result)
                assert db.query(models.Voucher).count()==0
                for call in ask.call_args_list:
                    assert call.args[3] in {'办公用品','广告推广','借款利息','技术服务'}
                    assert all(set(a)=={'account_id','code','category','direction'} for a in call.args[5])
    finally:set_current_tenant(None);engine.dispose()


def test_model_evaluation_requires_saved_enabled_key():
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            with pytest.raises(HTTPException) as e:evaluate_saved_model(db)
            assert e.value.status_code==409
    finally:set_current_tenant(None);engine.dispose()
