"""随发行版冻结的法规、历史引用与算法追溯；不联网、不读取账套交易。"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from .legal_library_context import organize, explain

_PATH = Path(__file__).with_name('legal_library_seed.json')


def library() -> dict:
    raw = _PATH.read_bytes()
    data = json.loads(raw)
    organize(data['documents'])
    explain(data['usages'])
    by_url = {d['url']: d for d in data['documents']}
    for document in data['documents']:
        document['usages'] = []
    for index, usage in enumerate(data['usages']):
        usage['id'] = f'usage-{index + 1}'
        doc = by_url[usage['source_url']]
        usage['document_id'] = doc['id']
        doc['usages'].append(usage)
    for doc in data['documents']:
        doc['trace_status'] = ('技术标识已核实（非法规）' if doc.get('archive_resolution', {}).get('state') == 'technical_identifier' else
            '有具体条文映射' if doc['usages'] else
            '代码引用待逐条核验' if any(x['kind'] == 'runtime' for x in doc['locations']) else '历史参考，未声明算法启用')
    data['manifest_sha256'] = hashlib.sha256(raw).hexdigest()
    data['summary'] = dict(documents=len(data['documents']),
        archived=sum(bool(d['archive']) for d in data['documents']),
        mapped_documents=sum(bool(d['usages']) for d in data['documents']),
        usages=len(data['usages']),
        pending_archive=sum(not d['archive'] and not d.get('archive_resolution') for d in data['documents']),
        non_document_sources=sum(d.get('archive_resolution', {}).get('state') == 'technical_identifier' for d in data['documents']),
        pending_clauses=sum(not d['usages'] and any(x['kind'] == 'runtime' for x in d['locations']) for d in data['documents']),
        modules=len(data.get('modules', [])),
        presets=len(data.get('presets', [])),
        pending_modules=sum(not m['usage_indices'] for m in data.get('modules', [])))
    data['limitations'] = [
        '已留存、HTTP可访问及已定位条文均不等于文件现行有效、算法完整合规或财务专业签收。',
        '法律效力按发文机关和文件性质分类；转载网站所在地不改变国家法律的层级。地方办理指引不得全国套用。',
        '工程控制和模型/正则启发式只引用真实性、审核等原则；法规没有规定本产品的置信阈值或自动入账。',
        '历史文档仅保留检索依据，不代表现行代码实际执行；征求意见、被修订目录和未来分批施行资料分别标示。',
        '归档为指定日期快照，不自动联网更新；升级需重审来源、适用期间、条文映射及算法边界。',
    ]
    return deepcopy(data)
