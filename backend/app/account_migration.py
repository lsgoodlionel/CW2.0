"""显式补齐目录与保留科目身份的编号迁移，不覆盖未知旧账含义。"""
import hashlib
import json
import re
from collections import Counter
from uuid import uuid4
from fastapi import HTTPException
from sqlalchemy import select, func
from . import models
from .financial_references import account_catalog
from .financial_rules import FinancialRule, _standard
from .intake_feedback import AccountSuggestionFeedback
from .account_migration_policy import canonical, policy
from .seed_accounts import ACCOUNTS
from .database import Base


def _sub_plan(accounts, subs, rows):
    moves={r['id']:r for r in rows if r['action']=='update' and not r['blocked'] and r['old_code']!=r['code']}
    result=[]
    for sub in subs:
        row=moves.get(sub.account_id)
        if not row or not re.fullmatch(re.escape(row['old_code'])+r'\d{2,}',sub.code):continue
        code=row['code']+sub.code[len(row['old_code']):]
        result.append(dict(id=sub.id,account_id=sub.account_id,old_code=sub.code,code=code,name=sub.name,blocked=len(code)>20,depends_on=[]))
    by_id={r['id']:r for r in result};by_code={s.code:s for s in subs}
    for r in result:
        owner=by_code.get(r['code'])
        if owner and owner.id!=r['id']:
            if owner.id not in by_id:r['blocked']=True
            else:r['depends_on']=[owner.account_id]
    while True:
        added=[r for r in result if not r['blocked'] and (owner:=by_code.get(r['code'])) and owner.id!=r['id']
               and (owner.id not in by_id or by_id[owner.id]['blocked'])]
        if not added:break
        for r in added:r['blocked']=True
    return result


