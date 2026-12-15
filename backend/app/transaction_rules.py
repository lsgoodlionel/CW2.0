"""资金渠道只是证据/结算账户适配层，复用账套财务规则及其版本、停用状态。"""
import hashlib
import json
from decimal import Decimal
from urllib.parse import urlencode
from sqlalchemy import select
from . import models, reports_cn
from . import financial_rules as shared
from .financial_automation import review_policy_stamp, matching_missing
from .intake_account_rules import Evidence
from .tenant import get_current_tenant, tenant_get

VERSION = '2026.12.10-channel-2'
FEE_TYPES = ('手续费', '服务费', '交易手续费', '交易服务费', '支付手续费', '支付服务费', '收单服务费', '账户管理费')
INTEREST_TYPES = ('利息', '利息收入', '结息', '存款利息')
CLEARING_SIGNALS = {'交易收款待核', '交易付款待核'}
ALIPAY_SIGNALS = shared.ALIPAY_CONTEXTS.keys()
ALLOWED_SIGNALS = ALIPAY_SIGNALS | CLEARING_SIGNALS | {'银行手续费', '银行账户管理费', '银行利息'}


def evidence(row,db=None):
    kind = row.kind.strip()
    if row.direction == 'out' and kind in FEE_TYPES:
        return Evidence('neutral','payment_transaction_confirmed',('支付宝手续费',),())
    if row.direction == 'in' and kind in INTEREST_TYPES:
        return Evidence('neutral','payment_transaction_confirmed',('支付宝利息',),())
    from .transaction_alipay import classification
    business=classification(row,db)
    if business=='advance' and db is not None:
        from .transaction_alipay import invoice_fact
        if invoice_fact(db,row):return Evidence('seller','invoice_only',('支付宝开票预收',),())
    if business:return Evidence('seller','payment_confirmed' if business=='advance' else 'service_fulfilled',('支付宝订阅预收' if business=='advance' else '支付宝销售',),())
    return Evidence('neutral', 'bank_transaction_confirmed',
                    ('交易收款待核' if row.direction == 'in' else '交易付款待核',), ())


def company(db):
    return db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id == get_current_tenant()))


def contexts(ev):
    if ev.signals[0]=='支付宝手续费':return [ev,Evidence('neutral','bank_transaction_confirmed',('银行手续费',),()),Evidence('buyer','payment_confirmed',('银行手续费',),())]
    if ev.signals[0]=='支付宝利息':return [ev,Evidence('neutral','bank_interest_received',('银行利息',),())]
    if ev.signals[0] in {'银行手续费','银行账户管理费'}:
        return [ev,Evidence('buyer','payment_confirmed',ev.signals,())]
    return [ev]


def system_disabled(db,ev):
    return any(shared.system_pack_disabled(db,c) for c in contexts(ev))


def compatible_context(r):
    if r.signal in ALIPAY_SIGNALS:return (r.role,r.event) == shared.ALIPAY_CONTEXTS[r.signal]
    return r.signal in ALLOWED_SIGNALS and ((r.role=='neutral' and r.event in {'bank_transaction_confirmed','bank_interest_received'})
        or (r.role=='buyer' and r.event=='payment_confirmed' and r.signal in {'银行手续费','银行账户管理费'}))


def href(chosen=None, ev=None):
    values = {'tab': 'versions'} if isinstance(chosen, shared.FinancialRule) else {'tab': 'catalog'}
    if chosen is not None:
        if isinstance(chosen, shared.FinancialRule): values.update(version=str(chosen.id))
        else: values.update(q=chosen.name,preset=chosen.code)
    if ev:
        values.update(signal=ev.signals[0], role=ev.role, event=ev.event)
        if chosen is None:values['q']=ev.signals[0]
    return '/financial-rules?' + urlencode(values)


def _legacy_default(rule):
    defaults = {'alipay_fee': ('手续费', 'out', '手续费'), 'alipay_interest': ('利息', 'in', '利息收入')}
    return rule.get('key') in defaults and tuple(rule.get(k) for k in ('kind','direction','sub_account')) == defaults[rule['key']]


