"""LLM settings keep secrets out of responses and audit-friendly errors."""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.llm_settings import LlmSettings, LlmSettingsIn, _out, require_admin


def test_default_and_saved_responses_expose_key_presence_only():
    assert _out(None).model_dump() == {
        "base_url": "https://newapi.lsgood.cn:15008/",
        "model": "",
        "has_api_key": False,
        "enabled": False,
        "timeout_seconds": 20,
    }
    row = LlmSettings(base_url="https://example.com/", model="qwen3.5:27b",
                      encrypted_api_key="secret-ciphertext", enabled=True)
    result = _out(row).model_dump()
    assert result["has_api_key"] is True
    assert "secret-ciphertext" not in str(result)


def test_model_gateway_requires_https_and_disallows_embedded_credentials():
    for url in ("http://example.com", "https://user:pass@example.com", "https://example.com/?key=x"):
        with pytest.raises(ValueError):
            LlmSettingsIn(base_url=url)


def test_only_administrators_can_access_configuration():
    with pytest.raises(HTTPException) as error:
        require_admin(SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(
            is_super_admin=False, _is_tenant_admin=False))))
    assert error.value.status_code == 403
    require_admin(SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(
        is_super_admin=False, _is_tenant_admin=True))))


@pytest.mark.parametrize('exc,code', [
 (TimeoutError('secret'), 'timeout'),
 (ValueError('private gateway body'), 'network_error'),
 (KeyError('private response'), 'invalid_response'),
])
def test_safe_model_diagnostics_never_expose_exception_text(exc,code):
 from app.llm_settings import model_error
 out=model_error(exc)
 assert out['code']==code
 assert 'secret' not in str(out) and 'private' not in str(out)


def test_model_catalog_success_cannot_claim_inference_success(monkeypatch):
 from app import llm_settings as llm
 from unittest.mock import MagicMock
 row=LlmSettings(base_url='https://example.test/',model='test',encrypted_api_key='cipher',timeout_seconds=20)
 monkeypatch.setattr(llm,'_get',lambda db:row)
 monkeypatch.setattr(llm,'_public_gateway',lambda url:True)
 f=MagicMock();f.decrypt.return_value=b'secret';monkeypatch.setattr(llm,'_fernet',lambda:f)
 opener=MagicMock();opener.open.return_value.__enter__.return_value.read.return_value=b'{"data":[{"id":"test"}]}'
 monkeypatch.setattr(llm,'build_opener',lambda *args:opener)
 def fail(*args,**kwargs):raise TimeoutError('private token')
 monkeypatch.setattr('app.intake_llm._ask_model',fail)
 result=llm.test_settings(None)
 assert not result.ok and '超时' in result.message and 'private' not in result.message


@pytest.mark.parametrize('body,expected', [
 ({'choices':[{'message':{'content':''}}]},'empty_response'),
 ({'choices':[{'finish_reason':'length','message':{'content':'{}'}}]},'truncated'),
 ({'choices':[]},'invalid_response'),
 ({'choices':[{'message':{'content':'{"account_id":999}'}}]},'invalid_candidate'),
 ({'choices':[{'message':{'content':'not json'}}]},'invalid_json'),
])
def test_inference_response_errors_are_bounded_and_diagnosable(monkeypatch,body,expected):
 import json
 from unittest.mock import MagicMock
 from app.intake_llm import _ask_model
 from app.llm_settings import model_error
 opener=MagicMock();opener.open.return_value.__enter__.return_value.read.return_value=json.dumps(body).encode()
 monkeypatch.setattr('app.intake_llm.build_opener',lambda *args:opener)
 with pytest.raises((ValueError,KeyError,TypeError,IndexError)) as error:
  _ask_model('https://example.test','test','secret','办公用品','公开测试',[dict(account_id=12,code='6602')],diagnostics=True)
 assert model_error(error.value)['code']==expected
 assert opener.open.call_count==1
