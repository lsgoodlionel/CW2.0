"""从原账单恢复历史漏读编号；只读投影，不修改台账、凭证或原始文件。"""
from types import SimpleNamespace
from zipfile import BadZipFile
import zlib
from . import transaction_parsing as parsing
from .transaction_models import TransactionStatement, TransactionConnection
from .tenant import tenant_get


def view(db, row):
    if getattr(row, '_matching_projected', False) or row.transaction_no:
        return row
    statement = tenant_get(db, TransactionStatement, row.statement_id)
    if not statement or statement.tenant_id != row.tenant_id or statement.connection_id != row.connection_id:
        return row
    if statement.content[:2] != b'PK' and not statement.filename.lower().endswith(('.csv', '.txt')):
        return row
    from .transaction_service import digest
    conn = tenant_get(db, TransactionConnection, row.connection_id)
    if not conn or conn.provider != 'alipay':
        return row
    values = {c.name: getattr(row, c.name) for c in row.__table__.columns}
    projected = SimpleNamespace(**values, _matching_projected=True, _matching=None, _matching_issues=[])
    actual_hash = digest(statement.content)
    if (actual_hash != statement.sha256 or statement.verification.get('signature_verified') is not True or
            statement.verification.get('merchant_hash') != digest(conn.settings_json.get('merchant_id', ''))):
        projected._matching_issues = ['原账单哈希、验签来源或本账户归属未通过，不能恢复原交易编号']
        return projected
    cache = db.info.setdefault('alipay_reference_projection', {})
    cache_key = (row.tenant_id, conn.id, statement.id, actual_hash)
    if cache_key not in cache:
        try:
            parsed = parsing.statement_rows(statement.content, conn.settings_json['merchant_id'])
            normalized = [parsing.normalized(item, source=parsing.ALIPAY_BILL, row_index=i, digest=actual_hash)
                          for i, item in enumerate(parsed)]
            cache[cache_key] = normalized
        except (ValueError, TypeError, KeyError, BadZipFile, zlib.error, OSError):
            cache[cache_key] = []
    candidates = [item for item in cache[cache_key] if item['external_key'] == row.external_key]
    if not candidates:
        return row
    if len(candidates) != 1:
        projected._matching_issues = ['原账单同一资金流水号出现多行，不能自动恢复关联编号']
        return projected
    item = candidates[0]
    if any(item[k] != getattr(row, k) for k in ('amount_fen', 'direction', 'occurred_at', 'currency', 'kind')):
        projected._matching_issues = ['原账单资金流水号对应的金额、方向、时间、币种或类型冲突，不能自动关联']
        return projected
    if row.order_no and row.order_no != item['order_no']:
        projected._matching_issues = ['原账单商户标识与已存记录冲突，不能静默替换订单编号']
        return projected
    if item['issues']:
        projected._matching_issues = list(item['issues'])
        return projected
    method='已验签原账单按完整资金流水号及金额/方向/时间重解析'
    platform_order=''
    if not item['transaction_no']:
        # 自有运营企业可用完整退款请求号连接已验签成功的本平台原订单。
        # 普通商家/失效授权无法进入此分支；不按金额选择全平台订单。
        from .transaction_platform import context
        info = context(db, row, conn, project=False)
        if not info or info.get('kind') not in {'payment','refund'}:return row
        method='已验签原账单完整商户标识＋本运营企业已核验订单/退款映射'
        platform_order=info['platform_order_no']
        item = {**item, 'transaction_no':info['alipay_trade_no'],
                'raw':{**item['raw'],**({'refund_request_no':info['refund_request_no']} if info['kind']=='refund' else {})}}
    projected.transaction_no = item['transaction_no']
    projected.order_no = row.order_no or item['order_no']
    projected.raw = dict(row.raw)
    for key in ('alipay_business_no', 'refund_request_no'):
        value = item['raw'].get(key)
        if value:
            if projected.raw.get(key) and projected.raw[key] != value:
                projected._matching_issues = ['原账单退款/业务编号与已存字段冲突，请核原文']
                return projected
            projected.raw[key] = value
    explicit = next((str(row.raw.get(k) or '').strip() for k in ('orig_trade_no', 'original_trade_no', '原交易号') if row.raw.get(k)), '')
    if explicit and explicit != projected.transaction_no:
        projected._matching_issues = ['显式原交易号与官方账单业务流水号冲突，请核对原单']
        return projected
    projected._matching = dict(method=method,platform_order_no=platform_order,
        statement_sha256=actual_hash, external_key=row.external_key,
        transaction_no=projected.transaction_no, merchant_reference=projected.order_no,
        refund_request_no=projected.raw.get('refund_request_no', ''),
        notice='仅恢复编号用于关联，不修改历史台账、分录或原始账单；哈希不单独证明交易归属')
    return projected


def evidence(row, original=None, voucher=None):
    source = getattr(row, '_matching', None)
    result = {'source': source} if source else {}
    if original:
        result.update(original_transaction_id=original.id, original_trade_no=original.transaction_no,
                      original_order_no=original.order_no,
                      original_source=getattr(original, '_matching', None),
                      original_voucher_id=voucher.id if voucher else None,
                      original_voucher_no=voucher.voucher_no if voucher else '',
                      original_status=voucher.status if voucher else '')
    return result or None


def attach(db, row, voucher, matching):
    """新草稿单独附追溯依据，原金融JSON/ZIP及历史分录保持原样。"""
    if not matching:return
    import json
    from pathlib import Path
    from .config import settings
    from . import attach_svc
    from .transaction_service import digest
    raw=json.dumps(dict(source='退款原交易关联补充依据',matching=matching,
                        notice='同账套同账户精确资金编号与原单关联，不等于财务复核或过账'),ensure_ascii=False,sort_keys=True,indent=2).encode()
    sha=digest(raw);root=Path(settings.upload_dir)/'transaction-evidence'/str(row.tenant_id)
    root.mkdir(parents=True,exist_ok=True,mode=0o700);path=root/(row.id+'-reference-'+sha+'.json')
    path.write_bytes(raw);path.chmod(0o600)
    db.add(attach_svc.make_attachment(kind='payment_record',original_name='交易原单追溯-'+row.id[:8]+'.json',stored_path=path,mime_type='application/json',size_bytes=len(raw),voucher_id=voucher.id))
