"""Three-round repair on an owned copy; withheld validation never feeds the model."""
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

from agents.repairer import RepairContext, Repairer, PROMPT_VERSION
from execution.docker_runner import run_tests, stage_snapshot
from execution.proposals import ApplyError, apply_proposal, checked_path, rollback
from repair.reproduction import ReproductionGate
from workflow.state import Policy, RepairInput


class SessionCancelled(Exception):
    pass


def _failure_evidence(result):
    path = Path(result.artifact_directory) / 'junit.xml'
    if not path.is_file() or path.stat().st_size > 2_000_000:
        raise ValueError('missing or excessive failure evidence')
    xml = path.read_bytes()
    if b'<!DOCTYPE' in xml.upper() or b'<!ENTITY' in xml.upper():
        raise ValueError('unsafe failure evidence')
    try:
        tree = ET.fromstring(xml)
    except ET.ParseError:
        raise ValueError('invalid failure evidence') from None
    failures = []
    for case in tree.iter('testcase'):
        failure = case.find('failure')
        if failure is not None:
            if not case.get('name'):
                raise ValueError('failure testcase identity required')
            failures.append((case.get('classname', ''), case.get('name'),
                             ' '.join(failure.get('message', '').split()),
                             ' '.join(''.join(failure.itertext()).split())))
    if len(failures) != result.run.failed or not failures:
        raise ValueError('failure evidence count mismatch')
    return tuple(sorted(failures))


def _signature(result):
    """Frozen P08B screening and experiment comparison. Preserve its original text rules."""
    run = result.run
    return (run.snapshot_digest, run.exit_code, run.passed, run.failed, run.errors, run.skipped,
            run.failure.kind if run.failure else None, result.cleanup_ok, _failure_evidence(result))


