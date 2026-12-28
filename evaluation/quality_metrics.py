"""Descriptive measurements for the V2 corpus. Do not revise the formal scorecard."""
from collections import Counter, defaultdict
from statistics import mean, median, pstdev

from evaluation.experiments import _coverage
from evaluation.quality import (collected, file_nodes, fingerprint, hits, observations, references,
                                stability, structure)
from evaluation.quality_receipts import PASSES, check_population
from evaluation.quality_review import assessed_queue, assisted_summary, human_summary, review_group, REVIEW_DIGEST
from workflow.state import Failure, FailureKind, ProjectEvaluation, TestRun, validate_five_projects


def adjustments(data):
    path = 'evidence/p08b-v2-06-usage-reconciliation.json'
    receipt = data._read('evidence/p08b-v2-06-receipt.json')
    digest, = (f['lf_sha256'] for f in receipt['files'] if f['path'] == path)
    unknown = {(r['slot_id'], q['request_index']) for r in data.rows for q in r['requests'] if not q['usage']}
    extras = {}
    for record in data._read(path, digest)['records']:
        key = record['slot_id'], record['request_index']
        row = data.by_slot[key[0]]
        step = row['generation_rounds'][record['round'] - 1]
        metadata = step['transport_metadata']
        usage = (metadata.get('usage') or {}).get('total_tokens')
        if (key in extras or key not in unknown or row['task_id'] != record['task_id']
                or row['group'] != record['group'] or record['round'] != key[1]
                or record['transport_metadata'] != metadata or usage != record['supplemental_tokens']
                or record['matched'] != (usage is not None)):
            raise ValueError('Invalid usage adjustment')
        extras[key] = usage
    if extras.keys() != unknown:
        raise ValueError('Incomplete usage supplement')
    return extras


def consumption(row, extras):
    total = missing = 0
    for q in row['requests']:
        key = row['slot_id'], q['request_index']
        if q['usage'] is not None and key in extras:
            raise ValueError('Duplicate token usage')
        value = extras.get(key) if not q['usage'] else q['usage']['total_tokens']
        missing += value is None
        total += value or 0
    return len(row['requests']), total, missing


def repeated_files(suite):
    """Do not treat a new path as a distinct contribution if its bytes already appeared."""
    seen = {f['sha256'] for f in suite.files if f['round'] < suite.number}
    duplicates = set()
    for f in suite.new_files:
        if f['sha256'] in seen:
            duplicates.add(f['path'])
        seen.add(f['sha256'])
    return duplicates


def measure(suite, entry, outcomes):
    """Attribute each file and each new hit to the first appearance only."""
    runs, mutant = entry['reference'], entry['mutant']
    a = outcomes[runs[0]['generated_sha256']]
    m = outcomes[mutant['generated_sha256']] if mutant else []
    ref, injected = observations(a), observations(m)
    all_collected = all(collected(file_nodes(a, f['path'])) for f in suite.files)
    active = all_collected and any(ref[k] for k in ('pass', 'assertion', 'exception'))
    counts = Counter(suites=1, second_round=int(suite.number == 2), collected_suites=int(all_collected),
                     paired=int(bool(mutant)), files=len(suite.new_files))
    counts[stability(runs, active)] += 1
    counts['interrupted_executions'] = sum(r['exit_code'] not in (0, 1) for r in runs[1:])
    for r in entry.get('diagnostics', {}).values():
        counts['diagnostics'] += 1
        if diagnostic_matches(runs[0], r):
            counts['diagnostic_matches'] += 1
    if not mutant:
        counts['blocked'] += 1
        counts['blocked_legacy_' + suite.original['failure_kind']] += 1
        counts['blocked_' + failure_mix(ref)] += 1
    else:
        counts['paired_' + failure_mix(injected)] += 1
        counts['paired_with_hit'] = int(bool(hits(a, m)))
        counts['paired_matched_nodes'] = int({(c, n) for c, n, _ in a} == {(c, n) for c, n, _ in m})
        if review_group(suite) == 'alert':
            counts['alert_' + failure_mix(injected)] += 1
            counts['final_alert_stable'] = counts['stable_pass']
    duplicates = repeated_files(suite)
    counts['duplicate_files'] = len(duplicates)
    for f in suite.new_files:
        before = file_nodes(a, f['path'])
        after = file_nodes(m, f['path'])
        observed = observations(before)
        counts.update(structure(f['content']))
        counts['collected_files'] += int(collected(before))
        counts['executed_files'] += int(any(observed[k] for k in ('pass', 'assertion', 'exception')))
        counts['nodes'] += len(before)
        for k, total in observed.items():
            counts['nodes_' + k] += total
        if mutant:
            hit = hits(before, after)
            counts['paired_files'] += 1
            counts['paired_pass_nodes'] += observed['pass']
            counts['new_hit_nodes'] += len(hit)
            counts['new_hit_files'] += int(bool(hit))
            if f['path'] not in duplicates:
                counts['distinct_paired_files'] += 1
                counts['distinct_hit_files'] += int(bool(hit))
                counts['distinct_hit_nodes'] += len(hit)
                counts['distinct_paired_pass_nodes'] += observed['pass']
    counts['suites_with_distinct_hit'] = int(counts['distinct_hit_nodes'] > 0)
    counts['suites_with_new_hit'] = int(counts['new_hit_nodes'] > 0)
    return counts