def preview(db, tenant):
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    standard=_standard(company)
    if not standard:raise HTTPException(409,'请先设置企业执行准则')
    accounts=db.scalars(select(models.Account).where(models.Account.tenant_id==tenant).order_by(models.Account.id)).all()
    subs=db.scalars(select(models.SubAccount).where(models.SubAccount.tenant_id==tenant).order_by(models.SubAccount.id)).all()
    usage=dict(db.execute(select(models.VoucherEntry.account_id,func.count(models.VoucherEntry.id))
        .where(models.VoucherEntry.tenant_id==tenant).group_by(models.VoucherEntry.account_id)).all())
    catalog=account_catalog(standard);sources=catalog['accounts'];policies={s['code']:policy(s) for s in sources}
    matches={};invalid={}
    for a in accounts:
        candidates=[s for s in sources if canonical(s['name'])==canonical(a.name)]
        if len(candidates)!=1:continue
        s=candidates[0];p=policies[s['code']]
        matches[a.id]=s
        if (a.category,a.direction)!=(p['category'],p['direction']):invalid[a.id]=True
    targets=Counter(s['code'] for s in matches.values())
    by_code={a.code:a for a in accounts};sub_counts=Counter(s.account_id for s in subs)
    rows=[];covered={s['code'] for s in matches.values()}
    for a in accounts:
        s=matches.get(a.id)
        if not s:continue
        duplicate=targets[s['code']]>1
        anchor=(a.code==s['code'] and a.name==s['name'] and a.id not in invalid)
        if anchor:continue
        bad=a.id in invalid or duplicate
        reason=('类别或余额方向与目录不符，不能自动改变历史核算口径' if a.id in invalid else
                '存在多个同义科目，不能自动合并已有身份；请先核对重复科目的引用及用途' if duplicate else
                '名称及核算类别/方向一致，保留科目ID调整，历史凭证无需重建')
        rows.append(dict(id=a.id,action='update',old_code=a.code,old_name=a.name,code=s['code'],name=s['name'],
            category=a.category,direction=a.direction,is_active=a.is_active,blocked=bad,reason=reason,
            usage_count=usage.get(a.id,0),subaccount_count=sub_counts[a.id],depends_on=[]))
    for s in sources:
        if s['code'] in covered:continue
        p=policies[s['code']]
        rows.append(dict(id=-int(s['code']),action='create',old_code='',old_name='',code=s['code'],name=s['name'],
            **{k:p[k] for k in ('category','direction','is_active')},blocked=p['category'] is None,reason=p['reason'],
            usage_count=0,subaccount_count=0,depends_on=[]))
    by_id={r['id']:r for r in rows}
    # 当前准则未采用、且完全没有业务引用的旧目录占号项可保留ID/名称腾号。
    # 不覆盖、更不把已有凭证改挂到另一含义的新科目；自设/未知或有引用项继续保护。
    known={canonical(n):(c,d) for _,n,c,d in ACCOUNTS}
    references=Counter(usage)
    references.update(sub_counts)
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if table.name in {'voucher_entries','sub_accounts'} or not any(f.target_fullname=='accounts.id' for f in column.foreign_keys):continue
            query=select(column,func.count()).where(column.is_not(None))
            if 'tenant_id' in table.c:query=query.where(table.c.tenant_id==tenant)
            references.update(dict(db.execute(query.group_by(column)).all()))
    code_refs=set()
    for rule in db.scalars(select(FinancialRule).where(FinancialRule.tenant_id==tenant)):
        code_refs.update(line.get('account_code') for line in rule.lines)
    for feedback in db.scalars(select(AccountSuggestionFeedback).where(AccountSuggestionFeedback.tenant_id==tenant)):
        code_refs.update((feedback.suggested_account_code,feedback.final_account_code))
    reserved=set(by_code)
    for r in list(rows):
        owner=by_code.get(r['code'])
        if (not owner or owner.id in matches or owner.id in by_id or references[owner.id]
                or owner.code in code_refs or known.get(canonical(owner.name))!=(owner.category,owner.direction)):
            continue
        new_code=f'LEGACY{owner.id}-{owner.code}'[:20]
        if new_code in reserved:continue
        reserved.add(new_code)
        moved=dict(id=owner.id,action='update',old_code=owner.code,old_name=owner.name,code=new_code,name=owner.name,
            category=owner.category,direction=owner.direction,is_active=owner.is_active,blocked=False,
            reason='未使用且无凭证、明细、报销申请、账套规则或模型反馈引用的旧目录占号科目；保留ID和名称，仅改自定义编码腾出官方编号',
            usage_count=0,subaccount_count=0,depends_on=[],preserved_legacy=True)
        rows.append(moved);by_id[owner.id]=moved
    for r in rows:
        source=next((s for s in sources if s['code']==r['code']),None)
        r['source_url']=(source or {}).get('amendment_source',catalog['source_url'])
        if source and source.get('original_name'):
            r['reason']+='；名称已按财会〔2016〕22号更新为税金及附加，原附录名称仅供历史对照'
        owner=by_code.get(r['code'])
        if owner and owner.id!=r['id']:
            other=by_id.get(owner.id)
            r.update(blocker_account_id=owner.id,blocker_code=owner.code)
            if other and other['code']!=owner.code:
                r['depends_on']=[owner.id]
            else:
                r['blocked']=True
                r['reason']=f'目标编号由 {owner.code} {owner.name} 占用（凭证分录{usage.get(owner.id,0)}笔）；含义未能唯一对应，先定位核对，不能覆盖旧账'
                if r['action']=='create':r['usage_count']=usage.get(owner.id,0)
    while True:
        added=[r for r in rows if not r['blocked'] and any(by_id[i]['blocked'] for i in r['depends_on'])]
        if not added:break
        for r in added:
            r['blocked']=True;r['reason']='占号科目自身仍待核对；须先解除该依赖，不能覆盖其历史关联'
    changes=_sub_plan(accounts,subs,rows)
    for r in rows:
        children=[s for s in changes if s['account_id']==r['id']]
        r['subaccount_updates']=children
        r['subaccount_depends_on']=sorted({i for s in children for i in s['depends_on'] if i!=r['id']})
        r['subaccount_blocked']=any(s['blocked'] for s in children)
        r['subaccount_reason']=('目标明细编号被保留的其他明细占用；可先关闭明细编号同步，保留原编码及关联' if r['subaccount_blocked'] else
            f'可同步{len(children)}条标准前缀明细编号；自设编号、名称、ID和父关联保留')
    snapshot=[(a.id,a.code,a.name,a.category,a.direction,a.is_active) for a in accounts]
    sub_snapshot=[(s.id,s.account_id,s.code,s.name,s.is_active) for s in subs]
    token=hashlib.sha256(json.dumps([standard,snapshot,sub_snapshot,sorted(usage.items()),rows],ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return dict(standard=standard,token=token,rows=rows,source_url=catalog['source_url'],
        summary=dict(create=sum(r['action']=='create' and not r['blocked'] for r in rows),
                     update=sum(r['action']=='update' and not r['blocked'] for r in rows),
                     blocked=sum(r['blocked'] for r in rows),subaccounts=sum(not s['blocked'] for s in changes)))


def apply(db, tenant, token, ids, sync_subaccounts=False):
    # 保持旧直接调用行为；新API/界面显式默认勾选同步标准明细编码。
    connection=db.connection()
    if connection.dialect.name=='sqlite' and not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql('BEGIN IMMEDIATE')
    db.scalar(select(models.CompanyInfo.id).where(models.CompanyInfo.tenant_id==tenant).with_for_update())
    accounts=db.scalars(select(models.Account).where(models.Account.tenant_id==tenant).with_for_update()).all()
    subs=db.scalars(select(models.SubAccount).where(models.SubAccount.tenant_id==tenant).with_for_update()).all()
    plan=preview(db,tenant)
    if plan['token']!=token:raise HTTPException(409,'科目、明细、凭证引用或企业设置已变化，请重新预览')
    wanted=set(ids);rows=[r for r in plan['rows'] if r['id'] in wanted]
    if not wanted or len(wanted)!=len(ids) or len(rows)!=len(wanted) or any(r['blocked'] for r in rows):
        raise HTTPException(409,'请选择预览中的安全补齐或调整项；待核对项不能强制覆盖')
    required={i for r in rows for i in r['depends_on']}
    if sync_subaccounts:
        required|={i for r in rows for i in r['subaccount_depends_on']}
        if any(r['subaccount_blocked'] for r in rows):raise HTTPException(409,'明细目标编号被占用，请关闭明细编号同步或先核对冲突')
    if not required<=wanted:raise HTTPException(409,'请同时选择占号及明细依赖科目；不能只改依赖链的一部分')
    by_id={a.id:a for a in accounts};sub_by_id={s.id:s for s in subs}
    updates=[r for r in rows if r['action']=='update']
    mapping={r['old_code']:r['code'] for r in updates if r['old_code']!=r['code']}
    sub_changes=[s for r in rows for s in r['subaccount_updates']] if sync_subaccounts else []
    from .account_migration_snapshots import prepare as prepare_snapshots, finish as finish_snapshots
    snapshot_state=prepare_snapshots(db,tenant,{r['id'] for r in updates})
    account_codes={a.code for a in accounts}|{r['code'] for r in rows}
    sub_codes={s.code for s in subs}|{r['code'] for r in sub_changes}
    def temporary(used,prefix):
        while True:
            code=prefix+uuid4().hex[:12]
            if code not in used:used.add(code);return code
    for r in updates:by_id[r['id']].code=temporary(account_codes,'MIG-')
    for r in sub_changes:sub_by_id[r['id']].code=temporary(sub_codes,'MIG-S-')
    db.flush()
    for r in updates:by_id[r['id']].code,by_id[r['id']].name=r['code'],r['name']
    created=[]
    for r in rows:
        if r['action']=='create':
            a=models.Account(tenant_id=tenant,**{k:r[k] for k in ('code','name','category','direction','is_active')})
            db.add(a);created.append(a)
    for r in sub_changes:sub_by_id[r['id']].code=r['code']
    for rule in db.scalars(select(FinancialRule).where(FinancialRule.tenant_id==tenant)):
        rule.lines=[dict(line,account_code=mapping.get(line['account_code'],line['account_code'])) for line in rule.lines]
    for feedback in db.scalars(select(AccountSuggestionFeedback).where(AccountSuggestionFeedback.tenant_id==tenant)):
        for field in ('suggested_account_code','final_account_code'):
            setattr(feedback,field,mapping.get(getattr(feedback,field),getattr(feedback,field)))
    db.flush()
    snapshots=finish_snapshots(db,snapshot_state)
    db.add(models.OperationLog(tenant_id=tenant,action_type='account',action='补齐目录并按官方科目调整',method='POST',
        path='/api/financial-rules/account-migration',summary=f'新增{len(created)}、调整{len(updates)}、同步明细{len(sub_changes)}；保留凭证身份与金额',
        detail=json.dumps(dict(rows=rows,subaccounts=sub_changes,snapshots=snapshots),ensure_ascii=False),status_code=200))
    db.commit()
    return dict(changed=updates,created=[dict(id=a.id,code=a.code,name=a.name,is_active=a.is_active) for a in created],
        subaccounts=sub_changes,snapshots=snapshots,message='已按预览补齐及调整；凭证/明细ID与金额保留，规则和模型反馈父科目编码同步。请复核报表、账簿及待审核智能草稿'+
        (f'；{len(snapshots["needs_review"])}项旧结算快照原本无效，已保留并需人工核对' if snapshots['needs_review'] else ''))
