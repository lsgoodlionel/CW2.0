"""FastAPI 应用入口。"""
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError

from .config import settings
from .schemas_read import HealthOut
from .init_db import init_db
from .oplog import OperationLogMiddleware
from .auth_mw import AuthMiddleware
from .routers import (
    company, accounts, vouchers, attachments, reports, data_io, ledgers, logs,
    customers, personnel, workflow, expense, expense_apply, auth, users, presets,
    about, contracts, tax, platform, diag,
)
from . import diag as diag_svc
from . import intake_router, llm_settings, financial_rules, report_disclosures, llm_evaluation_jobs
from .version import APP_NAME, APP_VERSION


@asynccontextmanager
async def lifespan(app: FastAPI):
    from .tenant import install_tenant_isolation
    diag_svc.install_log_capture()   # 运行日志采集(供出错时上传上下文)
    logging.getLogger('uvicorn.access').addFilter(_merchant_callback_access)
    install_tenant_isolation()   # 注册租户隔离事件(启动一次)
    init_db()
    from .data_lifecycle import replay
    from .database import SessionLocal
    set_current_tenant = __import__('app.tenant',fromlist=['set_current_tenant']).set_current_tenant
    set_current_tenant(None)
    with SessionLocal() as db:replay(db)
    from .transaction_worker import start
    stop,worker=start()
    from .mail_worker import start as start_mail
    mail_stop,mail_thread=start_mail()
    from .billing_notifications import start as start_messages
    message_stop,message_thread=start_messages()
    from .platform_backups import start as start_backup
    backup_stop,backup_thread=start_backup()
    from .subscription_renewal import start as start_renewal
    renewal_stop,renewal_thread=start_renewal()
    try:yield
    finally:
        renewal_stop.set();renewal_thread.join(timeout=2)
        backup_stop.set();backup_thread.join(timeout=2);stop.set();mail_stop.set();message_stop.set();worker.join(timeout=2);mail_thread.join(timeout=2);message_thread.join(timeout=2)


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)

def _merchant_callback_access(record):
    from .alipay_merchant import CALLBACK
    # Uvicorn 通常记录完整请求目标；回跳查询串含一次性授权码。
    return not (isinstance(record.args, tuple) and len(record.args) > 2
                and str(record.args[2]).split('?', 1)[0].rstrip('/') == CALLBACK)

@app.exception_handler(RequestValidationError)
async def validation_error(request:Request,exc:RequestValidationError):
    # 验证失败不把密码、授权码、一次性验证码或用户原始输入复制回响应。
    return JSONResponse(status_code=422,content={'detail':[{key:value for key,value in error.items() if key in ('loc','msg','type')} for error in exc.errors()]})

origins = ["*"] if settings.cors_origins.strip() == "*" else [
    o.strip() for o in settings.cors_origins.split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
# 操作日志中间件(记录数据变更与导入导出/下载行为)
app.add_middleware(OperationLogMiddleware)
# 鉴权中间件(全站强制登录 + 权限校验)——最后添加使其最外层,先于日志运行
app.add_middleware(AuthMiddleware)
from . import platform_ops
app.add_middleware(platform_ops.MetricsMiddleware)
from .upgrade_guard import middleware as upgrade_maintenance
app.middleware('http')(upgrade_maintenance)
app.include_router(platform_ops.router)
from . import subscription_renewal
app.include_router(subscription_renewal.router)
from . import platform_agreements
app.include_router(platform_agreements.router)
from . import platform_backups
app.include_router(platform_backups.router)
from . import data_lifecycle
app.include_router(data_lifecycle.router)
from . import platform_account_recovery
app.include_router(platform_account_recovery.router)


@app.exception_handler(Exception)
async def _unhandled_exc(request: Request, exc: Exception):
    """未处理异常/500:触发诊断日志打包上传(后台、节流),返回统一 500。"""
    diag_svc.report_exception(exc, {
        "path": request.url.path, "method": request.method,
        "trigger": "unhandled",
    })
    return JSONResponse({"detail": "服务器内部错误"}, status_code=500)


@app.get("/api/health", tags=["system"], response_model=HealthOut)
def health():
    return {"status": "ok"}


app.include_router(company.router)
from . import transaction_router
app.include_router(transaction_router.router)
from . import alipay_merchant_router
app.include_router(alipay_merchant_router.router)
app.include_router(accounts.router)
app.include_router(vouchers.router)
app.include_router(attachments.router)
app.include_router(reports.router)
app.include_router(report_disclosures.router)
from . import report_package
app.include_router(report_package.router)
from . import report_workspace
app.include_router(report_workspace.router)
from . import statutory_notes,sector_statements,complex_consolidation
app.include_router(statutory_notes.router)
app.include_router(sector_statements.router)
app.include_router(complex_consolidation.router)
from . import complex_statements
app.include_router(complex_statements.router)
from . import valuation_workpapers,regulatory_workpapers
app.include_router(valuation_workpapers.router)
app.include_router(regulatory_workpapers.router)
from . import insurance_regulatory_forms
app.include_router(insurance_regulatory_forms.router)
from . import advanced_measurement,regulatory_details
app.include_router(advanced_measurement.router)
app.include_router(regulatory_details.router)
from . import bank_disclosures
app.include_router(bank_disclosures.router)
from . import sector_reports, consolidated_reports
app.include_router(sector_reports.router)
app.include_router(consolidated_reports.router)
from . import consolidated_statements
app.include_router(consolidated_statements.router)
app.include_router(llm_evaluation_jobs.router)
app.include_router(data_io.router)
app.include_router(ledgers.router)
app.include_router(logs.router)
app.include_router(customers.router)
app.include_router(personnel.router)
app.include_router(workflow.router)
app.include_router(expense.router)
app.include_router(expense_apply.router)
app.include_router(auth.router)
from . import email_router
app.include_router(email_router.router)
app.include_router(users.router)
app.include_router(presets.router)
app.include_router(about.router)
app.include_router(contracts.router)
app.include_router(tax.router)
app.include_router(platform.router)
from . import payment_router
app.include_router(payment_router.router)
from . import billing_router
app.include_router(billing_router.router)
from . import billing_notifications
app.include_router(billing_notifications.router)
app.include_router(diag.router)
app.include_router(intake_router.router)
app.include_router(llm_settings.router)
app.include_router(financial_rules.router)

# 个人支付个税联审：只读预览，不自动代报。
from .routers.tax_personal_income import router as tax_personal_income_router
app.include_router(tax_personal_income_router)
