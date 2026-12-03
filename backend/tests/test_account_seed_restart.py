"""启动只能初始化空账套，不能把用户迁移、改名、停用或删除的科目补回。"""
from datetime import date
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from app import models, init_db
from app.database import Base
from app.seed_accounts import ACCOUNTS
from app.tenant import set_current_tenant
from app.account_migration import preview, apply


@pytest.fixture
def database():
    engine=create_engine('sqlite://')
    Base.metadata.create_all(engine)
    set_current_tenant(1)
    try:
        yield engine
    finally:
        set_current_tenant(None);engine.dispose()


def chart(db, tenant=1):
    return [tuple(getattr(a,c.name) for c in models.Account.__table__.columns)
        for a in db.scalars(select(models.Account).where(models.Account.tenant_id==tenant).order_by(models.Account.id))]


def test_official_migration_then_real_startup_twice_preserves_chart_and_entries(database,monkeypatch):
    with Session(database) as db:
        init_db._seed_accounts(db)
        db.add(models.CompanyInfo(tenant_id=1,name='测试企业',accounting_standard='小企业会计准则'))
        db.commit()
        original=db.scalar(select(models.Account).where(models.Account.code=='6402'))
        original_id=original.id
        plan=preview(db,1)
        row=next(r for r in plan['rows'] if r['id']==original_id)
        assert not row['blocked'] and (row['code'],row['name'])!=('6402','其他业务支出')
        apply(db,1,plan['token'],[original_id])
        voucher=models.Voucher(tenant_id=1,voucher_no='SEED-RESTART',voucher_date=date(2026,1,1),status='posted')
        db.add(voucher);db.flush()
        db.add(models.VoucherEntry(tenant_id=1,voucher_id=voucher.id,account_id=original_id,line_no=1,debit=10))
        db.commit()
        before=chart(db)
    monkeypatch.setattr(init_db,'engine',database)
    monkeypatch.setattr(init_db,'SessionLocal',sessionmaker(bind=database))
    init_db.init_db();init_db.init_db()
    with Session(database) as db:
        assert chart(db)==before
        assert db.get(models.Account,original_id).code==row['code']
        assert db.scalar(select(models.Account.id).where(models.Account.code=='6402',models.Account.name=='其他业务支出')) is None
        assert db.scalar(select(models.VoucherEntry.account_id))==original_id


def test_partial_custom_chart_is_not_repaired_or_resurrected(database):
    with Session(database) as db:
        db.add(models.Account(tenant_id=1,code='CUSTOM-1',name='自设停用科目',category='asset',direction='debit',is_active=False))
        db.commit();before=chart(db)
        init_db._seed_accounts(db);db.commit()
        assert chart(db)==before


def test_empty_tenant_seeds_once_without_consulting_other_tenant(database):
    with Session(database) as db:
        db.add(models.Account(tenant_id=1,code='CUSTOM-1',name='一号自设',category='asset',direction='debit'))
        db.commit();before=chart(db)
        set_current_tenant(2)
        init_db._seed_accounts(db);db.commit()
        second=chart(db,2)
        assert len(second)==len(ACCOUNTS)
        init_db._seed_accounts(db);db.commit()
        assert chart(db,2)==second
        set_current_tenant(1)
        assert chart(db)==before
