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


def test_definition_groups_keep_history_disabled_custom_and_exact_system_copies(ledger):
    from app.routers.workflow import list_definitions
    db,t,u,e=ledger;set_current_tenant(t.id);presets.ensure_defaults(db);db.commit()
    original=db.scalar(select(models.WorkflowDefinition).where(models.WorkflowDefinition.biz_type=='tax'))
    duplicate=models.WorkflowDefinition(name='同规则不同名',biz_type='tax',note=original.note,is_active=True,
        steps=[models.WorkflowStep(step_no=1,name=original.steps[0].name,approver_type='finance')])
    custom=models.WorkflowDefinition(name=original.name,biz_type='tax',note='企业自定义',is_active=False)
    record=models.WorkflowDefinition(name='交易接口凭证来源核对',biz_type='transaction_review',is_active=True)
    db.add_all([duplicate,custom,record]);db.flush()
    instance=models.WorkflowInstance(definition_id=record.id,biz_type='transaction_review',biz_id=123,status='approved',title='合成历史')
    db.add(instance);db.commit()
    result={r.id:r for r in list_definitions(None,db)}
    assert result[duplicate.id].redundant_system_of==original.id
    assert result[custom.id].source_label=='企业自定义/历史流程' and not result[custom.id].redundant_system_of
    assert result[record.id].source_label=='按单来源核对记录' and result[record.id].instance_ids==[instance.id]
    for _ in range(2):assert presets.ensure_defaults(db)==0
    assert not custom.is_active and record.is_active and instance.status=='approved'


def test_exact_definition_references_use_fk_not_equal_instance_numbers(ledger):
    from app.routers.workflow import list_definitions,list_instances
    from fastapi import HTTPException
    import pytest
    db,t,u,e=ledger;set_current_tenant(t.id)
    first=models.WorkflowDefinition(name='同名核对',biz_type='transaction_review',is_active=False)
    second=models.WorkflowDefinition(name='同名核对',biz_type='transaction_review',is_active=True)
    db.add_all([first,second]);db.flush()
    one=models.WorkflowInstance(definition_id=second.id,biz_type='transaction_review',biz_id=321,status='approved',title='合成')
    two=models.WorkflowInstance(definition_id=first.id,biz_type='transaction_review',biz_id=654,status='pending',title='合成')
    db.add_all([one,two]);db.commit()
    rows={r.id:r for r in list_definitions(None,db)}
    assert rows[first.id].instance_ids==[two.id] and rows[second.id].instance_ids==[one.id]
    assert rows[first.id].pending_instances==1
    exact=list_instances(db=db,definition_id=first.id)
    assert [(i.id,i.definition_id,i.biz_id) for i in exact]==[(two.id,first.id,654)]
    other=models.Tenant(name='另一合成企业',code='fk-other');db.add(other);db.commit()
    set_current_tenant(other.id)
    with pytest.raises(HTTPException):list_instances(db=db,definition_id=first.id)
    set_current_tenant(t.id)
