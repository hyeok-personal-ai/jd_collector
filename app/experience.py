"""Private document storage and evidence-based matching; never part of cloud state."""
import hashlib
import io
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .control import data_dir

MAX_BYTES = 12_000_000
MAX_TEXT = 120_000


def document_model_key():
    from .vector_index import MODEL_KEY
    return MODEL_KEY + ':experience-v2'


def variant_selection(variants):
    """Keep a reference variant for details without inventing a clear winner."""
    name, _, winner = variants[0]
    counts = winner['assessment']['required_counts']
    if not counts['supported'] and not winner.get('fit', {}).get('evidence'):
        return 'insufficient_evidence', '선택 근거 부족 (상세 기준: ' + name + ')'
    if len(variants) > 1:
        other = variants[1][2]
        a, b = winner['assessment'], other['assessment']
        if winner.get('fit') and other.get('fit'):
            if (winner['fit']['eligibility'] == other['fit']['eligibility']
                    and abs(winner['fit']['score'] - other['fit']['score']) < 2):
                return 'tie', '뚜렷한 우위 없음 (상세 기준: ' + name + ')'
        elif (a['priority'] == b['priority'] and a['required_counts'] == b['required_counts']
                and a['resume_supported'] == b['resume_supported']
                and abs(winner['similarity'] - other['similarity']) < 0.02):
            return 'tie', '뚜렷한 우위 없음 (상세 기준: ' + name + ')'
    return 'supported', name


def substantive_chunk(text):
    import re
    cleaned = re.sub(r'\[페이지 \d+\]', '', text)
    cleaned = re.sub(r'[^\n]{0,35}(?:이력서|포트폴리오)\s*\d+\s*/\s*\d+[^\n]*', '', cleaned)
    return len(re.findall(r'[가-힣A-Za-z]', cleaned)) >= 20


def extract_document(filename, content):
    if not content or len(content) > MAX_BYTES:
        raise ValueError('파일은 12MB 이하로 선택하세요.')
    extension = filename.lower().rsplit('.', 1)[-1]
    if extension == 'pdf':
        from pypdf import PdfReader
        try:
            reader = PdfReader(io.BytesIO(content))
            if reader.is_encrypted or len(reader.pages) > 80:
                raise ValueError('암호 없는 80페이지 이하 PDF가 필요합니다.')
            text = '\n\n'.join(f'[페이지 {i+1}]\n{page.extract_text() or ""}'
                                for i, page in enumerate(reader.pages))
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError('PDF를 읽지 못했습니다. 텍스트 문서로 다시 저장해 주세요.') from exc
        # Page labels alone must not make an image-only PDF look successfully read.
        import re
        if len(re.sub(r'\[페이지 \d+\]|\s', '', text)) < 30:
            raise ValueError('텍스트가 없는 스캔 PDF입니다. OCR 처리하거나 내용을 붙여넣어 주세요.')
    elif extension in ('txt', 'md'):
        try:
            text = content.decode('utf-8-sig')
        except UnicodeError as exc:
            raise ValueError('UTF-8 텍스트 파일로 저장해 주세요.') from exc
    else:
        raise ValueError('PDF, Markdown, TXT 파일을 지원합니다.')
    if len(text) > MAX_TEXT:
        raise ValueError('추출한 문서가 너무 깁니다. 12만 자 이하로 나누어 주세요.')
    return text.strip()