def _binding(db, rule):
    owner = company(db)
    if rule.get('template_source') == 'tenant':
        rows = list(db.scalars(select(shared.FinancialRule).where(
            shared.FinancialRule.tenant_id == get_current_tenant(),
            shared.FinancialRule.name == rule.get('template_key'),
            shared.FinancialRule.status == 'approved',
            shared.FinancialRule.company_tax_id == (owner.tax_number.strip().upper() if owner else ''))))
    elif rule.get('template_source') == 'system':
        rows = list(db.scalars(select(shared.FinancialRulePreset).where(
            shared.FinancialRulePreset.code == rule.get('template_key'),
            shared.FinancialRulePreset.standard == shared._standard(owner),
            shared.FinancialRulePreset.auto_apply.is_(True))))
        if rows:
            ev = Evidence(rows[0].role, rows[0].event, (rows[0].signal,), ())
            if system_disabled(db, ev) or (rows[0].industries and shared._industry(owner) not in rows[0].industries):
                rows = []
    else: rows = []
    if len(rows) != 1: raise ValueError('引用的企业模板已停用、未批准、身份变化或版本不唯一，请打开统一财务规则核对')
    row = rows[0]
    if not compatible_context(row):
        raise ValueError('该模板需要履约、税额或专项业务证据，资金流水不能单独代替；请关联业务原件后使用')
    return row


def validate_binding(db, rule):
    chosen = _binding(db, rule)
    if (chosen.signal not in ALIPAY_SIGNALS and len(chosen.lines)!=2) or any(l.get('amount_basis') not in ({'manual','gross','net','tax'} if chosen.signal in ALIPAY_SIGNALS else {'manual','gross'}) for l in chosen.lines):
        raise ValueError('模板需要税额或分摊明细，不能仅用资金总额建立自动引用')
    wanted = 'in' if chosen.signal in {'银行利息','交易收款待核','支付宝利息','支付宝销售','支付宝订阅预收','支付宝开票预收'} else 'out'
    if rule['direction'] != wanted: raise ValueError('模板资金方向与类型映射方向不一致')


def _render(db, chosen, conn, row):
    funds = tenant_get(db, models.Account, conn.settings_json.get('funds_account_id'))
    if not funds or not funds.is_active: raise ValueError('缺少本企业启用的支付账户资金科目')
    tenant_rule = isinstance(chosen, shared.FinancialRule)
    lines = chosen.lines
    if not tenant_rule and not isinstance(chosen, shared.MatchedPreset):
        lines, problems = shared.PresetChart(db).resolve(lines, settlement_account=funds, allow_missing_details=True)
        if problems: raise ValueError('统一模板科目映射待完善：' + '；'.join(problems))
    detailed=chosen.signal in {'支付宝销售','支付宝开票预收'}
    if not 2<=len(lines)<=8 or (len(lines)!=2 and not detailed) or {line['side'] for line in lines} != {'debit','credit'} or any(
            line.get('amount_basis') not in ({'manual','gross','net','tax'} if detailed else {'manual','gross'}) for line in lines):
        raise ValueError('该模板需要独立税额或多行分摊金额；资金总额不足以自动填报，不改用其他默认规则')
    entries, cash_count = [], 0
    amounts={'gross':row.amount_fen,'manual':row.amount_fen,'net':row.amount_fen,'tax':0}
    if detailed:
        from .transaction_alipay import amounts as tax_amounts
        amounts.update(tax_amounts(db,row))
    summary = ('支付宝收款：' if row.direction == 'in' else '支付宝付款：') + (row.description or row.kind)
    for line in lines:
        a = db.scalar(select(models.Account).where(models.Account.tenant_id == get_current_tenant(), models.Account.code == line['account_code'], models.Account.is_active.is_(True)))
        if not a: raise ValueError('统一模板包含停用或非本企业科目，请维护企业规则有效版本')
        is_cash = (line.get('template_code') in {'1002','1012'}) if not tenant_rule else (
            a.id == funds.id or reports_cn.report_key(a.name, a.category) in {'1002','1012'})
        if is_cash:
            cash_count += 1
            if (line['side'] == 'debit') != (row.direction == 'in'): raise ValueError('统一模板结算方向与本笔资金相反')
            a = funds
            sub = conn.settings_json.get('funds_sub_account', '')
        else: sub = line.get('sub_account_name', '')
        if detailed and reports_cn.report_key(a.name,a.category)=='2221':sub='应交增值税' if company(db).taxpayer_kind=='small' else '应交增值税（销项税额）'
        amount_fen=amounts[line.get('amount_basis','manual')]
        if not amount_fen:continue
        amount=format(Decimal(amount_fen)/100,'.2f')
        if sub:
            details = list(db.scalars(select(models.SubAccount).where(models.SubAccount.tenant_id == get_current_tenant(), models.SubAccount.account_id == a.id, models.SubAccount.name == sub)))
            if len(details) > 1 or (details and not details[0].is_active): raise ValueError('模板明细重名或已停用，不自动重建或启用')
        entries.append(dict(account_id=a.id,account_code=a.code,account_name=a.name,sub_account=sub,
                            summary=(summary+('；发票 '+amounts.get('invoice_no','') if amounts.get('invoice_no') and reports_cn.report_key(a.name,a.category)=='2221' else ''))[:180],debit=amount if line['side']=='debit' else '0.00',
                            credit=amount if line['side']=='credit' else '0.00'))
    if cash_count != 1 or len(entries)<2 or sum(Decimal(e['debit']) for e in entries)!=sum(Decimal(e['credit']) for e in entries) or len({e['account_id'] for e in entries})<2:
        raise ValueError('模板必须包含唯一资金结算行和不同的对方科目，不能盲目替换互转或多账户分录')
    if chosen.signal in CLEARING_SIGNALS:
        contra=next(e for e in entries if e['account_id']!=funds.id)
        a=tenant_get(db,models.Account,contra['account_id'])
        if reports_cn.report_key(a.name,a.category) not in {'1221','2241'}:
            raise ValueError('待核实资金模板只能暂记往来，不能凭到账直接确认收入、成本或税额')
    entries.sort(key=lambda e:e['account_id']!=funds.id)
    return entries