def diagnostic_matches(original, later):
    return all(original[k] == later[k] for k in ('generated_sha256', 'current_kind', 'exit_code',
                                                 'cleanup_ok', 'unapproved_skips'))


def diagnostic_rows(evidence):
    ret = []
    for key, entry in sorted(evidence['sets'].items()):
        for name, repeat in entry.get('diagnostics', {}).items():
            original = entry['reference'][0]
            lost = entry['reference'][1 + PASSES.index(name)]
            ret.append({'key': key, 'slot_id': entry['identity']['slot_id'], 'pass': name,
                        'run_id': lost['run_id'], 'exit_code': lost['exit_code'],
                        'diagnostic_run_id': repeat['run_id'], 'diagnostic_exit_code': repeat['exit_code'],
                        'matched_archive': diagnostic_matches(original, repeat)})
    return ret


def failure_mix(counts):
    if counts['assertion']:
        return 'mixed' if counts['exception'] else 'assertion_only'
    return 'exception_only' if counts['exception'] else 'other'


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def rates(c):
    stable = c['stable_pass'] + c['stable_failure']
    return {
        'collected_per_file': ratio(c['collected_files'], c['files']),
        'collected_per_suite': ratio(c['collected_suites'], c['suites']),
        'collected_per_call': ratio(c['collected_suites'], c['calls']),
        'all_rounds_collected_per_slot': ratio(c['all_collected'], c['generation_slots']),
        'stable_pass_per_suite': ratio(c['stable_pass'], c['suites']),
        'stable_pass_per_call': ratio(c['stable_pass'], c['calls']),
        'stable_pass_per_original_pass': ratio(c['stable_pass'], c['paired']),
        'all_rounds_stable_per_slot': ratio(c['all_stable'], c['generation_slots']),
        'consistent_per_comparable': ratio(stable, stable + c['changed']),
        'blocked_per_suite': ratio(c['blocked'], c['suites']),
        'blocked_per_call': ratio(c['blocked'], c['calls']),
        'blocked_per_generation_slot': ratio(c['blocked'], c['generation_slots']),
        'new_hit_files_per_paired_file': ratio(c['new_hit_files'], c['paired_files']),
        'new_hit_nodes_per_paired_pass': ratio(c['new_hit_nodes'], c['paired_pass_nodes']),
        'distinct_hit_files_per_paired_file': ratio(c['distinct_hit_files'], c['distinct_paired_files']),
    }


def slot_counts(data, row, measured):
    counts = measured[row['slot_id']].copy()
    required = data.methods[row['group']]['generation_rounds']
    calls = row['generation_rounds']
    counts.update(calls=len(calls), generation_slots=int(bool(required)),
                  with_tests=int(bool(counts['suites'])),
                  all_collected=int(bool(required) and counts['collected_suites'] == required),
                  all_stable=int(bool(required) and counts['stable_pass'] == required))
    for r in calls:
        if r['failure']:
            counts['request_' + r['failure']['kind']] += 1
    counts['all_rounds_alert_stable'] = int(bool(counts['all_stable']) and row['repair'] is not None)
    if (counts['suites'] + counts['request_invalid_output'] + counts['request_environment'] != len(calls)
            or counts['blocked'] != int(row['status'] == 'invalid_test_oracle')):
        raise ValueError('Incomplete generation accounting')
    return counts


