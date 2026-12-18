"""同账户原单销售/税额/手续费逆向：累计分摊到分、保留原科目和历史税率。"""
from decimal import Decimal,ROUND_HALF_UP
from sqlalchemy import select
from . import models,reports_cn,financial_rules as shared
from .transaction_models import ExternalTransaction,TransactionDocument
from .transaction_scenarios import scenario
from .intake_account_rules import Evidence
from .tenant import tenant_get


def original_number(row, db=None):
    if db is not None:
        from .transaction_matching import view
        row = view(db, row)
    return next((str(row.raw[k]).strip() for k in ('orig_trade_no','original_trade_no','原交易号') if row.raw.get(k)),row.transaction_no)


def same_original(refund,original,db=None):
    if db is not None:
        from .transaction_matching import view
        refund, original = view(db, refund), view(db, original)
    if getattr(refund, '_matching_issues', []) or getattr(original, '_matching_issues', []):return False
    explicit=next((str(refund.raw[k]).strip() for k in ('orig_trade_no','original_trade_no','原交易号') if refund.raw.get(k)),'')
    if explicit:return explicit==original.transaction_no
    if refund.transaction_no and original.transaction_no:
        return refund.transaction_no==original.transaction_no
    return bool(refund.order_no and refund.order_no==original.order_no)


