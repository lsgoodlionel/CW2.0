"""版本化个人所得支付候选与账内联审；只读，不代扣、代报或改历史数据。"""
from __future__ import annotations
from calendar import monthrange
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import re
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from . import models
from .reports_cn import report_key
from .tenant import get_current_tenant
from .config import DEFAULT_TENANT_ID

VERSION='2026.12.8-personal-income-1'
ZERO=Decimal('0');CENT=Decimal('.01')
LABELS={'salary':'工资薪金所得','labor':'劳务报酬所得','manuscript':'稿酬所得','royalty':'特许权使用费所得','rental':'财产租赁所得','interest':'利息股息红利所得','transfer':'财产转让所得','incidental':'偶然所得','unknown':'个人款项性质待核','advance':'借款或备用金本金','reimbursement':'报销款项待核'}
IIT_ITEMS=tuple(LABELS[k] for k in ('salary','labor','manuscript','royalty','rental','interest','transfer','incidental'))+('综合所得','分类所得','全部所得')
SOURCES=[
 dict(title='个人所得税法',url='https://www.chinatax.gov.cn/n810219/n810744/n3752930/n3752974/c3970366/content.html',articles='第三、六、十四条'),
 dict(title='个人所得税法实施条例（707号）',url='https://jdjc.mof.gov.cn/fgzd/202202/t20220207_3786214.htm',articles='第六、十四条'),
 dict(title='扣缴申报管理办法（2018年第61号）',url='https://fgk.chinatax.gov.cn/zcfgk/c100012/c5194838/content.html',articles='第二、三、六、八、十、十一条'),
 dict(title='首次工资累计扣除特殊规则（2020年第13号官方说明）',url='https://shanxi.chinatax.gov.cn/web/detail/sx-11400-548-1717516',articles='不能一概按入职月数或全年60000猜累计扣除'),
 dict(title='累计扣除优化（2020年第19号官方说明）',url='https://www.chinatax.gov.cn/chinatax/n810356/n3010387/c5169261/content.html',articles='须有对应适用事实'),
 dict(title='税务总局汽车出租个税答复',url='https://www.chinatax.gov.cn/chinatax/n810356/n3255681/c5163289/content.html',articles='财产租赁20%、800/20%费用扣除'),
 dict(title='上海有形动产经营租赁代开指引（地方办理线索）',url='https://shanghai.chinatax.gov.cn/jstax/ztzl/yshj/sycz/202605/t480328.html',articles='2026年操作指引第9项；不能推定全国代开已缴个税'),
]
LIMITATIONS=[
 '仅核已过账凭证中的账内付款候选，不证明账外没有支付或正式全员全额申报已完成。',
 '所得月份先按付款凭证日期归集，费用受益期、合同期和回单实际付款日不同须复核；不静默改摘要。',
 '税额0不等于收入0；工资无支付仅支持账内工资项0，不能覆盖租赁、劳务、分红等其他所得。',
 '有代开发票不代表已缴个税，也不代表未缴；完税金额、所得人、税目及期间须逐项核实，不能重复扣缴。',
 '标准测算不默认额外税费、修缮、协定或工资累计扣除；正数测算仅为预警候选，须补实际参数。',
 '基础申报日期列次月15日，尚未接主管税局节假日征期日历，不能据此直接认定违法逾期。',
]

def D(value):
    v=Decimal(str(value))
    if not v.is_finite() or abs(v)>Decimal('1000000000000000'):raise ValueError('金额超出范围')
    return v

def money(v):return float(D(v).quantize(CENT,rounding=ROUND_HALF_UP))
def issue(code,message,level='warning'):return dict(code=code,level=level,message=message)
def total(rows,key):return sum((D(r[key]) for r in rows),ZERO)
def month_key(day):return day.strftime('%Y-%m')
def bounds(period):
    y,m=map(int,period.split('-'));return date(y,m,1),date(y,m,monthrange(y,m)[1])
def due(period):
    y,m=map(int,period.split('-'));return date(y+int(m==12),1 if m==12 else m+1,15)

