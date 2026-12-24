"""整站数据一键导入/导出。

导出:打包为 zip —— `data.json`(企业信息/科目/凭证/分录/附件元数据)
     + `attachments/<stored_name>` 附件文件。
导入:读取 zip 快照,**整体替换**现有数据(事务保护);SaaS 租户内导入只替换本租户业务数据。
"""
import io
import json
import uuid
import zipfile
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.responses import StreamingResponse
from sqlalchemy import select, delete, text
from sqlalchemy.orm import Session, selectinload

from ..database import get_db
from ..config import settings
from .. import models, schemas
from .. import llm_settings
from .. import financial_rules
from ..report_disclosures import ReportFact, validate_fact
from ..report_workspace import ReportingWorkspace,WorkspaceBackup,validate_payload as validate_workspace_payload
from ..intake_models import IntakeBatch, IntakeDocument
from ..intake_group_models import IntakeBatchGroup
from ..intake_guard import IntakePostingReview
from ..intake_feedback import AccountSuggestionFeedback
from ..schemas_read import DataImportOut

router = APIRouter(prefix="/api/data", tags=["data"])
from .. import payment_models, identity_models, billing_models  # Register platform tables before isolated Base.metadata.create_all.
from .. import transaction_models, transaction_backup

EXPORT_VERSION = 52
# 52：平台套餐规则和租户生效快照。
# 51：自动交易凭证完整版本与更正记账凭证、科目及审批引用。
# 50：凭证往来单位更正的审批内容及原凭证、客户引用。
# 49：整站增加原单退款核算书、数据权利申请及申请人身份。
# 48：平台自动续费授权/周期归档；恢复一律暂停扣款，企业ZIP不得包含平台订阅授权。
# 46：指定人员交易来源核对及引用重映射。
# 45：交易凭证删除/重建归档及引用恢复；旧程序不具备删除后显式重建保护。
# 44：订阅分月草稿引用重映射与复核清除；旧程序不能解释月度收入过账保护。
# 43：官方支付交易原件/可靠补件任务与非银行交易附件；恢复暂停补件、不重复导入资金。
# 42：平台运营主体、订阅退款与发票台账；恢复不自动发起金融及开票操作。
# 41：交易引用统一财务模板（稳定名称/目录编码），保留暂记草稿核验边界；旧程序不能安全解释该政策。
# 1-7 见历史;8:用户/角色/权限;9:费用申请 + 附件多归属(扁平附件表)
# 10:企业信息导出全部字段;11:合同管理 + 税务申报记录(含其附件归属)
# 21:多租户——导出租户与成员关系,并在租户上下文下按租户作用域导出
# 22:凭证 required_attachment_kinds(必需附件类型)纳入备份;租户订阅字段(plan 等)可选携带
SUPPORTED_VERSIONS = set(range(1, EXPORT_VERSION + 1))


def _json_safe(v):
    """将 Decimal / date / datetime 转为 JSON 可序列化形式。"""
    from decimal import Decimal as _D
    from datetime import date as _date, datetime as _datetime
    if isinstance(v, _D):
        return str(v)
    if isinstance(v, (_date, _datetime)):
        return v.isoformat()
    return v


def _company_dict(c: models.CompanyInfo | None) -> dict:
    """导出企业信息全部字段(动态取列,新增字段自动纳入);id 除外。JSON 安全。"""
    if c is None:
        return {}
    return {col.name: _json_safe(getattr(c, col.name))
            for col in c.__table__.columns if col.name != "id"}


