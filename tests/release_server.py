"""Offline release regression. Exercise only the native server on loopback."""
from hashlib import sha256
import errno
import json
import os
from pathlib import Path
import re
import subprocess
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
from go_toolchain import select_go
from loopback import service_address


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
        (two / 'LicenseCheck.go').write_bytes(b'code')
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

    def test_offline_toolchain_selection(self):
        version = self.root / '.go-version'
        env = dict(GOFLAGS='unlocked', GOTOOLCHAIN='auto', GOSUMDB='unlocked', GOEXPERIMENT='unlocked',
                   GOROOT='unlocked', GOCACHEPROG='unlocked', GOOS='unlocked', GOARCH='unlocked')
        with patch('go_toolchain.subprocess.check_output', return_value='go1.26.8\n') as cmd:
            for invalid in ('1.26', '1.26.8+auto', 'go1.26.8', '1.26.8rc1'):
                version.write_text(invalid)
                with self.assertRaisesRegex(ValueError, 'major.minor.patch'):
                    select_go(self.root, env)
            cmd.assert_not_called()
            version.write_text('1.26.8\n')
            self.assertEqual(select_go(self.root, env), 'go1.26.8')
            self.assertEqual(env['GOTOOLCHAIN'], 'go1.26.8')
            self.assertEqual(env['GOPROXY'], 'off')
            self.assertTrue(env['GOSUMDB'].startswith('sum.golang.org file:///'))
            self.assertNotIn('unlocked', env.values())
            cmd.return_value = 'go1.26.0'
            with self.assertRaisesRegex(ValueError, 'expected go1.26.8, got go1.26.0'):
                select_go(self.root, env)
            cmd.side_effect = subprocess.CalledProcessError(1, ['go'])
            with self.assertRaisesRegex(ValueError, 'locally'):
                select_go(self.root, env)

    def test_vendor_version_and_license_required(self):
        manifest = self.root / 'src/vendor/modules.txt'
        manifest.parent.mkdir(parents=True)
        manifest.write_text('# example.net/base v1.2.3\n## explicit\nexample.net/base/a\n'
                            '# example.net/other v3.0.0\nexample.net/other\n')
        entries = ['vendor/example.net/base/a', 'net/http']
        files = [{'path': 'src/vendor/example.net/base/LICENSE'}]
        self.assertEqual(tool.vendored_modules(self.root, entries, files),
                         [dict(path='example.net/base', version='v1.2.3', packages=['example.net/base/a'])])
        with self.assertRaisesRegex(ValueError, 'missing vendor license'):
            tool.vendored_modules(self.root, entries, [])
        with self.assertRaisesRegex(ValueError, 'missing Go vendor entry'):
            tool.vendored_modules(self.root, entries + ['vendor/missing'], files)
        manifest.write_text('# example.net/other v3.0.0\nexample.net/base/a\n')
        with self.assertRaisesRegex(ValueError, 'invalid Go vendor entry'):
            tool.vendored_modules(self.root, entries, files)

    def test_second_target_failure(self):
        def fail_second(source, stage, target, report):
            if target == 'windows':
                (stage / 'first.zip').write_bytes(b'partial')
                return 'first'
            (source / '.go-version').write_text('1.99')
            return original(source, stage, target, report)

        original = tool.build
        out = self.root / 'failure'
        with patch.object(tool, 'build', fail_second), self.assertRaisesRegex(ValueError, 'major.minor.patch'):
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
                self.assertEqual(info['goPackages'], sorted(set(info['goPackages'])))
                self.assertIn('net/http', info['goPackages'])
                self.assertCountEqual([p for p in info['goPackages'] if p.startswith('vendor/')],
                                      ['vendor/' + p for m in info['goVendor'] for p in m['packages']])
                self.assertIn('src/vendor/golang.org/x/net/LICENSE', {f['path'] for f in info['noticeFiles']})
                headers = list(re.finditer(rb'^=== (.+) / (.+) ===\n', text, re.M))
                self.assertEqual(len(headers), len(info['noticeFiles']))
                for i, (header, item) in enumerate(zip(headers, info['noticeFiles'])):
                    self.assertEqual(header.groups(), (item['owner'].encode(), item['path'].encode()))
                    end = headers[i+1].start() if i+1 < len(headers) else len(text)
                    separator = 2 if i+1 < len(headers) and headers[i+1][1] != header[1] else 1
                    self.assertEqual(sha256(text[header.end():end-separator]).hexdigest(), item['sha256'])
                for module in info['modules']:
                    self.assertIn(f"{module['path']} {module['version']} / ".encode(), text)
                    self.assertTrue(module['packages'])
                    self.assertEqual(module['packages'], sorted(set(module['packages'])))
                    for name in module['packages']:
                        self.assertTrue(name == module['path'] or name.startswith(module['path'] + '/'))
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
