"""原凭证更正。业务视图读最新版本，记账与原件仍保留历史。"""
from datetime import date, datetime
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select

from . import auth_svc, models, schemas
from .tenant import tenant_get
from .voucher_attachments import bank_receipt_waived, dump_required_attachment_kinds, parse_required_attachment_kinds

KIND = 'voucher_revision'
REVERSAL = 'revision_reversal'
REPLACEMENT = 'revision_replacement'
STAGED_FILE = 'voucher_revision_file'
ACCOUNTING_LINKS = (REVERSAL, REPLACEMENT)


def originals_query(voucher_id):
    return select(models.WorkflowInstance).where(
        models.WorkflowInstance.biz_id == voucher_id,
        models.WorkflowInstance.biz_type == KIND, models.WorkflowInstance.status == 'approved',
    )


def approved_packet():
    return originals_query(models.Voucher.id).with_only_columns(
        models.WorkflowInstance.counterparty_change,
    ).order_by(models.WorkflowInstance.id.desc()).correlate(models.Voucher).limit(1).scalar_subquery()


def is_accounting_revision():
    return select(models.VoucherLink.id).where(
        models.VoucherLink.source_id == models.Voucher.id,
        models.VoucherLink.relation_type.in_(ACCOUNTING_LINKS)).exists()


def latest(db, voucher_id):
    return db.scalar(originals_query(voucher_id).order_by(models.WorkflowInstance.id.desc()).limit(1))


def internal(db, voucher_id):
    return db.scalar(select(models.VoucherLink.id).where(
        models.VoucherLink.source_id == voucher_id,
        models.VoucherLink.relation_type.in_(ACCOUNTING_LINKS),
    ).limit(1)) is not None


def source(db, voucher):
    from .transaction_review import sources
    from .transaction_subscription import evidence_document
    return sources(db, voucher), evidence_document(db, voucher)


def snapshot(voucher):
    return dict(voucher_no=voucher.voucher_no, voucher_date=voucher.voucher_date.isoformat(),
        note=voucher.note, customer_id=voucher.customer_id, status='posted',
        required_attachment_kinds=parse_required_attachment_kinds(voucher.required_attachment_kinds),
        **({'bank_receipt_waived': True} if bank_receipt_waived(voucher.required_attachment_kinds) else {}),
        entries=[dict(account_id=e.account_id, sub_account=e.sub_account, summary=e.summary,
                      debit=str(e.debit), credit=str(e.credit)) for e in voucher.entries])


def effective(db, voucher):
    revision = latest(db, voucher.id)
    return revision.counterparty_change['after'] if revision else snapshot(voucher)



def source_fingerprint(voucher, before, physical_id):
    from .transaction_service import digest
    attachments = []
    for attachment in sorted(voucher.attachments, key=lambda item: item.id):
        path = Path(attachment.stored_path)
        if not path.is_file():
            raise HTTPException(409, '原凭证附件缺失，请恢复资料后再更正')
        attachments.append((attachment.id, attachment.kind, digest(path.read_bytes())))
    return digest([snapshot(voucher), attachments, before, physical_id])


def staged_file(db, voucher, file_id):
    from .transaction_models import TransactionDocument
    row = tenant_get(db, TransactionDocument, file_id)
    if not row or row.kind != STAGED_FILE or row.business_ref != str(voucher.id) or row.state != 'staged':
        raise HTTPException(404, '更正补充资料不存在或已处理')
    return row