def calculate(kind:str,gross:Decimal,facts:dict|None=None)->dict:
    """一般法的给定参数测算；未知事实不补0。租赁<=800的上界零税不需猜扣除。"""
    gross=D(gross);facts=facts or {};pending=[];taxable=None;tax=None;formula='';ready=False
    if kind not in LABELS:raise ValueError('不支持的所得项目')
    if gross<0:
        pending.append('红字、退款需核对原所得与已申报税款，不自动生成负税或退税')
    elif kind=='salary':
        required=('cumulative_income','cumulative_deduction','cumulative_withheld')
        if not all(k in facts for k in required) or not facts.get('facts_source') or not facts.get('confirmed') or not facts.get('resident_confirmed'):
            pending.append('需居民身份及已核累计工资、适用累计扣除、减免与已预扣资料；不猜入职月数或直接套60000')
        else:
            values={k:D(facts[k]) for k in required}
            exempt=D(facts.get('cumulative_exempt',0));relief=D(facts.get('cumulative_relief',0))
            if any(v<0 for v in [*values.values(),exempt,relief]) or values['cumulative_income']<gross:raise ValueError('累计事实不能为负或低于本次收入')
            taxable=max(ZERO,values['cumulative_income']-values['cumulative_deduction']-exempt)
            brackets=[(36000,'.03',0),(144000,'.10',2520),(300000,'.20',16920),(420000,'.25',31920),(660000,'.30',52920),(960000,'.35',85920),(None,'.45',181920)]
            _,rate,quick=next(b for b in brackets if b[0] is None or taxable<=b[0])
            tax=max(ZERO,taxable*D(rate)-D(quick)-relief-values['cumulative_withheld']);ready=True
        formula='max(0,累计应纳所得额×累计预扣率−速算扣除−累计减免−累计已预扣)；负数暂不退税'
    elif kind=='rental' and facts.get('asset_type')=='housing':
        pending.append('住房/房屋租赁不适用本动产测算，请核住房优惠、税费及适用依据')
    elif kind in {'rental','labor','manuscript','royalty'}:
        base=gross
        if facts.get('tax_exclusive_income') is not None:
            base=D(facts['tax_exclusive_income'])
            if not facts.get('facts_source') or not facts.get('confirmed') or not ZERO<=base<=gross:raise ValueError('不含税收入需实际来源及确认，且不能超过税前收入')
        taxes=D(facts.get('deductible_taxes',0));repairs=D(facts.get('repairs',0))
        if taxes<0 or repairs<0:raise ValueError('扣除不能为负')
        if taxes or repairs:
            if kind!='rental' or not facts.get('facts_source') or not facts.get('confirmed'):raise ValueError('租赁扣除需实际来源及确认')
        net=max(ZERO,base-taxes-min(repairs,D(800)))
        taxable=max(ZERO,net-D(800)) if net<=4000 else net*D('.8')
        if kind=='manuscript':taxable*=D('.7')
        if kind=='labor':
            tax=taxable*D('.2') if taxable<=20000 else taxable*D('.3')-2000 if taxable<=50000 else taxable*D('.4')-7000
        else:tax=taxable*D('.2')
        ready=(kind=='rental' and gross<=800) or bool(facts.get('confirmed') and facts.get('facts_source') and ((kind=='rental' and facts.get('asset_type')=='movable') or (kind!='rental' and facts.get('resident_confirmed'))))
        if not ready:pending.append('仅按一般法未主张额外扣除的标准测算；需核身份、完整收入、费用扣除及已缴税证明')
        if kind=='rental':formula='月度不含税收入−有据其他税费−有据修缮(本月≤800)后，≤4000减800，否则×80%；再×20%（动产）'
        elif kind=='labor':formula='收入减800或20%费用后，按20%/30%/40%预扣及0/2000/7000速算扣除；须核同一项目/居民身份'
        else:formula='收入减800或20%费用'+('，稿酬再×70%' if kind=='manuscript' else '')+'，再×20%预扣；须核居民身份'
    elif kind in {'interest','incidental'}:
        taxable=gross;tax=gross*D('.2');formula='税前收入×20%；优惠、协定及所得性质需有据核验'
        ready=bool(facts.get('confirmed') and facts.get('facts_source'))
        if not ready:pending.append('一般法标准测算，需核优惠、协定与所得性质')
    else:pending.append('款项性质、原值成本或其他专项事实不足，不能自动计算个税')
    return dict(kind=kind,gross_income=money(gross),taxable_income=money(taxable) if taxable is not None else None,
                estimated_tax=money(tax) if tax is not None else None,ready=ready,pending=pending,formula=formula,
                sources=SOURCES[:3],repair_carry_candidate=money(max(ZERO,D(facts.get('repairs',0))-800)))


