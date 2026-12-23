"""Offline matrix packaging, rollback and failure isolation with synthetic payloads."""
from io import BytesIO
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
        yield name, bundle.archive({folder + key: data for key, data in entries.items()},
                                   {bundle.client_inventory.BINARIES[name][2]})


def write_inputs(base, contents):
    base.mkdir(parents=True, exist_ok=True)
    for name, data in contents.items():
        (base / name).write_bytes(data)
    (base / 'SHA256SUMS').write_bytes(bundle.sums(contents))


def unpack(data):
    with ZipFile(BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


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
                       'zan-sdk.lock.json': bundle.encode(sdk), 'platforms.lock.json': b'{}'}
        source = patch.object(bundle, 'source_files', return_value=self.source)
        source.start()
        self.addCleanup(source.stop)
        notice = b'example'
        info = dict(revision=REV, noticesSHA256=bundle.digest(notice))
        sdk_sha = bundle.digest(bundle.encode(sdk))
        self.clients = {'ZanDesk.exe': WINDOWS + ASSETS, 'ZanDesk': LINUX + ASSETS,
                        **dict(platform_files()), 'platforms.lock.json': b'{}', 'zan-runtime.sha256': b'runtime',
                        bundle.DEPS: bundle.encode(dict(info, sdk=sdk, availablePackages=['test'])),
                        bundle.NOTICES: notice}
        write_inputs(self.inputs, self.clients)
        client = dict(revision=REV, result='passed', target='all', sdkSHA256=sdk_sha)
        (self.matrix / 'client/status.json').write_bytes(bundle.encode(client))
        servers = {}
        for target, name in [('linux', 'ZanDeskServer'), ('windows', 'ZanDeskServer.exe')]:
            deps = dict(info, version=VERSION, target=target + '/amd64', sdk=sdk,
                        availablePackages=['test'])
            servers[f'ZanDeskServer-{VERSION}-{REV[:12]}-{target}-amd64.zip'] = bundle.archive(
                {**common, name: WINDOWS if target == 'windows' else LINUX,
                 bundle.DEPS: bundle.encode(deps), bundle.NOTICES: notice,
                 'config/app.json': self.source['config/server.json']}, {name})
        write_inputs(self.matrix / 'server/packages', servers)
        report = dict(revision=REV, result='passed', targets=['windows', 'linux'], sdkSHA256=sdk_sha)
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

    def test_android_build_inputs_match_same_revision(self):
        lock = {'buildTools': '36.1.0', 'platform': 'android-35', 'versions': {},
                'toolchainSHA256': {'apk-shell/classes.dex': 'a' * 64}}
        self.source['platforms.lock.json'] = self.clients['platforms.lock.json'] = bundle.encode({'android': lock})
        for name in bundle.android_client.PROJECT:
            self.source.setdefault(name, b'fixture')
        sdk = dict(version='test', sourceRevision='f' * 40)
        sdk_sha = bundle.digest(bundle.encode(sdk))
        self.source['zan-sdk.lock.json'] = bundle.encode(sdk)
        self.clients[bundle.DEPS] = bundle.encode(dict(json.loads(self.clients[bundle.DEPS]), sdk=sdk))
        write_inputs(self.inputs, self.clients)
        servers = {}
        for target, name in [('linux', 'ZanDeskServer'), ('windows', 'ZanDeskServer.exe')]:
            zip_name = f'ZanDeskServer-{VERSION}-{REV[:12]}-{target}-amd64.zip'
            inner = unpack((self.matrix / 'server/packages' / zip_name).read_bytes())
            inner[bundle.DEPS] = bundle.encode(dict(json.loads(inner[bundle.DEPS]), sdk=sdk))
            servers[zip_name] = bundle.archive(inner, {name})
        write_inputs(self.matrix / 'server/packages', servers)
        srv_status_path = self.matrix / 'server/status.json'
        srv_status_path.write_bytes(bundle.encode(dict(json.loads(srv_status_path.read_bytes()), sdkSHA256=sdk_sha)))
        path = self.matrix / 'client/status.json'
        status = dict(json.loads(path.read_bytes()), sdkSHA256=sdk_sha)
        path.write_bytes(bundle.encode(status))
        with self.assertRaisesRegex(ValueError, 'Android build inputs'):
            bundle.assemble(self.matrix)
        status['androidInputs'] = bundle.android_client.input_record(lock, sdk['sourceRevision'], self.source)
        path.write_bytes(bundle.encode(status))
        data = bundle.assemble(self.matrix)
        bundle.verify(data, bundle.digest(data))
        for key in ('client/DeskAndroidEditor.java', 'tools/AndroidManifest.xml.in', 'tools/android_shell.py'):
            self.source[key] = b'changed'
            with self.assertRaisesRegex(ValueError, 'Android build inputs'):
                bundle.assemble(self.matrix)
            self.source[key] = b'fixture'
        status['androidInputs']['sdkRevision'] = 'e' * 40
        path.write_bytes(bundle.encode(status))
        with self.assertRaisesRegex(ValueError, 'Android build inputs'):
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
        path = self.matrix / 'server/status.json'
        status = json.loads(path.read_bytes())
        path.write_bytes(bundle.encode(dict(status, sdkSHA256='0' * 64)))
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

    def test_reject_unrecorded_native_tools(self):
        lock = dict(reader={}, nativeTools={'ld.lld.exe': '20.1.8', 'llvm-ar.exe': '20.1.8'},
                    payload=dict(appleBuild=dict(lld='20.1.8')))
        self.source['platforms.lock.json'] = self.clients['platforms.lock.json'] = bundle.encode(
            dict(clientInventory=lock))
        write_inputs(self.inputs, self.clients)
        status = self.matrix / 'client/status.json'
        client = dict(json.loads(status.read_bytes()), reader={})
        for tools in (None, {}, {**lock['nativeTools'], 'llvm-ar.exe': '20.1.7'}):
            status.write_bytes(bundle.encode(dict(client, nativeTools=tools)))
            with self.assertRaisesRegex(ValueError, 'native tool mismatch'):
                bundle.assemble(self.matrix)

    def inventory_fixture(self):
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
        return deps

    def test_native_and_compiler_inventory_bound_to_outputs(self):
        deps = self.inventory_fixture()
        group = deps['buildOutputs']['ZanDesk.apk']['compilerInputs']['groups']['application']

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

    def test_restore_rechecks_all_native_and_link_records_without_git(self):
        deps = self.inventory_fixture()
        self.clients[bundle.DEPS] = bundle.encode(deps)
        write_inputs(self.inputs, self.clients)
        original = bundle.assemble(self.matrix)
        files = unpack(original)
        files.pop('SHA256SUMS')
        meta = json.loads(files['RELEASE.json'])

        def verify_changes():
            # Keep both desktop copies, the input manifest and the outer checksum consistent.
            files[bundle.DEPS] = bundle.encode(deps)
            meta['inputSHA256'][bundle.DEPS] = bundle.digest(files[bundle.DEPS])
            files['RELEASE.json'] = bundle.encode(meta)
            for target, binary in bundle.DESKTOP.items():
                name = f'ZanDesk-{target}.zip'
                inner = unpack(files[name])
                inner[bundle.DEPS] = files[bundle.DEPS]
                files[name] = bundle.archive(inner, {binary, 'ZanDesk.sh'})
            data = bundle.archive({**files, 'SHA256SUMS': bundle.sums(files)})
            bundle.verify(data, bundle.digest(data))

        with patch.object(bundle, 'source_files', side_effect=AssertionError('unexpected Git access')):
            verify_changes()
            for name, entry in deps['buildOutputs'].items():
                for record, change, error in (
                        (entry['native'], dict(sha256='0' * 64), 'native inventory'),
                        (entry['native'], dict(neededLibraries=[]), 'native inventory'),
                        (entry, dict(compilerInputs={}), 'unknown client'),
                        (entry['linkEvidence'], dict(flags=['-lother']), 'link evidence')):
                    with self.subTest(name=name, change=change), patch.dict(record, change), \
                            self.assertRaisesRegex(ValueError, error):
                        verify_changes()
            with patch.dict(deps, reader={}), self.assertRaisesRegex(ValueError, 'reader mismatch'):
                verify_changes()
            del deps['buildOutputs']['ZanDesk.ipa']
            with self.assertRaisesRegex(ValueError, 'incomplete client'):
                verify_changes()

    def test_restore_rechecks_linux_tool_versions_without_running_tools(self):
        files = unpack(bundle.assemble(self.matrix))
        files.pop('SHA256SUMS')
        tools = dict(versions={'ld': '2.42'})
        lock = dict(clientInventory=dict(linkEvidence=dict(linux=dict(tools=tools))))
        files['platforms.lock.json'] = bundle.encode(lock)
        deps = json.loads(files[bundle.DEPS])
        for evidence in ({}, {'tools': dict(versions={'ld': 'other'})}):
            deps['buildOutputs'] = {'ZanDesk': dict(linkEvidence=evidence)}
            files[bundle.DEPS] = bundle.encode(deps)
            data = bundle.archive({**files, 'SHA256SUMS': bundle.sums(files)})
            with self.assertRaisesRegex(ValueError, 'restored Linux tool inventory'):
                bundle.verify(data, bundle.digest(data))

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

    def test_restore_rejects_repacked_desktop_and_server(self):
        # Config, launcher and Unix file modes aren't covered by the raw client binary hash.
        original = unpack(bundle.assemble(self.matrix))
        for change, expected in [('launcher', 'launcher'), ('config', 'cross-platform'),
                                 ('permissions', 'file mode'), ('server', 'server package'),
                                 ('endpoint', 'endpoints')]:
            with self.subTest(change=change):
                files = original.copy()
                files.pop('SHA256SUMS')
                name = 'ZanDeskServer-linux-x64.zip' if change == 'server' else 'ZanDesk-linux-x64.zip'
                inner = unpack(files[name])
                modes = {'ZanDesk', 'ZanDesk.sh'}
                if change == 'launcher':
                    inner['ZanDesk.sh'] = b'changed'
                elif change == 'config':
                    inner['config/app.json'] += b'\n'
                elif change == 'endpoint':
                    inner['config/app.json'] = b'{"host":"127.0.0.1","port":7001}'
                elif change == 'permissions':
                    modes.remove('ZanDesk.sh')
                else:
                    modes = {'ZanDeskServer'}
                    inner[bundle.NOTICES] = b'wrong notices'
                files[name] = bundle.archive(inner, modes)
                files['SHA256SUMS'] = bundle.sums(files)
                data = bundle.archive(files)
                source = self.root / (change + '.zip')
                source.write_bytes(data)
                out = self.root / change
                with self.assertRaisesRegex(ValueError, expected):
                    bundle.release(source, out, bundle.digest(data))
                self.assertEqual([p.name for p in out.iterdir()], ['status.json'])

    def test_restore_binds_desktop_files_to_runtime_records(self):
        policy = dict(runtimeResourceChecks=list(bundle.DESKTOP.values()),
                      guiSources={'icons/tabler.json': bundle.digest(b'icons')}, publishedCssSHA256={})
        for binary in bundle.DESKTOP.values():
            client = {binary: self.clients[binary], 'VERSION': self.source['VERSION'],
                      'config/app.json': self.source['config/app.json']}
            hashes = {alias: bundle.digest(client.get(path, b'fixture'))
                      for alias, path in bundle.client_payload.EMBEDS.items()}
            hashes.update(policy['guiSources'])
            embedded = {name: dict(sourceSHA256=value) for name, value in hashes.items()}
            record = dict(native=dict(sha256=bundle.digest(client[binary])),
                          payload=dict(embedded=embedded), runtimeResourceSHA256=hashes)
            with self.subTest(binary=binary):
                bundle.verify_desktop_resources(binary, client, policy, {binary: record})
                with patch.dict(policy['guiSources'], {'icons/tabler.json': '0' * 64}), \
                        self.assertRaisesRegex(ValueError, 'GUI source mismatch'):
                    bundle.verify_desktop_resources(binary, client, policy, {binary: record})
                for path in client:
                    with self.assertRaisesRegex(ValueError, 'restored desktop'):
                        bundle.verify_desktop_resources(binary, {**client, path: b'changed'}, policy, {binary: record})
                hashes['desk-window.html'] = '0' * 64
                with self.assertRaisesRegex(ValueError, 'desktop resource mismatch'):
                    bundle.verify_desktop_resources(binary, client, policy, {binary: record})
                del embedded['desk-window.html']
                with self.assertRaisesRegex(ValueError, 'incomplete desktop resource'):
                    bundle.verify_desktop_resources(binary, client, policy, {binary: record})

    def test_restore_rechecks_packed_bytes_even_with_updated_native_digest(self):
        tag = b'\xff' * 4 + b'SNAZ'
        block = bytes(8) + tag + b'\0example' + bytes(4) + (1).to_bytes(4, 'little') + tag + b'a\0'
        embedded = {'a': dict(sourceSHA256=bundle.digest(b'fixture'))}
        packed = bundle.client_payload.packed_resources(block, embedded)
        policy = dict(packedResources=packed, runtimeResourceChecks=list(bundle.DESKTOP.values()),
                      archiveFilesSHA256={})
        for name, data in [*platform_files(), *((n, self.clients[n]) for n in bundle.DESKTOP.values())]:
            member = bundle.client_inventory.BINARIES[name][2]
            entries = unpack(data) if member else {name: data}
            native = entries[member or name]
            binary = native + bytes(-len(native) % 8) + block
            payload = dict(embedded=embedded, packedResources=packed)
            record = dict(native=dict(member=member), payload=payload)
            for changed in (True, False):
                image = binary.replace(b'example', b'Example') if changed else binary
                entries[member or name] = image
                record['native']['sha256'] = bundle.digest(image)
                if not changed:
                    del payload['packedResources']
                error = 'packed resource content' if changed else 'packed resource inventory'
                with self.subTest(name=name, changed=changed), self.assertRaisesRegex(ValueError, error):
                    if member:
                        bundle.verify_platform_files(name, bundle.archive(entries, {member}), VERSION,
                                                     policy, {name: record})
                    else:
                        bundle.verify_desktop_resources(name, entries, policy, {name: record})

    def test_restore_checks_native_images_icons_and_packaged_files(self):
        for name, data in platform_files():
            entries = unpack(data)
            kind = name.rsplit('.', 1)[1]
            member = bundle.client_inventory.BINARIES[name][2]
            images = {path: bundle.digest(blob) for path, blob in entries.items()
                      if path.endswith(('.png', '.icns'))}
            hashes = {path: bundle.digest(blob) for path, blob in entries.items()
                      if path not in images and path != member}
            icons = dict(imagesSHA256=images)
            policy = dict(archiveFilesSHA256={kind: hashes}, iconSHA256={kind: bundle.lld_trace.digest(icons)})
            record = dict(native=dict(member=member, sha256=bundle.digest(entries[member])),
                          payload=dict(icons=icons, archiveFilesSHA256=hashes.copy()))
            with self.subTest(name=name):
                bundle.verify_platform_files(name, data, VERSION, policy, {name: record})
                if kind == 'apk':
                    policy['androidSelfLookup'] = {'glue': '1' * 64, 'native': '2' * 64}
                    with self.assertRaisesRegex(ValueError, 'Android self lookup'):
                        bundle.verify_platform_files(name, data, VERSION, policy, {name: record})
                    lookup = bundle.android_client.lookup_record(entries[member], policy['androidSelfLookup'])
                    record['androidSelfLookup'] = lookup
                    bundle.verify_platform_files(name, data, VERSION, policy, {name: record})
                    for key in lookup:
                        with patch.dict(lookup, {key: 'changed'}), self.assertRaisesRegex(ValueError, 'self lookup'):
                            bundle.verify_platform_files(name, data, VERSION, policy, {name: record})
                for path, message in [(member, 'native image'), (next(iter(images)), 'icon'),
                                      (next(iter(hashes)), 'content mismatch')]:
                    changed = entries.copy()
                    if path.endswith('Info.plist'):
                        info = plistlib.loads(changed[path])
                        info['CFBundleName'] = 'Changed'
                        changed[path] = plistlib.dumps(info)
                    else:
                        changed[path] += b'changed'
                    with self.assertRaisesRegex(ValueError, message):
                        bundle.verify_platform_files(name, bundle.archive(changed, {member}), VERSION,
                                                     policy, {name: record})
                if kind != 'apk':
                    with self.assertRaisesRegex(ValueError, 'file mode'):
                        bundle.verify_platform_files(name, bundle.archive(entries), VERSION, policy, {name: record})
                    with patch.object(bundle.apple_client, 'evidence', return_value={'sdk': '15.0'}) as check:
                        locked = dict(policy, appleBuild={'fixture': True})
                        with self.assertRaisesRegex(ValueError, 'Apple build mismatch'):
                            bundle.verify_platform_files(name, data, VERSION, locked, {name: record})
                        record['payload']['appleBuild'] = {'sdk': '15.0'}
                        bundle.verify_platform_files(name, data, VERSION, locked, {name: record})
                        plist = next(path for path in entries if path.endswith('/Info.plist'))
                        check.assert_called_with(name, entries[member], entries[plist], locked['appleBuild'])
                record['payload']['archiveFilesSHA256'].clear()
                with self.assertRaisesRegex(ValueError, 'archive inventory'):
                    bundle.verify_platform_files(name, data, VERSION, policy, {name: record})

    def test_failed_publish_leaves_no_partial_package(self):
        out = self.root / 'interrupted'
        with patch.object(Path, 'rename', side_effect=OSError('simulated interruption')), \
                self.assertRaises(OSError):
            bundle.release(self.matrix, out)
        self.assertEqual([p.name for p in out.iterdir()], ['status.json'])
        self.assertEqual(json.loads((out / 'status.json').read_bytes())['step'], 'stage')


if __name__ == '__main__':
    unittest.main(verbosity=2)