def run_repair_session(root, repository, *, original_tests, requirements, holdout_tests,
                       client, image_id, artifact_root, policy=None, task_id=None, event_hook=None,
                       support_files=(), repairer_factory=None, cancelled=lambda: False, project_info=(),
                       prior_failure=None, frozen_reproduction=False):
    policy = policy or Policy()
    root = Path(root).resolve(strict=True)
    if not original_tests or not set(original_tests).issubset(repository.test_files):
        raise ValueError('explicit nonempty original test inventory required')
    holdout_tests = tuple(holdout_tests)
    support_files = tuple(support_files)
    known = {p.casefold() for p in repository.source_files + repository.test_files + support_files}
    if (not holdout_tests or len({p.casefold() for p, _ in holdout_tests}) != len(holdout_tests)
            or any(p.casefold() in known for p, _ in holdout_tests)):
        raise ValueError('nonoverlapping independent test inventory required')
    task_id = task_id or uuid.uuid4().hex
    directory = Path(artifact_root).resolve() / task_id
    directory.mkdir(parents=True, exist_ok=False)
    record = {'task_id': task_id, 'project_id': repository.project_id, 'base_revision': repository.revision,
              'prompt_version': PROMPT_VERSION if repairer_factory is None else 'factory-defined; see attempts', 'status': 'failed', 'attempts': [],
              'baseline': None, 'initial_failure': None, 'reproduction': None,
              'independent_validation': None, 'final_sources': None, 'elapsed_seconds': None}
    started = time.monotonic()
    secret = getattr(getattr(client, 'config', None), 'api_key', '')
    secrets = (secret,) if secret else ()
    def checkpoint():
        if cancelled():
            raise SessionCancelled()
    try:
        checkpoint()
        with tempfile.TemporaryDirectory(prefix='autotest-repair-') as folder:
            working = Path(folder).resolve()
            digest, _ = stage_snapshot(root, working, repository, support_files=support_files)
            # Stage input is read-only. Only approved source files in this owned
            # copy become writable for atomic replacement, never the user's root.
            for path in repository.source_files:
                checked_path(working, path).chmod(0o600)
            for path, _ in holdout_tests:
                checked_path(working, path)  # validate before any model call

            def execute(repo):
                checkpoint()
                return run_tests(working, repo, image_id=image_id, artifact_root=directory / 'execution',
                                 policy=policy, secrets=secrets, support_files=support_files)

            baseline_repo = replace(repository, test_files=tuple(original_tests))
            baseline = execute(baseline_repo)
            record['baseline'] = asdict(baseline)
            if not baseline.run.successful or not baseline.cleanup_ok:
                record['status'] = 'baseline_failed'
                return record
            failed = execute(repository)
            record['initial_failure'] = asdict(failed)
            if not failed.run.repairable_assertion or not failed.cleanup_ok:
                record['status'] = 'not_a_repairable_assertion'
                return record
            gate = None
            if frozen_reproduction:
                initial_signature = _signature(failed)
            else:
                tests_by_path = {p: checked_path(working, p).read_bytes().decode('utf-8')
                                 for p in repository.test_files}
                gate = ReproductionGate(failed, digest, tests_by_path)
                record['reproduction_checks'] = gate.checks

            def matches(result, stage):
                if gate is not None:
                    return gate.matches(result, stage)
                return result.cleanup_ok and result.run.repairable_assertion and _signature(result) == initial_signature

            if prior_failure is not None and not matches(prior_failure, 'full_before'):
                record['status'] = 'not_reproducible'
                return record
            reproduced = execute(repository)
            record['reproduction'] = asdict(reproduced)
            if not matches(reproduced, 'repeat'):
                record['status'] = 'not_reproducible'
                return record
            failed = reproduced
            for attempt in range(1, min(3, policy.max_fix_attempts) + 1):
                checkpoint()
                if event_hook:
                    event_hook('current_failure', failed.run)
                sources = tuple((p, checked_path(working, p).read_bytes().decode('utf-8')) for p in repository.source_files)
                hashes = tuple((p, hashlib.sha256(checked_path(working, p).read_bytes()).hexdigest()) for p in repository.source_files)
                tests = tuple((p, checked_path(working, p).read_bytes().decode('utf-8')) for p in repository.test_files)
                support_hashes = tuple((p, hashlib.sha256(checked_path(working, p).read_bytes()).hexdigest()) for p in support_files)
                context = RepairContext(tuple(requirements), hashes, tests, support_hashes, tuple(project_info))
                log_path = Path(failed.artifact_directory) / 'log.txt'
                log = log_path.read_text(encoding='utf-8')
                request = RepairInput(task_id, repository, policy, failed.run, attempt, sources, log)
                if repairer_factory is None:
                    agent = Repairer(client, context)
                else:
                    evidence = gate.latest.excerpts() if gate is not None else _failure_evidence(failed)
                    agent = repairer_factory(client, context, failure_evidence=evidence)
                attempt_started = time.monotonic()
                output = agent.repair(request)
                completion = agent.last_completion
                item = {'attempt': attempt, 'based_on_run_id': failed.run.run_id,
                        'input_digest': failed.run.snapshot_digest, 'source_hashes': hashes,
                        'proposal': asdict(output), 'model_candidate': agent.last_safe_candidate,
                        'completion': None if completion is None else {
                            'model': completion.model, 'usage': completion.usage,
                            'usage_available': completion.usage is not None},
                        'transport_metadata': getattr(client, 'last_metadata', None),
                        'patch_diff': None, 'visible_run': None, 'original_regression_run': None,
                        'rollback_ok': None, 'refreshed_failure': None,
                        'elapsed_seconds': round(time.monotonic() - attempt_started, 3)}
                item['context_audit'] = getattr(agent, 'context_audit', None)
                item['prompt_version'] = getattr(agent, 'prompt_version', PROMPT_VERSION)
                record['attempts'].append(item)
                checkpoint()  # Retain returned usage/proposal before cancellation.
                if output.failure:
                    record['status'] = output.failure.kind.value
                    return record
                if event_hook:
                    event_hook('proposal', request, output)
                receipt = apply_proposal(working, request, output)
                item['patch_diff'] = receipt.diff
                (directory / f'attempt-{attempt}.diff').write_text(receipt.diff, encoding='utf-8')
                visible = execute(repository)
                item['visible_run'] = asdict(visible)
                if event_hook:
                    event_hook('tested', visible.run)
                if visible.run.successful and visible.cleanup_ok:
                    checkpoint()  # A cancellation may have arrived while the visible suite ran.
                    # Add private tests only to a separate evaluation copy.
                    with tempfile.TemporaryDirectory(prefix='autotest-validation-') as validation_folder:
                        validation = Path(validation_folder).resolve()
                        stage_snapshot(working, validation, repository, support_files=support_files)
                        for path, content in holdout_tests:
                            target = checked_path(validation, path)
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_bytes(content.encode('utf-8'))
                        independent_repo = replace(repository, test_files=repository.test_files + tuple(p for p, _ in holdout_tests))
                        checkpoint()  # Staging the validation copy can also take time.
                        independent = run_tests(validation, independent_repo, image_id=image_id,
                            artifact_root=directory / 'independent', policy=policy, secrets=secrets, support_files=support_files)
                    record['independent_validation'] = asdict(independent)
                    checkpoint()
                    if independent.run.successful and independent.cleanup_ok:
                        if event_hook:
                            event_hook('independent', independent.run)
                        record['final_sources'] = tuple((p, checked_path(working, p).read_bytes().decode('utf-8'))
                                                        for p in repository.source_files)
                        record['status'] = 'verified'
                        return record
                    rollback(working, receipt)
                    item['rollback_ok'] = True
                    record['status'] = 'independent_validation_failed'
                    return record  # no private failure feedback to a model
                original = execute(baseline_repo)
                item['original_regression_run'] = asdict(original)
                item['classification'] = 'regression' if not original.run.successful else (
                    visible.run.failure.kind.value if visible.run.failure else 'environment')
                rollback(working, receipt)
                item['rollback_ok'] = True
                if (not visible.cleanup_ok or not original.cleanup_ok or original.run.has_unapproved_skips
                        or not visible.run.repairable_assertion):
                    record['status'] = 'patch_execution_failed'
                    return record
                # Never diagnose a reverted patch using its old failure run.
                failed = execute(repository)
                item['refreshed_failure'] = asdict(failed)
                restored = matches(failed, 'after_rollback')
                if not failed.cleanup_ok or not failed.run.repairable_assertion:
                    record['status'] = 'restored_state_not_repairable'
                    return record
                if not restored:
                    record['status'] = 'not_reproducible'
                    return record
            record['status'] = 'budget_exhausted'
    except (SessionCancelled, KeyboardInterrupt):
        record['status'] = 'cancelled'
    except ApplyError as error:
        record['status'] = error.kind.value
    except (OSError, ValueError, UnicodeError):
        record['status'] = 'internal'
    finally:
        record['elapsed_seconds'] = round(time.monotonic() - started, 3)
        (directory / 'repair.json').write_text(json.dumps(record, ensure_ascii=True, indent=2), encoding='utf-8')
    return record