def _code(entry):
    account=entry.account
    if account is None or account.tenant_id!=entry.tenant_id:return ''
    return report_key(account.name,account.category) or account.code

def _classify(text,codes):
    if '报销' in text:return 'reimbursement'
    if re.search('云服务器|云主机|云服务|托管|运维|维护',text) and not re.search('实体服务器|机器设备|实物服务器',text):return 'unknown'
    if re.search('租赁|租金|出租',text):return 'rental'
    if re.search('工资|薪金|薪酬|年终奖',text) or '2211' in codes:return 'salary'
    if re.search('稿酬|稿费',text):return 'manuscript'
    if re.search('特许权|许可使用费|专利使用费|版权使用费',text):return 'royalty'
    if re.search('劳务|讲课费|咨询费|技术服务费|服务报酬',text):return 'labor'
    if re.search('分红|股息|红利|利息',text):return 'interest'
    if re.search('偶然所得|中奖|奖品',text):return 'incidental'
    if re.search('财产转让|股权转让|二手设备|车辆转让',text):return 'transfer'
    if re.search('备用金|借款本金|借出|员工借款',text) and '1221' in codes:return 'advance'
    return 'unknown'

def _periods(text):
    return set(f'{int(y):04d}-{int(m):02d}' for y,m in re.findall(r'(20\d{2})\s*年\s*(1[0-2]|0?[1-9])\s*月',text))

def _valid_person_identifier(raw):
    value=(raw or '').strip().upper()
    if not re.fullmatch(r'[1-9]\d{16}[\dX]',value):return ''
    try:date(int(value[6:10]),int(value[10:12]),int(value[12:14]))
    except ValueError:return ''
    checksum='10X98765432'[sum(int(v)*w for v,w in zip(value[:17],[7,9,10,5,8,4,2,1,6,3,7,9,10,5,8,4,2]))%11]
    return value if checksum==value[-1] else ''