class ExperienceStore:
    def __init__(self, path=None):
        self.path = Path(path) if path else data_dir() / 'experience.sqlite3'
        with self.connection() as db:
            if db.execute('PRAGMA user_version').fetchone()[0] == 2:
                return
            db.execute('PRAGMA auto_vacuum=INCREMENTAL')
            db.execute('BEGIN IMMEDIATE')
            if db.execute('PRAGMA user_version').fetchone()[0] == 2:
                return
            legacy = db.execute("SELECT 1 FROM sqlite_master WHERE name='documents'").fetchone()
            if legacy:
                from .storage_budget import require_capacity
                require_capacity(self.path.stat().st_size * 2 + 64_000)
                db.execute('ALTER TABLE documents RENAME TO legacy_documents')
            db.execute("""CREATE TABLE document_content (
              content_hash TEXT PRIMARY KEY, text TEXT NOT NULL,
              model TEXT, chunks TEXT, vectors BLOB, error TEXT,
              CHECK ((chunks IS NULL) = (vectors IS NULL)))""")
            db.execute("""CREATE TABLE documents (
              id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, kind TEXT NOT NULL,
              variant TEXT NOT NULL, content_hash TEXT NOT NULL REFERENCES document_content(content_hash),
              enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL)""")
            db.execute('CREATE INDEX documents_content ON documents(content_hash)')
            db.execute("""CREATE TABLE document_extractions (
              file_hash TEXT PRIMARY KEY, content_hash TEXT NOT NULL
              REFERENCES document_content(content_hash) ON DELETE CASCADE)""")
            db.execute("""CREATE TABLE IF NOT EXISTS candidate_facts (
              id INTEGER PRIMARY KEY CHECK(id=1), professional_months INTEGER,
              updated_at REAL NOT NULL)""")
            db.execute("""CREATE VIEW document_rows AS
              SELECT d.*, c.text, c.model, c.chunks, c.vectors, c.error,
                CASE WHEN c.vectors IS NOT NULL THEN d.content_hash END AS indexed_hash
              FROM documents d JOIN document_content c USING (content_hash)""")
            if legacy:
                key = document_model_key()
                db.execute("""INSERT OR IGNORE INTO document_content (content_hash,text,model,chunks,vectors)
                    SELECT content_hash,text,model,chunks,vectors FROM legacy_documents
                    WHERE model=? AND indexed_hash=content_hash AND chunks IS NOT NULL AND vectors IS NOT NULL
                    ORDER BY updated_at DESC, id DESC""", (key,))
                db.execute("""INSERT OR IGNORE INTO document_content (content_hash,text)
                    SELECT content_hash,text FROM legacy_documents ORDER BY updated_at DESC, id DESC""")
                db.execute("""INSERT INTO documents (id,title,kind,variant,content_hash,enabled,created_at,updated_at)
                    SELECT id,title,kind,variant,content_hash,enabled,created_at,updated_at FROM legacy_documents""")
                db.execute('DROP TABLE legacy_documents')
            db.execute('PRAGMA user_version=2')

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA secure_delete=ON')
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def save(self, title, kind, variant, text, enabled=True, document_id=None, *, attachment=None):
        if kind not in ('resume', 'portfolio', 'experience'):
            raise ValueError('문서 종류를 선택하세요.')
        extraction_key = None
        if attachment is not None:
            filename, content = attachment
            extension = filename.lower().rsplit('.', 1)[-1]
            extraction_key = '1:' + extension + ':' + hashlib.sha256(content).hexdigest()
            with self.connection() as db:
                saved = db.execute("""SELECT text FROM document_extractions
                    JOIN document_content USING (content_hash) WHERE file_hash=?""", (extraction_key,)).fetchone()
            text = saved['text'] if saved else extract_document(filename, content)
        text = text.strip()
        if not title.strip() or len(title) > 160 or len(variant) > 80 or not 30 <= len(text) <= MAX_TEXT:
            raise ValueError('제목과 30~120,000자의 문서 내용이 필요합니다.')
        digest = hashlib.sha256(text.encode()).hexdigest()
        now = time.time()
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = None
            if document_id is not None:
                previous = db.execute('SELECT content_hash FROM documents WHERE id=?', (document_id,)).fetchone()
                if not previous:
                    raise KeyError(document_id)
            elif db.execute('SELECT count(*) FROM documents').fetchone()[0] >= 100:
                raise ValueError('문서는 최대 100개까지 보관할 수 있습니다.')
            db.execute('INSERT OR IGNORE INTO document_content (content_hash,text) VALUES (?,?)', (digest,text))
            if extraction_key:
                db.execute('INSERT OR IGNORE INTO document_extractions VALUES (?,?)', (extraction_key,digest))
            values = (title.strip(), kind, variant.strip(), digest, int(enabled), now)
            if previous:
                db.execute("""UPDATE documents SET title=?,kind=?,variant=?,content_hash=?,enabled=?,updated_at=?
                    WHERE id=?""", (*values, document_id))
                if previous['content_hash'] != digest:
                    self.release_content(db, previous['content_hash'])
            else:
                document_id = db.execute("""INSERT INTO documents (title,kind,variant,content_hash,enabled,updated_at,created_at)
                    VALUES (?,?,?,?,?,?,?)""", (*values, now)).lastrowid
            row = db.execute('SELECT * FROM document_rows WHERE id=?', (document_id,)).fetchone()
        return self.public(row, True)

    @staticmethod
    def release_content(db, digest):
        db.execute("""DELETE FROM document_content WHERE content_hash=?
            AND NOT EXISTS (SELECT 1 FROM documents WHERE content_hash=?)""", (digest, digest))
        db.execute('PRAGMA incremental_vacuum(256)').fetchall()

    @staticmethod
    def public(row, include_text=False):
        if row is None:
            raise KeyError('Document not found')
        result = {k: row[k] for k in ('id', 'title', 'kind', 'variant', 'enabled', 'created_at', 'updated_at', 'error')}
        result['characters'] = row['characters'] if 'characters' in row.keys() else len(row['text'])
        result['content_hash'] = row['content_hash']
        result['status'] = 'ready' if row['indexed_hash'] == row['content_hash'] and row['model'] == document_model_key() else ('error' if row['error'] else 'pending')
        if include_text:
            result['text'] = row['text']
        return result

    def get(self, document_id):
        with self.connection() as db:
            return self.public(db.execute('SELECT * FROM document_rows WHERE id=?', (document_id,)).fetchone(), True)

    def list(self):
        with self.connection() as db:
            return [self.public(row) for row in db.execute("""SELECT id,title,kind,variant,enabled,created_at,updated_at,
                length(text) AS characters,content_hash,model,indexed_hash,error FROM document_rows ORDER BY id""")]

    def delete(self, document_id):
        with self.connection() as db:
            row = db.execute('DELETE FROM documents WHERE id=? RETURNING content_hash', (document_id,)).fetchone()
            if not row:
                raise KeyError(document_id)
            self.release_content(db, row['content_hash'])

    def reclaim_pages(self):
        from .storage_budget import require_capacity

        with self.connection() as db:
            before = self.path.stat().st_size
            if not db.execute('PRAGMA freelist_count').fetchone()[0]:
                return 0
            if db.execute('PRAGMA auto_vacuum').fetchone()[0] == 2:
                db.execute('PRAGMA incremental_vacuum').fetchall()
            else:
                require_capacity(2 * before + 64_000)
                db.execute('PRAGMA auto_vacuum=INCREMENTAL')
                db.execute('VACUUM')
        return max(0, before - self.path.stat().st_size)

    def candidate_facts(self):
        with self.connection() as db:
            row = db.execute('SELECT professional_months,updated_at FROM candidate_facts WHERE id=1').fetchone()
        return {'professional_months': row['professional_months'] if row else None,
                'updated_at': row['updated_at'] if row else None,
                'source': 'user_confirmed' if row and row['professional_months'] is not None else 'unknown',
                'scope': '회사 소속 백엔드 개발 실무 경력. 교육·사이드 프로젝트 제외.'}

    def save_candidate_facts(self, professional_months):
        if professional_months is not None and (type(professional_months) is not int or not 0 <= professional_months <= 720):
            raise ValueError('실무 경력은 0~720개월 또는 미확인으로 입력하세요.')
        with self.connection() as db:
            db.execute('INSERT INTO candidate_facts(id,professional_months,updated_at) VALUES(1,?,?) '
                       'ON CONFLICT(id) DO UPDATE SET professional_months=excluded.professional_months,updated_at=excluded.updated_at',
                       (professional_months,time.time()))
        return self.candidate_facts()


