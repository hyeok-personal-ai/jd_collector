import io
import json
import sqlite3
import time

import numpy as np
import pytest
from test_skill_matching import client

from app.experience import ExperienceStore, extract_document, index_documents
from app.vector_index import MODEL_KEY, DIM

HEADERS = {'X-Radar-Request': '1'}
TEXT = 'Synthetic project: built a Java Spring API, measured Redis caching and tested Docker deployment.'


def test_position_report_keeps_personal_evidence_opt_in(client):
    job_id = client.get('/api/jobs').json()['items'][0]['id']
    params = {'kind': 'position', 'ids': [job_id], 'format': 'json'}
    response = client.post('/api/reports', json=params, headers=HEADERS)
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    item = response.json()['items'][0]
    assert item['job_id'] == job_id and item['position']['source_url']
    assert item['personal_assessments'] == []
    doc = ExperienceStore().save('Synthetic evidence', 'resume', 'Java', TEXT)
    result = client.post('/api/reports', json={**params, 'document_ids': [doc['id']]}, headers=HEADERS)
    assert result.status_code == 200
    assert result.json()['items'][0]['personal_assessments'][0]['variant'] == 'Java'
    assert client.post('/api/reports', json={**params, 'document_ids': [99999]}, headers=HEADERS).status_code == 422
    html = client.post('/api/reports', json={**params, 'format': 'html'}, headers=HEADERS)
    assert html.status_code == 200 and '회사·포지션 지원 리포트' in html.text


def test_position_report_cites_relevant_pages_next_to_personal_edit(client):
    from pathlib import Path
    from app import api
    from app.control import data_dir
    from app.database import Job, get_session

    job_id = client.get('/api/jobs').json()['items'][0]['id']
    session = api.app.dependency_overrides[get_session]()
    db = next(session)
    try:
        db.get(Job, job_id).body_text = '자격요건\nLLM을 활용한 API 설계 경험\n백엔드 실무 경력 5년 이상'
        db.commit()
    finally:
        session.close()
    guides = [
        {'source': 'Example AI Guide', 'pages': [2, 3], 'principle': 'Describe work and validation.', 'uses': ['ai']},
        {'source': 'Example Design Guide', 'pages': [7], 'principle': 'Show design choices.', 'uses': ['design']},
        {'source': 'Example Unrelated Guide', 'pages': [10], 'principle': 'Describe timing.', 'uses': ['measurement']},
    ]
    guide_file = Path(data_dir()) / 'writing-guides.json'
    guide_file.write_text(json.dumps(guides), encoding='utf-8')
    doc = ExperienceStore().save('Synthetic resume', 'resume', 'Java', TEXT)
    params = {'kind': 'position', 'ids': [job_id], 'document_ids': [doc['id']]}
    response = client.post('/api/reports', json={**params, 'format': 'json'}, headers=HEADERS)
    assert response.status_code == 200
    guidance = response.json()['items'][0]['personal_assessments'][0]['guidance']
    technical = next(row for row in guidance if 'LLM' in row['requirement'])
    assert [ref['source'] for ref in technical['writing_guide_refs']] == ['Example AI Guide', 'Example Design Guide']
    assert technical['writing_guide_refs'][0]['pages'] == [2, 3]
    assert '[실제 프로젝트]' in technical['resume_template']
    eligibility = next(row for row in guidance if '5년' in row['requirement'])
    assert eligibility['writing_guide_refs'] == [] and eligibility['resume_template'] is None
    for fmt in ('md', 'html'):
        response = client.post('/api/reports', json={**params, 'format': fmt}, headers=HEADERS)
        assert response.status_code == 200 and '보완 기준 출처 · Example AI Guide · PDF 2, 3쪽' in response.text
    pypdf = pytest.importorskip('pypdf')
    pdf = client.post('/api/reports', json={**params, 'format': 'pdf'}, headers=HEADERS)
    assert pdf.status_code == 200
    assert 'Example AI Guide' in ''.join(page.extract_text() for page in pypdf.PdfReader(io.BytesIO(pdf.content)).pages)


