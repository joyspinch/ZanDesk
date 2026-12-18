"""Test SDK drift and release isolation without requiring a real Zan installation."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import release_client
import zan_sdk


class ClientReleaseTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.sdk = self.root / 'sdk'
        for group in (*zan_sdk.SDK_SOURCE, 'build/mingw', 'packages/Example'):
            path = self.sdk / group
            if group not in ('VERSION', 'LICENSE'):
                path /= 'sample'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'1.0.0')
        for name in zan_sdk.TOOLS:
            (self.sdk / 'build' / name).write_bytes(b'fixture')
        (self.sdk / 'packages/Example/zan.pkg').write_text(
            'name = "Example"\nversion = "1.0.0"\nlicense = "MIT"\n')
        (self.sdk / 'packages/Example/LICENSE').write_bytes(b'example notice')
        self.lock = zan_sdk.identity(self.sdk, '0' * 40)

    def test_input_drift(self):
        zan_sdk.verify(self.sdk, self.lock)
        for item in ('build/zanc2.exe', 'build/LLVM-C.dll', 'src/runtime/sample', 'packages/Example/LICENSE'):
            path = self.sdk / item
            original = path.read_bytes()
            path.write_bytes(original[::-1])
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                zan_sdk.verify(self.sdk, self.lock)
            path.write_bytes(original)
        (self.sdk / 'packages/Example/extra.zan').write_bytes(b'')
        with self.assertRaisesRegex(ValueError, 'packages'):
            zan_sdk.verify(self.sdk, self.lock)
        (self.sdk / 'build/llvm-ar.exe').unlink()
        with self.assertRaisesRegex(ValueError, 'llvm-ar'):
            zan_sdk.verify(self.sdk, self.lock)

    def test_failed_lock_never_runs_compiler_or_replaces_previous_run(self):
        out = self.root / 'run'
        (self.sdk / 'build/zanc2.exe').write_bytes(b'changed')
        with patch.object(release_client, 'snapshot', return_value=self.lock), \
                patch.object(release_client.subprocess, 'check_output', return_value='1' * 40) as command:
            with self.assertRaisesRegex(ValueError, 'mismatch'):
                release_client.run(out, self.sdk, 'windows')
            self.assertEqual(command.call_count, 1)
            self.assertEqual(command.call_args.args[0][0], 'git')
        self.assertEqual([p.name for p in out.iterdir()], ['status.json'])
        data = (out / 'status.json').read_bytes()
        self.assertEqual(json.loads(data)['step'], 'verify-sdk')
        self.assertNotIn(str(self.root).encode(), data)
        with self.assertRaises(FileExistsError):
            release_client.run(out, self.sdk, 'windows')
        self.assertEqual((out / 'status.json').read_bytes(), data)

    def test_notices_and_overrides(self):
        release_client.notices(self.sdk, self.lock, self.root, '1' * 40)
        inventory = json.loads((self.root / 'DEPENDENCIES.json').read_bytes())
        text = (self.root / 'THIRD-PARTY-NOTICES.txt').read_bytes()
        self.assertEqual(inventory['noticesSHA256'], sha256(text).hexdigest())
        self.assertIn(b'example notice', text)
        (self.sdk / 'packages/Example/LICENSE').write_bytes(b'')
        with self.assertRaisesRegex(ValueError, 'empty'):
            release_client.notices(self.sdk, self.lock, self.root, '1' * 40)
        with patch.dict('os.environ', {'ZAN_RUNTIME_OBJ': 'unlocked', 'ZANC': 'unlocked',
                                       'LLVM_ROOT': 'unlocked', 'ZAN_RUNTIME_CACHE_DIR': 'unlocked'}):
            env = release_client.environment(self.sdk, self.root)
        self.assertNotIn('unlocked', env.values())
        self.assertEqual(env['GOPROXY'], 'off')


if __name__ == '__main__':
    unittest.main(verbosity=2)
