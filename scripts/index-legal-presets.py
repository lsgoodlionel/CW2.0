#!/usr/bin/env python3
"""用独立内存库生成系统制证模板的依据入口；绝不读取/初始化真实账套。"""
import json
from pathlib import Path
import sys
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'backend'))
from app.database import Base
from app.financial_rules import FinancialRulePreset
from app.financial_references import references_for_preset
from app.seed_financial_rules import seed_financial_rule_presets


def preset_index(documents):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    output = []
    basic = next(d['id'] for d in documents if d['title'].startswith('企业会计准则——基本准则'))
    with Session(engine) as db:
        seed_financial_rule_presets(db)
        db.flush()
        for p in db.scalars(select(FinancialRulePreset).order_by(FinancialRulePreset.code)):
            links = references_for_preset(p.standard, p.signal, p.lines)
            if not links:
                links = [dict(document_id=basic, label='确认计量及实质重于形式等原则；本场景为工程归纳', page=None)]
            output.append(dict(code=p.code, name=p.name, standard=p.standard, signal=p.signal,
                role=p.role, event=p.event, rationale=p.rationale, required_evidence=p.required_evidence,
                source_note=p.source_note, references=links,
                boundary='仅为当前系统默认模板入口，不代表企业例外规则已批准、原文逐字规定本分录或足以直接申报。'))
    engine.dispose()
    return output


if __name__ == '__main__':
    path=ROOT/'backend/app/legal_library_seed.json'
    data=json.loads(path.read_text())
    data['presets']=preset_index(data['documents'])
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
    print('已索引系统模板',len(data['presets']),'；仅内存库')