def test_document_lifecycle_and_input_guards(client):
    body = {'title': 'Synthetic portfolio', 'kind': 'portfolio', 'variant': 'Java', 'text': TEXT}
    assert client.post('/api/documents', json=body).status_code == 403
    r = client.post('/api/documents', json=body, headers=HEADERS)
    assert r.status_code == 200
    row = r.json()
    assert row['status'] == 'pending' and row['text'] == TEXT
    listed = client.get('/api/documents').json()['items']
    assert len(listed) == 1 and 'text' not in listed[0]
    assert client.put(f"/api/documents/{row['id']}", json={**body, 'text': TEXT+' Updated.'}, headers=HEADERS).status_code == 200
    assert client.post('/api/recommendations', json={'document_ids':[row['id']]},headers=HEADERS).json()['status']=='index_pending'
    assert client.delete(f"/api/documents/{row['id']}", headers=HEADERS).json()['deleted']
    assert client.get(f"/api/documents/{row['id']}").status_code == 404
    assert client.post('/api/documents',json={**body,'file_base64':'!!'},headers=HEADERS).status_code==422


def test_confirmed_career_facts_are_optional_private_and_guarded(client):
    assert client.get('/api/candidate-facts').json()['professional_months'] is None
    assert client.put('/api/candidate-facts',json={'professional_months':0}).status_code==403
    r = client.put('/api/candidate-facts',json={'professional_months':0},headers=HEADERS)
    assert r.json()['source']=='user_confirmed' and r.json()['professional_months']==0
    assert client.put('/api/candidate-facts',json={'professional_months':True},headers=HEADERS).status_code==422
    assert client.put('/api/candidate-facts',json={'professional_months':721},headers=HEADERS).status_code==422
    assert client.put('/api/candidate-facts',json={'professional_months':None},headers=HEADERS).json()['source']=='unknown'


def test_document_storage_is_reported_and_reclaim_requires_write_guard(client):
    baseline = client.get('/api/storage').json()
    store = ExperienceStore()
    saved = store.save('Synthetic', 'resume', 'General', TEXT)
    current = client.get('/api/storage').json()
    assert current['document_bytes'] > 0
    assert current['document_bytes'] >= baseline['document_bytes']
    assert client.post('/api/storage/reclaim-documents').status_code == 403
    response = client.post('/api/storage/reclaim-documents', headers=HEADERS)
    assert response.status_code == 200 and response.json()['reclaimed_bytes'] >= 0
    assert store.get(saved['id'])['text'] == TEXT


class Tokenizer:
    def encode(self, text, **kwargs):
        return type('Tokens', (), {'offsets':[(i,i+1) for i in range(len(text))]})()


class Model:
    def embed(self, chunks, **kwargs):
        for text in chunks:
            vector=np.zeros(DIM,dtype='<f4');vector[0]=1
            yield vector


def test_shared_document_is_extracted_and_indexed_once_and_released_after_last_reference(tmp_path, monkeypatch):
    from app import experience
    from app import storage_budget

    monkeypatch.setenv('RADAR_DATA_DIR', str(tmp_path))
    store = ExperienceStore()
    extracted = []
    real_extract = experience.extract_document

    def extract(filename, data):
        extracted.append(filename)
        return real_extract(filename, data)

    monkeypatch.setattr(experience, 'extract_document', extract)
    payload = (TEXT + '\n') * 200
    original = tmp_path / 'original.txt'
    original.write_bytes(payload.encode())
    first = store.save('First', 'resume', 'Java', '', attachment=(original.name, original.read_bytes()))
    second = store.save('Second', 'portfolio', 'Java', '', attachment=('copy.txt', original.read_bytes()))
    assert extracted == ['original.txt'] and first['id'] != second['id']
    assert index_documents(Model(), Tokenizer(), store) == 1
    document_bytes = storage_budget.document_storage()['document_bytes']
    assert store.get(second['id'])['status'] == 'ready'
    assert store.save('Renamed', 'portfolio', 'Java', second['text'], document_id=second['id'])['status'] == 'ready'
    assert index_documents(Model(), Tokenizer(), store) == 0
    store.delete(first['id'])
    assert store.get(second['id'])['text'] == second['text']
    store.delete(second['id'])
    store.reclaim_pages()
    with store.connection() as db:
        assert db.execute('SELECT count(*) FROM document_content').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM document_extractions').fetchone()[0] == 0
    assert original.read_bytes() == payload.encode()
    assert storage_budget.document_storage()['document_bytes'] < document_bytes
    assert store.save('New', 'resume', 'Java', TEXT)['id'] > second['id']


