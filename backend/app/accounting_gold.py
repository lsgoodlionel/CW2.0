"""公开官方答案与法规推导样例分开评估，均不是原始票样或财务人工签注。"""
from copy import deepcopy
from decimal import Decimal

LOSS_SOURCE = 'https://kjs.mof.gov.cn/zt/kjzzss/srzzzq/srzzyy/201812/P020240401635602359694.pdf'
VAT_SOURCE = 'https://www.mof.gov.cn/gkml/caizhengwengao/2017wg/wg201703/201707/t20170707_2641107.htm'
CARD_SOURCE = 'https://kjs.mof.gov.cn/zt/kjzzss/srzzzq/srzzyy/201812/P020181211523877443490.pdf'


def _line(name, side, value):
    return dict(account_name=name, side=side, amount=str(value))


def cases():
    """输入为按公开业务事实构造的结构化样例，答案不取自本系统输出。"""
    out = []
    for ident, title, page, value, debit, credit, signal in [
        ('contract_cash_2018', '建造合同首年实际收款', 2, '1700000', '银行存款', '应收账款', '客户回款'),
        ('contract_cash_2019', '建造合同次年实际收款', 4, '1900000', '银行存款', '应收账款', '客户回款'),
        ('contract_income_2021', '建造合同最后一期确认收入', 6, '1160000', '合同结算', '主营业务收入', ''),
        ('contract_cost_2021', '建造合同最后一期结转成本', 6, '1220000', '主营业务成本', '合同履约成本', ''),
        ('contract_loss_reversal', '建造合同预计损失转回', 5, '40000', '预计负债', '主营业务成本', ''),
    ]:
        out.append(dict(id=ident, code=ident, title=title, summary=title,
            authority='财政部会计司', source_url=LOSS_SOURCE, source_page=page, source_date='2018-12-11',
            retrieved_on='2026-12-04', answer_kind='official_worked_example', standard='enterprise',
            source_note='原文逐期给定金额与借贷科目，原例不考虑相关税费。结构化回单字段为评估构造，非原始附件。',
            document_type='payment' if signal else 'contract', business_context='银行回单业务已核实' if signal else '未说明',
            expected_lines=[_line(debit,'debit',value),_line(credit,'credit',value)],
            expected_account_code='1122' if signal else None, expected_role='neutral' if signal else 'seller',
            expected_event='bank_transaction_confirmed' if signal else 'manual_contract_accounting',
            model_signals=[signal] if signal else [],
            fields=dict(description=signal or title, transaction_amount=value, transaction_on='2026-11-20',
                payee_name='合成甲企业',payee_account='100000000001',payer_name='合成客户',
                transaction_no='GOLD-'+ident,receipt_no='RC-'+ident,bank_account_type='基本户',
                seller_name='合成甲企业',buyer_name='合成客户',seller_tax_id='GOLD-OUR',buyer_tax_id='GOLD-CUSTOMER')))
    out.append(dict(id='platform_card_split', code='platform_card_split', title='平台预售购物卡代收及佣金义务分割',
        summary='官方例中预收200000元，未来佣金义务10000元，代商家收款190000元。',
        authority='财政部会计司',source_url=CARD_SOURCE,source_page=1,source_date='2018-12-11',retrieved_on='2026-12-04',
        answer_kind='official_worked_example',standard='enterprise',document_type='contract',business_context='未说明',
        expected_lines=[_line('合同负债','credit','10000'),_line('其他应付款','credit','190000')],
        expected_account_code=None,expected_role='seller',expected_event='manual_agent_split',model_signals=[],
        fields=dict(description='平台购物卡预收代商家收款',total_amount='200000',seller_name='合成甲企业',seller_tax_id='GOLD-OUR'),
        source_note='只记录原文明确的两项负债金额，不增补原文未明确的银行/现金借方，不当作完整凭证。'))
    # 输入来自原文合同台账和估计成本，不用期望本期分录金额当作交易输入。
    progress_inputs = {
        'contract_income_2021': dict(contract_operation='revenue',contract_price='5800000',
            cumulative_cost='6100000',remaining_cost='0',prior_revenue='4640000'),
        'contract_cost_2021': dict(contract_operation='cost',contract_price='5800000',
            cumulative_cost='6100000',remaining_cost='0',prior_cumulative_cost='4880000'),
        'contract_loss_reversal': dict(contract_operation='loss_adjustment',contract_price='5800000',
            cumulative_cost='4880000',remaining_cost='1220000',prior_loss_provision='100000'),
        'platform_card_split': dict(contract_operation='agent_card',card_receipts='200000',
            commission_rate='0.05',agent_judgment='agent'),
    }
    for item in out:
        if item['id'] not in progress_inputs: continue
        item['fields'] = dict(seller_name='合成甲企业',seller_tax_id='GOLD-OUR',
            buyer_name='合成客户',buyer_tax_id='GOLD-CUSTOMER',contract_no='GOLD-CONTRACT',
            recognition_on='2026-11-20',performance_pattern='over_time',progress_method='cost_to_cost',
            tax_basis='no_tax_in_scope',progress_evidence_no='原文合同及进度表',
            cost_evidence_no='原文成本台账',prior_balance_evidence_no='原文前期收入及预计损失',
            **progress_inputs[item['id']])
        item['input_source_note'] = ('亏损合同原文第1页合同价格和成本表、第3及5页此前收入与预计损失；'
            '平台卡原文第1页收款总额及佣金率。确认日期及身份字段为隔离评估构造。')
    for ident, title, signal, role, event, account in [
        ('office_expense', '本期管理办公耗材', '办公用品', 'buyer', 'payment_confirmed', '6602'),
        ('sales_advertising', '本期销售广告推广', '广告推广', 'buyer', 'payment_confirmed', '6601'),
        ('loan_interest', '本期经营借款利息', '借款利息', 'buyer', 'payment_confirmed', '6603'),
        ('fulfilled_service', '已履约技术服务收入', '技术服务', 'seller', 'service_fulfilled', '6001'),
    ]:
        out.append(dict(id=ident,code=ident,title=title,summary=title,authority='财政部',source_url=VAT_SOURCE,
            source_page=None,source_date='2016-12-03',retrieved_on='2026-12-04',answer_kind='policy_derived',standard='both',
            source_note='按增值税会计处理规定第二部分采购/销售分录及明确的管理、销售或借款用途归纳。无原文数值答案，不计独立答案分母。',
            document_type='invoice',business_context='服务已经完成' if role=='seller' else '已经付款',
            fields=dict(description=signal,total_amount='100',net_amount='100',tax_amount='0',issued_on='2026-11-20',
                buyer_name='合成甲企业' if role=='buyer' else '合成客户',buyer_tax_id='GOLD-OUR' if role=='buyer' else 'GOLD-CUSTOMER',
                seller_name='合成供应商' if role=='buyer' else '合成甲企业',seller_tax_id='GOLD-SELLER' if role=='buyer' else 'GOLD-OUR'),
            expected_lines=[],expected_account_code=account,expected_role=role,expected_event=event,model_signals=[signal]))
    # 真实模型只测常规受控标签，复杂官方数字答案留在独立程序评估中。
    return deepcopy(sorted(out,key=lambda r:r['answer_kind']!='policy_derived'))


