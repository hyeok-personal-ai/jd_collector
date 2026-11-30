import asyncio
import hashlib
import json
import time
from functools import partial
from types import SimpleNamespace

import httpx
import pytest

from app import cloud
from app.aggregate_store import AggregateStore
from app.database import Base, Job
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker


@pytest.mark.parametrize('first_result', ['timeout', 'exception', 'completed'])
def test_two_sources_run_and_state_is_saved_after_each_failure(tmp_path, monkeypatch, first_result):
    engine = create_engine('sqlite:///' + str(tmp_path/'test.sqlite3'))
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    store = AggregateStore(tmp_path/'inventory.sqlite3')
    calls, published = [], []
    monkeypatch.setattr(cloud, 'require_private', lambda _: None)
    monkeypatch.setattr(cloud, 'init_db', lambda: None)
    monkeypatch.setattr(cloud, 'remote_snapshot', lambda _: ('sha', {}))
    def merge_checkpoint(_, *, restore_tracked):
        assert restore_tracked

    monkeypatch.setattr(cloud, 'merge_jobs', merge_checkpoint)
    monkeypatch.setattr(cloud, 'SessionLocal', factory)
    monkeypatch.setattr(cloud, 'AggregateStore', lambda: store)
    monkeypatch.setattr(cloud, 'export_snapshot', lambda **kw: {'jobs':[], 'statuses':kw['statuses']})
    monkeypatch.setattr(cloud, 'publish_snapshot', lambda repo, doc: published.append(doc))

    async def run(crawler, **kwargs):
        calls.append(crawler.site_id)
        if crawler.site_id == 'inthiswork':
            if first_result == 'timeout':
                await asyncio.sleep(10)
            if first_result == 'exception':
                raise RuntimeError('Synthetic source failure')
        return SimpleNamespace(status='completed', seen_count=1, created_count=1, updated_count=0)

    monkeypatch.setattr(cloud, 'run_crawler', run)
    asyncio.run(cloud.collect_cloud('owner/private', budget=2))
    assert calls == ['inthiswork', 'zighang']
    statuses = published[0]['statuses']
    assert statuses['inthiswork']['status'] == {'timeout':'limited','exception':'failed','completed':'completed'}[first_result]
    assert statuses['zighang']['status'] == 'completed'
    engine.dispose()


def test_pending_count_has_no_display_cap(tmp_path):
    from app.crawlers.zighang_recent import recent_summary
    store = AggregateStore(tmp_path/'inventory.sqlite3')
    with store.db() as db:
        db.executemany("INSERT INTO aggregate_refs(source,id,url,state) VALUES ('zighang_recent',?,'https://example.org','pending')",
                       ((str(i),) for i in range(100001)))
    assert recent_summary(store)['eligible_pending'] == 100001


def test_inthiswork_resumes_after_saved_cooldown_and_syncs_to_pc(tmp_path, monkeypatch):
    from app import fetcher, rate_limit
    from app.runner import run_crawler
    from test_v24_aggregators import post

    now = time.time()
    monkeypatch.setattr(rate_limit, 'time', SimpleNamespace(time=lambda: now))
    monkeypatch.setenv('RADAR_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(cloud, 'require_private', lambda _: None)
    monkeypatch.setattr(cloud, 'init_db', lambda: None)
    real_merge, real_export = cloud.merge_jobs, cloud.export_snapshot
    saved = cloud.encode_snapshot({'version': 1, 'generated_at': cloud.utcnow().isoformat(),
                                   'jobs': [], 'inventory': {}})

    def restore(_, previous=None):
        digest = hashlib.sha256(saved).hexdigest()
        return digest, None if previous == digest else cloud.decode_snapshot(saved)

    def publish(_, checkpoint):
        nonlocal saved
        saved = cloud.encode_snapshot(checkpoint)

    monkeypatch.setattr(cloud, 'remote_snapshot', restore)
    monkeypatch.setattr(cloud, 'publish_snapshot', publish)
    requests = []
    rate_limited = True

    def respond(request):
        requests.append(request.url.path)
        assert request.url.host == 'inthiswork.com'
        if request.url.path == '/robots.txt':
            if rate_limited:
                return httpx.Response(429, headers={'Retry-After': '7200'})
            return httpx.Response(200, text='User-agent: *\nDisallow:')
        assert request.url.path == '/wp-json/wp/v2/posts'
        return httpx.Response(200, json=[post(99)], headers={'X-WP-Total': '1', 'X-WP-TotalPages': '1'})

    real_fetcher = fetcher.PoliteFetcher
    monkeypatch.setattr(fetcher, 'PoliteFetcher',
                        partial(real_fetcher, delay=0, transport=httpx.MockTransport(respond)))

    def runtime(name):
        engine = create_engine('sqlite:///' + str(tmp_path / f'{name}.db'))
        Base.metadata.create_all(engine)
        factory = sessionmaker(engine)
        monkeypatch.setattr(cloud, 'SessionLocal', factory)
        monkeypatch.setattr(cloud, 'merge_jobs', partial(real_merge, factory=factory))
        monkeypatch.setattr(cloud, 'export_snapshot', partial(real_export, factory=factory))
        return engine, factory

    def collect(name):
        engine, factory = runtime(name)
        store = AggregateStore(tmp_path / f'{name}-inventory.sqlite')
        monkeypatch.setattr(cloud, 'AggregateStore', lambda: store)

        async def run(crawler, **kwargs):
            if crawler.site_id == 'zighang':
                return SimpleNamespace(status='completed', seen_count=0, created_count=0, updated_count=0)
            return await run_crawler(crawler, session_factory=factory, init_database=False, **kwargs)

        monkeypatch.setattr(cloud, 'run_crawler', run)
        try:
            asyncio.run(cloud.collect_cloud('owner/private', budget=4))
        finally:
            engine.dispose()
        return cloud.decode_snapshot(saved), store

    limited, store = collect('limited')
    assert limited['source_status']['inthiswork']['status'] == 'cooldown'
    assert requests == ['/robots.txt']
    retry_at = store.meta('inthiswork', rate_limit.KEY)['until']
    now = retry_at - 1
    waiting, _ = collect('waiting')
    assert waiting['source_status']['inthiswork']['status'] == 'cooldown'
    assert requests == ['/robots.txt']

    now = retry_at + 1
    rate_limited = False
    resumed, store = collect('resumed')
    assert requests == ['/robots.txt', '/robots.txt', '/wp-json/wp/v2/posts']
    assert resumed['source_status']['inthiswork']['status'] == 'completed'
    assert resumed['source_status']['inthiswork']['created'] == 1
    assert store.meta('inthiswork', rate_limit.KEY) == {'until': 0, 'strikes': 0}
    assert resumed['jobs'][0]['job']['external_id'] == '99'

    (tmp_path / 'cloud-config.json').write_text(json.dumps({'enabled': True, 'repository': 'owner/private'}))
    engine, factory = runtime('pc')
    try:
        imported = asyncio.run(cloud.sync_once())
        assert imported['status'] == 'synced' and imported['counts']['created'] == 1
        assert imported['source_status']['inthiswork']['status'] == 'completed'
        assert asyncio.run(cloud.sync_once())['status'] == 'current'
        with factory() as session:
            assert session.scalars(select(Job.external_id)).all() == ['99']
    finally:
        engine.dispose()
