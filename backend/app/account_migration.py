"""官方编号迁移，保持科目身份和报表语义不变。"""
import hashlib
import json
from fastapi import HTTPException
from sqlalchemy import select
from . import models, reports_cn
from .financial_references import account_catalog
from .financial_rules import FinancialRule, _standard
from .intake_feedback import AccountSuggestionFeedback


def preview(db, tenant):
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    standard = _standard(company)
    if not standard:
        raise HTTPException(409, '请先设置企业执行准则')
    accounts = db.scalars(select(models.Account).where(models.Account.tenant_id == tenant).order_by(models.Account.id)).all()
    catalog = account_catalog(standard)['accounts']
    rows = []
    for account in accounts:
        key = reports_cn.report_key(account.name, account.category)
        candidates = [r for r in catalog if key and reports_cn.report_key(r['name'], account.category) == key]
        if len(candidates) != 1:
            continue
        target = candidates[0]
        if (account.code, account.name) != (target['code'], target['name']):
            rows.append(dict(id=account.id, old_code=account.code, old_name=account.name,
                             code=target['code'], name=target['name']))
    proposed = {r['id'] for r in rows}
    blocked = set()
    while True:
        more = {r['id'] for r in rows if any(a.code == r['code'] and a.id != r['id']
                and (a.id not in proposed or a.id in blocked) for a in accounts)}
        if more <= blocked:
            break
        blocked |= more
    for r in rows:
        r['blocked'] = r['id'] in blocked
        r['reason'] = '目标编号被未明确对应的科目占用，请先核对该科目含义' if r['blocked'] else '报表归集含义一致，可保留身份调整'
    snapshot = [(a.id, a.code, a.name, a.category, a.direction) for a in accounts]
    token = hashlib.sha256(json.dumps([standard, snapshot, rows], ensure_ascii=False).encode()).hexdigest()
    return dict(standard=standard, token=token, rows=rows)


def apply(db, tenant, token, ids):
    # 与其他账套写入串行化；提交前再次读取、比对预览。
    db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant).with_for_update())
    plan = preview(db, tenant)
    if plan['token'] != token:
        raise HTTPException(409, '科目或企业设置已变化，请重新预览')
    wanted = set(ids)
    rows = [r for r in plan['rows'] if r['id'] in wanted]
    if not wanted or len(rows) != len(wanted) or any(r["blocked"] for r in rows):
        raise HTTPException(409, '请选择预览中的可迁移科目')
    accounts = db.scalars(select(models.Account).where(models.Account.tenant_id == tenant)).all()
    targets = {r['code'] for r in rows}
    if len(targets) != len(rows) or any(a.code in targets and a.id not in wanted for a in accounts):
        raise HTTPException(409, '目标编号已占用，请同时选择相关科目；含义未明确的冲突须先人工核对')
    mapping = {r['old_code']:r['code'] for r in rows}
    by_id = {a.id:a for a in accounts}
    # 临时编号允许同一事务内交换编号，不改变外键。
    for r in rows:
        by_id[r['id']].code = f"MIG-{r['id']}"
    db.flush()
    for r in rows:
        a = by_id[r['id']]
        a.code, a.name = r['code'], r['name']
    for rule in db.scalars(select(FinancialRule).where(FinancialRule.tenant_id == tenant)):
        rule.lines = [dict(line, account_code=mapping.get(line['account_code'], line['account_code'])) for line in rule.lines]
    for feedback in db.scalars(select(AccountSuggestionFeedback).where(AccountSuggestionFeedback.tenant_id == tenant)):
        for field in ('suggested_account_code','final_account_code'):
            setattr(feedback, field, mapping.get(getattr(feedback,field), getattr(feedback,field)))
    db.add(models.OperationLog(tenant_id=tenant, action_type="account", action="按官方目录调整科目",
        method="POST", path="/api/financial-rules/account-migration", summary="保留科目身份的编码及名称调整",
        detail=json.dumps(rows, ensure_ascii=False), status_code=200))
    db.commit()
    return dict(changed=rows, message='已保留科目ID、凭证、明细及期初余额关联，账套规则和模型反馈编码已同步')
