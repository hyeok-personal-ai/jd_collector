"""Portable reports from the same evidence returned by the application API."""
from datetime import datetime
from html import escape
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo
import os


def posting_report(analyses):
    blocks = [('title', '공고 분석 리포트'), ('p', '분석 시각: ' + datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds')),
              ('p', '수집한 원문에서 추출한 분석입니다. 미기재는 조건 없음이 아니며 지원 자격·합격 가능성을 보장하지 않습니다.')]
    for item in analyses:
        blocks += [('h2', item['title']), ('p', item['organization'] or '회사 미확인'), ('link', item['source_url'])]
        c = item['conditions']
        blocks += [('p', '근무지: ' + (c['region'] or '미확인') + ' / 마감: ' + (c['deadline_on'] or c['deadline_text'] or '미확인'))]
        for warning in item.get('quality_warnings', []):
            blocks += [('h3','원문 확인 필요'), ('p',warning['message']), ('quote',warning['evidence'])]
        for label, key in [('담당 업무', 'duties'), ('필수·자격요건', 'required'), ('우대사항', 'preferred'), ('근무 조건·혜택', 'conditions')]:
            blocks.append(('h3', label))
            blocks += [('quote', row['text']) for row in item['sections'][key]] or [('p', '원문에서 구역을 확인하지 못했습니다.')]
        blocks.append(('h3', '기술 구분'))
        for key, label in [('required', '필수·자격요건'), ('preferred', '우대'), ('mentioned', '일반 언급')]:
            blocks.append(('p', label + ': ' + (' · '.join(item['technologies'][key]) or '미확인')))
        blocks += [('h3', '경력 근거'), *[('quote', x) for x in item['career']['evidence']]]
    return blocks


def position_report(data):
    blocks = [('title', '회사·포지션 지원 리포트'), ('p', data['scope']),
              ('p', '분석 시각 ' + datetime.fromisoformat(data['generated_at']).astimezone(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds'))]
    for item in data['items']:
        company, position = item['company'], item['position']
        blocks += [('h2', item['title']), ('p', company['name'] or '회사 미확인'),
                   ('p', '수집 확인 ' + (position['provenance'].get('last_seen_at') or '미확인')),
                   ('link', position['source_url'])]
        if item['apply_url']:
            blocks += [('p', '지원 페이지'), ('link', item['apply_url'])]
        blocks += [('h3', '회사 채용 맥락'), ('p', company['sample_scope']),
                   ('p', f"비교에 사용한 회사 공고 {company['sample_size']}건")]
        if company['official_careers']:
            blocks += [('p', '공식 채용 페이지'), *[('link', url) for url in company['official_careers']]]
        else:
            blocks.append(('p', '등록된 공식 채용 링크를 확인하지 못했습니다.'))
        for key, label in [('required', '다른 공고의 필수 기술'), ('preferred', '다른 공고의 우대 기술')]:
            counts = company['technology_mentions'][key]
            if counts:
                blocks.append(('p', label + ' · ' + ' / '.join(f"{row['skill']} {row['postings']}건" for row in counts)))
        for peer in company['related_postings']:
            if peer['source']:
                blocks += [('p', peer['title']), ('link', peer['source'])]
        conditions = position['conditions']
        blocks += [('h3', '근무·접수 조건'),
                   ('p', ' · '.join(str(conditions.get(key) or '미확인') for key in ('region', 'employment_type'))),
                   ('p', '마감 ' + (conditions.get('deadline_on') or conditions.get('deadline_text') or '미확인'))]
        for key, label in [('duties', '맡게 될 업무'), ('required', '지원 자격'), ('preferred', '우대 경험'), ('conditions', '근무 조건·혜택')]:
            blocks.append(('h3', label))
            blocks += [('quote', row['text']) for row in position['sections'][key]] or [('p', '수집한 본문에서 확인하지 못했습니다.')]
        blocks += [('h3', '이런 경험을 보여줄 수 있는 지원자에게 적합'),
                   *([('quote', text) for text in item['suitable_for']] or [('p', '자격요건을 원문에서 먼저 확인하세요.')])]
        blocks += [('h3', '지원 전 확인'), *[('p', check) for check in item['decision_checks']]]
        if not item['decision_checks']:
            blocks.append(('p', '접수 시각과 제출 서류를 지원 페이지에서 확인하세요.'))
        for assessment in item['personal_assessments']:
            blocks += [('h3', assessment['variant'] + ' · ' + assessment['priority']),
                       ('p', assessment['priority_reason'])]
            if fit := assessment.get('fit'):
                blocks += [('p', f"복합 적합도 {fit['score']:.1f}점"), *fit_evidence_blocks(fit)]
            else:
                blocks.append(('p', '복합 적합도는 공고와 선택 문서의 분석 색인이 준비되면 표시됩니다.'))
            for row in assessment['requirements']:
                if row['category'] == 'required' and row['state'] != 'optional':
                    blocks += [('quote', row['requirement']), ('p', row['label'] + ' · ' + row['reason'])]
                    for evidence in row['evidence'][:1]:
                        page = f" {evidence['page']}쪽" if evidence['page'] else ''
                        blocks += [('p', evidence['document_title'] + page), ('quote', evidence['text'])]
            for guide in [g for g in assessment['guidance'] if g['category'] in ('required', 'duties')
                          and g['state'] not in ('supported', 'optional')][:4]:
                blocks += guidance_blocks(guide)
    if data.get('writing_guides'):
        blocks.append(('h2', '문서 수정의 참고 기준'))
        for guide in data['writing_guides']:
            pages = ', '.join(str(p) for p in guide['pages'])
            blocks += [('p', guide['principle']),
                       ('p', guide['source'] + ' · PDF ' + pages + '쪽')]
    return blocks


def guidance_blocks(guide):
    blocks = [('quote', guide['requirement']), ('p', '이력서 · ' + guide['resume_action']),
              ('p', '포트폴리오 · ' + guide['portfolio_action'])]
    for evidence in guide.get('evidence', [])[:1]:
        location = evidence['document_title']
        if evidence.get('page'):
            location += f" {evidence['page']}쪽"
        blocks += [('p', '연결할 실제 경험 · ' + location), ('quote', evidence['text'])]
    if template := guide.get('resume_template'):
        blocks.append(('p', '문장 틀 · ' + template))
    for reference in guide.get('writing_guide_refs', []):
        pages = ', '.join(str(p) for p in reference['pages'])
        blocks.append(('p', f"보완 기준 출처 · {reference['source']} · PDF {pages}쪽"))
    return blocks


def market_report(data, filters):
    blocks = [('title', '채용 공고 기술 요구 리포트'), ('p', '분석 시각: ' + datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds')),
              ('p', '검색 조건: ' + filters), ('p', f"검색 {data['total']}건 / 분석 {data['analyzed']}건"), ('p', data['scope'])]
    for row in data['technologies']:
        blocks += [('h2', row['skill']), ('p', f"필수 {row['required']} · 우대 {row['preferred']} · 일반 언급 {row['mentioned']} · 공고 수 {row['posting_count']}")]
        for example in row['examples']:
            blocks += [('quote', example['text']), ('p', example['title']), ('link', example['url'])]
    for guide in data['guidance']:
        blocks += [('h2', guide['title']), ('p', guide['body'])]
    return blocks


def experience_report(data):
    blocks = [('title', '내 경험과 공고 연결 리포트'), ('p', data['note']),
              ('p', '분석 시각: ' + datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds')),
              ('p', '선택 문서: ' + ' · '.join(d['title'] for d in data.get('documents', []))),
              ('p', f"조건에 맞는 {data.get('eligible',0)}건 / 의미 비교 {data.get('compared',0)}건 중 상위 {len(data['items'])}건. 색인 대기 {data.get('unindexed',0)}건.")]
    for item in data['items']:
        blocks += [('h2', item['job']['title']), ('link', item['job']['original_url']), ('p', f"의미 유사도: {item['similarity']:.4f}")]
        if fit := item.get('fit'):
            blocks += [('p', f"복합 적합도 {fit['score']:.1f}점"), *fit_evidence_blocks(fit)]
        for pair in item['evidence_pairs']:
            blocks += [('h3', '공고 요구와 내 경험'), ('quote', pair['posting_text']),
                       ('p', pair['document_title']), ('quote', pair['text']), ('p', f"문장 유사도: {pair['similarity']:.4f}")]
        for guide in item['guidance']:
            blocks += [('h3', '지원 문서 보완 확인'), ('quote', guide['requirement']), ('p', guide['action'])]
    return blocks


def fit_evidence_blocks(fit):
    categories = {'duties': '담당 업무', 'required': '필수 조건', 'preferred': '우대 조건'}
    blocks = []
    for evidence in fit['evidence']:
        page = f" {evidence['page']}쪽" if evidence['page'] else ''
        blocks += [('h3', categories[evidence['category']] + '과 경험 근거'),
                   ('quote', evidence['requirement']),
                   ('p', evidence['document_title'] + page + ' · ' + ', '.join(evidence['signals'])),
                   ('quote', evidence['text'])]
    return blocks


def variants_report(data):
    blocks = [('title', '문서 유형별 지원 우선순위 비교'), ('p', data['note']),
              ('p', '분석 시각: ' + datetime.now(ZoneInfo('Asia/Seoul')).isoformat(timespec='seconds')),
              ('p', f"동일 후보 {data['eligible']}건 / 비교 {data['compared']}건 / 미색인 또는 변경 중 {data['unindexed']}건")]
    facts = data.get('candidate_facts', {})
    if data.get('sort') == 'deadline':
        blocks.append(('p', '표시 순서 · 마감일 빠른순. 문서 유형별 순위는 복합 적합도 기준입니다.'))
    blocks.append(('p', '사용자 확인 백엔드 실무 경력: ' + (f"{facts['professional_months']}개월" if facts.get('professional_months') is not None else '미확인') + ' (교육·사이드 프로젝트 제외)'))
    for variant in data['variants']:
        blocks.append(('p', variant['variant'] + ': ' + ' · '.join(f'{k} {v}건' for k, v in variant['counts'].items())))
    for doc in data['documents']:
        blocks.append(('p', f"입력 문서: {doc['variant']} / {doc['title']} / SHA-256 {doc.get('content_hash', '미확인')}"))
    for item in data['items']:
        job = item['job']
        blocks += [('h2', job['title']), ('p', job.get('organization') or '회사 미확인'),
                   ('link', job['original_url']),
                   ('p', f"{item['priority']} · {item.get('selection_label', item['best_variant'])}"),
                   ('p', item['best_variant_reason']),
                   ('p', '마감: ' + str(job.get('deadline_on') or job.get('deadline_text') or '미확인')),
                   ('p', '마지막 수집: ' + str(job.get('last_seen_at') or '미확인') + ' / 현재 모집 여부는 원문 확인 필요')]
        blocks.append(('p', '공고 SHA-256: ' + str(item['analysis']['provenance']['content_hash'])))
        for warning in item['analysis'].get('quality_warnings', []):
            blocks += [('h3','원문 확인 필요'), ('p',warning['message']), ('quote',warning['evidence'])]
        for variant in item['variants']:
            a = variant['assessment']
            counts = a['required_counts']
            blocks += [('h3', variant['variant']), ('p', f"{a['priority']} · 유형 내 {variant['rank']}위 · 유사도 {variant['similarity']:.4f}"),
                       ('p', f"필수 근거 {counts['supported']} · 불일치 {counts['mismatch']} · 미확인 {counts['unknown']} · 이력서 근거 {a['resume_supported']}"),
                       ('p', a['priority_reason'])]
            if fit := variant.get('fit'):
                blocks += [('p', f"복합 적합도 {fit['score']:.1f}점"), *fit_evidence_blocks(fit)]
            if variant.get('distinct_evidence'):
                blocks.append(('p','이 유형에서만 확인한 근거: '+' / '.join(variant['distinct_evidence'])))
            if variant.get('evidence_in_other_versions'):
                blocks.append(('p','다른 유형에는 근거가 있는 조건: '+' / '.join(variant['evidence_in_other_versions'])+'. 실제 경험과 버전 차이를 확인하세요.'))
        best = next(v['assessment'] for v in item['variants'] if v['variant'] == item['best_variant'])
        blocks.append(('h3', '추천 문서의 필수 조건 상세'))
        for row in best['requirements']:
            if row['category'] != 'required':
                continue
            blocks += [('quote', row['requirement']), ('p', row['label'] + ': ' + row['reason'])]
            for e in row['evidence']:
                label = '판정 근거: ' if row['state'] == 'supported' else '관련 문서 (충족 판정 아님): '
                blocks += [('p', label + e['document_title'] + (f" {e['page']}쪽" if e['page'] else '')), ('quote', e['text'])]
        blocks.append(('h3','추천 문서 보완 계획 - 필수 전체와 우대 3개'))
        guides = [g for g in best['guidance'] if g['category']=='required'] + [g for g in best['guidance'] if g['category']=='preferred'][:3]
        for g in guides:
            blocks += [('h3', '문서 보완: ' + g['requirement']),
                       ('p', '이력서: ' + g['resume_action']), ('p', '포트폴리오: ' + g['portfolio_action'])]
    return blocks


def safe_url(value):
    from urllib.parse import urlsplit
    try:
        u = urlsplit(value)
        return value if u.scheme in ('https', 'http') and u.netloc and not u.username and not u.password else ''
    except ValueError:
        return ''


def markdown(blocks):
    lines = []
    for kind, value in blocks:
        # Treat source material as text, not authored HTML/Markdown instructions.
        text = escape(str(value)).replace('\\', '\\\\')
        for char in ('*', '_', '[', ']', '`', '#'):
            text = text.replace(char, '\\' + char)
        if kind == 'link':
            text = '<' + escape(safe_url(str(value))) + '>' if safe_url(str(value)) else text
        elif kind in ('title', 'h2', 'h3'):
            text = {'title': '# ', 'h2': '## ', 'h3': '### '}[kind] + text
        elif kind == 'quote':
            text = '\n'.join('> ' + line for line in text.splitlines())
        lines.append(text)
    return '\n\n'.join(lines) + '\n'


def html_report(blocks):
    parts = []
    for kind, value in blocks:
        text = escape(str(value))
        if kind == 'link' and safe_url(str(value)):
            parts.append(f'<p><a href="{escape(str(value),quote=True)}" rel="noopener noreferrer">공고 원문: {text}</a></p>')
        else:
            tag = {'title': 'h1', 'h2': 'h2', 'h3': 'h3', 'quote': 'blockquote'}.get(kind, 'p')
            parts.append(f'<{tag}>{text}</{tag}>')
    return '''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Recruit Radar 리포트</title>
<style>body{font:16px/1.8 system-ui,sans-serif;color:#243238;background:#f4f6f7;margin:0}main{max-width:840px;margin:32px auto;background:white;padding:48px;border-radius:16px}h1{font-size:30px;line-height:1.4}h2{border-top:1px solid #dbe3e7;padding-top:28px;margin-top:40px;font-size:23px}h3{font-size:18px}p,blockquote{white-space:pre-wrap;overflow-wrap:anywhere}blockquote{margin:12px 0;padding:12px 20px;border-left:3px solid #20756a;background:#f3f8f7}a{color:#176b61} @media(max-width:600px){main{padding:22px;margin:0;border-radius:0}}@media print{body{background:white}main{margin:0;padding:0}h2,h3{break-after:avoid}a{color:inherit}}</style><main>''' + '\n'.join(parts) + '</main></html>'


def pdf_report(blocks):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    font = 'RadarKorean'
    if font not in pdfmetrics.getRegisteredFontNames():
        candidates = [os.getenv('RADAR_PDF_FONT', ''), 'C:/Windows/Fonts/malgun.ttf', '/usr/share/fonts/truetype/nanum/NanumGothic.ttf']
        path = next((p for p in candidates if p and Path(p).is_file()), None)
        if path:
            pdfmetrics.registerFont(TTFont(font, path))
        else:
            font = 'HYSMyeongJo-Medium'
            pdfmetrics.registerFont(UnicodeCIDFont(font))
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, rightMargin=44, leftMargin=44, topMargin=46, bottomMargin=46, title='Recruit Radar Report')
    story = []
    for kind, value in blocks:
        size = {'title': 22, 'h2': 16, 'h3': 12}.get(kind, 10)
        style = ParagraphStyle(kind, fontName=font, fontSize=size, leading=size*1.5, wordWrap='CJK',
            textColor=HexColor('#243238'), spaceBefore=12 if kind.startswith('h') else 0,
            spaceAfter=5, keepWithNext=kind in ('title', 'h2', 'h3') or str(value).startswith('이력서: '), splitLongWords=True,
            leftIndent=12 if kind == 'quote' else 0)
        text = escape(str(value)).replace('\n', '<br/>')
        story.append(Paragraph(text, style))
    def footer(canvas, document):
        canvas.setFont(font, 8)
        canvas.drawRightString(A4[0]-44, 24, str(document.page))
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