def index_documents(model, tokenizer, store=None, limit=2):
    """Called only in the model worker, with compare-and-swap on edited content."""
    import numpy as np
    from .storage_budget import StorageBudgetExceeded, require_capacity
    from .vector_index import DIM
    model_key = document_model_key()
    store = store or ExperienceStore()
    with store.connection() as db:
        rows = db.execute("""SELECT c.content_hash,c.text FROM document_content c
            JOIN documents d USING (content_hash) WHERE d.enabled=1
                AND (c.model IS NULL OR c.model!=? OR (c.vectors IS NULL AND c.error IS NULL))
            GROUP BY c.content_hash ORDER BY min(d.updated_at), c.content_hash LIMIT ?""",
                          (model_key, limit)).fetchall()
    for row in rows:
        try:
            offsets = tokenizer.encode(row['text'], add_special_tokens=False).offsets
            chunks = [row['text'][offsets[start][0]:offsets[min(start+100, len(offsets))-1][1]]
                      for start in range(0, len(offsets), 80)]
            chunks = [chunk for chunk in chunks if substantive_chunk(chunk)]
            if not chunks:
                raise ValueError('No substantive document chunks')
            serialized = json.dumps(chunks, ensure_ascii=False)
            require_capacity(2 * (len(serialized.encode()) + len(chunks) * DIM * 4) + 64_000)
            vectors = np.asarray(list(model.embed(chunks, batch_size=16)), dtype='<f4')
            if vectors.shape != (len(chunks), DIM):
                raise ValueError('Invalid vector shape')
            vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
            if not np.isfinite(vectors).all():
                raise ValueError('Invalid vector')
            with store.connection() as db:
                db.execute("""UPDATE document_content SET model=?,chunks=?,vectors=?,error=NULL
                    WHERE content_hash=? AND EXISTS (SELECT 1 FROM documents WHERE content_hash=? AND enabled=1)""",
                           (model_key, serialized, vectors.tobytes(), row['content_hash'], row['content_hash']))
        except StorageBudgetExceeded:
            raise
        except Exception:
            with store.connection() as db:
                db.execute("""UPDATE document_content SET model=?,chunks=NULL,vectors=NULL,error=?
                    WHERE content_hash=? AND (model IS NULL OR model!=? OR vectors IS NULL)""",
                    (model_key, '문서 색인 실패. 분석 엔진 상태를 확인해 주세요.', row['content_hash'], model_key))
    return len(rows)