def test_legacy_document_migration_preserves_identity_facts_and_ready_vectors(tmp_path):
    from app.experience import document_model_key

    path = tmp_path / 'legacy.sqlite3'
    connection = sqlite3.connect(path)
    connection.executescript("""CREATE TABLE documents (
        id INTEGER PRIMARY KEY,title TEXT,kind TEXT,variant TEXT,text TEXT,content_hash TEXT,
        enabled INTEGER,created_at REAL,updated_at REAL,model TEXT,indexed_hash TEXT,chunks TEXT,vectors BLOB,error TEXT);
        CREATE TABLE candidate_facts(id INTEGER PRIMARY KEY,professional_months INTEGER,updated_at REAL);
        INSERT INTO candidate_facts VALUES (1,12,10);""")
    vector = np.ones(DIM, dtype='<f4').tobytes()
    connection.executemany('INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)', [
        (7, 'Ready', 'resume', 'Java', TEXT, 'digest', 1, 10, 11, document_model_key(), 'digest', json.dumps([TEXT]), vector, None),
        (9, 'Pending', 'portfolio', 'Java', TEXT, 'digest', 0, 10, 12, None, None, None, None, None),
    ])
    connection.commit()
    connection.close()

    store = ExperienceStore(path)
    assert [item['id'] for item in store.list()] == [7, 9]
    assert store.get(9)['status'] == 'ready' and store.candidate_facts()['professional_months'] == 12
    with store.connection() as db:
        assert db.execute('SELECT count(*) FROM document_content').fetchone()[0] == 1
        assert db.execute('SELECT vectors FROM document_content').fetchone()[0] == vector
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert ExperienceStore(path).get(7)['title'] == 'Ready'


def test_storage_limit_keeps_document_pending_without_running_model(tmp_path, monkeypatch):
    from app import storage_budget

    store = ExperienceStore(tmp_path / 'docs.sqlite3')
    row = store.save('Synthetic', 'resume', 'Java', TEXT)
    monkeypatch.setattr(storage_budget, 'storage_status', lambda: {'available_bytes': 0})

    class MustNotRun:
        def embed(self, *args, **kwargs):
            pytest.fail('Embedding must not start without storage')

    with pytest.raises(storage_budget.StorageBudgetExceeded):
        index_documents(MustNotRun(), Tokenizer(), store)
    assert store.get(row['id'])['status'] == 'pending'


def test_index_edit_race_and_errors_do_not_spin(tmp_path):
    store=ExperienceStore(tmp_path/'docs.db')
    row=store.save('Synthetic','portfolio','Java',TEXT)
    class EditingModel(Model):
        def embed(self,chunks,**kwargs):
            store.save('Synthetic','portfolio','Java',TEXT+' Changed during indexing.',document_id=row['id'])
            yield from super().embed(chunks,**kwargs)
    index_documents(EditingModel(),Tokenizer(),store)
    assert store.get(row['id'])['status']=='pending'
    assert index_documents(Model(),Tokenizer(),store)==1
    assert store.get(row['id'])['status']=='ready'
    assert index_documents(Model(),Tokenizer(),store)==0
    store.save('Synthetic','portfolio','Java',TEXT+' Next edit.',document_id=row['id'])
    class BrokenModel:
        def embed(self,*args,**kwargs):raise RuntimeError('Synthetic failure')
    assert index_documents(BrokenModel(),Tokenizer(),store)==1
    assert store.get(row['id'])['status']=='error'
    assert index_documents(BrokenModel(),Tokenizer(),store)==0