@router.get("/export")
def export_data(db: Session = Depends(get_db)):
    """导出整站数据为 zip 备份文件(HTTP 下载)。"""
    data = build_backup_zip(db)
    filename = f"finance-backup-{datetime.now():%Y%m%d-%H%M%S}.zip"
    return StreamingResponse(
        io.BytesIO(data), media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def build_backup_zip(db: Session) -> bytes:
    """构建整站备份 zip 的字节(供 HTTP 导出与命令行备份复用,不涉及鉴权)。"""
    # 按当前租户取企业信息(经租户过滤),而非固定 id=1(避免跨租户带出他人企业资料)
    company = db.scalar(select(models.CompanyInfo).order_by(models.CompanyInfo.id).limit(1))
    accounts = db.scalars(select(models.Account).order_by(models.Account.code)).all()
    account_code = {a.id: a.code for a in accounts}

    vouchers = db.scalars(
        select(models.Voucher).order_by(models.Voucher.id).options(
            selectinload(models.Voucher.entries),
            selectinload(models.Voucher.attachments),
        )
    ).all()

    customers = db.scalars(select(models.Customer).order_by(models.Customer.id)).all()
    links = db.scalars(select(models.VoucherLink)).all()
    subs = db.scalars(select(models.SubAccount).order_by(models.SubAccount.code)).all()
    acc_code = {a.id: a.code for a in accounts}
    role_names = {r.id: r.name for r in db.scalars(select(models.Role)).all()}

    # 多租户作用域:租户上下文下(scope_tid 非空)仅导出该租户及其成员;
    # 无上下文(命令行/平台全量)导出全部。Tenant/TenantMembership/User 非租户隔离表,直查全量后按作用域筛选。
    from ..tenant import get_current_tenant
    from ..config import is_saas
    scope_tid = get_current_tenant() if is_saas() else None
    from .. import payment_backup,identity_backup
    all_tenants = db.scalars(select(models.Tenant).order_by(models.Tenant.id)).all()
    tenants = [t for t in all_tenants if scope_tid is None or t.id == scope_tid]
    scope_tenant_ids = {t.id for t in tenants}
    all_memberships = db.scalars(select(models.TenantMembership)).all()
    memberships = [m for m in all_memberships
                   if scope_tid is None or m.tenant_id in scope_tenant_ids]
    scope_user_ids = {m.user_id for m in memberships}
    all_users = db.scalars(select(models.User)).all()
    uid_to_username = {u.id: u.username for u in all_users}
    # 租户作用域下仅导出该租户成员用户;不带出平台超管账号(避免其用户名/密码哈希跨租户泄露)。
    # 恢复端 _ensure_super_admin 会在缺少超管时兜底重建,无需在导出中夹带。
    export_users = [u for u in all_users
                    if scope_tid is None or u.id in scope_user_ids and not u.is_super_admin]
    export_user_ids={u.id for u in export_users}
    scope_tenant_name = next((t.name for t in tenants if t.id == scope_tid), None)

    payload = {
        "version": EXPORT_VERSION,
        "platform_payments": payment_backup.export(db) if scope_tid is None else None,
        "platform_identity": identity_backup.export(db) if scope_tid is None else None,
        "tenant_transactions": transaction_backup.export(db),
        "exported_at": datetime.now().isoformat(),
        "tenant_id": scope_tid,
        "tenant_name": scope_tenant_name,
        "company": _company_dict(company),
        "llm_settings": [
            {"tenant_ref": row.tenant_id, "base_url": row.base_url,
             "model": row.model, "enabled": row.enabled,
             "timeout_seconds": row.timeout_seconds,
             "encrypted_api_key": row.encrypted_api_key}
            for row in db.scalars(select(llm_settings.LlmSettings)).all()
        ],
        "financial_rules": [
            {"tenant_ref": row.tenant_id, "name": row.name, "version": row.version,
             "status": row.status, "signal": row.signal, "role": row.role,
             "event": row.event, "lines": row.lines, "rationale": row.rationale,
             "created_at": _json_safe(row.created_at),
             "approved_at": _json_safe(row.approved_at),
             "company_tax_id": row.company_tax_id,
             "approval_note": row.approval_note}
            for row in db.scalars(select(financial_rules.FinancialRule)
                                  .order_by(financial_rules.FinancialRule.id)).all()
        ],
        "report_facts": [
            {"tenant_ref": row.tenant_id, "year": row.year, "key": row.key, "value": row.value,
             "status": row.status, "basis": row.basis, "updated_at": _json_safe(row.updated_at)}
            for row in db.scalars(select(ReportFact).order_by(ReportFact.id)).all()
        ],
        "reporting_workspaces": [
            {"ref":row.id,"tenant_ref":row.tenant_id,**{key:_json_safe(getattr(row,key)) for key in (
                'title','kind','year','payload','fingerprint','engine_version','status','revision','created_by',
                'events','needs_revalidation','synthetic','archives','created_at','updated_at')}}
            for row in db.scalars(select(ReportingWorkspace).order_by(ReportingWorkspace.id)).all()
        ],
        "financial_rule_preset_overrides": [
            {"tenant_ref": row.tenant_id, "preset_code": row.preset_code,
             "disabled": row.disabled}
            for row in db.scalars(select(financial_rules.FinancialRulePresetOverride)).all()
        ],
        "company_seals": [
            {"kind": seal.kind, "sha256": seal.sha256,
             "file": f"seals/{seal.tenant_id}/{seal.kind}.png", "tenant_id": seal.tenant_id}
            for seal in db.scalars(select(models.CompanySeal)).all()
        ],
        "accounts": [
            {"code": a.code, "name": a.name, "category": a.category,
             "direction": a.direction, "is_active": a.is_active}
            for a in accounts
        ],
        "sub_accounts": [
            {"account_code": acc_code.get(s.account_id, ""), "code": s.code,
             "name": s.name, "note": s.note, "is_active": s.is_active,
             "sort_no": s.sort_no}
            for s in subs
        ],
        "customers": [
            {"ref": c.id, "party_type": c.party_type, "name": c.name,
             "short_name": c.short_name,
             "tax_number": c.tax_number, "address": c.address, "phone": c.phone,
             "bank_name": c.bank_name, "bank_account": c.bank_account,
             "contact_person": c.contact_person, "contact_phone": c.contact_phone,
             "email": c.email, "note": c.note, "is_active": c.is_active}
            for c in customers
        ],
        "org_units": [
            {"ref": u.id, "parent_ref": u.parent_id, "name": u.name,
             "sort_no": u.sort_no, "note": u.note}
            for u in db.scalars(select(models.OrgUnit).order_by(models.OrgUnit.id)).all()
        ],
        "employees": [
            {"ref": e.id, "employee_no": e.employee_no, "name": e.name, "gender": e.gender,
             "phone": e.phone, "id_number": e.id_number, "email": e.email,
             "hire_date": e.hire_date, "equity_ratio": str(e.equity_ratio),
             "status": e.status, "note": e.note,
             "positions": [
                 {"org_unit_ref": p.org_unit_id, "role_type": p.role_type,
                  "position": p.position} for p in e.positions
             ]}
            for e in db.scalars(select(models.Employee).order_by(models.Employee.id)
                                .options(selectinload(models.Employee.positions))).all()
        ],
        "links": [
            {"source_ref": link.source_id, "target_ref": link.target_id,
             "relation_type": link.relation_type, "note": link.note}
            for link in links
        ],
        "workflow_definitions": [
            {"ref": d.id, "name": d.name, "biz_type": d.biz_type, "note": d.note,
             "is_active": d.is_active,
             "steps": [{"step_no": s.step_no, "name": s.name,
                        "approver_type": s.approver_type,
                        "approver_employee_ref": s.approver_employee_id,
                        "approver_role": s.approver_role} for s in d.steps]}
            for d in db.scalars(select(models.WorkflowDefinition)
                                .options(selectinload(models.WorkflowDefinition.steps))).all()
        ],
        "workflow_instances": [
            {"ref": ins.id, "definition_ref": ins.definition_id, "biz_type": ins.biz_type,
             "biz_id": ins.biz_id, "title": ins.title,
             **({"counterparty_change": ins.counterparty_change} if ins.counterparty_change is not None else {}),
             "applicant_ref": ins.applicant_employee_id, "status": ins.status,
             "current_step_no": ins.current_step_no,
             "created_at": ins.created_at.isoformat() if ins.created_at else None,
             "tasks": [{"step_no": t.step_no, "step_name": t.step_name,
                        "approver_ref": t.approver_employee_id, "result": t.result,
                        "comment": t.comment,
                        "acted_at": t.acted_at.isoformat() if t.acted_at else None}
                       for t in ins.tasks]}
            for ins in db.scalars(select(models.WorkflowInstance)
                                  .options(selectinload(models.WorkflowInstance.tasks))).all()
        ],
        "expense_applications": [
            {"ref": a.id, "apply_no": a.apply_no, "applicant_ref": a.applicant_employee_id,
             "org_unit_ref": a.org_unit_id, "apply_type": a.apply_type, "reason": a.reason,
             "contract_ref": a.contract_id,
             "estimated_amount": str(a.estimated_amount), "status": a.status,
             "workflow_instance_ref": a.workflow_instance_id, "note": a.note,
             "created_at": a.created_at.isoformat() if a.created_at else None,
             "items": [{"category": it.category, "account_code": acc_code.get(it.account_id, ""),
                        "sub_account": it.sub_account, "amount": str(it.amount),
                        "note": it.note} for it in a.items]}
            for a in db.scalars(select(models.ExpenseApplication)
                                .options(selectinload(models.ExpenseApplication.items))).all()
        ],
        "expense_claims": [
            {"ref": c.id, "claim_no": c.claim_no, "applicant_ref": c.applicant_employee_id,
             "org_unit_ref": c.org_unit_id, "application_ref": c.application_id,
             "contract_ref": c.contract_id, "reason": c.reason,
             "total_amount": str(c.total_amount), "status": c.status,
             "workflow_instance_ref": c.workflow_instance_id,
             "voucher_ref": c.voucher_id, "note": c.note,
             "created_at": c.created_at.isoformat() if c.created_at else None,
             "items": [{"category": it.category, "account_code": acc_code.get(it.account_id, ""),
                        "sub_account": it.sub_account, "amount": str(it.amount),
                        "note": it.note} for it in c.items]}
            for c in db.scalars(select(models.ExpenseClaim)
                                .options(selectinload(models.ExpenseClaim.items))).all()
        ],
        "contracts": [
            {"ref": ct.id, "contract_no": ct.contract_no, "name": ct.name,
             "category": ct.category, "direction": ct.direction, "customer_ref": ct.customer_id,
             "party_name": ct.party_name, "amount": str(ct.amount),
             "tax_rate": str(ct.tax_rate), "tax_amount": str(ct.tax_amount),
             "sign_date": ct.sign_date.isoformat() if ct.sign_date else None,
             "start_date": ct.start_date.isoformat() if ct.start_date else None,
             "end_date": ct.end_date.isoformat() if ct.end_date else None,
             "status": ct.status, "our_signatory": ct.our_signatory,
             "counterparty_contact": ct.counterparty_contact, "note": ct.note,
             "created_at": ct.created_at.isoformat() if ct.created_at else None,
             "voucher_links": [{"voucher_ref": lk.voucher_id, "note": lk.note}
                               for lk in ct.voucher_links]}
            for ct in db.scalars(select(models.Contract)
                                 .options(selectinload(models.Contract.voucher_links))).all()
        ],
        "tax_filings": [
            {"ref": t.id, "tax_item": t.tax_item, "tax_type": t.tax_type, "taxpayer_type": t.taxpayer_type, "period": t.period,
             "period_start": t.period_start.isoformat() if t.period_start else None,
             "period_end": t.period_end.isoformat() if t.period_end else None,
             "tax_basis": str(t.tax_basis), "tax_amount": str(t.tax_amount),
             "paid_amount": str(t.paid_amount),
             "filed_date": t.filed_date.isoformat() if t.filed_date else None,
             "status": t.status, "note": t.note,
             "created_at": t.created_at.isoformat() if t.created_at else None}
            for t in db.scalars(select(models.TaxFiling)).all()
        ],
        "tax_adjustments": [
            {"year": a.year, "line_no": a.line_no,
             "book_amount": str(a.book_amount), "tax_amount": str(a.tax_amount),
             "add_amount": str(a.add_amount), "reduce_amount": str(a.reduce_amount),
             "note": a.note, "created_at": a.created_at.isoformat() if a.created_at else None}
            for a in db.scalars(select(models.TaxAdjustment)).all()
        ],
        "tax_loss_carryovers": [
            {"report_year": lc.report_year, "line_no": lc.line_no,
             "loss_amount": str(lc.loss_amount), "pending_amount": str(lc.pending_amount),
             "offset_amount": str(lc.offset_amount), "note": lc.note, "created_at": lc.created_at.isoformat() if lc.created_at else None}
            for lc in db.scalars(select(models.TaxLossCarryover)).all()
        ],
        "tax_asset_depreciations": [
            {"report_year": ad.report_year, "line_no": ad.line_no,
             "orig_value": str(ad.orig_value), "book_dep": str(ad.book_dep),
             "tax_basis": str(ad.tax_basis), "tax_dep": str(ad.tax_dep), "note": ad.note, "created_at": ad.created_at.isoformat() if ad.created_at else None}
            for ad in db.scalars(select(models.TaxAssetDepreciation)).all()
        ],
        "tax_rd_deductions": [
            {"report_year": rd.report_year, "line_no": rd.line_no,
             "amount": str(rd.amount), "note": rd.note, "created_at": rd.created_at.isoformat() if rd.created_at else None}
            for rd in db.scalars(select(models.TaxRdDeduction)).all()
        ],
        "tax_accel_deprs": [
            {"year": ac.year, "line_no": ac.line_no, "orig_value": str(ac.orig_value),
             "book_dep": str(ac.book_dep), "tax_normal": str(ac.tax_normal),
             "accel_dep": str(ac.accel_dep), "reduce_amount": str(ac.reduce_amount),
             "note": ac.note, "created_at": ac.created_at.isoformat() if ac.created_at else None}
            for ac in db.scalars(select(models.TaxAccelDepr)).all()
        ],
        "tax_preferences": [
            {"report_year": pf.report_year, "code": pf.code,
             "amount": str(pf.amount), "note": pf.note, "created_at": pf.created_at.isoformat() if pf.created_at else None}
            for pf in db.scalars(select(models.TaxPreference)).all()
        ],
        "tax_salary_adjusts": [
            {"report_year": s.report_year, "line_no": s.line_no,
             "book_amount": str(s.book_amount), "actual_amount": str(s.actual_amount),
             "prev_carry": str(s.prev_carry), "tax_amount": str(s.tax_amount), "note": s.note, "created_at": s.created_at.isoformat() if s.created_at else None}
            for s in db.scalars(select(models.TaxSalaryAdjust)).all()
        ],
        "tax_ad_medias": [
            {"report_year": m.report_year, "line_no": m.line_no,
             "amount": str(m.amount), "note": m.note, "created_at": m.created_at.isoformat() if m.created_at else None}
            for m in db.scalars(select(models.TaxAdMedia)).all()
        ],
        "roles": [
            {"name": r.name, "note": r.note, "is_system": r.is_system,
             "perms": [p.perm for p in r.permissions]}
            for r in db.scalars(select(models.Role)
                                .options(selectinload(models.Role.permissions))).all()
        ],
        "users": [
            {"username": u.username, **({"lifecycle_ref":u.lifecycle_ref,"password_hash": u.password_hash,"email":u.email,"email_verified_at":_json_safe(u.email_verified_at)} if scope_tid is None else {}),
             "display_name": u.display_name, "employee_ref": u.employee_id,
             "is_super_admin": u.is_super_admin, "is_active": u.is_active,
             "role_names": [r.name for r in u.roles]}
            for u in export_users
        ],
        "platform_plans": [{c.name: _json_safe(getattr(p, c.name)) for c in p.__table__.columns}
                           for p in db.scalars(select(models.PlatformPlan))] if scope_tid is None else [],
        "tenants": [
            {"ref": t.id, "name": t.name, "code": t.code,
             "is_active": t.is_active, "note": t.note or "",
             "plan": t.plan, "status": t.status,
             "expires_at": t.expires_at or "", "max_users": t.max_users,
             **({"plan_limits":t.plan_limits,"lifecycle_ref":t.lifecycle_ref,"owner_email":t.owner_email,"notification_email":t.notification_email,"notification_email_verified_at":_json_safe(t.notification_email_verified_at),"notification_confirmed_by_username":uid_to_username.get(t.notification_confirmed_by_user_id)} if scope_tid is None else {})}
            for t in tenants
        ],
        "tenant_memberships": [
            {"tenant_ref": m.tenant_id, "username": uid_to_username.get(m.user_id, ""),
             "is_tenant_admin": m.is_tenant_admin,"is_active":m.is_active,"display_name":m.display_name,"employee_ref":m.employee_id}
            for m in memberships if m.user_id in export_user_ids and uid_to_username.get(m.user_id)
        ],
        "auth_presets": [
            {"org_unit_ref": p.org_unit_id, "emp_role_type": p.emp_role_type,
             "position": p.position, "starter_key": p.starter_key,
             "role_name": role_names.get(p.role_id, ""), "note": p.note}
            for p in db.scalars(select(models.AuthPreset)).all()
        ],
        "operation_logs": [
            {"created_at": lg.created_at.isoformat() if lg.created_at else None,
             "action_type": lg.action_type, "action": lg.action, "method": lg.method,
             "path": lg.path, "entity_id": lg.entity_id, "summary": lg.summary,
             "operator": lg.operator, "detail": lg.detail, "status_code": lg.status_code,
             "duration_ms": lg.duration_ms, "ip": lg.ip}
            for lg in db.scalars(
                select(models.OperationLog).order_by(models.OperationLog.id)).all()
        ],
        "vouchers": [],
    }

    # 凭证(v9 起附件改为扁平表统一导出,凭证内不再内嵌)
    for v in vouchers:
        payload["vouchers"].append({
            "ref": v.id,
            "voucher_no": v.voucher_no,
            "voucher_date": v.voucher_date.isoformat(),
            "note": v.note, "status": v.status,
            "required_attachment_kinds": v.required_attachment_kinds or "",
            "customer_ref": v.customer_id,
            "entries": [
                {"line_no": e.line_no, "summary": e.summary,
                 "account_code": account_code.get(e.account_id, ""),
                 "sub_account": e.sub_account,
                 "debit": str(e.debit), "credit": str(e.credit)}
                for e in v.entries
            ],
        })

    # 扁平附件表:覆盖凭证/费用申请/费用报销全部归属(含同步到凭证的申请附件)
    file_map: list[tuple[str, Path]] = []
    payload["attachments"] = []
    for att in db.scalars(select(models.Attachment).order_by(models.Attachment.id)).all():
        src = Path(att.stored_path)
        arc_name = f"attachments/{att.id}_{src.name}"
        payload["attachments"].append({
            "ref": att.id, "kind": att.kind, "original_name": att.original_name,
            "mime_type": att.mime_type, "size_bytes": att.size_bytes,
            "archive_name": arc_name,
            "voucher_ref": att.voucher_id,
            "application_ref": att.expense_application_id,
            "claim_ref": att.expense_claim_id,
            "contract_ref": att.contract_id,
            "tax_filing_ref": att.tax_filing_id,
        })
        if src.exists():
            file_map.append((arc_name, src))

    payload["intake_batches"] = [
        {"id": batch.id, "tenant_ref": batch.tenant_id,
         "idempotency_key": batch.idempotency_key, "status": batch.status,
         "grouping_status": batch.grouping_status,
         "grouping_attempts": batch.grouping_attempts,
         "grouping_started_at": _json_safe(batch.grouping_started_at),
         "grouping_completed_at": _json_safe(batch.grouping_completed_at),
         "grouping_error": batch.grouping_error,
         "created_at": _json_safe(batch.created_at),
         "finished_at": _json_safe(batch.finished_at)}
        for batch in db.scalars(select(IntakeBatch).order_by(IntakeBatch.id)).all()
    ]
    payload["intake_batch_groups"] = [
        {"tenant_ref": group.tenant_id, "batch_ref": group.batch_id,
         "document_refs": group.document_ids, "reasons": group.reasons,
         "warnings": group.warnings, "status": group.status,
         "version": group.version, "created_at": _json_safe(group.created_at)}
        for group in db.scalars(select(IntakeBatchGroup).order_by(IntakeBatchGroup.id)).all()
    ]
    payload["intake_documents"] = []
    for document in db.scalars(select(IntakeDocument).order_by(IntakeDocument.id)).all():
        src = Path(document.stored_path)
        if not src.is_file():
            raise FileNotFoundError(f"收集原件缺失：{document.id}")
        arc_name = f"intake/{document.id}_{src.name}"
        payload["intake_documents"].append({
            "id": document.id, "tenant_ref": document.tenant_id, "sha256": document.sha256,
            "original_name": document.original_name, "archive_name": arc_name,
            "mime_type": document.mime_type, "size_bytes": document.size_bytes,
            "status": document.status, "document_type": document.document_type,
            "extracted_fields": document.extracted_fields, "warnings": document.warnings,
            "voucher_ref": document.voucher_id,
            "claim_ref": document.expense_claim_id,
            "batch_ref": document.batch_id,
            "created_at": _json_safe(document.created_at),
        })
        file_map.append((arc_name, src))

    # 留存智能制证来源标记；恢复时主键与原件路径可能变化，旧指纹不得重新授权过账。
    payload["intake_posting_reviews"] = [
        {"tenant_ref": review.tenant_id, "voucher_ref": review.voucher_id,
         "fingerprint": review.fingerprint, "reviewer_id": review.reviewer_id,
         "reviewed_at": _json_safe(review.reviewed_at)}
        for review in db.scalars(select(IntakePostingReview).order_by(IntakePostingReview.id)).all()
    ]

    payload["account_suggestion_feedback"] = [
        {"tenant_ref": row.tenant_id, "document_ref": row.document_id,
         "model_name": row.model_name, "signals": row.signals,
         "role": row.role, "event": row.event,
         "suggested_account_code": row.suggested_account_code,
         "final_account_code": row.final_account_code, "status": row.status,
         "review_note": row.review_note,
         "created_at": _json_safe(row.created_at),
         "reviewed_at": _json_safe(row.reviewed_at)}
        for row in db.scalars(select(AccountSuggestionFeedback)
                              .order_by(AccountSuggestionFeedback.id)).all()
    ]

    payload["archive_exports"] = []
    for record in db.scalars(select(models.ArchiveExportRecord).order_by(models.ArchiveExportRecord.id)).all():
        src = Path(record.stored_path)
        if not src.is_file():
            raise FileNotFoundError(f"归档包缺失：{record.archive_no}")
        arc_name = f"archives/{record.archive_no}.zip"
        payload["archive_exports"].append({
            "archive_no": record.archive_no, "fonds_no": record.fonds_no,
            "catalog_no": record.catalog_no, "case_no": record.case_no,
            "period": record.period, "mode": record.mode,
            "ledger_type": record.ledger_type, "voucher_count": record.voucher_count,
            "attachment_count": record.attachment_count,
            "manifest_json": record.manifest_json, "sha256": record.sha256,
            "size_bytes": record.size_bytes, "archive_name": arc_name,
            "tenant_id": record.tenant_id,
        })
        file_map.append((arc_name, src))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data.json", json.dumps(payload, ensure_ascii=False, indent=2))
        for seal in db.scalars(select(models.CompanySeal)).all():
            zf.writestr(f"seals/{seal.tenant_id}/{seal.kind}.png", seal.image_data)
        for arc_name, src in file_map:
            zf.write(src, arc_name)
    buffer.seek(0)
    return buffer.read()


def _find_member(zf: zipfile.ZipFile, target: str) -> str | None:
    """在 zip 中定位条目,容忍外层多套一层目录及 macOS 压缩噪声。

    例如手工压缩文件夹后,`data.json` 可能变成 `finance-backup-x/data.json`。
    """
    names = [n for n in zf.namelist() if "__MACOSX" not in n and not n.endswith("/")]
    if target in names:
        return target
    suffix = "/" + target
    candidates = [n for n in names if n.endswith(suffix)]
    if candidates:
        return min(candidates, key=len)  # 取层级最浅的
    return None


@router.post("/import", response_model=DataImportOut)
async def import_data(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """从 zip 备份恢复整站数据(整体替换现有数据)。"""
    # UploadFile 已落入可回退磁盘的临时文件；不要再把整个备份读入内存。
    await file.seek(0)
    file.file.seek(0, io.SEEK_END)
    size = file.file.tell()
    if size > settings.max_backup_upload_bytes:
        raise HTTPException(status_code=413, detail="备份文件超过 1 GiB 网页恢复上限，请联系管理员制定离线恢复方案")
    await file.seek(0)
    try:
        zf = zipfile.ZipFile(file.file)
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="不是有效的 zip 备份文件,请直接上传导出的 zip,勿先解压再压缩")
    with zf:
        data_member = _find_member(zf, "data.json")
        if data_member is None:
            raise HTTPException(
                status_code=400,
                detail="备份缺少 data.json。请上传导出得到的原始 zip(若被系统自动解压成文件夹,"
                       "请把文件夹里的文件直接打包,或重新导出)。",
            )
        try:
            payload = json.loads(zf.read(data_member).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="data.json 解析失败")
        if payload.get("version") not in SUPPORTED_VERSIONS:
            raise HTTPException(status_code=400, detail="备份版本不兼容")
        try:
            counts = _restore(db, zf, payload)
        except ValueError as error:
            db.rollback()
            raise HTTPException(status_code=400,detail=str(error)) from error
        return {"success": True, **counts}


def _dt(v):
    """ISO 字符串→datetime,空则 None。"""
    from datetime import datetime as _DT
    return _DT.fromisoformat(v) if v else None


def _restore_scope(payload: dict) -> int | None:
    """确定恢复作用域:SaaS 且处于租户上下文时返回该租户 id(租户级恢复),否则 None(整站恢复)。

    租户级恢复只替换当前租户的业务数据;用户、租户与成员关系是全局表,不受租户过滤,
    整表清空会波及全平台,故租户级恢复不清空它们,只做合并。私有化模式只有默认租户,
    仍按整站恢复处理(行为与单机版一致)。
    """
    from ..config import is_saas
    from ..tenant import get_current_tenant
    scope_tid = get_current_tenant() if is_saas() else None
    if scope_tid is not None and len(payload.get("tenants") or []) > 1:
        raise HTTPException(
            status_code=400,
            detail="该备份包含多个租户(平台全量备份),不能在单个租户内导入")
    return scope_tid


def _prepare_workspace_restore(payload):
    """先校验引用封闭性；不得让旧数字ID回落到恢复范围之外的现行记录。"""
    entries=payload.get('reporting_workspaces',[]);prepared=[];references={}
    tenant_refs={t.get('ref') for t in payload.get('tenants',[])}
    version=payload.get('version',1)
    for entry in entries:
        tenant_ref=entry.get('tenant_ref');reference=entry.get('ref')
        if version>=33 and (type(tenant_ref) is not int or tenant_ref not in tenant_refs):
            raise ValueError('工作底稿账套引用无效')
        if reference is not None and (type(reference) is not int or reference<=0):raise ValueError('工作底稿引用编号无效')
        if version>=33 and reference is None:raise ValueError('v33工作底稿缺少引用编号')
        if reference is not None:
            if reference in references:raise ValueError('工作底稿引用编号重复')
            references[reference]=entry
        item=WorkspaceBackup.model_validate({k:v for k,v in entry.items() if k not in {'tenant_ref','ref'}})
        data=item.model_dump(mode='json')
        data['payload']=validate_workspace_payload(item.kind,item.payload)
        data['events']=entry.get('events',[]);data['archives']=entry.get('archives',[])
        if len({record.revision for record in item.archives})!=len(item.archives) or any(record.revision>item.revision for record in item.archives):
            raise ValueError('底稿归档修订重复或超出当前修订')
        for record in item.archives:
            json.dumps(record.payload,allow_nan=False);json.dumps(record.result,allow_nan=False)
        data['created_at']=item.created_at;data['updated_at']=item.updated_at;data['needs_revalidation']=True
        prepared.append((entry,data))
    for entry,data in prepared:
        source=data['payload'].get('insurance_source') if data['kind']=='regulatory_details' else None
        if source is None:continue
        if version<33:raise ValueError('旧版本工作底稿不能携带跨底稿引用，请以v33重新导出')
        target=references.get(source['workspace_id'])
        if target is None:raise ValueError('监管明细所引用的保险主表未包含在备份中')
        if target.get('tenant_ref')!=entry.get('tenant_ref'):raise ValueError('监管明细不能跨账套引用保险主表')
        if target.get('kind')!='insurance_regulatory' or target.get('year')!=data['year']:
            raise ValueError('监管明细所引用底稿须为同年度保险主表')
        if data['payload'].get('year')!=data['year'] or target.get('payload',{}).get('year')!=target.get('year'):
            raise ValueError('跨底稿引用的记录年度与实际输入年度不一致')
    return prepared


def _restore(db: Session, zf: zipfile.ZipFile, payload: dict) -> dict:
    """在单个事务内清空并重建数据。附件文件落盘后再提交元数据。

    整站恢复(私有化 / 无租户上下文):整体替换全部数据,含用户、租户与成员关系。
    租户级恢复(SaaS 租户上下文):只替换当前租户的业务数据;已有账号不改动,
    新账号一律非超管,成员关系只增不删,其他租户与平台账号不受影响。
    """
    scope_tid = _restore_scope(payload)
    from .. import data_lifecycle
    if data_lifecycle.journal_required(db) and any(p.suffix in ('.json','.hold') for p in data_lifecycle.journal_path().iterdir()):
        raise ValueError('存在不可逆清理指令，禁止在线覆盖恢复；请在隔离副本停机恢复并完成指令重放')
    from ..config import is_saas
    if scope_tid is None and is_saas() and isinstance(payload.get('platform_payments'),dict) and payload['platform_payments'].get('orders'):
        raise ValueError('SaaS平台含支付台账的全量恢复须使用停机PostgreSQL一致性备份；账套内ZIP恢复不覆盖平台支付及订阅')
    if scope_tid is None and is_saas():raise ValueError('SaaS全站恢复须使用停机PostgreSQL一致性备份；应用ZIP仅支持企业账套恢复')
    if scope_tid is not None and payload.get('platform_identity'):raise ValueError('企业备份不得包含平台身份与邮件配置')
    from .. import payment_backup
    payment_rows=payment_backup.prepare_restore(db,payload,scope_tid)
    refs={v.get('ref') for v in payload.get('vouchers',[])}
    if any(w.get('biz_id') not in refs for w in payload.get('workflow_instances',[]) if w.get('biz_type')=='transaction_review' and (w.get('biz_id') is not None or w.get('status')=='pending')):
        raise HTTPException(400,'交易来源核对的凭证引用无效，未执行恢复')
    if any(w.get('biz_id') not in refs for w in payload.get('workflow_instances',[]) if w.get('biz_type')=='voucher' and w.get('status')=='pending'):
        raise HTTPException(400,'凭证入账审批的凭证引用无效，未执行恢复')
    from ..voucher_revision import KIND as VOUCHER_REVISION
    for instance in payload.get('workflow_instances', []):
        if instance.get('biz_type') == VOUCHER_REVISION:
            packet = instance.get('counterparty_change')
            if (payload.get('version', 0) < 51 or not isinstance(packet, dict)
                or instance.get('biz_id') not in refs or packet.get('book_voucher_id') not in refs
                or not isinstance(packet.get('account_codes'), dict)):
                raise HTTPException(400, '交易凭证更正版本引用无效，未执行恢复')
            from pydantic import ValidationError
            try:
                for side in ('before','after'):
                    that = schemas.VoucherCreate.model_validate(packet.get(side))
                    if any(not packet['account_codes'].get(str(e.account_id)) for e in that.entries):
                        raise ValueError()
            except (ValueError, ValidationError):
                raise HTTPException(400, '交易凭证更正快照或科目引用无效，未执行恢复') from None
            continue
        if instance.get('biz_type') != 'voucher_counterparty':
            continue
        change = instance.get('counterparty_change')
        if (payload.get('version', 0) < 50 or instance.get('biz_id') not in refs
            or not isinstance(change, dict) or
            any(not isinstance(change.get(key), str) for key in ('old_name', 'new_name', 'reason')) or
            any(change.get(key) is not None and type(change[key]) is not int for key in ('old_id', 'new_id'))):
            raise HTTPException(400, '往来单位更正的凭证引用或更正依据无效，未执行恢复')
    transaction_rows=transaction_backup.prepare(db,payload,scope_tid)
    workspace_rows = _prepare_workspace_restore(payload)
    import hashlib
    intake_files: list[tuple[dict, bytes]] = []
    for entry in payload.get("intake_documents", []):
        member = _find_member(zf, entry.get("archive_name", ""))
        if member is None:
            raise ValueError("收集原件备份缺失")
        content = zf.read(member)
        if hashlib.sha256(content).hexdigest() != entry.get("sha256"):
            raise ValueError("收集原件备份校验失败")
        intake_files.append((entry, content))
    # 租户级恢复:记下本租户员工 id,恢复后据此重新绑定已有账号的关联员工
    tenant_emp_ids: set[int] = set()
    if scope_tid is not None:
        tenant_emp_ids = set(db.scalars(select(models.Employee.id)).all())

    # 1. 清空(附件文件单独处理;租户上下文下 DELETE 自动只作用于本租户)
    # 先删引用 accounts 的子表(凭证分录、费用明细),再删 accounts,避免外键冲突
    db.execute(delete(models.VoucherLink))
    db.execute(delete(models.VoucherEntry))
    db.execute(delete(models.Attachment))
    db.execute(delete(IntakePostingReview))
    db.execute(delete(AccountSuggestionFeedback))
    db.execute(delete(IntakeBatchGroup))
    db.execute(delete(IntakeDocument))
    db.execute(delete(IntakeBatch))
    db.execute(delete(models.ContractVoucherLink))
    db.execute(delete(models.ExpenseItem))
    db.execute(delete(models.ExpenseApplicationItem))
    db.execute(delete(models.ExpenseClaim))
    db.execute(delete(models.ExpenseApplication))
    db.execute(delete(models.Voucher))
    db.execute(delete(models.ArchiveExportRecord))
    db.execute(delete(models.CompanySeal))
    db.execute(delete(models.Contract))
    db.execute(delete(models.TaxFiling))
    db.execute(delete(models.TaxAdjustment))
    db.execute(delete(models.TaxLossCarryover))
    db.execute(delete(models.TaxAssetDepreciation))
    db.execute(delete(models.TaxRdDeduction))
    db.execute(delete(models.TaxAccelDepr))
    db.execute(delete(models.TaxPreference))
    db.execute(delete(models.TaxSalaryAdjust))
    db.execute(delete(models.TaxAdMedia))
    db.execute(delete(models.SubAccount))
    db.execute(delete(models.Account))
    db.execute(delete(models.Customer))
    db.execute(delete(models.WorkflowTask))
    db.execute(delete(models.WorkflowInstance))
    db.execute(delete(models.WorkflowStep))
    db.execute(delete(models.WorkflowDefinition))
    db.execute(delete(models.EmployeePosition))
    db.execute(delete(models.Employee))
    db.execute(delete(models.OrgUnit))
    db.execute(delete(models.OperationLog))
    db.execute(delete(models.AuthPreset))
    db.execute(delete(llm_settings.LlmSettings))
    db.execute(delete(financial_rules.FinancialRule))
    db.execute(delete(ReportFact))
    db.execute(delete(ReportingWorkspace))
    db.execute(delete(financial_rules.FinancialRulePresetOverride))
    db.execute(delete(models.UserRole))
    db.execute(delete(models.RolePermission))
    if scope_tid is None:
        db.execute(delete(models.TenantMembership))   # 成员关系引用 user/tenant,先删
        db.execute(delete(models.User))
    db.execute(delete(models.Role))
    if scope_tid is None:
        db.execute(delete(models.Tenant))

    # 2. 企业信息(按当前租户定位;缺失则新建,tenant_id 由 before_flush 回填)
    company = db.scalar(select(models.CompanyInfo).order_by(models.CompanyInfo.id).limit(1))
    if company is None:
        company = models.CompanyInfo()
        db.add(company)
    for key, value in (payload.get("company") or {}).items():
        if key in {'accountant_employee_id','auditor_employee_id','bookkeeper_employee_id','recorder_employee_id','intake_claimant_employee_id'}:
            continue  # 员工恢复取得新ID后再按备份引用重连。
        if hasattr(company, key):
            setattr(company, key, value)

    # 印章随整站/租户备份恢复；校验摘要并强制映射到当前租户，防止跨租户写入。
    from ..seals import SEAL_KINDS, digest
    for item in payload.get("company_seals", []):
        if item.get("kind") not in SEAL_KINDS:
            raise HTTPException(status_code=400, detail="备份印章类型无效")
        member = _find_member(zf, item.get("file", ""))
        if member is None:
            raise HTTPException(status_code=400, detail="备份缺少印章图片")
        content = zf.read(member)
        if digest(content) != item.get("sha256"):
            raise HTTPException(status_code=400, detail="备份印章校验失败")
        db.add(models.CompanySeal(kind=item["kind"], image_data=content,
                                  sha256=item["sha256"],
                                  tenant_id=scope_tid or item.get("tenant_id") or 1))

    # 平台目录仅全局恢复可写；租户备份不能修改套餐。
    if scope_tid is None and "platform_plans" in payload:
        from .platform import PlanIn
        plans = []
        import re
        for item in payload["platform_plans"]:
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,19}", item.get("code", "")):
                raise ValueError("套餐编码无效")
            values = PlanIn(**item).model_dump()
            if values["billing_cycle"] not in {"manual", "month", "year"}:
                raise ValueError("套餐计费周期无效")
            plans.append(models.PlatformPlan(code=item["code"], **values))
        db.execute(delete(models.PlatformPlan))
        db.add_all(plans)

    # 2b. 租户(保留原 id,使业务数据 tenant_id 与成员关系可对齐)
    from ..config import DEFAULT_TENANT_ID
    ref_to_tenant_id: dict[int, int] = {}
    if scope_tid is not None:
        # 租户级恢复:不重建租户(保留当前租户及其订阅信息),备份中的租户一律映射到当前租户
        src_ref = next((t.get("ref") for t in payload.get("tenants", [])
                        if t.get("ref") is not None), DEFAULT_TENANT_ID)
        ref_to_tenant_id[src_ref] = scope_tid
    for t in payload.get("tenants", []) if scope_tid is None else []:
        tid_ref = t.get("ref")
        if tid_ref is None:
            continue
        tenant = models.Tenant(
            id=tid_ref, name=t.get("name", "默认企业"), code=t.get("code", ""),
            is_active=t.get("is_active", True), note=t.get("note", ""))
        # v22 起备份含订阅信息;旧备份缺失时沿用模型默认值
        for key in ("lifecycle_ref", "plan", "status", "expires_at", "max_users", "plan_limits", "owner_email", "notification_email"):
            if key in t:
                if key == 'plan_limits' and t[key] is not None:
                    from ..plan_limits import PlanLimits
                    tenant.plan_limits = PlanLimits.model_validate(t[key]).model_dump()
                else:
                    setattr(tenant, key, t[key])
        if t.get('notification_email_verified_at'):tenant.notification_email_verified_at=datetime.fromisoformat(t['notification_email_verified_at'])
        db.add(tenant)
        ref_to_tenant_id[tid_ref] = tid_ref
    # 旧备份(<21)无租户表:重建默认租户,保证业务数据 tenant_id 有对应租户
    if not ref_to_tenant_id:
        name = (payload.get("company") or {}).get("name") or "默认企业"
        db.add(models.Tenant(id=DEFAULT_TENANT_ID, name=name, code="default", is_active=True))
        ref_to_tenant_id[DEFAULT_TENANT_ID] = DEFAULT_TENANT_ID
    db.flush()

    # Model credentials remain encrypted in the backup. A different AUTH_SECRET
    # cannot decrypt them, so restore the non-secret settings with AI disabled.
    from cryptography.fernet import InvalidToken
    for entry in payload.get("llm_settings", []):
        timeout_seconds = entry.get('timeout_seconds', 20)
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 60:
            raise ValueError('模型超时设置无效')
        target_tid = scope_tid or ref_to_tenant_id.get(entry.get("tenant_ref"))
        if target_tid is None:
            continue
        encrypted_key = entry.get("encrypted_api_key", "")
        if encrypted_key:
            try:
                llm_settings._fernet().decrypt(encrypted_key.encode())
            except (InvalidToken, HTTPException, ValueError):
                encrypted_key = ""
        db.add(llm_settings.LlmSettings(
            timeout_seconds=timeout_seconds,
            tenant_id=target_tid, base_url=entry.get("base_url") or llm_settings.DEFAULT_BASE_URL,
            model=entry.get("model", ""), encrypted_api_key=encrypted_key,
            enabled=bool(entry.get("enabled") and encrypted_key)))

    # 3. 科目
    code_to_account: dict[str, models.Account] = {}
    for a in payload.get("accounts", []):
        acc = models.Account(
            code=a["code"], name=a["name"], category=a["category"],
            direction=a["direction"], is_active=a.get("is_active", True),
        )
        db.add(acc)
        code_to_account[a["code"]] = acc

    # v27：审批状态和版本由备份保存；跨账套恢复须重新映射且科目仍存在。
    for entry in payload.get("financial_rules", []):
        target_tid = scope_tid or ref_to_tenant_id.get(entry.get("tenant_ref"))
        if target_tid is None:
            raise ValueError("财务规则所属账套不存在")
        lines = entry.get("lines")
        if (entry.get("status") not in {"draft", "approved", "retired"}
                or entry.get("signal") not in financial_rules.SIGNALS
                or entry.get("role") not in financial_rules.ROLES
                or entry.get("event") not in financial_rules.EVENTS
                or not isinstance(lines, list) or not 2 <= len(lines) <= 8
                or {line.get("side") for line in lines if isinstance(line, dict)} != {"debit", "credit"}
                or any(not isinstance(line, dict)
                       or line.get("account_code") not in code_to_account
                       or line.get("amount_basis") not in {"net", "tax", "gross", "manual"}
                       for line in lines)):
            raise ValueError("财务规则无效或引用了不存在的科目")
        db.add(financial_rules.FinancialRule(
            tenant_id=target_tid, name=entry["name"], version=entry["version"],
            status=entry["status"], signal=entry["signal"], role=entry["role"],
            event=entry["event"], lines=lines, rationale=entry["rationale"],
            company_tax_id=entry.get("company_tax_id", ""),
            approval_note=entry.get("approval_note", ""),
            created_at=_dt(entry.get("created_at")),
            approved_at=_dt(entry.get("approved_at"))))

    for entry in payload.get("financial_rule_preset_overrides", []):
        target_tid = scope_tid or ref_to_tenant_id.get(entry.get("tenant_ref"))
        code = entry.get("preset_code")
        if (target_tid is None or not isinstance(code, str) or not 1 <= len(code) <= 60
                or not isinstance(entry.get("disabled"), bool)):
            raise ValueError("系统规则停用配置无效")
        db.add(financial_rules.FinancialRulePresetOverride(
            tenant_id=target_tid, preset_code=code,
            disabled=entry["disabled"]))

    seen_facts = set()
    for entry in payload.get('report_facts', []):
        target_tid = scope_tid or ref_to_tenant_id.get(entry.get('tenant_ref'))
        year = entry.get('year')
        if target_tid is None or type(year) is not int or not 2019 <= year <= 2100:
            raise ValueError('披露事实所属账套或年度无效')
        fact = validate_fact({k: entry.get(k) for k in ('key','value','status','basis')})
        if (target_tid, year, fact.key) in seen_facts:
            raise ValueError('披露事实重复')
        seen_facts.add((target_tid,year,fact.key))
        db.add(ReportFact(tenant_id=target_tid,year=year,**fact.model_dump(),
            updated_at=_dt(entry.get('updated_at')) or datetime.now()))

    workspace_references={};restored_workspaces=[]
    for entry,data in workspace_rows:
        target_tid=scope_tid or ref_to_tenant_id.get(entry.get('tenant_ref'))
        if target_tid is None:raise ValueError('工作底稿所属账套无效')
        row=ReportingWorkspace(tenant_id=target_tid,**data);db.add(row)
        restored_workspaces.append((entry,row))
        if entry.get('ref') is not None:workspace_references[(entry.get('tenant_ref'),entry['ref'])]=row
    db.flush()
    for entry,row in restored_workspaces:
        source=row.payload.get('insurance_source') if row.kind=='regulatory_details' else None
        if source is None:continue
        referenced=workspace_references.get((entry.get('tenant_ref'),source['workspace_id']))
        if referenced is None or referenced.tenant_id!=row.tenant_id or referenced.kind!='insurance_regulatory' or referenced.year!=row.year:
            raise ValueError('恢复后的监管明细引用未与同账套同年度保险主表衔接')
        # 只重映射当前引用；归档、历史决定与旧快照仍指向原修订，恢复后须重算重绑。
        row.payload={**row.payload,'insurance_source':{**source,'workspace_id':referenced.id}}

    # 3b. 客户(记录旧 ref → 新对象映射)
    ref_to_customer: dict[int, models.Customer] = {}
    for c in payload.get("customers", []):
        fields = {k: v for k, v in c.items() if k != "ref"}
        customer = models.Customer(**fields)
        db.add(customer)
        if c.get("ref") is not None:
            ref_to_customer[c["ref"]] = customer
    db.flush()  # 取得科目/客户 id

    # 3c. 二级科目(按一级编码归属;记录 (账户id,名称)→二级 用于分录回链)
    sub_lookup: dict[tuple[int, str], models.SubAccount] = {}
    for s in payload.get("sub_accounts", []):
        acc = code_to_account.get(s.get("account_code"))
        if acc is None:
            continue
        sub = models.SubAccount(
            account_id=acc.id, code=s["code"], name=s["name"],
            note=s.get("note", ""), is_active=s.get("is_active", True),
            sort_no=s.get("sort_no", 0),
        )
        db.add(sub)
        sub_lookup[(acc.id, s["name"])] = sub
    db.flush()

    # 3d. 组织架构(两遍:先建单元,再回填 parent)+ 员工
    ref_to_unit: dict[int, models.OrgUnit] = {}
    for u in payload.get("org_units", []):
        unit = models.OrgUnit(name=u["name"], sort_no=u.get("sort_no", 0),
                              note=u.get("note", ""))
        db.add(unit)
        if u.get("ref") is not None:
            ref_to_unit[u["ref"]] = unit
    db.flush()
    for u in payload.get("org_units", []):
        unit = ref_to_unit.get(u.get("ref"))
        parent = ref_to_unit.get(u.get("parent_ref"))
        if unit is not None and parent is not None:
            unit.parent_id = parent.id
    from ..company_staff import STAFF
    for role in (*STAFF,'intake_claimant'):setattr(company,role+'_employee_id',None)
    advance_policy=(payload.get('company') or {}).get('intake_employee_advance',False)
    if type(advance_policy) is not bool:raise ValueError('员工垫付默认政策须为布尔值')
    company.intake_employee_advance=advance_policy
    ref_to_emp: dict[int, models.Employee] = {}
    for e in payload.get("employees", []):
        positions = e.get("positions")
        # 兼容旧格式(v4 早期无 positions,单部门字段)
        legacy_unit = ref_to_unit.get(e.get("org_unit_ref"))
        data = {k: v for k, v in e.items()
                if k not in ("ref", "positions", "org_unit_ref", "role_type", "position")}
        data["equity_ratio"] = Decimal(str(data.get("equity_ratio", "0")))
        emp = models.Employee(**data)
        if positions:
            for i, p in enumerate(positions, start=1):
                u = ref_to_unit.get(p.get("org_unit_ref"))
                emp.positions.append(models.EmployeePosition(
                    org_unit_id=u.id if u else None,
                    role_type=p.get("role_type", "staff"),
                    position=p.get("position", ""), sort_no=i))
        elif legacy_unit or e.get("role_type") or e.get("position"):
            emp.positions.append(models.EmployeePosition(
                org_unit_id=legacy_unit.id if legacy_unit else None,
                role_type=e.get("role_type", "staff"),
                position=e.get("position", ""), sort_no=1))
        db.add(emp)
        if e.get("ref") is not None:
            ref_to_emp[e["ref"]] = emp
    db.flush()
    for role in (*STAFF, 'intake_claimant'):
        old_ref=(payload.get('company') or {}).get(role+'_employee_id')
        if old_ref is not None:
            if type(old_ref) is not int or old_ref not in ref_to_emp:raise ValueError('企业财务责任人员工引用无效')
            setattr(company,role+'_employee_id',ref_to_emp[old_ref].id)
    db.flush()

    # 3f. 审批流程(定义 + 步骤 + 实例 + 任务;员工按 ref 映射)
    ref_to_def: dict[int, models.WorkflowDefinition] = {}
    for wd in payload.get("workflow_definitions", []):
        d = models.WorkflowDefinition(
            name=wd["name"], biz_type=wd.get("biz_type", "general"),
            note=wd.get("note", ""), is_active=wd.get("is_active", True))
        for s in wd.get("steps", []):
            ap = ref_to_emp.get(s.get("approver_employee_ref"))
            d.steps.append(models.WorkflowStep(
                step_no=s.get("step_no", 1), name=s.get("name", ""),
                approver_type=s.get("approver_type", "employee"),
                approver_employee_id=ap.id if ap else None,
                approver_role=s.get("approver_role", "")))
        db.add(d)
        if wd.get("ref") is not None:
            ref_to_def[wd["ref"]] = d
    db.flush()
    ref_to_instance: dict[int, models.WorkflowInstance] = {}
    for wi in payload.get("workflow_instances", []):
        d = ref_to_def.get(wi.get("definition_ref"))
        if d is None:
            continue
        app_emp = ref_to_emp.get(wi.get("applicant_ref"))
        ts = wi.get("created_at")
        inst = models.WorkflowInstance(
            definition_id=d.id, biz_type=wi.get("biz_type", "general"),
            biz_id=wi.get("biz_id"), title=wi.get("title", ""),
            applicant_employee_id=app_emp.id if app_emp else None,
            status=wi.get("status", "pending"),
            counterparty_change=wi.get("counterparty_change"),
            current_step_no=wi.get("current_step_no", 1),
            created_at=datetime.fromisoformat(ts) if ts else None)
        for t in wi.get("tasks", []):
            ap = ref_to_emp.get(t.get("approver_ref"))
            at = t.get("acted_at")
            inst.tasks.append(models.WorkflowTask(
                step_no=t.get("step_no", 1), step_name=t.get("step_name", ""),
                approver_employee_id=ap.id if ap else None,
                result=t.get("result", "pending"), comment=t.get("comment", ""),
                acted_at=datetime.fromisoformat(at) if at else None))
        db.add(inst)
        if wi.get("ref") is not None:
            ref_to_instance[wi["ref"]] = inst
    db.flush()

    # 3e. 角色 + 用户(用户按 role_name/employee_ref 映射)
    name_to_role: dict[str, models.Role] = {}
    for r in payload.get("roles", []):
        role = models.Role(name=r["name"], note=r.get("note", ""),
                           is_system=r.get("is_system", False))
        for p in r.get("perms", []):
            role.permissions.append(models.RolePermission(perm=p))
        db.add(role)
        name_to_role[r["name"]] = role
    db.flush()
    username_to_user: dict[str, models.User] = {}
    for u in payload.get("users", []):
        emp = ref_to_emp.get(u.get("employee_ref"))
        user = None
        if scope_tid is not None:
            # 租户级恢复:同名账号已存在则沿用,不改其密码、启用状态与超管身份;
            # 仅当它原先未关联员工或关联的是本租户(已被清空的)员工时,重新绑定员工
            user = db.scalar(select(models.User).where(models.User.username == u["username"]))
            if user is not None and (user.is_super_admin or not db.scalar(select(models.TenantMembership.id).where(models.TenantMembership.user_id==user.id,models.TenantMembership.tenant_id==scope_tid))):
                user = None  # 不凭备份关联其他企业或平台账号，下面仅建不可登录的历史占位。
            if user is not None and (user.employee_id is None
                                     or user.employee_id in tenant_emp_ids):
                user.employee_id = emp.id if emp else None
        if user is None:
            user = models.User(
                username=u["username"] if scope_tid is None or not db.scalar(select(models.User.id).where(models.User.username==u["username"])) else "restored_"+uuid.uuid4().hex, password_hash=u.get("password_hash", "") if scope_tid is None else "",
                lifecycle_ref=u.get("lifecycle_ref") if scope_tid is None else None,
                display_name=u.get("display_name", ""),
                employee_id=emp.id if emp else None,
                # 租户级恢复绝不创建超管,防止伪造备份提权
                is_super_admin=u.get("is_super_admin", False) if scope_tid is None else False,
                is_active=u.get("is_active", True) if scope_tid is None else False,
                email=u.get('email') if scope_tid is None else None,
                email_verified_at=datetime.fromisoformat(u['email_verified_at']) if scope_tid is None and u.get('email_verified_at') else None,
                auth_version=__import__('secrets').randbelow(2**31-1)+1)
            db.add(user)
        db.flush()
        username_to_user[u["username"]] = user
        for rn in dict.fromkeys(u.get("role_names", [])):
            role = name_to_role.get(rn)
            if role:
                db.add(models.UserRole(user_id=user.id, role_id=role.id))

    # 租户级恢复:成员关系只增不删(保留导入者等现有成员),已有成员的管理员标记不变
    existing_members: set[int] = set()
    existing_member_rows:dict[int,models.TenantMembership]={}
    if scope_tid is not None:
        existing_member_rows={m.user_id:m for m in db.scalars(select(models.TenantMembership).where(models.TenantMembership.tenant_id==scope_tid))}
        existing_members=set(existing_member_rows)

    def _add_member(user_id: int, tenant_id: int, is_admin: bool, source:dict|None=None) -> None:
        if tenant_id == scope_tid:
            if user_id in existing_members:
                if source:
                    employee=ref_to_emp.get(source.get('employee_ref'))
                    if source.get('employee_ref') is not None and not employee:raise ValueError('成员员工引用在当前企业恢复后无效')
                    existing_member_rows[user_id].employee_id=employee.id if employee else None
                return
            existing_members.add(user_id)
        source=source or {}
        employee=ref_to_emp.get(source.get('employee_ref'))
        if source.get('employee_ref') is not None and not employee:raise ValueError('成员员工引用在当前企业恢复后无效')
        db.add(models.TenantMembership(
            user_id=user_id, tenant_id=tenant_id, is_tenant_admin=is_admin if scope_tid is None else False,
            is_active=source.get('is_active',True) if scope_tid is None else False,
            display_name=source.get('display_name'),employee_id=employee.id if employee else None))

    # 3e-2. 租户成员关系(用户名 → 用户,tenant_ref → 已重建租户 id)
    if payload.get("tenant_memberships"):
        for m in payload["tenant_memberships"]:
            user = username_to_user.get(m.get("username"))
            tid_new = ref_to_tenant_id.get(m.get("tenant_ref"))
            if user is None or tid_new is None:
                continue
            _add_member(user.id, tid_new, m.get("is_tenant_admin", False),m)
    else:
        # 旧备份(<21)无成员数据:所有用户并入(2b 兜底建的)默认租户,超管为管理员
        default_tid = next(iter(ref_to_tenant_id.values()), None)
        if default_tid is not None:
            for usr in username_to_user.values():
                _add_member(usr.id, default_tid, bool(usr.is_super_admin))
    db.flush()
    if scope_tid is None:
        for source in payload.get('tenants',[]):
            tenant=db.get(models.Tenant,source.get('ref'))
            username=source.get('notification_confirmed_by_username')
            if tenant and username:
                confirmer=username_to_user.get(username)
                tenant.notification_confirmed_by_user_id=confirmer.id if confirmer else None

    for pr in payload.get("auth_presets", []):
        role = name_to_role.get(pr.get("role_name"))
        if role is None:
            continue
        unit = ref_to_unit.get(pr.get("org_unit_ref"))
        if pr.get("org_unit_ref") is not None and unit is None:
            raise HTTPException(400, "授权预设引用不存在的部门，已取消恢复")
        if payload.get("version", 0) >= 30 and not isinstance(pr.get("position"), str):
            raise HTTPException(400, "授权预设缺少职位条件，已取消恢复")
        db.add(models.AuthPreset(
            position=pr.get("position", ""), starter_key=pr.get("starter_key", ""),
            org_unit_id=unit.id if unit else None,
            emp_role_type=pr.get("emp_role_type", ""), role_id=role.id,
            note=pr.get("note", "")))
    db.flush()

    # 3f. 操作日志(审计流水)
    for lg in payload.get("operation_logs", []):
        ts = lg.get("created_at")
        db.add(models.OperationLog(
            created_at=datetime.fromisoformat(ts) if ts else None,
            action_type=lg.get("action_type", "other"), action=lg.get("action", ""),
            method=lg.get("method", ""), path=lg.get("path", ""),
            entity_id=lg.get("entity_id", ""), summary=lg.get("summary", ""),
            operator=lg.get("operator", ""),
            detail=lg.get("detail", ""), status_code=lg.get("status_code", 0),
            duration_ms=lg.get("duration_ms", 0), ip=lg.get("ip", "")))
    db.flush()

    # 4. 凭证 + 分录 + 附件
    upload_root = Path(settings.upload_dir)
    voucher_count = attachment_count = 0
    ref_to_voucher: dict[int, models.Voucher] = {}
    for v in payload.get("vouchers", []):
        cust = ref_to_customer.get(v.get("customer_ref"))
        voucher = models.Voucher(
            voucher_no=v["voucher_no"],
            voucher_date=date.fromisoformat(v["voucher_date"]),
            note=v.get("note", ""), status=v.get("status", "posted"),
            required_attachment_kinds=v.get("required_attachment_kinds", ""),
            customer_id=cust.id if cust else None,
            total_debit=Decimal("0"), total_credit=Decimal("0"),
        )
        total_debit = total_credit = Decimal("0")
        for e in v.get("entries", []):
            acc = code_to_account.get(e["account_code"])
            if acc is None:
                continue
            debit = Decimal(str(e.get("debit", "0")))
            credit = Decimal(str(e.get("credit", "0")))
            total_debit += debit
            total_credit += credit
            sub_name = e.get("sub_account", "")
            sub = sub_lookup.get((acc.id, sub_name)) if sub_name else None
            voucher.entries.append(models.VoucherEntry(
                line_no=e.get("line_no", 1), summary=e.get("summary", ""),
                account=acc, sub_account=sub_name,
                sub_account_id=sub.id if sub else None,
                debit=debit, credit=credit,
            ))
        voucher.total_debit = total_debit
        voucher.total_credit = total_credit
        db.add(voucher)
        db.flush()  # 取得 voucher.id 用于附件目录

        for att in v.get("attachments", []):
            arc = att.get("archive_name")
            if not arc:
                continue
            # 容忍外层多套一层目录:精确匹配不到时按文件名后缀定位
            member = arc if arc in zf.namelist() else _find_member(zf, arc)
            if member is None:
                continue
            sub_dir = upload_root / str(voucher.id)
            sub_dir.mkdir(parents=True, exist_ok=True)
            suffix = Path(att["original_name"]).suffix
            stored = sub_dir / f"{uuid.uuid4().hex}{suffix}"
            stored.write_bytes(zf.read(member))
            db.add(models.Attachment(
                voucher_id=voucher.id, kind=att.get("kind", "other"),
                original_name=att["original_name"], stored_path=str(stored),
                mime_type=att.get("mime_type", ""), size_bytes=att.get("size_bytes", 0),
            ))
            attachment_count += 1
        voucher_count += 1
        if v.get("ref") is not None:
            ref_to_voucher[v["ref"]] = voucher

    for inst in ref_to_instance.values():
        if inst.biz_type in {'transaction_review','voucher','voucher_counterparty',VOUCHER_REVISION}:
            voucher=ref_to_voucher.get(inst.biz_id) if inst.biz_id is not None else None
            if inst.biz_type=='transaction_review' and inst.biz_id is not None and not voucher:raise HTTPException(400,'交易核对凭证引用无效')
            inst.biz_id=voucher.id if voucher else None
            if inst.biz_type == 'voucher_counterparty':
                change = dict(inst.counterparty_change)
                for key in ('old_id', 'new_id'):
                    party = ref_to_customer.get(change.get(key))
                    change[key] = party.id if party else None
                inst.counterparty_change = change
            if inst.biz_type == VOUCHER_REVISION:
                value = dict(inst.counterparty_change)
                book = ref_to_voucher.get(value['book_voucher_id'])
                prior = ref_to_instance.get(value.get('previous'))
                if (not voucher or not book or book.tenant_id != voucher.tenant_id or
                    (value.get('previous') is not None and not prior)):
                    raise HTTPException(400, '交易凭证更正版本引用无法重映射')
                value.update(book_voucher_id=book.id, previous=prior.id if prior else None)
                account_codes, account_labels = {}, {}
                for side in ('before', 'after'):
                    row = dict(value[side])
                    customer = ref_to_customer.get(row.get('customer_id'))
                    row['customer_id'] = customer.id if customer else None
                    entries = []
                    for entry in row['entries']:
                        old_key = str(entry['account_id'])
                        account = code_to_account.get(value['account_codes'][old_key])
                        if not account:
                            raise HTTPException(400, '交易凭证更正科目引用无法重映射')
                        account_codes[str(account.id)] = account.code
                        account_labels[str(account.id)] = value['account_labels'].get(old_key, account.name)
                        entries.append({**entry, 'account_id':account.id})
                    value[side] = {**row, 'entries':entries}
                value['account_codes'] = account_codes
                value['account_labels'] = account_labels
                inst.counterparty_change = value
            if inst.status=='pending':
                inst.status='cancelled'  # 恢复不追认此前的复核/入账同意。
                if voucher and voucher.status=='draft' and voucher.workflow_instance_id==inst.id:voucher.workflow_instance_id=None

    # 5. 凭证关联(按 ref 映射到新凭证)
    link_count = 0
    for link in payload.get("links", []):
        src = ref_to_voucher.get(link.get("source_ref"))
        tgt = ref_to_voucher.get(link.get("target_ref"))
        if src is None or tgt is None:
            continue
        db.add(models.VoucherLink(
            source_id=src.id, target_id=tgt.id,
            relation_type=link.get("relation_type", "other"),
            note=link.get("note", ""),
        ))
        link_count += 1

    # 5a. 费用申请(事前审批;引用员工/部门/科目/流程实例,均按 ref 映射)
    ref_to_application: dict[int, models.ExpenseApplication] = {}
    for a in payload.get("expense_applications", []):
        app_emp = ref_to_emp.get(a.get("applicant_ref"))
        unit = ref_to_unit.get(a.get("org_unit_ref"))
        inst = ref_to_instance.get(a.get("workflow_instance_ref"))
        ts = a.get("created_at")
        application = models.ExpenseApplication(
            apply_no=a.get("apply_no", ""),
            applicant_employee_id=app_emp.id if app_emp else None,
            org_unit_id=unit.id if unit else None,
            apply_type=a.get("apply_type", "general"), reason=a.get("reason", ""),
            estimated_amount=Decimal(str(a.get("estimated_amount", "0"))),
            status=a.get("status", "draft"),
            workflow_instance_id=inst.id if inst else None, note=a.get("note", ""),
            created_at=datetime.fromisoformat(ts) if ts else None)
        for it in a.get("items", []):
            acc = code_to_account.get(it.get("account_code"))
            application.items.append(models.ExpenseApplicationItem(
                category=it.get("category", ""),
                account_id=acc.id if acc else None,
                sub_account=it.get("sub_account", ""),
                amount=Decimal(str(it.get("amount", "0"))), note=it.get("note", "")))
        db.add(application)
        if a.get("ref") is not None:
            ref_to_application[a["ref"]] = application
    db.flush()

    # 5b. 费用报销单(引用员工/部门/科目/流程实例/凭证/费用申请,均按 ref 映射)
    ref_to_claim: dict[int, models.ExpenseClaim] = {}
    for c in payload.get("expense_claims", []):
        app_emp = ref_to_emp.get(c.get("applicant_ref"))
        unit = ref_to_unit.get(c.get("org_unit_ref"))
        inst = ref_to_instance.get(c.get("workflow_instance_ref"))
        vch = ref_to_voucher.get(c.get("voucher_ref"))
        application = ref_to_application.get(c.get("application_ref"))
        ts = c.get("created_at")
        claim = models.ExpenseClaim(
            claim_no=c.get("claim_no", ""),
            applicant_employee_id=app_emp.id if app_emp else None,
            org_unit_id=unit.id if unit else None,
            application_id=application.id if application else None,
            reason=c.get("reason", ""),
            total_amount=Decimal(str(c.get("total_amount", "0"))),
            status=c.get("status", "draft"),
            workflow_instance_id=inst.id if inst else None,
            voucher_id=vch.id if vch else None, note=c.get("note", ""),
            created_at=datetime.fromisoformat(ts) if ts else None)
        for it in c.get("items", []):
            acc = code_to_account.get(it.get("account_code"))
            claim.items.append(models.ExpenseItem(
                category=it.get("category", ""),
                account_id=acc.id if acc else None,
                sub_account=it.get("sub_account", ""),
                amount=Decimal(str(it.get("amount", "0"))), note=it.get("note", "")))
        db.add(claim)
        if c.get("ref") is not None:
            ref_to_claim[c["ref"]] = claim
    db.flush()

    # 5c. 合同 + 合同↔凭证关联
    ref_to_contract: dict[int, models.Contract] = {}
    for ct in payload.get("contracts", []):
        cust = ref_to_customer.get(ct.get("customer_ref"))
        ts = ct.get("created_at")
        contract = models.Contract(
            contract_no=ct.get("contract_no", ""), name=ct.get("name", ""),
            category=ct.get("category", "other"), direction=ct.get("direction", "income"),
            customer_id=cust.id if cust else None, party_name=ct.get("party_name", ""),
            amount=Decimal(str(ct.get("amount", "0"))),
            tax_rate=Decimal(str(ct.get("tax_rate", "0"))),
            tax_amount=Decimal(str(ct.get("tax_amount", "0"))),
            sign_date=date.fromisoformat(ct["sign_date"]) if ct.get("sign_date") else None,
            start_date=date.fromisoformat(ct["start_date"]) if ct.get("start_date") else None,
            end_date=date.fromisoformat(ct["end_date"]) if ct.get("end_date") else None,
            status=ct.get("status", "active"), our_signatory=ct.get("our_signatory", ""),
            counterparty_contact=ct.get("counterparty_contact", ""), note=ct.get("note", ""),
            created_at=datetime.fromisoformat(ts) if ts else None)
        db.add(contract)
        if ct.get("ref") is not None:
            ref_to_contract[ct["ref"]] = contract
    db.flush()
    for ct in payload.get("contracts", []):
        contract = ref_to_contract.get(ct.get("ref"))
        if contract is None:
            continue
        for lk in ct.get("voucher_links", []):
            v = ref_to_voucher.get(lk.get("voucher_ref"))
            if v is not None:
                db.add(models.ContractVoucherLink(
                    contract_id=contract.id, voucher_id=v.id, note=lk.get("note", "")))
    # 回填费用申请/报销的合同关联(合同在费用之后恢复,故此处补映射)
    for a in payload.get("expense_applications", []):
        obj = ref_to_application.get(a.get("ref"))
        ct = ref_to_contract.get(a.get("contract_ref"))
        if obj is not None and ct is not None:
            obj.contract_id = ct.id
    for c in payload.get("expense_claims", []):
        obj = ref_to_claim.get(c.get("ref"))
        ct = ref_to_contract.get(c.get("contract_ref"))
        if obj is not None and ct is not None:
            obj.contract_id = ct.id

    # 5d. 税务申报记录
    ref_to_tax: dict[int, models.TaxFiling] = {}
    for t in payload.get("tax_filings", []):
        ts = t.get("created_at")
        tf = models.TaxFiling(
            tax_type=t.get("tax_type", "other"), tax_item=t.get("tax_item") or "",
            taxpayer_type=t.get("taxpayer_type", "enterprise"), period=t.get("period", ""),
            period_start=date.fromisoformat(t["period_start"]) if t.get("period_start") else None,
            period_end=date.fromisoformat(t["period_end"]) if t.get("period_end") else None,
            tax_basis=Decimal(str(t.get("tax_basis", "0"))),
            tax_amount=Decimal(str(t.get("tax_amount", "0"))),
            paid_amount=Decimal(str(t.get("paid_amount", "0"))),
            filed_date=date.fromisoformat(t["filed_date"]) if t.get("filed_date") else None,
            status=t.get("status", "pending"), note=t.get("note", ""),
            created_at=datetime.fromisoformat(ts) if ts else None)
        db.add(tf)
        if t.get("ref") is not None:
            ref_to_tax[t["ref"]] = tf
    db.flush()

    # 5e. 纳税调整明细(A105000)
    for a in payload.get("tax_adjustments", []):
        db.add(models.TaxAdjustment(
            year=int(a["year"]), line_no=a.get("line_no", ""),
            book_amount=Decimal(str(a.get("book_amount", "0"))),
            tax_amount=Decimal(str(a.get("tax_amount", "0"))),
            add_amount=Decimal(str(a.get("add_amount", "0"))),
            reduce_amount=Decimal(str(a.get("reduce_amount", "0"))),
            note=a.get("note", ""), created_at=_dt(a.get("created_at"))))
    for lc in payload.get("tax_loss_carryovers", []):
        db.add(models.TaxLossCarryover(
            report_year=int(lc["report_year"]), line_no=lc.get("line_no", ""),
            loss_amount=Decimal(str(lc.get("loss_amount", "0"))),
            pending_amount=Decimal(str(lc.get("pending_amount", "0"))),
            offset_amount=Decimal(str(lc.get("offset_amount", "0"))),
            note=lc.get("note", ""), created_at=_dt(lc.get("created_at"))))
    for ad in payload.get("tax_asset_depreciations", []):
        db.add(models.TaxAssetDepreciation(
            report_year=int(ad["report_year"]), line_no=ad.get("line_no", ""),
            orig_value=Decimal(str(ad.get("orig_value", "0"))),
            book_dep=Decimal(str(ad.get("book_dep", "0"))),
            tax_basis=Decimal(str(ad.get("tax_basis", "0"))),
            tax_dep=Decimal(str(ad.get("tax_dep", "0"))),
            note=ad.get("note", ""), created_at=_dt(ad.get("created_at"))))
    for rd in payload.get("tax_rd_deductions", []):
        db.add(models.TaxRdDeduction(
            report_year=int(rd["report_year"]), line_no=rd.get("line_no", ""),
            amount=Decimal(str(rd.get("amount", "0"))), note=rd.get("note", ""), created_at=_dt(rd.get("created_at"))))
    for ac in payload.get("tax_accel_deprs", []):
        db.add(models.TaxAccelDepr(
            year=int(ac["year"]), line_no=ac.get("line_no", ""),
            orig_value=Decimal(str(ac.get("orig_value", "0"))),
            book_dep=Decimal(str(ac.get("book_dep", "0"))),
            tax_normal=Decimal(str(ac.get("tax_normal", "0"))),
            accel_dep=Decimal(str(ac.get("accel_dep", "0"))),
            reduce_amount=Decimal(str(ac.get("reduce_amount", "0"))),
            note=ac.get("note", ""), created_at=_dt(ac.get("created_at"))))
    for pf in payload.get("tax_preferences", []):
        db.add(models.TaxPreference(
            report_year=int(pf["report_year"]), code=pf.get("code", ""),
            amount=Decimal(str(pf.get("amount", "0"))), note=pf.get("note", ""), created_at=_dt(pf.get("created_at"))))
    for s2 in payload.get("tax_salary_adjusts", []):
        db.add(models.TaxSalaryAdjust(
            report_year=int(s2["report_year"]), line_no=s2.get("line_no", ""),
            book_amount=Decimal(str(s2.get("book_amount", "0"))),
            actual_amount=Decimal(str(s2.get("actual_amount", "0"))),
            prev_carry=Decimal(str(s2.get("prev_carry", "0"))),
            tax_amount=Decimal(str(s2.get("tax_amount", "0"))), note=s2.get("note", ""), created_at=_dt(s2.get("created_at"))))
    for m in payload.get("tax_ad_medias", []):
        db.add(models.TaxAdMedia(
            report_year=int(m["report_year"]), line_no=m.get("line_no", ""),
            amount=Decimal(str(m.get("amount", "0"))), note=m.get("note", ""), created_at=_dt(m.get("created_at"))))
    db.flush()

    # 5e. 扁平附件表:按 ref 映射到凭证/费用申请/费用报销/合同/税务并落盘
    ref_to_attachment = {}
    for att in payload.get("attachments", []):
        arc = att.get("archive_name")
        if not arc:
            continue
        member = arc if arc in zf.namelist() else _find_member(zf, arc)
        if member is None:
            continue
        vch = ref_to_voucher.get(att.get("voucher_ref"))
        application = ref_to_application.get(att.get("application_ref"))
        claim = ref_to_claim.get(att.get("claim_ref"))
        contract = ref_to_contract.get(att.get("contract_ref"))
        tax = ref_to_tax.get(att.get("tax_filing_ref"))
        owner_dir = (f"{vch.id}" if vch else
                     f"apply_{application.id}" if application else
                     f"claim_{claim.id}" if claim else
                     f"contract_{contract.id}" if contract else
                     f"tax_{tax.id}" if tax else "misc")
        sub_dir = upload_root / owner_dir
        sub_dir.mkdir(parents=True, exist_ok=True)
        suffix = Path(att.get("original_name", "")).suffix
        stored = sub_dir / f"{uuid.uuid4().hex}{suffix}"
        stored.write_bytes(zf.read(member))
        restored_file = models.Attachment(
            voucher_id=vch.id if vch else None,
            expense_application_id=application.id if application else None,
            expense_claim_id=claim.id if claim else None,
            contract_id=contract.id if contract else None,
            tax_filing_id=tax.id if tax else None,
            kind=att.get("kind", "other"), original_name=att.get("original_name", ""),
            stored_path=str(stored), mime_type=att.get("mime_type", ""),
            size_bytes=att.get("size_bytes", 0))
        db.add(restored_file)
        if att.get("ref") is not None:
            ref_to_attachment[att["ref"]] = restored_file
        attachment_count += 1

    db.flush()
    for inst in ref_to_instance.values():
        if inst.biz_type != VOUCHER_REVISION:
            continue
        value = dict(inst.counterparty_change)
        labels = {}
        for key in ('previous_attachment_ids', 'visible_attachment_ids'):
            remapped = []
            for old_id in value.get(key, []):
                item = ref_to_attachment.get(old_id)
                if not item or item.voucher_id != inst.biz_id:
                    raise HTTPException(400, '交易凭证更正附件引用无法重映射')
                remapped.append(item.id)
                labels[str(item.id)] = item.original_name
            value[key] = remapped
        value['attachment_labels'] = labels
        inst.counterparty_change = value

    ref_to_intake_batch: dict[int, IntakeBatch] = {}
    for entry in payload.get("intake_batches", []):
        target_tid = scope_tid or ref_to_tenant_id.get(entry.get("tenant_ref"))
        if target_tid is None:
            raise ValueError("收集批次所属账套不存在")
        batch = IntakeBatch(
            tenant_id=target_tid, idempotency_key=entry["idempotency_key"],
            status=entry.get("status", "open"),
            grouping_status=entry.get("grouping_status", "queued"),
            grouping_attempts=entry.get("grouping_attempts", 0),
            grouping_started_at=_dt(entry.get("grouping_started_at")),
            grouping_completed_at=_dt(entry.get("grouping_completed_at")),
            grouping_error=entry.get("grouping_error", ""),
            created_at=_dt(entry.get("created_at")),
            finished_at=_dt(entry.get("finished_at")) if entry.get("finished_at") else None)
        db.add(batch)
        db.flush()
        ref_to_intake_batch[entry["id"]] = batch

    ref_to_intake_document: dict[int, IntakeDocument] = {}
    for entry, content in intake_files:
        target_tid = scope_tid or ref_to_tenant_id.get(entry.get("tenant_ref"))
        if target_tid is None:
            raise ValueError("收集原件所属账套不存在")
        voucher_ref = entry.get("voucher_ref")
        voucher = ref_to_voucher.get(voucher_ref) if voucher_ref is not None else None
        if voucher_ref is not None and voucher is None:
            raise ValueError("收集原件关联凭证不存在")
        claim_ref = entry.get("claim_ref")
        claim = ref_to_claim.get(claim_ref) if claim_ref is not None else None
        if claim_ref is not None and claim is None:
            raise ValueError("收集原件关联报销单不存在")
        if voucher is not None and claim is not None and claim.voucher_id != voucher.id:
            raise ValueError("收集原件凭证与报销单归属不一致")
        batch_ref = entry.get("batch_ref")
        batch = ref_to_intake_batch.get(batch_ref) if batch_ref is not None else None
        if batch_ref is not None and batch is None:
            raise ValueError("收集原件关联批次不存在")
        target_dir = upload_root / "intake" / str(target_tid)
        target_dir.mkdir(parents=True, exist_ok=True)
        suffix = Path(entry.get("original_name", "")).suffix
        stored = target_dir / f"{uuid.uuid4().hex}{suffix}"
        stored.write_bytes(content)
        document = IntakeDocument(
            tenant_id=target_tid, sha256=entry["sha256"],
            original_name=entry["original_name"], stored_path=str(stored),
            mime_type=entry["mime_type"], size_bytes=len(content),
            status=entry.get("status", "needs_review"),
            document_type=entry.get("document_type", "unknown"),
            # 备份可恢复识别结果，委托代领和费用分割须在当前账套重新核验。
            extracted_fields={k: v for k, v in (entry.get("extracted_fields") or {}).items()
                              if k not in {"_authorization_review", "_split_review"}},
            warnings=entry.get("warnings") or [],
            voucher_id=voucher.id if voucher else None,
            expense_claim_id=claim.id if claim else None,
            batch_id=batch.id if batch else None,
            created_at=_dt(entry.get("created_at")))
        db.add(document)
        db.flush()
        if entry.get("id") is not None:
            ref_to_intake_document[entry["id"]] = document

    for entry in payload.get("intake_batch_groups", []):
        target_tid = scope_tid or ref_to_tenant_id.get(entry.get("tenant_ref"))
        batch = ref_to_intake_batch.get(entry.get("batch_ref"))
        refs = entry.get("document_refs")
        if (target_tid is None or batch is None or batch.tenant_id != target_tid
                or not isinstance(refs, list) or not refs or len(refs) != len(set(refs))):
            raise ValueError("收集归组快照关联无效")
        documents = [ref_to_intake_document.get(ref) for ref in refs]
        if any(document is None or document.tenant_id != target_tid
               or document.batch_id != batch.id for document in documents):
            raise ValueError("收集归组快照关联资料不存在或跨账套")
        new_ids = sorted(document.id for document in documents)
        db.add(IntakeBatchGroup(
            tenant_id=target_tid, batch_id=batch.id,
            member_key=hashlib.sha256(",".join(map(str, new_ids)).encode()).hexdigest(),
            document_ids=new_ids, reasons=entry.get("reasons") or [],
            warnings=entry.get("warnings") or [],
            status=entry.get("status", "needs_review"),
            version=entry.get("version", 1),
            created_at=_dt(entry.get("created_at"))))

    # 智能制证的来源标记必须保留，否则恢复后的凭证会绕过人工复核。
    # 原件和凭证 ID 已重映射，旧 fingerprint/reviewer/timestamp 一律作废。
    for entry in payload.get("intake_posting_reviews", []):
        target_tid = scope_tid or ref_to_tenant_id.get(entry.get("tenant_ref"))
        voucher = ref_to_voucher.get(entry.get("voucher_ref"))
        if target_tid is None or voucher is None or voucher.tenant_id != target_tid:
            raise ValueError("智能制证复核记录关联账套或凭证不存在")
        db.add(IntakePostingReview(
            tenant_id=target_tid, voucher_id=voucher.id,
            fingerprint="", reviewer_id=None, reviewed_at=None))

    for entry in payload.get("account_suggestion_feedback", []):
        target_tid = scope_tid or ref_to_tenant_id.get(entry.get("tenant_ref"))
        document = ref_to_intake_document.get(entry.get("document_ref"))
        if (target_tid is None or document is None or document.tenant_id != target_tid
                or entry.get("status") not in {"pending", "accepted", "corrected", "rejected"}
                or not isinstance(entry.get("signals"), list)
                or not set(entry["signals"]) <= financial_rules.SIGNALS
                or entry.get("role") not in financial_rules.ROLES
                or entry.get("event") not in financial_rules.EVENTS
                or entry.get("suggested_account_code") not in code_to_account
                or (entry.get("final_account_code") and entry["final_account_code"] not in code_to_account)):
            raise ValueError("模型反馈关联或内容无效")
        db.add(AccountSuggestionFeedback(
            tenant_id=target_tid, document_id=document.id,
            model_name=entry.get("model_name", ""), signals=entry["signals"],
            role=entry["role"], event=entry["event"],
            suggested_account_code=entry["suggested_account_code"],
            final_account_code=entry.get("final_account_code", ""),
            status=entry["status"], reviewer_id=None,
            review_note=entry.get("review_note", ""),
            created_at=_dt(entry.get("created_at")),
            reviewed_at=_dt(entry.get("reviewed_at"))))

    # 归档包与编号须一并恢复，确保档案编号可反查原始导出内容。
    import hashlib
    for entry in payload.get("archive_exports", []):
        member = _find_member(zf, entry["archive_name"])
        if member is None:
            raise ValueError(f"归档包备份缺失：{entry['archive_no']}")
        content = zf.read(member)
        if hashlib.sha256(content).hexdigest() != entry["sha256"]:
            raise ValueError(f"归档包备份校验失败：{entry['archive_no']}")
        tenant_id = scope_tid or entry.get("tenant_id", 1)
        archive_dir = upload_root / "archives" / str(tenant_id)
        archive_dir.mkdir(parents=True, exist_ok=True)
        stored = archive_dir / f"{entry['archive_no']}.zip"
        stored.write_bytes(content)
        db.add(models.ArchiveExportRecord(
            tenant_id=tenant_id, archive_no=entry["archive_no"],
            fonds_no=entry["fonds_no"], catalog_no=entry["catalog_no"],
            case_no=entry["case_no"], period=entry["period"], mode=entry["mode"],
            ledger_type=entry["ledger_type"], voucher_count=entry["voucher_count"],
            attachment_count=entry["attachment_count"],
            manifest_json=entry["manifest_json"], stored_path=str(stored),
            sha256=entry["sha256"], size_bytes=len(content)))

    from .. import identity_backup
    identity_backup.restore(db,payload.get("platform_identity"),scope_tid)
    payment_backup.restore(db,payment_rows)
    transaction_backup.restore(db,transaction_rows,scope_tid,ref_to_tenant_id,code_to_account,ref_to_voucher)
    # 显式 id 插入 Tenant 后同步 Postgres 自增序列,避免后续新建租户主键冲突
    if scope_tid is None and db.get_bind().dialect.name == "postgresql":
        db.execute(text(
            "SELECT setval(pg_get_serial_sequence('tenants','id'), "
            "(SELECT COALESCE(MAX(id), 1) FROM tenants))"))

    db.commit()
    if scope_tid is None:
        # 恢复后确保仍有可登录的超级管理员(旧版本备份不含用户/角色,否则会被锁死)
        _ensure_super_admin(db)
    else:
        # 租户级恢复未动平台账号,只为本租户补齐系统角色(旧备份可能无角色)
        from ..init_db import _seed_roles
        _seed_roles(db)
    return {
        "accounts": len(code_to_account),
        "customers": len(ref_to_customer),
        "vouchers": voucher_count,
        "attachments": attachment_count,
        "links": link_count,
        "reporting_workspaces":len(payload.get('reporting_workspaces',[])),
    }


