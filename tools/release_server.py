"""Build offline Pure-Zan server archives from HEAD. Only verified sets appear under packages/."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
import zlib

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_client import environment, notices as sdk_notices, windows_client
from zan_sdk import LOCK, ROOT, encoded, verify


TARGETS = {'windows': 'ZanDeskServer.exe', 'linux': 'ZanDeskServer'}
ZAN_TARGETS = {'windows': 'win-x64', 'linux': 'linux-x64'}
LICENSES = {'LICENSE', 'LICENSE.TXT', 'LICENSE.MD', 'COPYING'}


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()


def snapshot(revision, dest):
    archive = subprocess.check_output([
        'git', '-c', 'core.autocrlf=false', 'archive', '--format=zip', revision, '--',
        'server', 'config/server.json', LOCK.name, 'VERSION', 'README.md'], cwd=ROOT)
    with ZipFile(BytesIO(archive)) as source:
        source.extractall(dest)
    return json.loads((dest / LOCK.name).read_bytes())


def notices(root, label, packages=()):
    root = root.resolve(strict=True)
    folders = {root}
    for directory in packages:
        path = directory.resolve(strict=True)
        if not path.is_relative_to(root):
            raise ValueError(f'package outside root for {label}')
        while path not in folders:
            folders.add(path)
            path = path.parent
    docs = {}
    for folder in folders:
        for path in folder.iterdir():
            if not re.match(r'^(?:LICEN[CS]E|COPYRIGHT|COPYING|NOTICE|PATENTS|AUTHORS)(?:$|[-._])',
                            path.name, re.I):
                continue
            if path.is_symlink() or path.resolve(strict=True) != path:
                raise ValueError(f'linked notice for {label}')
            if path.is_file():
                docs[path.relative_to(root).as_posix()] = path
    if not any(name.upper() in LICENSES for name in docs):
        raise ValueError(f'missing license for {label}')
    text, index = [], []
    for name, path in sorted(docs.items()):
        data = path.read_bytes().replace(b'\r\n', b'\n')
        if not data.strip():
            raise ValueError(f'empty notice for {label}')
        index.append(dict(owner=label, path=name, sha256=sha256(data).hexdigest()))
        text.append(f'=== {label} / {name} ===\n'.encode() + data + b'\n')
    return b''.join(text), index


def package(path, contents, program):
    with ZipFile(path, 'x') as archive:
        for name, data in sorted(contents.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (0o100755 if name == program else 0o100644) << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    with ZipFile(path) as archive:
        if archive.namelist() != sorted(contents) or any(
                archive.read(name) != data for name, data in contents.items()):
            raise ValueError('server archive verification failed')
    return sha256(path.read_bytes()).hexdigest()


def build(source, output, target, lock, env, notice_meta, notice_bytes, report):
    report.update(target=target, step='version')
    version = (source / 'VERSION').read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('expected major.minor.patch')
    sources = sorted(str(p.relative_to(source).as_posix()) for p in (source / 'server').glob('*.zan'))
    if not sources:
        raise ValueError('missing Pure Zan server sources')
    report['step'] = 'compile'
    exe = source / TARGETS[target]
    cmd = [env['ZANC'], '--auto-stdlib', '--publish', '--link-mode', 'static', '-Oz', '--strip',
           '--target', ZAN_TARGETS[target], *sources, '-o', str(exe)]
    subprocess.run(cmd, cwd=source, env=env, check=True)
    raw = exe.read_bytes()
    if target == 'windows':
        raw = windows_client(raw)
    elif not (raw.startswith(b'\x7fELF\x02\x01') and raw[18:20] == b'\x3e\x00'):
        raise ValueError('expected Linux amd64 ELF executable')
    manifest = dict(
        revision=report['revision'],
        version=version,
        target=f'{target}/amd64',
        sdk=lock,
        availablePackages=notice_meta['availablePackages'],
        additionalNotices=notice_meta['additionalNotices'],
        noticesSHA256=sha256(notice_bytes).hexdigest(),
    )
    report['step'] = 'package'
    name = f'ZanDeskServer-{version}-{report["revision"][:12]}-{target}-amd64.zip'
    digest = package(output / name, {
        exe.name: raw,
        'config/app.json': (source / 'config/server.json').read_bytes(),
        'README.md': (source / 'README.md').read_bytes(),
        'VERSION': (source / 'VERSION').read_bytes(),
        'DEPENDENCIES.json': json_bytes(manifest),
        'THIRD-PARTY-NOTICES.txt': notice_bytes,
    }, exe.name)
    return f'{digest}  {name}\n'


def release(out, targets, sdk=None):
    if sdk is None:
        sdk = Path(os.environ.get('ZANDESK_SDK', ROOT / 'build/zan-0.2.22/sdk')).resolve()
    out.mkdir(parents=True, exist_ok=False)
    report = dict(step='snapshot', python=sys.version.split()[0], zlib=zlib.ZLIB_RUNTIME_VERSION)
    try:
        report['revision'] = subprocess.check_output(
            ['git', 'rev-parse', '--verify', 'HEAD'], cwd=ROOT, encoding='ascii').strip()
        with TemporaryDirectory(dir=out) as temp:
            work = Path(temp)
            source, stage, notice_dir = work / 'source', work / 'stage', work / 'notices'
            lock = snapshot(report['revision'], source)
            report.update(step='verify-sdk', sdkSHA256=sha256(encoded(lock)).hexdigest())
            verify(sdk, lock)
            env = environment(sdk, work)
            version_out = subprocess.check_output([env['ZANC'], '--version'], cwd=source, env=env, encoding='utf8')
            if version_out.split()[:2] != ['zanc2', lock['version']]:
                raise ValueError('unexpected Zan compiler version')
            notice_dir.mkdir()
            notice_meta = sdk_notices(sdk, lock, notice_dir, report['revision'])
            notice_bytes = (notice_dir / 'THIRD-PARTY-NOTICES.txt').read_bytes()
            stage.mkdir()
            checks = [build(source, stage, target, lock, env, notice_meta, notice_bytes, report)
                      for target in targets]
            verify(sdk, lock)
            report['step'] = 'publish-local'
            (stage / 'SHA256SUMS').write_bytes(''.join(sorted(checks)).encode())
            stage.rename(out / 'packages')
        report.update(result='passed', targets=list(targets))
        report.pop('target', None)
    except Exception as error:
        report.update(result='failed', error=type(error).__name__)
        if isinstance(error, subprocess.CalledProcessError):
            report['exitCode'] = error.returncode
        raise
    finally:
        (out / 'status.json').write_bytes(json_bytes(report))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True, help='new run directory')
    parser.add_argument('--sdk', type=Path, default=os.environ.get('ZANDESK_SDK', ROOT / 'build/zan-0.2.22/sdk'))
    parser.add_argument('--target', choices=TARGETS, help='default: build both amd64 targets')
    args = parser.parse_args()
    release(args.out.resolve(), [args.target] if args.target else TARGETS, args.sdk.resolve())
    print('PASS', args.out / 'packages')