def test_recommendation_prefilters_closed_and_stale_embeddings(client):
    from app import api
    from app.database import Job,JobEmbedding,get_session
    from sqlalchemy import select
    from app.experience import recommend
    store=ExperienceStore();doc=store.save('Synthetic','resume','General',TEXT)
    index_documents(Model(),Tokenizer(),store)
    session=api.app.dependency_overrides[get_session]();db=next(session)
    try:
        jobs=db.scalars(select(Job)).all()
        vector=np.zeros(DIM,dtype='<f4');vector[0]=1
        for job in jobs:
            db.add(JobEmbedding(job_id=job.id,content_hash=job.content_hash,model=MODEL_KEY,
                vector=vector.tobytes(),chunks=[job.title,job.body_text],chunk_vectors=np.stack([vector,vector]).tobytes()))
        db.commit()
        conditions=api.job_conditions(open_only=True,role='backend_infra')
        result=recommend(db,[doc['id']],conditions)
        assert result['eligible']==result['compared']==2
        assert all(item['job']['source_status']=='open' for item in result['items'])
        assert all(p['text'] in TEXT for item in result['items'] for p in item['evidence_pairs'])
        job=jobs[0];job.content_hash='changed';db.commit()
        result=recommend(db,[doc['id']],conditions)
        assert result['unindexed']==1
        assert job.id not in [item['job']['id'] for item in result['items']]
    finally:session.close()


def test_document_evidence_beats_cosine_and_explicit_mismatch_is_excluded(client):
    from datetime import date
    from app import api
    from app.database import Job, JobEmbedding, get_session
    from sqlalchemy import select

    store = ExperienceStore()
    document = store.save('QA Java', 'resume', 'Java',
        'Java로 결제 API를 구현했습니다. 동기 방식을 선택하고 실패 시 재시도를 테스트했습니다.')
    duplicate = store.save('QA 복제', 'portfolio', 'Java', document['text'])
    store.save_candidate_facts(0)
    index_documents(Model(), Tokenizer(), store)
    override = api.app.dependency_overrides[get_session]()
    db = next(override)
    try:
        bodies = {
            'a': ('자격요건\nKubernetes 운영 경험', 0, date(2090, 1, 1)),
            'b': ('담당 업무\nJava API를 개발합니다.\n자격요건\nJava 개발 경험', 1, date(2090, 1, 2)),
            'c': ('자격요건\n백엔드 실무 경력 5년 이상', 0, date(2090, 1, 1)),
        }
        for job in db.scalars(select(Job).where(Job.external_id.in_(bodies))):
            job.body_text, axis, job.deadline_on = bodies[job.external_id]
            vector = np.zeros(DIM, dtype='<f4')
            vector[axis] = 1
            db.add(JobEmbedding(job_id=job.id, content_hash=job.content_hash, model=MODEL_KEY,
                vector=vector.tobytes(), chunks=[job.title, job.body_text],
                chunk_vectors=np.stack([vector, vector]).tobytes()))
        db.commit()
        payload = {'document_ids': [document['id']], 'filters': {'it_only': False}}
        ranked = client.post('/api/recommendations', json=payload, headers=HEADERS).json()
        assert [item['job']['external_id'] for item in ranked['items']] == ['b', 'a']
        assert ranked['excluded_ineligible'] == 1
        best, tempting = ranked['items']
        assert best['fit']['score'] > tempting['fit']['score']
        assert best['similarity'] < tempting['similarity']
        assert '검증 근거' in best['fit']['evidence'][0]['signals']
        both = client.post('/api/recommendations', json={**payload, 'document_ids':
            [document['id'], duplicate['id']]}, headers=HEADERS).json()
        assert both['items'][0]['fit']['score'] == best['fit']['score']
        by_date = client.post('/api/recommendations', json={**payload, 'sort': 'deadline'}, headers=HEADERS).json()
        assert [item['job']['external_id'] for item in by_date['items']] == ['a', 'b']
        report = client.post('/api/reports', json={'kind': 'position', 'format': 'json',
            'ids': [best['job']['id']], 'document_ids': [document['id']]}, headers=HEADERS).json()
        assert report['items'][0]['personal_assessments'][0]['fit'] == best['fit']
    finally:
        override.close()


