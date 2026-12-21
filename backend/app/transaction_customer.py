"""按已授权订单buyer_name匹配本企业客户；缺失客户交指定审核人确认。"""
import unicodedata
from fastapi import HTTPException
from sqlalchemy import select
from . import models, auth_svc, transaction_platform as platform, transaction_service as svc
from .tenant import get_current_tenant, tenant_get


def name_key(value):
    return unicodedata.normalize('NFKC', str(value or '')).strip()


def matching(db, name):
    return [c for c in db.scalars(select(models.Customer).where(models.Customer.tenant_id == get_current_tenant()))
        if name_key(c.name) == name_key(name)]


def automatic(db, info):
    if not info or not info.get('buyer_name') or info.get('name_conflict'): return None
    choices = matching(db, info['buyer_name'])
    return choices[0].id if len(choices) == 1 and choices[0].is_active and choices[0].party_type == 'enterprise' else None


def buyer_infos(db, voucher):
    from .transaction_review import sources
    return [info for row in sources(db, voucher) if (info := platform.context(db, row))]


def state(db, voucher):
    from .voucher_revision import latest
    revision = latest(db, voucher.id)
    attached_customer_id = revision.counterparty_change['after']['customer_id'] if revision else voucher.customer_id
    infos = buyer_infos(db, voucher)
    names = {name_key(i.get('buyer_name')) for i in infos if i.get('buyer_name')}
    result = dict(status='unavailable', buyer_name='', basis='', customer_id=attached_customer_id,
        matches=[], message='当前授权交易没有可核对的企业buyer_name，不按支付账号猜测企业客户')
    if not names: return result
    if len(names) != 1 or any(i.get('name_conflict') for i in infos):
        return dict(result, status='conflict', message='订单买方抬头互相冲突，请核原订单和开票抬头，不能自动新建或关联')
    name = str(infos[0]['buyer_name']).strip(); choices = matching(db, name)
    selected = tenant_get(db, models.Customer, attached_customer_id) if attached_customer_id else None
    valid = [c for c in choices if c.is_active and c.party_type == 'enterprise']
    status = 'current' if selected and selected in valid else 'mismatch' if selected else 'matched' if len(choices) == 1 and valid else 'ambiguous' if choices else 'missing'
    messages = {'current':'已关联同名企业客户', 'mismatch':'已选往来与订单买方不一致或已停用，请先核实，不覆盖人工选择',
        'matched':'已找到唯一同名企业客户，可关联后重新核对', 'ambiguous':'存在同名、停用或其他类型单位，请在往来管理核实，不重复新建',
        'missing':'尚无同名企业客户，请提交指定人员核对，由其明确确认后新建并关联'}
    result.update(status=status, buyer_name=name, basis=infos[0].get('name_basis', ''),
        legal_name_available=bool(infos[0].get('legal_name_available')), matches=[dict(id=c.id,name=c.name,party_type=c.party_type,is_active=c.is_active) for c in choices], message=messages[status])
    result['stamp'] = svc.digest({k:v for k,v in result.items() if k != 'message'})
    return result


def confirm_on_review(db, voucher, user, confirmed, expected_stamp):
    info = state(db, voucher)
    if info['status'] in ('unavailable', 'current'): return False
    if info['status'] not in ('matched', 'missing'): raise HTTPException(409, info['message'])
    if expected_stamp != info.get('stamp'): raise HTTPException(409, '企业客户候选发生变化，请刷新核对页重新核实')
    if info['status'] == 'missing':
        if not confirmed or expected_stamp != info.get('stamp'): raise HTTPException(409, '请核实buyer_name并明确勾选确认新建企业客户；资料变化须刷新重核')
        if not auth_svc.user_has(user, 'customer', 'create'): raise HTTPException(403, '新建企业客户需要往来单位创建权限，请由有权限的审核人员处理')
        customer = models.Customer(name=info['buyer_name'],party_type='enterprise',is_active=True,
            note='指定财务审核人员确认创建；依据：'+info['basis'])
        db.add(customer);db.flush()
    else: customer = tenant_get(db, models.Customer, info['matches'][0]['id'])
    from .transaction_review import sources
    from .transaction_lifecycle import record
    for row in sources(db, voucher):
        record(db,row,'customer_confirmed',voucher,user,'指定审核人员核对企业买方并关联',customer_name=customer.name,new_customer=info['status']=='missing',customer_id=customer.id)
    voucher.customer_id = customer.id; db.flush()
    return True


def ensure_current(db, voucher):
    info = state(db, voucher)
    if info['status'] not in ('unavailable', 'current'): raise HTTPException(409, '往来单位待核：'+info['message'])
