"""Offline Pure-Zan server release regression."""
from hashlib import sha256
import errno
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'tools'))
import release_server as tool
import zan_sdk
from loopback import service_address


def sample_pe(timestamp, pe=160):
    data = bytearray(1024)
    data[:2] = b'MZ'
    struct.pack_into('<I', data, 60, pe)
    struct.pack_into('<4sHHIIIHHH', data, pe, b'PE\0\0', 0x8664, 1, timestamp, 0, 0, 240, 34, 0x20b)
    struct.pack_into('<I', data, pe + 24 + 60, 512)
    struct.pack_into('<I', data, pe + 24 + 108, 16)
    struct.pack_into('<II', data, pe + 24 + 240 + 16, 512, 512)
    data[512:] = bytes(range(256)) * 2
    return bytes(data)


SAMPLE_ELF = b'\x7fELF\x02\x01' + bytes(12) + b'\x3e\x00' + bytes(64)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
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

    def test_missing_or_empty_license(self):
        (self.root / 'NOTICE').write_text('attribution')
        with self.assertRaisesRegex(ValueError, 'missing license'):
            tool.notices(self.root, 'fixture')
        (self.root / 'LICENSE').write_text('  ')
        with self.assertRaisesRegex(ValueError, 'empty notice'):
            tool.notices(self.root, 'fixture')

    def test_occupied_udp_port(self):
        tcp, udp = MagicMock(), MagicMock()
        tcp.__enter__.return_value = tcp
        udp.__enter__.return_value = udp
        tcp.getsockname.return_value = ('127.0.0.1', 30001)
        udp.getsockname.return_value = ('127.0.0.1', 30002)
        udp.bind.side_effect = [OSError(errno.EADDRINUSE, 'busy'), None]
        with patch('loopback.socket.socket', side_effect=[tcp, udp, tcp, udp]):
            self.assertEqual(service_address(), ('127.0.0.1', 30002))
        self.assertEqual(udp.bind.call_args_list[-1].args, (('127.0.0.1', 0),))
        self.assertEqual(tcp.bind.call_args_list[-1].args, (('127.0.0.1', 30002),))
        self.assertEqual(udp.__exit__.call_count, 2)

    def test_disjoint_port_ranges_stop_after_bounded_retries(self):
        tcp, udp = MagicMock(), MagicMock()
        for sock, port in ((tcp, 30001), (udp, 40001)):
            sock.__enter__.return_value = sock
            sock.getsockname.return_value = ('127.0.0.1', port)
            def bind(address):
                if address[1]:
                    raise OSError(errno.EACCES, 'excluded')
            sock.bind.side_effect = bind
        with patch('loopback.socket.socket', side_effect=[tcp, udp] * 32):
            with self.assertRaisesRegex(RuntimeError, 'no common loopback'):
                service_address()
        for sock in (tcp, udp):
            self.assertEqual(sock.getsockname.call_count, 16)
            self.assertEqual(sock.__exit__.call_count, 32)

    def test_nested_notices_follow_package_ancestors(self):
        module = self.root / 'module'
        one, two = module / 'lib/a', module / 'lib/b'
        for path in (one, two, module / 'testdata'):
            path.mkdir(parents=True)
        (module / 'LICENSE').write_bytes(b'root')
        (module / 'lib/LICENSE').write_bytes(b'nested\r\nlicense')
        (one / 'NOTICE.txt').write_bytes(b'credit')
        (two / 'LicenseCheck.zan').write_bytes(b'code')
        (module / 'testdata/COPYING').write_bytes(b'unused')
        text, index = tool.notices(module, 'fixture', [two, one, one])
        self.assertEqual((text, index), tool.notices(module, 'fixture', [one, two]))
        self.assertEqual([entry['path'] for entry in index], ['LICENSE', 'lib/LICENSE', 'lib/a/NOTICE.txt'])
        self.assertEqual(index[1]['sha256'], sha256(b'nested\nlicense').hexdigest())
        self.assertEqual(text.count(b'nested\nlicense'), 1)
        self.assertNotIn(b'unused', text)
        self.assertNotIn(b'code', text)
        with self.assertRaisesRegex(ValueError, 'outside root'):
            tool.notices(module, 'fixture', [self.root])
        (one / 'NOTICE.txt').write_bytes(b' ')
        with self.assertRaisesRegex(ValueError, 'empty notice'):
            tool.notices(module, 'fixture', [one])
        (module / 'LICENSE').unlink()
        with self.assertRaisesRegex(ValueError, 'missing license'):
            tool.notices(module, 'fixture', [two])

    def _populate_source(self, dest):
        (dest / 'server').mkdir(parents=True, exist_ok=True)
        (dest / 'server/ServerMain.zan').write_bytes(b'class Main {}')
        (dest / 'config').mkdir(parents=True, exist_ok=True)
        (dest / 'config/server.json').write_bytes(b'{"host":"0.0.0.0","port":8765,"tlsIP":"127.0.0.1"}')
        (dest / 'VERSION').write_bytes(b'1.0.1\n')
        (dest / 'README.md').write_bytes(b'ZanDesk README')
        (dest / zan_sdk.LOCK.name).write_bytes(zan_sdk.encoded(self.lock))
        return self.lock

    def test_second_target_failure_leaves_no_partial_packages(self):
        def fake_check_output(cmd, **kwargs):
            if cmd[0] == 'git':
                return '1' * 40
            return f"zanc2 {self.lock['version']}\n"

        def fail_second(source, stage, target, lock, env, notice_meta, notice_bytes, report):
            if target == 'windows':
                (stage / 'first.zip').write_bytes(b'partial')
                return 'first'
            (source / 'VERSION').write_text('1.99')
            return original(source, stage, target, lock, env, notice_meta, notice_bytes, report)

        original = tool.build
        out = self.root / 'failure'
        with patch.object(tool, 'snapshot', side_effect=lambda rev, dest: self._populate_source(dest)), \
                patch.object(tool.subprocess, 'check_output', side_effect=fake_check_output), \
                patch.object(tool, 'build', fail_second), \
                self.assertRaisesRegex(ValueError, 'major.minor.patch'):
            tool.release(out, tool.TARGETS, self.sdk)
        self.assertEqual([p.name for p in out.iterdir()], ['status.json'])
        status = json.loads((out / 'status.json').read_bytes())
        self.assertEqual((status['result'], status['target'], status['step']), ('failed', 'linux', 'version'))
        self.assertNotIn(str(self.root), str(status))

    def test_repeatable_pure_zan_server_packaging(self):
        stamp = [100]

        def fake_check_output(cmd, **kwargs):
            if cmd[0] == 'git':
                return 'a' * 40
            return f"zanc2 {self.lock['version']}\n"

        def fake_run(cmd, **kwargs):
            out_idx = cmd.index('-o') + 1
            target_idx = cmd.index('--target') + 1
            self.assertIn('--link-mode', cmd)
            self.assertIn('static', cmd)
            out_path = Path(cmd[out_idx])
            if cmd[target_idx] == 'win-x64':
                stamp[0] += 37
                out_path.write_bytes(sample_pe(stamp[0]))
            else:
                out_path.write_bytes(SAMPLE_ELF)

        one, two = self.root / 'first', self.root / 'different-path'
        with patch.object(tool, 'snapshot', side_effect=lambda rev, dest: self._populate_source(dest)), \
                patch.object(tool.subprocess, 'check_output', side_effect=fake_check_output), \
                patch.object(tool.subprocess, 'run', side_effect=fake_run):
            for out in (one, two):
                tool.release(out, tool.TARGETS, self.sdk)
            with self.assertRaises(FileExistsError):
                tool.release(one, tool.TARGETS, self.sdk)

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
                self.assertEqual(info['sdk'], self.lock)
                program = tool.TARGETS[target]
                self.assertCountEqual(archive.namelist(), [program, 'config/app.json', 'VERSION',
                                      'README.md', 'DEPENDENCIES.json', 'THIRD-PARTY-NOTICES.txt'])
                self.assertEqual(archive.getinfo(program).external_attr >> 16, 0o100755)
                text = archive.read('THIRD-PARTY-NOTICES.txt')
                self.assertEqual(sha256(text).hexdigest(), info['noticesSHA256'])
                self.assertIn(b'example notice', text)
        self.assertEqual(platforms, set(tool.TARGETS))


if __name__ == '__main__':
    unittest.main(verbosity=2)
