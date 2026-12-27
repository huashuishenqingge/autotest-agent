"""P08C-5. Translate the controlled catalog into public cards and reviewed tasks."""
import hashlib
import re

from models.adapter import strict_json
from web.explanations import case_guide
from workflow.case_catalog import EXAMPLES, PUBLISHED, ROOT, SUITES, build_catalog, read_record


CATALOG_VERSION = 'p08c5-v1'
STAGES = {'boundary': 'P06', 'null_type': 'P08C-2', 'exception_handling': 'P08C-3'}


def public_catalog(*, history):
    """Keep live submission independent of historical scores and saved workflows."""
    ids = {r['case_id']: r['task_id'] for r in read_record(PUBLISHED)['cases']} if history else {}
    return [
        dict(case_id=key, suite=suite, category=SUITES[suite][0], title=title,
             function=example.partition('(')[0], example=example, observed=wrong, expected=expected,
             guide=case_guide(key), task_id=ids.get(key))
        for suite, samples in EXAMPLES.items()
        for key, (title, example, wrong, expected) in samples.items()
    ]


def workflow_inputs():
    """Only the server can associate a visible case with its private validation."""
    inputs = {}
    for suite, (_, loader, *_) in SUITES.items():
        cases, validation, _ = loader()
        expected = set(EXAMPLES[suite])
        if (len(cases) != len(expected) or {case['id'] for case in cases} != expected
                or set(validation) != expected or expected.intersection(inputs)):
            raise ValueError('unexpected web case inventory')
        for case in cases:
            if case.get('defect_type', 'boundary') != suite:
                raise ValueError('case category mismatch')
            inputs[case['id']] = (case, validation[case['id']])
    return inputs


def _bundle(suite):
    # No path, model name or fixture comes from a browser request.
    data = (ROOT / 'evidence' / (SUITES[suite][3] + '.json')).read_bytes()
    saved = strict_json(data.decode('utf-8'))
    if (saved.get('schema') != 1 or saved.get('origin') != 'real model'
            or saved.get('suite', 'boundary') != suite):
        raise ValueError('invalid reviewed evidence bundle')
    return saved, hashlib.sha256(data).hexdigest()


def demo_example(key):
    """Use only public generated tests and the proposed patch. Never simulate scores."""
    suite = next(s for s, samples in EXAMPLES.items() if key in samples)
    saved, _ = _bundle(suite)
    row = next(r for r in saved['cases'] if r['case_id'] == key)
    symbol = EXAMPLES[suite][key][1].partition('(')[0]
    return {'status': 'verified', 'evidence': 'simulated', 'coverage': None,
            'logs': [f'模拟演示 · {key}', '已载入归档的测试和补丁示例。未调用模型或容器。'],
            'tests': '\n'.join(f['content'] for f in row['generation']['files']),
            'diagnosis': f"模拟演示 · {symbol} · {case_guide(key)['repair']}",
            'diff': row['repair']['attempts'][0]['patch_diff']}


def public_result(value):
    """Remove host directories after local logs have been collected."""
    if isinstance(value, dict):
        return {k: public_result(v) for k, v in value.items() if k != 'artifact_directory'}
    if isinstance(value, (tuple, list)):
        return [public_result(v) for v in value]
    return value


def reviewed_tasks():
    """Verify the published nine parents before importing the three frozen bundles."""
    catalog = build_catalog()
    if catalog != read_record(PUBLISHED):
        raise ValueError('published web catalog differs from reviewed inputs')
    ids = {r['case_id']: r['task_id'] for r in catalog['cases']}
    for suite, stage in STAGES.items():
        saved, digest = _bundle(suite)
        parents = {r['case_id']: r['task_id'] for r in saved['cases']}
        if len(parents) != len(saved['cases']) or parents != {k: ids[k] for k in EXAMPLES[suite]}:
            raise ValueError('reviewed evidence identity mismatch')
        child = saved.get('feedback_child')
        rows = list(saved['cases'])
        if suite == 'boundary':
            if (not child or child['case_id'] != 'age_threshold-coverage-child'
                    or child['parent_task_id'] != parents['age_threshold'] or child['task_id'] in ids.values()):
                raise ValueError('invalid feedback parent')
            rows.append(child)
        elif child is not None:
            raise ValueError('unexpected feedback child')
        for row in rows:
            if row['status'] != 'verified' or not re.fullmatch(r'[a-f0-9]{32}', row['task_id']):
                raise ValueError('invalid reviewed evidence identity')
            output = {'status': row['status'], 'evidence': 'saved-real', 'workflow': row,
                      'feedback_child': child if child and child['parent_task_id'] == row['task_id'] else None,
                      'coverage': row.get('coverage', {}), 'bundle_sha256': digest,
                      'notice': f'{stage} 历史真实运行证据，只读展示，本机未重新执行。',
                      'logs': [f'已载入 {stage} 历史真实证据。执行日志未随记录提供，可查看程序状态流转。']}
            yield row['task_id'], row['case_id'], public_result(output)
