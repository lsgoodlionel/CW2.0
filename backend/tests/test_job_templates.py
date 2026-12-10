"""岗位模板仅在显式选择时落地，不能修改其他账套或覆盖同名角色。"""
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import auth_svc, models
from app.database import Base
from app.routers import users, presets
from app.tenant import get_current_tenant, install_tenant_isolation, set_current_tenant


def create_fixture_user(payload,db):
    # 创建已受邀的既有成员，岗位测试不绕过线上邮箱邀请接口。
    user=models.User(username=payload.username,password_hash=auth_svc.hash_password(payload.password),display_name=payload.display_name,employee_id=payload.employee_id,is_super_admin=False,is_active=True)
    db.add(user);db.flush()
    db.add(models.TenantMembership(user_id=user.id,tenant_id=get_current_tenant(),is_tenant_admin=False))
    users._set_roles(db,user,payload.role_ids+users._suggested_roles(db,user,payload));db.commit()
    return users._user_rows(db,[user])[0]


def update_fixture_user(user_id, payload, db):
    # 直调路由函数时显式提供已认证的本企业管理员；HTTP 中由 Depends 注入。
    admin = db.scalar(select(models.User).where(models.User.username == 'job-admin'))
    admin._is_tenant_admin = True
    return users.update_user(user_id, payload, db, actor=admin)


@pytest.fixture
def db(monkeypatch):
    install_tenant_isolation()
    previous = get_current_tenant()
    set_current_tenant(1)
    monkeypatch.setattr(users, "is_saas", lambda: True)
    monkeypatch.setattr(presets, "is_saas", lambda: True)
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            admin = models.User(username='job-admin', password_hash=auth_svc.hash_password('fixture-only'), is_active=True, is_super_admin=False)
            session.add(admin)
            session.flush()
            for tid in (1, 2):
                session.add(models.TenantMembership(user_id=admin.id, tenant_id=tid, is_tenant_admin=True))
            session.commit()
            yield session
    finally:
        engine.dispose()
        set_current_tenant(previous)


def test_jobs_require_selection_use_known_permissions_and_handle_conflict(db):
    assert auth_svc.classify_perm("GET", "/api/roles/templates") == ("user", "view")
    templates = users.role_templates()
    assert len(templates) == len({j.name for j in templates}) == 16
    for j in templates:
        assert users._permissions(j) == j.perms
        assert not any(p.startswith(("data:", "user:")) or
                       p.endswith((":*", ":direct", ":delete")) for p in j.perms)
    assert not db.scalar(select(models.Role))
    name = templates[0].name
    row = create_fixture_user(users.UserCreate(username="jobtester", password="testing1", display_name=name), db)
    assert not row["role_ids"]
    uid = row["id"]
    first = update_fixture_user(uid, users.UserUpdate(job_name=name), db)
    second = update_fixture_user(uid, users.UserUpdate(job_name=name), db)
    assert first["role_names"] == second["role_names"] == [name]
    rid = first["role_ids"][0]
    users.update_role(rid, users.RoleIn(name=name, perms=["voucher:view"]), db)
    with pytest.raises(HTTPException) as exc:
        update_fixture_user(uid, users.UserUpdate(job_name=name), db)
    assert exc.value.status_code == 409
    assert [p.perm for p in db.get(models.Role, rid).permissions] == ["voucher:view"]


