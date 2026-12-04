"""合同专项计算与证据驱动草稿。合同总额、收款和开票均不替代履约证明。

算法依据财政部收入准则亏损合同、平台购物卡案例，金额按实际输入计算，
不识别案例编号、不内置期望金额；所有生成结果沿用智能收集复核过账守卫。
"""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from sqlalchemy import select
from . import models
from .intake_grouping import field, is_red, business_date
from .tenant import get_current_tenant

LOSS_SOURCE = 'https://kjs.mof.gov.cn/zt/kjzzss/srzzzq/srzzyy/201812/P020240401635602359694.pdf'
CARD_SOURCE = 'https://kjs.mof.gov.cn/zt/kjzzss/srzzzq/srzzyy/201812/P020181211523877443490.pdf'
VERSION = '2026.12.4-contract-1'
OPERATIONS = {'revenue': '合同履约进度确认收入', 'cost': '合同履约成本结转',
              'loss_adjustment': '亏损合同预计损失调整', 'agent_card': '平台购物卡代收负债分割'}
FIELD_NAMES = ('contract_operation', 'contract_price', 'cumulative_cost', 'remaining_cost',
               'prior_revenue', 'prior_cumulative_cost', 'prior_loss_provision',
               'performance_pattern', 'progress_method', 'progress_evidence_no',
               'cost_evidence_no', 'prior_balance_evidence_no', 'tax_basis',
               'recognition_on', 'commission_rate', 'agent_judgment', 'card_receipts')


def _money(values, key):
    try:
        raw = str(values[key]).strip()
        amount = Decimal(raw)
        if not amount.is_finite() or not 0 <= amount < Decimal('1000000000000000'):
            raise ValueError()
        if amount != amount.quantize(Decimal('.01')):
            raise ValueError()
        return amount
    except (KeyError, InvalidOperation, ValueError):
        raise ValueError(f'{key} 缺失或不是有效的非负两位金额') from None


def _cent(value):
    return value.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)


def calculate(operation, values):
    """独立可复算算法；输出科目语义/方向/金额，不写科目档案、凭证或余额。"""
    lines, calculations = [], {}
    def line(name, side, amount):
        if amount: lines.append(dict(account_name=name, side=side, amount=str(_cent(amount))))
    if operation == 'agent_card':
        if values.get('agent_judgment') != 'agent':
            raise ValueError('必须有主要责任人/代理人判断依据，不以平台名称推断代理人')
        amount = _money(values, 'card_receipts')
        try:
            raw_rate = str(values['commission_rate']).strip()
            percent = raw_rate.endswith(('%','％'))
            rate = Decimal(raw_rate[:-1] if percent else raw_rate) / (100 if percent else 1)
            if not rate.is_finite() or not 0 < rate < 1: raise ValueError()
        except (KeyError, ValueError, InvalidOperation):
            raise ValueError('佣金比例须明确且介于0和1之间') from None
        commission = _cent(amount * rate)
        line('合同负债','credit',commission);line('其他应付款','credit',amount-commission)
        calculations = dict(receipts=str(amount), commission=str(commission), merchant_payable=str(amount-commission),
                            formula='合同负债=购物卡实际收款×约定佣金率；其他应付款=收款-合同负债')
    else:
        if values.get('performance_pattern') != 'over_time' or values.get('progress_method') != 'cost_to_cost':
            raise ValueError('须有时段履约义务及成本法进度依据，签约/开票/收款不代表收入已经实现')
        price = _money(values,'contract_price');cost = _money(values,'cumulative_cost');remaining = _money(values,'remaining_cost')
        if price <= 0 or cost+remaining <= 0: raise ValueError('合同价格与预计总成本须大于零')
        progress = cost/(cost+remaining)
        calculations = dict(progress=str(progress), estimated_total_cost=str(cost+remaining))
        if operation == 'revenue':
            prior = _money(values,'prior_revenue');amount = _cent(price*progress)-prior
            if amount < 0: raise ValueError('累计应确认收入低于前期收入，须另核合同变更、可变对价或前期差错，不直接负数冲销')
            line('合同结算','debit',amount);line('主营业务收入','credit',amount)
            calculations.update(cumulative_revenue=str(_cent(price*progress)),current_revenue=str(amount),
                                formula='本期收入=交易价格×累计实际成本÷预计总成本-前期累计已确认收入')
        elif operation == 'cost':
            prior = _money(values,'prior_cumulative_cost');amount = cost-prior
            if amount < 0: raise ValueError('累计成本小于前期已结转成本，须核对退料/估计变更/差错')
            line('主营业务成本','debit',amount);line('合同履约成本','credit',amount)
            calculations.update(current_cost=str(amount),formula='本期结转成本=累计已发生成本-前期累计已结转成本')
        elif operation == 'loss_adjustment':
            prior = _money(values,'prior_loss_provision')
            required = _cent(max(cost+remaining-price,Decimal(0))*(1-progress))
            change = required-prior
            if change >= 0:
                line('主营业务成本','debit',change);line('预计负债','credit',change)
            else:
                line('预计负债','debit',-change);line('主营业务成本','credit',-change)
            calculations.update(required_loss_provision=str(required),change=str(change),
                formula='期末预计损失=max(预计总成本-交易价格,0)×未履约比例；本期调整=期末应有余额-原已计提余额')
        else: raise ValueError('不支持的合同专项类型')
    return dict(lines=lines,calculations=calculations,source_url=CARD_SOURCE if operation=='agent_card' else LOSS_SOURCE)