def stage(db, voucher, actor, *, kind, filename, mime, content):
    from .transaction_models import TransactionDocument
    from .transaction_service import digest, lock
    from .transaction_parsing import MAX_FILE
    if len(content) > MAX_FILE:
        raise HTTPException(413, '单份更正资料不能超过8MB')
    if not auth_svc.user_has(actor, 'voucher', 'edit'):
        raise HTTPException(403, '需要凭证编辑权限')
    lock(db)
    voucher = locked_original(db, voucher.id)
    if not voucher:
        raise HTTPException(404, '凭证不存在')
    if voucher.status != 'posted' or internal(db, voucher.id):
        raise HTTPException(409, '仅可从已入账的原凭证补充更正资料')
    rows, monthly = source(db, voucher)
    if not rows and not monthly:
        raise HTTPException(409, '手工凭证当前仅支持更正既有附件的显示范围')
    count = db.scalar(select(func.count()).select_from(TransactionDocument).where(
        TransactionDocument.tenant_id == voucher.tenant_id, TransactionDocument.kind == STAGED_FILE,
        TransactionDocument.business_ref == str(voucher.id), TransactionDocument.state == 'staged',
        TransactionDocument.verification['actor_id'].as_integer() == actor.id,
    ))
    if count >= 20:
        raise HTTPException(409, '本凭证暂存资料已达上限，请先提交或移除不需要的资料')
    row = TransactionDocument(tenant_id=voucher.tenant_id, connection_id=rows[0].connection_id if rows else monthly.connection_id,
        kind=STAGED_FILE, period=voucher.voucher_date.isoformat(), request_key=uuid4().hex, business_ref=str(voucher.id),
        state='staged', content=content, sha256=digest(content), filename=Path(filename).name[:200] or '更正资料',
        mime_type=mime[:100], verification={'actor_id': actor.id, 'kind':kind}, message='更正资料待提交及审批；原凭证未变更')
    db.add(row)
    db.flush()
    return row




def list_staged(db, voucher_id, actor_id):
    from .transaction_models import TransactionDocument
    submitted = {
        item['id'] for instance in db.scalars(select(models.WorkflowInstance).where(
            models.WorkflowInstance.biz_id == voucher_id, models.WorkflowInstance.biz_type == KIND,
            models.WorkflowInstance.status == 'pending',
        )) for item in instance.counterparty_change.get('staged_files', [])
    }
    rows = db.execute(select(TransactionDocument.id, TransactionDocument.filename).where(
        TransactionDocument.kind == STAGED_FILE, TransactionDocument.business_ref == str(voucher_id),
        TransactionDocument.state == 'staged', TransactionDocument.verification['actor_id'].as_integer() == actor_id,
    ).order_by(TransactionDocument.created_at)).all()
    return [dict(id=file_id, filename=name) for file_id, name in rows if file_id not in submitted]


def discard_staged(db, voucher, actor, file_id):
    from .transaction_service import lock
    lock(db)
    voucher = locked_original(db, voucher.id)
    if not voucher:
        raise HTTPException(404, '凭证不存在')
    row = staged_file(db, voucher, file_id)
    if row.verification.get('actor_id') != actor.id or not auth_svc.user_has(actor, 'voucher', 'edit'):
        raise HTTPException(403, '仅上传人可以移除自己的未提交资料')
    active = db.scalars(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_id == voucher.id,
        models.WorkflowInstance.biz_type == KIND, models.WorkflowInstance.status == 'pending'))
    if any(any(item['id'] == file_id for item in inst.counterparty_change.get('staged_files', [])) for inst in active):
        raise HTTPException(409, '资料已随更正申请提交，请在审批中心撤销后处理')
    db.delete(row)


def evidence_view(db, voucher, prior, attachment_ids, staged_file_ids, actor_id):
    from .transaction_service import digest
    owned = {a.id:a for a in voucher.attachments}
    before = prior.get('visible_attachment_ids', sorted(owned)) if prior else sorted(owned)
    after = sorted(set(attachment_ids)) if attachment_ids is not None else before
    if any(aid not in owned for aid in after):
        raise HTTPException(422, '凭证附件引用不属于当前原凭证')
    files = []
    for file_id in dict.fromkeys(staged_file_ids):
        row = staged_file(db, voucher, file_id)
        if row.verification.get('actor_id') != actor_id or digest(row.content) != row.sha256:
            raise HTTPException(409, '补充资料权限或内容已变化')
        files.append({'id':row.id, 'filename':row.filename, 'sha256':row.sha256})
    return dict(previous_attachment_ids=before, visible_attachment_ids=after,
        attachment_labels={str(aid):a.original_name for aid,a in owned.items()}, staged_files=files)


def entry_key(entry):
    return (entry['account_id'], entry['sub_account'], Decimal(entry['debit']), Decimal(entry['credit']))


