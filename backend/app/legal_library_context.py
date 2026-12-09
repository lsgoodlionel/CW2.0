"""法规主题关系及可读实现链。主题归组不创造法律从属关系或现行效力。"""
import ast
import hashlib
from pathlib import Path

ROOT = Path(__file__).parent

# 明确是同文多入口/主文与附件的关系才登记父项；其余只做主题归组。
RELATIONS = [
    ('law_1298b5a21430', 'law_55e41bf3be32', '同文其他入口'),
    ('law_ab7f7c762295', 'law_55e41bf3be32', '同文其他入口'),
    ('law_6db5276dc737', 'law_a44b336012fc', '同文转载入口'),
    ('law_ab84fee4b196', 'law_20ed019723c0', '同文其他入口'),
    ('law_339f1da2a68b', 'law_2cf1eeac6e1f', '同文其他入口'),
    ('law_32953386d151', 'enterprise_revenue', '同准则其他入口'),
    ('law_3d6c305eeb7f', 'enterprise_revenue', '同准则其他入口'),
    ('law_eb3c6b0d3eac', 'law_4c8a409a2b03', '同准则其他入口'),
    ('law_aea28ac868cd', 'law_4c8a409a2b03', '修订发布入口'),
    ('law_7d0290b78603', 'law_6792456cbb06', '同准则其他入口'),
    ('law_d5ec669a2d37', 'law_6792456cbb06', '后续修订，按分批施行日期适用'),
    ('law_952740342a7c', 'law_a16b88b8f099', '配套格式附件'),
    ('law_a3c581e790a2', 'law_a16b88b8f099', '历史格式，非新文件附件'),
    ('small_appendix', 'small_standard', '准则附录：科目、账务处理及报表'),
    ('law_e66bc70a04bd', 'law_4ffa2dc1d619', '应用指南附录转载'),
    ('law_d82b41c0b046', 'vat_accounting', '同文其他入口'),
    ('law_23cac5a161a5', 'vat_accounting', '同文其他入口'),
    ('law_ec584d1b75af', 'law_5ec3768e4123', '同文其他入口'),
    ('law_6289b3e29e27', 'law_5ec3768e4123', '附件22：披露内容'),
    ('law_e2aae9692044', 'law_5ec3768e4123', '配套附件23：监管报表'),
    ('law_0c9e748ebbcb', 'law_5ec3768e4123', '实施通知，独立规范文件'),
    ('law_002d90ce192b', 'law_bcb88252b9cd', '配套监管规则第3号'),
    ('law_00345980fe15', 'law_bcb88252b9cd', '配套监管规则第4号'),
    ('law_60271b9b7800', 'law_bcb88252b9cd', '配套监管规则第9号'),
    ('law_8b8d63e42a92', 'law_bcb88252b9cd', '配套监管规则第2号'),
    ('law_f11fbd6b53dc', 'law_bcb88252b9cd', '配套监管规则第8号'),
    ('law_cccf3fc40f91', 'law_bcb88252b9cd', '配套监管规则第10号'),
    ('law_c960136d757c', 'law_bcb88252b9cd', '配套报表附件'),
    ('law_8a84d56311da', 'law_bcb88252b9cd', '配套集团报表附件'),
    ('law_92cae4a2f225', 'law_bcb88252b9cd', '过渡期通知，效力期间另核'),
    ('law_bb57c93a0a08', 'law_bcb88252b9cd', '后续优化通知，独立规范文件'),
    ('law_639476a62e2b', 'law_1958877ce5a0', '技术命名空间关联标准，非法律文件'),
]


