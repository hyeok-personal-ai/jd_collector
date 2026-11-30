import csv
import io
from datetime import datetime, time, timedelta, timezone

from test_skill_matching import client


def test_tracker_retains_submission_version_and_distinguishes_outcomes(client, tmp_path, monkeypatch):
    from app import api, experience
    from app.database import Job, get_session
    from app.deadline_policy import today_kst

    store = experience.ExperienceStore(tmp_path / 'tracker-documents.db')
    monkeypatch.setattr(experience, 'ExperienceStore', lambda: store)
    resume = store.save('제출 당시 이름', 'resume', 'Node', 'Synthetic evidence ' * 10)
    deadline = today_kst() + timedelta(days=1)
    interview = datetime.combine(deadline - timedelta(days=1), time(18), timezone.utc)
    jobs = client.get('/api/jobs').json()['items']
    target = next(j for j in jobs if j['source_status'] == 'closed')
    open_job = next(j for j in jobs if j['source_status'] != 'closed')
    session = api.app.dependency_overrides[get_session]()
    db = next(session)
    try:
        db.get(Job, open_job['id']).deadline_on = deadline
        db.commit()
    finally:
        session.close()
    headers = {'X-Radar-Request': '1'}
    url = f"/api/jobs/{target['id']}/application"
    body = {'status': 'interview', 'applied_on': today_kst().isoformat(), 'interview_at': interview.isoformat(),
            'screening_result': 'passed', 'interview_result': 'pending', 'resume_id': resume['id']}
    assert client.put(url, json={**body, 'portfolio_id': resume['id']}, headers=headers).status_code == 422
    result = client.put(url, json=body, headers=headers)
    assert result.status_code == 200
    assert result.json()['tracking']['interview_at'] == deadline.isoformat() + 'T03:00:00+09:00'
    store.delete(resume['id'])
    assert client.put(url, json={'status': 'interview', 'note': 'updated'}, headers=headers).status_code == 200
    stored = client.get(url).json()['tracking']
    assert stored['resume']['title'] == '제출 당시 이름' and 'text' not in stored['resume']
    assert client.put(f"/api/jobs/{open_job['id']}/application", json={'status': 'planned'}, headers=headers).status_code == 200

    data = client.get('/api/application-tracker', params={'month': deadline.isoformat()[:7]}).json()
    assert {(event['job_id'], event['kind']) for event in data['reminders']} == {
        (target['id'], 'interview'), (open_job['id'], 'deadline')}
    assert data['totals'] == {'applied': 1, 'results': 1, 'passed': 1,
                              'screening_passed': 1, 'interview_passed': 0, 'offers': 0}
    assert data['by_version'][0]['title'] == '제출 당시 이름'
    assert any(row['job_id'] == target['id'] and row['closed'] for row in data['records'])
    assert client.get('/api/application-tracker?month=2026-24').status_code == 422


def test_records_survive_closed_posting_and_filters_match_export_and_analysis(client):
    items=client.get('/api/jobs').json()['items']
    closed=next(j for j in items if j['source_status']=='closed')
    url=f"/api/jobs/{closed['id']}/application"
    record={'status':'applied','note':'Synthetic note: awaiting a reply'}
    assert client.put(url,json=record).status_code==403
    assert client.put(url,json=record,headers={'X-Radar-Request':'1'}).status_code==200
    assert client.get(url).json()['note']==record['note']
    result=client.get('/api/jobs',params={'application_status':'applied'}).json()
    assert result['total']==1 and result['items'][0]['id']==closed['id']
    assert result['items'][0]['application']['status']=='applied'
    assert client.get('/api/jobs',params={'application_status':'none'}).json()['total']==3
    assert client.get('/api/jobs',params={'application_status':'applied','open_only':True}).json()['total']==0
    rows=list(csv.reader(io.StringIO(client.get('/api/export.csv?application_status=applied').text.lstrip('\ufeff'))))
    assert len(rows)==2 and rows[1][0]==closed['title']
    assert client.get('/api/job-analysis?application_status=applied&open_only=false').json()['total']==1
    assert client.put(url,json={'status':'invalid'},headers={'X-Radar-Request':'1'}).status_code==422
    assert client.get('/api/jobs/999999/application').status_code==404


def test_explicit_role_filters_and_unknown_employment(client):
    assert client.get('/api/jobs?role=server').json()['total']==1
    assert client.get('/api/jobs?role=backend').json()['total']==2
    assert client.get('/api/jobs?role=infra').json()['total']==0
    assert client.get('/api/jobs?employment_type=unknown').json()['total']==4
    assert client.get('/api/jobs?employment_type=full_time').json()['total']==0
    assert client.get('/api/jobs?employment_type=arbitrary').status_code==422


def test_label_revision_backfills_once_without_changing_application_identity(client):
    from sqlalchemy import select
    from sqlalchemy.orm import sessionmaker
    from app import api
    from app.database import Job,JobClassification,get_session
    from app.backfill import ensure_current_labels
    session=api.app.dependency_overrides[get_session]();db=next(session)
    try:
        job=db.scalar(select(Job).order_by(Job.id));identifier=job.id
        job.body_text='자격요건\n3년 이상의 서버 개발 경험\n우대사항\n10년 이상의 업계 경험'
        db.commit()
        client.put(f'/api/jobs/{identifier}/application',json={'status':'applied','note':'Synthetic retained note'},headers={'X-Radar-Request':'1'})
        factory=sessionmaker(db.get_bind())
        assert ensure_current_labels(factory)==4
        assert ensure_current_labels(factory)==0
        db.expire_all()
        label=db.scalar(select(JobClassification).where(JobClassification.external_id==job.external_id))
        assert label.career=='early' and label.min_years==3
        assert client.get(f'/api/jobs/{identifier}/application').json()['note']=='Synthetic retained note'
        assert client.get('/api/jobs').json()['total']==4
    finally:session.close()


def test_backend_filter_excludes_explicit_other_roles_but_keeps_combined_roles(client):
    from app import api
    from app.database import get_session
    from app.repository import upsert_job
    from app.schema import JobDraft
    session=api.app.dependency_overrides[get_session]();db=next(session)
    titles=['Software Engineer, Frontend','AI 플랫폼 프론트엔드 엔지니어',
            'Software Test Engineer (SQA)','Full Stack (Frontend/Backend)',
            'Backend Developer and Data Engineer','[Example Cloud] Data Engineer Junior']
    try:
        for i,title in enumerate(titles):
            upsert_job(db,JobDraft(source_id='demo',external_id=f'roles-{i}',title=title,original_url=f'https://example.org/roles/{i}'))
        db.commit()
        result=client.get('/api/jobs?role=backend_infra').json()
        found={j['title'] for j in result['items']}
        assert set(titles[3:5])<=found
        assert not set(titles[:3]+titles[5:])&found
        assert client.get('/api/jobs').json()['total']==10
        infra=client.get('/api/jobs?role=infra').json()['items']
        assert not any(j['title'] in (titles[1],titles[5]) for j in infra)
    finally:session.close()