def contract_proposal(db, documents, result):
    """只处理具有明确专项事件的合同进度材料；普通合同继续原有流程。"""
    marked = [d for d in documents if field(d,'contract_operation')]
    if not marked: return None
    missing = result['missing']
    if len(marked)!=1:
        missing.append('同组含多个合同会计事件，请按合同、确认日期及事件分组');return result
    source=marked[0];operation=field(source,'contract_operation')
    if operation not in OPERATIONS:
        missing.append('合同专项类型未支持，请核对业务场景');return result
    tenant=get_current_tenant() or 1
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    from .intake_perspective import trade_role, document_perspective, same_party
    if not company or company.accounting_standard!='企业会计准则' or not company.tax_number:
        missing.append('合同专项按企业会计准则处理，请核对执行准则及本企业税号');return result
    if source.document_type!='contract' or trade_role(source,company.name,company.tax_number)!='seller' or field(source,'seller_tax_id').upper()!=company.tax_number.strip().upper():
        missing.append('须明确本企业为合同履约/平台服务提供方，且销售方税号与企业一致');return result
    contract_no=field(source,'contract_no')
    if not contract_no or any(field(d,'contract_no') != contract_no for d in documents if d.document_type=='contract') or any(field(d,'contract_no') not in ('',contract_no) for d in documents):
        missing.append('合同编号缺失或同组合同不一致');return result
    allowed={'contract','payment'} if operation=='agent_card' else {'contract'}
    if any(d.document_type not in allowed or is_red(d) for d in documents):
        missing.append('合同专项不能混合发票、退款或其他业务，请先分开核对');return result
    values={name:field(source,name) for name in FIELD_NAMES}
    try:occurred=date.fromisoformat(values['recognition_on'])
    except ValueError:
        missing.append('请补充实际履约/计量日期，不使用合同签订日期');return result
    result.update(voucher_date=occurred.isoformat(),note=f'{contract_no} {OPERATIONS[operation]}',
                  business_context=OPERATIONS[operation],auto_basis='contract_evidence')
    required=['progress_evidence_no','prior_balance_evidence_no'] if operation!='agent_card' else ['progress_evidence_no']
    if operation in {'cost','loss_adjustment'}:required.append('cost_evidence_no')
    if any(not values[k] for k in required):
        missing.append('请补充进度/代理判断、前期余额及适用成本证据编号；仅有合同总金额不能自动入账');return result
    if values['tax_basis']!='no_tax_in_scope':
        missing.append('合同专项税务影响尚未明确；当前仅支持明确不涉及相关税费的会计计量材料');return result
    if any(d.warnings or any(isinstance(v,dict) and v.get('conflicts') for v in (d.extracted_fields or {}).values()) for d in documents):
        missing.append('原件有冲突或识别异常，请核对原文后重新匹配');return result
    party_name=field(source,'buyer_name');party_tax=field(source,'buyer_tax_id')
    matches=db.scalars(select(models.Customer).where(models.Customer.tenant_id==tenant,models.Customer.is_active.is_(True),models.Customer.name==party_name)).all()
    matches=[c for c in matches if not party_tax or c.tax_number.strip().upper()==party_tax.upper()]
    if len(matches)!=1:
        missing.append('合同客户/平台交易对方未唯一匹配往来档案');return result
    result.update(customer_id=matches[0].id,customer_name=matches[0].name)
    try:calculation=calculate(operation,values)
    except ValueError as exc:
        missing.append(str(exc));return result
    result['contract_calculation']=calculation
    result['matched_rule']=dict(name=OPERATIONS[operation],code='contract_'+operation,version=VERSION,source='system',
        rationale=calculation['calculations']['formula'],source_url=calculation['source_url'])
    lines=list(calculation['lines'])
    if operation=='agent_card':
        receipts=[d for d in documents if d.document_type=='payment']
        if len(receipts)!=1:
            missing.append('负债分割已计算，请补充同笔实际收款回单以确定借方及银行明细');return result
        receipt=receipts[0]
        perspective=document_perspective(receipt,company.name,company.tax_number)
        if (perspective['blocking'] or perspective['cash_direction']!='in' or not same_party(source,'buyer',receipt,'payer')
                or not field(receipt,'transaction_no') or not field(receipt,'receipt_no')
                or business_date(receipt)!=occurred or field(receipt,'transaction_status') not in {'成功','交易成功','success','completed'}):
            missing.append('平台收款回单的主体、成功状态、日期或交易对方不一致');return result
        try:actual=_money({'amount':field(receipt,'transaction_amount')},'amount')
        except ValueError:
            missing.append('平台回单金额无效');return result
        if actual!=_money(values,'card_receipts'):
            missing.append('平台购物卡收款与回单金额不一致');return result
        lines.insert(0,dict(account_name='银行存款',side='debit',amount=str(actual)))
    semantics={'合同结算':('asset','debit'),'合同履约成本':('asset','debit'),
        '主营业务收入':('profit','credit'),'主营业务成本':('profit','debit'),
        '合同负债':('liability','credit'),'其他应付款':('liability','credit'),
        '预计负债':('liability','credit'),'银行存款':('asset','debit')}
    accounts=list(db.scalars(select(models.Account).where(models.Account.tenant_id==tenant)))
    for line in lines:
        choices=[a for a in accounts if a.name==line['account_name'] and a.is_active]
        if len(choices)!=1:
            missing.append(f'{line["account_name"]}科目缺失、停用或不唯一，请按企业准则核对科目后重试');continue
        account=choices[0]
        if (account.category,account.direction)!=semantics[line['account_name']]:
            missing.append(f'{account.name}科目类别或余额方向与合同处理不兼容');continue
        detail=contract_no
        details=list(db.scalars(select(models.SubAccount).where(models.SubAccount.tenant_id==tenant,
            models.SubAccount.account_id==account.id,models.SubAccount.name==detail)))
        if len(details)>1 or (details and not details[0].is_active):
            missing.append(f'{account.name}的合同明细停用或不唯一');continue
        if line['account_name']=='银行存款':
            from .intake_bank import bank_detail
            receipt=next(d for d in documents if d.document_type=='payment')
            detail=bank_detail(db,receipt,company,account)
            if not detail:
                missing.append('请补齐与回单实际收款账号唯一匹配的银行明细');continue
        entry=dict(summary=result['note'],account_id=account.id,sub_account=detail,debit='0',credit='0')
        entry[line['side']]=line['amount'];result['entries'].append(entry)
    if not lines:missing.append('本期计算金额为零，不生成空凭证；请核对期间和前期已入账情况')
    # 同合同同日期同事件已经制证时不得用不同文件副本重复自动生成。
    from .intake_models import IntakeDocument
    prior=db.scalars(select(IntakeDocument).where(IntakeDocument.tenant_id==tenant,IntakeDocument.id.not_in([d.id for d in documents]))).all()
    if any(field(d,'contract_no')==contract_no and field(d,'contract_operation')==operation and field(d,'recognition_on')==occurred.isoformat() for d in prior):
        missing.append('同合同同日期同专项事件已有凭证或重复原件，请核对原业务后补件，避免重复确认')
    result['ready_to_save']=not missing and not result['warnings']
    result['review_notes']=['进度、预计成本、前期收入及预计负债来自所附业务材料；复核时须与合同台账和账簿核对。',
        '本流程仅生成草稿，不自动批准收入确认、会计估计或过账。']
    return result


