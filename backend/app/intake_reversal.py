"""单张蓝票全额冲销。预览、创建及复核均从当前账套重建证据。"""
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import re

from fastapi import HTTPException
from sqlalchemy import or_, select

from . import models, schemas
from .intake_grouping import field, is_red
from .intake_models import IntakeDocument
from .intake_service import validation_warnings


def _require(condition, message):
    if not condition:
        raise HTTPException(409, message)


def _amount(doc, key):
    try:
        value = Decimal(field(doc, key))
        if value.is_finite():
            return value
    except InvalidOperation:
        pass
    raise HTTPException(409, "原票与红票都须有明确金额和税额")


def reversal_plan(db, red, draft_id=None):
    from .intake_guard import _verify_documents

    _require(red.document_type == "invoice" and is_red(red) and not red.expense_claim_id
             and red.voucher_id == draft_id, "请选择尚未归属的红字发票")
    tenant = red.tenant_id
    number, current = field(red, "original_invoice_no"), field(red, "invoice_no")
    _require(all(re.fullmatch(r"[0-9]{8}|[0-9]{20}", n) for n in (current, number))
             and number != current, "红票须载明本票与原蓝票号码")
    docs = db.scalars(select(IntakeDocument).where(
        IntakeDocument.tenant_id == tenant, IntakeDocument.document_type == "invoice",
        IntakeDocument.voucher_id.is_not(None))).all()
    matches = [d for d in docs if field(d, "invoice_no") == number]
    _require(len(matches) == 1, "未找到唯一的已关联蓝票，请在智能收集中将原票关联原凭证")
    blue = matches[0]
    _require(not is_red(blue) and sum(d.voucher_id == blue.voucher_id for d in docs) == 1,
             "仅支持单张蓝票对应一张凭证")
    code = field(red, "original_invoice_code")
    _require((len(number) == 20 and not code) or (code and code == field(blue, "invoice_code")),
             "原蓝票代码缺失或不符")
    company_id = db.scalar(select(models.CompanyInfo.tax_number).where(models.CompanyInfo.tenant_id == tenant))
    identities = []
    for key in ("buyer_tax_id", "seller_tax_id"):
        identity = field(red, key)
        _require(identity and identity == field(blue, key), "红蓝票购销双方税号缺失或不一致")
        identities.append(identity)
    _require(identities.count(company_id) == 1, "发票主体与本账套不符")
    for doc in (blue, red):
        _require(not validation_warnings(doc.extracted_fields), "票面字段冲突或金额校验未通过")
        _verify_documents(db, [doc])
    origin = db.scalar(select(models.Voucher).where(
        models.Voucher.tenant_id == tenant, models.Voucher.id == blue.voucher_id).with_for_update())
    _require(origin and origin.status == "posted" and origin.total_debit > 0, "原凭证须已过账且金额为正")
    system_settlement = db.scalar(select(models.VoucherLink.id).where(
        models.VoucherLink.tenant_id == tenant,
        models.VoucherLink.note.in_(("智能分次核销", "智能收集整笔核销")),
        or_(models.VoucherLink.source_id == origin.id, models.VoucherLink.target_id == origin.id)))
    _require(not system_settlement, "原凭证已有系统核销，请核对原结算和退款，不可直接整笔冲销")
    links = db.scalars(select(models.VoucherLink).where(
        models.VoucherLink.tenant_id == tenant, models.VoucherLink.relation_type == "reversal",
        or_(models.VoucherLink.source_id == origin.id, models.VoucherLink.target_id == origin.id))).all()
    _require((not links if draft_id is None else len(links) == 1 and links[0].source_id == draft_id
              and links[0].target_id == origin.id), "冲销关联已变化或原凭证已有冲销")
    _require(not any("进项" in (e.sub_account or "") or e.account.code == "2221"
                     for e in origin.entries),
             "原凭证含税费分录，请核对红字确认单、申报及进项转出，不能直接反向复制")
    gross, tax = _amount(blue, "total_amount"), _amount(blue, "tax_amount")
    _require(gross == origin.total_debit == origin.total_credit == -_amount(red, "total_amount")
             and 0 <= tax <= gross and tax == -_amount(red, "tax_amount")
             and sum(e.debit for e in origin.entries) == sum(e.credit for e in origin.entries) == gross
             and all(e.debit >= 0 and e.credit >= 0 for e in origin.entries),
             "金额或税额不完全相反，部分红冲或复合业务须人工处理")
    try:
        issued = date.fromisoformat(field(red, "issued_on"))
        blue_date = date.fromisoformat(field(blue, "issued_on"))
    except ValueError:
        raise HTTPException(409, "请核对红蓝票开票日期")
    _require(issued >= max(blue_date, origin.voucher_date), "红票日期早于原票或原凭证")
    payload = schemas.VoucherCreate(
        voucher_date=issued, status="draft", note="红票全额冲销 " + origin.voucher_no,
        customer_id=origin.customer_id, required_attachment_kinds=["invoice"],
        entries=[dict(account_id=e.account_id, sub_account=e.sub_account,
                      debit=-e.debit, credit=-e.credit, summary=("红冲 " + e.summary)[:200])
                 for e in origin.entries])
    token = hashlib.sha256(
        f"{origin.id}:{origin.voucher_date}:{red.sha256}:{blue.sha256}:{payload.model_dump_json()}".encode()
    ).hexdigest()
    return origin, payload, token


def verify_reversal(db, voucher, documents, payload):
    source = payload or voucher
    links = db.scalars(select(models.VoucherLink).where(
        models.VoucherLink.tenant_id == voucher.tenant_id, models.VoucherLink.source_id == voucher.id,
        models.VoucherLink.relation_type == "reversal")).all()
    if not (any(link.note == "智能收集全额红冲" for link in links)
            or voucher.note.startswith("红票全额冲销 ") or source.note.startswith("红票全额冲销 ")):
        return None
    invoices = [d for d in documents if d.document_type == "invoice"]
    _require(len(invoices) == len(links) == 1, "红票或原凭证关联已变化")
    origin, expected, token = reversal_plan(db, invoices[0], voucher.id)

    def lines(entries):
        return [(e.account_id, e.sub_account, e.debit, e.credit) for e in entries]

    _require(lines(source.entries) == lines(expected.entries) and source.customer_id == origin.customer_id
             and source.voucher_date >= expected.voucher_date, "冲销分录、往来或记账日期与原业务不符")
    return token
