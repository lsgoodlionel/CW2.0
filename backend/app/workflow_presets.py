"""系统审批预设目录；不复制任何企业的真实人员ID或按单审核轨迹。"""
from sqlalchemy import select
from . import models

MARKER = '系统预设审批：按企业责任岗位匹配，保留企业自定义和停用设置'
CATALOG = (
    ('general', '通用事项审批', [('事项管理授权','any')], '其他经营事项，由企业管理层授权'),
    ('expense_apply', '费用申请审批流程', [('部门负责人审批','department_head'),('分管/管理层审批','any')], '发生支出前的费用申请'),
    ('expense', '费用报销审批流程', [('部门负责人审批','department_head'),('财务审核','finance')], '报销费用及凭证审核'),
    ('contract', '合同签订审批', [('合同财务与税务审核','finance'),('合同管理授权','any')], '签约前财务税务审核及经营授权'),
    ('tax', '税务申报审核', [('申报依据及税款审核','finance')], '申报数据、账务和回执核对，不代表已向税局报送'),
    ('voucher', '凭证入账财务审核', [('原件、分录及入账授权','finance')], '可复用同人明确同意的当前有效来源核对'),
    ('voucher_large', '大额凭证分级授权', [('原件、分录及入账授权','finance'),('大额事项管理授权','voucher_authority')], '达到企业阈值后，保留单独的大额管理授权'),
    ('transaction_review', '交易来源核对', [('核对原账单与已保存分录','finance')], '按每张凭证生成并指派，不将历史核对记录复制为共享模板'),
)


def ensure_defaults(db):
    from .voucher_approval import ensure_defaults as entry_defaults
    changed = entry_defaults(db)
    for kind, name, steps, _ in CATALOG:
        if kind in ('voucher','voucher_large','transaction_review'): continue
        if db.scalar(select(models.WorkflowDefinition.id).where(models.WorkflowDefinition.biz_type==kind).limit(1)): continue
        definition=models.WorkflowDefinition(name=name+'（系统预设）',biz_type=kind,is_active=True,note=MARKER)
        definition.steps=[models.WorkflowStep(step_no=i,name=title,approver_type=role) for i,(title,role) in enumerate(steps,1)]
        db.add(definition);changed+=1
    db.flush();return changed


def catalog(db):
    rows=[]
    for kind,name,steps,description in CATALOG:
        definitions=list(db.scalars(select(models.WorkflowDefinition).where(models.WorkflowDefinition.biz_type==kind)))
        rows.append(dict(biz_type=kind,name=name,description=description,
            per_voucher=kind=='transaction_review',definitions=len(definitions),
            enabled=any(d.is_active for d in definitions) if kind!='transaction_review' else True,
            steps=[dict(name=title,approver_type=role) for title,role in steps]))
    return rows