def evaluate_predictions(predictions):
    """只比较原文答案，未返回完整分录或未就绪时保留unsupported，不缩小分母。"""
    rows=[]
    for case in cases():
        prediction=predictions.get(case['id'])
        if case['answer_kind']!='official_worked_example':
            rows.append(dict(id=case['id'], status='excluded_policy_derived'));continue
        if not prediction or not prediction.get('ready_to_save'):
            rows.append(dict(id=case['id'],status='unsupported',reason='系统未形成可保存完整草稿',
                             missing=prediction.get('missing',[]) if prediction else []));continue
        if case['id']=='platform_card_split':
            rows.append(dict(id=case['id'],status='unsupported',reason='原文仅给负债分割，当前专项分割流程未接入评估'));continue
        def normalize(lines):
            return sorted((line['account_name'],line['side'],Decimal(str(line['amount']))) for line in lines)
        correct=normalize(prediction.get('lines',[]))==normalize(case['expected_lines'])
        rows.append(dict(id=case['id'],status='passed' if correct else 'failed'))
    independent=[r for r in rows if r['status']!='excluded_policy_derived']
    count=lambda status:sum(r['status']==status for r in independent)
    return dict(dataset='official-accounting-v1',official_denominator=len(independent),
        source_documents=2,passed=count('passed'),failed=count('failed'),unsupported=count('unsupported'),
        excluded_policy_derived=len(rows)-len(independent),
        coverage=count('passed')/len(independent) if independent else None,results=rows,
        note='独立性指答案来自系统外官方案例，未获得独立财务人员签注。合成字段不代表真实原始票样准确率。')


