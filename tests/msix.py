"""Exercise MSIX verification and output handling without invoking the Windows SDK."""
from argparse import Namespace
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import package_msix


def sample(year, extra=None):
    stream = BytesIO()
    names = ['AppxManifest.xml', '[Content_Types].xml', 'AppxBlockMap.xml', 'ZanDesk.exe']
    if extra:
        names.append(extra)
    with ZipFile(stream, 'w') as package:
        for name in names:
            package.writestr(ZipInfo(name, (year, 6, 1, 8, 30, 0)), name.encode() * 15, compress_type=ZIP_DEFLATED)
    return stream.getvalue()


class MsixTests(unittest.TestCase):
    def test_repeatable_and_lossless(self):
        before = sample(2025)
        after = package_msix.normalize_unsigned(before)
        self.assertEqual(after, package_msix.normalize_unsigned(sample(2026)))
        self.assertEqual(after, package_msix.normalize_unsigned(after))
        self.assertEqual(len(before), len(after))
        with ZipFile(BytesIO(before)) as original, ZipFile(BytesIO(after)) as package:
            self.assertEqual(original.namelist(), package.namelist())
            for item in package.infolist():
                self.assertEqual(item.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(original.read(item.filename), package.read(item))
                self.assertEqual(item.header_offset, original.getinfo(item.filename).header_offset)
                self.assertEqual(after[item.header_offset+10:item.header_offset+14], b'\0\0!\0')

    def test_reject_signed_or_ambiguous_packages(self):
        for name in ('AppxSignature.p7x', 'APPXSIGNATURE.P7X', 'zandesk.EXE'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'unsigned'):
                package_msix.normalize_unsigned(sample(2026, name))

    def test_inconsistent_headers(self):
        for offset in (0, 10, 26, 30):
            data = bytearray(sample(2026))
            data[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                package_msix.normalize_unsigned(bytes(data))

    def test_existing_output_is_preserved(self):
        with TemporaryDirectory() as temp:
            target = Path(temp) / 'keep.msix'
            target.write_bytes(b'original')
            args = Namespace(output=target, exe=Path(temp) / 'test.exe', publisher=None, update_url=None, notices=None)
            with self.assertRaises(FileExistsError):
                package_msix.build(args)
            self.assertEqual(target.read_bytes(), b'original')


class PackagingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.args = Namespace(output=self.root / 'preview.msix', exe=self.root / 'test.exe',
                              publisher='CN=Test & QA', update_url='https://example.invalid/app/', notices=None)
        self.args.exe.write_bytes(b'synthetic')
        self.report = self.root / 'preview.msix.tools.json'
        self.feed = self.root / 'ZanDesk.appinstaller'
        self.lock = json.loads((package_msix.ROOT / 'platforms.lock.json').read_bytes())
        self.spec = self.lock['windowsPackaging']
        self.sdk = self.root / self.spec['sdk'] / 'x64'
        self.sdk.mkdir(parents=True)
        for name in self.spec['sha256']:
            (self.sdk / name).write_bytes(name.encode())
            self.spec['sha256'][name] = sha256(name.encode()).hexdigest()
        self.enterContext(patch.object(package_msix, 'SDK_BIN', self.root))
        self.enterContext(patch.object(package_msix, 'file_version', return_value=self.spec['fileVersion']))
        self.run_tool = self.enterContext(patch.object(package_msix.subprocess, 'run'))
        self.enterContext(patch.object(package_msix, 'load_lock', return_value=self.lock))

    def test_exact_toolset(self):
        tool, evidence = package_msix.check_tools()
        self.assertEqual(tool, self.sdk / 'makeappx.exe')
        self.assertEqual(evidence['sha256'], self.spec['sha256'])
        self.assertEqual(evidence['tools'], self.lock['clientInventory']['payload']['tools'])
        self.assertNotIn(str(self.root), str(evidence))

    def test_missing_or_modified_sdk_files(self):
        for name in self.spec['sha256']:
            path = self.sdk / name
            path.unlink()
            with self.subTest(name=name), self.assertRaises(FileNotFoundError):
                package_msix.build(self.args)
            path.write_bytes(b'changed')
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'digest'):
                package_msix.build(self.args)
            path.write_bytes(name.encode())
        self.run_tool.assert_not_called()
        self.assertFalse(self.args.output.exists())

    def test_lock_cannot_omit_sdk_files_or_change_root(self):
        for changes in (dict(sdk='../other'), dict(sha256={})):
            with patch.dict(self.spec, changes), self.assertRaisesRegex(ValueError, 'lock'):
                package_msix.check_tools()

    def test_version_drift_before_execution(self):
        tools = self.lock['clientInventory']['payload']['tools']
        for spec, key in [(tools, k) for k in ('python', 'zlib', 'pillow')] + [(self.spec, 'fileVersion')]:
            with self.subTest(key=key), patch.dict(spec, {key: 'changed'}), self.assertRaisesRegex(ValueError, 'version'):
                package_msix.build(self.args)
        self.run_tool.assert_not_called()

    def test_outputs_checked_before_pack(self):
        for path in (self.report, self.feed):
            path.write_bytes(b'original')
            with self.assertRaises(FileExistsError):
                package_msix.build(self.args)
            self.assertEqual(path.read_bytes(), b'original')
            self.assertFalse(self.args.output.exists())
            path.unlink()
        self.args.output = self.feed
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            package_msix.build(self.args)
        self.run_tool.assert_not_called()

    def test_late_collision_rolls_back_new_files_only(self):
        self.feed.write_bytes(b'original')
        with self.assertRaises(FileExistsError):
            package_msix.write_outputs({self.args.output: b'msix', self.report: b'json', self.feed: b'new'})
        self.assertEqual(self.feed.read_bytes(), b'original')
        self.assertFalse(self.report.exists())
        self.assertFalse(self.args.output.exists())

    def test_invalid_update_location(self):
        for url in ('http://example.invalid', 'https://@example.invalid', 'https://example.invalid/#',
                    'https://example.invalid/a?b', 'https://example.invalid:65536/', 'https://example.invalid/ a',
                    'https://example.invalid/\\abc', 'https://example.invalid/\nabc'):
            self.args.update_url = url
            with self.subTest(url=url), self.assertRaises(ValueError):
                package_msix.build(self.args)
        self.args.update_url = 'https://example.invalid'
        self.args.publisher = None
        with self.assertRaises(ValueError):
            package_msix.build(self.args)
        self.run_tool.assert_not_called()

    def simulate(self, cmd, **kwargs):
        self.assertEqual(cmd[0], self.sdk / 'makeappx.exe')
        directory = cmd[cmd.index('/d') + 1]
        archive = cmd[cmd.index('/p') + 1]
        if cmd[1] == 'pack':
            files = package_msix.contents(directory)
            files.update({'AppxBlockMap.xml': b'map', '[Content_Types].xml': b'types'})
            if self.fault == 'pack':
                files['logo44.png'] = b'changed'
            with ZipFile(archive, 'w') as package:
                for name, data in files.items():
                    package.writestr(name, data)
        else:
            self.assertEqual(cmd[1], 'unpack')
            with ZipFile(archive) as package:
                for name in package.namelist():
                    if name != '[Content_Types].xml':
                        package.extract(name, directory)
            if self.fault == 'unpack':
                (directory / 'config/app.json').unlink()

    def test_content_drift_leaves_no_outputs(self):
        self.run_tool.side_effect = self.simulate
        for self.fault in ('pack', 'unpack'):
            with self.subTest(fault=self.fault), self.assertRaisesRegex(ValueError, 'mismatch'):
                package_msix.build(self.args)
            for path in (self.args.output, self.report, self.feed):
                self.assertFalse(path.exists())

    def test_report_and_update_descriptor(self):
        self.fault = None
        self.run_tool.side_effect = self.simulate
        package_msix.build(self.args)
        report = json.loads(self.report.read_bytes())
        self.assertEqual(report['unsignedSHA256'], sha256(self.args.output.read_bytes()).hexdigest())
        self.assertEqual(len(report['unpackedFiles']), 7)
        self.assertEqual(report['sha256'], self.spec['sha256'])
        feed = ET.parse(self.feed).getroot()
        self.assertEqual(feed.get('Uri'), self.args.update_url + self.feed.name)
        main = feed.find('{*}MainPackage')
        self.assertEqual(main.get('Uri'), self.args.update_url + self.args.output.name)
        self.assertEqual(main.get('Publisher'), self.args.publisher)


if __name__ == '__main__':
    unittest.main(verbosity=2)
