from datetime import date
from decimal import Decimal
from sqlalchemy import select
from app import models
from app.enterprise_reports import _period
from tests.test_report_disclosures import ledger


def test_contract_balances_are_reclassified_per_contract_without_netting_unrelated_contracts(ledger):
    db,_=ledger;accounts={a.name:a for a in db.scalars(select(models.Account))}
    for code,name in [('CX','合同结算'),('CY','合同履约成本')]:
        row=models.Account(tenant_id=1,code=code,name=name,category='asset',direction='debit');db.add(row);db.flush();accounts[name]=row
    def post(left,right,amount,detail):
        v=models.Voucher(tenant_id=1,voucher_no='CONTRACT-'+detail,voucher_date=date(2025,6,1),status='posted',total_debit=amount,total_credit=amount)
        db.add(v);db.flush()
        for index,name in enumerate([left,right]):db.add(models.VoucherEntry(tenant_id=1,voucher_id=v.id,line_no=index+1,
            account_id=accounts[name].id,sub_account=detail,debit=amount if index==0 else 0,credit=amount if index else 0))
    post('合同结算','主营业务收入',200,'合同A');post('银行存款','合同结算',80,'合同B')
    post('合同履约成本','银行存款',100,'合同A');db.commit()
    issues=set();result=_period(db,1,date(2025,12,31),issues)
    assert result[1]['合同资产']==200 and result[1]['合同负债']==80
    assert result[1]['存货']==100
    assert any('回收周期待核对' in x for x in issues)
    assert not any('未分配科目' in x for x in issues)
    assert result[5]['期末资产与负债权益差额']==0
    assert result[5]['权益变动与净利润及其他权益变动差额']==0
    assert result[5]['现金变动与已分类现金流差额']==-20
    assert any('现金流待分类' in x for x in issues)
