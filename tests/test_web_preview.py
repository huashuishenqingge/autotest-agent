"""D6-04. Memory-only ZIP inventory, including malformed and untrusted inputs."""
import io
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from web import preview


def archive(entries, codec=zipfile.ZIP_STORED):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=codec) as z:
        for name, content in entries:
            z.writestr(name, content)
    return buffer.getvalue()


class PreviewTests(unittest.TestCase):
    def test_local_worker_indexes_without_import_or_source_disclosure(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d)/'executed'
            source = (f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
                      "class Cup:\n    async def fill(self, secret='SENSITIVE'):\n        return secret\n"
                      "def drink():\n    return 2\n")
            raw = archive([('demo/', ''), ('demo/src/cup.py', source), ('demo/test_cup.py', 'def test_ok(): pass'),
                           ('demo/tests/other.py', 'pass'), ('demo/tool_test.py', ''),
                           ('demo/README.md', 'SENSITIVE'), ('demo/.venv/skipped.py', ''),
                           ('demo/venv/dependency.py', ''), ('demo/conftest.py', ''), ('demo/setup.py', '')],
                          zipfile.ZIP_DEFLATED)
            result = preview.preview_zip(raw)
            self.assertFalse(marker.exists())
            self.assertEqual(list(Path(d).iterdir()), [])
        self.assertEqual(result['schema'], 'p08d6-preview-v1')
        self.assertNotRegex(json.dumps(result), 'SENSITIVE|executed|README|venv|setup.py|test_ok\\(')
        self.assertEqual(result['ignored'], 5)
        self.assertEqual(len(result['modules']), 4)
        self.assertEqual([m['kind'] for m in result['modules']], ['source', 'test', 'test', 'test'])
        self.assertEqual(result['modules'][0]['functions'],
                         [{'name': 'Cup.fill', 'line': 4, 'end_line': 5, 'async': True},
                          {'name': 'drink', 'line': 6, 'end_line': 7, 'async': False}])
        self.assertEqual(result['issues'], [])
        self.assertNotIn('task_id', result)

    def test_module_errors_are_local_and_dont_echo_lines(self):
        raw = archive([('root/算法.py', '\ufeffdef 加法(): pass'), ('bad.py', 'bad SECRET value'),
                       ('broken.py', b'\xffSECRET'), ('huge.py', b'#' * (256*1024+1))])
        result = preview.inspect_zip(raw)
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertEqual(result['modules'][0]['functions'][0]['name'], '加法')
        self.assertEqual({i['reason'] for i in result['issues']}, {'syntax', 'encoding', 'size'})

    def test_static_preview_accepts_large_real_world_modules_without_raising_execution_limit(self):
        from workflow.state import Policy
        text = b'def f(): pass\n#'
        raw = archive([('core.py', text + b'x' * (256*1024 - len(text)))])
        result = preview.inspect_zip(raw)
        self.assertFalse(result['issues'])
        self.assertEqual(result['modules'][0]['functions'][0]['name'], 'f')
        self.assertEqual(Policy().max_file_bytes, 100000)

    def test_forbid_unsafe_or_ambiguous_paths_even_in_ignored_files(self):
        for name in ('../tool.py', '/root.py', r'D:\repo\fn.py', 'a//b.py', 'dir/./f.py',
                     'COM1.py', 'a/.env', 'x/.git/config', 'a/\u202ef.py', 'x:' + 'a.py',
                     'z'*260 + '.py', 'x/../ignored.txt', 'a\nb.py', 'a./file.py'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                preview.inspect_zip(archive([('ok.py', 'pass'), (name, '')]))
        # Windows normalizes backslashes on write. Set both stored filenames explicitly.
        with self.assertRaises(ValueError):
            preview.inspect_zip(archive([('a/bad.py', '')]).replace(b'a/bad.py', b'a\\bad.py'))

    def test_reject_links_devices_and_directory_conflicts(self):
        for kind in (stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR, stat.S_IFDIR):
            info = zipfile.ZipInfo('escape.py')
            info.create_system = 3
            info.external_attr = (kind | 0o777) << 16
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                preview.inspect_zip(archive([(info, '../target')]))
        for a, b in [('demo.py', 'DEMO.py'), ('x', 'x/sub.py'), ('X/sub.py', 'x'),
                     ('file.py/', 'file.py'), ('é.py', 'e\u0301.py')]:
            with self.subTest(a=a, b=b), self.assertRaises(ValueError):
                preview.inspect_zip(archive([(a, ''), (b, '')]))

    def test_reject_encrypted_truncated_bad_crc_and_dynamic_codecs(self):
        good = archive([('ok.py', b'#src')])
        encrypted = bytearray(good)
        encrypted[encrypted.index(b'PK\x01\x02')+8] |= 1
        for raw in (b'', b'not zip', good[:-5], good.replace(b'#src', b'#SRC'), bytes(encrypted),
                    good.replace(b'ok.py', b'o\0.py'), archive([('ok.py', '')], zipfile.ZIP_BZIP2)):
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                preview.inspect_zip(raw)

    def test_enforce_all_budgets_including_non_python_members(self):
        cases = [
            archive([('x.py', 'pass'), ('data', b'.' * (preview.MAX_MEMBER+1))]),
            archive([(f's{i}.py', '') for i in range(preview.MAX_ENTRIES+1)]),
            archive([('x.py', b' '*90000)], zipfile.ZIP_DEFLATED),
            archive([('x.py', 'def x(): pass\n' * (preview.MAX_FUNCTIONS+1))]),
            archive([('picture.jpg', 'example')]),
        ]
        for raw in cases:
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                preview.inspect_zip(raw)
        with patch.object(preview, 'MAX_EXPANDED', 9), self.assertRaises(ValueError):
            preview.inspect_zip(archive([('a.py', 'a=123'), ('b.txt', 'b=456')]))
        with patch('web.preview.subprocess.run') as run, self.assertRaises(ValueError):
            preview.preview_zip(b'a' * (preview.MAX_UPLOAD+1))
        run.assert_not_called()

    def test_worker_timeout_capacity_and_invalid_output_are_generic(self):
        raw = archive([('hello.py', 'pass')])
        with patch('web.preview.subprocess.run', side_effect=subprocess.TimeoutExpired('private', 1)) as run:
            with self.assertRaises(ValueError) as raised:
                preview.preview_zip(raw)
            self.assertNotIn('private', str(raised.exception))
            self.assertNotIn('USTC_LLM_API_KEY', run.call_args.kwargs['env'])
            self.assertIn('-I', run.call_args.args[0])
        with patch('web.preview.subprocess.run', return_value=subprocess.CompletedProcess([], 1, b'private')):
            with self.assertRaises(ValueError):
                preview.preview_zip(raw)
        with preview.SLOTS, preview.SLOTS, self.assertRaises(ValueError):
            preview.preview_zip(raw)

    def test_child_errors_are_readable_without_echoing_private_paths(self):
        with self.assertRaises(ValueError) as raised:
            preview.preview_zip(archive([('../secret.py', 'pass')]))
        self.assertNotIn('secret', str(raised.exception))
        self.assertIn('路径', str(raised.exception))
