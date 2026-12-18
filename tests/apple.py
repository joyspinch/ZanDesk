"""Check the final Apple archives against the linker output and icon sources."""
from io import BytesIO
from pathlib import Path
import plistlib
import struct
import sys
from zipfile import ZipFile

from PIL import Image

build = Path(__file__).resolve().parents[1] / 'build'
icons = build.parent / 'icons'
version = (build.parent / 'VERSION').read_text().strip()
release = build / 'release'
if len(sys.argv) > 1:
    build = release = Path(sys.argv[1]).resolve()


def check_app(archive, root, exe, original, cpu):
    assert archive.testzip() is None
    assert len(set(archive.namelist())) == len(archive.namelist())
    info = plistlib.loads(archive.read(root + 'Info.plist'))
    assert info['CFBundleIdentifier'] == 'dev.zan.zandesk'
    assert info['CFBundleShortVersionString'] == version
    assert info['CFBundlePackageType'] == 'APPL'
    assert info['CFBundleExecutable'] == 'ZanDesk'
    assert (archive.getinfo(root + exe).external_attr >> 16) & 0o777 == 0o755
    binary = archive.read(root + exe)
    assert binary == original
    assert struct.unpack_from('<II', binary) == (0xFEEDFACF, cpu)
    assert b'desk-window.html' in binary
    assert all(p.name.encode() not in binary for p in icons.iterdir() if p.is_file())
    return info


def check_mac(arch, cpu):
    name = 'ZanDesk-macos-' + arch
    root = 'ZanDesk.app/Contents/'
    with ZipFile(release / (name + '.zip')) as archive:
        binary = (build / (name + '-bin')).read_bytes()
        info = check_app(archive, root, 'MacOS/ZanDesk', binary, cpu)
        icns = archive.read(root + 'Resources/' + info['CFBundleIconFile'])
        assert icns == (icons / 'ZanDesk.icns').read_bytes()
        assert Image.open(BytesIO(icns)).size == (1024, 1024)
        print('PASS', name, info['LSMinimumSystemVersion'], len(binary), 'bytes')


def check_ios():
    root = 'Payload/ZanDesk.app/'
    with ZipFile(release / 'ZanDesk.ipa') as archive, ZipFile(build / 'ZanDesk-raw.ipa') as raw:
        binary = raw.read(root + 'ZanDesk')
        info = check_app(archive, root, 'ZanDesk', binary, 0x0100000C)
        assert info['UIDeviceFamily'] == [1, 2]
        assert info['NSLocalNetworkUsageDescription']
        assert not any('assets/' in name for name in archive.namelist())
        for ipad, key in enumerate(('CFBundleIcons', 'CFBundleIcons~ipad')):
            files = info[key]['CFBundlePrimaryIcon']['CFBundleIconFiles']
            for points in ((20, 29, 40, 76, 83.5) if ipad else (20, 29, 40, 60)):
                base = f'AppIcon{points}x{points}'
                assert base in files
                scales = (2,) if points == 83.5 else ((1, 2) if ipad else (2, 3))
                for scale in scales:
                    name = base + (f'@{scale}x' if scale > 1 else '') + ('~ipad' if ipad else '')
                    with Image.open(BytesIO(archive.read(root + name + '.png'))) as im:
                        im.load()
                        assert im.mode == 'RGB' and im.size == (int(points * scale),) * 2, name
        print('PASS iOS/iPadOS', info['MinimumOSVersion'], len(binary), 'bytes and 17 icon slots')


if __name__ == '__main__':
    check_mac('arm64', 0x0100000C)
    check_mac('x64', 0x01000007)
    check_ios()
