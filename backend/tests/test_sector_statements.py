from copy import deepcopy
from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import ValidationError
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app import models
from app.database import Base,get_db
from app.tenant import set_current_tenant,get_current_tenant
from app.sector_statements import (SectorStatementsIn,InsuranceGroup,EQ,RISK_KEYS,build_sector_statements,
    statements_workbook,template,router,workspace_validate,workspace_preview)


@pytest.fixture()
def ledger():
    engine=create_engine('sqlite://',poolclass=StaticPool,connect_args={'check_same_thread':False});Base.metadata.create_all(engine)
    old=get_current_tenant();set_current_tenant(1)
    with Session(engine) as db:
        company=models.CompanyInfo(tenant_id=1,name='合成银行',industry='银行',accounting_standard='企业会计准则')
        db.add(company);accounts={}
        for i,(name,category) in enumerate([('存放中央银行款项','asset'),('实收资本','equity'),('利息收入','profit'),('业务及管理费','profit'),('本年利润','equity')]):
            a=models.Account(tenant_id=1,code='REN-'+str(i),name=name,category=category,direction='debit');db.add(a);db.flush();accounts[name]=a
        def post(year,left,right,amount,status='posted',tenant=1):
            v=models.Voucher(tenant_id=tenant,voucher_no=f'SYN-{year}-{left}',voucher_date=date(year,1,1),status=status,total_debit=amount,total_credit=amount)
            db.add(v);db.flush()
            db.add_all([models.VoucherEntry(tenant_id=tenant,voucher_id=v.id,account_id=accounts[left].id,line_no=1,debit=amount),models.VoucherEntry(tenant_id=tenant,voucher_id=v.id,account_id=accounts[right].id,line_no=2,credit=amount)]);db.flush()
        post(2025,'存放中央银行款项','实收资本',1000)
        post(2025,'存放中央银行款项','利息收入',100);post(2025,'业务及管理费','存放中央银行款项',20)
        post(2026,'存放中央银行款项','利息收入',200);post(2026,'业务及管理费','存放中央银行款项',50)
        post(2026,'存放中央银行款项','利息收入',900,'draft');post(2026,'存放中央银行款项','利息收入',800,tenant=2)
        db.commit()
        yield db,company,post
    set_current_tenant(old);engine.dispose()


def valid_input(db):
    raw=deepcopy(template(year=2026,db=db)['example'])
    for which in ('current','comparative'):
        period=raw[which];current=which=='current';period.update(complete=True,basis='已核对合成完整账簿与年度业务')
        for fact in period['line_facts']:fact.update(complete=True,basis='已核对合成业务，本项未发生')
        period['risks']=[dict(key=k,complete=True,basis='合成风险台账与估值底稿',conclusion='已核对相关风险及披露结论') for k in sorted(RISK_KEYS)]
        period['oci']=dict(complete=True,basis='合成股权及金融工具清单已核',nonreclassifiable='0',reclassifiable='0',tax_effect='0',reclassification='0')
        period['eps']=dict(complete=True,basis='合成企业未发行适用普通股',applicable=False)
        opening={k:'0' for k in EQ}
        if current:opening.update({'实收资本（或股本）':'1000','未分配利润':'80'})
        changes=[dict(kind='net_profit',cells={'未分配利润':'150' if current else '80'},complete=True,basis='已核对合成损益表')]
        if not current:changes.append(dict(kind='capital',cells={'实收资本（或股本）':'1000'},complete=True,basis='合成投资协议和银行原件'))
        period['equity']=dict(complete=True,basis='合成两期股权及分配资料',opening=opening,changes=changes)
        lines=[dict(item='收取利息、手续费及佣金的现金',amount='200' if current else '100',complete=True,basis='合成逐笔利息现金流'),dict(item='支付给职工及为职工支付的现金',amount='50' if current else '20',complete=True,basis='合成逐笔职工现金流')]
        if not current:lines.append(dict(item='吸收投资收到的现金',amount='1000',complete=True,basis='合成资本原件'))
        period['cash']=dict(complete=True,basis='合成现金完整范围及流量明细',opening='1080' if current else '0',closing='1230' if current else '1080',fx='0',excluded_money='0',other_equivalents='0',lines=lines)
    return raw


def value(result,sheet,item,which='current'):
    return Decimal(next(r for r in result['sheets'][sheet]['rows'] if r['item']==item)[which])


