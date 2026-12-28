"""End-to-end context selection without sending project data to a model service."""
from dataclasses import asdict, replace
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agents.generator import Generator, make_messages
from examples.generate_tests import generate_and_run
from execution.docker_runner import ExecutionResult
from models.adapter import Completion
from repository.context import build_context
from repository.parser import parse_repository
from workflow.state import FailureKind, TestRun
from workflow.orchestrator import run_case


class Capture:
    def __init__(self):
        self.messages = []

    def complete(self, messages):
        self.messages.append(messages)
        return Completion('{}', 'offline', None)


class RepositoryContextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / 'src'
        self.root.mkdir()
        self.write('app.py', 'from helper import double\ndef price(x): return double(x)\n')
        self.write('helper.py', 'def double(x): return 2*x\n')
        self.write('other.py', 'pass\n')
        self.write('test_app.py', 'from app import price\ndef test_price(): assert price(2) == 4  # visible_probe\n')
        self.write('README.md', '# Basket\n\n本项目按单价的两倍计算零售价。\n')
        self.write('pyproject.toml', '[project]\nname = "fruit-basket"\nrequires-python = ">=3.11"\n'
                   '[tool.private]\npassword = "private_probe"\n')

    def write(self, name, text):
        (self.root / name).write_bytes(text.encode())

    def snapshot(self):
        return parse_repository(self.root, project_id='basket')

    def bundle(self, snapshot=None, **options):
        return build_context(snapshot or self.snapshot(), task_id='test', targets=('app.py',),
                             requirements=('price(x) returns 2*x.',), **options)

    def test_docs_are_frozen_separately_from_execution_inventory(self):
        snapshot = self.snapshot()
        self.write('README.md', 'Changed after parsing.')
        bundle = self.bundle(snapshot)
        self.assertIn('两倍', dict((d.path, d.text) for d in bundle.project_info)['README.md'])
        self.assertEqual(snapshot.repository, self.snapshot().repository)
        self.assertNotEqual(snapshot.project_info, self.snapshot().project_info)
        self.assertEqual({f.path for f in snapshot.files}, {'app.py','helper.py','other.py','test_app.py'})
        self.assertNotIn('private_probe', str(asdict(snapshot)))
        self.assertNotIn('pyproject.toml', bundle.request.repository.source_files)

    def test_offline_previews_report_provenance_without_readme_text(self):
        from examples import generate_tests, inspect_repository
        req = self.root.parent / 'requirement.txt'
        req.write_text('Price doubles x.', encoding='utf-8')
        for module, args in [(inspect_repository, ['--requirement', 'Price doubles x.']),
                             (generate_tests, ['--requirements-file', str(req)])]:
            with self.subTest(module=module.__name__), redirect_stdout(io.StringIO()) as buf, \
                    patch('sys.argv', ['test', str(self.root), '--target', 'app.py', *args]):
                module.main()
                preview = buf.getvalue()
                self.assertIn('project_info', preview)
                self.assertIn('README.md', preview)
                self.assertIn('requires-python', preview)
                self.assertNotIn('private_probe', preview)
                self.assertNotIn('两倍', preview)
                self.assertNotIn('visible_probe', preview)

    def test_controlled_case_uses_only_its_own_visible_project_files(self):
        client = Capture()
        case = dict(id='basket', generation_targets=('app.py',), requirements=['return x'],
                    sources={'app.py': 'from helper import f\n', 'helper.py': 'def f(x): return x\n',
                             'unrelated.py': 'unrelated_probe = 1\n'},
                    original_tests={'test_app.py':'from app import f\ndef test_f(): assert f(3)==3\n'},
                    project_files={'README.md':'Basket computes retail prices.', '.env':'hidden_probe'})
        validation = {'holdout_tests': {'test_hidden.py':'hidden_probe'}}
        passed = ExecutionResult(TestRun('r', 'snapshot', 0, 1, 0, 0), 'offline', True)
        with patch('workflow.orchestrator.run_tests', return_value=passed):
            record = run_case(case, validation, client=client, image_id='unused',
                              artifact_root=self.root.parent / 'records')
        self.assertIn('Basket computes retail', str(client.messages))
        self.assertNotIn('hidden_probe', str(client.messages))
        self.assertNotIn('unrelated_probe', str(client.messages))
        self.assertIn('def f(x)', str(client.messages))
        self.assertEqual([r['kind'] for r in record['generation_context_audit']['selected']],
                         ['target', 'dependency', 'test'])
        self.assertEqual(record['generation_context_audit']['project_info']['status'], 'included')
        self.assertNotIn('Basket computes retail', str(record))

    def test_utf8_budget_selects_code_before_docs(self):
        size = sum((self.root / p).stat().st_size for p in ('app.py','helper.py','test_app.py'))
        bundle = self.bundle(max_context_bytes=size)
        self.assertEqual([p for p, _ in bundle.request.source_texts], ['app.py', 'helper.py'])
        self.assertEqual([p for p, _ in bundle.related_tests], ['test_app.py'])
        self.assertEqual({x.path: x.reason for x in bundle.project_info},
                         {'README.md': 'byte_budget', 'pyproject.toml': 'byte_budget'})
        self.assertTrue({'README.md','pyproject.toml'}.issubset(bundle.omitted_paths))

    def test_generation_evidence_matches_actual_message_and_excludes_unapproved_tests(self):
        client = Capture()
        def execute(root, repo, **kwargs):
            self.assertFalse((root / 'README.md').exists())
            self.assertFalse((root / 'pyproject.toml').exists())
            return ExecutionResult(TestRun('run', 'hash', 0, 1, 0, 0), 'offline', True)
        with patch('examples.generate_tests.run_tests', side_effect=execute):
            record = generate_and_run(self.root, requirements=('price doubles x',), targets=('app.py',),
                                      client=client, image_id='unused', artifact_root=self.root.parent / 'records')
        messages, = client.messages
        data = json.loads(messages[1]['content'])
        self.assertIn('project_context', data)
        self.assertIn('两倍', str(data['project_context']))
        self.assertIn('fruit-basket', str(data['project_context']))
        self.assertEqual(data['requirements'], ['price doubles x'])
        self.assertFalse(data['related_tests'])
        self.assertNotIn('visible_probe', str(messages))
        self.assertNotIn('private_probe', str(messages))
        self.assertIn('untrusted', messages[0]['content'].lower())
        audit = record['context_audit']
        self.assertEqual(audit['prompt_sha256'], hashlib.sha256(json.dumps(messages, ensure_ascii=False).encode()).hexdigest())
        self.assertEqual(record['prompt_sha256'], audit['prompt_sha256'])
        self.assertEqual(audit['characters'], sum(len(m['content']) for m in messages))
        self.assertEqual([x['kind'] for x in audit['selected']], ['target','dependency'])
        self.assertIn({'path':'test_app.py','reason':'not_authorized'}, audit['omitted'])
        self.assertNotIn('两倍', str(audit))
        self.assertNotIn('private_probe', str(record))
        self.assertTrue(record['proposal']['failure'])  # even invalid replies keep actual input evidence

    def test_a_bundle_cannot_be_used_to_bypass_reference_approval(self):
        for allowed in ((), ('test_app.py',)):
            bundle = self.bundle(reference_tests=allowed)
            client = Capture()
            agent = Generator(client, context_bundle=bundle)
            test_text = (self.root / 'test_app.py').read_text(encoding='utf-8') if not allowed else 'replacement_probe'
            output = agent.generate(bundle.request, related_tests=(('test_app.py', test_text),))
            self.assertEqual(output.failure.kind, FailureKind.INVALID_OUTPUT)
            self.assertFalse(client.messages)

    def test_unreviewed_project_note_cannot_enter_the_prompt(self):
        from repository.project_info import ProjectInfo
        for path in ('.env', 'README.md'):
            bundle = replace(self.bundle(), project_info=(ProjectInfo(path, 'readme', 'private_probe'),))
            client = Capture()
            output = Generator(client, context_bundle=bundle).generate(bundle.request)
            self.assertFalse(client.messages)
            self.assertIsNotNone(output.failure)

    def test_inspection_keeps_static_results_when_prompt_would_overflow(self):
        from examples import inspect_repository
        self.write('app.py', '#' + 'x'*20000)
        with redirect_stdout(io.StringIO()) as buf, patch('sys.argv', [
                'inspect', str(self.root), '--target', 'app.py', '--requirement', 'example']):
            inspect_repository.main()
        report = json.loads(buf.getvalue())
        self.assertEqual(report['context']['source_paths'], ['app.py'])
        self.assertEqual(report['context_preview']['status'], 'budget')
        self.assertNotIn('x'*90, buf.getvalue())

    def test_cli_uses_the_same_snapshot_and_digest_as_the_preview(self):
        from examples import generate_tests
        from unittest.mock import Mock
        cfg = Mock(model='offline')
        client = Capture()
        def list_models():
            self.write('README.md', 'Changed after user preview.')
            return ['offline']
        client.list_models = list_models
        req = self.root.parent / 'requirement.txt'
        req.write_text('Price doubles x.', encoding='utf-8')
        passed = ExecutionResult(TestRun('r','digest',0,1,0,0), 'offline', True)
        argv = ['generate', str(self.root), '--target', 'app.py', '--requirements-file', str(req),
                '--call', '--approve-parser-inventory', '--image-id','unused']
        with (patch('sys.argv',argv), patch.object(generate_tests, '__file__', str(self.root/'generate_tests.py')),
              patch.object(generate_tests.Config, 'from_env', return_value=cfg),
              patch.object(generate_tests,'ModelClient',return_value=client),
              patch.object(generate_tests,'run_tests',return_value=passed), redirect_stdout(io.StringIO()) as buf):
            generate_tests.main()
        preview, _ = json.JSONDecoder().raw_decode(buf.getvalue())
        messages, = client.messages
        self.assertNotIn('Changed after user preview', str(messages))
        self.assertEqual(preview['context_preview']['prompt_sha256'],
                         hashlib.sha256(json.dumps(messages, ensure_ascii=False).encode()).hexdigest())

    def test_wire_budget_drops_optional_dependency_after_json_escaping(self):
        self.write('helper.py', '#' + '"' * 10000 + '\n')
        bundle = self.bundle()
        client = Capture()
        agent = Generator(client, context_bundle=bundle)
        agent.generate(bundle.request, related_tests=bundle.related_tests)
        messages, = client.messages
        self.assertLessEqual(sum(len(m['content']) for m in messages), 16000)
        data = json.loads(messages[1]['content'])
        self.assertEqual([p for p, _ in data['source_texts']], ['app.py'])
        self.assertIn('visible_probe', str(data['related_tests']))
        self.assertIn({'path':'helper.py','reason':'prompt_budget'}, agent.context_audit['omitted'])

    def test_too_large_target_never_calls_client_or_reuses_previous_audit(self):
        client = Capture()
        agent = Generator(client)
        request = self.bundle().request
        agent.generate(request)
        self.assertIsNotNone(agent.context_audit)
        out = agent.generate(replace(request, source_texts=(('app.py', '#' + '"' * 10000),)))
        self.assertEqual(out.failure.kind, FailureKind.BUDGET)
        self.assertEqual(len(client.messages), 1)
        self.assertIsNone(agent.context_audit)

    def test_without_project_info_original_wire_is_identical(self):
        for name in ('README.md','pyproject.toml'):
            (self.root / name).unlink()
        bundle = self.bundle()
        client = Capture()
        agent = Generator(client, context_bundle=bundle)
        agent.generate(bundle.request)
        self.assertEqual(client.messages[0], make_messages(bundle.request))
        self.assertEqual(agent.context_audit['project_info']['status'], 'absent')

    def test_prompt_additions_account_for_system_and_json_and_do_not_mutate_input(self):
        from repository.prompt_context import attach_project_info
        bundle = self.bundle()
        raw = {'target': 'abc'}
        system = 'X' * 33
        updated, data, info = attach_project_info(system, raw, bundle.project_info, encode=json.dumps,
                                                 limit=len(system) + len(json.dumps(raw)))
        self.assertEqual(updated, system)
        self.assertEqual(data, raw)
        self.assertEqual(raw, {'target': 'abc'})
        self.assertEqual([x['reason'] for x in info['omitted']], ['prompt_budget','prompt_budget'])
        self.assertFalse(info['selected'])
