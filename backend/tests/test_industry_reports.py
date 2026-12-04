"""按财政部列报/生物资产准则核对独立算定金额，不复用被测映射生成答案。"""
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
from app.enterprise_reports import workbook
from app.report_applicability import profile, require_profile
from app.routers.reports import enterprise_forms
from app.tenant import set_current_tenant


def test_agricultural_and_other_long_term_asset_net_values_and_cashflow():
    engine=create_engine('sqlite://');Base.metadata.create_all(engine);set_current_tenant(1)
    try:
        with Session(engine) as db:
            company=models.CompanyInfo(tenant_id=1,name='合成农业企业',industry='农业',accounting_standard='企业会计准则')
            db.add(company)
            names={}
            for i,(name,category) in enumerate([
                ('银行存款','asset'),('实收资本','equity'),('生产性生物资产','asset'),
                ('生产性生物资产累计折旧','asset'),('生产性生物资产减值准备','asset'),
                ('消耗性生物资产','asset'),('消耗性生物资产跌价准备','asset'),
                ('投资性房地产','asset'),('投资性房地产累计折旧','asset'),('投资性房地产减值准备','asset'),
                ('油气资产','asset'),('累计折耗','asset'),('管理费用','profit'),('资产减值损失','profit')]):
                a=models.Account(tenant_id=1,code=str(9000+i),name=name,category=category,direction='debit')
                db.add(a);db.flush();names[name]=a
            def post(day,left,right,value):
                v=models.Voucher(tenant_id=1,voucher_no=f'T-{day}-{left}',voucher_date=day,status='posted',total_debit=value,total_credit=value)
                db.add(v);db.flush()
                db.add_all([models.VoucherEntry(tenant_id=1,voucher_id=v.id,line_no=1,account_id=names[left].id,debit=value),
                            models.VoucherEntry(tenant_id=1,voucher_id=v.id,line_no=2,account_id=names[right].id,credit=value)])
                db.flush()
            post(date(2025,1,1),'银行存款','实收资本',1000000)
            for asset,value in [('生产性生物资产',100000),('消耗性生物资产',50000),('投资性房地产',200000),('油气资产',300000)]:
                post(date(2026,1,1),asset,'银行存款',value)
            for contra,value in [('生产性生物资产累计折旧',10000),('投资性房地产累计折旧',15000),('累计折耗',20000)]:
                post(date(2026,12,1),'管理费用',contra,value)
            for contra,value in [('生产性生物资产减值准备',5000),('消耗性生物资产跌价准备',3000),('投资性房地产减值准备',5000)]:
                post(date(2026,12,1),'资产减值损失',contra,value)
            db.commit();data=enterprise_forms(2026,db=db)
            def amount(sheet,item):
                return Decimal(next(r['current'] for r in data['sheets'][sheet]['rows'] if r['item']==item))
            assert amount(0,'生产性生物资产')==85000
            assert amount(0,'存货')==47000
            assert amount(0,'投资性房地产')==180000
            assert amount(0,'油气资产')==280000
            assert amount(0,'货币资金')==350000
            assert amount(0,'资产总计')==942000
            assert amount(1,'净利润')==-58000
            assert amount(2,'购建固定资产、无形资产和其他长期资产支付的现金')==600000
            assert amount(2,'购买商品、接受劳务支付的现金')==50000
            assert all(Decimal(r['current'])==0 for r in data['sheets'][4]['rows'])
            assert not data['issues']
            assert data['applicability']['industry']=='agriculture' and not data['applicability']['filing_ready']
            row=next(r for r in data['sheets'][0]['rows'] if r['item']=='生产性生物资产')
            assert len(row['source_accounts'])==3
            book=load_workbook(BytesIO(workbook(data)))
            assert book['资产负债表']['D2'].value=='来源科目'
            assert any('生物资产准则' in str(row[0]) for row in book.active.values)
    finally:set_current_tenant(None);engine.dispose()


@pytest.mark.parametrize('industry',['农业','建筑施工','物流运输','商贸','科技信息'])
def test_general_industries_have_four_statements_and_required_notes(industry):
    company=models.CompanyInfo(accounting_standard='企业会计准则',industry=industry,currency='人民币')
    result=profile(company,2026)
    assert result['usable'] and len(result['required_statements'])==5
    assert result['required_disclosures'] and result['sources']


@pytest.mark.parametrize('industry',['银行','金融业','保险','证券','finance','insurance'])
def test_special_financial_format_cannot_be_reported_as_general(industry):
    company=models.CompanyInfo(accounting_standard='企业会计准则',industry=industry,currency='人民币')
    with pytest.raises(HTTPException):require_profile(company,2026)


def test_new_presentation_standard_effective_dates_and_early_adoption_are_explicit():
    company=models.CompanyInfo(accounting_standard='企业会计准则',industry='科技信息',currency='人民币')
    assert profile(company,2026)['usable']
    assert not profile(company,2027)['usable']
    assert profile(company,2027,'nonlisted')['usable']
    assert not profile(company,2027,'cross_listed')['usable']
    assert profile(company,2028,'domestic_listed')['usable']
    assert not profile(company,2029,'domestic_listed')['usable']
    assert not profile(company,2030,'nonlisted')['usable']
    assert not profile(company,2026,'early_adopter')['usable']
