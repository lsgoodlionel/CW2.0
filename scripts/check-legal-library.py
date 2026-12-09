#!/usr/bin/env python3
"""核验/刷新法规引用位置与代码指纹。默认只检查；--write 不联网、不更改法规或条文。"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urldefrag, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / 'backend/app/legal_library_seed.json'


def official_urls(text):
    for url in re.findall(r'https?://[^\s<>\x22\x27)\]}]+', text):
        url = urldefrag(url.rstrip('.,;，。；'))[0]
        host = urlsplit(url).hostname or ''
        if host == 'gov.cn' or host.endswith('.gov.cn'):
            yield url


def refresh(data):
    result = json.loads(json.dumps(data))
    sources = {d['url']: d for d in result['documents']}
    for doc in result['documents']:
        doc['locations'] = []
    paths = sorted([* (ROOT/'backend/app').rglob('*.py'),
                    * (ROOT/'backend/app').rglob('*.json'), ROOT/'README.md',
                    * (ROOT/'docs').glob('*.md'), ROOT/'frontend/public/manual.html'])
    for path in paths:
        if path.name in ('legal_library_seed.json',):
            continue
        rel = path.relative_to(ROOT).as_posix()
        for number, text in enumerate(path.read_text().splitlines(), 1):
            for url in official_urls(text):
                if url not in sources:
                    raise ValueError(f'新官方来源未登记：{rel}:{number} {url}')
                location = dict(path=rel, line=number, kind='runtime' if rel.startswith('backend/app/') else 'history')
                if location not in sources[url]['locations']:
                    sources[url]['locations'].append(location)
    modules = {m['path']: m for m in result.get('modules', [])}
    prefixes = ('intake_', 'transaction_', 'account_', 'seed_', 'settlement_', 'tax_', 'report_', 'reports_',
                'ledger', 'sector_', 'consolidat', 'complex_', 'regulatory_', 'insurance_',
                'statutory_', 'valuation_', 'advanced_', 'financial_', 'personal_income',
                'rd_audit', 'vat_review', 'contract_accounting', 'group_linear', 'accounting_gold',
                'subaccounts_', 'workflow_', 'company_staff', 'auth_svc', 'enterprise_reports', 'bank_disclosures')
    referenced = {p for u in result['usages'] for p in u['paths']}
    for path in (ROOT/'backend/app').glob('*.py'):
        if path.name.startswith(prefixes) or path.name in referenced:
            rel = path.relative_to(ROOT).as_posix()
            modules.setdefault(rel, dict(path=rel))
    result['modules'] = [modules[k] for k in sorted(modules)]
    for module in result['modules']:
        path = ROOT/module['path']
        module['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
        module['symbols'] = [dict(name=n.name, line=n.lineno) for n in ast.parse(path.read_text()).body
                             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        module['usage_indices'] = [i for i, u in enumerate(result['usages']) if path.name in u['paths']]
        module['status'] = '有整理映射，仍须核适用性' if module['usage_indices'] else '支撑实现/专项条文待补核，不声明合规覆盖'
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    args = parser.parse_args()
    old = json.loads(SEED.read_text())
    current = refresh(old)
    if args.write:
        SEED.write_text(json.dumps(current, ensure_ascii=False, indent=2)+'\n')
        print('法规引用位置与代码指纹已刷新；未联网/未改条文')
    elif old != current:
        raise SystemExit('法规引用位置或代码指纹已变化，请复核后运行 --write')
    else:
        print('法规来源清单、代码位置和指纹一致')
