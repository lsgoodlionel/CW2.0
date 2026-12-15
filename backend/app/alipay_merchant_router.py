"""平台维护第三方应用，企业管理员在原浏览器完成扫码和归属确认。"""
import secrets
from time import monotonic
from datetime import datetime
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile, File, Form
from fastapi.responses import JSONResponse, RedirectResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from . import alipay_merchant as merchant
from . import alipay_merchant_notifications as notifications
from .database import get_db
from .routers.platform import require_super_admin
from .transaction_router import admin

router = APIRouter(tags=['alipay-merchant-authorization'])
PLATFORM = '/api/platform/alipay-merchant-application'
TENANT = '/api/company/transaction-connections/alipay/authorization'
HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}


@router.post(notifications.PATH, include_in_schema=False)
async def merchant_messages(request: Request, db: Session = Depends(get_db)):
    from .payment_router import bounded_body
    try:
        raw = await bounded_body(request, 65536)
    except HTTPException:
        return PlainTextResponse('fail', status_code=400, headers=HEADERS)
    ok = notifications.receive(db, raw)
    return PlainTextResponse('success' if ok else 'fail', status_code=200 if ok else 400, headers=HEADERS)


class ApplicationIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_revision: str | None = None
    app_id: str = Field(max_length=32)
    merchant_id: str = Field(max_length=16)
    public_origin: str = Field(max_length=300)
    signing_mode: Literal['certificate', 'public_key'] = 'certificate'
    encryption_mode: Literal['AES', 'none'] = 'AES'
    reference: str | None = Field(default=None, max_length=32)
    application_type: Literal['unconfirmed', 'third_party'] = 'unconfirmed'
    funds_bill_delegation_confirmed: bool = False
    enabled: bool = False
    secret_material: dict[str, str] = Field(default_factory=dict, max_length=6)


class ConfirmationIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    merchant_pid: str = Field(default='', max_length=16)


class MerchantAuthorizationOut(BaseModel):
    available: bool
    enabled: bool
    status: Literal['unlinked', 'active', 'reauthorize', 'revoked']
    company: str
    merchant_tail: str
    products: list[str]
    message: str
    attempt: str
    last_sync_at: datetime | None
    attempt_merchant_tail: str | None = None
    ownership_required: bool | None = None


class MerchantAuthorizationStartOut(BaseModel):
    authorization_url: str


@router.get(PLATFORM)
def platform_status(db: Session = Depends(get_db), _=Depends(require_super_admin)):
    return merchant.app_public(db, merchant.application(db))


@router.put(PLATFORM)
def platform_save(payload: ApplicationIn, db: Session = Depends(get_db), _=Depends(require_super_admin)):
    return merchant.save_application(db, payload.model_dump(exclude={'secret_material'}), payload.secret_material)


@router.post(PLATFORM + '/verify')
def verify_saved(revision: str, db: Session = Depends(get_db), _=Depends(require_super_admin)):
    started = monotonic()
    app = merchant.application(db)
    if not app or app.revision != revision:
        raise HTTPException(409, '配置版本已变化，请刷新并重新校验')
    identity, material = merchant.app_credentials(db, app)
    accepted = False
    if not identity.validation['ready']:
        message = '离线校验未通过，请补齐材料后保存并重试'
    elif identity.signing_mode != 'certificate':
        message = '当前为裸公钥模式，证书查询不适用；请在开放平台核对应用登记'
    else:
        serial = identity.validation['serials']['alipay_cert']
        try:
            reply = merchant.gateway.alipay_call(identity, material, 'alipay.open.app.alipaycert.download',
                                                {'alipay_cert_sn': serial})
            accepted = reply.get('code') == '10000' and bool(reply.get('alipay_cert_content'))
            message = ('网关已接受本版本签名的证书查询，返回证书且响应验签通过' if accepted else
                       '响应验签通过，但证书查询未成功；请核对开放平台的应用登记、证书和接口配置')
        except merchant.gateway.PaymentError:
            message = '未取得可验签的网关响应，请检查网络、证书链、应用登记及加密设置'
    return JSONResponse(dict(revision=revision, accepted=accepted, message=message,
                             diagnostic_id=secrets.token_hex(6), elapsed_ms=round((monotonic()-started)*1000),
                             scope='本次只校验平台应用。上线状态和产品签约请在开放平台核对；商家授权及账单权限须本人扫码后按授权接口清单核验，账单可用性须另行只读查询。'),
                        headers=HEADERS)


