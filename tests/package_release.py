"""Offline matrix packaging, rollback and failure isolation with synthetic payloads."""
import json
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import package_release as bundle


ASSETS = b'client-defaults.json desk-window.html assistance.svg desk-logo.png desk-version.txt'
REV = '1' * 40
VERSION = '1.0.1'
WINDOWS = b'MZ' + bytes(58) + (64).to_bytes(4, 'little') + b'PE\0\0\x64\x86' + bytes(18) + b'\x0b\x02'
LINUX = b'\x7fELF\x02\x01' + bytes(12) + b'\x3e\x00'


def platform_files():
    for name, (abi, cpu) in bundle.ANDROID.items():
        apk = {f'lib/{abi}/libmain.so': b'\x7fELF\x02\x01' + bytes(12) + cpu.to_bytes(2, 'little') + ASSETS,
               'classes.dex': b'dex', 'AndroidManifest.xml': b'manifest', 'resources.arsc': b'resources'}
        for density in ('mdpi', 'hdpi', 'xhdpi', 'xxhdpi', 'xxxhdpi'):
            apk[f'res/mipmap-{density}-v4/ic_launcher.png'] = b'icon'
        yield name, bundle.archive(apk)
    for name, cpu in bundle.APPLE.items():
        binary = b'\xcf\xfa\xed\xfe' + bytes([cpu, 0, 0, 1]) + ASSETS
        if name.endswith('.ipa'):
            folder = 'Payload/ZanDesk.app/'
            entries = {'ZanDesk': binary, 'PkgInfo': b'info', 'AppIcon.png': b'icon',
                       'AppIcon83.5x83.5@2x~ipad.png': b'icon'}
            for suffix, sizes in (('@2x', (20, 29, 40, 60)), ('@3x', (20, 29, 40, 60)),
                                  ('~ipad', (20, 29, 40, 76)), ('@2x~ipad', (20, 29, 40, 76))):
                for size in sizes:
                    entries[f'AppIcon{size}x{size}{suffix}.png'] = b'icon'
        else:
            folder = 'ZanDesk.app/Contents/'
            entries = {'MacOS/ZanDesk': binary, 'Resources/ZanDesk.icns': b'icon'}
        entries['Info.plist'] = plistlib.dumps(dict(CFBundleIdentifier='dev.zan.zandesk',
                                                    CFBundleShortVersionString=VERSION, CFBundleVersion=VERSION))
        yield name, bundle.archive({folder + key: data for key, data in entries.items()})


def write_inputs(base, contents):
    base.mkdir(parents=True, exist_ok=True)
    for name, data in contents.items():
        (base / name).write_bytes(data)
    (base / 'SHA256SUMS').write_bytes(bundle.sums(contents))


class OfflineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.matrix = self.root / 'matrix'
        self.inputs = self.matrix / 'client/artifacts'
        sdk = {'version': 'test'}
        common = {'VERSION': b'1.0.1\n', 'README.md': b'readme'}
        self.source = {**common, 'config/app.json': b'{"host":"127.0.0.1","port":7000}',
                       'config/server.json': b'{"host":"0.0.0.0","port":7000,"tlsIP":"127.0.0.1"}',
                       'zan-sdk.lock.json': bundle.encode(sdk), 'platforms.lock.json': b'{}',
                       '.go-version': b'1.25.1', 'accounts/go.sum': b'fixture v1 h1:abc\n'}
        source = patch.object(bundle, 'source_files', return_value=self.source)
        source.start()
        self.addCleanup(source.stop)
        notice = b'example'
        info = dict(revision=REV, noticesSHA256=bundle.digest(notice))
        self.clients = {'ZanDesk.exe': WINDOWS + ASSETS, 'ZanDesk': LINUX + ASSETS,
                        **dict(platform_files()), 'platforms.lock.json': b'{}', 'zan-runtime.sha256': b'runtime',
                        bundle.DEPS: bundle.encode(dict(info, sdk=sdk, availablePackages=['test'])),
                        bundle.NOTICES: notice}
        write_inputs(self.inputs, self.clients)
        client = dict(revision=REV, result='passed', target='all', sdkSHA256=bundle.digest(bundle.encode(sdk)))
        (self.matrix / 'client/status.json').write_bytes(bundle.encode(client))
        servers = {}
        for target, name in [('linux', 'ZanDeskServer'), ('windows', 'ZanDeskServer.exe')]:
            deps = dict(info, version=VERSION, target=target + '/amd64', go='go1.25.1',
                        modules=[dict(path='fixture', version='v1', sum='h1:abc')])
            servers[f'ZanDeskServer-{VERSION}-{REV[:12]}-{target}-amd64.zip'] = bundle.archive(
                {**common, name: WINDOWS if target == 'windows' else LINUX,
                 bundle.DEPS: bundle.encode(deps), bundle.NOTICES: notice,
                 'config/app.json': self.source['config/server.json']}, {name})
        write_inputs(self.matrix / 'server/packages', servers)
        report = dict(revision=REV, result='passed', targets=['windows', 'linux'], go='go1.25.1')
        (self.matrix / 'server/status.json').write_bytes(bundle.encode(report))

    def test_repeatable_and_offline_restore(self):
        first = self.root / 'first'
        sha = bundle.release(self.matrix, first)
        archive = first / 'packages' / bundle.FULL
        (self.inputs / 'ZanDesk.apk').touch()
        self.assertEqual(bundle.release(self.matrix, self.root / 'second'), sha)
        with self.assertRaises(FileExistsError):
            bundle.release(self.matrix, first)
        with patch.object(bundle, 'source_files', side_effect=AssertionError('must work offline')):
            restored = self.root / 'restore'
            self.assertEqual(bundle.release(archive, restored, sha), sha)
        for original in (first / 'packages').iterdir():
            self.assertEqual((restored / 'packages' / original.name).read_bytes(), original.read_bytes())
        with ZipFile(first / 'packages/ZanDesk-linux-x64.zip') as z:
            for name in ['ZanDesk', 'ZanDesk.sh']:
                self.assertEqual(z.getinfo(name).external_attr >> 16, 0o100755)
            self.assertNotIn(b'\r', z.read('ZanDesk.sh'))

    def test_corrupt_inputs_and_wrong_revision(self):
        out = self.root / 'bad'
        (self.inputs / 'ZanDesk.apk').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            bundle.release(self.matrix, out)
        self.assertEqual([p.name for p in out.iterdir()], ['status.json'])
        self.assertEqual(json.loads((out / 'status.json').read_bytes())['result'], 'failed')
        status = self.matrix / 'server/status.json'
        original = json.loads(status.read_bytes())
        for change in (dict(revision='2' * 40), dict(targets=['linux']), dict(result='failed')):
            status.write_bytes(bundle.encode({**original, **change}))
            with self.assertRaisesRegex(ValueError, 'one commit'):
                bundle.assemble(self.matrix)

    def test_wrong_architecture_and_unexpected_files(self):
        self.clients['ZanDesk'] = LINUX[:18] + b'\xb7\x00' + ASSETS
        write_inputs(self.inputs, self.clients)
        with self.assertRaisesRegex(ValueError, 'Linux amd64'):
            bundle.assemble(self.matrix)
        self.clients['ZanDesk'] = LINUX + ASSETS
        self.clients['ZanDesk.apk'] = self.clients['ZanDesk-x64.apk']
        write_inputs(self.inputs, self.clients)
        with self.assertRaisesRegex(ValueError, 'archive entries'):
            bundle.assemble(self.matrix)
        (self.inputs / 'unexpected.txt').write_bytes(b'fixture')
        with self.assertRaisesRegex(ValueError, 'unexpected build files'):
            bundle.assemble(self.matrix)

    def test_metadata_and_config(self):
        path = self.matrix / 'client/status.json'
        status = json.loads(path.read_bytes())
        path.write_bytes(bundle.encode(dict(status, go='go1.26.8')))
        with self.assertRaisesRegex(ValueError, 'toolchain'):
            bundle.assemble(self.matrix)
        path.write_bytes(bundle.encode(status))
        self.clients['platforms.lock.json'] = b'{"test":true}'
        write_inputs(self.inputs, self.clients)
        with self.assertRaisesRegex(ValueError, 'toolchain'):
            bundle.assemble(self.matrix)
        self.source['config/app.json'] = b'{"host":"127.0.0.1","port":7001}'
        with self.assertRaisesRegex(ValueError, 'endpoints'):
            bundle.assemble(self.matrix)

    def test_native_and_compiler_inventory_bound_to_outputs(self):
        reader = {'version': 'fixture', 'sha256': 'a' * 64}
        libs = {system: ['test'] for system in ('apple', 'windows', 'android', 'linux')}
        links = {system: dict(inputs=['sdk/build/lib.a'], flags=[]) for system in libs}
        self.source['platforms.lock.json'] = self.clients['platforms.lock.json'] = bundle.encode(
            dict(clientInventory=dict(reader=reader, neededLibraries=libs, linkEvidence=links)))
        status = self.matrix / 'client/status.json'
        status.write_bytes(bundle.encode(dict(json.loads(status.read_bytes()), reader=reader)))
        deps = json.loads(self.clients[bundle.DEPS])
        deps.update(reader=reader, availablePackages=[dict(name='Example')], buildOutputs={})
        group = dict(files=1, pathsSHA256='0' * 64)
        for name, (_, fmt, member) in bundle.client_inventory.BINARIES.items():
            binary = bundle.client_inventory.native(name, self.clients[name])
            deps['buildOutputs'][name] = dict(
                native=dict(member=member, format=fmt, sha256=bundle.digest(binary), neededLibraries=['test']),
                compilerInputs=dict(groups=dict(application=group, stdlib=group), packages=dict(Example=group)))
            deps['buildOutputs'][name]['linkEvidence'] = dict(
                inputs=[dict(location='sdk/build/lib.a', sha256='f' * 64, members=['lib.o'])], flags=[])
        status.write_bytes(bundle.encode(dict(json.loads(status.read_bytes()),
                                             inventorySHA256=bundle.digest(bundle.encode(deps)))))

        def assemble():
            self.clients[bundle.DEPS] = bundle.encode(deps)
            write_inputs(self.inputs, self.clients)
            return bundle.assemble(self.matrix)

        self.assertTrue(assemble())
        record = deps['buildOutputs']['ZanDesk.apk']
        evidence = record.pop('linkEvidence')
        with self.assertRaisesRegex(ValueError, 'link evidence'):
            assemble()
        record['linkEvidence'] = evidence
        evidence['inputs'][0]['members'] = ['different.o']
        with self.assertRaisesRegex(ValueError, 'inventory checksum'):
            assemble()
        evidence['inputs'][0]['members'] = ['lib.o']
        record['native']['neededLibraries'] = ['changed']
        with self.assertRaisesRegex(ValueError, 'native inventory'):
            assemble()
        record['native']['neededLibraries'] = ['test']
        record['compilerInputs']['packages']['unknown'] = group
        with self.assertRaisesRegex(ValueError, 'unknown client'):
            assemble()
        del record['compilerInputs']['packages']['unknown']
        self.clients['ZanDesk.exe'] += b'changed'
        with self.assertRaisesRegex(ValueError, 'native inventory'):
            assemble()
        del deps['buildOutputs']['ZanDesk.ipa']
        with self.assertRaisesRegex(ValueError, 'incomplete client'):
            assemble()

    def test_restore_rejects_corruption_and_extra_entries(self):
        data = bundle.assemble(self.matrix)
        good = bundle.digest(data)
        archive = self.root / bundle.FULL
        archive.write_bytes(data[:-1])
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            bundle.release(archive, self.root / 'bad', good)
        self.assertFalse((self.root / 'bad/packages').exists())
        files = bundle.verify(data, good)
        files['README.md'] = b'changed'
        damaged = bundle.archive(files)
        with self.assertRaisesRegex(ValueError, 'content hash'):
            bundle.verify(damaged, bundle.digest(damaged))
        extra = bundle.archive({**files, '../unlisted': b'fixture'})
        with self.assertRaisesRegex(ValueError, 'archive entries'):
            bundle.verify(extra, bundle.digest(extra))

    def test_repacked_content_must_still_match_input_manifest(self):
        data = bundle.assemble(self.matrix)
        files = bundle.verify(data, bundle.digest(data))
        files.pop('SHA256SUMS')
        files['ZanDesk.apk'] = files['ZanDesk-x64.apk']
        files['SHA256SUMS'] = bundle.sums(files)
        altered = bundle.archive(files)
        with self.assertRaisesRegex(ValueError, 'release inputs'):
            bundle.verify(altered, bundle.digest(altered))

    def test_failed_publish_leaves_no_partial_package(self):
        out = self.root / 'interrupted'
        with patch.object(Path, 'rename', side_effect=OSError('simulated interruption')), \
                self.assertRaises(OSError):
            bundle.release(self.matrix, out)
        self.assertEqual([p.name for p in out.iterdir()], ['status.json'])
        self.assertEqual(json.loads((out / 'status.json').read_bytes())['step'], 'stage')


if __name__ == '__main__':
    unittest.main(verbosity=2)
