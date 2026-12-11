"""平台维护第三方应用，企业管理员在原浏览器完成扫码和归属确认。"""
from datetime import datetime
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response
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