LABELS = {
 'contract_operation':'合同会计事件', 'contract_price':'合同交易价格', 'cumulative_cost':'累计实际成本',
 'remaining_cost':'预计尚需成本', 'prior_revenue':'前期累计确认收入', 'prior_cumulative_cost':'前期累计结转成本',
 'prior_loss_provision':'原已计提预计负债', 'performance_pattern':'履约义务模式', 'progress_method':'进度计量方法',
 'progress_evidence_no':'进度或代理判断证据编号', 'cost_evidence_no':'成本证据编号',
 'prior_balance_evidence_no':'前期余额证据编号', 'tax_basis':'相关税费口径', 'recognition_on':'计量确认日期',
 'commission_rate':'约定佣金率', 'agent_judgment':'主要责任人代理人判断', 'card_receipts':'购物卡实际收款',
}
VALUE_ALIASES = {'收入确认':'revenue','成本结转':'cost','预计损失调整':'loss_adjustment','平台卡负债分割':'agent_card',
                 '时段履约':'over_time','成本法':'cost_to_cost','不考虑相关税费':'no_tax_in_scope','代理人':'agent'}


def extract_labeled_facts(text):
    """有明确标识的计量报告字段；普通合同金额和泛称“完成”不触发履约事件。"""
    import re
    rows=[]
    for key,label in LABELS.items():
        for match in re.finditer(r'(?:^|\n)[ \t]*(?:'+re.escape(label)+'|'+key+r')[ \t]*[:：][ \t]*([^\r\n]{1,160})',text):
            raw=match.group(1).strip();value=VALUE_ALIASES.get(raw,raw)
            rows.append((key,value,match.group(0).strip(),dict(start=match.start(),end=match.end())))
    return rows