def recommend(db, document_ids, conditions=(), limit=20, store=None, *, analysis_cache=None,
              include_body=True, candidate_facts=None, include_mismatches=False, sort='fit',
              include_details=True):
    import heapq
    import numpy as np
    from sqlalchemy import select, func
    from .database import Job, JobEmbedding
    from .vector_index import MODEL_KEY, DIM
    from .posting_analysis import add_technology_evidence, structured_analysis
    from .schema import JobOut
    if not document_ids or len(document_ids) > 20:
        raise ValueError('비교할 문서를 1~20개 선택하세요.')
    store = store or ExperienceStore()
    candidate_facts = store.candidate_facts() if candidate_facts is None else candidate_facts
    with store.connection() as conn:
        docs = conn.execute('SELECT * FROM document_rows WHERE id IN (' + ','.join('?' * len(document_ids)) + ')', document_ids).fetchall()
    if len(docs) != len(set(document_ids)):
        raise ValueError('선택한 문서를 찾을 수 없습니다.')
    if any(not d['enabled'] or d['model'] != document_model_key() or d['content_hash'] != d['indexed_hash'] for d in docs):
        return {'status': 'index_pending', 'items': [], 'note': '선택 문서를 수정한 뒤 의미 색인을 갱신하고 있습니다.'}
    evidence = []
    matrices = []
    hashes = set()
    for doc in docs:
        if doc['content_hash'] in hashes:
            continue
        hashes.add(doc['content_hash'])
        chunks = json.loads(doc['chunks'])
        matrices.append(np.frombuffer(doc['vectors'], dtype='<f4').reshape(-1, DIM))
        evidence += [{'document_id': doc['id'], 'document_title': doc['title'], 'variant': doc['variant'], 'text': chunk} for chunk in chunks]
    vectors = np.concatenate(matrices)
    from .fit import composite_fit
    from .qualification import assess_analysis, assessment_guidance, document_passages
    passages = document_passages(docs)
    # Evaluate every filtered, currently indexed candidate. A low semantic
    # score alone must not discard a posting with direct requirement evidence.
    eligible = db.scalar(select(func.count()).select_from(Job).where(*conditions)) or 0
    query = select(Job, JobEmbedding.vector).join(JobEmbedding, JobEmbedding.job_id == Job.id).where(
        *conditions, JobEmbedding.model == MODEL_KEY, JobEmbedding.content_hash == Job.content_hash)
    best = []
    examined = 0
    excluded = 0
    for job, raw in db.execute(query.execution_options(yield_per=64)):
        # Give each unique document one contribution, regardless of length
        # or an extra copy registered under another document kind.
        scores = [matrix @ np.frombuffer(raw, dtype='<f4') for matrix in matrices]
        score = float(np.mean([np.mean(np.sort(values)[-3:]) for values in scores]))
        examined += 1
        cache_key = (job.id, job.content_hash)
        analysis = analysis_cache.get(cache_key) if analysis_cache is not None else None
        if analysis is None:
            analysis = structured_analysis(job, include_technologies=False)
            if analysis_cache is not None:
                analysis_cache[cache_key] = analysis
        assessment = assess_analysis(analysis, docs, passages, candidate_facts=candidate_facts,
                                     include_guidance=False)
        fit = composite_fit(assessment, float(score))
        mismatch = fit['eligibility'] == 'mismatch'
        if mismatch and not include_mismatches:
            excluded += 1
            continue
        deadline_order = -(job.deadline_on.toordinal() if job.deadline_on else 4_000_000)
        rank = (not mismatch, deadline_order if sort == 'deadline' else 0, fit['score'], score, -job.id)
        candidate = (rank, job.id, analysis, assessment, fit)
        if len(best) < limit:
            heapq.heappush(best, candidate)
        elif rank > best[0][0]:
            heapq.heapreplace(best, candidate)
    items = []
    for rank, job_id, analysis, assessment, fit in sorted(best, reverse=True):
        score = rank[3]
        if not include_details:
            items.append({'job': {'id': job_id}, 'similarity': round(score, 4),
                          'fit': fit, 'analysis': analysis, 'assessment': assessment,
                          'evidence_pairs': []})
            continue
        job = db.get(Job, job_id)
        embedding = db.get(JobEmbedding, job_id)
        if (not job or not embedding or embedding.content_hash != job.content_hash
                or analysis['provenance']['content_hash'] != job.content_hash):
            continue
        job_vectors = np.frombuffer(embedding.chunk_vectors, dtype='<f4').reshape(-1, DIM)
        scores = vectors @ job_vectors.T
        pairs = []
        used = set()
        # Skip the title when full requirement/duty chunks are available.
        for col in range(1 if len(embedding.chunks) > 1 else 0, len(embedding.chunks)):
            row = int(np.argmax(scores[:, col]))
            pairs.append({**evidence[row], 'posting_text': embedding.chunks[col], 'similarity': round(float(scores[row, col]), 4)})
        pairs.sort(key=lambda p: p['similarity'], reverse=True)
        selected = []
        for pair in pairs:
            key = (pair['document_id'], pair['text'])
            if key not in used:
                selected.append(pair); used.add(key)
            if len(selected) == 3:
                break
        assessment['guidance'] = assessment_guidance(assessment['requirements'], passages)
        job_out = JobOut.model_validate(job).model_dump(mode='json')
        if include_body:
            add_technology_evidence(job, analysis)
        else:
            job_out.pop('body_text', None)
        items.append({'job': job_out, 'similarity': round(score, 4),
                      'fit': fit,
                      'evidence_pairs': selected, 'analysis': analysis, 'guidance': assessment['guidance'],
                      'assessment': assessment})
    return {'status': 'ready', 'items': items, 'eligible': eligible, 'compared': examined,
            'excluded_ineligible': excluded,
            'unindexed': eligible-examined, 'documents': [ExperienceStore.public(d) for d in docs],
            'candidate_facts': candidate_facts,
            'note': '업무·필수·우대 근거와 의미 유사도를 합쳐 정렬했습니다. 적합도는 문서 근거를 비교하기 위한 점수입니다.'}


