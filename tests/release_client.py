"""Test SDK drift and release isolation without requiring a real Zan installation."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import plistlib
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import release_client
import zan_sdk
import android_client
import android_notices
import apple_client
import linux_client
import lld_trace
import loader_sources
import package_windows
import tab_modules
import client_inventory as inventory
import client_payload as payload


def tagged(value, tag=b'\xff\xff\xff\xffSNAZ'):
    return struct.pack('<I', len(value)) + tag + value.encode() + b'\0'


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

    def test_windows_only_coff_timestamp_changes(self):
        for pe in (120, 160):
            for stamp in (0, 1, 0x12345678, 0xffffffff):
                self.assertEqual(release_client.windows_client(sample_pe(stamp, pe)), sample_pe(0, pe))

    def test_library_literals_require_complete_tagged_names(self):
        names = ['libxcb.so.1', 'dwrite.dll', 'libGL.dylib', '/usr/lib/libobjc.A.dylib',
                 '/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics']
        ignored = ['failed to load old.dll', 'C:\\user\\file.dll', '../local.so', '/tmp/local.so',
                   '/System/Library/Frameworks/A.framework/B', 'lib.so.fake']
        binary = b'untagged.dll\0' + tagged('resource.dll')
        binary += b''.join(tagged(n, b'SNA\xda') for n in names * 2 + ignored)
        binary += tagged('truncated.dll', b'SNA\xda')[:-1]
        self.assertEqual(payload.library_literals(binary), sorted(names))

    def test_build_script_declares_each_embedded_resource_once(self):
        script = (Path(__file__).resolve().parents[1] / 'build.sh').read_bytes()
        payload.check_embed_arguments(script)
        for alias, path in payload.EMBEDS.items():
            argument = f'--embed {path}={alias}'.encode()
            for change in (script.replace(argument, b''), script + b'\n' + argument):
                with self.subTest(alias=alias), self.assertRaisesRegex(ValueError, 'arguments'):
                    payload.check_embed_arguments(change)

    def test_runtime_resource_bytes_and_names(self):
        records = {'a': dict(sourceSHA256='a' * 64), 'other/b': dict(sourceSHA256='b' * 64)}
        a, b = b'a' * 64 + b'  a', b'b' * 64 + b'  other/b'
        expected = {'a': 'a' * 64, 'other/b': 'b' * 64}
        self.assertEqual(payload.verify_runtime_resources(b + b'\r\n' + a + b'\r\n', records, {}), expected)
        self.assertEqual(payload.verify_runtime_resources(a + b'\n' + b + b'\n', records, {}), expected)
        for invalid in (b'', a, a + b'\n' + b + b'\n' + a, a + b'\n' + b + b'\nunknown',
                        a + b'\n' + b.replace(b'other/b', b'../b'), a + b'\n' + b.replace(b'bb', b'aa'),
                        a + b'\n' + b + b'\xff'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                payload.verify_runtime_resources(invalid, records, {})

    def test_published_css_only(self):
        records = {'a.css': dict(sourceSHA256='a' * 64), 'b.svg': dict(sourceSHA256='b' * 64)}
        css = {'a.css': 'c' * 64}
        self.assertEqual(payload.resource_hashes(records, css), {'a.css': 'c' * 64, 'b.svg': 'b' * 64})
        for invalid in ({}, {**css, 'b.svg': 'd' * 64}, {'a.css': 'unknown'}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'CSS'):
                payload.resource_hashes(records, invalid)

    def test_packed_resource_boundaries_order_and_source_binding(self):
        records = {'a': dict(sourceSHA256='a' * 64), 'b': dict(sourceSHA256='b' * 64)}
        empty = bytes(4) + tagged('')
        block = b'example'
        a, b = (bytes(4) + tagged(name) for name in records)
        table = a + bytes(6) + b
        binary = empty + block + table
        expected = dict(bytes=len(block), sha256=payload.digest(block),
                        inputsSHA256=lld_trace.digest({'a': 'a' * 64, 'b': 'b' * 64}))
        lock = dict(packedResources=expected)
        for prefix in (b'', bytes(16), b'\xff' * 4 + b'SNAZ'):
            self.assertEqual(payload.check_packed_resources(prefix + binary, records, lock), expected)
        for bad in (binary[1:], b'x' + binary, binary + empty, binary + a, binary[:-1],
                    empty + table, empty + block + b + bytes(6) + a,
                    empty + block + a + b'!' * 6 + b, empty + block + b'x' + table,
                    binary.replace(block, b'Example')):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                payload.check_packed_resources(bad, records, lock)
        records['a']['sourceSHA256'] = 'c' * 64
        with self.assertRaisesRegex(ValueError, 'source mismatch'):
            payload.check_packed_resources(binary, records, lock)

    def test_packed_resources_are_recomputed_during_inventory_validation(self):
        source = {path: path.encode() for path in payload.EMBEDS.values()}
        source['build.sh'] = ' '.join(f'--embed {p}={n}' for n, p in payload.EMBEDS.items()).encode()
        binary = bytes(4) + tagged('') + b'example'
        for alias in sorted(payload.EMBEDS):
            binary += bytes(-len(binary) % 8 + 4) + tagged(alias)
        startup = dict(libraries={'fixture': 'a' * 64})
        packed = payload.packed_resources(binary, payload.embedded(binary, source, {}))
        policy = dict(packedResources=packed, guiSources={}, linuxXvfbStartup=startup,
                      libraryLiterals={'ZanDesk': []})
        result = payload.evidence('ZanDesk', binary, binary, source, policy, startup)
        self.assertEqual(result['packedResources'], packed)
        changed = binary.replace(b'example', b'Example')
        with self.assertRaisesRegex(ValueError, 'packed resource content'):
            payload.evidence('ZanDesk', changed, changed, source, policy, startup)

    def test_payload_sources_aliases_and_startup(self):
        source = {path: path.encode() for path in payload.EMBEDS.values()}
        source['build.sh'] = ' '.join(f'--embed {p}={n}' for n, p in payload.EMBEDS.items()).encode()
        gui = {'icons/tabler.json': 'a' * 64, 'skins/base.css': 'b' * 64}
        binary = b''.join(map(tagged, [*payload.EMBEDS, *gui]))
        startup = dict(libraries={'system/libc.so.6': 'c' * 64})
        lock = dict(guiSources=gui, libraryLiterals={'ZanDesk': []}, linuxXvfbStartup=startup)
        result = payload.evidence('ZanDesk', binary, binary, source, lock, startup)
        self.assertEqual(len(result['embedded']), 7)
        self.assertTrue(all(r['licenseReview'] == 'pending' for r in result['embedded'].values()))
        for bad in (binary[:-1], binary + tagged('extra'), binary + tagged('desk-logo.png'),
                    binary + tagged('../outside'), binary + tagged('extra.dll', b'SNA\xda')):
            with self.assertRaises(ValueError):
                payload.evidence('ZanDesk', bad, bad, source, lock, startup)
        with self.assertRaisesRegex(ValueError, 'startup'):
            payload.evidence('ZanDesk', binary, binary, source, lock, {'libraries': {}})
        with self.assertRaisesRegex(ValueError, 'Zan.Gui'):
            payload.embedded(binary, source, {'skins/../skin.css': 'a' * 64})
        with self.assertRaisesRegex(ValueError, 'arguments'):
            payload.embedded(binary, {**source, 'build.sh': source['build.sh'] + b' --embed source=alias'}, gui)
        inputs = dict(files=1, pathsSHA256='1' * 64)
        entry = dict(native=dict(member='', format='elf64-x86-64', sha256=payload.digest(binary),
                                 neededLibraries=[]), payload=result,
                     compilerInputs=dict(groups=dict(application=inputs, stdlib=inputs), packages=dict(Gui=inputs)))
        deps = dict(reader={}, buildOutputs={'ZanDesk': entry}, availablePackages=[dict(name='Gui')])
        policy = dict(reader={}, neededLibraries={'linux': []}, payload=lock)
        inventory.validate(deps, {'ZanDesk': binary}, policy, source)
        lock['runtimeResourceChecks'] = ['ZanDesk']
        lock['publishedCssSHA256'] = {'skins/base.css': 'c' * 64}
        with self.assertRaisesRegex(ValueError, 'runtime resource'):
            inventory.validate(deps, {'ZanDesk': binary}, policy, source)
        hashes = payload.resource_hashes(result['embedded'], lock['publishedCssSHA256'])
        entry['runtimeResourceSHA256'] = hashes
        inventory.validate(deps, {'ZanDesk': binary}, policy, source)
        for altered in ({**hashes, 'desk-window.html': '0' * 64}, {**hashes, 'unknown': '0' * 64}, {}):
            entry['runtimeResourceSHA256'] = altered
            with self.assertRaisesRegex(ValueError, 'runtime resource'):
                inventory.validate(deps, {'ZanDesk': binary}, policy, source)
        entry['runtimeResourceSHA256'] = hashes
        with self.assertRaisesRegex(ValueError, 'payload'):
            inventory.validate(deps, {'ZanDesk': binary}, policy, {**source, 'VERSION': b'changed'})
        result['embedded']['icons/tabler.json']['licenseReview'] = 'approved'
        with self.assertRaisesRegex(ValueError, 'payload'):
            inventory.validate(deps, {'ZanDesk': binary}, policy, source)

    def test_icon_images_and_bounds(self):
        image = b'example-image'
        ico = struct.pack('<HHH8xII', 0, 1, 1, len(image), 22) + image
        self.assertEqual(payload.windows_icons(image, ico), {'0': payload.digest(image)})
        for data, invalid in ((b'', ico), (image * 2, ico), (image, ico[:12]), (image, ico[:-1]),
                              (image, ico + b'extra'), (image, ico[:18] + bytes(4) + image)):
            with self.assertRaises(ValueError):
                payload.windows_icons(data, invalid)
        for name in ('../outside.png', '/private.png', 'C:/icons/icon.png', 'res/icon.png'):
            buf = BytesIO()
            with ZipFile(buf, 'w') as archive:
                archive.writestr(name, image)
            with self.subTest(name=name):
                if name.startswith('res/'):
                    result = payload.icons('ZanDesk.apk', buf.getvalue(), {'icons/ZanDesk.png': image})
                    self.assertEqual(result['imagesSHA256'][name], payload.digest(image))
                else:
                    with self.assertRaises(ValueError):
                        payload.icons('ZanDesk.apk', buf.getvalue(), {})

    def test_archive_inventory_and_file_modes(self):
        for kind, paths in {
            'apk': ['AndroidManifest.xml', 'classes.dex', 'resources.arsc'],
            'zip': ['ZanDesk.app/Contents/Info.plist'],
            'ipa': ['Payload/ZanDesk.app/Info.plist', 'Payload/ZanDesk.app/PkgInfo'],
        }.items():
            files = {name: name.encode() for name in paths}
            expected = {name: payload.digest(data) for name, data in files.items()}

            def check(values, mode=0o100755, lock=expected):
                buf = BytesIO()
                with ZipFile(buf, 'w') as archive:
                    for name, data in dict(values, native=b'app', icon=b'png').items():
                        entry = ZipInfo(name)
                        entry.create_system = 3
                        entry.external_attr = (mode if name == 'native' else 0o100644) << 16
                        archive.writestr(entry, data)
                return payload.archive_files(kind, buf.getvalue(), 'native', ['icon'], lock)

            with self.subTest(kind=kind):
                self.assertEqual(check(files), expected)
                for path in paths:
                    with self.assertRaisesRegex(ValueError, 'content mismatch'):
                        check({**files, path: b'changed'})
                    with self.assertRaisesRegex(ValueError, 'unexpected'):
                        check({key: data for key, data in files.items() if key != path})
                with self.assertRaisesRegex(ValueError, 'unexpected'):
                    check(dict(files, extra=b'unknown'))
                with self.assertRaisesRegex(ValueError, 'incomplete'):
                    check({}, lock={})
                if kind != 'apk':
                    for mode in (0o100644, 0o120755):
                        with self.assertRaisesRegex(ValueError, 'mode'):
                            check(files, mode)

    def test_tab_module_candidates_are_locked_filenames(self):
        literals = ['User32.dll', 'dwrite.dll']
        inventory = dict(neededLibraries=dict(windows=['KERNEL32.dll', 'USER32.dll']),
                         payload=dict(libraryLiterals={'ZanDesk.exe': literals}))
        self.assertEqual(tab_modules.candidates(inventory),
                         ['crypt32.dll', 'dwrite.dll', 'kernel32.dll', 'msvcrt.dll', 'ucrtbase.dll', 'user32.dll'])
        for invalid in ('x.exe', '../test.dll', 'c:\\test.dll', 'test.dll\nother.dll', ''):
            literals[1] = invalid
            with self.assertRaisesRegex(ValueError, 'candidates'):
                tab_modules.candidates(inventory)

    def test_windows_runtime_names_require_reviewed_compiler_inputs(self):
        sources = {}
        for key in tab_modules.RUNTIME_NAMES:
            path = self.root / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(key.encode())
            sources[key] = sha256(key.encode()).hexdigest()
        manifest = self.root / 'desktop.deps'
        manifest.write_text('\n'.join(str(self.root / key) for key in sources), encoding='utf-8-sig')
        inventory = dict(neededLibraries=dict(windows=['USER32.dll', 'KERNEL32.dll', 'msvcrt.dll']),
                         payload=dict(libraryLiterals={'ZanDesk.exe': ['crypt32.dll']}), windowsRuntimeSources=sources)
        report = dict(candidates=tab_modules.candidates(inventory))
        args = self.root, manifest, inventory, report
        result = tab_modules.verify_runtime_sources(*args)
        self.assertIn('ucrtbase.dll', result['src/runtime/mem/rt_mem_slab.zan']['candidates'])
        with patch.dict(inventory, windowsRuntimeSources={}), self.assertRaisesRegex(ValueError, 'incomplete'):
            tab_modules.verify_runtime_sources(*args)
        with patch.dict(report, candidates=[]), self.assertRaisesRegex(ValueError, 'incomplete'):
            tab_modules.verify_runtime_sources(*args)
        with patch.dict(sources, {key: '0' * 64}), self.assertRaisesRegex(ValueError, 'changed'):
            tab_modules.verify_runtime_sources(*args)
        manifest.write_bytes(b'')
        with self.assertRaisesRegex(ValueError, 'not compiled'):
            tab_modules.verify_runtime_sources(*args)

    def test_tab_module_observations_require_all_phases(self):
        names = ['kernel32.dll', 'user32.dll']
        valid = b'system kernel32.dll\nabsent user32.dll\n'
        for phase in tab_modules.PHASES:
            (self.root / f'modules-{phase}.txt').write_bytes(valid)
        result = tab_modules.observations(self.root, names)
        self.assertEqual(result['systemModules'], {key: ['kernel32.dll'] for key in tab_modules.PHASES})
        path = self.root / 'modules-two-grants.txt'
        for change in (b'', valid * 2, valid.replace(b'absent', b'unknown'),
                       valid.replace(b'user32', b'kernel32'), valid.replace(b'system', b'absent')):
            path.write_bytes(change)
            with self.assertRaisesRegex(ValueError, 'two-grants'):
                tab_modules.observations(self.root, names)
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            tab_modules.observations(self.root, names)

    def test_linux_mapped_files_must_match_child_and_system(self):
        root = self.root.resolve()
        folder = root / 'lib'
        folder.mkdir()
        app, lib, other = root / 'app', folder / 'example.so.1', root / 'foreign.so'
        for path in (app, lib, other):
            path.write_bytes(b'fixture')

        def mapping(path, change=0):
            return f'1-2 r-xp 0000 08:01 {path.stat().st_ino + change} {path}'

        with patch.object(linux_client.os, 'major', create=True, return_value=8), \
                patch.object(linux_client.os, 'minor', create=True, return_value=1):
            valid = [mapping(app), mapping(lib), '1-2 r-xp 0000 00:00 0 [vdso]']
            self.assertEqual(linux_client.mapped_libraries(valid, app, folder),
                             {lib: payload.digest(b'fixture')})
            for lines in (valid[1:], valid[:1], valid + [mapping(other)], valid + [mapping(lib, 1)]):
                with self.assertRaises(ValueError):
                    linux_client.mapped_libraries(lines, app, folder)

    def test_linux_notice_review_distinguishes_link_and_startup(self):
        root = self.root.resolve()
        checksum = payload.digest(b'fixture')
        for name in ('link.a', 'shared.so', 'late.so'):
            (root / name).write_bytes(b'fixture')
        linked = {'system/link.a': checksum, 'system/shared.so': checksum}
        loaded = {key: dict(sha256=checksum, package='demo:amd64')
                  for key in ('system/shared.so', 'system/late.so')}
        trace = dict(systemFiles=linked, extractedMembers={'system/link.a': ['item.o']})
        packages = {'demo:amd64': dict(version='1')}
        startup = dict(libraries=loaded, packages=packages)
        inventory = dict(linkEvidence=dict(linux=dict(trace=trace)), payload=dict(linuxXvfbStartup=startup))

        def packages_for(files):
            return dict(libraries={'system/' + k.name: dict(sha256=v, package='demo:amd64')
                                   for k, v in files.items()}, packages={'demo:amd64': dict(version='1')})

        with patch.object(linux_client, 'package_records', side_effect=packages_for):
            result = linux_client.review_libraries(inventory, root)['libraries']
            self.assertEqual(result['system/link.a']['extractedMembers'], ['item.o'])
            self.assertFalse(result['system/link.a']['observedAtStartup'])
            self.assertTrue(result['system/shared.so']['observedAtStartup'])
            self.assertTrue(result['system/shared.so']['linked'])
            self.assertFalse(result['system/late.so']['linked'])
            with patch.dict(linked, {'system/../other': checksum}), self.assertRaisesRegex(ValueError, 'path'):
                linux_client.review_libraries(inventory, root)
            with patch.dict(packages, {'demo:amd64': {}}), self.assertRaisesRegex(ValueError, 'notice'):
                linux_client.review_libraries(inventory, root)
            (root / 'link.a').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'library changed'):
                linux_client.review_libraries(inventory, root)

    def test_linux_review_notice_contents_and_references(self):
        root = self.root.resolve()
        docs, common = root / 'docs', root / 'common'
        docs.mkdir()
        common.mkdir()
        text = b"See `/usr/share/common-licenses/LGPL-2.1'. See /usr/share/common-licenses/GPL."
        (docs / 'copyright').write_bytes(text)
        for name in ('GPL', 'LGPL-2.1'):
            (common / name).write_bytes(b'license')
        item = dict(copyright='copyright', copyrightSHA256=payload.digest(text))
        report = dict(packages={'a': item, 'b': item})
        texts = linux_client.collect_notices(report, docs, common)
        self.assertEqual(set(report['commonLicenses']), {'GPL', 'LGPL-2.1'})
        self.assertEqual(set(texts.values()), {b'license', text})
        with patch.dict(item, dict(copyright='../common/GPL')), self.assertRaisesRegex(ValueError, 'path'):
            linux_client.collect_notices(report, docs, common)
        (docs / 'copyright').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'notice changed'):
            linux_client.collect_notices(report, docs, common)

    def test_compiler_warning_summary_omits_host_and_message(self):
        log = self.root / 'client.log'
        log.write_bytes(b'C:/private/folder/file.zan:1:2: warning: [W2216] details\r\n'
                        b'file.zan:4:5: warning: [W2216] more details\n'
                        b'warning: [K0004] fixture\nwarning: 3 warnings emitted\n'
                        b'error: [E1001] ignored\nPASS [W2111]\xff')
        self.assertEqual(release_client.compiler_warnings(log), {'W2216': 2, 'K0004': 1})
        log.write_bytes(b'PASS DeviceTest')
        self.assertEqual(release_client.compiler_warnings(log), {})

    def test_failure_phase_accepts_only_known_ordered_test_markers(self):
        log = self.root / 'test.log'
        script = (release_client.ROOT / 'build.sh').read_text(encoding='utf8')
        for step, phases in release_client.TEST_PHASES.items():
            section = script.split('    ' + step + ('|test-tabs' if step == 'test' else '') + ')\n')[1]
            declared = [line.strip().split()[1] for line in section.split(';;')[0].splitlines()
                        if line.strip().startswith('test_phase ') and line.strip() != 'test_phase tabs']
            self.assertEqual(declared, list(phases))
            data = b'private path and synthetic endpoint\r\n'
            for phase in phases:
                data += b'ZANDESK_TEST_PHASE=' + phase.encode() + b'\r\nother output\xff\n'
                log.write_bytes(data)
                self.assertEqual(release_client.failed_test_phase(step, log), phase)
        for data in (b'', b'prefix ZANDESK_TEST_PHASE=build-server', b'ZANDESK_TEST_PHASE=devices',
                     b'ZANDESK_TEST_PHASE=build-server\nZANDESK_TEST_PHASE=private/path',
                     b'ZANDESK_TEST_PHASE=build-server\n' * 2, b'ZANDESK_TEST_PHASE=\xff'):
            log.write_bytes(data)
            self.assertEqual(release_client.failed_test_phase('test-accounts', log), 'unknown')

    def test_windows_warning_regressions_stop_only_affected_steps(self):
        for step in ('test-accounts', 'test', 'desktop'):
            release_client.check_windows_warnings(step, {})
            release_client.check_windows_warnings(step, {'W2111': 1})
            for code in ('K0004', 'S0203', 'W2216'):
                with self.subTest(step=step, code=code), self.assertRaisesRegex(ValueError, step + '.*' + code):
                    release_client.check_windows_warnings(step, {code: 1})
        for step in ('ios', 'macos-arm64', 'android', 'linux-objects'):
            release_client.check_windows_warnings(step, {'W2216': 1, 'S0203': 2, 'K0004': 1})

    def test_sdk_native_tool_versions(self):
        expected = {'ld.lld.exe': '20.1.8', 'llvm-ar.exe': '20.1.8'}
        args = self.sdk, self.lock, expected
        lld = 'LLD 20.1.8 (compatible with GNU linkers)\n'
        ar = 'LLVM (http://llvm.org/):\n  LLVM version 20.1.8\n  Optimized build.\n'
        with patch.object(inventory.subprocess, 'check_output', side_effect=[lld, ar]):
            self.assertEqual(inventory.native_tools(*args), expected)
        for output in ([lld, ar + ar], [lld, 'LLVM version unknown'], [lld, ar.replace('20.1.8', '20.1.7')]):
            with patch.object(inventory.subprocess, 'check_output', side_effect=output), \
                    self.assertRaisesRegex(ValueError, 'version'):
                inventory.native_tools(*args)
        (self.sdk / 'build/ld.lld.exe').write_bytes(b'different')
        with patch.object(inventory.subprocess, 'check_output') as command, self.assertRaisesRegex(ValueError, 'checksum'):
            inventory.native_tools(*args)
        command.assert_not_called()

    def test_payload_tool_versions(self):
        tools = dict(python=sys.version.split()[0], zlib=payload.zlib.ZLIB_RUNTIME_VERSION)
        payload.check_tools(dict(tools=tools), False)
        for name in tools:
            with self.assertRaisesRegex(ValueError, 'version'):
                payload.check_tools(dict(tools={**tools, name: 'changed'}), False)

    def test_windows_rejects_invalid_or_finalized_programs(self):
        data = sample_pe(77)
        for invalid in (b'', data[:60], data[:175], data[:-1], data + b'extra'):
            with self.assertRaises(ValueError):
                release_client.windows_client(invalid)
        pe, opt = 160, 184
        for offset in (0, 60, pe, pe+4, pe+6, pe+20, pe+22, opt, opt+60,
                       opt+64, opt+108, opt+144, opt+148, opt+256, opt+260):
            invalid = bytearray(data)
            invalid[offset] ^= 0xff
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                release_client.windows_client(bytes(invalid))

    def test_windows_zip_rebuild_and_no_overwrite(self):
        revision = '1' * 40
        folder = self.root / 'server-input'
        folder.mkdir()
        release_client.notices(self.sdk, self.lock, folder, revision)
        exe = self.root / 'ZanDeskServer.exe'
        original = sample_pe(77)
        exe.write_bytes(original)
        source = {'README.md': b'readme', 'VERSION': b'1.0.1\n',
                  'config/app.json': b'{"host":"127.0.0.1","port":7000}',
                  'config/server.json': b'{"host":"0.0.0.0","tlsIP":"127.0.0.1","port":7000}'}
        one, two = self.root / 'one.zip', self.root / 'two.zip'
        with patch.object(package_windows, 'source_files', return_value=source):
            package_windows.package(exe, revision, one)
            exe.touch()
            package_windows.package(exe, revision, two)
            with self.assertRaises(FileExistsError):
                package_windows.package(exe, revision, one)
            with self.assertRaisesRegex(ValueError, 'revision'):
                package_windows.package(exe, '2' * 40, self.root / 'bad.zip')
            (folder / 'THIRD-PARTY-NOTICES.txt').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'notices'):
                package_windows.package(exe, revision, self.root / 'bad.zip')
        self.assertFalse((self.root / 'bad.zip').exists())
        self.assertEqual(one.read_bytes(), two.read_bytes())
        with ZipFile(one) as z:
            self.assertEqual(z.read(exe.name), original)
            self.assertEqual(z.read('config/app.json'), source['config/server.json'])
            self.assertEqual(z.getinfo(exe.name).date_time, (1980, 1, 1, 0, 0, 0))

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
                                       'ZANDESK_CHECK_RESOURCES': 'unlocked',
                                       'LLD_REPRODUCE': 'unlocked', 'LLD_IN_TEST': 'unlocked',
                                       'ZANDESK_DEPS_FILE': 'unlocked', 'ZANDESK_VERBOSE': 'unlocked',
                                       'LLVM_ROOT': 'unlocked', 'ZAN_RUNTIME_CACHE_DIR': 'unlocked'}):
            env = release_client.environment(self.sdk, self.root)
        self.assertNotIn('unlocked', env.values())
        self.assertEqual(env['OUT_DIR'], 'build')

    def test_nested_notices_and_empty_sdk_license(self):
        folder = self.sdk / 'packages/Example/src/sub'
        folder.mkdir(parents=True)
        notice = folder / 'NOTICE.txt'
        notice.write_bytes(b'embedded credit')
        (folder / 'LicenseClient.zan').write_bytes(b'private source')
        (folder / 'NOTICE-Helper.zan').write_bytes(b'private source')
        (folder / 'LICENSE-driver.dll').write_bytes(b'private library')
        self.assertTrue(zan_sdk.is_notice(folder / 'LICENSE-driver.md'))
        record = release_client.notices(self.sdk, self.lock, self.root, '1' * 40)
        self.assertEqual(record['additionalNotices'], [
            dict(path='packages/Example/src/sub/NOTICE.txt', sha256=sha256(notice.read_bytes()).hexdigest())])
        data = (self.root / 'THIRD-PARTY-NOTICES.txt').read_bytes()
        self.assertIn(b'embedded credit', data)
        self.assertNotIn(b'private source', data)
        self.assertNotIn(b'private library', data)
        notice.write_bytes(b' ')
        with self.assertRaisesRegex(ValueError, 'empty SDK notice'):
            release_client.notices(self.sdk, self.lock, self.root, '1' * 40)
        (self.sdk / 'LICENSE').write_bytes(b'')
        with self.assertRaisesRegex(ValueError, 'empty SDK license'):
            release_client.notices(self.sdk, self.lock, self.root, '1' * 40)

    def test_compiler_input_scope_and_stability(self):
        source = self.root / 'source'
        manifest = self.root / 'desktop.deps'
        app = [source / name for name in ('client/Desktop.zan', 'client/DeskSession.zan', 'helper/MouseOutput.zan')]
        paths = app + [self.sdk / name for name in ('packages/Example/src/A.zan', 'stdlib/IO.zan',
                                                    'src/runtime/Runtime.zan', 'src/accel/Fast.zan')]
        outside = self.root / 'foreign.zan'
        for path in paths + [outside]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture')

        def check(values):
            manifest.write_text(''.join(str(p) + '\n' for p in values), encoding='utf8')
            return inventory.compiler_inputs(manifest, source, self.sdk)

        result = check(paths)
        self.assertEqual(result, check(reversed(paths)))
        self.assertEqual(result['packages']['Example']['files'], 1)
        self.assertEqual(set(result['groups']), {'application', 'stdlib', 'runtime', 'accel'})
        self.assertNotIn(str(self.root), str(result))
        for bad in ([], app, paths[1:], paths + [paths[0]], paths + [outside], paths + [self.sdk / 'LICENSE'],
                    paths + ['../outside.zan'], paths + [source / 'client/missing.zan']):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check(bad)

    def test_android_self_lookup_requires_both_reviewed_inputs_and_one_active_call(self):
        glue, native = loader_sources.GLUE, loader_sources.NATIVE
        paths = {glue: self.root / 'Glue.zan', native: self.root / 'Native.zan'}
        code = (b'#if ANDROID\nAndroidNative.Dlopen(Marshal.ReadIntPtr(block, 48), 6);\n'
                b'// AndroidNative.Dlopen(fake, 6);\n#endif\n')
        paths[glue].write_bytes(code)
        paths[native].write_bytes(b'public static extern nint Dlopen(nint fileName, int flags);')
        lock = {key: sha256(path.read_bytes()).hexdigest() for key, path in paths.items()}

        def review(files=paths, target='android', expected=lock):
            return loader_sources.review(files, ['libmain.so'], target=target, android_lookup=expected)

        for step in ('android', 'android-x64'):
            result = review(target=step)
            self.assertEqual(result['unmatched'], ['libmain.so'])
            self.assertEqual(result['unresolvedCount'], 0)
            self.assertEqual(result['sources'][glue]['calls'], [
                dict(api='AndroidNative.Dlopen', line=2, kind='selfLookup', flags=['RTLD_NOW', 'RTLD_NOLOAD'])])
        self.assertEqual(review(expected=None)['unresolvedCount'], 1)
        self.assertEqual(review(target='linux', expected=None)['inactiveCount'], 1)
        for key in paths:
            with self.assertRaisesRegex(ValueError, 'source missing'):
                review({key: paths[key]})
            with self.assertRaisesRegex(ValueError, 'source missing'):
                review(expected={**lock, key: '0' * 64})
        extra = self.root / 'Extra.zan'
        extra.write_bytes(b'AndroidNative . Dlopen(other, 6);\n')
        with self.assertRaisesRegex(ValueError, 'lookup call'):
            review({**paths, 'source/Extra.zan': extra})
        changed = code.replace(b', 6);', b', 2);')
        paths[glue].write_bytes(changed)
        with self.assertRaisesRegex(ValueError, 'lookup arguments'):
            review(expected={**lock, glue: sha256(changed).hexdigest()})

    def test_android_entry_symbols_require_correct_image_and_distinct_global_functions(self):
        def symbol(name):
            return dict(Symbol=dict(Name=dict(Name=name), Binding=dict(Name='Global'),
                                    Type=dict(Name='Function'), Other=dict(Value=0),
                                    Section=dict(Name='Undefined' if '@' in name else '.text')))

        symbols = [symbol(name) for name in ('dladdr@LIBC', 'dlopen@LIBC', 'dlsym@LIBC',
                                              'ANativeActivity_onCreate', 'android_main', 'main')]
        summary = dict(Format='elf64-x86-64', LoadName='libmain.so')
        with patch.object(android_client.subprocess, 'run') as run:
            def inspect(entries=symbols, image=summary):
                run.return_value.stdout = json.dumps([dict(FileSummary=image, DynamicSymbols=entries)]).encode()
                run.return_value.stderr = b''
                return android_client.inspect_lookup('reader', b'fixture', 'elf64-x86-64', {})

            record = inspect()
            self.assertEqual(record['nativeSHA256'], sha256(b'fixture').hexdigest())
            self.assertEqual(record['exports'], ['ANativeActivity_onCreate', 'android_main', 'main'])
            for image in (dict(summary, LoadName='other.so'), dict(summary, Format='elf64-littleaarch64')):
                with self.assertRaisesRegex(ValueError, 'lookup image'):
                    inspect(image=image)
            for missing in symbols:
                with self.assertRaisesRegex(ValueError, 'missing Android entry'):
                    inspect([s for s in symbols if s != missing])
            for extra in (symbol('dlopen'), symbol('main'), symbol('main@LIBC')):
                with self.assertRaisesRegex(ValueError, 'unexpected Android entry'):
                    inspect([*symbols, extra])
            for index, field, value in [(0, 'Section', '.text'), (-1, 'Section', 'Undefined'),
                                        (-1, 'Type', 'Object'), (1, 'Binding', 'Weak'), (-1, 'Other', 2)]:
                with patch.dict(symbols[index]['Symbol'][field], {'Value' if field == 'Other' else 'Name': value}), \
                        self.assertRaisesRegex(ValueError, 'unexpected Android entry'):
                    inspect()

    def test_android_controller_excludes_desktop_backends(self):
        android_client.check_controller_binary(b'libandroid.so\0libEGL.so\0DISPLAY')
        for name in (b'libxcb.so.1', b'libxcb-randr.so.0', b'xcb_connect', b'xcb_get_image_reply',
                     b'xcb_randr_get_monitors', b'libXtst.so.6', b'libX11.so.6'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'X11 backend'):
                android_client.check_controller_binary(b'\0' + name + b'\0')

    def test_loader_source_review_resolves_constants_literals_and_reviewed_buffers(self):
        paths = {}
        files = {
            'source/client/Frames.Mac.zan': (
                'private const string Quartz = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics";\n'
                'nint a = Interop.Load(Frames.Quartz);\n'
                'nint b = Interop.Load("libGL.dylib");\n'
                '// Interop.Load("ignored.dylib")\n'),
            'sdk/src/runtime/io/rt_io_addr.zan': (
                '[DllImport("kernel32", EntryPoint = "LoadLibraryW")]\n'
                'private static extern nint WinLoadLibraryW(nint name);\n'
                'nint a = WinLoadLibraryW(lnp);\n'),
            'sdk/stdlib/System/Interop/Interop.zan': (
                'public static nint Load(string name) { return Pal.Library.LoadLibrary(name); }\n'
                'public static string Map(string name) { return Pal.Library.MapLibraryName(name); }\n'),
        }
        for relative, text in files.items():
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf8')
            paths[relative] = path
        result = loader_sources.review(
            paths,
            ['/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics', 'libGL.dylib',
             'crypt32.dll'],
            {'src/runtime/io/rt_io_addr.zan': dict(sha256='a' * 64, candidates=['crypt32.dll'])})
        self.assertEqual(result['unmatched'], [])
        self.assertEqual(result['unresolvedCount'], 0)
        self.assertEqual(result['inactiveCount'], 0)
        self.assertEqual(result['matched'], [
            '/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics', 'crypt32.dll', 'libGL.dylib'])
        self.assertNotIn(str(self.root), json.dumps(result))
        source_calls = result['sources']['source/client/Frames.Mac.zan']['calls']
        self.assertEqual([call['kind'] for call in source_calls], ['constant', 'literal'])
        buffer_calls = result['sources']['sdk/src/runtime/io/rt_io_addr.zan']['calls']
        self.assertEqual(buffer_calls[0]['kind'], 'reviewedBuffer')

    def test_loader_source_review_keeps_unresolved_dynamic_arguments_visible(self):
        path = self.root / 'source/Frames.zan'
        path.parent.mkdir(parents=True)
        path.write_text('nint lib = Interop.Load(name + suffix);\n', encoding='utf8')
        result = loader_sources.review({'source/Frames.zan': path}, [])
        self.assertEqual(result['unresolvedCount'], 1)
        self.assertEqual(result['sources']['source/Frames.zan']['calls'][0]['kind'], 'unresolved')
        self.assertEqual(loader_sources.review(
            {'source/Frames.zan': path}, [], target='linux')['unresolvedCount'], 1)

    def test_loader_sources_follow_release_platform_and_architecture(self):
        path = self.root / 'Loader.zan'
        path.write_text('''
/* #if WINDOWS
#endif
*/
string example = "Interop.Load(\\"ignored\\")";
#if LINUX && !ANDROID && !OHOS
    Interop.Load("libxcb.so.1");
#elif ANDROID && LINUX // both defined
    #if ARM64
        Interop.Load("arm" + ".so");
    #else
        Interop.Load("x64.so");
    #endif
#elif (MACOS || IOS) && ARM64
    #if IOS
        Interop.Load("ios");
    #else
        Interop.Load("mac-arm");
    #endif
#elif APPLE && X86_64
    Interop.Load("mac-x64");
#else
    WinLoadLibraryW("win.dll");
#endif
Interop.MapLibraryName("mapped");
''', encoding='utf8')
        expected = {'desktop': 'win.dll', 'linux-objects': 'libxcb.so.1', 'android': 'arm.so',
                    'android-x64': 'x64.so', 'macos-arm64': 'mac-arm', 'macos-x64': 'mac-x64',
                    'ios': 'ios'}
        for target, name in expected.items():
            with self.subTest(target=target):
                result = loader_sources.review({'source/Loader.zan': path},
                                               [*expected.values(), 'mapped', 'ignored'], target=target)
                self.assertEqual(result['matched'], [name])
                self.assertEqual(result['inactiveCount'], 6)
                self.assertEqual(result['unresolvedCount'], 0)
                sites = result['sources']['source/Loader.zan']['calls']
                self.assertEqual([s['candidate'] for s in sites if 'candidate' in s], [name])

    def test_loader_sources_scope_driver_define_to_reviewed_runtime_file(self):
        relative = 'sdk/src/runtime/io/rt_io_sched_worker.zan'
        path = self.root / 'worker.zan'
        data = b'#if ZAN_CO_DRIVER\n#if WINDOWS\nWinLoadLibraryA((nint)"winmm.dll");\n#endif\n#endif\n'
        path.write_bytes(data)
        key = relative, sha256(data).hexdigest()
        with patch.dict(loader_sources.FILE_DEFINES, {key: {'ZAN_CO_DRIVER'}}):
            def review(target, name=relative):
                return loader_sources.review({name: path}, ['winmm.dll'], target=target)

            self.assertEqual(review('desktop')['matched'], ['winmm.dll'])
            self.assertEqual(review('android')['inactiveCount'], 1)
            self.assertEqual(review('desktop', 'source/worker.zan')['unresolvedCount'], 1)
            path.write_bytes(data + b'\n')
            self.assertEqual(review('desktop')['unresolvedCount'], 1)
            self.assertEqual(review('desktop')['matched'], [])

    def test_loader_sources_keep_unknown_branches_open_for_review(self):
        path = self.root / 'Loader.zan'
        for expr in ('NEW_FEATURE', 'LINUX == 1', '(ANDROID', ''):
            path.write_text(f'''#if {expr}
Interop.Load("a");
#elif WINDOWS
Interop.Load("b");
#else
Interop.Load("c");
#endif
Interop.Load("d" + suffix);
''', encoding='utf8')
            result = loader_sources.review({'source/Loader.zan': path}, list('abcd'), target='android')
            self.assertEqual(result['matched'], [])
            self.assertEqual(result['inactiveCount'], 1)
            self.assertEqual(result['unresolvedCount'], 3)
            self.assertEqual([s['kind'] for s in result['sources']['source/Loader.zan']['calls']],
                             ['unknownBranch', 'inactiveBranch', 'unknownBranch', 'unresolved'])

    def test_reader_pin_and_dependency_drift(self):
        path = self.root / 'llvm-readobj.exe'
        path.write_bytes(b'test')
        lock = dict(version='19.1.5', sha256=sha256(path.read_bytes()).hexdigest())
        with patch.object(inventory.shutil, 'which', return_value=str(path)), \
                patch.object(inventory.subprocess, 'check_output', return_value='LLVM version 19.1.5\n') as run:
            self.assertEqual(inventory.reader(lock), path.resolve())
            run.return_value = 'LLVM version 19.1.50\n'
            with self.assertRaisesRegex(ValueError, 'version'):
                inventory.reader(lock)
            path.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                inventory.reader(lock)
            self.assertEqual(run.call_count, 2)

        lock = {'neededLibraries': {'android': ['libc.so']}}
        output = b'Format: elf64-littleaarch64\nNeededLibraries [\n  libc.so\n]\n'
        apk = self.root / 'ZanDesk.apk'
        with ZipFile(apk, 'w') as z:
            z.writestr('lib/arm64-v8a/libmain.so', b'native')
            z.writestr('classes.dex', b'dex')
        with patch.object(inventory.subprocess, 'run') as run:
            run.return_value.stdout = output
            run.return_value.stderr = b''
            record = inventory.inspect(path, apk.name, apk.read_bytes(), lock)
            self.assertEqual(run.call_args.kwargs['input'], b'native')
            self.assertEqual(record['sha256'], sha256(b'native').hexdigest())
            for bad in (b'', output * 2, output.replace(b'libc.so', b'libc.so\n  unexpected.so'),
                        output.replace(b'elf64-littleaarch64', b'elf64-x86-64')):
                run.return_value.stdout = bad
                with self.assertRaises(ValueError):
                    inventory.inspect(path, apk.name, apk.read_bytes(), lock)
            with self.assertRaisesRegex(ValueError, 'native payload'):
                inventory.inspect(path, 'ZanDesk-x64.apk', apk.read_bytes(), lock)

    def test_link_evidence_is_relative_and_pins_hashes(self):
        log = self.root / 'link.log'
        sdk = self.root / 'sdk'
        source = self.root / 'source'
        for path in (sdk / 'build/lib.a', source / 'build.o', self.root / 'rt/generated.a'):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(path.name.encode())
        log.write_text('[link] clang -o app '
                       f'"{sdk}/build/lib.a" build.o "{self.root}/rt/generated.a" '
                       '-lSystem -Wl,-dead_strip\n', encoding='utf8')
        with patch.object(inventory.subprocess, 'run') as run:
            run.return_value.stdout = 'module.o\nmodule.o\n'
            run.return_value.stderr = ''
            record = inventory.link_evidence(log, source, sdk)
            self.assertEqual(run.call_count, 2)
        self.assertEqual(record['inputs'][0]['members'], ['module.o', 'module.o'])
        self.assertEqual(record['inputs'][2]['sha256'], sha256(b'build.o').hexdigest())
        self.assertEqual([item['location'] for item in record['inputs']],
                         ['generated/generated.a', 'sdk/build/lib.a', 'source/build.o'])
        self.assertEqual(record['flags'], ['-Wl,-dead_strip', '-lSystem'])
        bad = self.root / 'bad.log'
        bad.write_text('[link] clang -o app missing.a\n', encoding='utf8')
        with self.assertRaises(FileNotFoundError):
            inventory.link_evidence(bad, source, sdk)
        bad.write_text('[link] clang -o app -lSystem\n', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'missing verbose'):
            inventory.link_evidence(bad, source, sdk)

    def test_android_archive_and_link_boundaries(self):
        source = self.root / 'src'
        (source / 'build').mkdir(parents=True)
        (source / 'build/output.so').write_bytes(b'output')
        (source / 'libmain.so').write_bytes(b'soname')
        archive = self.root / 'toolchain/android-arm64/libc++abi.a'
        archive.parent.mkdir(parents=True)
        archive.write_bytes(b'archive')
        log = self.root / 'android.log'
        log.write_text('[link] ld.lld -soname libmain.so -o build/output.so build/output.so.o '
                       f'"{archive}" -landroid\n', encoding='utf8')
        with patch.object(inventory.subprocess, 'run') as run:
            run.return_value.stdout = 'cxa_guard.cpp.o\n'
            run.return_value.stderr = ''
            record = inventory.link_evidence(log, source, self.sdk)
            self.assertEqual(run.call_args.args[0], [self.sdk / 'build/llvm-ar.exe', 't', archive])
        expected = dict(inputs=['toolchain/libc++abi.a'], flags=['-landroid'])
        inventory.validate_links('ZanDesk.apk', record, expected)
        for changes in (dict(flags=[]), dict(inputs=record['inputs'] * 2), dict(inputs=[])):
            with self.assertRaises(ValueError):
                inventory.validate_links('ZanDesk.apk', {**record, **changes}, expected)
        item = record['inputs'][0]
        for changes in (dict(location='sdk/../lib.a'), dict(location='toolchain//lib.a'),
                        dict(members=[]), dict(members=['../file.o']), dict(sha256='invalid')):
            with self.assertRaisesRegex(ValueError, 'invalid'):
                inventory.validate_links('ZanDesk.apk', dict(record, inputs=[{**item, **changes}]), expected)
        other = self.root / 'unrelated.o'
        other.write_bytes(b'other')
        log.write_text(f'[link] ld.lld "{other}"\n', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'outside approved'):
            inventory.link_evidence(log, source, self.sdk)

    def test_link_evidence_validation(self):
        name = 'ZanDesk.exe'
        deps = {'reader': {'version': '19.1.5', 'sha256': 'a' * 64},
                'availablePackages': [{'name': 'Example'}],
                'buildOutputs': {name: {'native': {
                    'member': '', 'format': 'COFF-x86-64', 'sha256': 'b' * 64,
                    'neededLibraries': ['x']},
                    'compilerInputs': {'groups': {'application': {'files': 1, 'pathsSHA256': 'c' * 64},
                                                  'stdlib': {'files': 1, 'pathsSHA256': 'd' * 64}},
                                       'packages': {'Example': {'files': 1, 'pathsSHA256': 'e' * 64}}},
                    'linkEvidence': {'inputs': [{'location': 'sdk/build/lib.a', 'sha256': 'f' * 64,
                                                 'members': ['a.o']}],
                                     'flags': []}}}}
        lock = {'reader': deps['reader'],
                'linkEvidence': {'windows': dict(inputs=['sdk/build/lib.a'], flags=[])},
                'neededLibraries': {'windows': ['x']}}
        with patch.object(inventory, 'native', return_value=b'native'):
            deps['buildOutputs'][name]['native']['sha256'] = sha256(b'native').hexdigest()
            inventory.validate(deps, {name: b'native'}, lock)
            deps['buildOutputs'][name]['linkEvidence']['inputs'][0]['location'] = 'D:/absolute.a'
            with self.assertRaisesRegex(ValueError, 'invalid client link evidence'):
                inventory.validate(deps, {name: b'native'}, lock)

    def test_lld_private_capture(self):
        path = self.root / 'link.tar'
        def write(names):
            with tarfile.open(path, 'w') as tar:
                for name in names:
                    item = tarfile.TarInfo(name)
                    data = b'-o result\nD/build/lib.a\n-L D/build\n' if name.endswith('.txt') else b'archive'
                    item.size = len(data)
                    tar.addfile(item, BytesIO(data))
        names = ['link/response.txt', 'link/D/build/lib.a']
        write(names)
        files, args = lld_trace.inputs(path)
        self.assertEqual(files, {'lib.a': b'archive'})
        self.assertEqual(args, ['-o', 'result', 'lib.a', '-L.'])
        with patch.object(lld_trace.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'command drift'):
                lld_trace.replay(path, self.sdk, 'apple', '0' * 64, bytes)
            run.assert_not_called()
        for extra in ('link/else/LIB.a', 'link/../obj.o', 'link/C:/x\\bad.o', '/absolute.o'):
            write(names + [extra])
            with self.assertRaisesRegex(ValueError, 'unexpected LLD'):
                lld_trace.inputs(path)

    def test_lld_member_formats(self):
        files = {'lib.a': b'archive', 'unused.a': b'archive', 'obj.o': b'obj'}
        for system, text in (('windows', 'ld.lld: Reading obj.o\nld.lld: Loaded lib.a(a.o) for f'),
                             ('apple', '_f forced load of lib.a(a.o)'),
                             ('android', 'obj.o\nlib.a(a.o)')):
            self.assertEqual(lld_trace.members(system, files, text), {'lib.a': ['a.o'], 'unused.a': []})
            for bad in ('', text.replace('lib.a', 'other.a'), text.replace('a.o', '../a.o')):
                with self.assertRaises(ValueError):
                    lld_trace.members(system, files, bad)

    def test_lld_program_and_library_binding(self):
        files = {'lib.a': b'archive', 'libandroid.so': b'stub'}
        explicit = dict(inputs=[dict(location='generated/lib.a', sha256=sha256(b'archive').hexdigest(),
                                     members=['used.o', 'unused.o'])], flags=['-landroid'])
        selected = {'lib.a': ['used.o']}
        args = (self.root, self.sdk, 'android', dict(commandSHA256='0' * 64), explicit)
        with patch.object(lld_trace, 'replay', return_value=(b'program', files, selected)):
            trace = lld_trace.evidence(*args, b'program', bytes)
            self.assertEqual(trace['resolvedLibraries']['-landroid']['file'], 'libandroid.so')
            name = 'ZanDesk.apk'
            expected = dict(inputs=['generated/lib.a'], flags=explicit['flags'],
                            lldReplay={name: dict(traceSHA256=lld_trace.digest(trace))})
            inventory.validate_links(name, dict(explicit, trace=trace), expected)
            with patch.dict(explicit['inputs'][0], sha256='0' * 64), \
                    self.assertRaisesRegex(ValueError, 'archive checksum'):
                inventory.validate_links(name, dict(explicit, trace=trace), expected)
            with self.assertRaisesRegex(ValueError, 'trace drift'):
                inventory.validate_links(name, explicit, expected)
            with self.assertRaisesRegex(ValueError, 'differs from native'):
                lld_trace.evidence(*args, b'changed', bytes)
            files['libandroid.a'] = b'ambiguous'
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                lld_trace.evidence(*args, b'program', bytes)
            files['lib.a'] = b'changed'
            with self.assertRaisesRegex(ValueError, 'explicit input'):
                lld_trace.evidence(*args, b'program', bytes)

    def test_apple_load_table_and_plist_binding(self):
        lock = json.loads((release_client.ROOT / 'platforms.lock.json').read_bytes())['clientInventory']['payload']['appleBuild']
        loader = struct.pack('<3I20s', 14, 32, 12, b'/usr/lib/dyld')
        library = struct.pack('<6I32s', 12, 56, 24, 0, 1356 << 16, 1 << 16, b'/usr/lib/libSystem.B.dylib')

        def image(cpu, *records):
            table = b''.join(records)
            return struct.pack('<8I', 0xfeedfacf, cpu, 0, 2, len(records), len(table), 0, 0) + table

        for name, (system, cpu) in apple_client.TARGETS.items():
            ios = system == 'ios'
            key = 'MinimumOSVersion' if ios else 'LSMinimumSystemVersion'
            major = 15 if ios else 11
            info = dict(CFBundleExecutable='ZanDesk', **{key: f'{major}.0'})
            plist = plistlib.dumps(info)
            version = struct.pack('<8I', 50, 32, 2 if ios else 1, major << 16, major << 16, 1, 4, 0x140108)
            binary = image(cpu, loader, version, library)
            result = apple_client.evidence(name, binary, plist, lock)
            self.assertEqual(result['system'], system)
            self.assertEqual(result['sdk'], info[key])
            self.assertEqual(result['libraries'], lock['libraries'])
            for bad in (b'', binary[:-1], image(cpu + 1, loader, version, library),
                        image(cpu, loader, version, library, loader), image(cpu, loader, library),
                        image(cpu, version, library), image(cpu, loader, version, version, library),
                        image(cpu, loader, version, library, struct.pack('<2I', 0x8000001c, 8)),
                        image(cpu, loader, version, library.replace(b'libSystem', b'libSample')),
                        image(cpu, loader, version, library, library),
                        image(cpu, loader, version, library[:4] + bytes(4) + library[8:]),
                        image(cpu, loader[:8] + bytes(4) + loader[12:], version, library),
                        image(cpu, loader[:-1] + b'x', version, library)):
                with self.assertRaises(ValueError):
                    apple_client.evidence(name, bad, plist, lock)
            for position in (8, 12, 16, 20, 24, 28):
                changed = bytearray(version)
                changed[position] ^= 1
                with self.assertRaises(ValueError):
                    apple_client.evidence(name, image(cpu, loader, changed, library), plist, lock)
            for field in (key, 'CFBundleExecutable'):
                with self.assertRaisesRegex(ValueError, 'minimum OS'):
                    apple_client.evidence(name, binary, plistlib.dumps({**info, field: 'different'}), lock)

    def test_apple_stub_inventory_per_platform(self):
        log = self.root / 'apple.log'
        stubs = {target: [f'sdk/toolchain/{target}/libc++abi.tbd'] for target in ('ios', 'macos')}
        expected = dict(inputs=[], flags=[], stubs=stubs)
        for target, name, wrong in (('ios', 'ZanDesk.ipa', 'ZanDesk-macos-x64.zip'),
                                    ('macos', 'ZanDesk-macos-arm64.zip', 'ZanDesk.ipa')):
            path = self.root / stubs[target][0]
            path.write_bytes(target.encode())
            log.write_text(f'[link] ld.lld -flavor darwin "{path}"\n', encoding='utf8')
            evidence = inventory.link_evidence(log, self.root / 'src', self.sdk)
            inventory.validate_links(name, evidence, expected)
            self.assertEqual(evidence['inputs'][0]['sha256'], sha256(target.encode()).hexdigest())
            with self.assertRaisesRegex(ValueError, 'input drift'):
                inventory.validate_links(wrong, evidence, expected)

    def test_linux_tool_path_and_content_are_both_pinned(self):
        tool = self.sdk / 'ld'
        tool.write_bytes(b'fixture')
        expected = dict(file='ld', sha256=sha256(b'fixture').hexdigest())
        self.assertEqual(linux_client.tool_file(tool, expected, self.sdk), expected)
        for change in (dict(file='other'), dict(sha256='f' * 64)):
            with self.assertRaisesRegex(ValueError, 'path or checksum'):
                linux_client.tool_file(tool, {**expected, **change}, self.sdk)
        with self.assertRaisesRegex(ValueError, 'unexpected Ubuntu tool path'):
            linux_client.tool_file(tool, expected, self.sdk / 'build')
        tool.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'path or checksum'):
            linux_client.tool_file(tool, expected, self.sdk)

    def test_linux_tool_package_ownership_and_installation(self):
        paths = {'/usr/bin/ld': 'ld', '/usr/bin/strip': 'strip'}
        files = ['binutils: ' + path for path in paths]
        versions = ['binutils=installed=2.42']
        with patch.object(linux_client, 'query_tool', side_effect=[files, versions]):
            self.assertEqual(linux_client.tool_packages(paths),
                             ({'ld': 'binutils', 'strip': 'binutils'}, {'binutils': '2.42'}))
        for bad in (files[:-1], files * 2, files + ['other: /tmp/ld'], ['a, b: /usr/bin/ld']):
            with patch.object(linux_client, 'query_tool', side_effect=[bad]), self.assertRaises(ValueError):
                linux_client.tool_packages(paths)
        for bad in ([], versions * 2, ['other=installed=2.42'], ['binutils=unpacked=2.42'],
                    ['binutils=installed=']):
            with patch.object(linux_client, 'query_tool', side_effect=[files, bad]), self.assertRaises(ValueError):
                linux_client.tool_packages(paths)

    def test_linux_tool_check_requires_complete_lock_before_probes(self):
        tools = {name: {} for name in linux_client.PROGRAMS + linux_client.GCC_HELPERS}
        with patch.object(linux_client, 'query_tool') as probe:
            for key in tools:
                with self.assertRaisesRegex(ValueError, 'incomplete Ubuntu tool lock'):
                    linux_client.verify_tools({'files': {k: v for k, v in tools.items() if k != key}})
            with patch.object(linux_client, 'tool_file', side_effect=ValueError('drift')), \
                    self.assertRaisesRegex(ValueError, 'drift'):
                linux_client.verify_tools({'files': tools})
            probe.assert_not_called()

    def test_linux_link_trace(self):
        root = self.root / 'lib'
        root.mkdir()
        system = root / 'libc_nonshared.a'
        system.write_bytes(b'system')
        lines = ['gui.o', *linux_client.OBJECTS, '(libzancrypto.a)first.o',
                 str(system), f'({system})atexit.oS', str(system)]
        trace = linux_client.link_trace('\n'.join(lines), root)
        self.assertEqual(trace['systemFiles'], {'system/libc_nonshared.a': sha256(b'system').hexdigest()})
        self.assertEqual(trace['extractedMembers'], {
            'runtime/libzancrash.a': [], 'runtime/libzantimer.a': [],
            'runtime/libzancrypto.a': ['first.o'], 'system/libc_nonshared.a': ['atexit.oS']})
        for bad in (lines[1:], lines + ['(other.a)extra.o'], lines + ['(libzancrypto.a)../extra.o'],
                    lines + [str(self.sdk / 'LICENSE')], lines + ['untracked.o'], lines + ['(gui.o)extra.o']):
            with self.assertRaises(ValueError):
                linux_client.link_trace('\n'.join(bad), root)

    def test_linux_trace_drift_and_member_coverage(self):
        archive = 'runtime/libzancrypto.a'
        trace = dict(systemFiles={'system/libdl.a': 'a' * 64}, extractedMembers={archive: ['first.o']})
        expected = dict(inputs=[archive], flags=[], trace=trace)
        record = dict(location=archive, sha256='b' * 64, members=['first.o', 'unused.o'])
        evidence = dict(inputs=[record], flags=[])
        for bad in (None, dict(trace, systemFiles={}), dict(trace, extractedMembers={archive: []})):
            with self.assertRaisesRegex(ValueError, 'trace drift'):
                inventory.validate_links('ZanDesk', dict(evidence, trace=bad), expected)
        evidence['trace'] = trace
        inventory.validate_links('ZanDesk', evidence, expected)
        with patch.dict(trace['extractedMembers'], {archive: ['first.o', 'first.o']}):
            with self.assertRaisesRegex(ValueError, 'extracted member'):
                inventory.validate_links('ZanDesk', evidence, expected)
            with patch.dict(record, members=['first.o', 'first.o']):
                inventory.validate_links('ZanDesk', evidence, expected)
        tools = {'versions': {'ld': '2.42'}}
        locked = dict(expected, tools=tools)
        inventory.validate_links('ZanDesk', dict(evidence, tools=tools), locked)
        for bad in (evidence, dict(evidence, tools={'versions': {'ld': '2.41'}})):
            with self.assertRaisesRegex(ValueError, 'tool drift'):
                inventory.validate_links('ZanDesk', bad, locked)
        record['members'] = ['unused.o']
        with self.assertRaisesRegex(ValueError, 'extracted member'):
            inventory.validate_links('ZanDesk', evidence, expected)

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

    def test_android_notice_sources(self):
        lock = {'buildTools': '1', 'platform': 'android-35', 'sdk': {}, 'platformFiles': {},
                'toolchainSHA256': {}}
        for group, part in [('sdk', 'build-tools/1'), ('platformFiles', 'platforms/android-35')]:
            for name in android_client.TOOL_FILES[group]:
                if name.endswith('NOTICE.txt'):
                    path = self.root / part / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'build notice')
                    lock[group][name] = sha256(b'build notice').hexdigest()
        content = b'/* Copyright fixture. License text. */\nint unrelated;'
        for arch in ('android-arm64', 'android-x64'):
            for ext in ('c', 'h'):
                lock['toolchainSHA256'][f'{arch}/android_native_app_glue.{ext}'] = sha256(content).hexdigest()
        args = lock, self.root, self.root, '1' * 40
        with patch.object(android_notices.subprocess, 'check_output', return_value=content) as command:
            report, texts = android_notices.collect(*args)
            self.assertEqual(len(report['sdkBuildNotices']), 4)
            self.assertEqual(len(report['nativeSourceHeaders']), 4)
            self.assertEqual(set(texts.values()), {b'build notice', content.splitlines()[0]})
            command.return_value = content + b'changed'
            with self.assertRaisesRegex(ValueError, 'header mismatch'):
                android_notices.collect(*args)
            path.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'notice mismatch'):
                android_notices.collect(*args)

    def test_android_review_separates_generated_and_linked_archives(self):
        evidence = dict(inputs=[dict(location='toolchain/a.so', sha256='a'),
                                dict(location='generated/b.a', sha256='b')],
                        trace=dict(resolvedLibraries={'-la': dict(file='a.so', sha256='a')},
                                   archiveSHA256={'b.a': 'b', 'c.a': 'c'},
                                   extractedMembers={'b.a': ['b.o'], 'c.a': []}))
        hashes = {'android-x64/a.so': 'a', 'android-x64/c.a': 'c'}
        record = android_notices.linked_files(evidence, 'android-x64', hashes)
        self.assertEqual(record['sysrootSHA256'], {'a.so': 'a', 'c.a': 'c'})
        self.assertEqual(record['generatedSHA256'], {'b.a': 'b'})
        with self.assertRaisesRegex(ValueError, 'sysroot'):
            android_notices.linked_files(evidence, 'android-arm64', hashes)
        evidence['trace']['archiveSHA256']['b.a'] = 'changed'
        with self.assertRaisesRegex(ValueError, 'generated archive'):
            android_notices.linked_files(evidence, 'android-x64', hashes)
        evidence['trace']['resolvedLibraries']['-la']['sha256'] = 'changed'
        with self.assertRaisesRegex(ValueError, 'resolution'):
            android_notices.linked_files(evidence, 'android-x64', hashes)

    def test_android_version_metadata(self):
        lock = json.loads((release_client.ROOT / 'platforms.lock.json').read_bytes())['android']
        tools, platform, jdk = (self.root / name for name in ('tools', 'platform', 'jdk'))
        for folder in (tools, platform, jdk):
            folder.mkdir()
        metadata = [(tools / 'source.properties', '#Pkg.Revision=rc\nPkg.Revision=' + lock['buildTools']),
                    (platform / 'source.properties',
                     '\n'.join(f'{k}={v}' for k, v in lock['versions']['platform'].items())),
                    (jdk / 'release', '\n'.join(f'{k}="{v}"' for k, v in lock['versions']['jdk'].items()))]
        for path, text in metadata:
            path.write_text(text)
        android_client.check_versions(tools, platform, jdk, lock)
        for path, text in metadata:
            for bad in ('', text + '-changed', text + '\n' + text):
                path.write_text(bad)
                with self.assertRaisesRegex(ValueError, 'version'):
                    android_client.check_versions(tools, platform, jdk, lock)
            path.write_text(text)
        with self.assertRaisesRegex(ValueError, 'version lock'):
            android_client.check_versions(tools, platform, jdk, dict(lock, platform='android-34'))

    def test_android_toolchain_before_and_after_build(self):
        inputs = {'apk-shell/classes.dex': b'dex', 'android-arm64/app.o': b'arm', 'android-x64/app.o': b'x64'}
        expected = {k: sha256(v).hexdigest() for k, v in inputs.items()}

        def archive(items):
            stream = BytesIO()
            with ZipFile(stream, 'w') as z:
                for k, v in items:
                    z.writestr('toolchain/' + k, v)
            return stream.getvalue()

        root = self.root / 'extracted'
        for bad in ({}, {'apk-shell/classes.dex': b'dex'}, {**inputs, 'extra': b'file'},
                    {**inputs, 'android-arm64/app.o': b'x64'}, {**inputs, 'apk-shell/classes.dex': b''}):
            with self.assertRaisesRegex(ValueError, 'toolchain'):
                android_client.extract_toolchain(archive(bad.items()), root, expected)
            self.assertFalse(root.exists())
        with self.assertWarns(UserWarning):
            duplicate = archive([*inputs.items(), ('apk-shell/classes.dex', b'dex')])
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            android_client.extract_toolchain(duplicate, root, expected)
        for name in ('apk-shell/../outside', 'android-x64/./app.o', 'apk-shell/a\\b'):
            with self.assertRaisesRegex(ValueError, 'invalid'):
                android_client.extract_toolchain(archive([(name, b'dex')]), root,
                                                 {name: sha256(b'dex').hexdigest()})
        android_client.extract_toolchain(archive(inputs.items()), root, expected)
        android_client.recheck_toolchain(root, expected)
        (root / 'apk-shell/classes.dex').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'during build'):
            android_client.recheck_toolchain(root, expected)

    def test_android_ephemeral_identity(self):
        with patch.dict('os.environ', {'ZAN_ANDROID_SIGNING_KEY': 'external',
                                       'ZAN_ANDROID_KEYSTORE': 'external', 'JAVA_HOME': str(self.root),
                                       'ANDROID_HOME': str(self.root), 'JAVA_TOOL_OPTIONS': 'external'}):
            env = release_client.environment(self.sdk, self.root)
        with patch.object(android_client, 'check_tools'), patch.object(android_client, 'extract_toolchain'), \
                patch.object(android_client.subprocess, 'check_output', return_value=b''):
            lock = {'buildTools': '36.1.0', 'platform': 'android-35', 'toolchainSHA256': {}}
            android_client.prepare(self.root, env, lock, '1' * 40, self.root)
        self.assertNotIn('external', env.values())
        self.assertEqual(Path(env['ZAN_ANDROID_SIGNING_KEY']).parent, self.root)
        self.assertNotIn('ZAN_ANDROID_KEYSTORE', env)

    def test_android_final_payload_without_intermediate_library(self):
        dex = b'Ldev/zan/zandesk/DeskAndroidEditor;'
        for name, (abi, machine) in android_client.ARCHES.items():
            shell = self.root / ('apk-shell-arm64' if machine == 183 else 'apk-shell-x64')
            shell.mkdir()
            (shell / 'classes.dex').write_bytes(dex)
            with ZipFile(self.root / (name + '.apk'), 'w') as apk:
                apk.writestr('classes.dex', dex)
                apk.writestr('AndroidManifest.xml', b'fixture')
                apk.writestr('resources.arsc', b'fixture')
                for dpi in ('mdpi', 'hdpi', 'xhdpi', 'xxhdpi', 'xxxhdpi'):
                    apk.writestr(f'res/mipmap-{dpi}-v4/ic_launcher.png', b'fixture')
                apk.writestr(f'lib/{abi}/libmain.so', b'\x7fELF\x02\x01' + bytes(10) + b'\x03\x00'
                             + machine.to_bytes(2, 'little') + b'ANativeActivity_onCreate desk-window.html '
                             b'desk-version.txt client-defaults.json assistance.svg desk-logo.png')
        with patch.object(android_client, 'check_tools', return_value=(self.root, 'java')), \
                patch.object(android_client, 'check_manifest'), \
                patch.object(android_client.subprocess, 'check_output') as command, patch('builtins.print'):
            command.return_value = 'Verified using v2 scheme (APK Signature Scheme v2): true'
            android_client.check_apks(self.root, {}, {}, '1.0.1')
            command.return_value = 'Verified using v2 scheme (APK Signature Scheme v2): false'
            with self.assertRaisesRegex(ValueError, 'signature'):
                android_client.check_apks(self.root, {}, {}, '1.0.1')
            (self.root / 'apk-shell-arm64/classes.dex').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'editor'):
                android_client.check_apks(self.root, {}, {}, '1.0.1')


if __name__ == '__main__':
    unittest.main(verbosity=2)
