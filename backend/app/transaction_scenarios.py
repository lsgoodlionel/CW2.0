"""资金场景预判与退款逆向核销。共用企业科目及智能收集证据，不猜税率或履约。"""
from decimal import Decimal
import re
from sqlalchemy import select
from . import models
from .transaction_models import ExternalTransaction
from .tenant import tenant_get

CATALOG=[
 dict(key='refund',name='订阅/商品退款',signals='退款、退费、退订退款',require='原交易唯一号、已过账原凭证、累计退款限额；涉及收入/税额的须红字及履约依据',basis='按原交易会计处理逆向核销；退订本身不等于退款'),
 dict(key='cancellation',name='退订或取消',signals='退订、取消订阅、解约',require='实际资金变动及剩余履约义务；不调用扣款/退款接口',basis='无资金变动的状态通知不作为新收支，不自动冲减收入'),
 dict(key='subscription',name='用户订阅/会员/续费',signals='订阅、会员、套餐、续费、SaaS',require='服务期间、履约状态、开票/纳税时点及适用税率',basis='企业收入准则第五、十一、三十九、四十一条；小企业准则预收账款/预付账款处理。资金到账不直接确认全部收入'),
 dict(key='transfer',name='充值/提现与账户互转',signals='充值、提现、资金划转',require='同一企业两端账户及唯一流水，防止平台余额/银行重复记账',basis='按实际账户资金转移核算，不确认为营业收入/费用'),
 dict(key='fee',name='支付手续费/利息',signals='手续费、服务费、利息',require='精确类型及方向；发票税额另按智能收集核验',basis='本企业精确规则及财务费用科目'),
 dict(key='ordinary',name='其他日常收付',signals='其他交易',require='发票、订单、合同或报销依据；不能仅按金额或关键词认定收入/成本',basis='共用智能收集的购销身份、履约、税务和重复证据判断'),
]
def scenario(row):
 text=row.kind+' '+row.description
 from .transaction_rules import FEE_TYPES,INTEREST_TYPES
 # “手续费”包含“续费”，精确账务类型须优先于商品/备注中的订阅关键词。
 exact_fee=row.kind.strip() in (*FEE_TYPES,*INTEREST_TYPES)
 key='refund' if re.search('退款|退费|退订退款',text) else 'cancellation' if re.search('退订|取消订阅|解约',text) else 'fee' if exact_fee else 'subscription' if re.search('订阅|会员|套餐|续费|saas',text,re.I) else 'transfer' if re.search('充值|提现|划转',text) else 'fee' if re.search('手续费|服务费|利息',text) else 'ordinary'
 return next(dict(item) for item in CATALOG if item['key']==key)

def refund_proposal(db,row,conn):
 """仅复用已过账原件的单一预收/预付核销，不自动冲收入/进项/销项。"""
 if scenario(row)['key']!='refund':return None
 from .transaction_matching import view,evidence
 from .transaction_refunds import same_original
 row=view(db,row)
 original_no=next((str(row.raw.get(k) or '').strip() for k in ('orig_trade_no','original_trade_no','原交易号') if row.raw.get(k)),row.transaction_no)
 if not original_no:return dict(issues=['退款缺原交易号，不能按金额猜配'])
 candidates=list(db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==row.tenant_id,ExternalTransaction.connection_id==row.connection_id,ExternalTransaction.id!=row.id)))
 originals=[view(db,r) for r in candidates if scenario(r)['key']!='refund' and r.direction!=row.direction and r.occurred_at<=row.occurred_at and same_original(row,r,db)]
 if len(originals)!=1:return dict(issues=['退款没有唯一的同账户反向原交易，请补充原交易号及原凭证'])
 original=originals[0];voucher=tenant_get(db,models.Voucher,original.voucher_id) if original.voucher_id else None
 matching=evidence(row,original,voucher)
 basis='已按同企业同账户完整原交易编号关联；继续核原凭证、累计退款与剩余义务'
 def blocked(message):return dict(issues=[message],matching=matching,basis=basis)
 if not voucher or voucher.status!='posted':return blocked('已关联原交易，但原凭证尚未复核过账；请先核真实业务归属，不能把原草稿当已入账余额')
 refunds=[r for r in db.scalars(select(ExternalTransaction).where(ExternalTransaction.tenant_id==row.tenant_id,ExternalTransaction.connection_id==row.connection_id)) if scenario(r)['key']=='refund' and same_original(r,original,db) and r.direction==row.direction and (r.voucher_id or r.id==row.id)]
 if sum(r.amount_fen for r in refunds)>original.amount_fen:return blocked('累计退款（含已生成草稿）超过原资金，需核部分退款、费用或不同原单')
 entries=list(voucher.entries);funds_id=conn.settings_json.get('funds_account_id')
 other=[e for e in entries if e.account_id!=funds_id]
 a=tenant_get(db,models.Account,other[0].account_id) if len(other)==1 else None
 if len(entries)!=2 or not a or a.name not in {'预收账款','预付账款','合同负债'}:return blocked('已关联原交易；原凭证仍为暂记归属或含收入、费用、税额/复合分录，请核原单及适用退款处理，不能只反冲现金')
 side=Decimal(other[0].credit)-Decimal(other[0].debit)
 expected=Decimal(original.amount_fen)/100*(1 if original.direction=='in' else -1)
 if side!=expected:return blocked('原凭证资金与预收/预付方向金额不一致，不能自动逆向')
 # 有后续履约/摊销/结转记录时也不能复用初始预收/预付的全额余额。
 entries_for_sub=list(db.scalars(select(models.VoucherEntry).join(models.Voucher,models.Voucher.id==models.VoucherEntry.voucher_id).where(models.VoucherEntry.account_id==a.id,models.VoucherEntry.sub_account==other[0].sub_account,models.Voucher.status=='posted',models.Voucher.tenant_id==row.tenant_id)))
 if any(e.voucher_id not in {voucher.id,*[r.voucher_id for r in refunds if r.voucher_id]} for e in entries_for_sub):return blocked('同一预收/预付明细已有其他业务变动，须核对本订单剩余义务后处理退款')
 signed=sum((Decimal(e.credit)-Decimal(e.debit) for e in entries_for_sub),Decimal(0))*(1 if original.direction=='in' else -1)
 reserved=sum(r.amount_fen for r in refunds if r.id!=row.id and r.voucher_id and tenant_get(db,models.Voucher,r.voucher_id).status=='draft')
 if signed-Decimal(reserved)/100<Decimal(row.amount_fen)/100:return blocked('对应明细余额不足退款，可能已履约/结转，请核剩余义务和红字处理')
 return dict(issues=[],matching=matching,rule=dict(account_id=a.id,sub_account=other[0].sub_account),basis='同租户同账户原交易号唯一＋原凭证已过账＋单一预收/预付反向＋累计退款及明细余额核对；仍需人工复核草稿')
