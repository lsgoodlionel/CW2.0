"""重复生命周期不堆叠租户过滤，SELECT及批量写入的边界仍保持。"""
from sqlalchemy import create_engine, event, select, update, delete
from sqlalchemy.orm import Session
from app.database import Base
from app import models
from app.tenant import install_tenant_isolation, set_current_tenant


def test_repeated_registration_keeps_bounded_criteria_and_scoped_bulk_writes():
    for _ in range(1200):install_tenant_isolation()
    engine=create_engine('sqlite://')
    Base.metadata.create_all(engine)
    statements=[]
    @event.listens_for(engine,'before_cursor_execute')
    def capture(conn,cursor,statement,parameters,context,executemany):
        if statement.lstrip().lower().startswith('select') and 'from roles' in statement.lower():
            statements.append(statement)
    try:
        set_current_tenant(None)
        with Session(engine) as db:
            db.add_all([models.Role(tenant_id=1,name='甲企业',note='original'),models.Role(tenant_id=2,name='乙企业',note='original')]);db.commit()
            set_current_tenant(1)
            assert [r.name for r in db.scalars(select(models.Role))]==['甲企业']
            assert statements and all(s.lower().split('where',1)[-1].count('tenant_id')<=2 for s in statements)
            db.execute(update(models.Role).values(note='scoped'));db.commit()
            db.execute(delete(models.Role));db.commit()
            set_current_tenant(None)
            remaining=list(db.scalars(select(models.Role)))
            assert len(remaining)==1 and remaining[0].tenant_id==2 and remaining[0].note=='original'
    finally:
        set_current_tenant(None);engine.dispose()