def resolve(db, conn, row):
    ev = evidence(row,db)
    result = dict(entries=[], issues=[], warnings=[], provisional=False,
                  rule_source=None, rule_href=href(ev=ev), rule_version='', rule_name='', basis='')
    # 历史默认两行不再形成第二套政策；保留用户停用及有意修改的旧例外。
    legacy = [r for r in conn.rules if r.get('kind') == row.kind and r.get('direction') == row.direction]
    family='alipay_fee' if ev.signals[0] in {'银行手续费','银行账户管理费','支付宝手续费'} else 'alipay_interest' if ev.signals[0] in {'银行利息','支付宝利息'} else None
    if any(r.get('key')==family and _legacy_default(r) and not r.get('enabled') for r in conn.rules):
        result['issues']=['本企业已停用此类历史默认规则，请在统一财务规则中核对后显式恢复'];return result
    if any(not r.get('enabled') for r in legacy):
        result['issues']=['本企业已停用此交易类型的例外规则，不自动重新启用'];return result
    local = [r for r in legacy if r.get('enabled') and not _legacy_default(r)]
    try:
        if len(local)>1: raise ValueError('本企业交易例外规则命中多条，请在统一规则引用中消除冲突')
        chosen = None
        if local:
            r = local[0]
            if not r.get('template_source'): return dict(result, legacy_rule=r, rule_source='connection_override', rule_name=r.get('name','企业例外'))
            chosen = _binding(db,r)
        else:
            owner=company(db)
            missing=matching_missing(owner,ev.role)
            if missing: raise ValueError('请先完善企业基本资料：'+'、'.join(v['label'] for v in missing))
            conditions={(c.signal if hasattr(c,'signal') else c.signals[0],c.role,c.event) for c in contexts(ev)}
            rows=[r for r in db.scalars(select(shared.FinancialRule).where(shared.FinancialRule.tenant_id==get_current_tenant(),
                shared.FinancialRule.status=='approved',shared.FinancialRule.signal.in_({c[0] for c in conditions}))) if (r.signal,r.role,r.event) in conditions]
            preferred=[r for r in rows if r.signal==ev.signals[0]]
            if preferred:rows=preferred
            if rows:
                chosen=rows[0] if len(rows)==1 and rows[0].company_tax_id==owner.tax_number.strip().upper() else None
                if chosen is None: raise ValueError('企业已批准模板的身份或适用版本不唯一，不回退覆盖企业口径')
            else:
                if system_disabled(db,ev): raise ValueError('本企业已在财务规则模板停用该默认业务，不自动重新启用')
                funds=tenant_get(db,models.Account,conn.settings_json.get('funds_account_id'))
                chosen=shared.match_system_preset(db,ev,owner,settlement_account=funds,allow_missing_details=True)
                if chosen is None: raise ValueError('没有唯一适配的统一财务模板或科目尚不完整，请查看规则依据与企业科目覆盖')
        result['entries']=_render(db,chosen,conn,row)
        tenant_rule=isinstance(chosen,shared.FinancialRule)
        result.update(rule_source='tenant_template' if tenant_rule else 'system_template',rule_name=chosen.name,
            rule_version=str(chosen.version) if tenant_rule else chosen.pack_version,
            rule_href=href(chosen,ev),basis=chosen.rationale+'；按本企业实际支付账户适配模板唯一结算行，其他科目、明细及有效版本共用。',
            provisional=chosen.signal in CLEARING_SIGNALS)
        if chosen.signal=='支付宝销售':
            from .transaction_alipay import confirmed,amounts
            facts=amounts(db,row);result['provisional']=not confirmed(db,row)
            result['basis']+='；'+facts['basis']
            result['sales_confirmation_required']=not confirmed(db,row)
            if result['provisional']:result['warnings']=['已预填销售净额及税额；复核时确认本期履约、适用征收率及免税事项，不把到账或开票当成全部履约。']
        if result['provisional'] and chosen.signal in CLEARING_SIGNALS:
            result['warnings']=['已按统一模板预填暂记草稿；资金方向和金额已确定，业务归属尚待核实。复核前须调整为真实科目/往来明细或引用已核实的企业模板，不能直接过账。']
        return result
    except ValueError as exc:
        result['issues']=[str(exc)];return result


