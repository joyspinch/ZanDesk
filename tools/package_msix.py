"""Create a per-user MSIX and optional HTTPS App Installer update descriptor."""
import argparse
import ctypes
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr
from zipfile import ZipFile
from PIL import Image

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import client_payload

SDK_BIN = Path('C:/Program Files (x86)/Windows Kits/10/bin')
SDK_FILES = {'makeappx.exe', 'appxpackaging.dll', 'appxsip.dll', 'opcservices.dll',
             *(f'Microsoft.Windows.Build.Appx.{lib}.dll.manifest'
               for lib in ('AppxPackaging', 'AppxSip', 'OpcServices'))}


def file_version(path):
    """Read VS_FIXEDFILEINFO from the file without running it."""
    api = ctypes.WinDLL('version', use_last_error=True)
    size = api.GetFileVersionInfoSizeW(str(path), None)
    if size <= 0:
        raise ctypes.WinError(ctypes.get_last_error())
    data = ctypes.create_string_buffer(size)
    info = ctypes.POINTER(ctypes.c_uint32)()
    length = ctypes.c_uint()
    if (not api.GetFileVersionInfoW(str(path), 0, size, data) or
            not api.VerQueryValueW(data, '\\', ctypes.byref(info), ctypes.byref(length)) or
            length.value < 52 or info[0] != 0xfeef04bd):
        raise ValueError(f'invalid version resource for {path.name}')
    return '.'.join(str(n) for word in info[2:4] for n in (word >> 16, word & 65535))


def load_lock():
    return json.loads((ROOT / 'platforms.lock.json').read_bytes())


def check_tools():
    lock = load_lock()
    versions = client_payload.check_tools(lock['clientInventory']['payload'], with_pillow=True)
    spec = lock['windowsPackaging']
    if (not re.fullmatch(r'10\.0\.[0-9]+\.0', spec['sdk']) or set(spec['sha256']) != SDK_FILES):
        raise ValueError('invalid Windows packaging lock')
    directory = SDK_BIN / spec['sdk'] / 'x64'
    hashes = {}
    for name in sorted(SDK_FILES):
        path = directory / name
        hashes[name] = sha256(path.read_bytes()).hexdigest()
        if hashes[name] != spec['sha256'][name]:
            raise ValueError(f'Windows SDK digest mismatch for {name}')
        if path.suffix != '.manifest' and file_version(path) != spec['fileVersion']:
            raise ValueError(f'Windows SDK version mismatch for {name}')
    return directory / 'makeappx.exe', dict(sdk=spec['sdk'], fileVersion=spec['fileVersion'],
                                           sha256=hashes, tools=versions)


def write_outputs(files):
    created = []
    try:
        for path, data in files.items():
            with path.open('xb') as output:
                created.append(path)
                output.write(data)
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise


def contents(directory):
    return {path.relative_to(directory).as_posix(): path.read_bytes()
            for path in directory.rglob('*') if path.is_file()}


def verify_package(data, staged):
    with ZipFile(BytesIO(data)) as package:
        if set(package.namelist()) != set(staged) | {'AppxBlockMap.xml', '[Content_Types].xml'}:
            raise ValueError('unexpected MSIX contents')
        if any(entry.date_time != (1980, 1, 1, 0, 0, 0) for entry in package.infolist()):
            raise ValueError('unexpected MSIX timestamp')
        if package.testzip() or any(package.read(name) != value for name, value in staged.items()):
            raise ValueError('MSIX integrity mismatch')
        return {**staged, 'AppxBlockMap.xml': package.read('AppxBlockMap.xml')}


def normalize_unsigned(data):
    """Fix only DOS timestamps in fresh MakeAppx output before signing.

    Preserve ZIP64 offsets, compressed streams, block boundaries and block map.
    """
    result = bytearray(data)
    with ZipFile(BytesIO(data)) as archive:
        names = [name.casefold() for name in archive.namelist()]
        if ('appxsignature.p7x' in names or len(names) != len(set(names)) or
                not {'appxmanifest.xml', 'appxblockmap.xml', '[content_types].xml'} <= set(names)):
            raise ValueError('expected a new unsigned MSIX')
        central = archive.start_dir
        for entry in archive.infolist():
            local = entry.header_offset
            if (local < 0 or local + 30 > archive.start_dir or data[local:local+4] != b'PK\x03\x04'
                    or data[central:central+4] != b'PK\x01\x02'):
                raise ValueError('unexpected MSIX directory layout')
            length, extra, comment = struct.unpack_from('<HHH', data, central + 28)
            local_length, local_extra = struct.unpack_from('<HH', data, local + 26)
            if (local_length != length or local + 30 + length + local_extra > archive.start_dir or
                    data[central+46:central+46+length] != data[local+30:local+30+length] or
                    data[local+10:local+14] != data[central+12:central+16]):
                raise ValueError('inconsistent MSIX headers')
            # 1980-01-01 00:00:00 is the first representable ZIP date.
            struct.pack_into('<HH', result, local + 10, 0, 33)
            struct.pack_into('<HH', result, central + 12, 0, 33)
            central += 46 + length + extra + comment
    return bytes(result)