def validate(db, voucher, proposed):
    if proposed.voucher_no != voucher.voucher_no:
        raise HTTPException(422, '更正沿用原凭证字号')
    if len(proposed.note) > 200 or len(proposed.entries) > 200:
        raise HTTPException(422, '摘要或分录超出凭证支持范围')
    if abs(sum(e.debit for e in proposed.entries)) >= Decimal('10000000000000000'):
        raise HTTPException(422, '分录合计超出凭证金额范围')
    if proposed.customer_id is not None:
        party = tenant_get(db, models.Customer, proposed.customer_id)
        if not party or not party.is_active:
            raise HTTPException(422, '请选择本企业有效的往来单位')
    for entry in proposed.entries:
        account = tenant_get(db, models.Account, entry.account_id)
        if (not account or not account.is_active or len(entry.summary) > 200 or len(entry.sub_account) > 100
            or any(value != value.quantize(Decimal('.01')) or abs(value) >= Decimal('10000000000000000')
                   for value in (entry.debit, entry.credit))):
            raise HTTPException(422, '分录需要本企业启用科目及有效的摘要、明细和金额')


def plan(db, voucher, proposed, reason, attachment_ids=None, staged_file_ids=(), actor_id=None):
    from . import transaction_service as transaction, transaction_subscription
    from .voucher_corrections import has_adjustment

    if not voucher or voucher.status != 'posted' or internal(db, voucher.id):
        raise HTTPException(409, '仅可从已入账的原凭证发起此审批')
    transactions, monthly = source(db, voucher)
    validate(db, voucher, proposed)
    prior = latest(db, voucher.id)
    previous = prior.counterparty_change if prior else None
    before = previous['after'] if previous else snapshot(voucher)
    waived = proposed.bank_receipt_waived if 'bank_receipt_waived' in proposed.model_fields_set else before.get('bank_receipt_waived', False)
    after = proposed.model_copy(update={'status': 'posted',
        'bank_receipt_waived': waived and 'receipt' not in proposed.required_attachment_kinds}).model_dump(mode='json')
    # Normalize decimal representation so a formatting change never produces a second voucher.
    for entry in after['entries']:
        for side in ('debit', 'credit'):
            entry[side] = format(Decimal(entry[side]).quantize(Decimal('.01')), '.2f')
    before = schemas.VoucherCreate.model_validate(before).model_dump(mode='json')
    for entry in before['entries']:
        for side in ('debit', 'credit'):
            entry[side] = format(Decimal(entry[side]).quantize(Decimal('.01')), '.2f')
    changed = [key for key in ('voucher_date', 'note', 'customer_id', 'required_attachment_kinds', 'bank_receipt_waived', 'entries')
               if before[key] != after[key]]
    evidences = evidence_view(db, voucher, previous, attachment_ids, staged_file_ids, actor_id)
    if evidences['staged_files'] or evidences['previous_attachment_ids'] != evidences['visible_attachment_ids']:
        changed.append('attachments')
    if not changed:
        raise HTTPException(422, '请先修改需要更正的内容')
    today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
    accounting = (before['voucher_date'] != after['voucher_date'] or
                  sorted(map(entry_key, before['entries'])) != sorted(map(entry_key, after['entries'])))
    if proposed.voucher_date > today:
        raise HTTPException(422, '更正后的日期不能晚于今天')
    if accounting:
        if any(day.year != today.year for day in (voucher.voucher_date, proposed.voucher_date)):
            raise HTTPException(409, '跨年度差错请由财务确定专门的更正分录及归期，系统不会套用本年度红蓝处理')
        if monthly:
            transaction_subscription.checked(db, voucher, monthly, proposed, revalidating=True)
        elif transactions:
            # Provider transaction amount, originals and linked accounting evidence remain authoritative.
            transaction.fingerprint(db, voucher, proposed)
        if not previous and has_adjustment(db, voucher.id):
            raise HTTPException(409, '原凭证已有调整，先核实前次调整和余额，防止重复冲销')
    source_stamp = source_fingerprint(voucher, before, previous['book_voucher_id'] if previous else voucher.id)
    account_ids = {e['account_id'] for part in (before, after) for e in part['entries']}
    accounts = list(db.scalars(select(models.Account).where(models.Account.id.in_(account_ids))))
    labels = {str(a.id):f'{a.code} {a.name}' for a in accounts}
    codes = {str(a.id):a.code for a in accounts}
    parties = []
    for part in (before, after):
        item = tenant_get(db, models.Customer, part['customer_id']) if part['customer_id'] else None
        parties.append(item.name if item else '未填写')
    return dict(before=before, after=after, reason=reason.strip(), changed=changed,
        accounting=accounting, has_transaction_source=bool(transactions or monthly), fingerprint=source_stamp, previous=prior.id if prior else None,
        account_labels=labels, account_codes=codes, party_labels=parties,
        book_voucher_id=previous['book_voucher_id'] if previous else voucher.id,
        attachment_uploader=actor_id, **evidences)