def summarize(rows, counts, data, extras):
    n = len(rows)
    c = Counter()
    requests = tokens = unknown = 0
    confirmed = []
    generation = []
    for row in rows:
        sid = row['slot_id']
        c.update(counts[sid])
        if row['group'] != 'B0':
            generation.append(row)
        if data.semantic[sid] == 'confirmed':
            confirmed.append(row)
        r, t, u = consumption(row, extras)
        requests += r
        tokens += t
        unknown += u

    def tasks(subset):
        return len({v['task_id'] for v in subset})

    durations = [r['elapsed_seconds'] for r in rows]
    # The frozen campaign has exactly one final detection per entered repair.
    alerts = [r for r in rows if r['repair'] is not None]
    return {'slots': n, 'tasks': tasks(rows), 'statuses': dict(Counter(r['status'] for r in rows)),
            'test_quality': dict(c), 'rates': rates(c),
            'blocked_tasks': tasks([r for r in rows if r['status'] == 'invalid_test_oracle']),
            'tasks_with_tests': tasks([r for r in generation if counts[r['slot_id']]['with_tests']]),
            'tasks_with_reference_pass': tasks([r for r in generation if counts[r['slot_id']]['paired']]),
            'detected': len(alerts), 'detection_rate': ratio(len(alerts), n), 'detected_tasks': tasks(alerts),
            'technical_verified': sum(r['status'] == 'verified' for r in rows),
            'semantic_confirmed': len(confirmed), 'confirmed_tasks': tasks(confirmed),
            'semantic_rate': ratio(len(confirmed), n), 'confirmed_given_alert': ratio(len(confirmed), len(alerts)),
            'coverage': _coverage(generation) if generation else None,
            'elapsed': {'total_seconds': round(sum(durations), 3), 'mean_seconds': mean(durations),
                        'median_seconds': median(durations), 'population_sd_seconds': pstdev(durations)},
            'usage': {'requests': requests, 'known_tokens': tokens, 'unresolved': unknown}}


def check_formal(measured, frozen):
    if (any(measured[k] != frozen[k] for k in ('detected', 'technical_verified', 'semantic_confirmed'))
            or measured['slots'] != frozen['planned'] or measured['statuses'] != frozen['status_counts']
            or measured['usage']['requests'] != frozen['usage']['request_attempts']
            or (measured['coverage'] is not None and measured['coverage'] != frozen['generation_coverage'])):
        raise ValueError('Frozen group totals do not agree')


def request_stats(row, method, extras):
    limit = method['generation_rounds'] + method['repair_attempts']
    n, tokens, missing = consumption(row, extras)
    return dict(request_limit=limit, requests=n, budget_overrun=max(0, n - limit),
                known_tokens=tokens, unknown_requests=missing)


def variation(repeats, metric):
    values = [repeats[str(r)][metric] for r in (1, 2, 3)]
    return {'first': values[0], 'mean': mean(values), 'population_sd': pstdev(values)}


def archived_run(run):
    """Identity and frozen counts only. Never grant skip approval from counters."""
    kind = run['failure_kind']
    failure = Failure(FailureKind(kind), 'V2 archived result') if kind else None
    return TestRun(run['run_id'], run['snapshot_digest'], run['exit_code'], run['passed'],
                   run['failed'], run['errors'], run['skipped'], failure)