def build(args):
    version = (ROOT / 'VERSION').read_text().strip() + '.0'
    identity = 'ZanDesk.Desktop' if args.publisher else 'ZanDesk.Preview'
    publisher = args.publisher or 'CN=ZanDesk Preview'
    if args.update_url:
        url = urlsplit(args.update_url)
        if (not args.publisher or url.scheme != 'https' or not url.hostname or url.username is not None
                or url.port == 0 or any(ch in args.update_url for ch in '?#\\')
                or re.search(r'[\s\x00-\x1f\x7f]', args.update_url)):
            raise ValueError('Provide a signing publisher and an HTTPS release directory')
    target = args.output.absolute()
    report = target.with_name(target.name + '.tools.json')
    feed = target.with_name('ZanDesk.appinstaller')
    outputs = [target, report] + ([feed] if args.update_url else [])
    if len(set(outputs)) != len(outputs):
        raise ValueError('conflicting MSIX output names')
    for path in outputs:
        if path.exists() or path.is_symlink():
            raise FileExistsError(path)
    sdk, evidence = check_tools()
    source = args.exe.resolve()
    documents = {}
    if args.notices:
        for name in ('DEPENDENCIES.json', 'THIRD-PARTY-NOTICES.txt'):
            documents[name] = (args.notices / name).read_bytes()
    with tempfile.TemporaryDirectory() as d:
        stage = Path(d) / 'app'
        stage.mkdir()
        unsigned = Path(d) / 'preview.msix'
        for name, data in documents.items():
            (stage / name).write_bytes(data)
        shutil.copyfile(source, stage / 'ZanDesk.exe')
        (stage / 'config').mkdir()
        # Use the same LF bytes as the Git snapshot in the portable ZIP.
        config = (ROOT / 'config/app.json').read_bytes().replace(b'\r\n', b'\n')
        (stage / 'config/app.json').write_bytes(config)
        with Image.open(ROOT / 'icons/ZanDesk.png') as logo:
            for size in [44, 50, 150]:
                logo.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS).save(stage / f'logo{size}.png')
        xml = f'''<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
 xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
 xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
 IgnorableNamespaces="uap rescap">
 <Identity Name="{identity}" Publisher={quoteattr(publisher)} Version="{version}" ProcessorArchitecture="x64"/>
 <Properties><DisplayName>ZanDesk</DisplayName><PublisherDisplayName>ZanDesk</PublisherDisplayName><Logo>logo50.png</Logo></Properties>
 <Dependencies><TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.19041.0" MaxVersionTested="10.0.26100.0"/></Dependencies>
 <Resources><Resource Language="zh-CN"/></Resources>
 <Applications><Application Id="ZanDesk" Executable="ZanDesk.exe" EntryPoint="Windows.FullTrustApplication">
 <uap:VisualElements DisplayName="ZanDesk" Description="ZanDesk 远程协助" BackgroundColor="transparent" Square150x150Logo="logo150.png" Square44x44Logo="logo44.png"/>
 </Application></Applications>
 <Capabilities><rescap:Capability Name="runFullTrust"/></Capabilities>
</Package>'''
        (stage / 'AppxManifest.xml').write_text(xml, encoding='utf8', newline='\r\n')
        staged = contents(stage)
        subprocess.run([sdk, 'pack', '/d', stage, '/p', unsigned], cwd=d, check=True, timeout=120)
        data = normalize_unsigned(unsigned.read_bytes())
        expected = verify_package(data, staged)
        unsigned.write_bytes(data)
        unpacked = Path(d) / 'unpacked'
        subprocess.run([sdk, 'unpack', '/p', unsigned, '/d', unpacked], cwd=d, check=True, timeout=120)
        if contents(unpacked) != expected:
            raise ValueError('MakeAppx unpack mismatch')
    evidence.update(unsignedSHA256=sha256(data).hexdigest(), unpackedFiles=sorted(expected))
    files = {target: data, report: (json.dumps(evidence, indent=2, sort_keys=True) + '\n').encode()}
    if args.update_url:
        base = args.update_url.rstrip('/') + '/'
        files[feed] = f'''<?xml version="1.0" encoding="utf-8"?>
<AppInstaller xmlns="http://schemas.microsoft.com/appx/appinstaller/2018" Version="{version}" Uri={quoteattr(base+feed.name)}>
 <MainPackage Name="{identity}" Publisher={quoteattr(publisher)} Version="{version}" ProcessorArchitecture="x64" Uri={quoteattr(base+target.name)}/>
 <UpdateSettings><OnLaunch HoursBetweenUpdateChecks="12"/></UpdateSettings>
</AppInstaller>'''.encode()
        ET.fromstring(files[feed])
    write_outputs(files)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-tools', action='store_true')
    parser.add_argument('exe', type=Path, nargs='?')
    parser.add_argument('output', type=Path, nargs='?')
    parser.add_argument('--publisher')
    parser.add_argument('--notices', type=Path)
    parser.add_argument('--update-url')
    args = parser.parse_args()
    if args.check_tools and not any((args.exe, args.output, args.publisher, args.notices, args.update_url)):
        print(json.dumps(check_tools()[1], sort_keys=True))
    elif args.exe and args.output and not args.check_tools:
        build(args)
    else:
        parser.error('provide either --check-tools alone or both exe and output')