def contract_rows(db,pool,selected,covered):
    """一键收集入口：显式事件材料独立制证，代收仅关联同合同同日回单。"""
    from .intake_draft_proposal import draft_proposal
    for source in pool:
        if source.id in covered or not field(source,'contract_operation'): continue
        members=[source]
        if field(source,'contract_operation')=='agent_card' and field(source,'contract_no'):
            members += [d for d in pool if d.id not in covered and d.document_type=='payment'
                and field(d,'contract_no')==field(source,'contract_no')
                and str(business_date(d) or '')==field(source,'recognition_on')]
        keys=[d.id for d in members]
        if not selected.intersection(keys):continue
        row=dict(invoice_id=None,claim_id=None,document_ids=keys,context='未说明',
            open_prefill=True,action=None,evidence=['合同编号与明确会计计量事件；金额按进度/成本/约定比例计算'],issues=[])
        if len(keys)>100:
            row.update(open_prefill=False);row['issues'].append('同合同回单过多，请按实际收款分组核对')
        elif any(d.voucher_id or d.expense_claim_id or d.status=='assigned' for d in members):
            row.update(open_prefill=False);row['issues'].append('合同事件或回单已有归属，请在原凭证补件')
        else:
            proposal=draft_proposal(db,keys,allow_model=False)
            row.update(proposal=proposal,context=proposal['business_context'])
            row['issues'].extend(proposal['missing']+proposal['warnings'])
            if proposal['ready_to_save'] and not row['issues']:row['action']='draft'
        yield row,members
