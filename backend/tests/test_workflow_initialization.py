"""实走启动/租户开通入口，禁止旧种子抢先生成不同于目录的费用流程。"""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from app import models,init_db,workflow_presets as presets
from app.tenant import set_current_tenant
from app.tenant_provision import provision_tenant
from tests.test_payments import ledger,keys


def snapshot(db):
    # Core仅供合成测试比对所有租户原始字段，包括停用行与步骤，不依赖展示DTO。
    return {table.name:{r['id']:dict(r) for r in db.execute(select(table)).mappings()}
            for table in (models.WorkflowDefinition.__table__,models.WorkflowStep.__table__)}


def initialize(ledger,monkeypatch,entry):
    db,t,u,engine=ledger;set_current_tenant(t.id)
    if entry=='provision':provision_tenant(db,t.id)
    elif entry=='startup':
        monkeypatch.setattr(init_db,'engine',engine)
        monkeypatch.setattr(init_db,'SessionLocal',sessionmaker(bind=engine))
        init_db.init_db();db.expire_all()
    else:init_db._seed_workflow(db)
    set_current_tenant(t.id)


def assert_canonical_expenses(db):
    for kind in ('expense','expense_apply'):
        _,name,steps,_=next(x for x in presets.CATALOG if x[0]==kind)
        definition=db.scalars(select(models.WorkflowDefinition).where(models.WorkflowDefinition.biz_type==kind)).one()
        assert definition.note==presets.MARKER and definition.name==name+'（系统预设）'
        assert definition.is_active
        assert [(s.step_no,s.name,s.approver_type,s.approver_employee_id) for s in definition.steps]==[(i,title,role,None) for i,(title,role) in enumerate(steps,1)]


@pytest.mark.parametrize('entry',['seed','provision','startup'])
def test_new_initialization_matches_catalog_and_repeated_startup_is_idempotent(ledger,monkeypatch,entry):
    db,t,u,e=ledger
    initialize(ledger,monkeypatch,entry);assert_canonical_expenses(db)
    assert len(list(db.scalars(select(models.WorkflowDefinition))))==7
    original=snapshot(db)
    initialize(ledger,monkeypatch,entry)
    initialize(ledger,monkeypatch,'startup')
    assert snapshot(db)==original


@pytest.mark.parametrize('kind',['expense','expense_apply'])
@pytest.mark.parametrize('active',[True,False])
@pytest.mark.parametrize('legacy',[False,True])
def test_existing_custom_or_legacy_expense_rows_are_never_rewritten(ledger,monkeypatch,kind,active,legacy):
    db,t,u,e=ledger;set_current_tenant(t.id)
    note='系统预置,可在审批流程页修改审批人与步骤' if legacy else '企业人工维护的独立授权'
    definition=models.WorkflowDefinition(name='合成企业自定流程',biz_type=kind,is_active=active,note=note)
    definition.steps=[models.WorkflowStep(step_no=1,name='既有独立审核',approver_type='any')]
    db.add(definition);db.commit();old=snapshot(db)
    initialize(ledger,monkeypatch,'provision')
    initialize(ledger,monkeypatch,'startup')
    after=snapshot(db)
    for table,rows in old.items():
        for identity,fields in rows.items():assert after[table][identity]==fields
    assert len(list(db.scalars(select(models.WorkflowDefinition).where(models.WorkflowDefinition.biz_type==kind))))==1
    sibling='expense_apply' if kind=='expense' else 'expense'
    created=db.scalars(select(models.WorkflowDefinition).where(models.WorkflowDefinition.biz_type==sibling)).one()
    assert created.note==presets.MARKER
    assert [(s.name,s.approver_type) for s in created.steps]==next(x[2] for x in presets.CATALOG if x[0]==sibling)
    initialize(ledger,monkeypatch,'startup');assert snapshot(db)==after


def test_empty_disabled_custom_definition_is_not_treated_as_a_missing_type(ledger,monkeypatch):
    db,t,u,e=ledger;set_current_tenant(t.id)
    d=models.WorkflowDefinition(name='企业停用且清空报销步骤',biz_type='expense',note='manual',is_active=False)
    db.add(d);db.commit();initialize(ledger,monkeypatch,'startup');db.refresh(d)
    assert d.steps==[] and not d.is_active and d.note=='manual'
    assert len(list(db.scalars(select(models.WorkflowDefinition).where(models.WorkflowDefinition.biz_type=='expense'))))==1


def test_missing_expense_is_repaired_per_tenant_without_copying_other_tenant_steps(ledger,monkeypatch):
    db,t,u,e=ledger;set_current_tenant(t.id);init_db._seed_workflow(db)
    original=snapshot(db)
    other=models.Tenant(name='合成第二企业',code='seed-consistency-second');db.add(other);db.commit()
    set_current_tenant(other.id)
    custom=models.WorkflowDefinition(name='第二企业停用申请',biz_type='expense_apply',note='manual-second',is_active=False)
    custom.steps=[models.WorkflowStep(step_no=1,name='第二企业自定步骤',approver_type='any')]
    db.add(custom);db.commit();before=snapshot(db)
    initialize(ledger,monkeypatch,'startup');after=snapshot(db)
    for table,rows in before.items():
        for identity,fields in rows.items():assert after[table][identity]==fields
    set_current_tenant(other.id)
    repaired=db.scalars(select(models.WorkflowDefinition).where(models.WorkflowDefinition.biz_type=='expense')).one()
    assert repaired.tenant_id==other.id and repaired.note==presets.MARKER
    assert [s.approver_type for s in repaired.steps]==['department_head','finance']
    final=snapshot(db);initialize(ledger,monkeypatch,'startup');assert snapshot(db)==final


def test_existing_inflight_custom_approval_and_assignments_survive_restart(ledger,monkeypatch):
    db,t,u,e=ledger;set_current_tenant(t.id)
    employee=models.Employee(employee_no='WF-KEEP',name='合成原审核人',status='active',position='管理授权')
    db.add(employee);db.flush()
    d=models.WorkflowDefinition(name='既有报销授权',biz_type='expense',note='manual',is_active=True)
    d.steps=[models.WorkflowStep(step_no=1,name='既有指定人',approver_type='employee',approver_employee_id=employee.id)]
    db.add(d);db.flush()
    inst=models.WorkflowInstance(definition_id=d.id,biz_type='expense',biz_id=37,title='合成在途报销',applicant_employee_id=employee.id,status='pending',current_step_no=1)
    db.add(inst);db.flush()
    task=models.WorkflowTask(instance_id=inst.id,step_no=1,approver_employee_id=employee.id,result='pending')
    db.add(task);db.commit()
    tables=(models.WorkflowDefinition.__table__,models.WorkflowStep.__table__,models.WorkflowInstance.__table__,models.WorkflowTask.__table__)
    before={x.name:[dict(r) for r in db.execute(select(x)).mappings()] for x in tables}
    initialize(ledger,monkeypatch,'startup')
    for table in tables:
        after={r['id']:dict(r) for r in db.execute(select(table)).mappings()}
        for row in before[table.name]:assert after[row['id']]==row
