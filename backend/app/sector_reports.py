"""金融专用年报核对底稿。科目语义归集，组合计量与现金流证据不足不填零。"""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .database import get_db
from .financial_rules import _tenant
from .report_disclosures import _read

FINANCIAL_SOURCE = 'https://kjs.mof.gov.cn/gongzuotongzhi/201812/P020181227598151630019.pdf'
INSURANCE_SOURCE = 'https://kjs.mof.gov.cn/zhengcefabu/202212/P020221230621221738072.pdf'
ZERO = Decimal('0')
EQUITY_MOVEMENTS = ['上年年末余额','会计政策变更','前期差错更正','其他期初调整','本年年初余额','本年增减变动金额','综合收益总额','所有者投入和减少资本','所有者投入的普通股','其他权益工具持有者投入资本','股份支付计入所有者权益的金额','其他资本投入减少','利润分配','提取盈余公积','提取一般风险准备','对所有者的分配','其他利润分配','所有者权益内部结转','资本公积转增资本','盈余公积转增资本','盈余公积弥补亏损','设定受益计划变动额结转留存收益','其他综合收益结转留存收益','其他内部结转','本年年末余额']
EQUITY_COLUMNS = ['实收资本（或股本）','其他权益工具-优先股','其他权益工具-永续债','其他权益工具-其他','资本公积','库存股','其他综合收益','盈余公积','一般风险准备','未分配利润','所有者权益合计']
# 项目名称来自官方格式；专用项目按行业筛选，不把已有一般企业科目当金融许可证。
_COMMON_ASSETS = '拆出资金 衍生金融资产 应收款项 合同资产 买入返售金融资产 持有待售资产 交易性金融资产 债权投资 其他债权投资 其他权益工具投资 长期股权投资 投资性房地产 固定资产 在建工程 无形资产 递延所得税资产 其他资产'.split()
_COMMON_LIABILITIES = '短期借款 拆入资金 交易性金融负债 衍生金融负债 卖出回购金融资产款 应付职工薪酬 应交税费 应付款项 合同负债 持有待售负债 预计负债 长期借款 应付债券 递延所得税负债 其他负债'.split()
_EQUITY = '实收资本（或股本） 其他权益工具 资本公积 库存股 其他综合收益 盈余公积 一般风险准备 未分配利润'.split()
_COMMON_INCOME = '利息收入 手续费及佣金收入 投资收益 净敞口套期收益 其他收益 公允价值变动收益 汇兑收益 其他业务收入 资产处置收益'.split()
_COMMON_EXPENSE = '利息支出 手续费及佣金支出 税金及附加 业务及管理费 信用减值损失 其他资产减值损失 其他业务成本'.split()
_CASH_COMMON = {
    '经营流入': '销售商品、提供劳务收到的现金 向其他金融机构拆入资金净增加额 拆入资金净增加额 收到其他与经营活动有关的现金'.split(),
    '经营流出': '拆出资金净增加额 支付给职工及为职工支付的现金 支付的各项税费 支付其他与经营活动有关的现金'.split(),
    '投资流入': '收回投资收到的现金 处置固定资产、无形资产和其他长期资产收回的现金净额 收到其他与投资活动有关的现金'.split(),
    '投资流出': '投资支付的现金 购建固定资产、无形资产和其他长期资产支付的现金 支付其他与投资活动有关的现金'.split(),
    '筹资流入': '吸收投资收到的现金 取得借款收到的现金 发行债券收到的现金 收到其他与筹资活动有关的现金'.split(),
    '筹资流出': '偿还债务支付的现金 分配股利、利润或偿付利息支付的现金 支付其他与筹资活动有关的现金'.split(),
}
ALIASES = {
    '货币资金': '库存现金 银行存款 其他货币资金', '现金及存放中央银行款项': '库存现金 存放中央银行款项',
    '应收款项': '应收账款 应收票据', '应付款项': '应付账款 应付票据',
    '实收资本（或股本）': '实收资本 股本', '未分配利润': '本年利润 利润分配 未分配利润',
    '固定资产': '固定资产 累计折旧 固定资产减值准备 固定资产清理',
    '无形资产': '无形资产 累计摊销 无形资产减值准备',
    '投资性房地产': '投资性房地产 投资性房地产累计折旧 投资性房地产累计摊销 投资性房地产减值准备',
    '发放贷款和垫款': '贷款 发放贷款和垫款 贷款损失准备',
    '债权投资': '债权投资 债权投资减值准备',
    '长期股权投资': '长期股权投资 长期股权投资减值准备',
    '合同资产': '合同资产 合同资产减值准备',
    '使用权资产': '使用权资产 使用权资产累计折旧 使用权资产减值准备',
    '公允价值变动收益': '公允价值变动损益', '净敞口套期收益': '净敞口套期损益',
    '资产处置收益': '资产处置损益 资产处置收益', '其他资产减值损失': '资产减值损失',
    '业务及管理费': '业务及管理费 管理费用',
    '保险服务费用': '保险合同赔付和费用 亏损保险合同损益',
    '承保财务损失': '承保财务损益', '分出再保险财务收益': '分出再保险财务损益',
}


