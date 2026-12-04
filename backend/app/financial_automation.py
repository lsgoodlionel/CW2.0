"""企业资料驱动的默认财务方案；读取不写库，业务写入时仅补安全缺失明细。"""
import hashlib
import json
from sqlalchemy import select
from . import models, reports_cn

SOURCES = {
    'accounts': 'https://www.mof.gov.cn/bd/mhwzzxly/hjs/202311/t20231108_3915489.htm',
    'small': 'https://kjs.mof.gov.cn/zhengcefabu/201111/P020111118325852734144.pdf',
    'vat': 'https://www.mof.gov.cn/zcsjtsgb/gfxwj/201612/t20161203_3583467.htm',
}


def profile_missing(company):
    fields = []
    for key, label, section in (('name', '企业名称', 'registration'), ('tax_number', '企业税号', 'registration'),
                                ('accounting_standard', '执行准则', 'finance'), ('taxpayer_kind', '增值税身份', 'finance')):
        value = (getattr(company, key, '') or '').strip()
        valid = bool(value)
        if key == 'accounting_standard': valid = value in {'小企业会计准则', '企业会计准则'}
        if key == 'taxpayer_kind': valid = value in {'general', 'small'}
        if not valid:
            fields.append(dict(field=key, label=label, href='/settings/'+section,
                               reason='用于唯一匹配本企业身份及适用政策，不能从行业或票面猜测'))
    return fields


def matching_basis(company, industry_label):
    standard = getattr(company, 'accounting_standard', '') or '未设置准则'
    vat = {'general': '一般纳税人', 'small': '小规模纳税人'}.get(getattr(company, 'taxpayer_kind', ''), '待设置增值税身份')
    return [f'执行准则：{standard}', f'企业行业：{industry_label}，叠加通用业务',
            f'增值税身份：{vat}；抵扣仍按本次原件和用途核验',
            '按本企业购销/收付角色、业务事件及唯一业务标签触发；没有业务不生成分录',
            '默认规则遵守人工停用；已批准且身份有效的企业例外版本优先，不自动批准模型建议']


def matching_missing(company, role):
    # 银行中性业务的主体由回单户名/账号验证，不要求回单不存在的税号字段。
    return [r for r in profile_missing(company) if not (role == 'neutral' and r['field'] == 'tax_number')]


def review_policy_stamp(db, tenant):
    """复核使用当前有效政策；企业例外或默认停用变化后，旧审核不能直接沿用。"""
    from .financial_rules import FinancialRule, FinancialRulePresetOverride, PACK_VERSION
    rows = db.scalars(select(FinancialRule).where(FinancialRule.tenant_id == tenant,
        FinancialRule.status == 'approved').order_by(FinancialRule.id)).all()
    disabled = list(db.scalars(select(FinancialRulePresetOverride.preset_code).where(
        FinancialRulePresetOverride.tenant_id == tenant, FinancialRulePresetOverride.disabled.is_(True)).order_by(FinancialRulePresetOverride.preset_code)))
    values = [PACK_VERSION, disabled, [(r.id,r.version,r.company_tax_id,r.signal,r.role,r.event,r.lines) for r in rows]]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def account_policy(account, sub=None):
    """覆盖真实科目/明细的现有可执行核验，不用一条借贷模板冒充所有业务。"""
    checks = [dict(code='account_scope', label='本账套启用科目与明细归属', basis=SOURCES['accounts'],
                   implemented_by='intake_vouchers.create_draft / intake_guard.review_voucher'),
              dict(code='evidence', label='原件身份、金额及完整草稿证据', basis=SOURCES['small'],
                   implemented_by='intake_draft_proposal.draft_proposal / intake_guard.review_voucher')]
    key = reports_cn.report_key(account.name, account.category)
    guidance = '按本次业务证据选择对应业务分录；借贷方向不能仅凭科目正常余额推定。'
    if key in {'1001', '1002', '1012'}:
        guidance = '按本企业银行账号、收付款方向及流水匹配，回单不能单独证明费用或收入确认。'
    elif key in {'1122', '1123', '1221', '2202', '2203', '2241'}:
        guidance = '按实际客户、供应商或员工明细核算；冲往来须核对原凭证和剩余可核销额。'
    elif key == '2221':
        guidance = '按纳税人身份、税种、税期及原计提核验，不能仅凭一般纳税人身份认定可抵扣。'
    elif account.category in {'asset', 'cost', 'equity'}:
        guidance = '按合同、验收、用途及所属期核验；资本化、减值、结转及出资须满足专项证据条件。'
    if not key:
        guidance += ' 本科目尚无报表语义映射，涉及报表归集时须核定，系统不猜测归集口径。'
    return dict(label='通用核验自动覆盖' if account.is_active and (sub is None or sub.is_active) else '保留停用设置',
                checks=checks, guidance=guidance, auto_posting=False)