def _events(db,year,as_of):
    tenant=get_current_tenant() or DEFAULT_TENANT_ID
    vouchers=list(db.scalars(select(models.Voucher).where(models.Voucher.tenant_id==tenant,models.Voucher.status=='posted',models.Voucher.voucher_date>=date(year,1,1),models.Voucher.voucher_date<=min(as_of,date(year,12,31)))
        .options(selectinload(models.Voucher.entries).selectinload(models.VoucherEntry.account),selectinload(models.Voucher.customer)).order_by(models.Voucher.voucher_date,models.Voucher.id)))
    employees=list(db.scalars(select(models.Employee).where(models.Employee.tenant_id==tenant)))
    # 内部统一同一明确税号的重复个人档案；身份号不返回接口或日志，不按同名猜合并。
    customers=list(db.scalars(select(models.Customer).where(models.Customer.tenant_id==tenant,models.Customer.party_type=='individual')))
    identity={};canonical={}
    for c in sorted(customers,key=lambda c:c.id):
        key=_valid_person_identifier(c.tax_number) or 'customer:'+str(c.id)
        identity.setdefault(key,c.id);canonical[c.id]=identity[key]
    name_keys=defaultdict(set)
    for c in customers:name_keys[c.name.strip()].add(canonical[c.id])
    result=[]
    for v in vouchers:
        cash_entries=[e for e in v.entries if _code(e) in {'1001','1002'}]
        cash=sum((D(e.credit)-D(e.debit) for e in cash_entries),ZERO)
        if cash==0:continue  # 纯计提、银行内部调拨不产生个人所得支付。
        text=' '.join([v.note or '',*(e.summary or '' for e in v.entries),*(e.sub_account or '' for e in v.entries)])
        if cash<0 and not re.search('退款|退还|退回|冲回|红字',text):continue  # 投资/借款等流入不作支付。
        codes={_code(e) for e in v.entries};kind=_classify(text,codes)
        party=v.customer
        identity_basis='';person_key='';person_name='个人身份待核';customer_id=None
        if party and party.tenant_id!=v.tenant_id:continue
        if party and party.party_type=='individual':
            person_key='customer:'+str(canonical.get(party.id,party.id));person_name=party.name;customer_id=party.id;identity_basis='凭证已关联个人往来档案'
        else:
            matches=[e for e in employees if e.tenant_id==v.tenant_id and e.name and re.search(r'(?:支付|发放|付给)(?:员工|股东)?\[?'+re.escape(e.name)+r'\]?',v.note or '')]
            if len(matches)==1 and not party:
                person_key='employee:'+str(matches[0].id);person_name=matches[0].name;identity_basis='付款摘要唯一匹配员工；仍须核实实际收款人'
            elif kind=='salary' or re.search('个人|自然人',v.note or ''):
                person_key='unresolved:'+str(v.id)
            else:continue
        notes=[]
        if party and party.party_type=='individual' and len(name_keys[party.name.strip()])>1:notes.append(issue('iit_duplicate_person_name','存在同名的不同个人档案，缺可靠身份归一依据；不能按姓名合并或重复使用扣除，请核是否同人'))
        if not identity_basis:notes.append(issue('iit_person_unconfirmed','付款对象未明确绑定个人，不能按姓名或金额确认所得人'))
        withheld=sum((D(e.credit)-D(e.debit) for e in v.entries if _code(e)=='2221' and '个人所得税' in (e.sub_account or '')),ZERO)
        noncash_debits=[e for e in v.entries if _code(e) not in {'1001','1002','2221'} and D(e.debit)>0]
        gross=sum((D(e.debit) for e in noncash_debits),ZERO)
        company_tax_cash=ZERO;tax_split_ambiguous=False
        tax_costs=[e for e in noncash_debits if _code(e)=='6403' and '印花税' in ((e.summary or '')+' '+(e.sub_account or ''))]
        if tax_costs:
            tax_payments=[e for e in cash_entries if D(e.credit)>0 and '印花税' in (e.summary or '')]
            tax_cost=sum((D(e.debit) for e in tax_costs),ZERO)
            tax_cash=sum((D(e.credit) for e in tax_payments),ZERO)
            personal_tax_burden=bool(re.search('个人承担|代个人|替个人|代出租|代收代付|代付.*税',text))
            if tax_cash>0 and tax_cash==tax_cost and tax_cash<cash and not personal_tax_burden:
                company_tax_cash=tax_cash;cash-=tax_cash;gross-=tax_cost
                noncash_debits=[e for e in noncash_debits if e not in tax_costs]
                cash_entries=[e for e in cash_entries if e not in tax_payments]
                notes.append(issue('iit_company_tax_separated',f'同凭证另有税金及附加印花税{tax_cash}，与独立银行税款分录勾稽，按账内企业税费单列，不加到个人租金；若合同约定代个人负担须另核税前收入','info'))
            else:
                tax_split_ambiguous=True
                notes.append(issue('iit_company_tax_mixed','付款混有印花税且无法按独立税费/银行分录区分，或有代个人负税线索；不能将总借贷合计直接当个人所得'))
        gross_proven=bool(gross>0 and cash>0 and abs(gross-cash-withheld)<CENT and all(D(e.credit)==0 for e in noncash_debits) and not tax_split_ambiguous)
        if cash<0 or gross<0 or '红字' in text or '退款' in text:
            kind='unknown';notes.append(issue('iit_reversal_review','退款/红字须核对原所得、原申报及实际退款；不自动产生负税或退税'))
        elif not gross_proven:
            notes.append(issue('iit_gross_unconfirmed','税前应付与银行净付及个税代扣不能完整勾稽，需核对其他扣款、税后约定或代收；不能只拿银行金额计税'))
        if gross==0:gross=max(ZERO,cash+withheld)
        if kind!='unknown' and any(_code(e)=='1221' for e in noncash_debits) and any(_code(e)!='1221' for e in noncash_debits):
            kind='unknown';notes.append(issue('iit_mixed_business','同一付款混有费用与借款等不同业务，不能把总借贷合计全部认作所得；请拆分有据付款明细'))
        if len([e for e in cash_entries if D(e.credit)>0])>1 and not (party and all(party.name in (e.summary or '') for e in cash_entries if D(e.credit)>0)):
            notes.append(issue('iit_multiple_payees','同凭证含多笔银行/现金付款，需逐笔核实际收款人，不能全归主往来单位'))
        if kind=='unknown':notes.append(issue('iit_nature_unknown','个人支付性质未明确；云服务/运维不得直接当实体设备出租，请核对合同和凭证'))
        if kind=='reimbursement':notes.append(issue('iit_reimbursement_review','报销不直接等于工资或免税；需核真实公务支出、报销单及票据，补贴津贴另判断'))
        if kind=='advance':notes.append(issue('iit_advance_basis','仅作借款/备用金本金线索，核借款与归还关系；利息和福利另判断','info'))
        periods=_periods(text)
        if len(periods)>1:notes.append(issue('iit_period_conflict','凭证抬头/分录含不一致月份；付款月按账内付款日期，费用受益期及回单日期须另核，不静默改数据'))
        if re.search('预付|一次性|全年租|半年租|跨月|跨期|数月',text):notes.append(issue('iit_multimonth_payment','存在预付或跨月收租线索，不能无依据扩大800扣除次数；请核所得取得时点与合同'))
        asset='housing' if re.search('房屋|住房|住宅|商铺|公寓|办公室',text) else 'vehicle' if re.search('车辆|汽车|车租',text) else 'server' if '服务器' in text else 'other'
        result.append(dict(id='voucher:'+str(v.id),voucher_id=v.id,voucher_no=v.voucher_no,payment_date=v.voucher_date.isoformat(),period=month_key(v.voucher_date),person_key=person_key,person_name=person_name,customer_id=customer_id,
            income_type=kind,income_label=LABELS[kind],gross_income=money(gross),cash_paid=money(cash),company_tax_cash=money(company_tax_cash),withheld_book=money(withheld),excluded=kind in {'advance','reimbursement'},gross_proven=gross_proven,
            identity_basis=identity_basis,asset=asset,issues=notes,formula='',basis='已过账付款凭证；日期为账内银行/现金付款日，须与实际回单核对；'+identity_basis))
    return result


