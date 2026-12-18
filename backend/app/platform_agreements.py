"""平台条款版本：发布后不可改写；公开展示与服务端确认使用同一摘要。"""
import hashlib
import uuid
from datetime import datetime,timezone
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,Field,ConfigDict
from sqlalchemy import select
from .database import get_db
from .billing_models import PlatformBusinessConfig
from .routers.platform import require_super_admin
from .identity_models import PlatformAudit

router=APIRouter(tags=['platform-agreements'])
TEMPLATES={
'service':('平台使用与订阅服务协议','''一、服务与身份
本平台提供企业账务记录、资料整理、报表和审核辅助工具，具体可用功能、人数和服务期限以购买时的套餐与订单为准。租户管理员应获企业授权；平台运营账号不因运营身份取得企业财务数据查看权。本软件不替代企业会计责任、专业判断、审计或税务机关结论，也不因使用软件自动形成代理记账委托。
二、订阅价格与订单
付款前展示含税人民币金额、计费周期、配额及服务期规则。同套餐有效期续费顺延，到期或试用从实际付款日开始。替换有效套餐须单独确认服务期处理。网页返回或付款截图不等同到账；以验签的支付结果确认。自动续费为可选独立授权，不勾选也能按次购买，取消自动续费不取消已付服务期。
三、退款、发票与争议
租户可在订单详情提交原路退款申请和发票申请。平台核对付款、已用服务和发票红冲情况后说明处理结果；不能以本协议排除消费者依法享有的权利。未经特别约定不把关闭页面、取消续费视为全额退款。服务故障请通过运营方公开联系方式反馈，平台应及时处理并依法承担责任，不以自动化结果免除法定义务。
四、数据与安全
企业应合法提供业务资料并核实自动草稿，未人工复核、审批的草稿不能直接作为正式入账。企业可导出其资料；应依法保管会计档案。禁止上传违法或未经授权的他人数据、绕过租户权限及传播恶意内容。停用或结束服务时可联系运营方办理导出、留存和删除，法定必须留存的交易及合规证据按法律要求处理，不因取消订阅立即销毁。
五、变更与联系
运营方、联系方式和生效时间见本版本页。重大价格、责任或数据用途变更应事先显著说明，不静默追溯改写已接受的版本，依法应重新确认时再次征求确认。争议先协商，协商不成向依法有管辖权的法院处理，不排除适用的强制性规定。'''),
'privacy':('隐私政策与企业数据处理说明','''一、处理者与联系
平台运营方名称和联系邮箱见本版本运营信息快照。账号邮箱用于唯一身份、验证、安全与必要服务通知；显示名、企业名及成员关系用于账套和权限管理；订阅订单、支付与退款结果用于履约、对账、发票和合规留痕。付款资料由官方支付页面处理，平台不收集银行卡密码或支付宝支付密码。
二、企业资料与授权接口
企业上传的凭证、人员、合同、账单等用于该企业选择的财务辅助功能。租户应有合法依据，平台按约定提供存储、隔离、计算与必要支持。支付宝商家授权仅在企业主动授权后获取其已授权账单，撤销后停止新拉取。未默认申请个人手机号或额外个人资料权限。
三、第三方与可选功能
支付和开票按所选服务向支付宝等服务提供者传递完成该订单必要的信息；邮件服务接收必要收件地址及通知内容。企业未主动启用外部模型时不向模型发送业务资料；启用前应核对供应商、用途和数据范围。新增接收方、超出本用途的共享、境外提供或依法需单独同意的处理，应先完成必要告知、评估和单独授权，不能以本次同意替代。营销邮件需另行自愿选择，必要服务通知不等于营销授权。
四、保护与留存
实施租户权限隔离、传输保护、密钥加密和访问审计。仅在履约、法定保存或争议处理所需期限内留存，超过期限依法删除或匿名化。账务档案和支付合规证据可能有法定保存义务，具体按数据种类和适用规定处理，不无限期保留，也不承诺违反法定留存要求的即时删除。
五、个人权利
可在账号设置查看或变更本人邮箱，在企业管理查看权限，通过运营方联系邮箱申请查阅、复制、更正、删除、解释或撤回基于同意的可选处理。运营方应核实身份、按法定期限答复并说明不能办理的法律理由；撤回不影响撤回前合法处理。拒绝非必要信息不影响基础服务。安全事件依法采取补救、告知和报告措施。'''),
'renewal':('自动续费授权及扣款规则','''一、自主开通
自动续费默认关闭，只有租户管理员明确勾选本规则并由付款人在支付宝官方页面签约，且系统验签查得协议有效后才可开启。付款人可与企业管理员不同，企业应自行确认付款授权；本平台不读取个人手机号来识别企业。
二、金额、周期与提醒
每次只按签约时确认的套餐、固定金额、月或年周期续期。页面显示下一扣款日期及金额，扣款前以站内消息和通知邮件显著提醒，并提供取消入口；平台默认至少提前5天提醒，这是平台服务规则，不将其描述为法律规定的固定天数。价格、周期、套餐或重要协议变更时暂停旧授权，需重新确认，不默认涨价扣款。提醒未生成或未满足等待时间，不执行自动扣款。
三、取消与失败
随时从企业信息→套餐与支付→自动续费取消，先在本系统停止后续发起，再向支付宝解约并显示结果。远端解约待确认时仍保持本地停止；已发送的扣款须继续查询，同一周期不新建第二笔扣款。可在支付宝授权管理中撤销。取消不提前终止已付款服务期，退款另按原订单申请办理。扣款失败、授权失效或结果未知均不凭页面状态发放权益；未知结果仅查原单，不用新订单重复扣款。
四、授权证据
保留本规则版本摘要、套餐价格快照、操作人、确认时间、官方协议及每期订单的必要审计记录。支付签约回跳不代表签约成功，支付成功不直接代表会计上已确认全部服务收入。''')}

