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
import android_client
import linux_client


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

    def test_linux_link_inputs(self):
        lines = ['# zan-runtime-v1 x86_64-unknown-linux-gnu cpu=x86-64 features=']
        for name in linux_client.OBJECTS:
            data = name.encode()
            (self.root / name).write_bytes(data)
            lines.append(f'{sha256(data).hexdigest()}  {name}')
        manifest = self.root / 'zan-runtime.sha256'
        manifest.write_text('\n'.join(lines))
        linux_client.verify_runtime(self.root)
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            manifest.write_text('\n'.join(lines + [lines[1]]))
            linux_client.verify_runtime(self.root)
        with self.assertRaisesRegex(ValueError, 'x86_64'):
            manifest.write_text('\n'.join(lines).replace('x86_64', 'aarch64'))
            linux_client.verify_runtime(self.root)
        manifest.write_text('\n'.join(lines))
        (self.root / linux_client.OBJECTS[0]).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            linux_client.verify_runtime(self.root)

    def test_android_manifest(self):
        badging = ("package: name='dev.zan.zandesk' versionCode='1000001' versionName='1.0.1' compileSdkVersion='35'\n"
                   "sdkVersion:'28'\ntargetSdkVersion:'35'\napplication-label:'ZanDesk'\nnative-code: 'arm64-v8a'")
        permissions = "package: dev.zan.zandesk\nuses-permission: name='android.permission.INTERNET'\n"
        xml = ('A: android:allowBackup(0x01010280)=(type 0x12)0x0\n'
               'A: android:usesCleartextTraffic(0x010104ec)=(type 0x12)0x0\n')
        android_client.check_manifest(badging, permissions, xml, 'arm64-v8a', '1.0.1')
        for args in ((badging, permissions, xml, 'x86_64', '1.0.1'),
                     (badging, permissions, xml, 'arm64-v8a', '1.0.2'),
                     (badging, permissions + "uses-permission: name='android.permission.CAMERA'",
                      xml, 'arm64-v8a', '1.0.1'),
                     (badging, permissions, xml.replace('0x0\n', '0xffffffff\n'), 'arm64-v8a', '1.0.1')):
            with self.assertRaises(ValueError):
                android_client.check_manifest(*args)

    def test_android_ephemeral_identity(self):
        with patch.dict('os.environ', {'ZAN_ANDROID_SIGNING_KEY': 'external',
                                       'ZAN_ANDROID_KEYSTORE': 'external', 'JAVA_HOME': str(self.root),
                                       'ANDROID_HOME': str(self.root), 'JAVA_TOOL_OPTIONS': 'external'}):
            env = release_client.environment(self.sdk, self.root)
        with patch.object(android_client, 'check_tools'), patch.object(android_client, 'ZipFile'), \
                patch.object(android_client.subprocess, 'check_output', return_value=b''):
            android_client.prepare(self.root, env, {'buildTools': '36.1.0', 'platform': 'android-35'},
                                   '1' * 40, self.root)
        self.assertNotIn('external', env.values())
        self.assertEqual(Path(env['ZAN_ANDROID_SIGNING_KEY']).parent, self.root)
        self.assertNotIn('ZAN_ANDROID_KEYSTORE', env)


if __name__ == '__main__':
    unittest.main(verbosity=2)
