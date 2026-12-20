"""Record compiler inputs separately from imports of the shipped native binaries."""
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import shutil
import subprocess
from zipfile import ZipFile

import android_client
import client_payload
import linux_client
import lld_trace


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


def native_tools(sdk, sdk_lock, expected):
    """Read versions only from the two SDK programs pinned by the build commit."""
    result = {}
    for name, pattern in [('ld.lld.exe', r'^LLD ([0-9.]+)(?: |$)'),
                          ('llvm-ar.exe', r'^\s*LLVM version ([0-9.]+)$')]:
        relative = 'build/' + name
        path = sdk / relative
        if sha256(path.read_bytes()).hexdigest() != sdk_lock['inputs'][relative]['sha256']:
            raise ValueError('native tool checksum mismatch: ' + name)
        output = subprocess.check_output([path, '--version'], encoding='ascii', timeout=15)
        versions = re.findall(pattern, output, re.M)
        if len(versions) != 1 or not re.fullmatch(r'\d+\.\d+\.\d+', versions[0]):
            raise ValueError('invalid native tool version: ' + name)
        result[name] = versions[0]
    if result != expected:
        raise ValueError('native tool version drift')
    return result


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


def compiler_inputs(manifest, source, sdk, *, paths=None):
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
        if paths is not None:
            if key == 'application' and dest is groups:
                paths['source/' + relative.as_posix()] = path
            else:
                paths['sdk/' + path.relative_to(sdk).as_posix()] = path
    expected = {'client/Desktop.zan', 'client/DeskSession.zan', 'helper/MouseOutput.zan'}
    if not packages or 'stdlib' not in groups or not expected.issubset(groups.get('application', [])):
        raise ValueError('incomplete compiler input list')

    def summary(items):
        return {key: dict(files=len(paths), pathsSHA256=sha256(
            ''.join(p + '\n' for p in sorted(paths)).encode()).hexdigest()) for key, paths in items.items()}
    return dict(groups=summary(groups), packages=summary(packages))


def inventory_packages(deps, names, lock):
    records = deps.get('buildOutputs', {})
    if 'reader' not in lock or deps.get('reader') != lock['reader'] or set(records) != set(names):
        raise ValueError('incomplete client inventory or reader mismatch')
    return {pkg['name'] for pkg in deps['availablePackages']}


def validate_output(name, checksum, entry, known, lock):
    """Compare compiler and linker records with a native image, without Git or LLVM."""
    system, fmt, member = BINARIES[name]
    expected = dict(member=member, format=fmt, sha256=checksum, neededLibraries=lock['neededLibraries'][system])
    if entry.get('native') != expected:
        raise ValueError('client native inventory mismatch for ' + name)
    inputs = entry.get('compilerInputs', {})
    if (not inputs.get('packages') or not inputs.get('groups') or not set(inputs['packages']) <= known
            or not {'application', 'stdlib'} <= set(inputs['groups'])
            or not set(inputs['groups']) <= {'application', 'stdlib', 'runtime', 'accel'}):
        raise ValueError('unknown client compiler inputs')
    for group in (inputs['packages'], inputs['groups']):
        for record in group.values():
            if (type(record['files']) is not int or record['files'] <= 0
                    or not re.fullmatch('[0-9a-f]{64}', record['pathsSHA256'])):
                raise ValueError('invalid compiler input record')
    # Some earlier releases predate the link policy.
    if 'linkEvidence' in lock:
        validate_links(name, entry.get('linkEvidence'), lock['linkEvidence'][system])


def validate(deps, files, lock, source=None):
    """Recheck the per-output evidence during packaging, without requiring LLVM."""
    known = inventory_packages(deps, files, lock)
    for name, data in files.items():
        system, _, member = BINARIES[name]
        entry = deps['buildOutputs'][name]
        binary = native(name, data)
        validate_output(name, sha256(binary).hexdigest(), entry, known, lock)
        if 'payload' not in lock:
            continue
        policy = lock['payload']
        if (system == 'android' and 'androidSelfLookup' in policy
                and entry.get('androidSelfLookup') != android_client.lookup_record(
                    binary, policy['androidSelfLookup'])):
            raise ValueError('Android self lookup mismatch for ' + name)
        if (not source or entry.get('payload') != client_payload.evidence(
                name, binary, data, source, policy, policy['linuxXvfbStartup'], member=member)):
            raise ValueError('client payload inventory mismatch for ' + name)
        if name in policy.get('runtimeResourceChecks', []):
            expected = client_payload.resource_hashes(entry['payload']['embedded'], policy['publishedCssSHA256'])
            if entry.get('runtimeResourceSHA256') != expected:
                raise ValueError('runtime resource inventory mismatch for ' + name)


