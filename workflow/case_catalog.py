"""Read-only index of the nine controlled cases. No model or Docker calls."""
import argparse
import ast
import hashlib
import json
import re

from agents.repairer import context_digest
from models.adapter import strict_json
from repair.fixtures import PROJECT_ROOT as ROOT, load_cases
from workflow.orchestrator import _complete_generation, load_exception_cases, load_null_type_cases


PUBLISHED = ROOT / 'evidence/p08c4-case-catalog.json'
REPLAY_CHECKS = {'cleanup', 'stage_results_and_snapshots', 'same_sources', 'same_tests', 'failure_reproduced'}
# Suite label, loader, visible/private file stem, final historical run, replay receipt.
SUITES = {
    'boundary': ('边界条件', load_cases, 'p05-boundary', 'p06-real-workflow', 'p08c1-replay'),
    'null_type': ('空值与类型', load_null_type_cases, 'p08c2-null-type', 'p08c2-null-type', 'p08c2-verification'),
    'exception_handling': ('异常处理', load_exception_cases, 'p08c3-exception', 'p08c3-exception', 'p08c3-verification'),
}
PILOTS = {'pilot_null_type': 'p08c2_string_subclass.py', 'pilot_exception': 'p08c3_parse_count.py'}

# Human explanations only. Counts, requirements, file identities and task IDs come from the records.
EXAMPLES = {
    'boundary': {
        'age_threshold': ('成年年龄判断', 'is_adult(18)', '返回 False', '返回 True，18 岁已达到门槛'),
        'take_first': ('列表取前 N 项', 'take_first([1, 2, 3], 2)', '只返回 [1]', '返回 [1, 2]，原列表不变'),
        'sum_inclusive': ('整数区间求和', 'sum_inclusive(3)', '得到 3，漏掉上限', '得到 6，计算 1 + 2 + 3'),
    },
    'null_type': {
        'pilot_null_type': ('空文本归一化', 'normalize_optional_text(None)', '返回文字 "None"', '返回空字符串 ""'),
        'null_preserve_falsy': ('保留合法零值', 'choose_limit(0, 50)', '将 0 替换为 50', '保留 0，只有 None 才使用默认值'),
        'null_strict_count': ('严格整数检查', 'require_count(True)', '返回 True', '抛出 TypeError，布尔值不能当作内置整数'),
    },
    'exception_handling': {
        'pilot_exception': ('解析失败时的默认值', 'parse_count("bad", 7)', '固定返回 0', '按调用方的要求返回 7'),
        'exception_propagate': ('传播无关异常', 'read_setting(fetch, 7)，fetch 抛出 ValueError',
                                '吞掉错误并返回 7', '原样传出该 ValueError，只有 KeyError 及其子类才触发默认值'),
        'exception_translate': ('转换异常并保留原因', 'parse_record_id("bad")',
                                '直接抛出 ValueError', '抛出 InvalidRecordId，原始 ValueError 保存在 __cause__ 中'),
    },
}


def read_record(path):
    return strict_json(path.read_text(encoding='utf-8'))


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _index(items, key, expected, label):
    rows = {item[key]: item for item in items}
    require(len(rows) == len(items) == 3 and set(rows) == set(expected), f'{label} 案例缺失、重复或归类错误')
    return rows


