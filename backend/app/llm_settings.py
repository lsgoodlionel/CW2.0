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
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=20, nullable=False)


class LlmSettingsIn(BaseModel):
    base_url: str = DEFAULT_BASE_URL
    model: str = Field(default="", max_length=200)
    api_key: str | None = Field(default=None, max_length=500)
    enabled: bool = False
    timeout_seconds: int = Field(default=20, ge=1, le=60, strict=True)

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
    timeout_seconds: int = 20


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
        timeout_seconds=(row.timeout_seconds or 20) if row else 20,
    )


@router.get("", response_model=LlmSettingsOut, dependencies=[Depends(require_admin)])
def read_settings(db: Session = Depends(get_db)):
    return _out(_get(db))


def model_error(exc):
    """Classify without persisting gateway bodies, URLs, keys or exception text."""
    from .intake_llm import ModelResponseError
    if isinstance(exc, HTTPError):
        code = exc.code
        reason = {401:'密钥无效',403:'没有模型调用权限',404:'推理端点或模型不存在',429:'额度不足或请求限流'}.get(code, '网关拒绝推理请求' if code < 500 else '上游服务异常')
        return dict(code='http_'+str(code), message=f'HTTP {code}：{reason}；请核对推理接口、模型及网关日志')
    if isinstance(exc, TimeoutError) or isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError):
        return dict(code='timeout', message='推理超时；请核对模型负载及配置的单次超时')
    if isinstance(exc, ModelResponseError):
        code = str(exc)
        labels = dict(response_too_large='响应超出安全大小限制', truncated='模型输出被截断', refused='模型拒绝回答', empty_response='模型返回空内容', invalid_json_object='响应不是JSON对象', invalid_candidate='返回了候选范围外的科目', invalid_response='推理响应缺少有效choices/message字段')
        return dict(code=code, message=labels.get(code,'模型响应不符合契约'))
    if isinstance(exc, json.JSONDecodeError):
        return dict(code='invalid_json', message='网关或模型返回内容不是有效JSON')
    if isinstance(exc, (KeyError, IndexError, TypeError)):
        return dict(code='invalid_response', message='推理响应缺少有效choices/message或字段类型错误')
    return dict(code='network_error', message='网络或TLS连接失败，请核对网关可达性')


@router.post('/evaluate', dependencies=[Depends(require_admin)])
def evaluate_saved_model(db: Session = Depends(get_db)):
    """仅以发行版公开案例测试真实推理，不发送当前企业原件，不写财务账。"""
    import time
    from datetime import datetime, timezone
    from . import models
    from .accounting_gold import cases
    from .intake_llm import _ask_model, _allowed_model_accounts
    from .financial_rules import CW_CHART, _tenant
    from types import SimpleNamespace
    tenant = _tenant()
    row = _get(db)
    if not row or not row.enabled or not row.encrypted_api_key or not row.model:
        raise HTTPException(409, '请先启用并保存模型与密钥')
    if not _public_gateway(row.base_url):
        raise HTTPException(409, '模型接口地址未解析到公开网络地址')
    try:
        key = _fernet().decrypt(row.encrypted_api_key.encode()).decode()
    except Exception:
        raise HTTPException(409, '已保存密钥不能解密，请管理员重新保存配置')
    accounts = [SimpleNamespace(id=i+1, code=code, name=name, category=category, direction=direction, is_active=True)
                for i,(code,(name,category,direction)) in enumerate(CW_CHART.items())]
    results = []
    for sample in cases():
        if not sample.get('model_signals') or not sample.get('expected_account_code'):
            continue
        allowed = _allowed_model_accounts(accounts, sample['expected_role'], sample['expected_event'])
        if sample['expected_account_code'] not in {a.code for a in allowed}:
            continue
        start = time.monotonic()
        predicted = None
        status = 'abstained'
        diagnostic = None
        try:
            answer = _ask_model(row.base_url, row.model, key, '；'.join(sample['model_signals']),
                f"role={sample['expected_role']};event={sample['expected_event']}",
                [dict(account_id=a.id, code=a.code, category=a.category, direction=a.direction) for a in allowed],
                timeout_seconds=row.timeout_seconds or 20, diagnostics=True)
            if answer:
                matches = [a for a in allowed if type(answer.get('account_id')) is int and a.id == answer['account_id']]
                confidence = answer.get('confidence')
                if matches and type(confidence) in (int,float) and 0 <= confidence <= 1:
                    predicted = matches[0].code
                    status = 'correct' if predicted == sample['expected_account_code'] else 'incorrect'
                else:
                    status = 'error'
                    diagnostic = dict(code='invalid_candidate', message='模型候选科目或置信度无效；请核对模型输出契约')
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            status = 'error'
            diagnostic = model_error(exc)
        results.append(dict(case_id=sample['id'], answer_kind=sample['answer_kind'], source_url=sample['source_url'],
            expected_account_code=sample['expected_account_code'], predicted_account_code=predicted,
            status=status, diagnostic=diagnostic, latency_ms=round((time.monotonic()-start)*1000)))
        if len(results) == 4:
            break
    total = len(results)
    counts = {state:sum(r['status']==state for r in results) for state in ('correct','incorrect','abstained','error')}
    result = dict(model=row.model, total=total, **counts, accuracy=counts['correct']/total if total else None,
        evaluated_at=datetime.now(timezone.utc).isoformat(),
        official_cases=sum(r['answer_kind']=='official_worked_example' for r in results),
        policy_derived_cases=sum(r['answer_kind']=='policy_derived' for r in results),
        results=results, scope='固定公开案例的主业务科目建议评估，法规推导案例单独标记，不代表真实原件识别率或财务签注')
    db.add(models.OperationLog(tenant_id=tenant, action_type='account',action='公开案例模型评估',
        method='POST',path='/api/llm-settings/evaluate',summary=f'真实模型评估{total}例，正确{counts["correct"]}、错误{counts["incorrect"]}、弃答{counts["abstained"]}、失败{counts["error"]}',
        detail=json.dumps(result,ensure_ascii=False),status_code=200))
    db.commit()
    return result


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
    row.timeout_seconds = payload.timeout_seconds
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
        if not row.model:
            return TestResult(ok=False, message="模型目录连接成功；请先选择模型再验证推理")
        from .intake_llm import _ask_model
        answer = _ask_model(row.base_url, row.model, key, '办公用品', 'role=buyer;event=expense',
                            [dict(account_id=1, code='6602')], timeout_seconds=row.timeout_seconds or 20, diagnostics=True)
        if not answer or type(answer.get('confidence')) not in (int, float) or not 0 <= answer['confidence'] <= 1:
            return TestResult(ok=False, message="模型目录连接成功，但推理未返回有效候选；请运行公开案例评估")
        return TestResult(ok=True, message="模型目录与单次公开输入推理均通过；科目准确性请运行公开案例评估")
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        return TestResult(ok=False, message=model_error(exc)["message"])


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None