def evaluate_system():
    """隔离SQLite中执行真实制证预览，禁用模型且不保存凭证、不访问真实账套。"""
    from sqlalchemy import create_engine,select
    from sqlalchemy.orm import Session
    from . import models
    from .database import Base
    from .intake_models import IntakeDocument
    from .intake_draft_proposal import draft_proposal
    from .seed_accounts import ACCOUNTS
    from .seed_financial_rules import seed_financial_rule_presets
    from .financial_automation import prepare_defaults
    from .tenant import get_current_tenant,set_current_tenant
    old=get_current_tenant();set_current_tenant(1)
    engine=create_engine('sqlite://');Base.metadata.create_all(engine)
    predictions={}
    numeric=[]
    try:
        with Session(engine) as db:
            db.add(models.CompanyInfo(tenant_id=1,name='合成甲企业',tax_number='GOLD-OUR',accounting_standard='企业会计准则',
                industry='建筑业',taxpayer_kind='general',bank_name='合成银行',bank_account='100000000001'))
            # 只建公开案例的匿名客户身份，不种目标分录、历史答案或虚构已核销余额。
            db.add(models.Customer(tenant_id=1,name='合成客户',tax_number='GOLD-CUSTOMER'))
            db.add_all(models.Account(tenant_id=1,code=c,name=n,category=k,direction=d) for c,n,k,d in ACCOUNTS)
            # 企业准则允许按业务设置的合同科目；仅隔离评估配置，不修改真实账套。
            for code,name,category,direction in [('CSETTLE','合同结算','asset','debit'),
                    ('CPERFORM','合同履约成本','asset','debit'),('CLIABLE','合同负债','liability','credit')]:
                db.add(models.Account(tenant_id=1,code=code,name=name,category=category,direction=direction))
            seed_financial_rule_presets(db);db.commit();prepare_defaults(db,1,'/evaluation/gold');db.commit()
            for case in cases():
                if case['answer_kind']!='official_worked_example':continue
                doc=IntakeDocument(tenant_id=1,sha256=case['id'],original_name='public-constructed.xml',stored_path='not-an-original',
                    mime_type='application/xml',size_bytes=0,document_type=case['document_type'],warnings=[],
                    extracted_fields={k:{'value':v} for k,v in case['fields'].items()})
                db.add(doc);db.flush()
                result=draft_proposal(db,[doc.id],case['business_context'],allow_model=False)
                lines=[]
                for line in result.get('entries',[]):
                    account=db.scalar(select(models.Account).where(models.Account.id==line['account_id']))
                    for side in ('debit','credit'):
                        if Decimal(str(line.get(side,0))):lines.append(dict(account_name=account.name,side=side,amount=line[side]))
                predictions[case['id']]=dict(ready_to_save=result.get('ready_to_save',False),lines=lines,
                                             missing=result.get('missing',[]))
                if case['fields'].get('contract_operation'):
                    from .contract_accounting import calculate
                    computed=calculate(case['fields']['contract_operation'],case['fields'])
                    normalize=lambda xs:sorted((x['account_name'],x['side'],Decimal(x['amount'])) for x in xs)
                    numeric.append(dict(id=case['id'],passed=normalize(computed['lines'])==normalize(case['expected_lines']),
                        calculation=computed['calculations'],source_url=case['source_url'],source_page=case['source_page']))
            report=evaluate_predictions(predictions)
            report['method']='actual_draft_proposal_with_public_constructed_fields_without_model'
            report['numeric_assertions']=dict(denominator=len(numeric),passed=sum(r['passed'] for r in numeric),results=numeric,
                note='部分科目分割运算可验证不等于完整凭证通过；严格完整草稿分母仍为6。')
            return report
    finally:set_current_tenant(old);engine.dispose()