def proposal(db,row,conn):
    if scenario(row)['key']!='refund':return None
    from .transaction_matching import view,evidence
    row=view(db,row)
    candidates=list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==row.tenant_id,ExternalTransaction.connection_id==row.connection_id,ExternalTransaction.id!=row.id)))
    originals=[view(db,r) for r in candidates if r.direction!=row.direction and scenario(r)['key']!='refund' and same_original(row,r,db) and r.occurred_at<=row.occurred_at]
    if len(originals)!=1:return None  # 复用原通用退款流程的明确缺证/多候选提示，不按金额猜配。
    original=originals[0];voucher=tenant_get(db,models.Voucher,original.voucher_id) if original.voucher_id else None
    if not voucher:return None
    funds_id=conn.settings_json.get('funds_account_id')
    others=[e for e in voucher.entries if e.account_id!=funds_id and (e.debit or e.credit)]
    if not others:return None
    def key(e):
        a=tenant_get(db,models.Account,e.account_id)
        if not a or not a.is_active:return None
        return 'contract_liability' if a.name=='合同负债' and a.category=='liability' else reports_cn.report_key(a.name,a.category)
    keys={key(e) for e in others}
    # 历史“在线支付”曾落入暂收模板：只按已核平台原单预填待复核退款，
    # 不将暂记科目视作已确认收入/负债，原单改科目后退款须重新核分录。
    clearing=False
    if keys=={'2241'} and original.direction=='in' and voucher.status=='draft' and not original.reviewed_at and not voucher.workflow_instance_id and all(e.sub_account=='暂收款项' for e in others):
        from .transaction_service import digest
        from .transaction_platform import context
        from .transaction_lifecycle import has_voucher_source
        source=context(db,original,conn);target=context(db,row,conn)
        from .transaction_models import TransactionStatement
        statement=tenant_get(db,TransactionStatement,original.statement_id)
        clearing=bool(source and target and source['kind']=='payment' and target['kind']=='refund'
            and source['platform_order_no']==target['platform_order_no'] and source['alipay_trade_no']==target['alipay_trade_no']
            and statement and statement.verification.get('signature_verified') is True
            and statement.verification.get('merchant_hash')==digest(conn.settings_json.get('merchant_id',''))
            and not original.issues and not getattr(original,'_matching_issues',[])
            and has_voucher_source(db,original,voucher,statement))
    sales=original.direction=='in' and bool(keys & {'6001','6051','2203','contract_liability'}) and keys<={'6001','6051','2203','contract_liability','2221'}
    fee=original.direction=='out' and keys=={'6603'} and original.kind in {'手续费','服务费','交易手续费','交易服务费','支付手续费','支付服务费','收单服务费','账户管理费'}
    if not sales and not fee and not clearing:return None
    signal='支付宝手续费退回' if fee else '支付宝预收退款' if keys&{'2203','contract_liability'} else '支付宝退款'
    result=dict(entries=[],issues=[],warnings=[],review_issues=[],provisional=False,matching=evidence(row,original,voucher),rule_source='original_voucher',rule_name=('原订单手续费退回' if fee else '原订单预收退款' if signal=='支付宝预收退款' else '原订单销售退款')+'（支付宝）',rule_version='原单分录及累计未冲余额',rule_href='/financial-rules?tab=catalog&q='+signal,basis='完整原交易/商户订单号＋同企业同连接＋原分录科目/税额＋累计退款分摊到分；不按当前默认税率重算原单')
    if clearing:
        result.update(rule_name='已核平台订单暂收退款（支付宝）',basis='官方资金原单哈希＋同企业已授权收款主体＋已核平台收款/退款完整编号；仅预填历史暂收的反向草稿，不代表可复核或过账')
        result['review_issues'].append('原收款仍是历史暂收草稿：先按订阅预收/实际业务调整原凭证并复核过账，再按原单最新科目核对退款草稿；禁止直接复核暂收退款')
    def blocked(message):return {**result,'issues':[message]}
    from .voucher_corrections import has_adjustment
    if has_adjustment(db,voucher.id):return blocked('原单已有关联更正，请先核定更正后余额及退款分摊，不按旧原单自动反冲')
    if shared.system_pack_disabled(db,Evidence('neutral','payment_transaction_confirmed',(signal,),())):return blocked('本企业已停用对应支付宝退款默认规则，不自动重新启用')
    if len(list(db.scalars(select(ExternalTransaction.id).where(ExternalTransaction.tenant_id==row.tenant_id,ExternalTransaction.voucher_id==voucher.id))))!=1:return blocked('原凭证包含多笔资金，请先核订单分摊，不按整张凭证反冲')
    original_cash=sum((Decimal(e.debit)-Decimal(e.credit) for e in voucher.entries if e.account_id==funds_id),Decimal(0))
    sign=1 if original.direction=='in' else -1
    if original_cash!=Decimal(original.amount_fen)*sign/100:return blocked('原凭证资金方向或金额与原资金不一致')
    bases={}
    for e in others:
        amount=(Decimal(e.credit)-Decimal(e.debit))*sign*100
        if amount<=0 or amount!=amount.to_integral_value():return blocked('原单含借贷混合或非分精度明细，不自动比例冲销')
        slot=(e.account_id,e.sub_account);bases[slot]=bases.get(slot,0)+int(amount)
    if sum(bases.values())!=original.amount_fen:return blocked('原分录收入/预收/税额与原交易总额不平衡')
    refunds=[r for r in candidates if r.direction==row.direction and scenario(r)['key']=='refund' and same_original(r,original,db) and r.voucher_id and (not row.voucher_id or r.voucher_id<row.voucher_id)]
    previous=sum(r.amount_fen for r in refunds)
    if previous+row.amount_fen>original.amount_fen:return blocked('累计退款（含已生成草稿）超过原交易未冲余额')
    actual={slot:0 for slot in bases}
    for old in refunds:
        old_voucher=tenant_get(db,models.Voucher,old.voucher_id)
        if not old_voucher:return blocked('前次退款凭证缺失，请核原退款记录')
        old_cash=sum((Decimal(e.debit)-Decimal(e.credit) for e in old_voucher.entries if e.account_id==funds_id),Decimal(0))
        if old_cash!=Decimal(old.amount_fen)*(-sign)/100:return blocked('前次退款资金分录已变化，请核累计原单和税额')
        if any(e.account_id!=funds_id and (e.account_id,e.sub_account) not in actual for e in old_voucher.entries):return blocked('前次退款已人工变更科目或税额，请核累计分配，不叠加默认冲销')
        for e in old_voucher.entries:
            if (e.account_id,e.sub_account) in actual:actual[e.account_id,e.sub_account]+=int((Decimal(e.debit)-Decimal(e.credit))*sign*100)
    # 非税分录先累计分摊，税额吸收尾差；累计全额退款恰好冲完原净额与原税额。
    tax_slots=[slot for slot in bases if (a:=tenant_get(db,models.Account,slot[0])) and reports_cn.report_key(a.name,a.category)=='2221']
    residual=tax_slots[-1] if tax_slots else list(bases)[-1]
    allocated={};remaining=row.amount_fen
    for slot,basis in bases.items():
        if slot==residual:continue
        target=int((Decimal(basis)*Decimal(previous+row.amount_fen)/Decimal(original.amount_fen)).quantize(Decimal(1),rounding=ROUND_HALF_UP))
        allocated[slot]=target-actual[slot];remaining-=allocated[slot]
    allocated[residual]=remaining
    if any(value<0 or actual[slot]+value>bases[slot] for slot,value in allocated.items()):return blocked('原税额或净额余额不足，可能有前次手工调整或红票差异，请核原单累计金额')
    summary='支付宝退款；原凭证 '+voucher.voucher_no+'；原交易 '+original.transaction_no
    for (aid,sub),fen in allocated.items():
        if not fen:continue
        a=tenant_get(db,models.Account,aid);value=format(Decimal(fen)/100,'.2f')
        result['entries'].append(dict(account_id=aid,account_code=a.code,account_name=a.name,sub_account=sub,summary=summary[:180],debit=value if sign==1 else '0.00',credit=value if sign==-1 else '0.00'))
    funds=tenant_get(db,models.Account,funds_id);gross=format(Decimal(row.amount_fen)/100,'.2f')
    result['entries'].append(dict(account_id=funds.id,account_code=funds.code,account_name=funds.name,sub_account=conn.settings_json.get('funds_sub_account',''),summary=summary[:180],debit=gross if row.direction=='in' else '0.00',credit=gross if row.direction=='out' else '0.00'))
    if voucher.status!='posted':result['review_issues'].append('已预填退款草稿，但须先完成原交易凭证复核/过账，再复核退款；不把草稿当已入账余额')
    blue=list(db.scalars(select(TransactionDocument).where(TransactionDocument.tenant_id==row.tenant_id,TransactionDocument.connection_id==row.connection_id,TransactionDocument.kind=='invoice',TransactionDocument.business_ref==original.transaction_no,TransactionDocument.state=='ready')))
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==row.tenant_id))
    seller=company.tax_number.strip().upper() if company else ''
    from .transaction_service import digest
    if any(not d.content or digest(d.content) != d.sha256 for d in blue):
        return blocked('原单发票文件哈希不一致，请重新核实原件')
    facts=[d.verification.get('invoice',{}) for d in blue]
    issued=[f for f in facts if f.get('invoice_type')=='BLUE' and f.get('identity_verified') is True]
    valid_blue=[f for f in issued if f.get('seller_tax_no')==seller and f.get('gross_fen')==original.amount_fen and f.get('net_fen')+f.get('tax_fen')==original.amount_fen] if all(type(f.get('net_fen')) is int and type(f.get('tax_fen')) is int for f in issued) else []
    expected_tax=sum(value for slot,value in allocated.items() if slot in tax_slots)
    red=[f for f in facts if f.get('invoice_type')=='RED' and f.get('identity_verified') is True and f.get('seller_tax_no')==seller
        and f.get('refund_external_key')==row.external_key and f.get('gross_fen')==row.amount_fen and f.get('tax_fen')==expected_tax
        and f.get('net_fen')==row.amount_fen-expected_tax and any(f.get('original_invoice_no')==b.get('invoice_no') and f.get('buyer_tax_no')==b.get('buyer_tax_no') for b in valid_blue)]
    all_red={f.get('invoice_no'):f for f in facts if f.get('invoice_type')=='RED' and f.get('identity_verified') is True and f.get('seller_tax_no')==seller and any(f.get('original_invoice_no')==b.get('invoice_no') for b in valid_blue)}
    cumulative_ok=bool(valid_blue) and all(type(f.get(k)) is int and f[k]>=0 for f in all_red.values() for k in ('gross_fen','net_fen','tax_fen'))
    if cumulative_ok:
        cumulative_ok=(sum(f['gross_fen'] for f in all_red.values())<=original.amount_fen and sum(f['tax_fen'] for f in all_red.values())<=sum(bases[slot] for slot in tax_slots)
            and sum(f['net_fen'] for f in all_red.values())<=sum(value for slot,value in bases.items() if slot not in tax_slots))
    if issued and (len(valid_blue)!=1 or len(red)!=1 or not cumulative_ok):result['review_issues'].append('原单已开蓝字发票，尚未核对同主体、原蓝票、本次净额/税额及累计限额的红字发票；退款草稿保留但不可直接复核过账')
    result['provisional']=bool(result['review_issues']);result['warnings']=list(result['review_issues'])
    result['source_stamp']=digest([result['matching'],original.id,voucher.status,str(voucher.voucher_date),sorted((e.account_id,e.sub_account,str(e.debit),str(e.credit)) for e in voucher.entries),[(r.id,r.amount_fen,r.voucher_id) for r in sorted(refunds,key=lambda r:r.id)],sorted((d.id,d.sha256,d.verification.get('invoice',{})) for d in blue)])
    return result