def test_report_escapes_untrusted_source_and_pdf_korean():
    from app.reports import html_report,markdown,pdf_report
    blocks=[('title','한글 공고 분석'),('quote','<script>alert(1)</script> Java & Spring'),('link','javascript:alert(1)')]
    html=html_report(blocks)
    assert '<script>' not in html and 'href="javascript:' not in html
    assert '&lt;script&gt;' in markdown(blocks)
    pytest.importorskip('reportlab')
    pypdf=pytest.importorskip('pypdf')
    pdf=pdf_report(blocks)
    reader=pypdf.PdfReader(io.BytesIO(pdf))
    assert len(reader.pages)>=1
    assert 'Java' in reader.pages[0].extract_text()


def test_variant_comparison_same_pool_separate_evidence_and_report(client):
    from app import api
    from app.database import Job, JobEmbedding, get_session
    from datetime import date
    from sqlalchemy import select
    store = ExperienceStore()
    java = store.save('Synthetic Java', 'resume', 'Java', 'Java와 Spring API를 구현하고 Redis 오류 경로를 테스트했습니다.')
    node = store.save('Synthetic Node', 'resume', 'Node', 'Node.js API를 구현하고 요청자 소유권과 삭제 경계를 테스트했습니다.')
    index_documents(Model(), Tokenizer(), store)
    session = api.app.dependency_overrides[get_session](); db = next(session)
    try:
        vector = np.zeros(DIM, dtype='<f4'); vector[0] = 1
        for job in db.scalars(select(Job)).all():
            job.body_text = '자격요건\nJava 개발 경험\n우대사항\nRedis 사용 경험'
            db.add(JobEmbedding(job_id=job.id, content_hash=job.content_hash, model=MODEL_KEY,
                vector=vector.tobytes(), chunks=[job.title, job.body_text], chunk_vectors=np.stack([vector, vector]).tobytes()))
        db.commit()
        payload = {'document_ids':[java['id'],node['id']], 'filters':{'open_only':True,'it_only':False,'role':'backend_infra'}}
        assert client.post('/api/recommendations/compare', json=payload).status_code == 403
        result = client.post('/api/recommendations/compare', json=payload, headers=HEADERS).json()
        assert result['status'] == 'ready' and result['compared'] == 2
        assert result['eligible'] == 2 and result['unindexed'] == 0
        both = client.post('/api/recommendations/compare', json={**payload,'filters':{'it_only':False,'role':'backend_server'}}, headers=HEADERS).json()
        assert both['compared']==2
        for item in result['items']:
            assert item['best_variant'] == 'Java'
            assert len(item['variants']) == 2
            for variant in item['variants']:
                for row in variant['assessment']['requirements']:
                    assert all(e['variant'] == variant['variant'] for e in row['evidence'])
        first, second = result['items']
        db.get(Job, first['job']['id']).deadline_on = date(2090, 1, 3)
        db.get(Job, second['job']['id']).deadline_on = date(2090, 1, 2)
        db.commit()
        deadline_payload = {**payload, 'sort': 'deadline'}
        deadline = client.post('/api/recommendations/compare', json=deadline_payload, headers=HEADERS).json()
        assert deadline['sort'] == 'deadline'
        assert [item['job']['id'] for item in deadline['items']] == [second['job']['id'], first['job']['id']]
        for original, ordered in zip(result['items'], reversed(deadline['items'])):
            assert [(row['variant'], row['rank']) for row in original['variants']] == [
                (row['variant'], row['rank']) for row in ordered['variants']]
            assert original['fit']['score'] == ordered['fit']['score']
        deadline_report = client.post('/api/reports', json={**deadline_payload, 'kind':'variants','format':'md'}, headers=HEADERS)
        assert deadline_report.status_code == 200
        assert deadline_report.text.index('## ' + second['job']['title']) < deadline_report.text.index('## ' + first['job']['title'])
        for fmt in ('html', 'md'):
            r = client.post('/api/reports', json={**payload, 'kind':'variants','format':fmt}, headers=HEADERS)
            assert r.status_code == 200 and 'SHA-256' in r.text
            assert 'Java' in r.text and 'Node' in r.text
        store.save('Synthetic Node', 'resume', 'Node', TEXT+' Edited.', document_id=node['id'])
        assert client.post('/api/recommendations/compare', json=payload, headers=HEADERS).json()['status'] == 'index_pending'
        assert client.post('/api/reports', json={**payload,'kind':'variants'}, headers=HEADERS).status_code == 409
        assert client.post('/api/recommendations/compare', json={'document_ids':[java['id']]}, headers=HEADERS).status_code == 422
    finally:
        session.close()


