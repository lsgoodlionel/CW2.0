"""按准则、行业和法定生效时间说明现有报表的适用范围。"""
from fastapi import HTTPException

GENERAL_SOURCE = 'https://kjs.mof.gov.cn/zhengcefabu/201905/t20190510_3254992.htm'
BIOLOGICAL_SOURCE = 'https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46212.htm'
PRESENTATION_SOURCE = 'https://kjs.mof.gov.cn/zhengcefabu/202608/t20260805_3994927.htm'

INDUSTRY_DISCLOSURES = {
    'agriculture': ('生物资产', ['消耗性/生产性/公益性生物资产分类', '生产性生物资产使用寿命、残值、折旧及减值', '存货与生物资产变动、受限资产及补助']),
    'construction': ('建筑施工', ['按合同列示合同资产、合同负债及减值', '履约进度、交易价格及可变对价', '合同成本摊销期间与流动性分类']),
    'logistics': ('物流运输', ['运输收入确认及结算时点', '运输设备、折旧和租赁', '燃油、人工及运输成本归集']),
    'trade': ('商贸', ['收入确认、主要责任人与代理人判断', '存货计价、跌价和在途商品', '客户/供应商余额及信用减值']),
    'technology': ('科技信息', ['服务履约及合同结算', '研发费用与开发支出资本化判断', '无形资产、软件服务及摊销']),
    'general': ('一般非金融企业', ['重要会计政策和估计', '资产负债项目明细、流动性及减值', '关联方、承诺、或有事项及资产负债表日后事项']),
}


def profile(company, year, listing_status='unspecified'):
    from .financial_rules import _industry
    industry = _industry(company)
    is_financial = industry in {'finance', 'insurance'} or any(
        word in (company.industry or '').lower() for word in ('银行','金融','保险','证券','信托','finance','insurance'))
    title, disclosures = INDUSTRY_DISCLOSURES.get(industry, INDUSTRY_DISCLOSURES['general'])
    effective = {'cross_listed': 2027, 'domestic_listed': 2029, 'nonlisted': 2030}.get(listing_status)
    reasons = []
    if company.accounting_standard != '企业会计准则': reasons.append('当前账套未选择企业会计准则')
    if is_financial: reasons.append('金融、保险企业须按专用报表格式列报，当前一般企业核对表不适用')
    if not 2019 <= year < 2030: reasons.append('当前格式仅覆盖2019至2029年度')
    if company.currency not in ('人民币','CNY','RMB'): reasons.append('当前格式仅覆盖人民币报表')
    if year >= 2027 and effective is None: reasons.append('须核实企业上市类别及是否提前执行财会〔2026〕11号，才能确定旧格式是否仍适用')
    if effective is not None and year >= effective: reasons.append('本企业已进入财会〔2026〕11号法定执行年度，当前旧格式不可沿用')
    if listing_status == 'early_adopter': reasons.append('企业已提前执行财会〔2026〕11号，当前旧格式不可沿用')
    return dict(industry=industry, industry_label=title, standard=company.accounting_standard,
        format='财会〔2019〕6号附件2', usable=not reasons, blockers=reasons,
        review_only=True, filing_ready=False,
        required_statements=['资产负债表','利润表','现金流量表','所有者权益变动表','附注'],
        required_disclosures=list(disclosures),
        sources=[dict(title='一般企业财务报表格式', url=GENERAL_SOURCE),
                 dict(title='财会〔2026〕11号分批执行及提前执行',url=PRESENTATION_SOURCE)] +
                ([dict(title='生物资产准则',url=BIOLOGICAL_SOURCE)] if industry=='agriculture' else []),
        listing_status=listing_status, mandatory_new_format_year=effective)


def require_profile(company, year, listing_status='unspecified'):
    result=profile(company,year,listing_status)
    if not result['usable']:
        raise HTTPException(409,'；'.join(result['blockers']))
    return result
