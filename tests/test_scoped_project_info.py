"""Project documentation travels only to new, nonformal model requests."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments import admission, runner, runner_v2
from experiments.context import build_messages
from models.adapter import Config
from repository.project_info import read_project_info
from tests import test_experiment_runner, test_scoped
from workflow.state import GenerateInput, Policy, Repository


class ScopedProjectInfoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / 'reference' / 'p08' / 'markupsafe'
        self.project.mkdir(parents=True)
        (self.project / 'README.md').write_text('Project overview for counting widgets.', encoding='utf-8')
        (self.project / 'pyproject.toml').write_text(
            '[project]\nname = "widget-counter"\nrequires-python = ">=3.11"\n', encoding='utf-8')
        self.fixture = test_experiment_runner.ExperimentRunnerTests()
        self.fixture.setUp()

    def test_nonformal_generation_and_repair_share_input_but_not_execution_files(self):
        case, validation = self.fixture.case(), self.fixture.validation()
        provenance = {'project': {'id': 'markupsafe'}}
        export = self.root / 'run.json'
        client = self.fixture.client()
        client.config = Config('https://example.invalid', 'fake', 'fixture-key')
        client.list_models = lambda: ['fake']
        client.ensure_safe = lambda report: None
        argv = ['admission', '--call', '--model', 'fake', '--group', 'B2', '--image-id', 'test',
                '--artifacts', str(self.root / 'runs'), '--export', str(export)]
        with (patch('sys.argv', argv), patch.object(admission, 'PROJECT_ROOT', self.root),
              patch.object(admission, 'load_case', return_value=(case, validation, provenance)),
              patch.object(Config, 'from_env', return_value=client.config),
              patch.object(admission, 'ModelClient', return_value=client),
              patch.object(runner, 'run_tests', side_effect=self.fixture.runner),
              patch('repair.session.run_tests', side_effect=self.fixture.runner)):
            self.assertEqual(admission.main(), 0)
        report = json.loads(export.read_text(encoding='utf-8'))
        self.assertEqual(report['provenance'], provenance)
        group = report['groups'][0]
        calls = group['rounds'] + group['repair']['attempts']
        self.assertEqual((len(calls), len(self.fixture.prompts)), (3, 3))
        for data, call in zip(self.fixture.prompts, calls):
            docs = json.dumps(data['project_context'])
            self.assertIn('counting widgets', docs)
            self.assertIn('widget-counter', docs)
            self.assertNotIn('test_private', json.dumps(data))
            self.assertEqual(data['base_revision'], group['input_revision'])
            audit = call['context_audit']
            self.assertTrue(audit['project_info']['selected'])
            self.assertLessEqual(audit['characters'], 16000)
        self.assertNotIn('counting widgets', export.read_text(encoding='utf-8'))
        self.assertEqual(case, self.fixture.case())
        self.assertEqual(validation, self.fixture.validation())
        self.assertFalse(any('README.md' in paths or 'pyproject.toml' in paths for paths in self.fixture.inventories))

        # A replay can consume the saved proposals but cannot claim a fresh document-aware call.
        replay = self.root / 'replay.json'
        argv = ['admission', '--replay', str(export), '--group', 'B2', '--image-id', 'test',
                '--artifacts', str(self.root / 'runs'), '--export', str(replay)]
        with (patch('sys.argv', argv), patch.object(admission, 'PROJECT_ROOT', self.root),
              patch.object(admission, 'load_case', return_value=(case, validation, provenance)),
              patch.object(Config, 'from_env', side_effect=AssertionError('no replay credentials')),
              patch.object(runner, 'run_tests', side_effect=self.fixture.runner),
              patch('repair.session.run_tests', side_effect=self.fixture.runner)):
            self.assertEqual(admission.main(), 0)
        replayed = json.loads(replay.read_text(encoding='utf-8'))['groups'][0]
        self.assertEqual(replayed['input_revision'], group['input_revision'])
        self.assertNotIn('project_info', replayed['rounds'][0]['context_audit'])
        self.assertNotIn('project_info', replayed['repair']['attempts'][0]['context_audit'])
        self.assertNotEqual(group['rounds'][0]['context_audit']['version'],
                            replayed['rounds'][0]['context_audit']['version'])

    def test_frozen_and_replay_runners_reject_additional_context_before_execution(self):
        for module, scope in ((runner, 'P08B frozen formal experiment'),
                              (runner_v2, 'P08B V2 frozen formal experiment'),
                              (runner, 'P08B v2 nonformal validity replay')):
            with (self.subTest(scope=scope), patch.object(module, 'run_tests', side_effect=AssertionError('no runs')),
                  self.assertRaises(ValueError)):
                module.run_experiment(self.fixture.case(), self.fixture.validation(), group='B1',
                                      client=None, image_id='test', artifact_root=self.root / 'blocked',
                                      scope=scope, project_info=(object(),))
        self.assertFalse((self.root / 'blocked').exists())

    def test_reused_repairer_clears_last_context_on_preflight_failure(self):
        agent, request = test_scoped.ScopedTests().setup_agent(self.fixture.client())
        self.assertIsNone(agent.repair(request).failure)
        self.assertIsNotNone(agent.context_audit)
        self.assertIsNotNone(agent.repair(replace(request, attempt=4)).failure)
        self.assertIsNone(agent.context_audit)
        self.assertIsNone(agent.last_completion)
        self.assertIsNone(agent.last_safe_candidate)
        self.assertEqual(len(self.fixture.prompts), 1)

    def test_coverage_reserve_and_request_digest_include_final_project_prompt(self):
        info = read_project_info(self.project)
        case = self.fixture.case()
        repo = Repository('demo', 'rev', tuple(case['sources']), tuple(case['original_tests']))
        request = GenerateInput('task', repo, Policy(), tuple(case['requirements']), tuple(case['sources'].items()))
        args = (request, request.requirements, case['target'], tuple(case['original_tests'].items()), 'system')
        base, old = build_messages(*args)
        self.assertNotIn('project_context', json.loads(base[1]['content']))
        self.assertNotIn('project_info', old)
        prompts, first = build_messages(*args, project_info=info)
        hinted, second = build_messages(*args, project_info=info,
            coverage_hint={'app.py': {'missing_lines': list(range(1, 4000))}})
        data = json.loads(hinted[1]['content'])
        self.assertTrue(data.pop('coverage_hint')['truncated'])
        self.assertEqual(data, json.loads(prompts[1]['content']))
        self.assertEqual(first['project_info'], second['project_info'])
        self.assertNotEqual(prompts[0]['content'], base[0]['content'])
        self.assertLessEqual(first['characters'], 14300)
        self.assertLessEqual(second['characters'], 16000)
        for messages, audit in ((prompts, first), (hinted, second)):
            digest = hashlib.sha256(json.dumps(messages, ensure_ascii=False).encode()).hexdigest()
            self.assertEqual(audit['prompt_sha256'], digest)
            self.assertEqual(audit['characters'], sum(len(m['content']) for m in messages))

    def test_tight_budget_records_each_omission_and_keeps_the_target_and_coverage(self):
        repo = Repository('demo', 'rev', ('app.py',))
        request = GenerateInput('t', repo, Policy(), ('f returns 8',), (('app.py', 'def f(): return 8'),))
        messages, audit = build_messages(
            request, request.requirements, ('app.py', 'f'), (), 's' * 13650,
            project_info=read_project_info(self.project),
            coverage_hint={'app.py': {'missing_lines': list(range(1, 4000))}})
        data = json.loads(messages[1]['content'])
        self.assertEqual(data['target_definition'], 'def f(): return 8')
        self.assertIn(1, data['coverage_hint']['files']['app.py']['missing_lines'])
        self.assertNotIn('project_context', data)
        self.assertLessEqual(audit['characters'], 16000)
        info = audit['project_info']
        self.assertEqual(info['status'], 'omitted')
        self.assertEqual({(row['path'], row['reason']) for row in info['omitted']},
                         {('README.md', 'prompt_budget'), ('pyproject.toml', 'prompt_budget')})