def test_report_endpoints_and_text_input_limits(client):
    ids=[x['id'] for x in client.get('/api/jobs').json()['items'][:2]]
    for fmt in ('html','md'):
        response=client.post('/api/reports',json={'ids':ids,'format':fmt},headers=HEADERS)
        assert response.status_code==200 and response.headers['cache-control']=='no-store'
    assert client.post('/api/reports',json={'ids':[]},headers=HEADERS).status_code==422
    assert client.post('/api/reports',json={'ids':[99999]},headers=HEADERS).status_code==404
    assert extract_document('sample.md',TEXT.encode())==TEXT
    with pytest.raises(ValueError):extract_document('sample.exe',b'contents')
    with pytest.raises(ValueError):extract_document('sample.txt',b'X'*120001)


def test_qa_expiry_restores_daily_and_preserves_failure_backoff(tmp_path,monkeypatch):
    from app.control import ControlStore
    store=ControlStore(tmp_path/'control.db')
    with store.connection() as db:
        db.execute('INSERT INTO targets(key,spec,enabled,status) VALUES(?,?,1,?)',('qa-public',json.dumps({'kind':'public'}),'completed'))
    qa=store.begin_qa(['qa-public'],60,120)
    store.enqueue(['qa-public']);task=store.claim()
    store.finish(task,status='failed',error='robots.txt check returned 502')
    with store.connection() as db:
        row=db.execute('SELECT * FROM targets WHERE key=?',('qa-public',)).fetchone()
    assert row['next_due']-row['checked_at']>=1800
    monkeypatch.setattr('app.control.time.time',lambda:qa['expires_at']+1)
    settings=store.settings()
    assert settings['auto_collect'] is True and settings['interval_hours']==24 and settings['qa_schedule']=={}
    with pytest.raises(ValueError):store.begin_qa(['qa-public'])


def test_document_page_footer_is_not_experience():
    from app.experience import substantive_chunk
    assert not substantive_chunk('이력서 2 / 2')
    assert not substantive_chunk('[페이지 3] 포트폴리오 이름 3 / 10')
    assert substantive_chunk('Redis 캐시 도입 전후의 응답 시간을 측정하고 데이터 갱신 시 캐시 무효화를 검증했습니다.')


def test_explicit_pause_during_qa_does_not_resume_at_expiry(tmp_path,monkeypatch):
    from app.control import ControlStore
    store=ControlStore(tmp_path/'control.db')
    with store.connection() as db:
        db.execute('INSERT INTO targets(key,spec,enabled,status) VALUES(?,?,1,?)',('qa-public',json.dumps({'kind':'public'}),'completed'))
    qa=store.begin_qa(['qa-public'],60,120)
    store.save_settings({'auto_collect':False})
    monkeypatch.setattr('app.control.time.time',lambda:qa['expires_at']+1)
    assert store.settings()['auto_collect'] is False
    assert store.settings()['qa_schedule']=={}


def test_variant_selection_does_not_overstate_similarity():
    from app.experience import variant_selection
    def item(supported, score):
        return {'assessment': {'required_counts': {'supported': supported, 'unknown': 2, 'mismatch': 0},
                'priority': '보완 후 지원', 'resume_supported': supported}, 'similarity': score}
    assert variant_selection([('Node', 1, item(0, .9)), ('Java', 1, item(0, .5))])[0] == 'insufficient_evidence'
    assert variant_selection([('Node', 1, item(2, .59)), ('Java', 1, item(2, .58))])[0] == 'tie'
    assert variant_selection([('Java', 1, item(3, .59)), ('Node', 1, item(2, .58))]) == ('supported', 'Java')
