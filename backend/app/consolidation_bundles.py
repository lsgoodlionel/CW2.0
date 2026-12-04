"""CAS33第51条：分步一揽子处置的OCI累积、期间归属及真实四表桥接。"""
from datetime import date,timedelta
from decimal import Decimal
from pydantic import Field,model_validator
from .consolidation_periods import PeriodEvidence,cent
from .consolidated_reports import TrialLine

ZERO=Decimal(0)
INTERPRETATION19='https://m.mof.gov.cn/czxw/202512/t20251218_3979556.htm'
SOURCE='https://m.mof.gov.cn/zcfb/201402/t20140220_1045206.htm'
PRESENTATION='https://kjs.mof.gov.cn/zt/kjzzss/kuaijizhunzeshishi/200806/t20080618_46218.htm'

class BundleStage(PeriodEvidence):
    changed_on:date=Field(title='丧失控制前本步处置生效日')
    share_before:Decimal=Field(gt=0,le=1,max_digits=10,decimal_places=8,title='本步前直接持股份额')
    share_after:Decimal=Field(gt=0,le=1,max_digits=10,decimal_places=8,title='本步后仍控制的直接份额')
    proceeds:Decimal=Field(ge=0,max_digits=20,decimal_places=2,title='本步处置价款')
    net_assets_at_change:Decimal=Field(max_digits=20,decimal_places=2,title='本步持续计算净资产')
    trial:list[TrialLine]=Field(min_length=1,max_length=2000,title='本步持续计算净资产平衡试算')
    oci_movement_source_ref:str=Field(min_length=1,max_length=500,title='本步综合收益总额OCI列独立行来源')
    minority_movement_source_ref:str=Field(min_length=1,max_length=500,title='本步少数权益转移的独立所有者交易行来源')
    control_retained:bool=False

class BundleProfitSegment(PeriodEvidence):
    period_from:date=Field(title='该段利润起日（含）')
    period_to:date=Field(title='该段利润止日（含）')
    net_profit:Decimal=Field(max_digits=20,decimal_places=2,title='该段实际净利润')
    other_net_asset_change:Decimal|None=Field(default=None,max_digits=20,decimal_places=2,title='除净利润外实际净资产变动（无变动亦须明确0）')
    lines:list[TrialLine]=Field(default_factory=list,max_length=2000,title='该段利润发生明细；不含结转和内部重复回报')

class BundledDisposal(PeriodEvidence):
    disposal_key:str=Field(min_length=1,max_length=80,title='对应最终丧失控制处置事项编号')
    owner_id:str=Field(min_length=1,max_length=80,title='直接持股方')
    entity_id:str=Field(min_length=1,max_length=80,title='被处置主体')
    bundle_judgement_source_ref:str=Field(min_length=1,max_length=500,title='一揽子判断的合同相互依赖和商业目的依据')
    stages:list[BundleStage]=Field(min_length=1,max_length=100,title='本年度丧失控制前全部处置步骤')
    profits:list[BundleProfitSegment]=Field(min_length=1,max_length=101,title='按各次生效日划分的实际利润')
    other_reclassifiable_oci:Decimal=Field(max_digits=20,decimal_places=2,title='除本次一揽子累积外依法重分类的OCI')
    reclassification_source_ref:str=Field(min_length=1,max_length=500,title='丧失控制时累计OCI转损益的实际权益变动行')
    original_common_control:bool=Field(title='原取得是否同控合并')
    origin_source_ref:str=Field(min_length=1,max_length=500,title='原取得方式及历史资本公积来源')
    historical_common_control_capital:Decimal=Field(ge=0,max_digits=20,decimal_places=2,title='原同控形成资本公积（非同控明确0）')
    common_capital_to_profit:Decimal=Field(max_digits=20,decimal_places=2,title='本次将原同控资本公积转损益金额（应为0）')
    common_capital_to_retained:Decimal=Field(max_digits=20,decimal_places=2,title='本次将原同控资本公积转留存金额（应为0）')
    @model_validator(mode='after')
    def unique(self):
        refs=[r for s in self.stages for r in (s.oci_movement_source_ref,s.minority_movement_source_ref)]+[self.reclassification_source_ref]
        if len(set(refs))!=len(refs):raise ValueError('各步OCI、少数权益及最终转出必须对应不同实际权益行')
        if len({s.changed_on for s in self.stages})!=len(self.stages):raise ValueError('一揽子同日多步骤须先提供日内归并交割试算，不能按未知顺序重复计算')
        if any(not r.source_ref.strip() or not r.account_name.strip() for stage in self.stages for r in stage.trial):raise ValueError('一揽子交易净资产试算来源不能为空白')
        return self