def catalog(sector):
    if sector not in {'bank', 'securities', 'insurance'}:
        raise HTTPException(422, '行业须为银行、证券或保险')
    assets=list(_COMMON_ASSETS);liabilities=list(_COMMON_LIABILITIES)
    income=list(_COMMON_INCOME);expense=list(_COMMON_EXPENSE)
    cash={k:list(v) for k,v in _CASH_COMMON.items()}
    if sector=='bank':
        assets=['现金及存放中央银行款项','存放同业款项','贵金属','发放贷款和垫款',*assets]
        liabilities+=['向中央银行借款','同业及其他金融机构存放款项','吸收存款']
        cash['经营流入']+=['客户存款和同业存放款项净增加额','向中央银行借款净增加额']
        cash['经营流出']+=['客户贷款及垫款净增加额','存放中央银行和同业款项净增加额']
    else: assets=['货币资金',*assets]
    if sector=='securities':
        assets+=['结算备付金','融出资金','存出保证金']
        liabilities+=['应付短期融资款','代理买卖证券款','代理承销证券款']
        cash['经营流入']+=['代理买卖证券收到的现金净额']
    if sector=='insurance':
        assets+=['保险合同资产','分出再保险合同资产','存出资本保证金','使用权资产']
        liabilities+=['预收保费','保险合同负债','分出再保险合同负债','租赁负债']
        income.remove('手续费及佣金收入');income.insert(0,'保险服务收入')
        expense=['保险服务费用','分出保费的分摊','摊回保险服务费用','承保财务损失','分出再保险财务收益',*expense]
        cash['经营流入']+=['收到签发保险合同保费取得的现金','收到分入再保险合同的现金净额']
        cash['经营流出']+=['支付签发保险合同赔款的现金','支付分出再保险合同的现金净额','保单质押贷款净增加额','支付手续费及佣金的现金']
        cash['投资流入']+=['取得投资收益和利息收入收到的现金'];cash['投资流出']+=['返售业务资金净增加额']
        cash['筹资流入']+=['回购业务资金净增加额']
    else:
        cash['经营流入']+=['收取利息、手续费及佣金的现金','回购业务资金净增加额']
        cash['经营流出']+=['为交易目的而持有的金融资产净增加额','返售业务资金净增加额','支付利息、手续费及佣金的现金']
        cash['投资流入']+=['取得投资收益收到的现金']
    return dict(asset=assets,liability=liabilities,equity=list(_EQUITY),income=income,expense=expense,cash=cash)


def _sector(company):
    name=(company.industry or '').lower()
    for key, words in [('insurance',('保险','insurance')),('securities',('证券','securities')),('bank',('银行','bank'))]:
        if any(w in name for w in words):return key
    raise HTTPException(409,'请在企业信息明确银行、证券或保险行业；不能把一般企业自动转换为金融企业')