def test_bank_four_statements_compute_both_periods_and_do_not_write(ledger):
    db,_,_=ledger;before=db.query(models.Voucher).count()
    result=build_sector_statements(db,SectorStatementsIn(**valid_input(db)))
    assert result['statements_ready'],result['pending']
    assert value(result,0,'资产总计')==1230 and value(result,0,'资产总计','previous')==1080
    assert value(result,1,'净利润')==150 and value(result,1,'净利润','previous')==80
    assert value(result,2,'经营活动产生的现金流量净额')==150
    assert all(Decimal(v)==0 for v in result['checks'].values())
    assert db.query(models.Voucher).count()==before and not db.new and not result['filing_ready']
    assert len(load_workbook(BytesIO(statements_workbook(result))).sheetnames)==5


def test_known_ledger_is_not_overwritten_and_missing_stays_unknown(ledger):
    db,_,_=ledger;raw=valid_input(db)
    raw['current']['line_facts'].append(dict(item='利息收入',value='1',status='confirmed',complete=True,basis='故意错误补充金额'))
    result=workspace_preview(db,raw)
    assert value(result,1,'利息收入')==200 and not result['statements_ready']
    assert any('冲突' in p for p in result['pending'])
    raw=valid_input(db);raw['current']['line_facts']=[]
    result=workspace_preview(db,raw)
    assert next(r for r in result['sheets'][0]['rows'] if r['item']=='存放同业款项')['current'] is None
    assert not result['statements_ready']


def test_cash_equity_oci_risk_and_comparative_checks(ledger):
    db,_,_=ledger;raw=valid_input(db)
    raw['current']['cash']['opening']='1';raw['current']['equity']['changes'][0]['cells']['未分配利润']='1'
    raw['current']['oci']=None;raw['comparative']['risks']=[]
    result=workspace_preview(db,raw)
    assert not result['statements_ready']
    assert any('不连续' in p for p in result['pending'])
    assert any('权益净利润' in p for p in result['pending'])
    assert any('其他综合收益' in p for p in result['pending'])
    assert any('信用风险' in p for p in result['pending'])


def test_profit_closing_does_not_erase_income_or_double_count_equity(ledger):
    db,_,post=ledger
    post(2025,'利息收入','本年利润',100);post(2025,'本年利润','业务及管理费',20);db.commit()
    result=workspace_preview(db,valid_input(db))
    assert result['statements_ready'],result['pending']
    assert value(result,1,'净利润','previous')==80 and value(result,0,'所有者权益合计')==1230


def test_strict_schema_and_tenant_company_guards(ledger):
    db,_,_=ledger;raw=valid_input(db)
    assert workspace_validate(raw)['year']==2026
    raw['current']['cash']['lines'][0]['amount']='NaN'
    with pytest.raises(ValidationError):workspace_validate(raw)
    set_current_tenant(2)
    with pytest.raises(HTTPException):workspace_preview(db,dict(year=2026,current=dict(basis='明确依据'),comparative=dict(basis='明确依据')))
    set_current_tenant(1)


def group(**updates):
    raw=dict(group_id='A',portfolio='财产险组合',kind='issued',method='GMM',basis='合成精算及合同分组底稿',complete=True,
        fulfilment_future='80',risk_adjustment='10',incurred_claims='5',reported_liability='115',
        csm_opening='30',csm_new='0',csm_interest='0',csm_future_change='0',csm_fx='0',csm_release='10',csm_closing='20',
        loss_opening='0',loss_added='0',loss_released='0',loss_closing='0')
    return dict(raw,**updates)


def test_insurance_gmm_paa_and_reinsurance_are_gross_portfolio_checks():
    from app.sector_statements import _insurance,PeriodEvidence
    pending=[]
    issued=group();other=group(group_id='B',portfolio='另一组合',fulfilment_future='-50',risk_adjustment='0',incurred_claims='0',csm_opening='0',csm_release='0',csm_closing='0',reported_liability='-50')
    facts=PeriodEvidence(basis='已核实完整合成合同范围',complete=True,insurance_scope_complete=True,insurance_groups=[issued,other])
    values,rolls=_insurance(facts,pending,'本期',{('asset','保险合同资产'):Decimal(50),('liability','保险合同负债'):Decimal(-115)})
    assert not pending and values['保险合同资产']==50 and values['保险合同负债']==115
    assert rolls[0]['csm_expected']=='20'
    paa=group(method='PAA',coverage_months=18,paa_remaining_liability='100',reported_liability='105',csm_opening='0',csm_release='0',csm_closing='0')
    facts.insurance_groups=[InsuranceGroup(**paa)];pending=[];_insurance(facts,pending,'本期',{('liability','保险合同负债'):Decimal(-105)})
    assert any('保费分配法' in p for p in pending)
    facts.insurance_groups[0].coverage_months=12;pending=[];_insurance(facts,pending,'本期',{('liability','保险合同负债'):Decimal(-105)})
    assert not pending
    issued=group(csm_opening='0',csm_release='0',csm_closing='0',reported_liability='95',loss_added='10',loss_closing='10')
    reins=group(group_id='R',kind='reinsurance',portfolio='分出组合',fulfilment_future='-30',risk_adjustment='0',incurred_claims='0',csm_opening='0',csm_release='0',csm_closing='0',reported_liability='-30',underlying_group='A',ceded_share='.5',loss_recovery='6')
    facts.insurance_groups=[InsuranceGroup(**issued),InsuranceGroup(**reins)];pending=[]
    _insurance(facts,pending,'本期',{('liability','保险合同负债'):Decimal(-95),('asset','分出再保险合同资产'):Decimal(30)})
    assert any('亏损摊回' in p for p in pending)