def topic(title):
    for words, group in [
        (('研发', 'A107012'), ('税务 / 研发与加计扣除', '研发财务归集与税前加计扣除')),
        (('印花',), ('税务 / 印花税', '印花税法、税源登记与优惠')),
        (('个人所得', '扣缴申报', '工资', '汽车出租', '累计扣除'), ('税务 / 个人所得税', '个人支付、扣缴与申报')),
        (('增值税', '红字', '数电'), ('税务 / 增值税及发票', '增值税法律、会计处理与发票')),
        (('企业所得', 'A100000', 'A105000', '税前扣除', '招待费', '小微', '教育经费'), ('税务 / 企业所得税', '所得税、年度申报与税前扣除')),
        (('附加', '教育投入'), ('税务 / 附加税费', '城建税与教育附加')),
        (('偿付', '保险风险', '寿险', '最低资本', '压力测试'), ('金融行业 / 保险偿付能力', '偿付能力监管规则（Ⅱ）及配套文件')),
        (('商业银行',), ('金融行业 / 银行资本与披露', '商业银行资本管理及披露附件')),
        (('证券公司',), ('金融行业 / 证券风险管理', '证券公司风险控制及计算标准')),
        (('保险',), ('金融行业 / 保险会计与估值', '保险合同、财务报表与资产负债管理')),
        (('合并', '企业合并', '在其他主体', '关联方'), ('会计 / 合并与权益披露', '合并、关联方及持股披露')),
        (('财务报表', '列报', '现金流量'), ('会计 / 报表与列报', '法定财务报表、格式及列报')),
        (('电子', '信息化', '软件', 'XBRL'), ('会计 / 电子凭证与信息化', '电子凭证、数据标准及软件控制')),
        (('小企业',), ('会计 / 小企业准则与科目', '小企业准则、科目及账务处理')),
        (('收入',), ('会计 / 企业准则与业务案例', '收入确认、合同与配套案例')),
        (('租赁',), ('会计 / 企业准则与业务案例', '租赁确认与计量')),
        (('会计法', '基础工作', '岗位'), ('会计 / 基础工作与内控', '会计法、基础工作及岗位内控')),
        (('科目', '应用指南', '基本准则'), ('会计 / 科目与准则体系', '企业基本准则、指南及科目')),
    ]:
        if any(word in title for word in words):
            return group
    return ('会计 / 专项准则与解释', '专项确认计量、解释及实施资料')


def organize(documents):
    by_id = {d['id']: d for d in documents}
    parents = {child: (parent, role) for child, parent, role in RELATIONS}
    for d in documents:
        main = d
        seen = set()
        while main['id'] in parents and main['id'] not in seen:
            seen.add(main['id'])
            main = by_id.get(parents[main['id']][0], main)
        subject, family = topic(main['title'])
        d['organization'] = dict(topic=subject, family=family,
                                 role=parents.get(d['id'], ('', '独立文件／主题参考'))[1],
                                 note='主题目录用于连续阅读，不改变发文机关、法律层级、准则范围或适用日期；只有明确的同文、附件及修订关系单列。')
        d['relations'] = []
    for child, parent, role in RELATIONS:
        if child in by_id and parent in by_id:
            by_id[child]['relations'].append(dict(document_id=parent, relationship=role, direction='关联主项'))
            by_id[parent]['relations'].append(dict(document_id=child, relationship=role, direction='关联资料'))


