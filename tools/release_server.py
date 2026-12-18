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

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from go_toolchain import select_go


ROOT = Path(__file__).resolve().parents[1]
TARGETS = {'windows': 'ZanDeskServer.exe', 'linux': 'ZanDeskServer'}
LICENSES = {'LICENSE', 'LICENSE.TXT', 'LICENSE.MD', 'COPYING'}


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()


def snapshot(revision, dest):
    archive = subprocess.check_output([
        'git', '-c', 'core.autocrlf=false', 'archive', '--format=zip', revision, '--',
        'accounts/*.go', 'accounts/go.mod', 'accounts/go.sum', 'config/server.json',
        '.go-version', 'VERSION', 'README.md'], cwd=ROOT)
    with ZipFile(BytesIO(archive)) as source:
        source.extractall(dest)


def notices(root, label, packages=()):
    # Walk from each compiled package back to its module (or Go distribution)
    # root. Do not ship unrelated testdata or notices from unused siblings.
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


def vendored_modules(goroot, standard, index):
    # These versions belong to Go itself. The application may also import a
    # different version of the same module, separately locked in go.sum.
    pending = {name.removeprefix('vendor/') for name in standard if name.startswith('vendor/')}
    if not pending:
        return []
    files = {entry['path'] for entry in index}
    groups = {}
    owner = None
    for line in (goroot / 'src/vendor/modules.txt').read_text(encoding='utf8').splitlines():
        if line.startswith('# '):
            owner = line.split()[1:]
        elif line in pending:
            if not owner or len(owner) != 2 or not (line == owner[0] or line.startswith(owner[0] + '/')):
                raise ValueError('invalid Go vendor entry')
            name, version = owner
            if not any(f'src/vendor/{name}/{filename}' in files for filename in LICENSES):
                raise ValueError(f'missing vendor license for {name}')
            groups.setdefault((name, version), []).append(line)
            pending.remove(line)
    if pending:
        raise ValueError('missing Go vendor entry')
    return [dict(path=name, version=version, packages=sorted(packages))
            for (name, version), packages in sorted(groups.items())]


def inventory(go, exe, target, toolchain, sums):
    # Use both the resolved package graph and the actual linked Go build info.
    fmt = ('{{if .Standard}}std\t{{.ImportPath}}\t{{.Dir}}'
           '{{else if not .Module.Main}}dep\t{{.ImportPath}}\t{{.Dir}}\t'
           '{{with .Module}}{{.Path}}\t{{.Version}}\t{{.Sum}}\t{{.Dir}}{{end}}{{end}}')
    rows = go('list', '-deps', '-mod=readonly', '-f', fmt, '.').splitlines()
    standard, groups = {}, {}
    for row in sorted(set(rows) - {''}):
        kind, package, path, *module = row.split('\t')
        if kind == 'std':
            standard[package] = Path(path)
            continue
        name, version, digest, directory = module
        if not directory or not digest.startswith('h1:') or f'{name} {version} {digest}' not in sums:
            raise ValueError(f'unlocked module {name}')
        groups.setdefault((name, version, digest, directory), {})[package] = Path(path)
    if not standard:
        raise ValueError('missing Go standard library package graph')
    goroot = Path(go('env', 'GOROOT'))
    text, index = notices(goroot, toolchain, standard.values())
    vendor = vendored_modules(goroot, standard, index)
    modules, texts = [], [text]
    for (name, version, digest, directory), packages in sorted(groups.items()):
        modules.append(dict(path=name, version=version, sum=digest, packages=sorted(packages)))
        text, files = notices(Path(directory), f'{name} {version}', packages.values())
        texts.append(text)
        index.extend(files)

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
    return dict(modules=modules, goPackages=sorted(standard), goVendor=vendor,
                noticeFiles=index), b'\n'.join(texts)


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
    report.update(target=target, step='toolchain')
    env = os.environ.copy()
    toolchain = select_go(source, env)
    report['go'] = toolchain
    env.update(GOOS=target, GOARCH='amd64')
    accounts = source / 'accounts'

    def go(*args):
        return subprocess.check_output(['go', *args], cwd=accounts, env=env,
                                       encoding='utf-8').strip()

    report['step'] = 'modules'
    sums = (accounts / 'go.sum').read_bytes()
    go('mod', 'verify')
    report['step'] = 'compile'
    exe = source / TARGETS[target]
    go('build', '-mod=readonly', '-buildvcs=false', '-trimpath', '-ldflags=-s -w', '-o', str(exe), '.')
    report['step'] = 'inventory'
    dependencies, text = inventory(go, exe, target, toolchain, sums.decode().splitlines())
    if (accounts / 'go.sum').read_bytes() != sums:
        raise ValueError('go.sum changed during offline build')
    version = (source / 'VERSION').read_text().strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('expected major.minor.patch')
    manifest = dict(revision=report['revision'], version=version, go=toolchain,
                    target=f'{target}/amd64', noticesSHA256=sha256(text).hexdigest(), **dependencies)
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