def project_rows(data, counts, extras):
    """Six tasks per project. Validate each group/repeat/task position across the five projects."""
    tasks = {pid: sorted(t['id'] for t in data.tasks.values() if t['project_id'] == pid)
             for pid in data.projects}
    if len(tasks) != 5 or any(len(ids) != 6 for ids in tasks.values()):
        raise ValueError('Expected the frozen five projects with six tasks each')
    bundles = defaultdict(list)
    rows = []
    for r in data.rows:
        pid, sid = r['project_id'], r['slot_id']
        labels = {a['label']: a['run_id'] for a in r['execution_refs']}
        baseline = data.runs[labels['baseline']]
        # A rejected reference is not the last full execution on the subject under test.
        last = next((f'round-{n}' for n in (2, 1) if f'round-{n}' in labels), 'baseline')
        validation = (r['repair'] or {}).get('independent_validation')
        stage = 'independent_validation' if validation else last
        final = data.runs[validation['run_id'] if validation else labels[last]]
        c = counts[sid]
        profile = ProjectEvaluation(pid, data.projects[pid]['commit'], c['nodes'],
                                    archived_run(baseline), archived_run(final),
                                    int(r['repair'] is not None), int(data.semantic[sid] == 'confirmed'),
                                    r['elapsed_seconds'])
        bundles[r['group'], r['repeat'], tasks[pid].index(r['task_id'])].append(profile)
        coverage = _coverage([r])
        rows.append(dict(index=r['index'], task_id=r['task_id'], slot_id=sid, project_id=pid,
                         revision=profile.revision, group=r['group'], repeat=r['repeat'], status=r['status'],
                         baseline_run_id=profile.baseline.run_id, run_id=profile.final.run_id, final_stage=stage,
                         coverage_run_id=labels[last] if last != 'baseline' else None,
                         line_delta_pp=coverage['line_delta_pp_mean'], branch_delta_pp=coverage['branch_delta_pp_mean'],
                         confirmed_defects=profile.confirmed_defects, fixed_defects=profile.fixed_defects,
                         generated_files=c['files'], generated_tests=profile.generated_tests,
                         collected_files=c['collected_files'], stable_pass=c['stable_pass'], suites=c['suites'],
                         elapsed_seconds=profile.elapsed_seconds, **request_stats(r, data.methods[r['group']], extras)))
    if len(bundles) != 72 or len(rows) != 360:
        raise ValueError('Incomplete project evaluation grid')
    for bundle in bundles.values():
        validate_five_projects(tuple(bundle))
    return rows


def report(data, evidence):
    check_population(data, evidence)
    extras = adjustments(data)
    queue = assessed_queue(data, evidence)
    by_slot = defaultdict(Counter)
    for suite in references(data):
        by_slot[suite.row['slot_id']].update(measure(suite, evidence['sets'][suite.key], evidence['outcomes']))
    counts = {row['slot_id']: slot_counts(data, row, by_slot) for row in data.rows}

    def group(rows, *fields):
        if not fields:
            return summarize(rows, counts, data, extras)
        field, *rest = fields
        buckets = defaultdict(list)
        for row in rows:
            buckets[str(row[field])].append(row)
        return {key: group(bucket, *rest) for key, bucket in sorted(buckets.items())}

    result = {'schema': 'p08d5-summary-v1', 'observations_sha256': fingerprint(evidence),
              'diagnostics': diagnostic_rows(evidence),
              'overall': group(data.rows), 'by_method': group(data.rows, 'group'),
              'by_project': group(data.rows, 'project_id'), 'by_defect': group(data.rows, 'defect_type'),
              'by_project_method': group(data.rows, 'project_id', 'group'),
              'by_defect_method': group(data.rows, 'defect_type', 'group'),
              'by_method_repeat': group(data.rows, 'group', 'repeat'),
              'by_task': group(data.rows, 'task_id'), 'records': project_rows(data, counts, extras),
              'distinct_test_contents': len({f['sha256'] for files in data.tests.values() for f in files}),
              'isolated_matches': sum('generated_only' in e for e in evidence['sets'].values()),
              'assisted_review_sha256': REVIEW_DIGEST, 'assisted': assisted_summary(queue),
              'human': human_summary(queue, []),
              'price': None, 'top_1': None, 'top_3': None}
    result['variation'] = {}
    result['project_medians'] = {}
    for g in data.methods:
        check_formal(result['by_method'][g], data.metrics['groups'][g])
        result['variation'][g] = {k: variation(result['by_method_repeat'][g], k)
                                  for k in ('detection_rate', 'semantic_rate')}
        coverage = [methods[g]['coverage'] for methods in result['by_project_method'].values()]
        if all(c and c['paired_records'] and c['branch_paired_records'] for c in coverage):
            result['project_medians'][g] = {k: median(c[k] for c in coverage)
                                             for k in ('line_delta_pp_mean', 'branch_delta_pp_mean')}
        for key, frozen in [('by_project_method', 'by_project'), ('by_defect_method', 'by_defect_type')]:
            for category, methods in result[key].items():
                check_formal(methods[g], data.metrics[frozen][category][g])
    return result
