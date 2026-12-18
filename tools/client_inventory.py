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
