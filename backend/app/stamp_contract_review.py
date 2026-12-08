"""合同税源、已过账印花税分录与申报交叉核对；只读，不自动改税额或报送。"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from . import models
from .stamp_items import infer_stamp_item, infer_stamp_items, filing_item

RATES = {'买卖合同': '0.0003', '承揽合同': '0.0003', '建设工程合同': '0.0003',
         '运输合同': '0.0003', '技术合同': '0.0003', '租赁合同': '0.001',
         '保管合同': '0.001', '仓储合同': '0.001', '财产保险合同': '0.001',
         '借款合同': '0.00005', '融资租赁合同': '0.00005'}
CENT = Decimal('.01')


def review(db, as_of: date):
    """按书立日期定位税源；只有证据充分且独占的关联才逐合同比较账内税额。"""
    contracts = list(db.scalars(select(models.Contract).order_by(models.Contract.id)))
    filings = list(db.scalars(select(models.TaxFiling).where(models.TaxFiling.tax_type == 'stamp')))
    vouchers = {v.id: v for v in db.scalars(select(models.Voucher).where(models.Voucher.status == 'posted', models.Voucher.voucher_date <= as_of)
                .options(selectinload(models.Voucher.entries).selectinload(models.VoucherEntry.account)))}
    links = list(db.scalars(select(models.ContractVoucherLink)))
    by_contract = defaultdict(set); owners = defaultdict(set)
    for link in links:
        if link.voucher_id in vouchers:
            by_contract[link.contract_id].add(link.voucher_id)
            owners[link.voucher_id].add(link.contract_id)
    texts = {v.id: ' '.join([v.note or '', *[e.summary or '' for e in v.entries]]) for v in vouchers.values()}
    candidates_by_contract = {}
    for contract in contracts:
        number = (contract.contract_no or '').strip()
        candidates = []
        if len(number) >= 3:
            pattern = re.compile(r'(?<![A-Za-z0-9_-])'+re.escape(number)+r'(?![A-Za-z0-9_-])')
            candidates = [vid for vid, text in texts.items() if pattern.search(text)]
            for vid in candidates:owners[vid].add(contract.id)
        candidates_by_contract[contract.id] = candidates
    company = db.scalar(select(models.CompanyInfo))
    rows = []
    for c in contracts:
        if c.status == 'draft' or c.sign_date and c.sign_date > as_of:
            continue
        text = f'{c.name} {c.note or ""}'
        issues = []
        def flag(code, message, level='warning'):
            issues.append(dict(code=code, level=level, message=message))
        item = infer_stamp_item(text)
        if len(infer_stamp_items(text)) > 1:
            flag('stamp_contract_mixed_items', '同份合同出现多个税目，须按分别列明金额或法定从高规则核实；不能只用业务分类选一个税率。')
        if not item:
            item = {'sales': '买卖合同', 'purchase': '买卖合同', 'lease': '租赁合同'}.get(c.category, '')
        # 合同分类只是税源候选；一般服务、劳务、民间借贷不能强归技术/金融借款合同。
        if item not in RATES:
            flag('stamp_contract_item', '合同业务分类不足以确定法定税目；普通服务不等于技术合同，核对标的和印花税税目税率表。')
        if item == '借款合同' and not re.search(r'贷款(?:方|人)[：:]?[^；;，,\n]{0,40}(?:银行|金融机构)', text):
            flag('stamp_contract_lender', '借款合同税目须核贷款方为银行业金融机构等适用主体，不能把民间借贷一律征税。')
        if re.search('多方|共同购买|共同承租|份额|补充协议|合同变更|变更金额|免税|免征|产权|不动产买卖|房屋买卖|框架|暂定|暂估|外币|美元|欧元', text):
            flag('stamp_contract_special', '存在多方、变更、免税、产权或金额/币种等特殊信息，须核本企业涉及金额、适用税目及原合同已纳税情况；不重复按新合同全额征税。')
        if not c.sign_date:
            flag('stamp_contract_date', '缺书立日期，不能用收付款日或履行起始日代替纳税义务发生日。')
        if c.sign_date and c.sign_date < date(2022, 7, 1):
            flag('stamp_contract_legacy', '书立日期早于现行印花税法施行，应核当期旧政策，不套现行税率。')
        gross = Decimal(c.amount or 0)
        if gross <= 0:
            flag('stamp_contract_amount', '未列明有效合同金额，须登记税源并核实际结算金额及其确定时间。')
        vat = Decimal(c.tax_amount or 0)
        separately = bool(re.search(r'(?:增值税(?:税额)?|税额)(?:已)?单独列明|价税分别列明', text)) and not re.search(r'(?:未|不|无)[^。；;\n]{0,15}(?:单独列明|分别列明)', text)
        if vat and not separately:
            flag('stamp_contract_vat', '合同管理税金为系统按税率计算，不能证明原合同单独列明增值税；请核原文。暂不把计算税金自动从计税依据扣除。')
        if vat < 0 or vat > gross:
            flag('stamp_contract_vat_amount', '合同增值税金额异常，须核原文和录入金额。')
        basis = gross - vat if separately and 0 <= vat <= gross else gross
        rate = Decimal(RATES[item]) if item in RATES else None
        reduction = Decimal(1)
        relief = '未自动套用小型微利等资格优惠，须核适用年度和资格。'
        if c.sign_date and date(2023, 1, 1) <= c.sign_date <= date(2027, 12, 31) and company and company.taxpayer_kind == 'small':
            reduction = Decimal('.5')
            relief = '登记为增值税小规模纳税人，2023—2027年六税两费减半候选；须核书立时身份及减免回执。'
        nominal = (basis * rate * reduction).quantize(CENT, rounding=ROUND_HALF_UP) if rate is not None else None
        ready = not issues
        explicit = sorted(by_contract[c.id])
        # 未建关联时仅使用唯一、完整的合同编号命中；不按相同金额或往来方自动认关联。
        candidates = candidates_by_contract[c.id] if not explicit else []
        linked = explicit or candidates
        book = Decimal(0); matched_entries = []; shared = False
        for vid in linked:
            v = vouchers[vid]
            if len(owners[vid]) > 1:
                shared = True
                continue
            for entry in v.entries:
                # 计提与直接费用化分开；借方核销不是再次计提，银行总付款不是税额。
                account = entry.account
                if account.name == '应交税费' and entry.sub_account == '应交印花税' and entry.credit:
                    value = Decimal(entry.credit)
                elif account.category == 'profit' and re.search('印花税', f'{entry.sub_account} {entry.summary}') and entry.debit and not any(e.account.name == '应交税费' and e.sub_account == '应交印花税' and e.credit for e in v.entries):
                    value = Decimal(entry.debit)
                else:
                    continue
                entry_item = infer_stamp_item(entry.summary or '') or infer_stamp_item(v.note or '')
                if entry_item and entry_item != item:
                    continue
                book += value
                matched_entries.append(dict(voucher_id=vid, voucher_no=v.voucher_no, date=str(v.voucher_date), entry_id=entry.id, amount=float(value)))
        if shared:
            flag('stamp_contract_shared_voucher', '关联凭证对应多份合同，未将整张凭证税额重复归给每份合同；请核税源明细分配。')
        if not matched_entries:
            flag('stamp_contract_book_missing', '尚无可归属本合同的已过账印花税计提/直接费用分录；合同收付款凭证不等于税款凭证。', 'info')
        elif ready and not shared and abs(book - nominal) >= CENT:
            flag('stamp_contract_book_difference', f'合同候选测算 {nominal} 与独占关联税额 {book} 不同；核减免资格、计税依据、调整及完税，未据此自动认定违法。')
        related_filings = [f for f in filings if c.sign_date and f.period_start and f.period_end and f.period_start <= c.sign_date <= f.period_end and filing_item(f) == item and f.taxpayer_type == 'enterprise']
        if not related_filings and item in RATES:
            flag('stamp_contract_filing_missing', '没有相同税目且所属期覆盖书立日的企业申报记录；请核主管机关确定的按季/按次期限和回执。', 'info')
        rows.append(dict(contract_id=c.id, contract_no=c.contract_no, name=c.name, sign_date=str(c.sign_date) if c.sign_date else None,
                         tax_item=item, amount=float(gross), tax_basis_candidate=float(basis), rate=float(rate) if rate else None,
                         estimated_tax=float(nominal) if nominal is not None else None, calculation_ready=ready,
                         book_tax=float(book) if matched_entries and not shared else None, vouchers=matched_entries,
                         link_method='合同已关联' if explicit else '完整合同编号候选' if candidates else '无关联证据',
                         filing_ids=[f.id for f in related_filings], filing_scope='同税目、覆盖书立日的申报只是期间候选；一条汇总申报不能证明逐合同税源已申报。',
                         relief=relief, formula=f'候选计税依据 {basis} × 税率 {rate} × 优惠系数 {reduction}，四舍五入至分' if rate else '税目未确定，不计算',
                         issues=issues))
    comparisons = []
    filing_groups = {}
    for f in filings:
        if f.period_start and f.period_end and f.period_start <= f.period_end and filing_item(f) in RATES:
            filing_groups.setdefault((filing_item(f), f.taxpayer_type, f.period_start, f.period_end), []).append(f)
    for (item, taxpayer, start, end), peers in filing_groups.items():
        if taxpayer != 'enterprise':
            continue
        covered = [r for r in rows if r['tax_item'] == item and r['sign_date'] and start.isoformat() <= r['sign_date'] <= end.isoformat()]
        if not covered:
            continue
        overlaps = any(other.tax_type == 'stamp' and filing_item(other) == item and other.taxpayer_type == taxpayer
                       and other.period_start and other.period_end and (other.period_start, other.period_end) != (start, end)
                       and other.period_start <= end and start <= other.period_end for other in filings)
        expected = sum((Decimal(str(r['estimated_tax'])) for r in covered if r['estimated_tax'] is not None), Decimal(0))
        filed = sum((Decimal(f.tax_amount) for f in peers), Decimal(0))
        complete = all(r['calculation_ready'] for r in covered) and not overlaps
        comparisons.append(dict(tax_item=item, period_start=str(start), period_end=str(end),
                                contract_ids=[r['contract_id'] for r in covered], filing_ids=[f.id for f in peers],
                                expected_tax=float(expected), filed_tax=float(filed),
                                status='待补税源事实' if not complete else '候选合计一致' if abs(expected-filed) < CENT else '候选差异待解释',
                                basis='同税目、同纳税人及同起止期间申报合计，对比系统已登记且书立日在期间内的合同候选税额；未登记合同、订单、减免或更正可能影响结果。期间重叠或事实不全不作一致结论。'))
    return dict(version='2026.12.8-contract-stamp-1', contracts=rows, filing_comparisons=comparisons,
                sources=[dict(title='印花税法第五至九条、第十五条及税目税率表', document_id='law_6ea4a9c0c0a7'),
                         dict(title='2022年第14号公告：税源登记、所属期和申报', document_id='law_81afc703c49e'),
                         dict(title='2023年第12号公告：六税两费优惠', document_id='law_4b93e631df2c')])
