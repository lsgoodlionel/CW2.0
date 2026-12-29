"""自动交易凭证统一更正：业务页面只读批准版，原始账务不可覆盖。"""
from datetime import datetime
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import models, schemas, voucher_revision as revision
from app.routers import vouchers, workflow
from tests.test_voucher_corrections import posted
from tests.test_transaction_review_workflow import assigned
from tests.test_transaction_connections import connected
from tests.test_payments import ledger, keys


@pytest.fixture(autouse=True)
def accounting_date(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 21, tzinfo=tz)
    monkeypatch.setattr(revision, 'datetime', Clock)


def approve(db, actor, request):
    value = request.counterparty_change
    return workflow._act(request.tasks[0].id, True, '审核合成分录与实际会计日期', db, actor,
                         confirmed_correction=True, correction_fingerprint=value['fingerprint'])


def test_revision_changes_summary_only_in_business_view(assigned):
    db, _, actor, _, _, _, _, original = assigned
    posted(assigned)
    old_note = original.note
    target = schemas.VoucherCreate.model_validate({**revision.snapshot(original), 'note':'已核对合成最新摘要'})
    request = revision.submit(db, original, actor, target, '核实业务事实后更正摘要')
    db.commit()
    assert vouchers.get_voucher(original.id, db).note == old_note
    with pytest.raises(HTTPException, match='已有待处理'):
        revision.submit(db, original, actor, target, '不得重复提交相同凭证')
    db.rollback()
    assert approve(db, actor, request).status == 'approved'
    assert original.note == old_note and original.status == 'posted'
    assert vouchers.get_voucher(original.id, db).note == target.note
    result = vouchers.list_vouchers(keyword=target.note, page=1, page_size=20, db=db)
    assert result.total == 1 and result.items[0].id == original.id
    assert db.query(models.Voucher).count() == 1


def test_accounting_revision_books_red_and_blue_and_only_lists_latest_origin(assigned):
    db, _, actor, _, conn, _, _, original = assigned
    posted(assigned)
    data = revision.snapshot(original)
    expense = models.Account(code='6611', name='合成修正科目', category='profit', direction='debit')
    db.add(expense)
    db.commit()
    data['entries'] = [dict(entry, account_id=expense.id, sub_account='')
                       if entry['account_id'] != conn.settings_json['funds_account_id'] else entry
                       for entry in data['entries']]
    data['note'] = '合成已修正会计科目'
    request = revision.submit(db, original, actor, schemas.VoucherCreate.model_validate(data), '核对合成交易的会计科目')
    db.commit()
    assert request.counterparty_change['accounting'] is True
    with pytest.raises(HTTPException, match='勾选'):
        workflow._act(request.tasks[0].id, True, '没有明确确认本次处理', db, actor)
    db.rollback()
    result = approve(db, actor, request)
    assert result.status == 'approved'
    latest = vouchers.get_voucher(original.id, db)
    assert latest.voucher_no == original.voucher_no and latest.note == data['note']
    assert expense.id in {entry.account_id for entry in latest.entries}
    assert expense.id not in {entry.account_id for entry in original.entries}
    ledgers = db.scalars(select(models.Voucher).where(models.Voucher.status == 'posted')).all()
    assert len(ledgers) == 3
    assert sum(v.total_debit for v in ledgers) == original.total_debit
    assert len(result.counterparty_change['accounting_voucher_numbers']) == 2
    visible = vouchers.list_vouchers(account_id=expense.id, page=1, page_size=20, db=db)
    assert [item.id for item in visible.items] == [original.id]