def test_shared_member_can_only_change_local_roles(db):
    job = users.role_templates()[0].name
    row = create_fixture_user(users.UserCreate(username="sharedtest", password="testing2", job_name=job), db)
    uid, rid = row["id"], row["role_ids"][0]
    db.add(models.TenantMembership(user_id=uid, tenant_id=2))
    db.commit()
    db.expunge_all()
    set_current_tenant(2)
    other = update_fixture_user(uid, users.UserUpdate(role_ids=[], job_name=job), db)
    assert other["role_names"] == [job] and other["role_ids"] != [rid] and not other["profile_locked"]
    for fn in [
        lambda: users.reset_password(uid, users.ResetPwIn(new_password="testing3"), db),
        lambda: update_fixture_user(uid, users.UserUpdate(role_ids=[rid]), db),
        lambda: presets.create_preset(presets.PresetIn(role_id=rid), db),
    ]:
        with pytest.raises(HTTPException):
            fn()
    update_fixture_user(uid, users.UserUpdate(is_active=False, display_name='企业二姓名'), db)
    assert not db.scalar(select(models.TenantMembership).where(models.TenantMembership.user_id==uid, models.TenantMembership.tenant_id==2)).is_active
    assert db.get(models.User, uid).is_active
    db.expunge_all()
    set_current_tenant(1)
    local = next(r for r in users.list_users(db) if r['id']==uid)
    assert local['is_active'] and local['display_name'] != '企业二姓名'
    assert local["role_ids"] == [rid]
    set_current_tenant(None)
    with pytest.raises(HTTPException):
        users.require_workspace()


def test_department_presets_reject_foreign_references_and_nonmembers(db):
    row = create_fixture_user(users.UserCreate(username="localtest", password="testing4",
                                             job_name="财务复核"), db)
    preset = presets.create_preset(presets.PresetIn(role_id=row["role_ids"][0]), db)["id"]
    db.expunge_all()
    set_current_tenant(2)
    foreign = users.create_role(users.RoleIn(name="外部角色"), db)["id"]
    with pytest.raises(HTTPException) as exc:
        update_fixture_user(row["id"], users.UserUpdate(role_ids=[foreign]), db)
    assert exc.value.status_code == 404
    db.expunge_all()
    set_current_tenant(1)
    with pytest.raises(HTTPException):
        presets.update_preset(preset, presets.PresetIn(role_id=foreign), db)
    assert presets.list_presets(db)[0]["role_id"] == row["role_ids"][0]
    with pytest.raises(HTTPException):
        update_fixture_user(row["id"], users.UserUpdate(employee_id=999), db)
    with pytest.raises(HTTPException):
        users.create_role(users.RoleIn(name="未知权限", perms=["report:edit"]), db)


def test_original_roles_unchanged_until_explicit_edit_and_delete(db):
    from app.init_db import _seed_roles
    _seed_roles(db)
    original = users.list_roles(db)
    assert {r["name"] for r in original} == {"财务操作", "审批人", "只读查看"}
    rid = original[0]["id"]
    member = create_fixture_user(users.UserCreate(username="historical", password="testing5",
                                                role_ids=[rid]), db)
    create_fixture_user(users.UserCreate(username="added", password="testing6", job_name="合同查看"), db)
    _seed_roles(db)
    assert users.list_roles(db)[:3] == original
    assert next(r for r in users.list_users(db) if r["id"]==member["id"])["role_ids"] == [rid]
    with pytest.raises(HTTPException) as ex:
        users.delete_role(rid, db)
    assert ex.value.status_code == 409
    update_fixture_user(member["id"], users.UserUpdate(role_ids=[]), db)
    preset = presets.create_preset(presets.PresetIn(role_id=rid), db)
    with pytest.raises(HTTPException) as ex:
        users.delete_role(rid, db)
    assert ex.value.status_code == 409
    presets.delete_preset(preset["id"], db)
    for role in original:
        users.update_role(role["id"], users.RoleIn(name=role["name"] + "改", perms=role["perms"]), db)
        users.delete_role(role["id"], db)
    assert [r["name"] for r in users.list_roles(db)] == ["合同查看"]


