"""目录补齐策略：类别与余额方向明确的科目可建档，金融专项不默认启用。"""
from .seed_accounts import ACCOUNTS
from . import reports_cn

CATEGORIES={"资产":"asset","负债":"liability","所有者权益":"equity","成本":"cost","损益":"profit"}
LEGACY={code:(category,direction) for code,_,category,direction in ACCOUNTS}
ALIASES={"库存资金":"库存现金", "其他业务支出":"其他业务成本", "营业税金及附加":"税金及附加", "应付股利":"应付利润"}


def canonical(name):
    value="".join(name.split())
    return ALIASES.get(value,value)


def policy(source):
    category=CATEGORIES.get(source['category'].removesuffix('类'))
    if not category:
        return dict(category=None,direction=None,is_active=False,reason='共同类双向及金融专项科目需独立核定，当前科目模型不能自动设定其余额方向')
    key=reports_cn.report_key(source['name'],category)
    if key in LEGACY:
        old_category,direction=LEGACY[key]
        if old_category==category:
            return dict(category=category,direction=direction,is_active=True,reason='官方目录与本系统既有报表归集含义一致')
    # 仅建立未启用的专项目录身份，不使缺报表映射的金融/保险科目自动参与制证。
    direction='debit' if category in {'asset','cost'} else 'credit'
    if category=='asset' and any(t in source['name'] for t in ('减值准备','损失准备','坏账准备','跌价准备','累计折','累计摊','未实现融资收益')):
        direction='credit'
    if source['name'] in {'未确认融资费用'}:direction='debit'
    if source['name']=='工程结算':direction='credit'
    if category=='profit':
        direction='credit' if source['name'].endswith(('收入','收益')) or source['name'].startswith('摊回') else 'debit'
    return dict(category=category,direction=direction,is_active=False,reason='可补目录，专项报表及业务口径未核定，新增默认停用；启用前须财务确认')