def _profile(path):
    if path.startswith('transaction_'):
        return ('本企业账户绑定、已验签资金明细、原账单哈希、精确类型规则和已生成凭证', '核企业及账单来源，按资金流水编号去重；通知仅触发权威查询，明确资金方向后匹配唯一规则，缺业务事实不猜收入/税额；草稿复核后方可按原凭证流程过账。', '原始账单、同步进度、借贷草稿与重复/冲突/缺证例外', '/settings/transactions', '企业信息 → 自动交易对接；记账凭证 → 根据交易接口信息自动生成凭证')
    if path == 'personal_income_tax.py':
        return ('已过账支付、收款个人、所得项目、月份及申报回执', '识别所得和排除借款/报销等非所得；按人、所得及月份归集，有必要事实才测算，再比较申报收入与税额。', '个人支付候选、公式、缺证原因和申报差异', '/tax', '税务管理 → 申报记录 → 联动审查 → 个人支付与个税')
    if path in ('stamp_contract_review.py', 'stamp_items.py', 'tax_reconcile.py'):
        return ('合同书立日期/金额/税目、已过账税费分录及税务申报起止期', '区分税目和计提/缴款；同税目同期间合计核对，合同凭证仅按明确关联或完整编号定位，缺证不判一致。', '期间合计、合同税源候选、差异及补证提示', '/tax', '税务管理 → 申报记录 → 联动审查')
    if path in ('tax_report.py', 'rd_audit.py', 'vat_review.py'):
        return ('申报年度/季度、已过账分录、辅助账、资格及有依据的调整参数', '依申报行次和归集范围取数，执行对应限额/比例及账表交叉核验；事实不足或口径冲突保留待核。', '预填报表、公式来源、风险与核验方法', '/tax', '税务管理 → 应纳税报表／增值税核对')
    if path.startswith(('account_', 'seed_', 'subaccounts_', 'financial_')):
        return ('企业准则/行业、当前科目与明细、版本规则和历史使用情况', '按名称、类别及业务含义匹配准则和规则；区分系统预设与企业例外，变更先预览并保持历史对象关联。', '匹配建议、规则覆盖、迁移预览及例外清单', '/financial-rules', '系统管理 → 财务规则模板；会计科目')
    if path.startswith(('intake_', 'settlement_')):
        return ('原件字段及原文证据、本企业身份、多附件关系、结算和历史业务事实', '先提取并核身份方向，再按场景、科目及结算证据校验；规则/模型仅提供候选，证据不足或重复冲突不自动过账。', '分组候选、完整凭证草稿或需补证例外', '/intake', '智能收集 → 上传／整组原件／例外处理')
    if path.startswith(('consolid', 'complex_', 'group_')):
        return ('各主体报表、控制关系、持股变动日期、内部交易及调整底稿', '依控制/持股期间、交易性质和对应模板完成抵销、分段和复算，缺范围或依据时阻止真实签收。', '合并底稿、分段四表、抵销与交叉核验', '/reports', '财务报表 → 合并报表／工作底稿')
    if path.startswith(('regulatory_', 'insurance_', 'valuation_', 'advanced_', 'bank_', 'sector_')):
        return ('企业行业、适用期间、监管/估值模板与经核实的明细参数', '先核行业和模板适用性，再按选定模型/表内公式计算及核验；模型示例不代替精算或监管专业判断。', '行业专表、估值底稿、明细与适用性核验', '/reports', '财务报表 → 行业专表／估值／监管明细')
    if path.startswith(('report', 'enterprise_', 'statutory_')):
        return ('企业准则及年度、已过账分录、报表事实和披露依据', '按适用准则归集科目及行次，区分可算金额和需补披露事实，执行表间关系与签收门槛。', '法定报表、附注、来源解释及待补事实', '/reports', '财务报表 → 法定报表／附注／报表包')
    if path.startswith(('ledger', 'voucher', 'auth_', 'workflow_', 'company_')):
        return ('凭证附件、账簿数据、人员职责和操作权限', '在权限与审核流程下维护证据关联和历史追溯；条文提供控制原则，技术容差并非法定阈值。', '账簿/附件归档或审核与访问控制结果', '/vouchers', '凭证、账簿及系统管理相应业务入口')
    return ('本条依据对应的业务数据与已确认事实', '依据下方“本条具体使用方式”调用实现模块；工程启发式不等于法定结论。', '候选、校验或业务说明，按实际调用流程返回', '/financial-rules', '对应业务模块；法规目录只读核查')


def explain(usages):
    cache = {}
    for usage in usages:
        traces = []
        for path in usage['paths']:
            if path not in cache:
                source = ROOT / path
                raw = source.read_bytes()
                nodes = ast.parse(raw).body
                functions = [dict(name=n.name, line=n.lineno, end_line=n.end_lineno,
                                  purpose=(ast.get_docstring(n) or '实现步骤请结合本条使用方式及调用方核查；不把函数存在当作条文已执行。')[:300])
                             for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                inputs, steps, outputs, route, screen = _profile(path)
                cache[path] = dict(path=path, sha256=hashlib.sha256(raw).hexdigest(), inputs=inputs,
                                   decision=steps, outputs=outputs, route=route, screen=screen, functions=functions)
            traces.append(cache[path])
        usage['implementation_trace'] = traces
        usage['translation_note'] = '条文约束 → 本条使用方式 → 实现模块/函数 → 业务结果。下列为模块级实现链，不表示每个函数都执行此条文；正则、相似度、模型置信度和容差属于产品工程判断。'
