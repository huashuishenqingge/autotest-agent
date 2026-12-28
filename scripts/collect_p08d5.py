"""Recompute P08D-5 observations from the immutable archive and both local replays."""
import argparse
import json

from evaluation.quality import fingerprint, generated, references, sha
from evaluation.quality_review import reviewed_document
from evaluation.quality_receipts import (COUNTS, PASSES, SCHEMA, check_population, check_result,
                                         frozen_evaluator, identity, input_revision, interrupted, isolated_archive)
from execution.results import classify_result
from experiments.runtime_v2 import IMAGE
from repair.fixtures import PROJECT_ROOT
from scripts.replay_p08d5 import ARTIFACTS, archived, check_manifest, saved
from web.experiments import dataset

OBSERVATIONS = PROJECT_ROOT / 'evidence/p08d5-observations.json'


def inspect_run(suite, revision, outcomes, *, archive=None, parent=None, test_targets=(), review=None):
    if archive:
        folder, manifest = archived(archive)
        stored = json.loads((folder / 'run.json').read_bytes())
    else:
        folder, stored, manifest = saved(parent / suite.key)
    rid = stored['run_id']
    digest = (archive or suite.original)['snapshot_digest']
    check_manifest(manifest, suite, rid, revision, digest, test_targets=test_targets)
    xml = (folder / 'junit.xml').read_bytes()
    result = classify_result(rid, digest, stored['exit_code'], xml, timed_out=stored['exit_code'] == 124,
                             image_id=IMAGE, manifest=manifest['files'], test_targets=test_targets)
    kind = result.failure.kind.value if result.failure else None
    previous = (stored.get('failure') or {}).get('kind')
    if (folder.name != rid or stored['snapshot_digest'] != digest
            or (archive['failure_kind'] if archive else kind) != previous
            or any(stored[k] != getattr(result, k) for k in ('exit_code', *COUNTS))):
        raise ValueError('Execution differs from local record ' + rid)
    details = {} if review else None
    nodes, examples = generated(xml, details=details) if xml else ([], {})
    if review and details.get(tuple(review['witness'])) != review['message']:
        raise ValueError('Review does not match the original JUnit failure ' + suite.key)
    record = {k: stored[k] for k in ('run_id', 'exit_code', 'snapshot_digest', *COUNTS)}
    record.update(manifest_sha256=sha((folder / 'manifest.json').read_bytes()),
                  junit_sha256=sha(xml), log_sha256=sha((folder / 'log.txt').read_bytes()),
                  cleanup_ok=manifest['cleanup_ok'], current_kind=kind,
                  unapproved_skips=result.has_unapproved_skips, generated_sha256=fingerprint(nodes),
                  examples=examples)
    check_result(record, nodes, suite, archive)
    outcomes[record['generated_sha256']] = nodes
    return record


def collect(data, *, include_replays=True):
    evaluator = frozen_evaluator(data)
    reviews = reviewed_document(data)['items']
    sets, outcomes = {}, {}
    suites = list(references(data))
    if include_replays:
        for name in PASSES:
            if {d.name for d in (ARTIFACTS / name).iterdir()} != {s.key for s in suites}:
                raise ValueError('Missing or extra replay in pass ' + name)
    for suite in suites:
        revision = input_revision(data, suite, evaluator)
        review = reviews.get(suite.key)
        group = [inspect_run(suite, revision, outcomes, archive=suite.original,
                             review=review if not suite.mutant else None)]
        if include_replays:
            group.extend(inspect_run(suite, revision, outcomes, parent=ARTIFACTS / name) for name in PASSES)
        mutant = inspect_run(suite, revision, outcomes, archive=suite.mutant, review=review) if suite.mutant else None
        entry = dict(identity=identity(suite, data), reference=group, mutant=mutant)
        isolated = isolated_archive(data, suite)
        if isolated:
            entry['generated_only'] = inspect_run(suite, revision, outcomes, archive=isolated,
                                                  test_targets=tuple(f['path'] for f in suite.files))
        for name, r in zip(PASSES, group[1:]):
            if interrupted(r):
                entry.setdefault('diagnostics', {})[name] = inspect_run(
                    suite, revision, outcomes, parent=ARTIFACTS / 'diagnostics' / name)
        sets[suite.key] = entry
    evidence = dict(schema=SCHEMA, image_id=IMAGE, sets=sets, outcomes=outcomes)
    if include_replays:
        expected = {(p, k) for k, entry in sets.items() for p in entry.get('diagnostics', {})}
        if {(x.parent.name, x.name) for x in (ARTIFACTS / 'diagnostics').glob('*/*')} != expected:
            raise ValueError('Unexpected or missing diagnostics')
        check_population(data, evidence)
    return evidence


def save_or_compare(path, value, write):
    if write:
        with path.open('x', encoding='utf-8', newline='\n') as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
            stream.write('\n')
    elif json.loads(path.read_bytes()) != value:
        raise ValueError('Receipt differs from recomputed evidence ' + path.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='Create observation file once')
    args = parser.parse_args()
    evidence = collect(dataset())
    save_or_compare(OBSERVATIONS, evidence, args.write)
    print('Local evidence checked:', len(evidence['sets']), 'reference sets,',
          sum(s['mutant'] is not None for s in evidence['sets'].values()), 'paired mutant runs')


if __name__ == '__main__':
    main()
