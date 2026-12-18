"""Package ZanDesk before Apple signing. Run from the repository root."""
from io import BytesIO
from pathlib import Path
import plistlib
import struct
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def minimum_os(binary, target):
    # The SDK's IPA template can specify an older OS than the linker targets.
    magic, cpu, _, kind, commands = struct.unpack_from('<5I', binary)
    expected = 0x01000007 if target == 'macos-x64' else 0x0100000C
    if (magic, cpu, kind) != (0xFEEDFACF, expected, 2):
        raise ValueError(f'Expected a {target} Mach-O executable')
    offset = 32
    for _ in range(commands):
        cmd, size = struct.unpack_from('<II', binary, offset)
        if cmd == 0x32:  # LC_BUILD_VERSION
            platform, version = struct.unpack_from('<II', binary, offset + 8)
            if platform != (2 if target == 'ios' else 1):
                raise ValueError('Wrong Apple platform')
            major, minor, patch = version >> 16, version >> 8 & 255, version & 255
            return f'{major}.{minor}' + (f'.{patch}' if patch else '')
        offset += size
    raise ValueError('Missing Mach-O build version')


def add(archive, name, data, mode=0o644):
    entry = ZipInfo(name)
    entry.create_system = 3  # Preserve Unix executable permissions on Windows builds.
    entry.external_attr = (0o100000 | mode) << 16
    archive.writestr(entry, data, compress_type=ZIP_DEFLATED)


VERSION = Path('VERSION').read_text().strip()


def macos(target, source, archive):
    binary = source.read_bytes()
    info = dict(CFBundleIdentifier='dev.zan.zandesk', CFBundleExecutable='ZanDesk',
                CFBundleName='ZanDesk', CFBundleDisplayName='ZanDesk',
                CFBundlePackageType='APPL', CFBundleIconFile='ZanDesk.icns',
                CFBundleShortVersionString=VERSION, CFBundleVersion=VERSION,
                LSMinimumSystemVersion=minimum_os(binary, target), NSHighResolutionCapable=True,
                NSLocalNetworkUsageDescription='按邀请码发现局域网中的协助设备，或通过你指定的内网地址直连。')
    root = 'ZanDesk.app/Contents/'
    add(archive, root + 'MacOS/ZanDesk', binary, 0o755)
    add(archive, root + 'Info.plist', plistlib.dumps(info))
    add(archive, root + 'Resources/ZanDesk.icns', Path('icons/ZanDesk.icns').read_bytes())


def ios(source, archive):
    from PIL import Image
    root = 'Payload/ZanDesk.app/'
    with ZipFile(source) as raw:
        if any('_CodeSignature/' in name or name.endswith('embedded.mobileprovision') for name in raw.namelist()):
            raise ValueError('Package before signing')
        info = plistlib.loads(raw.read(root + 'Info.plist'))
        info['CFBundleShortVersionString'] = info['CFBundleVersion'] = VERSION
        info['MinimumOSVersion'] = minimum_os(raw.read(root + 'ZanDesk'), 'ios')
        info['NSLocalNetworkUsageDescription'] = '按邀请码发现局域网中的协助设备，或通过你指定的内网地址直连。'
        for key in ('LocationWhenInUse', 'FaceID', 'PhotoLibrary', 'Camera', 'Microphone'):
            info.pop(f'NS{key}UsageDescription', None)
        for key in ('CFBundleIcons', 'CFBundleIcons~ipad'):
            # Loose PNGs use CFBundleIconFiles. There is no asset catalog.
            info[key]['CFBundlePrimaryIcon'].pop('CFBundleIconName', None)
        add(archive, root + 'Info.plist', plistlib.dumps(info))
        for name in raw.namelist():
            if name == root + 'Info.plist' or name.startswith(root + 'AppIcon') or name.endswith('iTunesArtwork'):
                continue
            add(archive, name, raw.read(name), 0o755 if name == root + 'ZanDesk' else 0o644)

    # Zan's IPA builder writes identical PNG bytes into every icon slot.
    with Image.open('icons/ZanDesk.png') as image:
        def icon(name, pixels):
            data = BytesIO()
            image.resize((pixels, pixels), Image.Resampling.LANCZOS).save(data, 'PNG')
            add(archive, root + name, data.getvalue())

        icon('AppIcon.png', 1024)
        for points in (20, 29, 40, 60):
            for scale in (2, 3):
                icon(f'AppIcon{points}x{points}@{scale}x.png', points * scale)
        for points in (20, 29, 40, 76):
            icon(f'AppIcon{points}x{points}~ipad.png', points)
            icon(f'AppIcon{points}x{points}@2x~ipad.png', points * 2)
        icon('AppIcon83.5x83.5@2x~ipad.png', 167)


if __name__ == '__main__':
    target, source, output = sys.argv[1:]
    temp = Path(output + '.tmp')
    try:
        with ZipFile(temp, 'w') as archive:
            if target == 'ios':
                ios(Path(source), archive)
            else:
                macos(target, Path(source), archive)
        temp.replace(output)
    finally:
        temp.unlink(missing_ok=True)