def validate_links(name, evidence, expected):
    if (not isinstance(evidence, dict) or not isinstance(evidence.get('inputs'), list)
            or not evidence['inputs'] or evidence.get('flags') != expected['flags']):
        raise ValueError('missing or changed client link evidence for ' + name)
    if 'tools' in expected and evidence.get('tools') != expected['tools']:
        raise ValueError('client link tool drift for ' + name)
    locations = []
    for item in evidence['inputs']:
        location = item.get('location', '')
        if (not re.fullmatch(r'(?:sdk|source|generated|runtime|toolchain)/(?:[\w+-][\w.+-]*/)*[\w+-][\w.+-]*', location)
                or not re.fullmatch('[0-9a-f]{64}', item.get('sha256', ''))):
            raise ValueError('invalid client link evidence for ' + name)
        if location.lower().endswith(('.a', '.lib')):
            members = item.get('members')
            if (not isinstance(members, list) or not members
                    or any(not re.fullmatch(r'[\w+-][\w.+-]*', member) for member in members)):
                raise ValueError('invalid archive members for ' + name)
        locations.append(location)
    required = expected['inputs']
    if 'stubs' in expected:
        platform = 'ios' if name.endswith('.ipa') else 'macos'
        required = sorted(required + expected['stubs'][platform])
    if locations != sorted(set(locations)) or locations != required:
        raise ValueError('client link input drift for ' + name)
    if 'trace' in expected or 'lldReplay' in expected:
        trace = evidence.get('trace')
        if 'lldReplay' in expected:
            if lld_trace.digest(trace) != expected['lldReplay'][name]['traceSHA256']:
                raise ValueError('LLD link trace drift for ' + name)
        elif trace != expected['trace']:
            raise ValueError('client link trace drift for ' + name)
        selected = trace['extractedMembers']
        for item in evidence['inputs']:
            if 'members' not in item:
                continue
            key = Path(item['location']).name if 'lldReplay' in expected else item['location']
            if 'lldReplay' in expected and trace['archiveSHA256'].get(key) != item['sha256']:
                raise ValueError('LLD archive checksum mismatch for ' + name)
            if key not in selected or Counter(selected[key]) - Counter(item['members']):
                raise ValueError('extracted member missing from archive for ' + name)


def _link_input(path, location, sdk):
    record = dict(location=location, sha256=sha256(path.read_bytes()).hexdigest())
    if path.suffix.lower() in ('.a', '.lib'):
        # List in archive order, preserving duplicate member names. This is a list
        # of candidates, not proof that each member survived dead stripping.
        result = subprocess.run([sdk / 'build/llvm-ar.exe', 't', path], check=True,
                                capture_output=True, encoding='utf-8', timeout=30)
        if result.stderr:
            raise ValueError('archive reader diagnostics for ' + location)
        record['members'] = result.stdout.splitlines()
    return record


def link_evidence(log, source, sdk):
    """Extract static inputs and explicit linker libraries from verbose output."""
    source, sdk = source.resolve(), sdk.resolve()
    records, flags = {}, set()
    toolchain, runtime = source.parent / 'toolchain', source.parent / 'rt'
    for line in log.read_text(encoding='utf-8', errors='replace').splitlines():
        if not line.startswith('[link] '):
            continue
        tokens = iter(re.findall(r'"[^"]*"|\S+', line))
        for word in tokens:
            token = word.strip('"')
            if token in ('-o', '-soname'):
                next(tokens, None)
                continue
            if token.startswith(('-l', '-framework', '-Wl,')):
                flags.add(token)
                continue
            path = source / token
            if path.suffix.lower() not in ('.a', '.lib', '.o', '.obj', '.dylib', '.so', '.dll', '.tbd'):
                continue
            # zanc2 removes its own intermediate object before returning.
            if not path.exists() and path.suffix in ('.o', '.obj') and path.is_relative_to(source / 'build'):
                continue
            path = path.resolve(strict=True)
            if path.is_relative_to(sdk):
                location = 'sdk/' + path.relative_to(sdk).as_posix()
            elif path.is_relative_to(source):
                location = 'source/' + path.relative_to(source).as_posix()
            elif path.is_relative_to(toolchain):
                location = 'toolchain/' + path.name
            elif path.is_relative_to(runtime):
                location = 'generated/' + path.name
            else:
                raise ValueError('link input outside approved roots')
            if location in records and records[location] != path:
                raise ValueError('ambiguous link input location')
            records[location] = path
    if not records:
        raise ValueError('missing verbose linker evidence')
    return dict(inputs=[_link_input(path, key, sdk) for key, path in sorted(records.items())],
                flags=sorted(flags))


def linux_evidence(build, sdk):
    runtime = build / 'rtlinux'
    records = [_link_input(runtime / name, 'runtime/' + name, sdk)
               for name in sorted(linux_client.OBJECTS)]
    records.append(_link_input(build / 'gui.o', 'source/gui.o', sdk))
    return dict(inputs=records, flags=sorted(linux_client.LIBRARIES),
                tools=json.loads((build / 'linux-tools.json').read_bytes()),
                trace=json.loads((build / 'linux-link.json').read_bytes()))
