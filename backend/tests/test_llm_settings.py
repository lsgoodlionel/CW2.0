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
