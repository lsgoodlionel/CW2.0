from datetime import date
from decimal import Decimal
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from app import models,reports_cn
from app.database import Base
from app.tenant import set_current_tenant
from app.seed_accounts import ACCOUNTS
from app.account_migration import preview,apply
from app.financial_references import account_catalog
from app.financial_rules import FinancialRule,compare_standard_accounts


@pytest.fixture
def ledger():
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            db.add(models.CompanyInfo(tenant_id=1,accounting_standard='小企业会计准则',tax_number='TEST'))
            db.commit();yield db
    finally:set_current_tenant(None);engine.dispose()


def account(db,code,name,category='asset',direction='debit'):
    a=models.Account(tenant_id=1,code=code,name=name,category=category,direction=direction)
    db.add(a);db.flush();return a


def safe_ids(plan):
    return [r['id'] for r in plan['rows'] if not r['blocked'] and not r['subaccount_blocked']]


def test_full_small_chart_with_used_dependencies_keeps_reports_tax_and_foreign_keys(ledger):
    db=ledger
    db.add_all(models.Account(tenant_id=1,code=c,name=n,category=k,direction=d) for c,n,k,d in ACCOUNTS);db.flush()
    chart={a.code:a for a in db.scalars(select(models.Account))}
    revenue=chart['6001'];prod=chart['5001'];capital=chart['4001']
    detail=models.SubAccount(tenant_id=1,account_id=revenue.id,code='600101',name='服务收入')
    custom=models.SubAccount(tenant_id=1,account_id=prod.id,code='OWN-DETAIL',name='直接材料')
    v=models.Voucher(tenant_id=1,voucher_no='MIG-COMPLETE',voucher_date=date(2026,1,10),status='posted',total_debit=350,total_credit=350)
    db.add_all([detail,custom,v]);db.flush()
    db.add_all([models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=chart['1002'].id,line_no=1,debit=300),
        models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=revenue.id,sub_account_id=detail.id,sub_account=detail.name,line_no=2,credit=200),
        models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=prod.id,line_no=3,debit=50),
        models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=chart['1001'].id,line_no=4,credit=150)])
    rule=FinancialRule(tenant_id=1,name='已审服务',version=1,status='approved',company_tax_id='TEST',role='seller',event='service_fulfilled',signal='技术服务',rationale='测试',lines=[dict(account_code='6001')])
    db.add(rule);db.commit()
    from app.tax_report import _total_assets,_vat_sales_12m
    from app.ledgers import _opening_balance
    end=date(2026,12,31);before=reports_cn._movement(db,None,end)
    totals=(_total_assets(db,end),_vat_sales_12m(db,end));opening=_opening_balance(db,'6001',end)
    entries=[(e.id,e.account_id,e.sub_account_id,e.debit,e.credit,e.summary) for e in v.entries]
    plan=preview(db,1);assert any(r['id']<0 for r in plan['rows'])
    assert next(r for r in plan['rows'] if r['id']==revenue.id)['depends_on']==[prod.id]
    with pytest.raises(HTTPException):apply(db,1,plan['token'],[revenue.id],True)
    result=apply(db,1,plan['token'],safe_ids(plan),True)
    assert result['created'] and revenue.code=='5001' and prod.code=='4001' and capital.code=='3001'
    assert detail.code=='500101' and custom.code=='OWN-DETAIL'
    assert [(e.id,e.account_id,e.sub_account_id,e.debit,e.credit,e.summary) for e in v.entries]==entries
    assert reports_cn._movement(db,None,end)==before
    assert (_total_assets(db,end),_vat_sales_12m(db,end))==totals
    assert _opening_balance(db,'5001',end)==opening
    assert rule.lines[0]['account_code']=='5001'
    assert {r['status'] for r in compare_standard_accounts(db=db)['accounts']}=={'一致'}
    assert not preview(db,1)['rows']


def test_unused_known_legacy_collision_is_preserved_not_overwritten(ledger):
    db=ledger;old=account(db,'2401','预计负债','liability','credit');db.commit()
    plan=preview(db,1);move=next(r for r in plan['rows'] if r['id']==old.id)
    assert move['preserved_legacy'] and move['name']=='预计负债'
    result=apply(db,1,plan['token'],[old.id,-2401],True)
    official=db.scalar(select(models.Account).where(models.Account.code=='2401'))
    assert official.id!=old.id and official.name=='递延收益'
    assert old.code.startswith('LEGACY') and old.name=='预计负债'
    assert result['created'][0]['id']==official.id


@pytest.mark.parametrize('reference',['voucher','subaccount','expense','rule'])
def test_legacy_with_any_business_reference_cannot_release_occupied_code(ledger,reference):
    db=ledger;old=account(db,'2401','预计负债','liability','credit')
    if reference=='voucher':
        v=models.Voucher(tenant_id=1,voucher_no='USED',voucher_date=date(2026,1,1));db.add(v);db.flush()
        db.add(models.VoucherEntry(tenant_id=1,voucher_id=v.id,account_id=old.id,line_no=1,credit=1))
    elif reference=='subaccount':db.add(models.SubAccount(tenant_id=1,account_id=old.id,code='240101',name='既有明细'))
    elif reference=='expense':
        claim=models.ExpenseClaim(tenant_id=1,claim_no='E-1');db.add(claim);db.flush()
        db.add(models.ExpenseItem(tenant_id=1,claim_id=claim.id,account_id=old.id,amount=1))
    else:db.add(FinancialRule(tenant_id=1,name='引用',version=1,signal='技术服务',role='seller',event='service_fulfilled',rationale='测试',lines=[dict(account_code='2401')]))
    db.commit();plan=preview(db,1)
    assert next(r for r in plan['rows'] if r['id']==-2401)['blocked']
    assert not any(r.get('preserved_legacy') for r in plan['rows'])
    with pytest.raises(HTTPException):apply(db,1,plan['token'],[-2401],True)
    assert old.code=='2401' and old.name=='预计负债'


def test_detail_code_collision_can_preserve_old_code_and_stale_detail_rejected(ledger):
    db=ledger;a=account(db,'6602','管理费用','profit','debit');b=account(db,'1002','银行存款')
    x=models.SubAccount(tenant_id=1,account_id=a.id,code='660201',name='办公费')
    db.add_all([x,models.SubAccount(tenant_id=1,account_id=b.id,code='560201',name='保留自设编号')]);db.commit()
    plan=preview(db,1);row=next(r for r in plan['rows'] if r['id']==a.id)
    assert row['subaccount_blocked'] and not row['blocked']
    with pytest.raises(HTTPException):apply(db,1,plan['token'],[a.id],True)
    apply(db,1,plan['token'],[a.id],False)
    assert a.code=='5602' and x.code=='660201' and x.account_id==a.id
    plan=preview(db,1);x.name='修改后办公明细';db.commit()
    with pytest.raises(HTTPException):apply(db,1,plan['token'],[-1121],False)


def test_current_tax_name_is_not_reverted_and_financial_catalog_is_not_activated(ledger):
    db=ledger
    for standard in ('small','enterprise'):
        assert any(r['name']=='税金及附加' and r['original_name']=='营业税金及附加' for r in account_catalog(standard)['accounts'])
    company=db.query(models.CompanyInfo).one();company.accounting_standard='企业会计准则';db.commit()
    plan=preview(db,1)
    loan=next(r for r in plan['rows'] if r['name']=='贷款')
    assert not loan['blocked'] and not loan['is_active']
    assert next(r for r in plan['rows'] if r['name']=='清算资金往来')['blocked']
