"""随版本发布的结算证据目录。行业推荐不替代账套已批准规则。"""
from .financial_rules import _industry, _standard
from . import models
from sqlalchemy import select

SOURCES = {
    'accrual': dict(title='企业会计准则基本准则',url='https://www.mof.gov.cn/zcsjtsgb/gztsgb/201407/t20140723_3578373.htm',section='第九条，权责发生制'),
    'small': dict(title='小企业会计准则',url='https://kjs.mof.gov.cn/zhengcefabu/201111/P020111118325852319878.pdf',section='第八十八条，差错更正未来适用法'),
    'split': dict(title='企业所得税税前扣除凭证管理办法',url='https://www.chinatax.gov.cn/chinatax/n810341/n810765/n3359382/n3359444/c3730094/content.html',section='第十七至十九条，追补扣除及共同支出分割单'),
    'agency': dict(title='中华人民共和国民法典',url='https://www.stats.gov.cn/gk/tjfg/xgfxfg/202503/t20250312_1958939.html',section='第一百六十五条，书面授权事项、权限及期限'),
    'tax': dict(title='税收票证管理办法',url='https://fgk.chinatax.gov.cn/zcfgk/c100011/c5195225/content.html',section='第六条，税种、金额和所属期等要素'),
    'bank': dict(title='电子缴款凭证基本要素与用途',url='https://fgk.chinatax.gov.cn/zcfgk/c100012/c5194097/content.html',section='电子缴款凭证与银行对账核对后记账'),
}
# 下列证据清单是产品场景归纳，条文不逐项规定每种行业的业务流程。
ROWS = [
('fees','银行收费汇总发票','all','发票、同一账户各笔收费回单、完整流水及覆盖期间','跨期、共票、差额或已有扣费凭证先核对','完整唯一组可自动草稿；一般纳税人确认税务口径','split'),
('shared','多个企业共同承担费用','all','原发票、分割单、分摊约定、受益方及计量依据','分割单不能直接据以确认进项抵扣；关联方独立交易','原票、分割单及结算证据经核验后，生成本账套承担份额草稿，不跨租户记账','split'),
('utility','租赁水电物业分摊','all','租约、出租方收费凭证、表计读数或面积及分摊单','水电计量和企业分摊比例变动','办公水电等受益份额明确且三原件核验后，可生成当前账套草稿','split'),
('fuel_agent','油费报销委托代领','all','逐行油票、费用审批单、回单、已核验授权及完整收款账号','授权过期、撤销、金额或报销号不符','授权核验后完整组可自动草稿','agency'),
('agency_other','供应商委托第三方收款','all','合同、债权人授权、委托事项期限、银行账号和付款材料','代理人和合同方不一致不能只按金额处理','提供核对指引，当前不扩用油费授权','agency'),
('tax_clear','单税种已计提全额缴清','all','税种、税款所属期、缴款序号、银行扣款及已过账原计提','部分付款、多税种、退税及滞纳金另核对','强证据核销草稿并保存原凭证关联；明确逐行来源可处理15类常见税种，增值税按纳税人身份核对明细','tax'),
('tax_proof','完税证明补打或汇总','all','银行原始流水、系统税票号及原缴款记录','补打和文书式证明不得再次当作一笔付款','查重和证据指引','bank'),
('tax_late','税款与滞纳金合并扣款','all','税种明细、滞纳金明细及已计提余额','滞纳金不得混入原税额核销或自行推定税前扣除','明确多税种来源及税收滞纳金明细时分列草稿，联动A105000第20行；其他利息与罚款另核','tax'),
('accrual_pay','前期费用已计提后付款','all','明确原凭证号、已过账费用与应付分录、同供应商和成功回单','差额、分次付款、退款和已核销记录','支持按原分录分次核销，草稿占用余额，不重复计费','accrual'),
('prepaid','预付服务按月受益','all','预付原凭证、合同起止期、费用明细及已摊销记录','非整月、合同变更、减值及旧摊销余额','已有月度底稿；明确本期已履约零税额服务可按预付余额分次结转','accrual'),
('missing_invoice','已发生未到票与跨年补票','all','服务验收、合同、所属期、原计提和到票记录','会计差错处理与所得税追补扣除分开判断','保留原期核对提示，不自动重开历史期间','small'),
('advance','预付款、定金及押金','all','合同款项性质、付款流水、履约及退还条件','可退押金不得直接作为费用，定金与预付款分开','预付退款、预收退款可按原分录及成功回单核销；押金和定金另核','accrual'),
('trade','商贸采购分批收货付款','trade','订单、收货验收、发票、每笔付款及供应商明细','预付、尾款、折让、退货和运费需独立','共同订单全额场景可自动；明确原往来分录可办理分次结算并追踪剩额','accrual'),
('manufacture','生产采购与委外加工','manufacturing','材料验收、加工合同、出入库、发票和付款','材料成本、加工费和管理费用不可互相替代','材料验收模板加缺件指引','accrual'),
('technology','技术服务里程碑结算','technology','合同、履约验收、阶段金额、收付款及开票','仅开票不等于履约，研发资本化需额外依据','已有履约场景，阶段复杂分配需核对','accrual'),
('subscription','软件订阅及服务器月租','technology','服务月份、发票、供应商和付款回单','跨期预付、设备租赁及资本化条件','符合月租证据组自动草稿','accrual'),
('service','专业服务与劳务报酬','service','服务合同、验收、发票或合规外部凭证、付款','个人劳务代扣税与费用金额区分','合同及付款场景指引，复杂代扣转核对','split'),
('construction','工程进度和质保金','construction','工程计量、验收、进度款、质保金和合同','工程收入成本、预收和保留款须分别确认','证据目录及例外提示，不能套普通费用模板','accrual'),
('logistics','运输运费代垫及回单','logistics','运单、签收、发票、代垫清单和结算单','代收代付、运费和货款分开','当前给出匹配依据及缺件提示','accrual'),
('hospitality','住宿餐饮与平台净额结算','hospitality','订单消费记录、平台结算及手续费、退款和回单','平台净额不能直接认定总收入','证据目录，复杂平台拆分待核对','accrual'),
('agriculture','农业收购与补助结算','agriculture','收购单、数量质量、合规票据、补助依据和银行流水','生物资产、采购成本与政府补助分别处理','按已批准行业规则，缺件提示','accrual'),
('leasing','租赁分期与关联方付款','leasing','租约、标的用途、期间、发票、代收授权和流水','一般企业使用权资产及租赁负债不可一律费用化','按已批准费用化规则，其他情形核对','accrual'),
('energy','能源计量与暂估结算','energy','合同、计量单、结算价差、发票和付款','量价调整和保证金不可自动净额费用化','计量及期间依据提示','accrual'),
('finance','金融业务本金与收益','finance','合同、清算单、本金、收益及税费明细','本金、利息和手续费须拆分','一般银行收费可自动，金融机构专属业务待核对','accrual'),
('insurance','保险保费和理赔','insurance','保单、保险期间、理赔及手续费单和流水','保费受益期间、赔款及代理佣金分别核算','提供分期与结算依据提示','accrual'),
]

def catalog(db, tenant):
    company=db.scalar(select(models.CompanyInfo).where(models.CompanyInfo.tenant_id==tenant))
    return dict(industry=_industry(company),standard=_standard(company),rules=[dict(id=id,title=title,
        industries=industry.split(','),required=req,exceptions=exc,automation=auto,sources=[SOURCES[source]])
        for id,title,industry,req,exc,auto,source in ROWS])
