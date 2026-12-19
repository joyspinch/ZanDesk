"""Create a per-user MSIX and optional HTTPS App Installer update descriptor."""
import argparse
from io import BytesIO
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr
from zipfile import ZipFile
from PIL import Image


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
    version = Path('VERSION').read_text().strip() + '.0'
    identity = 'ZanDesk.Desktop' if args.publisher else 'ZanDesk.Preview'
    publisher = args.publisher or 'CN=ZanDesk Preview'
    if args.update_url:
        url = urlsplit(args.update_url)
        if not args.publisher or url.scheme != 'https' or not url.hostname or url.query or url.fragment or url.username:
            raise ValueError('Provide a signing publisher and an HTTPS release directory')
    target = args.output.resolve()
    if target.exists():
        raise FileExistsError(target)
    sdk = shutil.which('makeappx.exe')
    if not sdk:
        sdk = sorted(Path('C:/Program Files (x86)/Windows Kits/10/bin').glob('*/x64/makeappx.exe'))[-1]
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
        shutil.copyfile('config/app.json', stage / 'config/app.json')
        with Image.open('icons/ZanDesk.png') as logo:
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
        (stage / 'AppxManifest.xml').write_text(xml, encoding='utf8')
        subprocess.run([sdk, 'pack', '/o', '/d', stage, '/p', unsigned], check=True)
        data = normalize_unsigned(unsigned.read_bytes())
    with ZipFile(BytesIO(data)) as package:
        if any(entry.date_time != (1980, 1, 1, 0, 0, 0) for entry in package.infolist()):
            raise ValueError('unexpected MSIX timestamp')
        meta = ET.fromstring(package.read('AppxManifest.xml')).find('{*}Identity')
        if meta.get('Version') != version or package.testzip() or package.read('ZanDesk.exe') != source.read_bytes():
            raise ValueError('MSIX integrity mismatch')
        if any(package.read(name) != data for name, data in documents.items()):
            raise ValueError('MSIX dependency notices mismatch')
    with target.open('xb') as output:
        output.write(data)
    if args.update_url:
        base = args.update_url.rstrip('/') + '/'
        feed = target.with_name('ZanDesk.appinstaller')
        feed.write_text(f'''<?xml version="1.0" encoding="utf-8"?>
<AppInstaller xmlns="http://schemas.microsoft.com/appx/appinstaller/2018" Version="{version}" Uri={quoteattr(base+feed.name)}>
 <MainPackage Name="{identity}" Publisher={quoteattr(publisher)} Version="{version}" ProcessorArchitecture="x64" Uri={quoteattr(base+target.name)}/>
 <UpdateSettings><OnLaunch HoursBetweenUpdateChecks="12"/></UpdateSettings>
</AppInstaller>''', encoding='utf8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exe', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--publisher')
    parser.add_argument('--notices', type=Path)
    parser.add_argument('--update-url')
    build(parser.parse_args())
