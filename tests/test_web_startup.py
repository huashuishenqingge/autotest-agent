"""Local-only startup checks. No network model access or real Docker required."""
from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

from models.adapter import Config
from web import server

IMAGE = 'sha256:' + 'a' * 64


class StartupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / 'data'
        self.err = io.StringIO()
        self.out = io.StringIO()
        self.start_patch(patch.dict(os.environ))
        for name in ('USTC_LLM_API_KEY', 'USTC_LLM_BASE_URL', 'USTC_LLM_MODEL'):
            os.environ.pop(name, None)
        self.start_patch(patch.object(server, 'PROJECT_ROOT', self.root))
        self.verify = self.start_patch(patch('web.projects.verify_image'))
        self.http = self.start_patch(patch('models.adapter.urlopen', side_effect=AssertionError('network')))
        self.serve = self.start_patch(patch.object(server.LocalHTTPServer, 'serve_forever'))

    def start_patch(self, item):
        self.addCleanup(item.stop)
        return item.start()

    def launch(self, *args, port=0):
        with patch.object(sys, 'argv', ['server', '--port', str(port), *args]), \
                redirect_stdout(self.out), redirect_stderr(self.err):
            server.main()

    def live(self, *args):
        self.launch('--enable-real', '--image-id', IMAGE, '--data', str(self.data), *args)

    def reject(self, *args):
        with self.assertRaises(SystemExit) as exc:
            self.live(*args)
        self.assertEqual(exc.exception.code, 2)
        self.assertFalse((self.data / 'tasks.sqlite3').exists())
        self.serve.assert_not_called()
        self.http.assert_not_called()
        self.assertNotIn('sensitive-value', self.err.getvalue() + self.out.getvalue())

    def test_missing_key_refuses_both_modes_before_opening_store(self):
        for args in [(), ('--enable-projects',)]:
            with self.subTest(args=args):
                self.reject('--model', 'local', *args)
                self.assertIn('USTC_LLM_API_KEY', self.err.getvalue())
        self.verify.assert_not_called()

    def test_missing_or_placeholder_model_rejected(self):
        os.environ['USTC_LLM_API_KEY'] = 'sensitive-value'
        for model in ['', 'replace-with-authorized-deepseek-model-id']:
            os.environ['USTC_LLM_MODEL'] = model
            self.reject()
        self.assertIn('USTC_LLM_MODEL', self.err.getvalue())

    def test_malformed_file_or_url_does_not_leak_config(self):
        env = self.root / '.env'
        env.write_text('oops-sensitive-value', encoding='utf-8')
        self.reject()
        env.write_text('USTC_LLM_API_KEY=sensitive-value\nUSTC_LLM_BASE_URL=https://example.org:wrong', encoding='utf-8')
        self.reject('--model', 'ok')

    def test_model_override_precedes_validation_and_does_not_mutate_env(self):
        path = self.root / '.env'
        path.write_text('USTC_LLM_API_KEY=sensitive-value\n', encoding='utf-8')
        self.assertEqual(Config.from_env(path, model='explicit').model, 'explicit')
        self.assertNotIn('USTC_LLM_MODEL', os.environ)
        os.environ['USTC_LLM_MODEL'] = 'fallback'
        self.assertEqual(Config.from_env(path, model='explicit').model, 'explicit')
        self.assertEqual(Config.from_env(path).model, 'fallback')
        with self.assertRaises(ValueError):
            Config.from_env(path, model=' ')

    def test_real_mode_checks_image_even_without_projects(self):
        os.environ['USTC_LLM_API_KEY'] = 'sensitive-value'
        self.verify.side_effect = server.projects.ImageUnavailable('Docker unavailable')
        self.reject('--model', 'local')
        self.verify.assert_called_once_with(IMAGE)
        self.assertIn('Docker', self.err.getvalue())

    def test_cli_model_and_key_only_start_without_contacting_provider(self):
        os.environ['USTC_LLM_API_KEY'] = 'sensitive-value'
        self.live('--model', 'local')
        self.verify.assert_called_once_with(IMAGE)
        self.serve.assert_called_once()
        self.http.assert_not_called()
        self.assertIn('mode=real', self.out.getvalue())

    def test_replay_opens_only_own_listener_if_preferred_port_busy(self):
        with socket.socket() as busy, patch('webbrowser.open_new_tab', return_value=True) as browser:
            busy.bind(('127.0.0.1', 0))
            busy.listen()
            port = busy.getsockname()[1]
            self.launch('--evidence', '--open-browser', port=port)
            browser.assert_called_once()
            address = browser.call_args.args[0]
            self.assertRegex(address, r'^http://127\.0\.0\.1:[1-9]\d*/$')
            self.assertNotEqual(address, f'http://127.0.0.1:{port}/')
            self.assertIn(address.rstrip('/')+'  mode=evidence', self.out.getvalue())
        self.verify.assert_not_called()
        self.http.assert_not_called()
        self.assertFalse((self.root / 'artifacts').exists())

    def test_both_images_checked_before_project_service_starts(self):
        os.environ['USTC_LLM_API_KEY'] = 'sensitive-value'
        self.verify.side_effect = [None, server.projects.ImageUnavailable('missing project image')]
        with patch('web.projects.load_inputs') as inputs:
            self.reject('--enable-projects', '--model', 'local')
        self.assertEqual([c.args[0] for c in self.verify.call_args_list], [IMAGE, server.projects.IMAGE])
        inputs.assert_not_called()

    def test_open_browser_cannot_enable_submission(self):
        with patch('webbrowser.open_new_tab') as browser:
            self.reject('--open-browser')
        browser.assert_not_called()

    def test_replay_prints_address_if_browser_is_unavailable(self):
        with patch('webbrowser.open_new_tab', side_effect=OSError()), \
                patch.object(Config, 'from_env', side_effect=AssertionError('read credentials')):
            self.launch('--evidence', '--open-browser')
        self.serve.assert_called_once()
        self.assertIn('手动打开', self.out.getvalue())
        self.verify.assert_not_called()

    def test_demo_has_no_model_or_image_preflight(self):
        with patch.object(Config, 'from_env', side_effect=AssertionError('read credentials')):
            self.launch('--data', str(self.data))
        self.verify.assert_not_called()
        self.serve.assert_called_once()
