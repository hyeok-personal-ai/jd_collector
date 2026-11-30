"""Application history and reminders derived from the owner's local records."""
from collections import defaultdict
from datetime import timedelta
import re

from sqlalchemy import select

from .database import Job
from .skill_matching import BACKEND_TITLE, INFRA_TITLE


def posting_fields(job):
    roles = [name for name, pattern in [('백엔드', BACKEND_TITLE), ('인프라', INFRA_TITLE)]
             if re.search(pattern, job.title or '')]
    return {
        'title': job.title,
        'organization': job.organization,
        'role': '·'.join(roles) or '기타 직무',
        'deadline_on': job.deadline_on.isoformat() if job.deadline_on else None,
    }


def totals(rows):
    return {name: sum(row[name] for row in rows) for name in
            ('applied', 'results', 'passed', 'screening_passed', 'interview_passed', 'offers')}


def dashboard(db, store, month, today):
    records = {r['job_id']: r for r in store.tracked_applications()}
    saved = set(store.bookmarks())
    ids = sorted(records.keys() | saved)
    jobs = {}
    for offset in range(0, len(ids), 400):
        rows = db.execute(select(Job.id, Job.title, Job.organization, Job.deadline_on,
                                 Job.source_status).where(Job.id.in_(ids[offset:offset + 400])))
        jobs.update({row.id: row for row in rows})
    upcoming_until = (today + timedelta(days=7)).isoformat()
    today_key, month_key = today.isoformat(), month.isoformat()[:7]
    events, reminders, history, entries = [], [], [], []
    by_role, by_version = defaultdict(list), defaultdict(list)
    for job_id in ids:
        record = records.get(job_id, {})
        tracking = record.get('tracking', {})
        status = record.get('status', 'none')
        job = jobs.get(job_id)
        posting = posting_fields(job) if job else tracking.get('posting', {})
        title = posting.get('title') or '공고 #' + str(job_id)
        applied_on, interview_at = tracking.get('applied_on'), tracking.get('interview_at')
        applied = bool(applied_on or status in {'applied', 'interview', 'offer', 'rejected'})
        screening, interview = tracking.get('screening_result'), tracking.get('interview_result')
        if applied:
            outcomes = (screening, interview)
            metrics = {
                'applied': True,
                'results': any(result in {'passed', 'rejected'} for result in outcomes) or status in {'offer', 'rejected'},
                'passed': 'passed' in outcomes or status == 'offer',
                'screening_passed': screening == 'passed',
                'interview_passed': interview == 'passed',
                'offers': status == 'offer',
            }
            by_role[posting.get('role', '기타 직무')].append(metrics)
            history.append(metrics)
            for kind in ('resume', 'portfolio'):
                document = tracking.get(kind)
                if document:
                    key = (kind, document['title'], document['variant'], document['content_hash'])
                    by_version[key].append(metrics)

        base = {'job_id': job_id, 'title': title, 'organization': posting.get('organization'),
                'status': status, 'available': job is not None}
        if record:
            entries.append(dict(base, applied_on=applied_on, screening_result=screening,
                                interview_result=interview, closed=not job or job.source_status == 'closed',
                                updated_at=record['updated_at']))
        pending = status not in {'offer', 'rejected', 'withdrawn'}
        open_deadline = job is not None and job.source_status != 'closed'
        deadline = posting.get('deadline_on') if applied or status == 'planned' or job_id in saved else None
        dates = [
            ('deadline', deadline, None, pending and not applied and open_deadline),
            ('submitted', applied_on, None, False),
            ('interview', interview_at[:10] if interview_at else None,
             interview_at[11:16] if interview_at else None, pending and interview not in {'passed', 'rejected'}),
        ]
        for kind, day, time, alert in dates:
            if not day:
                continue
            event = dict(base, kind=kind, day=day, time=time)
            if day.startswith(month_key + '-'):
                events.append(event)
            if alert and today_key <= day <= upcoming_until:
                reminders.append(event)

    def event_order(event):
        return event['day'], event['time'] or '', event['kind'], event['job_id']

    return {
        'month': month_key, 'today': today_key,
        'events': sorted(events, key=event_order), 'reminders': sorted(reminders, key=event_order),
        'records': sorted(entries, key=lambda entry: (-entry['updated_at'], entry['job_id'])),
        'totals': totals(history),
        'by_role': [dict(totals(rows), role=role) for role, rows in sorted(by_role.items())],
        'by_version': [dict(totals(rows), kind=kind, title=title, variant=variant, fingerprint=fingerprint[:12])
                       for (kind, title, variant, fingerprint), rows in sorted(by_version.items())],
    }