def test_revision_replaces_attachment_display_and_roundtrips_references(assigned):
    import io
    import json
    import zipfile
    from app.routers import data_io
    from app.transaction_service import ensure_postable

    db, _, actor, _, _, _, _, original = assigned
    posted(assigned)
    old_ids = [attachment.id for attachment in original.attachments]
    document = revision.stage(db, original, actor, kind='other', filename='辅助更正说明.txt',
                              mime='text/plain', content=b'synthetic attachment')
    target = schemas.VoucherCreate.model_validate(revision.snapshot(original))
    request = revision.submit(db, original, actor, target, '保留原件并更新附件显示', [], [document.id])
    db.commit()
    assert set(a.id for a in vouchers.get_voucher(original.id, db).attachments) == set(old_ids)
    approve(db, actor, request)
    display = vouchers.get_voucher(original.id, db)
    assert [item.original_name for item in display.attachments] == ['辅助更正说明.txt']
    assert set(old_ids) <= {a.id for a in original.attachments}
    assert document.state == 'attached'
    ensure_postable(db, original)
    with zipfile.ZipFile(io.BytesIO(data_io.build_backup_zip(db))) as archive:
        payload = json.loads(archive.read('data.json'))
        assert payload['version'] == 52
        data_io._restore(db, archive, payload)
    db.expire_all()
    restored = db.scalar(select(models.WorkflowInstance).where(models.WorkflowInstance.biz_type == revision.KIND))
    current = vouchers.get_voucher(restored.biz_id, db)
    assert [item.original_name for item in current.attachments] == ['辅助更正说明.txt']
    assert restored.counterparty_change['visible_attachment_ids'] == [current.attachments[0].id]
    assert len(restored.counterparty_change['previous_attachment_ids']) == len(old_ids)


def test_removed_unsubmitted_evidence_does_not_change_voucher_or_review(assigned):
    db, _, actor, _, _, _, _, original = assigned
    posted(assigned)
    original_ids = [att.id for att in original.attachments]
    doc = revision.stage(db, original, actor, kind='other', filename='未提交草稿.txt',
                         mime='text/plain', content=b'synthetic')
    assert revision.list_staged(db, original.id, actor.id)[0]['id'] == doc.id
    revision.discard_staged(db, original, actor, doc.id)
    db.commit()
    assert not revision.list_staged(db, original.id, actor.id)
    assert [att.id for att in original.attachments] == original_ids


def test_manual_voucher_requires_approval_and_revises_the_original(assigned, monkeypatch):
    from app.auth_svc import make_token
    from app.transaction_router import router as transactions
    from tests.test_payments import http_app

    db, tenant, actor, engine, _, _, _, example = assigned
    client = http_app((db, tenant, actor, engine), monkeypatch)
    client.app.include_router(vouchers.router)
    client.app.include_router(transactions)
    client.app.include_router(workflow.router)
    headers = {'Authorization': 'Bearer ' + make_token(actor.id, tenant.id)}
    payload = {**revision.snapshot(example), 'voucher_no': '合成手工-01', 'note': '手工凭证'}
    created = client.post('/api/vouchers', json=payload, headers=headers)
    assert created.status_code == 201, created.text
    assert created.json()['status'] == 'draft'
    url = f"/api/vouchers/{created.json()['id']}"
    assert client.put(url, json=payload, headers=headers).status_code == 409
    submitted = client.post(url + '/submit', headers=headers)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()['status'] == 'draft'
    assert client.put(url, json={**payload, 'status': 'draft'}, headers=headers).status_code == 409
    instance = db.get(models.WorkflowInstance, submitted.json()['workflow_instance_id'])
    workflow._act(instance.tasks[0].id, True, '入账前已审合成凭证', db, actor)
    assert client.get(url, headers=headers).json()['status'] == 'posted'
    assert client.delete(url, headers=headers).status_code == 409

    payload['note'] = '更正后的手工凭证'
    for entry in payload['entries']:
        for side in ('debit', 'credit'):
            entry[side] = str(Decimal(entry[side]) * 2)
    result = client.post(url + '/revision', json={'target': payload, 'reason': '合成更正原凭证摘要及金额'}, headers=headers)
    assert result.status_code == 201, result.text
    assert client.get(url, headers=headers).json()['note'] == '手工凭证'
    instance = db.get(models.WorkflowInstance, result.json()['instance_id'])
    approve(db, actor, instance)
    detail = client.get(url, headers=headers).json()
    assert detail['note'] == payload['note'] and detail['voucher_no'] == payload['voucher_no']
    original = db.get(models.Voucher, detail['id'])
    assert original.note == '手工凭证'
    assert Decimal(detail['total_debit']) == original.total_debit * 2
    assert len(instance.counterparty_change['accounting_voucher_numbers']) == 2