def build_sector_report(db, year, sector=None):
    tenant=_tenant()
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    if not company or company.accounting_standard!='企业会计准则':
        raise HTTPException(409,'金融专表须先明确企业信息和企业会计准则')
    actual=_sector(company)
    if sector and sector!=actual:raise HTTPException(409,'请求行业与企业信息不一致')
    if company.currency not in ('人民币','CNY','RMB'):raise HTTPException(409,'当前专表核对底稿仅支持人民币')
    if not (2023 if actual=='insurance' else 2019)<=year<=2026:
        raise HTTPException(409,'当前已核验专用格式仅覆盖银行证券2019—2026年、保险2023—2026年，其他年度须先核实适用格式')
    groups=catalog(actual);source=INSURANCE_SOURCE if actual=='insurance' else FINANCIAL_SOURCE
    start=date(year,1,1);end=date(year,12,31)
    balances=defaultdict(lambda:[ZERO,ZERO]);movements=defaultdict(lambda:[ZERO,ZERO]);refs=defaultdict(list)
    stmt=select(models.VoucherEntry,models.Voucher,models.Account).join(models.Voucher,models.Voucher.id==models.VoucherEntry.voucher_id).join(models.Account,models.Account.id==models.VoucherEntry.account_id).where(
        models.VoucherEntry.tenant_id==tenant,models.Voucher.tenant_id==tenant,models.Account.tenant_id==tenant,
        models.Voucher.status=='posted',models.Voucher.voucher_date<=end)
    ledger_rows=db.execute(stmt).all()
    closing_groups=defaultdict(list)
    for entry,voucher,account in ledger_rows:closing_groups[voucher.id].append(account)
    closing_ids={ident for ident,accounts in closing_groups.items()
                 if any(a.name=='本年利润' and a.category=='equity' for a in accounts)
                 and all(a.category=='profit' or (a.name=='本年利润' and a.category=='equity') for a in accounts)}
    for entry,voucher,account in ledger_rows:
        key=(account.category,account.name);value=entry.debit-entry.credit
        if voucher.voucher_date<start:balances[key][1]+=value
        balances[key][0]+=value
        if voucher.id not in closing_ids:
            if voucher.voucher_date>=start:movements[key][0]+=value
            if date(year-1,1,1)<=voucher.voucher_date<start:movements[key][1]+=value
        refs[key].append(dict(voucher_id=voucher.id,voucher_no=voucher.voucher_no,entry_id=entry.id,account_id=account.id))
    mapped=set();rows=[];sheets=[];pending=[];totals=defaultdict(lambda:[ZERO,ZERO])
    for category in ('asset','liability','equity','income','expense'):
        for item in groups[category]:
            account_category='profit' if category in ('income','expense') else category
            names=ALIASES.get(item,item).split();keys=[(account_category,n) for n in names]
            relevant=[k for k in keys if k in balances];mapped.update(relevant)
            data=movements if category in ('income','expense') else balances
            sign=-1 if category in ('liability','equity','income') or item in {'摊回保险服务费用','分出再保险财务收益'} else 1
            values=[sum((data[k][i] for k in keys),ZERO)*sign for i in (0,1)]
            special=actual=='insurance' and item in {'保险合同资产','分出再保险合同资产','保险合同负债','分出再保险合同负债'}
            status='pending_portfolio' if special else 'ledger' if relevant else 'no_account'
            if special:
                values=[None,None];pending.append(dict(item=item,reason='须按保险合同组合分别借贷判断并核实计量底稿，不能将总账跨组合净额抵销'))
            elif not relevant:
                values=[None,None];pending.append(dict(item=item,reason='未设置可唯一对应的科目；请确认不适用或补充明细，不能当作零额已核实'))
            if not special and relevant:
                factor=-1 if item in {'库存股','摊回保险服务费用','分出再保险财务收益'} else 1
                for i in (0,1):totals[category][i]+=values[i]*factor
            rows.append(dict(item=item,category=category,current=None if values[0] is None else str(values[0]),previous=None if values[1] is None else str(values[1]),status=status,
                source_accounts=names,sources=[r for k in relevant for r in refs[k]],formula='本期借贷净发生额' if category in ('income','expense') else '截止期末借贷净余额；按项目方向列报',source_url=source))
    balance_rows=[r for r in rows if r['category'] not in ('income','expense')]
    detail_labels=['应付债券：优先股','应付债券：永续债','其他权益工具：优先股','其他权益工具：永续债']
    if actual=='securities':detail_labels+=['货币资金：客户资金存款','结算备付金：客户备付金']
    for item in detail_labels:balance_rows.append(dict(item=item,category='disclosure',current=None,previous=None,status='pending_breakdown',formula='须对应金融工具合同或客户资金明细，不能凭总账猜测',source_url=source))
    for item in ['资产总计','负债合计','所有者权益合计','负债和所有者权益总计']:
        balance_rows.append(dict(item=item,category='total',current=None,previous=None,status='pending_completeness',formula='须核实全部适用项目及未结转损益后计算，不能只合计已识别部分冒充完整报表',source_url=source))
    sheets.append(dict(title='资产负债表',rows=balance_rows))
    profit=[r for r in rows if r['category'] in ('income','expense')]
    for i,key in enumerate(('current','previous')):
        totals['profit'][i]=totals['income'][i]-totals['expense'][i]
    profit.append(dict(item='营业利润（已映射部分）',category='calculated',status='partial',current=str(totals['profit'][0]),previous=str(totals['profit'][1]),formula='营业总收入－营业总支出（摊回及再保险财务收益作减项）',sources=[],source_url=source))
    details=['营业总收入','营业总支出','营业利润','营业外收入','营业外支出','利润总额','所得税费用','净利润','持续经营净利润','终止经营净利润','其他综合收益的税后净额','不能重分类进损益的其他综合收益','重新计量设定受益计划变动额','权益法下不能转损益的其他综合收益','其他权益工具投资公允价值变动','企业自身信用风险公允价值变动','将重分类进损益的其他综合收益','权益法下可转损益的其他综合收益','其他债权投资公允价值变动','金融资产重分类计入其他综合收益的金额','其他债权投资信用损失准备','现金流量套期储备','外币财务报表折算差额','综合收益总额','基本每股收益','稀释每股收益','对联营企业和合营企业的投资收益','以摊余成本计量的金融资产终止确认产生的收益']
    if actual=='securities':details+=['经纪业务手续费收入','投资银行业务手续费收入','资产管理业务手续费收入','经纪业务手续费支出','投资银行业务手续费支出','资产管理业务手续费支出']
    if actual=='insurance':details+=['不能转损益的保险合同金融变动','可转损益的保险合同金融变动','可转损益的分出再保险合同金融变动']
    for item in details:profit.append(dict(item=item,category='disclosure',current=None,previous=None,status='pending_breakdown',formula='须核实损益分部、OCI、股份及计量明细；本轮不将缺失事实默认为零',source_url=source))
    sheets.append(dict(title='利润表',rows=profit))
    sheets.append(dict(title='现金流量表',rows=[dict(item=label,category=group,current=None,previous=None,status='pending_cash_evidence',formula='按逐笔现金流及净额列报条件归集，不能以总账余额推算',source_url=source) for group,labels in groups['cash'].items() for label in labels]))
    cash_sheet=sheets[-1]
    for activity in ('经营','投资','筹资'):
        for suffix in ('活动现金流入小计','活动现金流出小计','活动产生的现金流量净额'):
            cash_sheet['rows'].append(dict(item=activity+suffix,category='total',current=None,previous=None,status='pending_cash_evidence',formula='须完成该类现金流逐笔核验再合计',source_url=source))
    for item in ('汇率变动对现金及现金等价物的影响','现金及现金等价物净增加额','期初现金及现金等价物余额','期末现金及现金等价物余额'):
        cash_sheet['rows'].append(dict(item=item,category='total',current=None,previous=None,status='pending_cash_evidence',formula='核定现金及现金等价物范围、外币影响及期初期末勾稽',source_url=source))
    sheets.append(dict(title='所有者权益变动表',columns=EQUITY_COLUMNS,rows=[dict(item=label,category='equity',current=None,previous=None,cells={c:None for c in EQUITY_COLUMNS},previous_cells={c:None for c in EQUITY_COLUMNS},status='pending_equity_movements',formula='按权益变动事项分类并与期初期末勾稽',source_url=source) for label in EQUITY_MOVEMENTS]))
    statuses={'ledger':'账内自动取数','no_account':'待核实科目/不适用','pending_portfolio':'待核实合同组合','pending_breakdown':'待核实明细事实','pending_cash_evidence':'待核实现金流证据','pending_equity_movements':'待核实权益变动','pending_completeness':'待核实完整性','partial':'仅已映射部分，不是完整利润'}
    for sheet in sheets:
        for row in sheet['rows']:row['status_label']=statuses.get(row.get('status'),'待核对')
    unmapped=[dict(category=k[0],account_name=k[1],closing=str(v[0]),sources=refs[k]) for k,v in balances.items() if k not in mapped and any(v)]
    pending += [dict(item='现金流量表',reason='须核实现金等价物范围和金融业务逐笔现金流净额条件'),dict(item='权益变动及完整附注',reason='须补齐权益事项分类、金融工具风险披露及行业专用明细')]
    return dict(company=company.name,year=year,sector=actual,standard=company.accounting_standard,source_url=source,format='财会〔2022〕37号' if actual=='insurance' else '财会〔2018〕36号',sheets=sheets,pending=pending,unmapped_accounts=unmapped,
        checks={'已映射资产减负债权益（未含未结转损益及待确认项目）':str(totals['asset'][0]-totals['liability'][0]-totals['equity'][0])},
        catalog_counts={sheet['title']:len(sheet['rows']) for sheet in sheets},review_only=True,filing_ready=False,complete=False,
        limitations=['仅对名称及类别明确的已过账科目自动取数，未设置科目不等于该业务不适用','未实现完整金融工具计量、保险精算、组合层面列报与监管专表；该底稿不能替代法定报送'])


