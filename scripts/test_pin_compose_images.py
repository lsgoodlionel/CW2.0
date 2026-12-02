"""Verified deployments keep Docker Compose on the committed images."""

import importlib.util
import stat
from pathlib import Path

import pytest


def _pin():
    spec = importlib.util.spec_from_file_location(
        "pin_compose_images", Path(__file__).with_name("pin-compose-images.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.pin


def test_pin_preserves_other_env_values_and_replaces_old_tags(tmp_path):
    env = tmp_path / ".env"
    env.write_text("AUTH_SECRET=private-value\nBACKEND_IMAGE=ghcr.io/lsgoodlionel/cw2-backend:sha-1111111\n"
                   "FRONTEND_IMAGE=ghcr.io/lsgoodlionel/cw2-frontend:sha-1111111\n", encoding="utf-8")
    pin = _pin()
    pin(env, "ghcr.io/lsgoodlionel/cw2-backend:sha-2222222",
        "ghcr.io/lsgoodlionel/cw2-frontend:sha-2222222")
    value = env.read_text(encoding="utf-8")
    assert "AUTH_SECRET=private-value" in value
    assert value.count("BACKEND_IMAGE=") == value.count("FRONTEND_IMAGE=") == 1
    assert "sha-1111111" not in value and value.count("sha-2222222") == 2
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_pin_rejects_mutable_or_unrelated_images(tmp_path):
    env = tmp_path / ".env"
    env.write_text("AUTH_SECRET=private-value\n", encoding="utf-8")
    with pytest.raises(ValueError):
        _pin()(env, "ghcr.io/lsgoodlionel/cw2-backend:latest",
               "ghcr.io/lsgoodlionel/cw2-frontend:sha-2222222")
    assert env.read_text(encoding="utf-8") == "AUTH_SECRET=private-value\n"