def test_bank_receipt_override_takes_effect_after_revision_approval(assigned):
    from app.voucher_attachments import count_missing_attachment_vouchers
    db, _, actor, _, _, _, _, original = assigned
    posted(assigned)
    original.entries[0].account.code = '1002'
    original.required_attachment_kinds = 'receipt'
    db.commit()

    detail = vouchers.get_voucher(original.id, db)
    assert detail.configured_required_attachment_kinds == detail.required_attachment_kinds == ['receipt']
    target = schemas.VoucherCreate.model_validate({
        **revision.snapshot(original), 'required_attachment_kinds': [], 'bank_receipt_waived': True,
    })
    request = revision.submit(db, original, actor, target, '取消重复手工登记的回单要求')
    db.commit()
    assert request.counterparty_change['changed'] == ['required_attachment_kinds', 'bank_receipt_waived']
    assert vouchers.get_voucher(original.id, db).missing_attachment_kinds == ['receipt']
    assert not request.counterparty_change['accounting']
    assert approve(db, actor, request).status == 'approved'
    latest = vouchers.get_voucher(original.id, db)
    assert latest.configured_required_attachment_kinds == []
    assert latest.bank_receipt_waived and latest.bank_transaction
    assert latest.required_attachment_kinds == latest.missing_attachment_kinds == []
    assert count_missing_attachment_vouchers(db) == 0
    assert vouchers.list_vouchers(missing_attachments=True, page=1, page_size=20, db=db).total == 0
    assert original.required_attachment_kinds == 'receipt'
    assert db.query(models.Voucher).count() == 1
    with pytest.raises(HTTPException, match='请先修改'):
        revision.plan(db, original, target, '没有修改任何手工附件要求')
    restore = target.model_copy(update={'bank_receipt_waived': False, 'required_attachment_kinds': ['invoice']})
    require_receipt = revision.submit(db, original, actor, restore, '重新要求提供本次银行回单')
    db.commit()
    assert approve(db, actor, require_receipt).status == 'approved'
    assert vouchers.get_voucher(original.id, db).missing_attachment_kinds == ['invoice', 'receipt']
    assert count_missing_attachment_vouchers(db) == 1
    assert vouchers.list_vouchers(missing_attachments=True, page=1, page_size=20, db=db).total == 1


def test_draft_waiver_survives_save_and_an_update_without_the_new_field(assigned):
    from app.intake_guard import _verify_bank_receipt

    db, _, _, _, _, _, _, draft = assigned
    draft.entries[0].account.code = '1002'
    db.commit()
    data = {**revision.snapshot(draft), 'status': 'draft'}
    assert vouchers.get_voucher(draft.id, db).missing_attachment_kinds
    with pytest.raises(HTTPException, match='付款回单'):
        _verify_bank_receipt(db, draft)

    waived = schemas.VoucherCreate.model_validate({**data, 'bank_receipt_waived': True})
    saved = vouchers.update_voucher(draft.id, waived, db)
    assert saved.bank_receipt_waived and 'receipt' not in saved.missing_attachment_kinds
    _verify_bank_receipt(db, draft)

    legacy_edit = schemas.VoucherCreate.model_validate({**data, 'note': '仅修改凭证摘要'})
    assert vouchers.update_voucher(draft.id, legacy_edit, db).bank_receipt_waived

    restore = schemas.VoucherCreate.model_validate({**data, 'required_attachment_kinds': ['receipt']})
    saved = vouchers.update_voucher(draft.id, restore, db)
    assert not saved.bank_receipt_waived and saved.missing_attachment_kinds == ['receipt']