def review(db,year:int,as_of:date|None=None)->dict:
    if not 2000<=year<=2100:raise ValueError('年度超出范围')
    as_of=as_of or date.today();events=_events(db,year,as_of);buckets=defaultdict(list)
    for e in events:
        if not e['excluded']:buckets[(e['period'],e['person_key'],e['income_type'])].append(e)
    groups=[]
    unresolved_people={(r['period'],r['person_key']) for r in events if r['income_type'] in {'unknown','reimbursement'}}
    for (period,person,kind),rows in buckets.items():
        gross=total(rows,'gross_income');calc=calculate(kind,gross);notes=[i for r in rows for i in r['issues']]
        if year<2019:
            calc.update(estimated_tax=None,taxable_income=None,ready=False);notes.append(issue('iit_rule_period','本扣缴规则版本自2019年适用；更早历史年度须采用当时规则，不自动计算'))
        if kind=='rental' and any(r['asset']=='housing' for r in rows):
            calc.update(estimated_tax=None,taxable_income=None,ready=False)
            notes.append(issue('iit_housing_scope','房屋/住房租赁须另核住房优惠、税费及适用范围，不自动套汽车/设备动产税率'))
        if kind=='rental' and gross>800 and len({r['asset'] for r in rows})>1:notes.append(issue('iit_multiple_assets','同一人同月涉及不同资产，需核每次所得归集范围，不逐资产无据重复扣800'))
        if kind not in {'unknown','reimbursement'} and (period,person) in unresolved_people:notes.append(issue('iit_same_person_unresolved','同一人本月另有性质未定款项，可能影响本项目收入和费用扣除归集，未核定前不能认定零税一致'))
        if calc['estimated_tax'] is not None and total(rows,'withheld_book') and abs(total(rows,'withheld_book')-D(calc['estimated_tax']))>=CENT:
            notes.append(issue('iit_withheld_difference','账内已扣金额与本月标准测算不同，可能含补扣、税后约定或代开已缴，需核原申报/完税凭证及期间，勿重复扣缴'))
        notes += [issue('iit_calculation_facts',message) for message in calc['pending']]
        ready=calc['ready'] and all(r['gross_proven'] and r['identity_basis'] for r in rows) and not any(i['level']!='info' for i in notes)
        g=dict(key=period+'|'+person+'|'+kind,period=period,person_key=person,person_name=rows[0]['person_name'],income_type=kind,income_label=LABELS[kind],gross_income=money(gross),cash_paid=money(total(rows,'cash_paid')),withheld_book=money(total(rows,'withheld_book')),estimated_tax=calc['estimated_tax'],taxable_income=calc['taxable_income'],formula=calc['formula'],basis='同一明确所得人、同一付款月、同一所得类别归集；'+rows[0]['basis'],
            source_vouchers=[dict(id=r['voucher_id'],voucher_no=r['voucher_no'],date=r['payment_date']) for r in rows],issues=notes,ready=ready)
        groups.append(g)
        for r in rows:r.update(estimated_tax=calc['estimated_tax'],taxable_income=calc['taxable_income'],formula=calc['formula'],ready=ready)
    filings=list(db.scalars(select(models.TaxFiling).where(models.TaxFiling.tenant_id==(get_current_tenant() or DEFAULT_TENANT_ID),models.TaxFiling.tax_type=='iit')))
    staff=list(db.scalars(select(models.Employee).where(models.Employee.tenant_id==(get_current_tenant() or DEFAULT_TENANT_ID))))
    months=[];latest=min(12,as_of.month) if year==as_of.year else 12 if year<as_of.year else 0
    for month in range(1,latest+1):
        period=f'{year}-{month:02d}';start,end=bounds(period);gs=[g for g in groups if g['period']==period]
        excluded_pending=[e for e in events if e['period']==period and e['income_type']=='reimbursement']
        income=sum((D(g['gross_income']) for g in gs if g['income_type']!='unknown'),ZERO)
        known=all(g['estimated_tax'] is not None and g['ready'] for g in gs) and not excluded_pending
        estimated=sum((D(g['estimated_tax']) for g in gs),ZERO) if known else None
        existing=[f for f in filings if f.period_start and f.period_end and f.period_start<=end and f.period_end>=start]
        ids=[f.id for f in existing]
        uncovered=[g for g in gs if not any(f.period_start<=start and f.period_end>=end and accepts(filing_scope(f),g['income_type']) for f in existing)]
        # 部分区间/历史记录可能已覆盖一部分，不能自动重复新建。
        ambiguous=any(accepts(filing_scope(f),g['income_type']) for g in uncovered for f in existing)
        notes=[]
        if uncovered:
            names='、'.join(sorted({g['income_label'] for g in uncovered}))
            notes.append(issue('iit_filing_candidate','本月'+names+'未被现有所得项目/完整月份申报记录覆盖；基础申报日'+due(period).isoformat()+'，节假日顺延与是否逾期请核主管税局征期', 'warning' if as_of>due(period) else 'info'))
        has_wages=any(g['income_type']=='salary' for g in gs)
        draft=None
        targets=uncovered if gs else []
        target_ready=bool(targets) and all(g['ready'] for g in targets) and not excluded_pending and not ambiguous
        zero_draft=not gs and not existing and not excluded_pending
        if target_ready or zero_draft:
            kinds={g['income_type'] for g in targets};item=LABELS[next(iter(kinds))] if len(kinds)==1 else '全部所得'
            draft_income=sum((D(g['gross_income']) for g in targets),ZERO)
            draft_tax=sum((D(g['estimated_tax']) for g in targets),ZERO)
            draft=dict(tax_type='iit',taxpayer_type='individual',tax_item=item,period=period,period_start=start.isoformat(),period_end=end.isoformat(),tax_basis=money(draft_income),tax_amount=money(draft_tax),paid_amount=0,status='pending',note='账内未覆盖所得候选；零税不等于零收入，个人明细/回执及实际申报仍须核实')
        def staff_covers(employee):
            try:hire=date.fromisoformat(employee.hire_date) if employee.hire_date else None
            except ValueError:hire=None
            try:leave=date.fromisoformat(employee.leave_date) if employee.leave_date else None
            except ValueError:leave=None
            return (not hire or hire<=end) and (not leave or leave>=start) and (employee.status=='active' or bool(leave))
        zero_wage_draft=None
        uncertain_person=any(e['period']==period and (e['income_type'] in {'unknown','reimbursement'} or not e['gross_proven']) for e in events)
        salary_record=any(accepts(filing_scope(f),'salary') for f in existing)
        if not has_wages and not uncertain_person and not salary_record and any(staff_covers(e) for e in staff):
            zero_wage_draft=dict(tax_type='iit',taxpayer_type='individual',tax_item='工资薪金所得',period=period,period_start=start.isoformat(),period_end=end.isoformat(),tax_basis=0,tax_amount=0,paid_amount=0,status='pending',note='账内未发现工资支付的零收入候选；须核人员税务登记与工资册，不覆盖租赁等其他所得，不等同正式已申报')
        months.append(dict(period=period,income=money(income),estimated_tax=money(estimated) if estimated is not None else None,withheld_book=money(sum((D(g['withheld_book']) for g in gs),ZERO)),filing_ids=ids,missing_income_types=sorted({g['income_label'] for g in uncovered}),base_due_date=due(period).isoformat(),issues=notes,has_wages=has_wages,zero_wage_candidate=not has_wages,zero_wage_draft=zero_wage_draft,draft=draft))
    summary=dict(gross_income=money(sum((D(g['gross_income']) for g in groups if g['income_type']!='unknown'),ZERO)),estimated_tax=money(sum((D(g['estimated_tax']) for g in groups),ZERO)) if all(g['estimated_tax'] is not None for g in groups) else None,
                 unresolved_count=sum(not g['ready'] for g in groups)+sum(e['income_type']=='reimbursement' for e in events),wage_income=money(sum((D(g['gross_income']) for g in groups if g['income_type']=='salary'),ZERO)),zero_wage_months=sum(m['zero_wage_candidate'] for m in months))
    return dict(version=VERSION,year=year,as_of=as_of.isoformat(),scope='已过账账内付款候选，不替代个人明细及正式回执核验',summary=summary,payments=events,groups=groups,months=months,sources=SOURCES,limitations=LIMITATIONS)


