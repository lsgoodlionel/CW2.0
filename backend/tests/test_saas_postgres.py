"""仅本地缓存PostgreSQL临时容器；覆盖SQLite无法发现的默认租户序列。"""
import os
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import init_db, models
from app.database import Base
from app.tenant import set_current_tenant
from tests.test_settlement_operations_more import _isolated_engine


@pytest.mark.skipif(os.getenv('CW_SAAS_TEST_PG') != '1', reason='显式开启缓存PostgreSQL SaaS专项')
def test_fresh_default_tenant_sequence_advanced_only_when_behind(tmp_path):
    with _isolated_engine(tmp_path, True) as engine:
        Base.metadata.create_all(engine);set_current_tenant(None)
        with Session(engine) as db:
            init_db._seed_tenant(db)
            assert db.get(models.Tenant,1)
            second=models.Tenant(name='SYN-SECOND',code='syn-second',status='active')
            db.add(second);db.commit()
            assert second.id==2
            db.execute(text("SELECT setval(pg_get_serial_sequence('tenants','id'),100,true)"));db.commit()
            init_db._seed_tenant(db)
            third=models.Tenant(name='SYN-THIRD',code='syn-third',status='active')
            db.add(third);db.commit()
            assert third.id==101