def catalog(db):
    owner=company(db)
    rows=[dict(key='fee',name='支付通道手续费/服务费',types=list(FEE_TYPES),direction='out',signal='支付宝手续费',event='payment_transaction_confirmed'),
          dict(key='interest',name='支付账户利息',types=list(INTEREST_TYPES),direction='in',signal='支付宝利息',event='payment_transaction_confirmed'),
          dict(key='receipt',name='销售收款/订阅预收（按履约分流）',types=['交易','交易收款','订阅','会员','套餐','续费','其他收款'],direction='in',signal='交易收款待核',event='bank_transaction_confirmed'),
          dict(key='payment',name='交易付款/预付待核归属',types=['交易','付款','订阅付款','预付','其他付款'],direction='out',signal='交易付款待核',event='bank_transaction_confirmed'),
          dict(key='refund',name='退款/退订核销',types=['退款','退费','退订退款'],direction='双向',signal='',event='',condition='自动复用已过账、唯一原交易的预收/预付分录并核累计限额；其余列具体补证项'),
          dict(key='transfer',name='充值/提现/资金互转',types=['充值','提现','资金划转'],direction='双向',signal='',event='',condition='两端企业账户与原业务未核实时先预填暂记草稿，复核确认实际互转，不认收入费用')]
    approved=list(db.scalars(select(shared.FinancialRule).where(shared.FinancialRule.tenant_id==get_current_tenant(),shared.FinancialRule.status=='approved')))
    presets=list(db.scalars(select(shared.FinancialRulePreset).where(shared.FinancialRulePreset.standard==shared._standard(owner),shared.FinancialRulePreset.auto_apply.is_(True))))
    for row in rows:
        disabled=False
        if row['signal']:
            ev=Evidence('neutral',row['event'],(row['signal'],),())
            row['href']=href(ev=ev)
            disabled=system_disabled(db,ev)
            tenant_rules=[r for c in contexts(ev) if (r:=shared.match_approved(db,c)) is not None]
            tenant_rule=tenant_rules[0] if len(tenant_rules)==1 else None
            row['selected_template']=tenant_rule.name if tenant_rule else '按本企业准则的共享模板'
            row['status']='企业已批准版本优先' if tenant_rule else '企业已停用默认规则' if disabled else '企业资料待完善' if matching_missing(owner,'neutral') else '自动适用'
            disabled=disabled and tenant_rule is None
        else:row['status']='按实际证据自动核验'
        row['enabled_automatically']=not disabled
    options=[]
    for r in [*approved,*presets]:
        if not compatible_context(r):continue
        tenant_rule=isinstance(r,shared.FinancialRule)
        compatible=(2<=len(r.lines)<=8 and r.signal in {'支付宝销售','支付宝开票预收'} and all(l.get('amount_basis') in {'gross','net','tax','manual'} for l in r.lines)) or (len(r.lines)==2 and all(l.get('amount_basis') in {'manual','gross'} for l in r.lines))
        ev=Evidence(r.role,r.event,(r.signal,),())
        if not tenant_rule and system_disabled(db,ev):compatible=False
        options.append(dict(source='tenant' if tenant_rule else 'system',key=r.name if tenant_rule else r.code,
            name=r.name,version=str(r.version) if tenant_rule else r.pack_version,
            compatible=compatible,reason='' if compatible else '模板已停用或需要税额/分摊明细',
            direction='in' if r.signal in {'银行利息','交易收款待核','支付宝利息','支付宝销售','支付宝订阅预收','支付宝开票预收'} else 'out',href=href(r)))
    return dict(version=VERSION,standard=shared._standard(owner),rows=rows,template_options=options,
                precedence=['企业明确设置的交易例外引用','企业已批准财务规则有效版本','按企业准则启用的共享系统模板'],
                management_href='/financial-rules',copy_required=False)


def policy_stamp(db,conn):
    owner=company(db)
    return hashlib.sha256(json.dumps([VERSION,review_policy_stamp(db,get_current_tenant()),conn.rules,
        [conn.settings_json.get(k) for k in ('funds_account_id','funds_sub_account','bank_account_id','bank_sub_account')],
        [getattr(owner,k,'') for k in ('accounting_standard','taxpayer_kind','industry')]],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