def _ensure_super_admin(db: Session) -> None:
    """备份恢复后,若无可用超级管理员则重置默认 admin,并补齐默认角色。幂等。"""
    from .. import auth_svc
    from ..config import settings
    from ..init_db import _seed_roles

    has_super = db.scalar(select(models.User.id).where(
        models.User.is_super_admin.is_(True), models.User.is_active.is_(True)).limit(1))
    if has_super is None:
        admin = db.scalar(select(models.User).where(models.User.username == "admin"))
        if admin is None:
            db.add(models.User(
                username="admin", display_name="超级管理员",
                password_hash=auth_svc.hash_password(settings.admin_password),
                is_super_admin=True, is_active=True))
        else:
            admin.is_super_admin = True
            admin.is_active = True
            admin.password_hash = auth_svc.hash_password(settings.admin_password)
        db.commit()
        print("[restore] 备份中无可用超级管理员,已重置默认 admin"
              "(密码来自 ADMIN_PASSWORD,默认 admin123),请登录后立即修改。", flush=True)
    # 旧备份可能无角色:补齐系统默认角色(幂等)
    _seed_roles(db)
    # 注:租户与成员关系的重建/兜底已在 _restore 内按备份版本正确处理,此处不再回填,
    # 避免恢复非默认租户备份时凭空生成"默认租户1"并错误绑定成员。
