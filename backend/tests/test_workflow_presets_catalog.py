from sqlalchemy import select
from app import models,workflow_presets as presets
from app.tenant import set_current_tenant
from tests.test_payments import ledger,keys


def test_eight_categories_are_chinese_and_do_not_copy_per_voucher_history(ledger):
    db,t,u,e=ledger;set_current_tenant(t.id)
    assert presets.ensure_defaults(db)==7;db.commit()
    assert presets.ensure_defaults(db)==0
    catalog=presets.catalog(db);assert len(catalog)==8
    assert {x['biz_type'] for x in catalog}=={'general','expense_apply','expense','contract','tax','voucher','voucher_large','transaction_review'}
    assert all(any('\u4e00'<=ch<='\u9fff' for ch in x['name']) for x in catalog)
    assert not db.scalar(select(models.WorkflowDefinition.id).where(models.WorkflowDefinition.biz_type=='transaction_review'))


def test_disabled_custom_definition_is_not_overwritten(ledger):
    db,t,u,e=ledger;set_current_tenant(t.id)
    custom=models.WorkflowDefinition(biz_type='tax',name='企业停用的申报流程',is_active=False,note='manual')
    db.add(custom);db.commit()
    assert presets.ensure_defaults(db)==6;db.commit();db.refresh(custom)
    assert not custom.is_active and custom.note=='manual' and custom.steps==[]