def validate_bundles(payload,pending):
    cases={case.key:case for case in payload.current.disposals};results=[];valid={}
    for bundle in payload.bundled_disposals:
        local=[];case=cases.get(bundle.disposal_key);label='一揽子'+bundle.disposal_key+'：'
        if not case or case.kind!='loss_of_control' or not case.is_bundled_transaction:
            pending.append(label+'缺对应丧失控制且已按一揽子判断的最终处置事项');continue
        bridge=next((b for b in payload.bridges if b.kind=='disposal' and b.event_key==case.key),None)
        income=next((i for i in payload.departed_results if i.entity_id==bundle.entity_id),None)
        if not bundle.complete or not bundle.bundle_judgement_source_ref:local.append('一揽子判断及资料完整性未核实')
        if bundle.owner_id!=payload.current.parent_id or not bridge or (bridge.owner_id,bridge.entity_id)!=(bundle.owner_id,bundle.entity_id):local.append('须有直接母公司处置及对应完整退出桥接；下层退出须先提交其合并层面底稿')
        initial=next((r.share for r in payload.comparative.ownership if (r.owner_id,r.child_id)==(bundle.owner_id,bundle.entity_id)),None) if payload.comparative else None
        stages=sorted(bundle.stages,key=lambda r:r.changed_on);parts=sorted(bundle.profits,key=lambda r:r.period_from)
        if any(s.changed_on.year!=payload.current.year or s.changed_on>=case.disposal_on for s in stages):local.append('本入口核验当期一揽子步骤；跨期步骤须提供独立比较期OCI及范围桥接，不猜期初累计数')
        if any(s.share_before<=s.share_after or not s.control_retained or not s.complete for s in stages):local.append('各步应为已核实仍保控的减持')
        if len(parts)!=len(stages)+1:local.append('每一步交割前后须有独立实际利润期间')
        accumulated=ZERO;details=[];current_share=initial;net=bridge.opening_net_assets if bridge else None;parent_profit=minority_profit=ZERO;profit_by_account={}
        for index,part in enumerate(parts):
            expected_start=date(payload.current.year,1,1) if index==0 else stages[index-1].changed_on if index<=len(stages) else None
            expected_end=stages[index].changed_on-timedelta(days=1) if index<len(stages) else case.disposal_on
            if (part.period_from,part.period_to)!=(expected_start,expected_end) or part.period_from>part.period_to or not part.complete:local.append('实际期间必须按交割日连续划分至丧失控制日')
            if part.other_net_asset_change is None:local.append('缺已核实的期间其他净资产变动')
            if any(r.category!='profit' or r.closing or not r.source_ref.strip() for r in part.lines) or -sum((r.movement for r in part.lines),ZERO)!=part.net_profit:local.append('各段利润须与实际发生明细相符')
            for row in part.lines:profit_by_account[row.account_name]=profit_by_account.get(row.account_name,ZERO)+row.movement
            if current_share is not None:
                parent_profit+=part.net_profit*current_share;minority_profit+=part.net_profit*(1-current_share)
            if net is not None and part.other_net_asset_change is not None:net+=part.net_profit+part.other_net_asset_change
            if index<len(stages):
                stage=stages[index]
                trial_net=sum((r.closing for r in stage.trial if r.category in {'asset','cost','liability'}),ZERO)
                if sum((r.closing for r in stage.trial),ZERO) or trial_net!=stage.net_assets_at_change or net!=stage.net_assets_at_change:local.append('交割净资产未与平衡试算及分段变动衔接')
                if stage.share_before!=current_share:local.append('本步前股比未与原范围或上一步衔接')
                difference=stage.proceeds-(stage.share_before-stage.share_after)*stage.net_assets_at_change
                equity=payload.equity_current;entries=[m for m in equity.movements if m.source_ref==stage.oci_movement_source_ref] if equity else []
                expected={'其他综合收益':cent(difference)}
                if len(entries)!=1 or not entries[0].complete or entries[0].kind!='综合收益总额' or entries[0].cells.get('其他综合收益',ZERO)!=cent(difference) or set(entries[0].cells)-set(expected):local.append('失控前差额须在综合收益总额的OCI列单独列示，不得混入资本交易或其他列')
                minority_entries=[m for m in equity.movements if m.source_ref==stage.minority_movement_source_ref] if equity else []
                if len(minority_entries)!=1 or not minority_entries[0].complete or minority_entries[0].kind!='所有者投入和减少资本' or minority_entries[0].cells.get('少数股东权益',ZERO)!=cent(stage.proceeds-difference) or set(minority_entries[0].cells)-{'少数股东权益'}:local.append('本步少数权益转移须单列所有者交易，不能与OCI或其他科目共用一行')
                accumulated+=difference;current_share=stage.share_after;details.append(dict(date=stage.changed_on.isoformat(),proceeds=str(stage.proceeds),net_assets=str(stage.net_assets_at_change),oci_change=str(cent(difference)),cumulative_oci=str(cent(accumulated)),source_ref=stage.source_ref))
        if current_share!=case.prior_interest:local.append('最后一步持股与最终丧失控制处置前份额不符')
        if net!=case.net_assets_excluding_goodwill:local.append('全部期间净资产变动未衔接最终持续计算净资产')
        if not income or sum((p.net_profit for p in parts),ZERO)!=income.net_profit or profit_by_account!={r.account_name:r.movement for r in income.lines}:local.append('分段利润合计未衔接实际退出前损益明细')
        if case.reclassifiable_oci_to_profit!=accumulated+bundle.other_reclassifiable_oci:local.append('丧失控制收益须含已证实累计一揽子OCI，并与其他可重分类OCI分开')
        equity=payload.equity_current;entries=[m for m in equity.movements if m.source_ref==bundle.reclassification_source_ref] if equity else []
        if len(entries)!=1 or not entries[0].complete or entries[0].kind!='综合收益总额' or entries[0].cells.get('其他综合收益',ZERO)!=-cent(accumulated) or set(entries[0].cells)-{'其他综合收益'}:local.append('失控时累计一揽子OCI须在综合收益总额OCI列重分类转出，不能列所有者投入、利润分配、资本公积或混用其他列')
        if bundle.original_common_control:
            if payload.current.year>=2026 and (bundle.common_capital_to_profit or bundle.common_capital_to_retained):local.append('解释19号禁止将原同控资本公积转入本次损益或留存收益')
        elif bundle.historical_common_control_capital or bundle.common_capital_to_profit or bundle.common_capital_to_retained:local.append('非同控来源不得混入同控资本公积')
        record=dict(disposal_key=case.key,ready=not local,pending=local,stages=details,cumulative_bundle_oci=str(cent(accumulated)),parent_operating_profit=str(cent(parent_profit)),minority_operating_profit=str(cent(minority_profit)),source_url=SOURCE,interpretation19_url=INTERPRETATION19,presentation_source_url=PRESENTATION,presentation=dict(bundle_oci_recognized=str(cent(accumulated)),reclassification_oci=str(-cent(accumulated)),reclassification_in_net_profit=str(cent(accumulated)),net_current_oci='0.00',oci_row_kind='综合收益总额',minority_transfer_kind='所有者投入和减少资本',basis='CAS30(2014)32/35/36/40; CAS33(2014)51'))
        results.append(record)
        if local:pending.extend(label+p for p in local)
        else:valid[case.key]=record
    for case in cases.values():
        if case.is_bundled_transaction and case.key not in {r.disposal_key for r in payload.bundled_disposals}:pending.append('一揽子'+case.key+'缺完整逐步OCI和实际期间来源')
    return valid,results
