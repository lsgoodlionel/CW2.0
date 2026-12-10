"""v34税目持久化和旧备份兼容，使用隔离业务库。"""
import io,json,zipfile
import pytest
from sqlalchemy import select
from app import models,schemas
from app.routers import data_io
from app.routers.tax import _validate_filing
from tests.test_reporting_reference_backup import source,db,payload_from,packed

@pytest.mark.parametrize('legacy',[False,True])
def test_tax_item_restore_preserves_scope_or_defaults_legacy(source,legacy):
    source.add(models.TaxFiling(tax_type='stamp',tax_item='营业账簿',taxpayer_type='enterprise',period='2026',tax_amount='.14',paid_amount=0,status='pending',note='SYN'))
    source.commit();payload=payload_from(source);assert payload['version']==43
    assert payload['tax_filings'][0]['tax_item']=='营业账簿'
    if legacy:
        payload['version']=33
        for row in payload['tax_filings']:row.pop('tax_item')
    with zipfile.ZipFile(io.BytesIO(packed(payload))) as archive:data_io._restore(source,archive,payload)
    row=source.scalar(select(models.TaxFiling))
    assert row.tax_item==('' if legacy else '营业账簿')
    assert str(row.tax_amount)=='0.14'

def test_tax_item_validator_rejects_invented_statutory_service_item():
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as caught:
        _validate_filing(schemas.TaxFilingIn(tax_type='stamp',tax_item='服务合同',period='2026'))
    assert caught.value.status_code==400
    _validate_filing(schemas.TaxFilingIn(tax_type='stamp',tax_item='营业账簿',period='2026'))

def test_additive_tax_item_migration_is_idempotent_and_preserves_old_values():
    from sqlalchemy import create_engine,text
    from app.init_db import _migrate
    engine=create_engine('sqlite:///:memory:')
    with engine.begin() as connection:
        connection.execute(text('CREATE TABLE tax_filings (id INTEGER PRIMARY KEY, tenant_id INTEGER, tax_type VARCHAR(20), tax_amount NUMERIC)'))
        connection.execute(text("INSERT INTO tax_filings VALUES (1,1,'stamp',0.14)"))
    _migrate(engine);_migrate(engine)
    with engine.connect() as connection:
        assert connection.execute(text('SELECT id,tenant_id,tax_type,tax_amount,tax_item FROM tax_filings')).one()==(1,1,'stamp',0.14,'')
    engine.dispose()