def definition(db, value):
    from .voucher_approval import definition
    highest = max(abs(sum(Decimal(e['debit']) for e in value[key]['entries'])) for key in ('before', 'after'))
    return definition(db, SimpleNamespace(total_debit=highest))


def locked_original(db, voucher_id):
    return db.scalar(select(models.Voucher).where(models.Voucher.id == voucher_id)
        .with_for_update().execution_options(populate_existing=True))


def submit(db, voucher, actor, proposed, reason, attachment_ids=None, staged_file_ids=()):
    from . import workflow_svc
    from .transaction_review import employee_for
    from .transaction_service import lock

    if not auth_svc.user_has(actor, 'voucher', 'edit'):
        raise HTTPException(403, '需要凭证编辑权限')
    lock(db)
    voucher = locked_original(db, voucher.id)
    if not voucher:
        raise HTTPException(404, '凭证不存在')
    from .voucher_corrections import COUNTERPARTY_CHANGE
    pending = db.scalar(select(models.WorkflowInstance.id).where(
        models.WorkflowInstance.biz_id == voucher.id, models.WorkflowInstance.status == 'pending',
        models.WorkflowInstance.biz_type.in_((KIND, COUNTERPARTY_CHANGE)),
    ).limit(1))
    if pending is not None:
        raise HTTPException(409, '原凭证已有待处理更正，请在审批中心处理现有申请')
    adjustment = plan(db, voucher, proposed, reason, attachment_ids, staged_file_ids, actor.id)
    flow = definition(db, adjustment)
    employee = employee_for(db, actor)
    applicant = employee.id if employee else None
    if any(not workflow_svc.resolve_approver(db, step, applicant) for step in flow.steps):
        raise HTTPException(409, '请先匹配本企业的财务审核人员和其他授权岗位')
    instance = workflow_svc.create_instance(db, schemas.InstanceSubmit(
        definition_id=flow.id, biz_id=voucher.id, biz_type=KIND,
        title=f'{voucher.voucher_no} · 凭证更正', applicant_employee_id=applicant,
    ), flow)
    instance.counterparty_change = adjustment
    db.flush()
    return instance


def _book(db, original, number_date, data, relation, *, negate=False):
    from .routers.vouchers import _next_voucher_no
    from .subaccounts_svc import get_or_create
    marker = '更正冲销' if negate else '更正补记'
    sign = -1 if negate else 1
    entries = [models.VoucherEntry(line_no=i, account_id=e['account_id'], summary=e['summary'],
        sub_account=e['sub_account'], debit=sign * Decimal(e['debit']), credit=sign * Decimal(e['credit']))
        for i, e in enumerate(data['entries'], start=1)]
    for entry in entries:
        sub = get_or_create(db, entry.account_id, entry.sub_account)
        entry.sub_account_id = sub.id if sub else None
    book = models.Voucher(tenant_id=original.tenant_id, voucher_no=_next_voucher_no(db, number_date),
        voucher_date=number_date, note=f'{marker} {original.voucher_no}：{data["note"]}'[:200],
        customer_id=data['customer_id'], status='posted',
        required_attachment_kinds=dump_required_attachment_kinds(data['required_attachment_kinds'], waived=data.get('bank_receipt_waived', False)),
        total_debit=sum(e.debit for e in entries), total_credit=sum(e.credit for e in entries), entries=entries)
    db.add(book)
    db.flush()
    db.add(models.VoucherLink(source_id=book.id, target_id=original.id, relation_type=relation, note=marker))
    db.flush()
    return book



def _attach_approved(db, original, value):
    from . import attach_svc
    from .transaction_service import digest
    row_ids = list(value.get('visible_attachment_ids', []))
    labels = dict(value.get('attachment_labels', {}))
    staged = []
    for item in value.get('staged_files', []):
        row = staged_file(db, original, item['id'])
        if (row.verification.get('actor_id') != value['attachment_uploader']
            or row.sha256 != item['sha256'] or digest(row.content) != row.sha256):
            raise HTTPException(409, '补充资料内容已变化，请重新上传审核')
        staged.append(row)
    for row in staged:
        path = attach_svc.store_bytes(str(original.id), row.filename, row.content)
        db.info.setdefault('voucher_revision_new_files', []).append(path)
        path.chmod(0o600)
        # Preserve the original attachment ID/name in history. No original file gets unlinked.
        attachment = attach_svc.make_attachment(kind=row.verification['kind'], original_name=row.filename,
            stored_path=path, mime_type=row.mime_type, size_bytes=len(row.content), voucher_id=original.id)
        db.add(attachment)
        db.flush()
        row_ids.append(attachment.id)
        labels[str(attachment.id)] = row.filename
        row.state = 'attached'
        row.message = '补充更正资料已随审批生效'
        row.content = b''
    return {**value, 'visible_attachment_ids':row_ids, 'attachment_labels':labels}


