"""法规完整归集、版本边界、原文完整性与只读路由；不连接公网或真实账套。"""
import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app.financial_rules import router
from app.legal_library import library

ROOT = Path(__file__).resolve().parents[2]


def test_source_inventory_does_not_silently_drop_new_runtime_or_history_urls():
    spec = importlib.util.spec_from_file_location('legal_inventory_check', ROOT/'scripts/check-legal-library.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    seed = json.loads((ROOT/'backend/app/legal_library_seed.json').read_text())
    assert module.refresh(seed) == seed


def test_every_saved_document_is_a_real_hash_verified_pdf_not_a_dynamic_template():
    data = library()
    assert data['summary']['documents'] >= 120
    for doc in data['documents']:
        assert doc['level'] in ('国家', '部委', '行业', '地方', '参考')
        assert set(doc['standards']) <= {'small', 'enterprise', 'common'}
        assert '名称待核' not in doc['title']
        if not doc['archive']:
            assert doc.get('retrieval', {}).get('reason')
            continue
        archive = doc['archive']
        path = ROOT/'frontend/public'/archive['pdf_url'].lstrip('/')
        assert path.read_bytes().startswith(b'%PDF-')
        assert hashlib.sha256(path.read_bytes()).hexdigest() == archive['sha256']
        pdf = PdfReader(path)
        assert len(pdf.pages) == archive['pages']
        if archive['kind'] == '官网页面文字排印':
            assert '{{data.' not in ''.join(p.extract_text() or '' for p in pdf.pages)
        if archive.get('original_url'):
            original = ROOT/'frontend/public'/archive['original_url'].lstrip('/')
            assert hashlib.sha256(original.read_bytes()).hexdigest() == archive['original_sha256']


def test_bidirectional_traceability_and_honest_version_or_engineering_boundaries():
    data = library()
    docs = {d['id']: d for d in data['documents']}
    for usage in data['usages']:
        assert usage in docs[usage['document_id']]['usages']
        assert usage['clause'] and usage['boundary'] and usage['method']
        assert all((ROOT/'backend/app'/path).is_file() for path in usage['paths'])
        if usage['page']:
            assert 1 <= usage['page'] <= docs[usage['document_id']]['archive']['pages']
    assert '征求意见' in docs['law_34e7a46934db']['status']
    assert '分批' in docs['law_d5ec669a2d37']['status']
    assert docs['law_5cdd7c69eddc']['level'] == '地方'
    assert docs['law_55e41bf3be32']['level'] == '国家'  # 浙江转载不变成地方法律
    assert any('工程' in u['kind'] and '阈值' in u['boundary'] for u in data['usages'])
    assert any(m['path'].endswith('personal_income_tax.py') and m['usage_indices'] for m in data['modules'])
    assert '压力测试' in docs['law_cccf3fc40f91']['title'] and '10号' in docs['law_cccf3fc40f91']['title']
    assert docs['law_f1459946803d']['title'].startswith('企业会计准则第28号')
    assert docs['cashflow_cas31']['title'].startswith('企业会计准则第31号')
    for usage in data['usages']:
        if anchor := usage.get('article_anchor'):
            assert anchor['label'] in anchor['snippet']
            assert 1 <= anchor['page'] <= docs[usage['document_id']]['archive']['pages']


def test_all_current_default_presets_have_non_fabricated_document_or_principle_entries():
    spec = importlib.util.spec_from_file_location('legal_preset_index', ROOT/'scripts/index-legal-presets.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    data = library()
    assert data['presets'] == module.preset_index(data['documents'])
    assert len(data['presets']) == 172
    assert sum(p['name'].endswith('（支付宝）') for p in data['presets']) == 16
    docs = {d['id']: d for d in data['documents']}
    for preset in data['presets']:
        assert preset['required_evidence'] and preset['boundary'] and preset['references']
        for ref in preset['references']:
            doc = docs[ref['document_id']]
            if ref['page']:
                assert 1 <= ref['page'] <= doc['archive']['pages']


def test_routes_are_authenticated_readonly_and_export_the_same_manifest():
    app = FastAPI()
    app.include_router(router)
    actor = {'user': None}

    @app.middleware('http')
    async def identity(request: Request, call_next):
        request.state.user = actor['user']
        return await call_next(request)

    with TestClient(app) as client:
        assert client.get('/api/financial-rules/legal-library').status_code == 401
        actor['user'] = SimpleNamespace(is_super_admin=False)
        assert client.get('/api/financial-rules/legal-library/export').status_code == 403
        actor['user'] = SimpleNamespace(is_super_admin=True)
        a = client.get('/api/financial-rules/legal-library')
        b = client.get('/api/financial-rules/legal-library/export')
        assert a.status_code == b.status_code == 200
        assert a.json() == b.json()
        assert 'attachment' in b.headers['content-disposition']
        csv = client.get('/api/financial-rules/legal-library/export?format=csv')
        assert csv.status_code == 200 and csv.content.startswith(b'\xef\xbb\xbf')
        assert '具体条文' in csv.text and '个人所得税' in csv.text
        assert '技术标识，无需法规原文' in csv.text
        assert client.get('/api/financial-rules/legal-library/export?format=html').status_code == 422
        assert client.post('/api/financial-rules/legal-library').status_code == 405
    # Callers cannot modify the frozen catalogue for another request.
    data = library()
    data['documents'].clear()
    assert library()['documents']


def test_original_36_archive_gaps_and_27_citation_gaps_are_resolved_honestly():
    data = library()
    assert data['summary']['pending_archive'] == 0
    assert data['summary']['pending_clauses'] == 0
    assert data['summary']['archived'] == 124
    assert data['summary']['non_document_sources'] == 1
    review = data['completion_review']
    assert review['original_pending_archive'] == 36 and review['original_pending_mapping'] == 27
    assert len(set(review['reviewed_document_ids'])) == 27
    docs = {d['id']: d for d in data['documents']}
    for ident in review['reviewed_document_ids']:
        assert docs[ident]['usages'] and docs[ident]['source_review']['checked_on'] == '2026-12-08'
    technical = docs['law_639476a62e2b']
    assert technical['archive'] is None  # A namespace URI is not a missing law and must not get a fake PDF.
    resolution = technical['archive_resolution']
    assert resolution['state'] == 'technical_identifier' and resolution['related_document_ids']
    import zipfile
    from xml.etree.ElementTree import fromstring
    for asset in resolution['source_assets']:
        path = ROOT/'frontend/public'/asset['file_url'].lstrip('/')
        assert hashlib.sha256(path.read_bytes()).hexdigest() == asset['sha256']
        with zipfile.ZipFile(path) as archive:
            for xsd in asset['xsd_evidence']:
                raw = archive.read(xsd['path'])
                assert hashlib.sha256(raw).hexdigest() == xsd['sha256']
                assert fromstring(raw).get('targetNamespace') == xsd['target_namespace']
    assert docs['law_92cae4a2f225']['effective_until'] == '2025-12-31'
    assert '2027' in docs['law_4522155a254b']['status']


def test_template_controls_have_specific_source_pages_and_lease_or_pit_boundaries():
    data = library()
    for preset in data['presets']:
        assert any(r['document_id'] == 'accounting_software' and r['page'] == 5 for r in preset['references'])
        if preset['standard'] == 'enterprise' and '租赁' in preset['signal']:
            assert any(r['document_id'] == 'law_6e7690eee1f4' for r in preset['references'])
        if preset['signal'] in ('车辆租赁', '服务器租赁'):
            assert any(r['document_id'] == 'law_a52736f1aabe' for r in preset['references'])


def test_topic_families_and_code_traces_are_explicit_without_invented_legal_hierarchy():
    data = library()
    docs = {d['id']: d for d in data['documents']}
    assert docs['small_appendix']['organization']['family'] == docs['small_standard']['organization']['family']
    assert any(r['document_id']=='small_standard' and '附录' in r['relationship'] for r in docs['small_appendix']['relations'])
    assert docs['law_6db5276dc737']['authority'] == '全国人大及其常委会'
    assert docs['law_2efd0269adbf']['authority'] == '国务院'
    for d in data['documents']:
        assert d['organization']['topic'] and d['organization']['family']
        assert all(r['document_id'] in docs for r in d['relations'])
    for u in data['usages']:
        assert len(u['implementation_trace']) == len(u['paths'])
        for t in u['implementation_trace']:
            source = ROOT/'backend/app'/t['path']
            assert t['sha256'] == hashlib.sha256(source.read_bytes()).hexdigest()
            assert t['inputs'] and t['decision'] and t['outputs'] and t['screen']
            assert all(f['line'] <= f['end_line'] for f in t['functions'])
