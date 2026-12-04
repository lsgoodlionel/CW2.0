"""只用本机缓存镜像、临时数据库验证真实PostgreSQL迁移，不连接现有账套。"""
import os
from datetime import date
import pytest
from sqlalchemy.orm import Session
from app import models,reports_cn
from app.database import Base
from app.seed_accounts import ACCOUNTS
from app.account_migration import preview,apply
from app.tenant import set_current_tenant
from tests.test_settlement_operations_more import _isolated_engine


@pytest.mark.skipif(os.getenv('CW_ACCOUNT_MIGRATION_TEST_PG')!='1',reason='显式开启本机缓存PostgreSQL专项')
def test_postgres_add_move_dependencies_and_detail_codes_keep_amounts(tmp_path):
    with _isolated_engine(tmp_path,True) as engine:
        Base.metadata.create_all(engine);set_current_tenant(1)
        try:
            with Session(engine) as db:
                db.add(models.CompanyInfo(tenant_id=1,accounting_standard='小企业会计准则'))
                db.add_all(models.Account(tenant_id=1,code=c,name=n,category=k,direction=d) for c,n,k,d in ACCOUNTS)
                db.flush();chart={a.code:a for a in db.query(models.Account)}
                detail=models.SubAccount(tenant_id=1,account_id=chart['6602'].id,code='660201',name='办公费')
                v=models.Voucher(tenant_id=1,voucher_no='PG-MIG',voucher_date=date(2026,1,1),status='posted',total_debit=100,total_credit=100)
                db.add_all([detail,v]);db.flush()
                db.add_all([models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=chart['6602'].id,sub_account_id=detail.id,sub_account='办公费',line_no=1,debit=100),
                    models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=chart['1002'].id,line_no=2,credit=100)])
                db.commit();before=reports_cn._movement(db,None,date(2026,12,31))
                ids=[(e.id,e.account_id,e.sub_account_id,e.debit,e.credit) for e in v.entries]
                plan=preview(db,1)
                result=apply(db,1,plan['token'],[r['id'] for r in plan['rows'] if not r['blocked'] and not r['subaccount_blocked']],True)
                assert result['created'] and detail.code=='560201'
                assert reports_cn._movement(db,None,date(2026,12,31))==before
                assert [(e.id,e.account_id,e.sub_account_id,e.debit,e.credit) for e in v.entries]==ids
                assert not preview(db,1)['rows']
        finally:set_current_tenant(None)
