"""Create a per-user MSIX and optional HTTPS App Installer update descriptor."""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr
from zipfile import ZipFile
from PIL import Image


def build(args):
    version = Path('VERSION').read_text().strip() + '.0'
    identity = 'ZanDesk.Desktop' if args.publisher else 'ZanDesk.Preview'
    publisher = args.publisher or 'CN=ZanDesk Preview'
    if args.update_url:
        url = urlsplit(args.update_url)
        if not args.publisher or url.scheme != 'https' or not url.hostname or url.query or url.fragment or url.username:
            raise ValueError('Provide a signing publisher and an HTTPS release directory')
    sdk = shutil.which('makeappx.exe')
    if not sdk:
        sdk = sorted(Path('C:/Program Files (x86)/Windows Kits/10/bin').glob('*/x64/makeappx.exe'))[-1]
    source = args.exe.resolve()
    target = args.output.resolve()
    documents = {}
    if args.notices:
        for name in ('DEPENDENCIES.json', 'THIRD-PARTY-NOTICES.txt'):
            documents[name] = (args.notices / name).read_bytes()
    with tempfile.TemporaryDirectory() as d:
        stage = Path(d)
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
        subprocess.run([sdk, 'pack', '/o', '/d', stage, '/p', target], check=True)
    with ZipFile(target) as package:
        meta = ET.fromstring(package.read('AppxManifest.xml')).find('{*}Identity')
        if meta.get('Version') != version or package.testzip() or package.read('ZanDesk.exe') != source.read_bytes():
            raise ValueError('MSIX integrity mismatch')
        if any(package.read(name) != data for name, data in documents.items()):
            raise ValueError('MSIX dependency notices mismatch')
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