def compare_variants(db, document_ids, conditions=(), limit=20, store=None, *, combinations=(), sort='fit'):
    """Assess every indexed candidate against each variant, never blend versions."""
    from sqlalchemy import select, func
    from .database import Job
    from .posting_analysis import add_technology_evidence
    store = store or ExperienceStore()
    documents = {doc['id']: doc for doc in store.list()}
    groups = {}
    if combinations:
        seen = set()
        for pair in combinations:
            name = pair['name'].strip()
            ids = tuple(pair[field] for field in ('resume_id', 'portfolio_id') if pair[field])
            if not name or name in groups or not ids or ids in seen:
                raise ValueError('서로 다른 이름과 문서로 조합을 구성하세요.')
            for kind in ('resume', 'portfolio'):
                document_id = pair[kind + '_id']
                if document_id and (document_id not in documents or documents[document_id]['kind'] != kind):
                    raise ValueError('이력서와 포트폴리오 종류에 맞는 문서를 선택하세요.')
            seen.add(ids)
            groups[name] = list(ids)
    else:
        for document_id in dict.fromkeys(document_ids):
            doc = documents.get(document_id)
            if not doc:
                raise ValueError('선택한 문서를 찾을 수 없습니다.')
            if not doc['variant'].strip():
                raise ValueError('비교할 문서에 일반형·Node형·Java형 등 유형을 지정하세요.')
            groups.setdefault(doc['variant'], []).append(doc['id'])
    if not 2 <= len(groups) <= 5:
        raise ValueError('서로 다른 문서 유형을 2~5개 선택하세요.')
    eligible = db.scalar(select(func.count()).select_from(Job).where(*conditions)) or 0
    analysis_cache = {}
    candidate_facts = store.candidate_facts()
    results = {name: recommend(db, ids, conditions, max(1, eligible), store,
                analysis_cache=analysis_cache, include_body=False, candidate_facts=candidate_facts,
                include_mismatches=True, include_details=False) for name, ids in groups.items()}
    if any(r['status'] != 'ready' for r in results.values()):
        return {'status': 'index_pending', 'items': [], 'note': '모든 비교 문서의 색인이 완료되어야 같은 공고로 비교할 수 있습니다.'}
    # Surface conflicting metadata from same-company, same-title postings.
    # These remain separate records, never automatically merged as duplicates.
    import re
    related = {}
    for analysis in analysis_cache.values():
        org = analysis.get('organization') or ''
        if not org:
            continue
        title = analysis['title'].replace(org, '')
        key = (re.sub(r'\W+', '', org).casefold(), re.sub(r'\W+', '', title).casefold())
        related.setdefault(key, []).append(analysis)
    for group in related.values():
        conflicts = [(a, w) for a in group for w in a.get('quality_warnings', []) if w['code']=='deadline_conflict']
        for analysis in group:
            for other, warning in conflicts:
                if other['job_id'] == analysis['job_id']:
                    continue
                analysis['quality_warnings'].append({**warning, 'code':'related_source_conflict',
                    'message':f"같은 기업·제목의 다른 공고({other['job_id']})에 마감일 충돌이 있습니다. 동일 채용인지와 최종 기한을 확인하세요. 자동 병합하지 않았습니다."})
    for result in results.values():
        for item in result['items']:
            a = item['assessment']
            if item['analysis'].get('quality_warnings') and not a['required_counts']['mismatch']:
                a['priority'] = '조건 확인 필요'
                a['priority_reason'] = '공고 날짜·구역 또는 같은 제목의 다른 출처에 확인할 문제가 있습니다.'
                a['quality_warnings'] = item['analysis']['quality_warnings']
    def order(item):
        fit = item['fit']
        return (fit['eligibility'] == 'mismatch', -fit['score'], -item['similarity'], item['job']['id'])
    indexed = {}
    summaries = []
    # A concurrent collection update can invalidate an embedding during a run.
    # Intersect observed IDs so all displayed candidates have the same basis.
    stable = set.intersection(*({(i['job']['id'], i['analysis']['provenance']['content_hash']) for i in r['items']} for r in results.values()))
    common = {job_id for job_id, _ in stable}
    for name, result in results.items():
        ranked = sorted((i for i in result['items'] if i['job']['id'] in common), key=order)
        counts = {}
        for rank, item in enumerate(ranked, 1):
            a = item['assessment']; counts[a['priority']] = counts.get(a['priority'], 0)+1
            indexed.setdefault(item['job']['id'], []).append((name, rank, item))
        summaries.append({'variant': name, 'document_ids': groups[name], 'counts': counts,
                          'top_job_ids': [i['job']['id'] for i in ranked[:limit]]})
    combined = []
    for job_id, variants in indexed.items():
        variants.sort(key=lambda v: (*order(v[2])[:-1], v[0]))
        name, rank, winner = variants[0]
        selection_status, selection_label = variant_selection(variants)
        counts = winner['assessment']['required_counts']
        reasons = (f"{name}: 필수 근거 {counts['supported']}개, 미확인 {counts['unknown']}개, "
                   f"불일치 {counts['mismatch']}개. 이력서 자체에 근거가 있는 조건 {winner['assessment']['resume_supported']}개. "
                   f"복합 적합도 {winner['fit']['score']:.1f}점으로 비교했습니다.")
        variant_rows = []
        for n, r, i in variants:
            own = {a['requirement'] for a in i['assessment']['requirements'] if a['category'] == 'required' and a['state'] == 'supported'}
            others = {a['requirement'] for other, _, result in variants if other != n
                      for a in result['assessment']['requirements'] if a['category'] == 'required' and a['state'] == 'supported'}
            variant_rows.append({'variant': n, 'rank': r, 'similarity': i['similarity'],
                'fit': i['fit'],
                'assessment': i['assessment'], 'evidence_pairs': i['evidence_pairs'],
                'distinct_evidence': sorted(own-others), 'evidence_in_other_versions': sorted(others-own)})
        combined.append({'job': winner['job'], 'analysis': winner['analysis'],
            'fit': winner['fit'],
            'best_variant': name, 'selection_status': selection_status,
            'selection_label': selection_label, 'priority': winner['assessment']['priority'],
            'best_variant_reason': reasons, 'variants': variant_rows,
            '_order': order(winner)})
    def display_order(item):
        fit_order = item['_order']
        if sort == 'deadline':
            deadline = item['analysis']['conditions']['deadline_on']
            return (fit_order[0], deadline is None, deadline or '', *fit_order[1:])
        return fit_order

    combined.sort(key=display_order)
    combined = combined[:limit]
    finalist_ids = [item['job']['id'] for item in combined]
    detail_conditions = (*conditions, Job.id.in_(finalist_ids))
    details = {}
    if finalist_ids:
        for name, ids in groups.items():
            result = recommend(db, ids, detail_conditions, len(finalist_ids), store,
                               analysis_cache=analysis_cache, include_body=False, candidate_facts=candidate_facts,
                               include_mismatches=True)
            details[name] = {item['job']['id']: item for item in result['items']}
    verified = []
    for item in combined:
        item.pop('_order')
        job_id = item['job']['id']
        source_hash = item['analysis']['provenance']['content_hash']
        finalists = [details[variant['variant']].get(job_id) for variant in item['variants']]
        if any(not finalist or finalist['analysis']['provenance']['content_hash'] != source_hash
               for finalist in finalists):
            continue
        for variant, finalist in zip(item['variants'], finalists):
            variant['evidence_pairs'] = finalist['evidence_pairs']
            variant['assessment']['guidance'] = finalist['guidance']
        item['job'] = finalists[0]['job']
        if job := db.get(Job, job_id):
            add_technology_evidence(job, item['analysis'])
        verified.append(item)
    return {'status': 'ready', 'items': verified, 'sort': sort, 'eligible': eligible, 'compared': len(common),
            'unindexed': eligible-len(common), 'variants': summaries,
            'documents': [d for r in results.values() for d in r['documents']],
            'candidate_facts': candidate_facts,
            'note': '모든 문서 유형을 같은 후보 공고로 비교했습니다. 버전별 경험을 합치지 않았습니다. 지원 우선순위는 문서 근거에 따른 점검 순서이며 합격 확률이 아닙니다.'}
