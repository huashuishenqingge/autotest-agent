"""Portable P08D-5 verification. Does not require Docker, original checkouts or model access."""
import argparse
from collections import Counter
import json

from evaluation.quality import fingerprint
from evaluation.quality_metrics import report
from evaluation.quality_review import assessed_queue
from repair.fixtures import PROJECT_ROOT
from scripts.collect_p08d5 import OBSERVATIONS, save_or_compare
from scripts.review_p08d5 import PAGE, render
from web.experiments import dataset

SUMMARY = PROJECT_ROOT / 'evidence/p08d5-summary.json'


def reconcile(summary):
    rows = summary['records']
    aggregate = summary['overall']
    c = Counter(aggregate['test_quality'])
    if (len({x['slot_id'] for x in rows}) != 360 or sum(r['request_limit'] for r in rows) != 1080
            or sum(r['requests'] for r in rows) != aggregate['usage']['requests']
            or sum(r['known_tokens'] for r in rows) != aggregate['usage']['known_tokens']
            or sum(r['unknown_requests'] for r in rows) != aggregate['usage']['unresolved']
            or sum(r['confirmed_defects'] for r in rows) != aggregate['detected']
            or sum(r['fixed_defects'] for r in rows) != aggregate['semantic_confirmed']):
        raise ValueError('Mismatched project records or formal budget')
    if (aggregate['detected'] != summary['isolated_matches'] or c['suites'] != c['blocked'] + c['paired']
            or c['suites'] != sum(c[k] for k in ('stable_pass', 'stable_failure', 'changed',
                                                  'incomplete', 'unapproved_skip', 'not_executed'))
            or c['nodes'] != sum(c['nodes_' + k] for k in ('pass', 'assertion', 'exception', 'skipped', 'error'))
            or c['interrupted_executions'] != c['diagnostics']
            or c['diagnostics'] != len(summary['diagnostics'])
            or c['diagnostic_matches'] != sum(item['matched_archive'] for item in summary['diagnostics'])
            or not c['all_rounds_alert_stable'] <= c['final_alert_stable'] <= aggregate['detected']
            or c['files'] != sum(r['generated_files'] for r in rows)
            or c['nodes'] != sum(r['generated_tests'] for r in rows)):
        raise ValueError('Unaccounted test files, nodes or execution outcomes')
    for queue, expected in [('alert', aggregate['detected']), ('blocked', c['blocked']),
                            ('exception', aggregate['statuses']['generation_execution_failed'])]:
        reviewed = summary['assisted'][queue]
        if (reviewed['eligible'] != expected or reviewed['pending'] or sum(reviewed['causes'].values()) != expected
                or summary['human'][queue]['pending'] != expected):
            raise ValueError('Reviewer roles or denominators changed')


def audit(write=False):
    data = dataset()
    observations = json.loads(OBSERVATIONS.read_bytes())
    totals = report(data, observations)
    reconcile(totals)
    if PAGE.read_text(encoding='utf-8') != render(assessed_queue(data, observations)):
        raise ValueError('Review page is stale or edited')
    save_or_compare(SUMMARY, totals, write)
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='Create the computed summary once')
    totals = audit(parser.parse_args().write)
    c = Counter(totals['overall']['test_quality'])
    print('Portable P08D-5 checks passed:', len(totals['records']), 'original slots')
    print('Calls / accepted rounds / collected files / files:', c['calls'], c['suites'],
          c['collected_files'], c['files'])
    print('Stable pass / stable failure / changed / incomplete:',
          c['stable_pass'], c['stable_failure'], c['changed'], c['incomplete'])
    print('Separate diagnostic matches / interruptions:', c['diagnostic_matches'], c['interrupted_executions'])
    for group, votes in totals['assisted'].items():
        print('Delegated review', group, votes['eligible'], votes['causes'])
    print('Member review rows imported in the original snapshot:', totals['human']['alert']['judged'])
    print('For the signed member aggregate and report, run python -m scripts.audit_p08d7')
    print('Canonical observation digest:', totals['observations_sha256'])
    print('Canonical summary digest:', fingerprint(totals))


if __name__ == '__main__':
    main()
