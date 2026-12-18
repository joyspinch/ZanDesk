"""Prepare a private Windows x64 Zan SDK snapshot. Never ship the SDK with the app."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / 'zan-sdk.lock.json'
TOOLS = ('zanc2.exe', 'zan-gui-aot.exe', 'ld.lld.exe', 'llvm-ar.exe', 'LLVM-C.dll')
SDK_SOURCE = ('VERSION', 'LICENSE', 'src/runtime', 'src/accel', 'stdlib',
              'toolchain/macos', 'toolchain/ios')


def is_notice(path):
    return bool(re.fullmatch(r'(?:LICEN[CS]E|COPYRIGHT|COPYING|NOTICE|PATENTS|AUTHORS)'
                             r'(?:[-_][\w.-]+)?(?:\.(?:txt|md|rst))?', path.name, re.I))


def encoded(value):
    return (json.dumps(value, sort_keys=True, indent=2) + '\n').encode()


def files(root):
    # Reject junctions as well as symlinks, including on Python 3.11.
    for path in sorted(root.iterdir(), key=lambda p: p.name):
        meta = path.lstat()
        if (stat.S_ISLNK(meta.st_mode) or
                getattr(meta, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError('linked SDK input')
        if path.is_dir():
            yield from files(path)
        elif stat.S_ISREG(meta.st_mode):
            yield path
        else:
            raise ValueError('unsupported SDK input')


def identity(sdk, revision):
    groups = {}
    for path in files(sdk):
        relative = path.relative_to(sdk)
        group = relative.parts[0]
        if group in ('src', 'toolchain', 'build'):
            group = '/'.join(relative.parts[:2])
        digest = sha256(path.read_bytes()).hexdigest()
        groups.setdefault(group, {})[relative.as_posix()] = digest
    required = {*SDK_SOURCE, 'packages', 'build/mingw', *(f'build/{name}' for name in TOOLS)}
    if groups.keys() != required:
        raise ValueError('unexpected or missing SDK groups: ' + ', '.join(sorted(required ^ groups.keys())))
    return {
        'schema': 1, 'sourceRevision': revision, 'version': (sdk / 'VERSION').read_text().strip(),
        'inputs': {group: {'files': len(items), 'sha256': items[group] if group in items
                           else sha256(encoded(items)).hexdigest()}
                   for group, items in groups.items()},
    }


def verify(sdk, lock):
    found = identity(sdk, lock['sourceRevision'])
    if found != lock:
        changed = [group for group, entry in found['inputs'].items()
                   if lock['inputs'].get(group) != entry]
        raise ValueError('SDK lock mismatch: ' + ', '.join(changed or ['metadata']))


def prepare(repo, llvm, out, lock):
    revision = lock['sourceRevision'] if lock else subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], cwd=repo, encoding='ascii').strip()
    if not re.fullmatch('[0-9a-f]{40}', revision):
        raise ValueError('expected full SDK commit')
    out.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(dir=out) as work:
        sdk = Path(work) / 'sdk'
        data = subprocess.check_output(['git', '-c', 'core.autocrlf=false', 'archive',
                                        '--format=zip', revision, '--', *SDK_SOURCE], cwd=repo)
        with ZipFile(BytesIO(data)) as archive:
            archive.extractall(sdk)
        (sdk / 'build').mkdir()
        for name in TOOLS:
            source = llvm if name == 'LLVM-C.dll' else repo / 'build' / name
            shutil.copyfile(source, sdk / 'build' / name)
        # Packages live outside the SDK Git index. Copy only package build inputs.
        for tree in ('packages', 'build/mingw/lib'):
            for path in files(repo / tree):
                rel = path.relative_to(repo / tree)
                if tree == 'packages':
                    if len(rel.parts) < 2:
                        continue
                    if rel.parts[1] not in ('zan.pkg', 'src', 'skins') and not (len(rel.parts) == 2 and is_notice(path)):
                        continue
                    if not is_notice(path) and path.suffix not in (
                            '.pkg', '.zan', '.css', '.html', '.js', '.json', '.manifest',
                            '.bundle', '.a', '.dll', '.dylib', '.so', '.txt'):
                        continue
                elif path.suffix not in ('.a', '.o') and not is_notice(path):
                    continue
                dest = sdk / tree / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
        if lock:
            verify(sdk, lock)
        else:
            lock = identity(sdk, revision)
        (out / LOCK.name).write_bytes(encoded(lock))
        sdk.rename(out / 'sdk')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=ROOT.parent / 'zan-lang')
    parser.add_argument('--llvm', type=Path, required=True, help='LLVM-C.dll')
    parser.add_argument('--out', type=Path, required=True, help='new, private directory')
    parser.add_argument('--candidate', action='store_true', help='create a separate lock for review')
    args = parser.parse_args()
    prepare(args.repo.resolve(), args.llvm.resolve(), args.out.resolve(),
            None if args.candidate else json.loads(LOCK.read_bytes()))
    print('Candidate for review' if args.candidate else 'Verified', args.out / 'sdk')
