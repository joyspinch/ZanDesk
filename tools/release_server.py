"""Build offline server archives from HEAD. Only verified sets appear under packages/."""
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


ROOT = Path(__file__).resolve().parents[1]
TARGETS = {'windows': 'ZanDeskServer.exe', 'linux': 'ZanDeskServer'}


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()


def snapshot(revision, dest):
    archive = subprocess.check_output([
        'git', '-c', 'core.autocrlf=false', 'archive', '--format=zip', revision, '--',
        'accounts/*.go', 'accounts/go.mod', 'accounts/go.sum', 'config/server.json',
        '.go-version', 'VERSION', 'README.md'], cwd=ROOT)
    with ZipFile(BytesIO(archive)) as source:
        source.extractall(dest)


def notices(root, label):
    docs = sorted(p for p in root.iterdir() if p.is_file() and
                  p.name.upper().startswith(('LICENSE', 'COPYRIGHT', 'COPYING', 'NOTICE', 'PATENTS')))
    if not any(p.name.upper() in ('LICENSE', 'LICENSE.TXT', 'LICENSE.MD', 'COPYING') for p in docs):
        raise ValueError(f'missing license for {label}')
    result = []
    for path in docs:
        data = path.read_bytes().replace(b'\r\n', b'\n')
        if not data.strip():
            raise ValueError(f'empty notice for {label}')
        result.append(f'=== {label} / {path.name} ===\n'.encode() + data + b'\n')
    return b''.join(result)


def inventory(go, exe, target, toolchain, sums):
    # Use both the resolved package graph and the actual linked Go build info.
    fmt = '{{with .Module}}{{if not .Main}}{{.Path}}\t{{.Version}}\t{{.Sum}}\t{{.Dir}}{{end}}{{end}}'
    rows = go('list', '-deps', '-mod=readonly', '-f', fmt, '.').splitlines()
    modules = []
    texts = [notices(Path(go('env', 'GOROOT')), toolchain)]
    for row in sorted(set(rows) - {''}):
        name, version, digest, directory = row.split('\t')
        if not directory or not digest.startswith('h1:') or f'{name} {version} {digest}' not in sums:
            raise ValueError(f'unlocked module {name}')
        modules.append(dict(path=name, version=version, sum=digest))
        texts.append(notices(Path(directory), f'{name} {version}'))

    info = go('version', '-m', str(exe)).splitlines()
    fields = [line.strip().split('\t') for line in info[1:]]
    deps = [f[1:] for f in fields if f[0] == 'dep']
    expected = [[m['path'], m['version'], m['sum']] for m in modules]
    if not modules or sorted(deps) != sorted(expected) or any(f[0] == '=>' for f in fields):
        raise ValueError('linked dependencies differ from locked modules')
    if not info[0].endswith(': ' + toolchain) or ['path', 'zandesk/accounts'] not in fields:
        raise ValueError('unexpected server or Go toolchain')
    for setting in ('GOOS=' + target, 'GOARCH=amd64', 'CGO_ENABLED=0', '-trimpath=true'):
        if ['build', setting] not in fields:
            raise ValueError(f'expected {setting}')
    return modules, b'\n'.join(texts)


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


def build(source, output, target, report):
    env = dict(os.environ, GOENV='off', GOFLAGS='', GOTOOLCHAIN='local', GOWORK='off',
               GOPROXY='off', GONOPROXY='none', GOVCS='*:off', GOTELEMETRY='off',
               GOOS=target, GOARCH='amd64', GOAMD64='v1', CGO_ENABLED='0', GOEXPERIMENT='')
    accounts = source / 'accounts'

    def go(*args):
        return subprocess.check_output(['go', *args], cwd=accounts, env=env,
                                       encoding='utf-8').strip()

    report.update(target=target, step='toolchain')
    toolchain = go('env', 'GOVERSION')
    report['go'] = toolchain
    required = 'go' + (source / '.go-version').read_text().strip()
    if toolchain != required:
        raise ValueError(f'expected {required}, got {toolchain}')
    report['step'] = 'modules'
    go('mod', 'verify')
    sums = (accounts / 'go.sum').read_text().splitlines()
    report['step'] = 'compile'
    exe = source / TARGETS[target]
    go('build', '-mod=readonly', '-buildvcs=false', '-trimpath', '-ldflags=-s -w', '-o', str(exe), '.')
    report['step'] = 'inventory'
    modules, text = inventory(go, exe, target, toolchain, sums)
    version = (source / 'VERSION').read_text().strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('expected major.minor.patch')
    manifest = dict(revision=report['revision'], version=version, go=toolchain,
                    target=f'{target}/amd64', modules=modules, noticesSHA256=sha256(text).hexdigest())
    report['step'] = 'package'
    name = f'ZanDeskServer-{version}-{report["revision"][:12]}-{target}-amd64.zip'
    digest = package(output / name, {
        exe.name: exe.read_bytes(), 'config/app.json': (source / 'config/server.json').read_bytes(),
        'README.md': (source / 'README.md').read_bytes(), 'VERSION': (source / 'VERSION').read_bytes(),
        'DEPENDENCIES.json': json_bytes(manifest), 'THIRD-PARTY-NOTICES.txt': text,
    }, exe.name)
    return f'{digest}  {name}\n'


def release(out, targets):
    out.mkdir(parents=True, exist_ok=False)
    report = dict(step='snapshot', python=sys.version.split()[0], zlib=zlib.ZLIB_RUNTIME_VERSION)
    try:
        report['revision'] = subprocess.check_output(
            ['git', 'rev-parse', '--verify', 'HEAD'], cwd=ROOT, encoding='ascii').strip()
        with TemporaryDirectory(dir=out) as temp:
            source, stage = Path(temp) / 'source', Path(temp) / 'stage'
            snapshot(report['revision'], source)
            stage.mkdir()
            checks = [build(source, stage, target, report) for target in targets]
            report['step'] = 'publish-local'
            (stage / 'SHA256SUMS').write_bytes(''.join(sorted(checks)).encode())
            stage.rename(out / 'packages')
        report.update(result='passed', targets=list(targets))
        report.pop('target')
    except Exception as error:
        # Keep local paths, environment variables and command output out of the report.
        report.update(result='failed', error=type(error).__name__)
        if isinstance(error, subprocess.CalledProcessError):
            report['exitCode'] = error.returncode
        raise
    finally:
        (out / 'status.json').write_bytes(json_bytes(report))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True, help='new run directory')
    parser.add_argument('--target', choices=TARGETS, help='default: build both amd64 targets')
    args = parser.parse_args()
    release(args.out.resolve(), [args.target] if args.target else TARGETS)
    print('PASS', args.out / 'packages')
