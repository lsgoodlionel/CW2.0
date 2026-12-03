"""记账凭证副本用于定位原账务和补件，不重复作为收入费用原件入账。"""
import re
from decimal import Decimal, InvalidOperation
from sqlalchemy import select
from . import models
from .intake_grouping import field


def journal_fields(fields,text,source):
    from .intake_service import _append_candidate, _date, _money
    lines=text.splitlines()
    if not any(re.fullmatch(r'\s*(?:记\s*账\s*凭\s*证|转\s*账\s*凭\s*证|会计凭证副本)\s*',line) for line in lines[:5]):
        return
    _append_candidate(fields,'attachment_type','记账凭证副本',source,'记账凭证副本')
    patterns={
      'reference_voucher_no':r'(?:凭证号|凭证编号)\s*[:：]\s*([^\r\n]{3,40})',
      'journal_company':r'(?:核算单位|单位名称)\s*[:：]\s*([^\r\n]{2,100})',
      'journal_date':r'凭证日期\s*[:：]\s*(20\d\d[-/年]\d{1,2}[-/月]\d{1,2}日?)',
      'journal_debit':r'借方合计\s*[:：]\s*[¥￥]?\s*([0-9,]+\.\d{2})(?!\d)',
      'journal_credit':r'贷方合计\s*[:：]\s*[¥￥]?\s*([0-9,]+\.\d{2})(?!\d)',
    }
    for key,regex in patterns.items():
        for m in re.finditer(regex,text):
            value=_date(m[1]) if key=='journal_date' else _money(m[1]) if key in ('journal_debit','journal_credit') else m[1].strip()
            if value:_append_candidate(fields,key,value,source,m[0])


def referenced_vouchers(db,tenant,docs):
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    found=set()
    for doc in docs:
        if doc.document_type!='journal_reference':continue
        if (not company or doc.warnings or any(isinstance(v,dict) and v.get('conflicts') for v in doc.extracted_fields.values())
            or field(doc,'journal_company')!=company.name):
            continue
        rows=db.scalars(select(models.Voucher).where(models.Voucher.tenant_id==tenant,
            models.Voucher.voucher_no==field(doc,'reference_voucher_no'))).all()
        if len(rows)!=1:continue
        row=rows[0]
        try:
            if (str(row.voucher_date)==field(doc,'journal_date') and row.total_debit==row.total_credit
                    and row.total_debit==Decimal(field(doc,'journal_debit'))
                    and row.total_credit==Decimal(field(doc,'journal_credit'))):found.add(row.id)
        except InvalidOperation:pass
    return found