def prepare_defaults(db, tenant, trigger):
    """保存企业信息/用户发起制证时调用；调用者控制事务，不在启动、GET或恢复执行。"""
    from .financial_rules import _detail_plan, PresetChart, PACK_VERSION, _tenant
    if tenant != _tenant():
        from fastapi import HTTPException
        raise HTTPException(403, '不能为其他账套自动准备规则')
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant).with_for_update())
    if profile_missing(company): return dict(created=0, blocked=0)
    plan = _detail_plan(db, lock=True)
    chart = PresetChart(db)
    rows = list(plan['rows'])
    # 银行明细只采用企业明确配置且当前没有任何明细的账户；不猜户别、不重开停用项。
    parent, reason = chart.parent('1002')
    if (not reason and company.bank_name.strip() and company.bank_account.strip()
            and not any(key[0] == parent.id for key in chart.details)):
        rows.append(dict(parent_id=parent.id, name=company.bank_name.strip()[:100], status='可补齐'))
    existing = db.scalars(select(models.SubAccount).where(models.SubAccount.tenant_id == tenant)).all()
    codes = {s.code for s in existing}
    pairs = {(s.account_id, s.name) for s in existing}
    created = []
    for row in rows:
        if row['status'] != '可补齐' or (row['parent_id'], row['name']) in pairs: continue
        parent = db.scalar(select(models.Account).where(models.Account.id == row['parent_id'], models.Account.tenant_id == tenant))
        if not parent or not parent.is_active: continue
        suffixes = [int(c[len(parent.code):]) for c in codes if c.startswith(parent.code) and c[len(parent.code):].isdigit()]
        code = parent.code + f'{max(suffixes, default=0)+1:02d}'
        if len(code) > 20: continue
        db.add(models.SubAccount(tenant_id=tenant, account_id=parent.id, code=code, name=row['name'],
            note=f'系统默认自动补齐；规则包{PACK_VERSION}；已有及停用明细保持原样',
            sort_no=max((s.sort_no for s in existing if s.account_id == parent.id), default=0)+len(created)+1))
        codes.add(code);pairs.add((parent.id, row['name']));created.append(dict(account_id=parent.id, code=code, name=row['name']))
    if created:
        db.add(models.OperationLog(tenant_id=tenant, action_type='account', action='企业默认规则自动准备', method='POST',
            path=trigger, summary=f'规则包{PACK_VERSION}自动补齐{len(created)}项常规明细，未修改已有档案或凭证',
            detail=json.dumps(dict(pack_version=PACK_VERSION, created=created), ensure_ascii=False), status_code=200))
        db.flush()
    return dict(created=len(created), blocked=sum(r['status'] not in {'可补齐', '已设置'} for r in rows))