def stamp():return datetime.now(timezone.utc).isoformat()
def digest(value):
 import json
 return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def row_for(db,kind):return db.get(PlatformBusinessConfig,'terms_'+kind)
def public(db):
 out=[]
 for kind,(title,body) in TEMPLATES.items():
  row=row_for(db,kind);versions=row.value.get('versions',[]) if row else []
  active=next((v for v in reversed(versions) if v.get('published')),None)
  out.append(dict(kind=kind,title=title,current=active))
 return out

def require_acceptance(db,accepted,kinds):
 docs={d['kind']:d['current'] for d in public(db)}
 if any(not docs.get(k) for k in kinds):raise HTTPException(409,'运营方尚未发布所需服务协议，请联系平台管理员维护协议后再继续')
 expected={k:docs[k]['digest'] for k in kinds}
 if accepted!=expected:raise HTTPException(409,'请阅读并明确同意当前版本协议；条款已变化时请刷新重新确认')
 return {k:docs[k] for k in kinds}

class PublishIn(BaseModel):
 model_config=ConfigDict(extra='forbid')
 expected_revision:int=Field(ge=0)
 title:str=Field(min_length=3,max_length=120)
 content:str=Field(min_length=100,max_length=40000)
 publish:bool=False
 confirmed_review:bool=False

@router.get('/api/public/agreements')
def agreement_public(db=Depends(get_db)):return public(db)

@router.get('/api/platform/agreements')
def agreement_admin(db=Depends(get_db),_=Depends(require_super_admin)):
 return [dict(kind=k,title=t,template=b,revision=(row_for(db,k).revision if row_for(db,k) else 0),versions=(row_for(db,k).value.get('versions',[]) if row_for(db,k) else [])) for k,(t,b) in TEMPLATES.items()]

@router.put('/api/platform/agreements/{kind}')
def save(kind:str,payload:PublishIn,db=Depends(get_db),actor=Depends(require_super_admin)):
 if kind not in TEMPLATES:raise HTTPException(404,'协议类型不存在')
 from .payment_service import lock
 lock(db)
 row=db.scalar(select(PlatformBusinessConfig).where(PlatformBusinessConfig.key=='terms_'+kind).with_for_update())
 if payload.expected_revision!=(row.revision if row else 0):raise HTTPException(409,'协议已更新，请刷新')
 operator=db.get(PlatformBusinessConfig,'operator');op=operator.value if operator else {}
 if payload.publish and (not payload.confirmed_review or not op.get('company_name') or not op.get('contact_email')):raise HTTPException(422,'发布前须维护运营企业和联系邮箱，并确认已核对真实业务及协议内容')
 version=dict(id=uuid.uuid4().hex,title=payload.title.strip(),content=payload.content.strip(),operator={k:op.get(k,'') for k in ('company_name','credit_code','contact_email','website_name')},created_at=stamp(),published=payload.publish)
 version['digest']=digest(version)
 if not row:row=PlatformBusinessConfig(key='terms_'+kind,revision=0,value={});db.add(row)
 row.value={'versions':[*row.value.get('versions',[]),version]};row.revision+=1
 db.add(PlatformAudit(actor_id=actor.id,actor=actor.username,action='发布平台协议' if payload.publish else '保存平台协议草案',reason=kind+' '+version['digest'],method='PUT',path='/api/platform/agreements/'+kind,status_code=200))
 db.commit();return dict(revision=row.revision,version=version)
