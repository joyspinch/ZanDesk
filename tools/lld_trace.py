"""Replay private LLD reproductions with tracing and verify the resulting program."""
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
from tempfile import TemporaryDirectory


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def inputs(path):
    """Read regular inputs only. Never extract tar paths or execute a response file."""
    files, seen = {}, set()
    size = 0
    with tarfile.open(path, 'r:') as archive:
        for item in archive:
            parts = PurePosixPath(item.name).parts
            size += item.size
            if (not item.isfile() or len(parts) < 2 or parts[0] != 'link' or '..' in parts
                    or '\\' in item.name or size > 128 * 1024 * 1024 or item.size <= 0
                    or not re.fullmatch(r'[a-zA-Z0-9_][\w.+-]*', parts[-1])
                    or parts[-1].casefold() in seen or len(files) >= 128):
                raise ValueError('unexpected LLD reproduction input')
            seen.add(parts[-1].casefold())
            files[parts[-1]] = archive.extractfile(item).read()
    if 'response.txt' not in files:
        raise ValueError('missing LLD response')
    files.pop('version.txt', None)
    args = []
    for line in files.pop('response.txt').decode('utf8').splitlines():
        # All inputs are local to one fresh directory. Discard host search paths.
        if line.startswith(('/libpath:', '-L ')):
            args.append('/libpath:.' if line.startswith('/') else '-L.')
        elif PurePosixPath(line.strip('"')).name in files:
            args.append(PurePosixPath(line.strip('"')).name)
        else:
            args.extend(line.split())
    return files, args


def members(system, files, output):
    result = {name: [] for name in files if name.endswith('.a')}
    for line in output.splitlines():
        if system == 'windows':
            if not line.startswith('ld.lld: Loaded '):
                continue
            entry = line.removeprefix('ld.lld: Loaded ').split(' for ', 1)[0]
        elif system == 'apple':
            entry = line.partition(' forced load of ')[2]
        else:
            if line.replace('\\', '/').removeprefix('./') in files:
                continue
            entry = line.replace('\\', '/').removeprefix('./')
        match = re.fullmatch(r'([\w.+-]+\.a)\(([\w.+-]+)\)', entry)
        if not match or match[1] not in result:
            raise ValueError('unrecognized LLD archive extraction')
        result[match[1]].append(match[2])
    if not any(result.values()):
        raise ValueError('empty LLD archive trace')
    return {name: sorted(entries) for name, entries in result.items()}


def replay(path, sdk, system, command_hash, normalize):
    files, args = inputs(path)
    # Only the reviewed argument vector and input names from the Git lock may
    # reach LLD. In particular, an archive cannot choose an arbitrary output.
    if digest([sorted(files), args]) != command_hash:
        raise ValueError('LLD replay command drift')
    if system == 'windows':
        options = ['-flavor', 'link', '/verbose']
        output = next(arg[5:] for arg in args if arg.startswith('-out:'))
    else:
        options = ['-flavor', 'darwin', '-why_load'] if system == 'apple' else ['--trace']
        output = args[args.index('-o') + 1]
    if not re.fullmatch(r'ZanDesk[\w.-]*', output) or output in files:
        raise ValueError('unexpected LLD output')
    with TemporaryDirectory(dir=path.parent) as work:
        for name, data in files.items():
            (Path(work) / name).write_bytes(data)
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(('LLD_', 'LLVM_')) and k.upper() not in ('LIB', 'LINK', '_LINK_')}
        proc = subprocess.run([sdk / 'build/ld.lld.exe', *options, *args], cwd=work,
                              env=env, capture_output=True, encoding='utf8', check=True, timeout=90)
        binary = normalize((Path(work) / output).read_bytes())
        selected = members(system, files, proc.stdout + proc.stderr)
    return binary, files, selected


def evidence(path, sdk, system, policy, explicit, binary, normalize):
    result, files, selected = replay(path, sdk, system, policy['commandSHA256'], normalize)
    if result != normalize(binary):
        raise ValueError('LLD replay differs from native program')
    hashes = {name: sha256(data).hexdigest() for name, data in files.items()}
    for record in explicit['inputs']:
        if hashes.get(Path(record['location']).name) != record['sha256']:
            raise ValueError('LLD explicit input mismatch')
    resolved = {}
    for flag in explicit['flags']:
        stem = 'lib' + flag.removeprefix('-l')
        candidates = [stem + suffix for suffix in ('.a', '.dll.a', '.so') if stem + suffix in files]
        if len(candidates) != 1:
            raise ValueError('ambiguous or missing LLD library')
        name = candidates[0]
        if system == 'windows' and hashes[name] != sha256((sdk / 'build/mingw/lib' / name).read_bytes()).hexdigest():
            raise ValueError('LLD input differs from locked MinGW library')
        resolved[flag] = dict(file=name, sha256=hashes[name])
    return dict(resolvedLibraries=resolved, extractedMembers=selected,
                archiveSHA256={name: hashes[name] for name in selected})