@router.post(PLATFORM + '/materials')
async def upload_materials(configuration: str = Form(...), files: list[UploadFile] = File(...),
                           db: Session = Depends(get_db), _=Depends(require_super_admin)):
    from .alipay_material_upload import identify, LABELS
    from pydantic import ValidationError
    try:
        payload = ApplicationIn.model_validate(merchant.payment_crypto.json_unique(configuration))
    except (ValueError, ValidationError):
        raise HTTPException(422, '上传配置格式无效，请刷新后重试') from None
    if payload.reference or payload.secret_material:
        raise HTTPException(422, '上传独立材料前请取消引用运营方材料；不能混合文本凭据')
    if not 1 <= len(files) <= 6:
        raise HTTPException(422, '一次请选择1至6份材料')
    selected = []
    for file in files:
        raw = await file.read(64001)
        if len(raw) > 64000:
            raise HTTPException(413, '每份材料最多64KB')
        selected.append((file.filename or '', raw))
    try:
        updates = identify(selected, payload.app_id, payload.signing_mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    values = payload.model_dump(exclude={'secret_material'})
    values['enabled'] = False  # 上传轮换一律停用；不可顺带开放扫码。
    saved = merchant.save_application(db, values, updates)
    return {'configuration': saved, 'detected': [LABELS[k] for k in updates],
            'message': '材料已识别并加密保存为未开放配置，请核对校验结果后再启用'}


@router.get(TENANT, response_model=MerchantAuthorizationOut)
def tenant_status(request: Request, db: Session = Depends(get_db), actor=Depends(admin)):
    status = MerchantAuthorizationOut.model_validate(merchant.status(db, actor.id, request.cookies.get(merchant.COOKIE)))
    return JSONResponse(status.model_dump(mode='json'), headers=HEADERS)


@router.post(TENANT + '/start', response_model=MerchantAuthorizationStartOut)
def start(db: Session = Depends(get_db), actor=Depends(admin)):
    identity, nonce = merchant.start(db, actor.id)
    url = 'https://openauth.alipay.com/oauth2/appToAppAuth.htm?' + urlencode({
        'app_id': identity.app_id, 'redirect_uri': identity.public_origin + merchant.CALLBACK,
        'state': nonce,
    })
    response = JSONResponse({'authorization_url': url}, headers=HEADERS)
    response.set_cookie(merchant.COOKIE, nonce, max_age=600, secure=True, httponly=True, samesite='lax', path='/')
    return response


@router.get(merchant.CALLBACK, include_in_schema=False)
def callback(request: Request, db: Session = Depends(get_db)):
    fields = {key: request.query_params.getlist(key) for key in ('app_auth_code', 'app_id', 'state')}
    if all(len(values) <= 1 and all(value.isascii() for value in values) for values in fields.values()):
        merchant.capture(db, request.cookies.get(merchant.COOKIE),
                         request.query_params.get('app_auth_code'), request.query_params.get('app_id'),
                         request.query_params.get('state'))
    return RedirectResponse(merchant.TENANT_PATH + '?alipay_authorization=return', status_code=303, headers=HEADERS)


@router.post(TENANT + '/confirm', response_model=MerchantAuthorizationOut)
def confirm(payload: ConfirmationIn, request: Request, response: Response, db: Session = Depends(get_db), actor=Depends(admin)):
    response.headers.update(HEADERS)
    return merchant.confirm(db, actor.id, request.cookies.get(merchant.COOKIE), payload.merchant_pid.strip())


@router.delete(TENANT)
def disconnect(db: Session = Depends(get_db), _=Depends(admin)):
    merchant.disconnect(db)
    return {'message': '已停止本系统的支付宝商家查询'}