def test_suggested_roles_are_additive_and_stale_matches_rejected(db):
    employee = models.Employee(name="样本")
    db.add(employee)
    db.flush()
    db.add(models.EmployeePosition(employee_id=employee.id, role_type="staff"))
    job_id = users.create_role(users.RoleIn(name="部门授权"), db)["id"]
    preset = presets.create_preset(presets.PresetIn(role_id=job_id, emp_role_type="staff"), db)
    row = create_fixture_user(users.UserCreate(username="stafftest", password="testing7",
                                             employee_id=employee.id, job_name="经营查看"), db)
    assert row["role_names"] == ["经营查看"]
    ids = presets.resolve(employee.id, db)["role_ids"]
    assert ids == [job_id]
    uid = row["id"]
    result = update_fixture_user(uid, users.UserUpdate(preset_role_ids=ids), db)
    assert sorted(result["role_ids"]) == sorted(ids + row["role_ids"])
    presets.delete_preset(preset["id"], db)
    with pytest.raises(HTTPException) as exc:
        update_fixture_user(uid, users.UserUpdate(preset_role_ids=ids), db)
    assert exc.value.status_code == 409


def test_enterprise_plan_uses_industry_explicit_apply_position_and_preserves_edits(db):
    from app.routers.personnel import position_options
    from app.routers import data_io
    import io, json, zipfile
    actor = models.User(username="TestAdmin", is_super_admin=True)
    db.add(models.CompanyInfo(industry="制造业", accounting_standard="企业会计准则"))
    db.commit()
    plan = presets.organization_plan(db)
    opts = {r["job"]: r for r in plan["rows"]}
    assert set(opts) == {j.name for j in users.role_templates()}
    assert opts["报销经办"]["department"] == "生产运营部"
    assert opts["税务专员"]["department"] == "税务部"
    assert not db.scalar(select(models.OrgUnit)) and not db.scalar(select(models.AuthPreset))
    payload = presets.StarterIn(revision=plan["revision"], jobs=["费用申请", "报销经办"])
    with pytest.raises(HTTPException) as exc:
        presets.apply_organization(payload, db, None)
    assert exc.value.status_code == 403
    assert presets.apply_organization(payload, db, actor)["created"] == 2
    assert len(db.scalars(select(models.OrgUnit)).all()) == 1
    unit = db.scalar(select(models.OrgUnit))
    employee = models.Employee(name="样本")
    db.add(employee); db.flush()
    assignment = models.EmployeePosition(employee_id=employee.id, org_unit_id=unit.id,
                                         role_type="staff", position="普通员工")
    db.add(assignment); db.commit()
    assert not presets.resolve(employee.id, db)["role_ids"]
    assignment.position = "费用申请"; db.commit()
    ids = presets.resolve(employee.id, db)["role_ids"]
    assert len(ids) == 1 and db.get(models.Role, ids[0]).name == "费用申请"
    assert not db.scalar(select(models.UserRole))
    assert set(position_options(db)) == {"费用申请", "报销经办"}
    target = db.scalar(select(models.AuthPreset).where(models.AuthPreset.role_id == ids[0]))
    presets.update_preset(target.id, presets.PresetIn(org_unit_id=unit.id, emp_role_type="staff",
                          position="地域专岗", role_id=ids[0]), db)
    current = presets.organization_plan(db)
    assert presets.apply_organization(presets.StarterIn(revision=current["revision"], jobs=payload.jobs),
                                      db, actor)["created"] == 0
    assert not presets.resolve(employee.id, db)["role_ids"]
    with zipfile.ZipFile(io.BytesIO(data_io.build_backup_zip(db))) as backup:
        snapshot = json.loads(backup.read("data.json"))
        assert snapshot["version"] == 41
        assert {r["position"] for r in snapshot["auth_presets"]} == {"地域专岗", "报销经办"}
        data_io._restore(db, backup, snapshot)
    assert set(position_options(db)) == {"地域专岗", "报销经办"}
    set_current_tenant(2); db.expunge_all()
    assert not presets.organization_plan(db)["configured"]
    assert not position_options(db)
    with pytest.raises(HTTPException) as exc:
        presets.apply_organization(payload, db, actor)
    assert exc.value.status_code == 409
