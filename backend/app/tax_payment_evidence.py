"""申报税款与已过账缴款分别核对；跨期/直接费用化不按2221零额误报。"""
import re
from pathlib import Path
from datetime import date, timedelta
from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from . import models


def semantic(filing, text):
    if filing.tax_type == 'cit':
        match = re.search(r'(20\d{2})\s*Q([1-4])', filing.period or '', re.I)
        if not match: return False
        year, quarter = match.groups()
        return '所得税' in text and bool(re.search(year+r'\s*年?\s*(?:第\s*)?'+quarter+r'\s*(?:季度|季|Q)', text, re.I))
    if filing.tax_type != 'stamp' or '印花税' not in text: return False
    source = filing.note or ''
    ids = re.findall(r'[A-Za-z]{2,}(?:-[A-Za-z0-9]+){2,}', source)
    if ids: return any(ident in text for ident in ids)
    # 先核业务标的，不以同额、同日作为唯一身份依据。
    anchors = [word for word in ('服务器', '云服务器', '车辆', '汽车', '技术服务', '技术咨询', '营业账簿') if word in source]
    return bool(anchors and any(word in text for word in anchors))


def payments(db, filing, as_of):
    if filing.tax_type not in ('stamp', 'cit') or filing.taxpayer_type != 'enterprise' or not filing.period_start or not filing.period_end: return []
    start = filing.period_start - timedelta(days=31)
    end = min(as_of, max(filing.period_end, filing.filed_date or filing.period_end) + timedelta(days=366))
    out = []
    query = select(models.Voucher).where(models.Voucher.tenant_id == filing.tenant_id,
        models.Voucher.status == 'posted', models.Voucher.voucher_date.between(start, end)).options(selectinload(models.Voucher.entries), selectinload(models.Voucher.attachments))
    for voucher in db.scalars(query):
        text = ' '.join([voucher.note, *[e.summary for e in voucher.entries]])
        if not semantic(filing, text): continue
        tax = []; penalty = Decimal(0); bank = []
        for entry in voucher.entries:
            account = entry.account
            label = ' '.join([account.name, entry.sub_account, entry.summary])
            net = Decimal(entry.debit) - Decimal(entry.credit)
            if account.code in ('1001', '1002', '1012') and net < 0: bank.append((entry, -net)); continue
            if net <= 0: continue
            if any(word in label for word in ('滞纳金', '罚款', '罚金')): penalty += net; continue
            named = '印花税' in label if filing.tax_type == 'stamp' else '企业所得税' in label
            payable = account.code == '2221' or '应交税费' in account.name
            expensed = filing.tax_type == 'stamp' and ('税金及附加' in account.name or '税金及附加' in entry.sub_account)
            if named and (payable or expensed): tax.append((entry, net, '应交税费缴纳' if payable else '直接费用化缴纳'))
        if not tax: continue
        tax_total = sum((amount for _, amount, _ in tax), Decimal(0))
        specific = [(entry, amount) for entry, amount in bank if ('印花税' if filing.tax_type == 'stamp' else '所得税') in entry.summary]
        choices = specific or (bank if len(bank) == 1 and not any(e.debit > 0 and e.id not in {t.id for t,_,_ in tax} and not any(w in (e.summary+e.sub_account) for w in ('滞纳金','罚款','罚金')) for e in voucher.entries) else [])
        if len(choices) != 1: continue
        bank_entry, paid = choices[0]
        if abs(paid-tax_total-penalty) >= Decimal('.01'): continue
        kinds = {a.kind for a in voucher.attachments if a.tax_filing_id in (None, filing.id) and Path(a.stored_path).is_file()}
        if not {'receipt', 'tax_payment'} <= kinds: continue
        out.append(dict(voucher_id=voucher.id, voucher_no=voucher.voucher_no, date=str(voucher.voucher_date),
            tax_amount=float(tax_total), late_fee_amount=float(penalty), bank_amount=float(paid),
            tax_entry_ids=[entry.id for entry,_,_ in tax], bank_entry_id=bank_entry.id,
            basis='、'.join(sorted({kind for _,_,kind in tax}))+'；已过账税费分录与银行缴款及本凭证完税证明/回单勾稽，业务标的或明确季度一致；附件原文申报期间仍以回执为准'))
    return out
