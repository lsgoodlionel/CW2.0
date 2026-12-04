from datetime import date
from decimal import Decimal
from io import BytesIO
import pytest
from fastapi import HTTPException
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app import models
from app.database import Base
from app.tenant import set_current_tenant
from app.sector_reports import build_sector_report, catalog, sector_workbook


def test_sector_catalog_has_bank_securities_and_new_insurance_rows():
    bank=catalog('bank');securities=catalog('securities');insurance=catalog('insurance')
    assert '发放贷款和垫款' in bank['asset'] and '发放贷款和垫款' not in securities['asset']
    assert '代理买卖证券款' in securities['liability'] and '代理买卖证券款' not in bank['liability']
    assert '保险合同负债' in insurance['liability'] and '保险服务收入' in insurance['income']
    assert '已赚保费' not in insurance['income'] and '未到期责任准备金' not in insurance['liability']


@pytest.mark.parametrize('industry,standard,year',[('商贸','企业会计准则',2026),('银行','小企业会计准则',2026),('保险','企业会计准则',2022),('银行','企业会计准则',2027)])
def test_sector_requires_explicit_company_identity_and_verified_format(industry,standard,year):
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(models.CompanyInfo(tenant_id=1,industry=industry,accounting_standard=standard));db.commit()
            with pytest.raises(HTTPException):build_sector_report(db,year)
    finally:set_current_tenant(None);engine.dispose()


def test_real_posted_ledger_renumbering_credit_loss_unknowns_and_tenant_boundary():
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(models.CompanyInfo(tenant_id=1,name='合成银行',industry='银行',accounting_standard='企业会计准则'))
            accounts={}
            for i,(name,category) in enumerate([('发放贷款和垫款','asset'),('贷款损失准备','asset'),('吸收存款','liability'),('实收资本','equity'),('未知专用科目','asset')]):
                a=models.Account(tenant_id=1,code=f'RENUMBER{i}',name=name,category=category,direction='debit');db.add(a);db.flush();accounts[name]=a
            def post(no,day,left,right,amount,tenant=1,status='posted'):
                v=models.Voucher(tenant_id=tenant,voucher_no=no,voucher_date=day,status=status,total_debit=amount,total_credit=amount);db.add(v);db.flush()
                for n,side in [(left,'debit'),(right,'credit')]:db.add(models.VoucherEntry(tenant_id=tenant,voucher_id=v.id,account_id=accounts[n].id,line_no=1 if side=='debit' else 2,**{side:amount}))
            post('opening',date(2025,12,31),'发放贷款和垫款','实收资本',100)
            post('loan',date(2026,1,1),'发放贷款和垫款','吸收存款',1000)
            post('ecl',date(2026,12,1),'未知专用科目','贷款损失准备',50)
            post('draft',date(2026,12,1),'发放贷款和垫款','吸收存款',999,status='draft')
            post('other',date(2026,12,1),'发放贷款和垫款','吸收存款',888,tenant=2)
            db.commit();result=build_sector_report(db,2026)
            loans=next(r for r in result['sheets'][0]['rows'] if r['item']=='发放贷款和垫款')
            assert Decimal(loans['current'])==1050 and Decimal(loans['previous'])==100
            assert {x['voucher_no'] for x in loans['sources']}=={'opening','loan','ecl'}
            assert result['unmapped_accounts'][0]['account_name']=='未知专用科目'
            missing=next(r for r in result['sheets'][0]['rows'] if r['item']=='存放同业款项')
            assert missing['current'] is None and missing['status']=='no_account'
            assert result['sheets'][2]['rows'][0]['current'] is None
            assert not result['filing_ready'] and not result['complete']
            assert load_workbook(BytesIO(sector_workbook(result))).sheetnames==['适用范围','资产负债表','利润表','现金流量表','所有者权益变动表','待核对']
            with pytest.raises(HTTPException):build_sector_report(db,2026,'insurance')
    finally:set_current_tenant(None);engine.dispose()


def test_insurance_reinsurance_recoveries_reduce_expenses_not_revenue():
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(models.CompanyInfo(tenant_id=1,name='合成保险',industry='保险',accounting_standard='企业会计准则'))
            accounts={}
            for i,(name,category) in enumerate([('银行存款','asset'),('保险服务收入','profit'),('保险合同赔付和费用','profit'),('摊回保险服务费用','profit')]):
                a=models.Account(tenant_id=1,code=f'X{i}',name=name,category=category,direction='debit');db.add(a);db.flush();accounts[name]=a
            for no,left,right,value in [('income','银行存款','保险服务收入',1000),('expense','保险合同赔付和费用','银行存款',600),('recover','银行存款','摊回保险服务费用',100)]:
                v=models.Voucher(tenant_id=1,voucher_no=no,voucher_date=date(2026,1,1),status='posted',total_debit=value,total_credit=value);db.add(v);db.flush()
                db.add_all([models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=accounts[left].id,line_no=1,debit=value),models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=accounts[right].id,line_no=2,credit=value)])
            db.commit();result=build_sector_report(db,2026)
            income={r['item']:r['current'] for r in result['sheets'][1]['rows']}
            assert Decimal(income['保险服务收入'])==1000 and Decimal(income['摊回保险服务费用'])==100
            assert Decimal(income['营业利润（已映射部分）'])==500
            assert next(r for r in result['sheets'][0]['rows'] if r['item']=='保险合同负债')['current'] is None
    finally:set_current_tenant(None);engine.dispose()


def test_financial_main_statement_catalog_and_equity_axes_are_present():
    from app.sector_reports import EQUITY_MOVEMENTS,EQUITY_COLUMNS
    assert len(EQUITY_MOVEMENTS)==25 and len(EQUITY_COLUMNS)==11
    for sector in ('bank','securities','insurance'):
        table=catalog(sector)
        assert len(table['asset'])>=19 and len(table['liability'])>=18 and len(table['cash'])==6
