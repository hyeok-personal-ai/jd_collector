"""Provisional ranking from posting requirements and demonstrated experience."""
import re

from .qualification import ACTION


WEIGHTS = {'duties': 35, 'required': 40, 'preferred': 10}
DECISION = re.compile(r'(?:선택|판단|비교|결정)\s*(?:했|하였|하고|하여)|because|chose|decided', re.I)
VERIFICATION = re.compile(
    r'(?:테스트|검증|측정|재현|벤치마크)(?:[을를]?\s*)?(?:했|하였|하고|하여|완료)'
    r'|테스트[^.\n]{0,35}(?:작성|실행)(?:했|하였|하고|하여)|verified|tested|measured|benchmarked', re.I,
)


def evidence_strength(row):
    best = None
    strongest = 0
    for evidence in row['evidence']:
        text = evidence['text']
        if not ACTION.search(text):
            continue
        signals = ['실행 경험']
        if DECISION.search(text):
            signals.append('설계 판단')
        if VERIFICATION.search(text):
            signals.append('검증 근거')
        if len(signals) > strongest:
            best = {'document_title': evidence['document_title'], 'page': evidence['page'],
                    'text': text, 'signals': signals}
            strongest = len(signals)
    if row['state'] == 'supported':
        score = 0.7 + 0.1 * strongest
    elif best:
        score = (0.25 if row['category'] == 'duties' else 0.15) + 0.12 * strongest
    else:
        score = 0
    return min(1, score), best


def composite_fit(assessment, similarity):
    hard = [row for row in assessment['requirements']
            if row['category'] == 'required' and row['hard_condition'] and row['state'] != 'optional']
    eligibility = 'not_stated'
    if any(row['state'] == 'mismatch' for row in hard):
        eligibility = 'mismatch'
    elif any(row['state'] == 'unknown' for row in hard):
        eligibility = 'unknown'
    elif hard:
        eligibility = 'supported'

    grouped = {key: [] for key in WEIGHTS}
    highlights = []
    seen = set()
    for row in assessment['requirements']:
        if row['hard_condition'] or row['state'] in ('optional', 'mismatch'):
            continue
        identity = re.sub(r'[\W_]+', '', row['requirement']).casefold()
        if not identity or identity in seen:
            continue
        seen.add(identity)
        strength, evidence = evidence_strength(row)
        grouped[row['category']].append(strength)
        if evidence:
            highlights.append({'category': row['category'], 'requirement': row['requirement'],
                               'strength': round(strength, 2), **evidence})
    components = {key: round(sum(values) / len(values), 3)
                  for key, values in grouped.items() if values}
    weight = sum(WEIGHTS[key] for key in components)
    proof = sum(value * WEIGHTS[key] for key, value in components.items()) / weight if weight else 0
    if not grouped['required'] and not grouped['duties']:
        proof = min(proof, 0.35)
    score = 85 * proof + 15 * min(1, max(0, similarity))
    highlights.sort(key=lambda row: (-row['strength'], -WEIGHTS[row['category']]))
    return {'score': round(score, 1), 'eligibility': eligibility, 'components': components,
            'evidence': highlights[:3], 'version': 'document-evidence-v1'}
