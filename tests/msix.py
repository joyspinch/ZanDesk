"""Check unsigned package timestamps independently of the Windows SDK."""
from argparse import Namespace
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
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


if __name__ == '__main__':
    unittest.main(verbosity=2)
