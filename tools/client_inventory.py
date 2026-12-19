"""Record compiler inputs separately from imports of the shipped native binaries."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
from zipfile import ZipFile


# The reader examines only the native payload. Never load or run a library to inspect it.
MAC = 'ZanDesk.app/Contents/MacOS/ZanDesk'
BINARIES = {
    'ZanDesk.exe': ('windows', 'COFF-x86-64', ''),
    'ZanDesk': ('linux', 'elf64-x86-64', ''),
    'ZanDesk-macos-arm64.zip': ('apple', 'Mach-O arm64', MAC),
    'ZanDesk-macos-x64.zip': ('apple', 'Mach-O 64-bit x86-64', MAC),
    'ZanDesk.ipa': ('apple', 'Mach-O arm64', 'Payload/ZanDesk.app/ZanDesk'),
    'ZanDesk.apk': ('android', 'elf64-littleaarch64', 'lib/arm64-v8a/libmain.so'),
    'ZanDesk-x64.apk': ('android', 'elf64-x86-64', 'lib/x86_64/libmain.so'),
}


def reader(lock):
    location = shutil.which('llvm-readobj.exe')
    if not location:
        raise ValueError('missing llvm-readobj.exe')
    program = Path(location).resolve(strict=True)
    if sha256(program.read_bytes()).hexdigest() != lock['sha256']:
        raise ValueError('llvm-readobj checksum mismatch')
    version = subprocess.check_output([program, '--version'], encoding='ascii', timeout=15)
    if 'LLVM version ' + lock['version'] not in [line.strip() for line in version.splitlines()]:
        raise ValueError('llvm-readobj version mismatch')
    return program


def native(name, data):
    member = BINARIES[name][2]
    if not member:
        return data
    with ZipFile(BytesIO(data)) as z:
        if z.namelist().count(member) != 1 or z.getinfo(member).file_size > 128 * 1024 * 1024:
            raise ValueError('unexpected native payload in ' + name)
        return z.read(member)


def inspect(program, name, data, lock):
    system, fmt, member = BINARIES[name]
    binary = native(name, data)
    result = subprocess.run([program, '--needed-libs', '-'], input=binary, capture_output=True,
                            check=True, timeout=30)
    lines = result.stdout.decode('ascii').splitlines()
    if (result.stderr or lines.count('NeededLibraries [') != 1 or lines[-1] != ']'
            or [line for line in lines if line.startswith('Format: ')] != ['Format: ' + fmt]):
        raise ValueError('invalid native format or reader diagnostics for ' + name)
    libraries = sorted(line.strip() for line in lines[lines.index('NeededLibraries [') + 1:-1])
    if not libraries or libraries != lock['neededLibraries'][system]:
        raise ValueError('linked library drift for ' + name)
    return dict(member=member, format=fmt, sha256=sha256(binary).hexdigest(), neededLibraries=libraries)


def compiler_inputs(manifest, source, sdk):
    """Hash normalized source lists without exposing host paths or shipping SDK files."""
    source, sdk = source.resolve(), sdk.resolve()
    groups, packages, seen = {}, {}, set()
    for line in manifest.read_text(encoding='utf-8-sig').splitlines():
        path = Path(line)
        if not path.is_absolute() or path.suffix != '.zan' or '..' in path.parts:
            raise ValueError('invalid compiler input')
        if path in seen or not path.is_file() or path.resolve(strict=True) != path:
            raise ValueError('duplicate, linked or missing compiler input')
        seen.add(path)
        if path.is_relative_to(source / 'client') or path.is_relative_to(source / 'helper'):
            dest, key, relative = groups, 'application', path.relative_to(source)
        elif path.is_relative_to(sdk / 'packages'):
            relative = path.relative_to(sdk / 'packages')
            if len(relative.parts) < 3 or relative.parts[1] != 'src':
                raise ValueError('unexpected package source')
            dest, key = packages, relative.parts[0]
        elif path.is_relative_to(sdk / 'stdlib'):
            dest, key, relative = groups, 'stdlib', path.relative_to(sdk)
        elif path.is_relative_to(sdk / 'src/runtime') or path.is_relative_to(sdk / 'src/accel'):
            relative = path.relative_to(sdk)
            dest, key = groups, relative.parts[1]
        else:
            raise ValueError('compiler input outside approved roots')
        dest.setdefault(key, []).append(relative.as_posix())
    expected = {'client/Desktop.zan', 'client/DeskSession.zan', 'helper/MouseOutput.zan'}
    if not packages or 'stdlib' not in groups or not expected.issubset(groups.get('application', [])):
        raise ValueError('incomplete compiler input list')

    def summary(items):
        return {key: dict(files=len(paths), pathsSHA256=sha256(
            ''.join(p + '\n' for p in sorted(paths)).encode()).hexdigest()) for key, paths in items.items()}
    return dict(groups=summary(groups), packages=summary(packages))


def validate(deps, files, lock):
    """Recheck the per-output evidence during packaging, without requiring LLVM."""
    records = deps.get('buildOutputs', {})
    if deps.get('reader') != lock['reader'] or set(records) != set(files):
        raise ValueError('incomplete client inventory or reader mismatch')
    known = {pkg['name'] for pkg in deps['availablePackages']}
    for name, data in files.items():
        system, fmt, member = BINARIES[name]
        entry = records[name]
        if entry['native'] != dict(member=member, format=fmt, sha256=sha256(native(name, data)).hexdigest(),
                                   neededLibraries=lock['neededLibraries'][system]):
            raise ValueError('client native inventory mismatch for ' + name)
        inputs = entry['compilerInputs']
        if (not inputs['packages'] or not set(inputs['packages']) <= known
                or not {'application', 'stdlib'} <= set(inputs['groups'])
                or not set(inputs['groups']) <= {'application', 'stdlib', 'runtime', 'accel'}):
            raise ValueError('unknown client compiler inputs')
        for group in (inputs['packages'], inputs['groups']):
            for record in group.values():
                if (type(record['files']) is not int or record['files'] <= 0
                        or not re.fullmatch('[0-9a-f]{64}', record['pathsSHA256'])):
                    raise ValueError('invalid compiler input record')
        evidence = entry.get('linkEvidence')
        if not evidence or not evidence.get('inputs') or not isinstance(evidence.get('flags'), list):
            raise ValueError('missing client link evidence')
        seen = set()
        for item in evidence['inputs']:
            location = item.get('location', '')
            if (not re.fullmatch(r'(?:sdk|source|generated|runtime)/[\w./-]+', location)
                    or location in seen or not re.fullmatch('[0-9a-f]{64}', item.get('sha256', ''))):
                raise ValueError('invalid client link evidence')
            seen.add(location)


def _digest_file(path):
    return sha256(path.read_bytes()).hexdigest()


def link_evidence(log, source, sdk):
    """Extract static inputs and explicit linker libraries from verbose output."""
    source, sdk = source.resolve(), sdk.resolve()
    records, flags = [], set()
    for line in log.read_text(encoding='utf-8', errors='replace').splitlines():
        if '[link]' not in line:
            continue
        for token in re.findall(r'"([^"]+)"|(\S+)', line):
            token = next(part for part in token if part)
            token = token.rstrip(',;')
            if token.startswith(('-l', '-framework', '-Wl,')):
                flags.add(token)
                continue
            path = Path(token)
            if path.suffix.lower() not in ('.a', '.lib', '.o', '.obj', '.dylib', '.so', '.dll'):
                continue
            try:
                path = path.resolve(strict=True)
            except FileNotFoundError:
                continue
            if path.is_relative_to(sdk):
                location = 'sdk/' + path.relative_to(sdk).as_posix()
            elif path.is_relative_to(source):
                location = 'source/' + path.relative_to(source).as_posix()
            else:
                location = 'generated/' + path.name
            record = dict(location=location, sha256=_digest_file(path))
            if record not in records:
                records.append(record)
    if not records and not flags:
        raise ValueError('missing verbose linker evidence')
    return dict(inputs=sorted(records, key=lambda item: (item['location'], item['sha256'])),
                flags=sorted(flags))


def linux_evidence(build):
    runtime = build / 'rtlinux'
    names = ('zanc2_zanrt_core.o', 'zanrt_mem.o', 'zanrt_file.o', 'zanrt_decimal.o',
             'zanrt_io_mt.o', 'zanrt_sync.o', 'zan_inflate.o', 'libzancrash.a',
             'libzantimer.a', 'libzancrypto.a')
    records = []
    for name in ('gui.o', *names):
        path = build / name if name == 'gui.o' else runtime / name
        if not path.is_file():
            raise ValueError('missing Linux static link input: ' + name)
        records.append(dict(location='runtime/' + name if name != 'gui.o' else 'source/gui.o',
                            sha256=_digest_file(path)))
    return dict(inputs=records, flags=['-lpthread', '-lm', '-ldl', 'g++-13'])
