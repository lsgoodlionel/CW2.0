"""企业财务责任人与实际员工及任职关联；同名不自动授予签收权限。"""
from fastapi import HTTPException
from sqlalchemy import select
from . import models
from .financial_rules import _tenant

STAFF = ('accountant','auditor','bookkeeper','recorder')
LABELS = dict(accountant='会计主管',auditor='审核',bookkeeper='记账',recorder='录入')
TITLES = dict(accountant={'会计主管','财务主管','财务经理','财务负责人','财务总监'},
              auditor={'审核','财务审核','会计主管','财务主管','财务经理','财务负责人','财务总监'},
              bookkeeper={'记账','会计','总账会计','财务会计'},recorder={'录入','财务助理','会计助理','会计','总账会计','财务会计'})


def candidates(db):
    return db.scalars(select(models.Employee).where(models.Employee.tenant_id==_tenant(),
        models.Employee.status=='active').order_by(models.Employee.employee_no,models.Employee.id)).all()


def titles(employee):
    return {p.position.strip() for p in employee.positions if p.position.strip()} | ({employee.position.strip()} if employee.position else set())


def resolve(db, company, role):
    ident=getattr(company,role+'_employee_id')
    if not ident:
        name=(getattr(company,role) or '').strip()
        matched=db.scalars(select(models.Employee).where(models.Employee.tenant_id==_tenant(),models.Employee.name==name)).all() if name else []
        return matched[0] if len(matched)==1 and matched[0].status=='active' and titles(matched[0])&TITLES[role] else None
    employee=db.scalar(select(models.Employee).where(models.Employee.tenant_id==_tenant(),models.Employee.id==ident,
        models.Employee.status=='active'))
    return employee if employee and titles(employee) & TITLES[role] else None


def apply_staff(db, company, values):
    employees=candidates(db); by_id={e.id:e for e in employees}
    claimant=values.get('intake_claimant_employee_id')
    if claimant and claimant not in by_id:
        raise HTTPException(422,'默认报账申请人须关联本账套在职员工')
    if values.get('intake_employee_advance') and not claimant:
        raise HTTPException(422,'启用员工垫付报销草稿前，请选择默认报账申请人')
    for role in STAFF:
        name=(values.get(role) or '').strip(); ident=values.get(role+'_employee_id')
        if ident:
            employee=by_id.get(ident)
            if not employee: raise HTTPException(422,LABELS[role]+'须关联本账套在职员工')
            if not titles(employee) & TITLES[role]:raise HTTPException(422,LABELS[role]+'任职不匹配，请先在人员管理维护实际岗位')
            values[role]=employee.name
        elif name:
            matches=[e for e in employees if e.name==name and titles(e)&TITLES[role]]
            all_names=db.scalars(select(models.Employee.id).where(models.Employee.tenant_id==_tenant(),models.Employee.name==name)).all()
            if len(matches)==1 and len(all_names)==1: values[role+'_employee_id']=matches[0].id;values[role]=matches[0].name
            # 历史自由姓名继续保留，缺少唯一员工关联就不能签收。
        else: values[role+'_employee_id']=None
    return values


def options(db,company):
    employees=candidates(db)
    return dict(employees=[dict(id=e.id,name=e.name,employee_no=e.employee_no) for e in employees],roles=[dict(key=role,label=LABELS[role],employee_id=resolve(db,company,role).id if resolve(db,company,role) else None,
        matched=bool(resolve(db,company,role)),legacy_name=getattr(company,role),required_positions=sorted(TITLES[role]),
        candidates=[dict(id=e.id,name=e.name,employee_no=e.employee_no,positions=sorted(titles(e)))
                    for e in employees if titles(e)&TITLES[role]]) for role in STAFF],
        guidance='按本账套在职员工及任职匹配；同名须显式选择，离职或岗位不匹配不能签收。会计主管须绑定登录账号。')
