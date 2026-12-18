"""Offline release regression. Exercise only the native server on loopback."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'tools'))
import release_server as tool


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_missing_or_empty_license(self):
        (self.root / 'NOTICE').write_text('attribution')
        with self.assertRaisesRegex(ValueError, 'missing license'):
            tool.notices(self.root, 'fixture')
        (self.root / 'LICENSE').write_text('  ')
        with self.assertRaisesRegex(ValueError, 'empty notice'):
            tool.notices(self.root, 'fixture')

    def test_second_target_failure(self):
        def fail_second(source, stage, target, report):
            if target == 'windows':
                (stage / 'first.zip').write_bytes(b'partial')
                return 'first'
            (source / '.go-version').write_text('0.0.0')
            return original(source, stage, target, report)

        original = tool.build
        out = self.root / 'failure'
        with patch.object(tool, 'build', fail_second), self.assertRaisesRegex(ValueError, 'expected go0.0.0'):
            tool.release(out, tool.TARGETS)
        self.assertEqual([p.name for p in out.iterdir()], ['status.json'])
        status = json.loads((out / 'status.json').read_bytes())
        self.assertEqual((status['result'], status['target'], status['step']), ('failed', 'linux', 'toolchain'))
        self.assertNotIn(str(self.root), str(status))

    def test_repeat_build_and_native_monitor(self):
        one, two = self.root / 'first', self.root / 'different-path'
        for out in (one, two):
            tool.release(out, tool.TARGETS)
        with self.assertRaises(FileExistsError):
            tool.release(one, tool.TARGETS)
        checks = (one / 'packages/SHA256SUMS').read_bytes()
        self.assertEqual(checks, (two / 'packages/SHA256SUMS').read_bytes())
        status = json.loads((one / 'status.json').read_bytes())
        self.assertEqual(status['result'], 'passed')
        self.assertEqual(len(checks.splitlines()), 2)
        platforms = set()
        for line in checks.decode().splitlines():
            digest, name = line.split()
            for out in (one, two):
                self.assertEqual(sha256((out / 'packages' / name).read_bytes()).hexdigest(), digest)
            with ZipFile(one / 'packages' / name) as archive:
                info = json.loads(archive.read('DEPENDENCIES.json'))
                target, arch = info['target'].split('/')
                platforms.add(target)
                self.assertEqual(arch, 'amd64')
                self.assertEqual(info['revision'], status['revision'])
                self.assertEqual(info['version'], archive.read('VERSION').decode().strip())
                self.assertEqual(info['go'], status['go'])
                program = tool.TARGETS[target]
                self.assertCountEqual(archive.namelist(), [program, 'config/app.json', 'VERSION',
                                      'README.md', 'DEPENDENCIES.json', 'THIRD-PARTY-NOTICES.txt'])
                self.assertEqual(archive.getinfo(program).external_attr >> 16, 0o100755)
                text = archive.read('THIRD-PARTY-NOTICES.txt')
                self.assertEqual(sha256(text).hexdigest(), info['noticesSHA256'])
                self.assertIn(f"{info['go']} / LICENSE".encode(), text)
                for module in info['modules']:
                    self.assertIn(f"{module['path']} {module['version']} / ".encode(), text)
                self.assertIn('modernc.org/sqlite', {m['path'] for m in info['modules']})
                if target == ('windows' if os.name == 'nt' else 'linux'):
                    exe = Path(archive.extract(program, self.root))
                    exe.chmod(0o755)
                    subprocess.run([sys.executable, '-I', 'tests/monitor.py', str(exe)], cwd=ROOT, check=True)
                    if os.getenv('ZANDESK_TEST_ROLLBACK') == '1':
                        subprocess.run([sys.executable, '-I', 'tests/server_rollback.py', str(exe)],
                                       cwd=ROOT, check=True)
        self.assertEqual(platforms, set(tool.TARGETS))


if __name__ == '__main__':
    unittest.main(verbosity=2)
