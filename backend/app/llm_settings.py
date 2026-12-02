"""Tenant administrator configuration for an OpenAI-compatible model gateway."""

import base64
import hashlib
import ipaddress
import json
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request as UrlRequest, build_opener

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Integer, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .config import settings
from .database import Base, get_db
from .tenant import TenantMixin


DEFAULT_BASE_URL = "https://newapi.lsgood.cn:15008/"
router = APIRouter(prefix="/api/llm-settings", tags=["llm-settings"])


class LlmSettings(Base, TenantMixin):
    __tablename__ = "llm_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    base_url: Mapped[str] = mapped_column(String(500), default=DEFAULT_BASE_URL)
    model: Mapped[str] = mapped_column(String(200), default="")
    encrypted_api_key: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(default=False)


class LlmSettingsIn(BaseModel):
    base_url: str = DEFAULT_BASE_URL
    model: str = Field(default="", max_length=200)
    api_key: str | None = Field(default=None, max_length=500)
    enabled: bool = False

    @field_validator("base_url")
    @classmethod
    def valid_base_url(cls, value: str) -> str:
        parsed = urlparse(value.strip())
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("模型接口地址必须是 HTTPS 地址，且不能包含账号密码")
        if parsed.query or parsed.fragment:
            raise ValueError("模型接口地址不能包含查询参数")
        return value.strip().rstrip("/") + "/"


class LlmSettingsOut(BaseModel):
    base_url: str
    model: str
    has_api_key: bool
    enabled: bool


class TestResult(BaseModel):
    ok: bool
    message: str


def require_admin(request: Request) -> None:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(401, "未登录")
    if not (user.is_super_admin or getattr(user, "_is_tenant_admin", False)):
        raise HTTPException(403, "仅管理员可配置模型")


def _fernet():
    from cryptography.fernet import Fernet

    if settings.auth_secret == "change-me-please-set-AUTH_SECRET":
        raise HTTPException(503, "请先配置安全的 AUTH_SECRET")
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.auth_secret.encode()).digest())
    return Fernet(key)


def _get(db: Session) -> LlmSettings | None:
    return db.scalar(select(LlmSettings).order_by(LlmSettings.id).limit(1))


def _public_gateway(url: str) -> bool:
    """Avoid sending the saved key to private and loopback network targets."""
    host = urlparse(url).hostname
    if not host:
        return False
    try:
        addresses = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    return bool(addresses) and all(
        ipaddress.ip_address(address[4][0]).is_global for address in addresses
    )


def _out(row: LlmSettings | None) -> LlmSettingsOut:
    return LlmSettingsOut(
        base_url=row.base_url if row else DEFAULT_BASE_URL,
        model=row.model if row else "",
        has_api_key=bool(row and row.encrypted_api_key),
        enabled=bool(row and row.enabled),
    )


@router.get("", response_model=LlmSettingsOut, dependencies=[Depends(require_admin)])
def read_settings(db: Session = Depends(get_db)):
    return _out(_get(db))


@router.put("", response_model=LlmSettingsOut, dependencies=[Depends(require_admin)])
def save_settings(payload: LlmSettingsIn, db: Session = Depends(get_db)):
    row = _get(db)
    if row is None:
        row = LlmSettings()
        db.add(row)
    if payload.api_key:
        row.encrypted_api_key = _fernet().encrypt(payload.api_key.encode()).decode()
    if payload.enabled and not (payload.api_key or row.encrypted_api_key):
        raise HTTPException(400, "启用模型前请填写 API 密钥")
    if payload.enabled and not payload.model.strip():
        raise HTTPException(400, "启用模型前请选择模型")
    row.base_url = payload.base_url
    row.model = payload.model.strip()
    row.enabled = payload.enabled
    db.commit()
    return _out(row)


@router.post("/test", response_model=TestResult, dependencies=[Depends(require_admin)])
def test_settings(db: Session = Depends(get_db)):
    row = _get(db)
    if not row or not row.encrypted_api_key:
        return TestResult(ok=False, message="请先保存 API 密钥")
    if not _public_gateway(row.base_url):
        return TestResult(ok=False, message="模型接口地址未解析到公开网络地址")
    try:
        key = _fernet().decrypt(row.encrypted_api_key.encode()).decode()
        request = UrlRequest(
            row.base_url.rstrip("/") + "/v1/models",
            headers={"Authorization": "Bearer " + key, "Accept": "application/json"},
        )
        # The API key must never follow a redirect to another host.
        opener = build_opener(_NoRedirect())
        with opener.open(request, timeout=8) as response:
            data = json.load(response)
        model_ids = [item.get("id") for item in data.get("data", []) if isinstance(item, dict)]
        if row.model and row.model not in model_ids:
            return TestResult(ok=False, message="连接成功，但模型列表未包含所选模型")
        return TestResult(ok=True, message="连接成功，模型可用" if row.model else "连接成功")
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError):
        return TestResult(ok=False, message="连接失败，请检查接口地址、密钥和模型权限")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None
