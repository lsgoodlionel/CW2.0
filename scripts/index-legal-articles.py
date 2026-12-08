#!/usr/bin/env python3
"""仅对已校验留存PDF生成首个明确条文的检索摘录/页码，不生成法律解释。"""
import json
from pathlib import Path
import re
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT/'backend/app/legal_library_seed.json'


def chinese(number):
    if number < 10:
        return '零一二三四五六七八九'[number]
    if number < 20:
        return '十' + (chinese(number % 10) if number % 10 else '')
    if number < 100:
        return chinese(number // 10)+'十'+(chinese(number % 10) if number % 10 else '')
    return str(number)


def index(data):
    documents = {d['url']: d for d in data['documents']}
    cache = {}
    for usage in data['usages']:
        usage.pop('article_anchor', None)
        doc = documents[usage['source_url']]
        if not doc['archive']:
            continue
        hit = re.search(r'第([一二三四五六七八九十百零〇\d]+)', usage['clause'])
        if not hit or any(x in usage['clause'] for x in ['征求意见', '原例', '附件']):
            continue
        number = hit.group(1)
        if number.isdigit():
            number = chinese(int(number))
        label = '第'+number+'条'
        if doc['id'] not in cache:
            pdf = PdfReader(ROOT/'frontend/public'/doc['archive']['pdf_url'].lstrip('/'))
            cache[doc['id']] = [re.sub(r'\s+', '', p.extract_text() or '') for p in pdf.pages]
        for page, text in enumerate(cache[doc['id']], 1):
            start = text.find(label)
            if start < 0:
                continue
            # Require prose after the heading, not a table-of-contents page number.
            tail = text[start+len(label):]
            if len(tail) < 12 or tail[:1].isdigit():
                continue
            stop = re.search(r'第[一二三四五六七八九十百零〇]+条', tail)
            body = tail[:stop.start()] if stop else tail[:650]
            if len(body) < 10:
                continue
            usage['article_anchor'] = dict(label=label, page=page, snippet=(label+body)[:700])
            break
    return data


if __name__ == '__main__':
    data = index(json.loads(SEED.read_text()))
    SEED.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n')
    print('已定位摘录', sum('article_anchor' in u for u in data['usages']), '；仅为文本检索位置，须核原文')