def sector_workbook(data):
    book=Workbook();cover=book.active;cover.title='适用范围'
    for row in [('企业',data['company']),('年度',data['year']),('专表行业',data['sector']),('格式',data['format']),('状态','核对底稿，禁止据此直接报送'),('官方来源',data['source_url'])]:cover.append(row)
    for text in data['limitations']:cover.append(('边界',text))
    for sheet in data['sheets']:
        ws=book.create_sheet(sheet['title']);ws.append(['项目','本期/期末','上期/期初','状态','公式','来源'])
        for row in sheet['rows']:ws.append([row['item'],row.get('current'),row.get('previous'),row.get('status'),row.get('formula'),row.get('source_url')])
    pending=book.create_sheet('待核对');pending.append(['项目','原因'])
    for row in data['pending']:pending.append([row['item'],row['reason']])
    for ws in book:
        for cells in ws:
            for cell in cells:
                if isinstance(cell.value,str):cell.data_type='s'
    stream=BytesIO();book.save(stream);return stream.getvalue()


router=APIRouter(prefix='/api/reports/sector',tags=['sector-reports'],dependencies=[Depends(_read)])


@router.get('')
def read_sector(year:int=Query(ge=2019,le=2100),sector:Literal['bank','securities','insurance']|None=None,db:Session=Depends(get_db)):
    return build_sector_report(db,year,sector)


@router.get('/export-excel')
def export_sector(year:int=Query(ge=2019,le=2100),sector:Literal['bank','securities','insurance']|None=None,db:Session=Depends(get_db)):
    return StreamingResponse(iter([sector_workbook(build_sector_report(db,year,sector))]),media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Content-Disposition':'attachment; filename="financial-sector-review.xlsx"'})