def apply(db, instance, actor):
    from . import transaction_service as transaction

    value = instance.counterparty_change
    # Select the previous approved revision, not the current uncommitted approval.
    previous = db.scalar(originals_query(instance.biz_id).where(models.WorkflowInstance.id != instance.id)
        .order_by(models.WorkflowInstance.id.desc()).limit(1))
    db.scalar(select(models.Tenant.id).where(models.Tenant.id == instance.tenant_id).with_for_update())
    original = locked_original(db, instance.biz_id)
    if not original or original.status != 'posted' or value['previous'] != (previous.id if previous else None):
        raise HTTPException(409, '原凭证或更正版本已变化，请重新申请')
    physical_id = previous.counterparty_change['book_voucher_id'] if previous else original.id
    if source_fingerprint(original, value['before'], physical_id) != value['fingerprint']:
        raise HTTPException(409, '凭证分录或附件已变化，请重新申请')
    target = schemas.VoucherCreate.model_validate(value['after'])
    validate(db, original, target)
    if value['accounting']:
        from .voucher_corrections import has_adjustment
        if not previous and has_adjustment(db, original.id):
            raise HTTPException(409, '原凭证在审批期间已有其他调整，请重新核对')
        rows, monthly = source(db, original)
        if monthly:
            from .transaction_subscription import checked
            checked(db, original, monthly, target, revalidating=True)
        elif rows:
            transaction.fingerprint(db, original, target)
        elif value.get('has_transaction_source', True):
            raise HTTPException(409, '交易来源已变化，请重新核对')
        physical = tenant_get(db, models.Voucher, physical_id)
        today = datetime.now(ZoneInfo('Asia/Shanghai')).date()
        if not physical or any(day.year != today.year for day in (original.voucher_date, target.voucher_date, physical.voucher_date)):
            raise HTTPException(409, '入账期间已变化，请重新核定差错处理方法')
        reversal = _book(db, original, today, snapshot(physical), REVERSAL, negate=True)
        replacement = _book(db, original, date.fromisoformat(value['after']['voucher_date']), value['after'], REPLACEMENT)
        reversal.workflow_instance_id = instance.id
        replacement.workflow_instance_id = instance.id
        value = {**value, 'book_voucher_id':replacement.id,
            'accounting_voucher_numbers':[reversal.voucher_no, replacement.voucher_no]}
    source_rows, _ = source(db, original)
    prior_stamp = None
    if value.get('staged_files') and not value['accounting'] and source_rows and all(
        row.reviewed_at and row.voucher_fingerprint for row in source_rows
    ):
        try:
            prior_stamp = transaction.fingerprint(db, original)
        except HTTPException:
            pass  # An evidence supplement cannot approve an already invalid source.
    instance.counterparty_change = _attach_approved(db, original, value)
    if prior_stamp and all(row.voucher_fingerprint == prior_stamp for row in source_rows):
        refreshed = transaction.fingerprint(db, original)
        for row in source_rows:
            row.voucher_fingerprint = refreshed
    audit = instance.counterparty_change
    fields = {key: {'改前':audit['before'][key], '改后':audit['after'][key]}
              for key in audit['changed'] if key != 'attachments'}
    if 'attachments' in audit['changed']:
        labels = audit['attachment_labels']
        fields['attachments'] = {
            '改前':[labels[str(a)] for a in audit['previous_attachment_ids']],
            '改后':[labels[str(a)] for a in audit['visible_attachment_ids']],
        }
    db.add(models.OperationLog(action_type='voucher', action='审核通过交易凭证更正', operator=actor.username,
        entity_id=str(original.id), method='POST', path=f'/api/workflow/instances/{instance.id}',
        summary=json.dumps({'凭证字号':original.voucher_no,'审批编号':instance.id,'变更':fields}, ensure_ascii=False),
        status_code=200))