def _identifier(value):
    require(isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', value), '模型或提示版本格式错误')
    return value


def _verify_stages(suite, case, private, row, replay):
    """Rebuild all nine approved input snapshots from files, without executing them."""
    key = case['id']
    generation, repair = row['generation'], row['repair']
    require(row['status'] == repair['status'] == 'verified' and not row.get('parent_task_id')
            and len(repair['attempts']) == 1, f'{key} 需要最终通过的单次修复父任务')
    attempt, event = repair['attempts'][0], row['events'][-1]
    proposal = attempt['proposal']
    require(isinstance(row['task_id'], str) and re.fullmatch('[0-9a-f]{32}', row['task_id'])
            and key == row['case_id'] == repair['project_id']
            and row['task_id'] == repair['task_id'] == generation['task_id'] == proposal['task_id'] == event['task_id']
            and generation['base_revision'] == repair['base_revision'] == proposal['base_revision']
            and attempt['input_digest'] == repair['reproduction']['run']['snapshot_digest']
            and attempt['based_on_run_id'] == proposal['based_on_run_id'] == repair['reproduction']['run']['run_id'],
            f'{key} 任务或失败证据关联错误')

    src, old = case['sources'], case['original_tests']
    prefix = 'analysis-sha256:' if suite == 'boundary' else 'workflow-sha256:'
    require(repair['base_revision'] == prefix + row['baseline']['run']['snapshot_digest']
            and generation.get('rationale') and _complete_generation(row)
            and not generation['failure'] and not proposal['failure'], f'{key} 原始版本或提案不完整')
    generated = {f['path']: f['content'] for f in generation['files']}
    visible = {**old, **generated}
    hidden = private['holdout_tests']
    approved = {**visible, **hidden}
    require(len(approved) == len(old) + len(generation['files']) + len(hidden) and generated and hidden,
            f'{key} 测试文件缺失或重名')
    fixed = dict(repair['final_sources'])
    patch = {f['path']: f['content'] for f in proposal['files']}
    original_hashes = {p: hashlib.sha256(text.encode()).hexdigest() for p, text in src.items()}
    require(len(patch) == len(proposal['files']) == len(repair['final_sources']) == len(attempt['source_hashes'])
            and original_hashes == dict(attempt['source_hashes'])
            and original_hashes == {f['path']: f['expected_sha256'] for f in proposal['files']}
            and set(patch) == set(src) == set(fixed) and patch == fixed and fixed != src,
            f'{key} 最终源码与模型补丁不符')
    hashes = {p: hashlib.sha256(text.encode()).hexdigest() for p, text in fixed.items()}
    binding = row.get('verified_source_binding') or event['source_binding']
    require(binding['visible'] == binding['independent'] == hashes, f'{key} 保留验证源码不一致')

    stages = {
        'baseline': (row['baseline'], src, old),
        'reference': (row['reference'], private['reference_sources'], visible),
        'generated_only': (row['generated_only'], src, generated),
        'full_before': (row['full_before'], src, visible),
        'repair_baseline': (repair['baseline'], src, old),
        'initial_failure': (repair['initial_failure'], src, visible),
        'reproduction': (repair['reproduction'], src, visible),
        'visible': (attempt['visible_run'], fixed, visible),
        'independent': (repair['independent_validation'], fixed, approved),
    }
    results = {}
    for label, (stage, sources, tests) in stages.items():
        run = stage['run']
        passed, failed = run['passed'], run['failed']
        negative = label in ('generated_only', 'full_before', 'initial_failure', 'reproduction')
        outcome = (failed > 0 and run['exit_code'] == 1 and (run['failure'] or {}).get('kind') == 'test_assertion'
                   if negative else passed > 0 and failed == run['exit_code'] == 0 and not run['failure'])
        require(stage['cleanup_ok'] and outcome and not run['errors'] and not run['skipped']
                and run['snapshot_digest'] == context_digest(sources.items(), tests.items()),
                f'{key} 的 {label} 执行结果或输入快照不一致')
        results[label] = [passed, failed]
    independent = repair['independent_validation']['run']
    require(event['phase'] == 'verified'
            and all(event['independent_run'].get(k) == v for k, v in independent.items() if k != 'artifacts')
            and replay['matched'] is True and replay['status'] == 'verified'
            and set(replay['checks']) == REPLAY_CHECKS and all(v is True for v in replay['checks'].values())
            and replay['independent_snapshot'] == independent['snapshot_digest'] and replay['passed_failed'] == results,
            f'{key} 离线重放与真实记录不一致')
    original = results['baseline'][0]
    added = sum(results['generated_only'])
    before, failed = results['full_before']
    final = results['independent'][0]
    require(results['full_before'] == results['initial_failure'] == results['reproduction']
            and results['baseline'] == results['repair_baseline'] and failed == results['generated_only'][1]
            and original + added == before + failed == results['reference'][0] == results['visible'][0] < final,
            f'{key} 测试计数不一致')
    return dict(original=original, generated=added, holdout=final-original-added,
                failed_before=failed, visible=original+added, final=final)


def _suite_rows(suite):
    label, loader, stem, run_name, check_name = SUITES[suite]
    examples = EXAMPLES[suite]
    cases, validation, manifest = loader()
    inputs = _index(cases, 'id', examples, label)
    live_path, check_path = f'evidence/{run_name}.json', f'evidence/{check_name}.json'
    live, receipt = read_record(ROOT / live_path), read_record(ROOT / check_path)
    require(live['origin'] == 'real model' and live['fixture_manifest'] == manifest
            and set(validation) == set(inputs), f'{label} 输入或评估清单不一致')
    rows = _index(live['cases'], 'case_id', examples, live_path)
    if suite == 'boundary':
        image = live['measurement_image_id']
        # C1 also replayed two pre-extension pilots. Neither belongs to this suite.
        checks = [r for r in receipt['cases'] if r['history'] == run_name]
        require(all(r['type'] == suite and r['image_id'] == image for r in checks), '边界重放来源错误')
    else:
        image, checks = live['image_id'], receipt['replay']
        require(live['suite'] == suite and receipt['live_evidence'] == live_path
                and receipt['image_id'] == image and receipt['fixture_manifest'] == manifest,
                f'{label} 重放清单不一致')
    require(isinstance(image, str) and re.fullmatch('sha256:[0-9a-f]{64}', image), '镜像编号格式错误')
    replays = _index(checks, 'case_id', examples, check_path)
    for key, (title, example, wrong, expected) in examples.items():
        case, row, replay = inputs[key], rows[key], replays[key]
        require(case.get('defect_type', 'boundary') == suite, f'{key} 分类不一致')
        if suite != 'boundary':
            require(replay['original_task_id'] == row['task_id'], f'{key} 重放任务编号不一致')
        counts = _verify_stages(suite, case, validation[key], row, replay)
        function = example.partition('(')[0]
        tree = ast.parse(case['sources']['app.py'])
        require(any(isinstance(n, ast.FunctionDef) and n.name == function for n in tree.body)
                and any(function in req for req in case['requirements']), f'{key} 函数与需求不一致')
        fixture = 'p08a-controlled' if key in PILOTS else stem
        private = 'p05-holdout' if suite == 'boundary' else fixture
        sources = {'fixture': f'fixtures/{fixture}.json', 'validation': f'validation/{private}.json',
                   'evidence': live_path, 'verification': check_path}
        if key in PILOTS:
            sources['supplement'] = 'validation/' + PILOTS[key]
        repair = row['repair']
        attempt = repair['attempts'][0]
        yield dict(case_id=key, suite=suite, category=label, title=title, function=function,
                   example=example, observed=wrong, expected=expected, requirements=case['requirements'],
                   sources=sources, task_id=row['task_id'], counts=counts, image_id=image,
                   generation_model=_identifier(row['generation_completion']['model']),
                   repair_model=_identifier(attempt['completion']['model']),
                   generation_prompt=None if suite == 'boundary' else _identifier(row['generation_prompt_version']),
                   repair_prompt=_identifier(attempt.get('prompt_version', repair['prompt_version'])),
                   independent_snapshot=replay['independent_snapshot'])


def build_catalog(suite=None, case_id=None):
    rows = [r for name in SUITES for r in _suite_rows(name)]
    for field in ('case_id', 'function', 'task_id'):
        require(len({r[field] for r in rows}) == 9, f'{field} 应对应九个独立案例')
    selected = [r for r in rows if (suite is None or r['suite'] == suite)
                and (case_id is None or r['case_id'] == case_id)]
    require(selected, '没有匹配的案例，请核对任务集和案例编号')
    totals = {k: sum(r['counts'][k] for r in selected) for k in selected[0]['counts']}
    return {'schema': 'p08c4-catalog-v1', 'scope': 'controlled-historical-results-only',
            'totals': {'cases': len(selected), **totals}, 'cases': selected}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', choices=tuple(SUITES))
    parser.add_argument('--case', dest='case_id')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--json', action='store_true')
    mode.add_argument('--check', action='store_true', help='compare all nine cases to the published index')
    args = parser.parse_args(argv)
    if args.check and (args.suite or args.case_id):
        parser.error('--check 核对完整目录，不接受筛选条件')
    try:
        data = build_catalog(args.suite, args.case_id)
        if args.check:
            require(data == read_record(PUBLISHED), '已发布的目录与当前输入或历史记录不一致')
            print('9 个案例、81 个历史阶段快照及目录一致。未调用模型或容器。')
            return 0
    except (OSError, KeyError, TypeError, IndexError, AttributeError, SyntaxError):
        parser.error('无法读取完整的案例输入或历史记录，请检查仓库文件')
    except ValueError as error:
        parser.error(f'目录检查失败，{error}')
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    t = data['totals']
    print(f"受控案例 {t['cases']} 个，历史最终通过 {t['final']} 项，其中保留测试 {t['holdout']} 项。")
    for r in data['cases']:
        c = r['counts']
        print(f"\n[{r['category']}] {r['case_id']}  {r['title']}")
        print(f"  {r['example']}    {r['observed']} → {r['expected']}")
        print(f"  修复前失败 {c['failed_before']} 项，修复后可见 {c['visible']} 项，含保留共 {c['final']} 项。")
        if args.case_id:
            print('  需求  ' + ' '.join(r['requirements']))
            print('  来源  ' + '，'.join(r['sources'].values()))
            print('  历史任务  ' + r['task_id'])
            print(f"  python -m workflow.orchestrator --suite {r['suite']} --case {r['case_id']} "
                  f"--replay {r['sources']['evidence']} --image-id {r['image_id']} "
                  f"--artifacts artifacts/case-replay/{r['case_id']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