def test_http_permission_template_preview_and_excel(ledger):
    db,_,_=ledger;app=FastAPI();app.include_router(router);app.dependency_overrides[get_db]=lambda:db
    @app.middleware('http')
    async def user(request,call_next):
        set_current_tenant(1)
        if request.headers.get('X-Test')=='admin':request.state.user=SimpleNamespace(is_super_admin=True)
        return await call_next(request)
    with TestClient(app) as client:
        assert client.get('/api/reports/sector/statements/template?year=2026').status_code==401
        headers={'X-Test':'admin'}
        assert client.get('/api/reports/sector/statements/template?year=2026',headers=headers).json()['synthetic']
        raw=valid_input(db)
        result=client.post('/api/reports/sector/statements/preview',json=raw,headers=headers)
        assert result.status_code==200 and result.json()['statements_ready'],result.text
        export=client.post('/api/reports/sector/statements/export-excel',json=raw,headers=headers)
        assert export.status_code==200 and export.content[:2]==b'PK'


def test_securities_template_and_no_financial_license_guess(ledger):
    db,company,_=ledger;company.industry='证券';db.commit()
    data=template(year=2026,db=db)
    assert data['example']['sector']=='securities' and '代理买卖证券款' in data['catalog']['liability']
    company.industry='一般商贸';db.commit()
    with pytest.raises(HTTPException):template(year=2026,db=db)


def test_insurance_complete_four_tables_and_portfolio_gross_reconciliation(ledger):
    db,company,_=ledger;company.industry='保险';company.name='合成保险公司'
    bank=db.scalar(select(models.Account).where(models.Account.name=='存放中央银行款项',models.Account.tenant_id==1));bank.name='银行存款';db.flush()
    for code,name,category,amount in [('INS-L','保险合同负债','liability',115),('INS-A','保险合同资产','asset',50)]:
        account=models.Account(tenant_id=1,code=code,name=name,category=category,direction='credit' if category=='liability' else 'debit');db.add(account);db.flush()
        voucher=models.Voucher(tenant_id=1,voucher_no=code,voucher_date=date(2026,6,1),status='posted',total_debit=amount,total_credit=amount);db.add(voucher);db.flush()
        left,right=(bank,account) if category=='liability' else (account,bank)
        db.add_all([models.VoucherEntry(tenant_id=1,voucher_id=voucher.id,account_id=left.id,line_no=1,debit=amount),models.VoucherEntry(tenant_id=1,voucher_id=voucher.id,account_id=right.id,line_no=2,credit=amount)])
    db.commit();raw=valid_input(db)
    for period in ('current','comparative'):
        raw[period]['insurance_scope_complete']=True
        raw[period]['cash']['lines'][0]['item']='取得投资收益和利息收入收到的现金'
    raw['current']['insurance_groups']=[group(csm_opening='20',csm_release='0'),
        group(group_id='B',portfolio='另一组合',fulfilment_future='-50',risk_adjustment='0',incurred_claims='0',csm_opening='0',csm_release='0',csm_closing='0',reported_liability='-50')]
    raw['current']['cash']['closing']='1295'
    raw['current']['cash']['lines'] += [dict(item='收到签发保险合同保费取得的现金',amount='115',complete=True,basis='合成未履约保费收款'),dict(item='支付签发保险合同赔款的现金',amount='50',complete=True,basis='合成已核实组合现金支出')]
    result=workspace_preview(db,raw)
    assert result['statements_ready'],result['pending']
    assert value(result,0,'保险合同负债')==115 and value(result,0,'保险合同资产')==50
    assert value(result,0,'资产总计')==1345 and value(result,1,'净利润')==150
    raw['current']['insurance_groups'][0]['csm_release']='10'
    result=workspace_preview(db,raw)
    assert not result['statements_ready'] and any('服务边际' in p for p in result['pending'])


