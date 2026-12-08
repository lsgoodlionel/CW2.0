#!/usr/bin/env python3
"""用独立内存库生成系统制证模板的依据入口；绝不读取/初始化真实账套。"""
import json
from pathlib import Path
import sys
import unicodedata
from pypdf import PdfReader
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'backend'))
from app.database import Base
from app.financial_rules import FinancialRulePreset
from app.financial_references import references_for_preset
from app.seed_financial_rules import seed_financial_rule_presets
from app.seed_accounts import ACCOUNTS


def preset_index(documents):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    output = []
    basic = next(d['id'] for d in documents if d['title'].startswith('企业会计准则——基本准则'))
    by_id = {d['id']: d for d in documents}
    names = {code: name for code, name, *_ in ACCOUNTS}
    chart = json.loads((ROOT/'backend/app/enterprise_accounts_2006.json').read_text())['accounts']
    official = {a['name']: a for a in chart}
    appendix = by_id['law_e66bc70a04bd']
    pages = []
    if appendix['archive']:
        pages = [''.join(unicodedata.normalize('NFKC', p.extract_text() or '').split())
                 for p in PdfReader(ROOT/'frontend/public'/appendix['archive']['pdf_url'].lstrip('/')).pages]
    with Session(engine) as db:
        seed_financial_rule_presets(db)
        db.flush()
        for p in db.scalars(select(FinancialRulePreset).order_by(FinancialRulePreset.code)):
            links = references_for_preset(p.standard, p.signal, p.lines)
            if p.standard == 'enterprise':
                for line in p.lines:
                    name = names.get(line['account_code'], '')
                    account = official.get(name) or (official.get('营业税金及附加') if name == '税金及附加' else None)
                    if not account:
                        continue
                    needle = account['code']+account['name']
                    matches = [i for i, text in enumerate(pages, 1) if needle in text]
                    if matches and not any(r.get('account_code') == account['code'] for r in links):
                        links.append(dict(document_id=appendix['id'], page=matches[-1], account_code=account['code'],
                            label=f"{account['code']} {account['name']}主要账务处理（2006基线，须叠加修订）"))
            if not links:
                links = [dict(document_id=basic, label='确认计量及实质重于形式等原则；本场景为工程归纳', page=None)]
            links.append(dict(document_id='accounting_software', page=5,
                label='第二十一条：有授权及校验依据的自动关联与制证；规则可查询、可校验、可追溯'))
            if '租赁' in p.signal and p.standard == 'enterprise':
                links.append(dict(document_id='law_6e7690eee1f4', page=5,
                    label='租赁准则第三十二、三十三条：短期/低价值简化须符合条件，不能一律费用化'))
            if p.signal in ('车辆租赁', '服务器租赁'):
                links.append(dict(document_id='law_a52736f1aabe', page=None,
                    label='个人所得税法第三、六条：仅收款方为个人时核对租赁所得，不混同企业供应商'))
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