def overview(db):
    from .financial_rules import _tenant, list_rule_packs, _detail_plan, FinancialRule
    tenant = _tenant()
    company = db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == tenant))
    pack = list_rule_packs(db)
    plan = _detail_plan(db)
    accounts = db.scalars(select(models.Account).where(models.Account.tenant_id == tenant).order_by(models.Account.id)).all()
    subs = db.scalars(select(models.SubAccount).where(models.SubAccount.tenant_id == tenant).order_by(models.SubAccount.id)).all()
    overrides = db.scalars(select(FinancialRule).where(FinancialRule.tenant_id == tenant).order_by(FinancialRule.id)).all()
    identity = [getattr(company, k, '') for k in ('name', 'tax_number', 'accounting_standard', 'industry', 'taxpayer_kind', 'bank_name', 'bank_account')]
    state = [identity, pack['pack_version'], [(r['code'], r['pack_version'], r['lines'], r['activation_state']) for r in pack['rules']],
             [(a.id, a.code, a.name, a.category, a.direction, a.is_active) for a in accounts],
             [(s.id, s.account_id, s.name, s.code, s.is_active) for s in subs],
             [(r.id, r.version, r.status, r.company_tax_id, r.lines) for r in overrides]]
    digest = hashlib.sha256(json.dumps(state, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]
    exceptions = [dict(code=r['code'], name=r['name'], reason='；'.join(reasons),
                       href='/financial-rules?tab=catalog&unavailable=1&q='+r['code'])
                  for r in pack['rules'] if r['activation_state'] == 'blocked'
                  and (reasons := [v for v in r['unavailable_reasons'] if not v.startswith('企业资料待补：')])]
    for row in plan['rows']:
        if row['status'] not in {'可补齐', '已设置'}:
            exceptions.append(dict(code=row['code'], name=row['parent']+' / '+row['name'], reason=row['status'],
                                   href='/accounts?code='+row['code']))
    # 合并同原因的父科目例外，避免把一个占号问题展示成几十个初始化任务。
    unique = {(r['code'], r['reason']): r for r in exceptions}
    return dict(version=pack['pack_version']+'-'+digest, pack_version=pack['pack_version'],
        standard=pack['standard'], industry=pack['industry'], industry_label=pack['industry_label'],
        taxpayer_kind=getattr(company, 'taxpayer_kind', ''), ready=not profile_missing(company),
        missing_profile=profile_missing(company), exceptions=list(unique.values()),
        summary=dict(rules=len(pack['rules']), active=sum(r['usable'] for r in pack['rules']),
                     pending=sum(r['activation_state']=='pending_details' for r in pack['rules']),
                     overrides=sum(r['overridden'] for r in pack['rules']), disabled=sum(r['disabled'] for r in pack['rules']),
                     accounts=len(accounts), policy_covered=len(accounts)),
        details=dict(pending=sum(r['status']=='可补齐' for r in plan['rows']), blocked=sum(r['status'] not in {'可补齐','已设置'} for r in plan['rows'])),
        basis=[dict(title='准则与行业', explanation='准则按企业明确选择；行业精确分类或唯一关键词匹配，冲突回到通用方案。', url=SOURCES['accounts']),
               dict(title='增值税身份独立匹配', explanation='一般纳税人/小规模身份决定税务明细，是否抵扣仍需原件及用途；小型微利资格不代替会计准则。', url=SOURCES['vat']),
               dict(title='明细按业务设置', explanation='补齐通用及行业常规明细；往来按实际主体、银行按明确账户匹配，保留既有自设和停用档案。', url=SOURCES['small'])],
        priority=['已批准且身份有效的企业例外版本优先', '未被覆盖的默认规则遵守人工停用及冲突保护', '企业准则＋通用与行业默认业务规则', '全部科目及明细的通用核验；证据不足只列例外'],
        profile_note='系统默认规则直接生效，无需复制或批准初始化。保存企业资料或首次发起自动制证时补齐安全缺失明细；读取页面、启动及恢复不改账。改准则不自动改既有一级科目、会计政策或凭证。')