def filing_scope(filing):
    item=filing.tax_item or '';text=(filing.note or '')
    if item in IIT_ITEMS:return item
    for name in ('财产租赁所得','工资薪金所得','劳务报酬所得','稿酬所得','特许权使用费所得','综合所得','分类所得'):
        if name in text:return name
    return '全部所得'

def accepts(scope,kind):
    if scope=='全部所得':return True
    if scope=='综合所得':return kind in {'salary','labor','manuscript','royalty'}
    if scope=='分类所得':return kind not in {'salary','labor','manuscript','royalty'}
    return LABELS.get(kind)==scope


def filing_audit(context,filing,peers):
    scope=filing_scope(filing);start,end=filing.period_start,filing.period_end;notes=[]
    relevant=[]
    if start and end and start<=end:
        relevant=[g for g in context['groups'] if any(start<=date.fromisoformat(v['date'])<=end for v in g['source_vouchers']) and accepts(scope,g['income_type'])]
    else:notes.append(issue('iit_period_missing','请补有效个税所属期起止日期；不能从申报日期或备注猜测'))
    expected_income=sum((D(g['gross_income']) for g in relevant if g['income_type']!='unknown'),ZERO)
    known=all(g['ready'] for g in relevant)
    expected_tax=sum((D(g['estimated_tax']) for g in relevant),ZERO) if known else None
    selected_payments=[p for p in context['payments'] if start and end and start<=date.fromisoformat(p['payment_date'])<=end]
    expected_income=sum((D(p['gross_income']) for p in selected_payments if not p['excluded'] and p['income_type']!='unknown' and accepts(scope,p['income_type'])),ZERO)
    if any(p['income_type']=='reimbursement' for p in selected_payments):known=False;expected_tax=None;notes.append(issue('iit_reimbursement_scope','期间有报销候选，需核公务支出与补贴性质，不能仅凭报销字样豁免'))
    for g in relevant:notes.extend(g['issues'])
    if start and end and (start.day!=1 or end!=bounds(month_key(start))[1]):
        known=False;expected_tax=None;notes.append(issue('iit_period_not_monthly','此记录不是完整单月，按次/部分月或汇总记录须核各月明细与回执，不用月首筛选的空数据制造差额'))
    supported=not (start and end and (start.year<2000 or end.year>2100))
    if not supported:
        known=False;expected_tax=None;notes.append(issue('iit_period_unsupported','历史所属期超出本版本可核范围，不能使用当前规则自动认定一致'))
    if start and end and start.year!=end.year:
        known=False;expected_tax=None;notes.append(issue('iit_cross_year','跨年记录需分所得年度及月份核验，不能用单一年份或空数据认定差额'))
    if end and end>date.fromisoformat(context['as_of']):known=False;expected_tax=None;notes.append(issue('iit_future_period','所属期尚未结束，仅能核当前已记账部分'))
    if any(g['income_type']=='unknown' for g in relevant):known=False;expected_tax=None
    declared_income=sum((D(f.tax_basis) for f in peers),ZERO);declared_tax=sum((D(f.tax_amount) for f in peers),ZERO)
    comparison='matched'
    if any(i['level']!='info' for i in notes) or not known:comparison='review'
    if not start or not end or start>end or not supported:comparison='unavailable'
    # 无完整证据时不把未知金额直接判成漏报；已识别完整范围才比较收入和税额。
    if known and start and end and start<=end:
        if abs(expected_income-declared_income)>=CENT:
            comparison='mismatch';notes.append(issue('iit_income_mismatch',f'同项目同期间申报收入合计{declared_income}，已识别账内税前所得{expected_income}；零税款不等于零收入，请核申报收入栏与个人明细'))
        if expected_tax is not None and abs(expected_tax-declared_tax)>=CENT:
            comparison='mismatch';notes.append(issue('iit_tax_mismatch',f'申报税额合计{declared_tax}，按各个人分别计算的账内候选税额{expected_tax}；请核完整收入、已缴及允许扣除，不按总金额合并扣一次800'))
    basis='以本企业扣缴义务人视角，按明确个人/所得类别/账内付款月分别测算；本系统个税“计税依据”核对申报收入额，不是扣除后的应纳所得额。仅账内合计一致不证明全员明细和正式回执已核验。'
    if scope=='全部所得' and not filing.tax_item:notes.append(issue('iit_scope_unspecified','历史记录未明确所得项目；本次暂核全部已识别账内个人所得，正式项目请按回执选择','info'))
    return dict(filing_id=filing.id,tax_type='iit',tax_type_label='个人所得税',tax_item=scope,period=filing.period,status=filing.status,tax_amount=money(filing.tax_amount),paid_amount=money(filing.paid_amount),expected_sub_account='应交个人所得税',
                account_balance=money(expected_tax) if expected_tax is not None else None,current_balance=0,comparison_status=comparison,group_tax_amount=money(declared_tax),group_filing_ids=[f.id for f in peers],comparison_basis=basis,issues=notes,
                income_comparison=dict(expected_income=money(expected_income),declared_income=money(declared_income),estimated_tax=money(expected_tax) if expected_tax is not None else None,expected_tax=money(expected_tax) if expected_tax is not None else None,formula="；".join(dict.fromkeys(g["formula"] for g in relevant)),declared_tax=money(declared_tax),groups=relevant,scope=scope,basis=basis,ready=known,sources=SOURCES))