def test_ecl_three_stages_rollforward_and_ledger_cannot_disagree():
    from app.sector_statements import CreditLoss,_credit_loss
    raw=dict(basis='合成三阶段ECL模型和前瞻情景底稿',complete=True,stages=[dict(stage=1,gross='900',allowance='10'),dict(stage=2,gross='150',allowance='20'),dict(stage=3,gross='50',allowance='20')],opening='40',provision='15',other_change='0',writeoffs='5',recoveries='0',closing='50')
    pending=[];result=_credit_loss(CreditLoss(**raw),Decimal(1050),{('asset','贷款损失准备'):Decimal(-50)},pending,'本期')
    assert not pending and result['net']=='1050' and result['rollforward_expected']=='50'
    raw['closing']='51';pending=[]
    _credit_loss(CreditLoss(**raw),Decimal(1040),{('asset','贷款损失准备'):Decimal(-40)},pending,'本期')
    assert len(pending)==3
    raw['stages'][1]['stage']=1
    with pytest.raises(ValidationError):CreditLoss(**raw)


def test_blank_quantitative_evidence_is_valid_draft_not_confirmed_zero(ledger):
    from app.sector_statements import evidence_forms
    db,_,_=ledger;forms=evidence_forms();raw=valid_input(db)
    raw['current']['credit_loss']=forms['credit_loss']['blank']
    checked=workspace_validate(raw)
    assert checked['current']['credit_loss']['opening'] is None
    assert all(s['gross'] is None and s['allowance'] is None for s in checked['current']['credit_loss']['stages'])
    result=workspace_preview(db,raw)
    assert result['credit_loss_checks']['current']['net'] is None
    assert result['credit_loss_checks']['current']['rollforward_expected'] is None
    assert not result['statements_ready'] and value(result,0,'资产总计')==1230
    checked['current']['credit_loss']['complete']=True
    checked['current']['credit_loss']['basis']='已核实来源但金额尚缺'
    with pytest.raises(ValidationError):workspace_validate(checked)


def test_blank_insurance_group_preserves_unknown_and_does_not_override_ledger(ledger):
    from app.sector_statements import evidence_forms
    db,company,_=ledger;company.industry='保险';db.scalar(select(models.Account).where(models.Account.name=='存放中央银行款项',models.Account.tenant_id==1)).name='银行存款';db.commit()
    raw=valid_input(db);blank=evidence_forms()['insurance_groups']['blank']
    assert blank['reported_liability'] is None and blank['csm_closing'] is None and blank['loss_recovery'] is None
    raw['current']['insurance_scope_complete']=True;raw['current']['insurance_groups']=[blank]
    checked=workspace_validate(raw);assert checked['current']['insurance_groups'][0]['fulfilment_future'] is None
    result=workspace_preview(db,raw)
    assert not result['statements_ready']
    roll=result['insurance_rollforwards']['current'][0]
    assert roll['liability'] is None and roll['csm_expected'] is None and roll['loss_expected'] is None
    assert next(r for r in result['sheets'][0]['rows'] if r['item']=='保险合同负债')['current'] is None
    checked['current']['insurance_groups'][0].update(complete=True,basis='已核实合同组但未填齐金额',group_id='A',portfolio='组合A',kind='issued',method='GMM')
    with pytest.raises(ValidationError):workspace_validate(checked)


def test_complete_paa_does_not_require_fictitious_csm_zero_fields():
    from app.sector_statements import _insurance,PeriodEvidence
    paa=dict(group_id='PAA',portfolio='短期险',kind='issued',method='PAA',basis='已核实一年责任期和赔款计量',complete=True,
        coverage_months=12,paa_remaining_liability='100',incurred_claims='5',reported_liability='105',
        loss_opening='0',loss_added='0',loss_released='0',loss_closing='0')
    group=InsuranceGroup(**paa)
    assert group.csm_opening is None and group.csm_closing is None and group.fulfilment_future is None
    facts=PeriodEvidence(basis='合成范围完整底稿',complete=True,insurance_scope_complete=True,insurance_groups=[group])
    pending=[];values,rolls=_insurance(facts,pending,'本期',{('liability','保险合同负债'):Decimal(-105)})
    assert not pending and values['保险合同负债']==105 and rolls[0]['csm_expected'] is None


def test_form_metadata_exposes_chinese_amount_labels_and_unconfirmed_blank_shapes(ledger):
    db,_,_=ledger;forms=template(year=2026,db=db)['forms']
    assert forms['credit_loss']['blank']['complete'] is False
    assert forms['insurance_groups']['blank']['basis']==''
    assert {r['key'] for r in forms['credit_loss']['numbers']}=={'opening','provision','other_change','writeoffs','recoveries','closing'}
    assert next(r for r in forms['insurance_groups']['numbers'] if r['key']=='csm_closing')['required_for']==['GMM']
    assert next(r for r in forms['insurance_groups']['numbers'] if r['key']=='loss_recovery')['reinsurance_only']
