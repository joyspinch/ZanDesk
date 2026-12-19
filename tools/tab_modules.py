"""Observe locked Windows DLL names in the synthetic offscreen tab fixture only."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess


PHASES = ('ready', 'pending', 'view', 'two-grants', 'switched', 'closed')
# Reviewed against windowsRuntimeSources. The allocator writes the CRT names
# byte by byte. The certificate code copies its ASCII name to a wide buffer.
RUNTIME_NAMES = {
    'src/runtime/mem/rt_mem_slab.zan': ('msvcrt.dll', 'ucrtbase.dll'),
    'src/runtime/io/rt_io_addr.zan': ('crypt32.dll',),
}


def candidates(inventory):
    imports = inventory['neededLibraries']['windows']
    literals = inventory['payload']['libraryLiterals']['ZanDesk.exe']
    names = {name.lower() for name in imports + literals}
    for runtime in RUNTIME_NAMES.values():
        names.update(runtime)
    names = sorted(names)
    if (not {'kernel32.dll', 'user32.dll'} <= set(names) or len(names) > 128
            or any(not re.fullmatch(r'[a-z0-9][a-z0-9._-]*\.dll', name) for name in names)):
        raise ValueError('invalid Windows DLL candidates')
    return names


def verify_runtime_sources(sdk, manifest, inventory, report):
    """Bind the offscreen candidate list to the verified desktop compilation."""
    expected = inventory['windowsRuntimeSources']
    if set(expected) != set(RUNTIME_NAMES) or report['candidates'] != candidates(inventory):
        raise ValueError('incomplete Windows runtime module review')
    inputs = {Path(line) for line in manifest.read_text(encoding='utf-8-sig').splitlines()}
    for relative, digest in expected.items():
        path = sdk / relative
        if path not in inputs or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('Windows runtime source changed or not compiled: ' + relative)
    return {path: dict(sha256=expected[path], candidates=list(names)) for path, names in RUNTIME_NAMES.items()}


def observations(folder, names):
    phases = {}
    for phase in PHASES:
        lines = (folder / f'modules-{phase}.txt').read_bytes().decode('ascii').splitlines()
        if len(lines) != len(names) or any(line not in ('system ' + name, 'absent ' + name)
                                           for line, name in zip(lines, names)):
            raise ValueError('invalid Windows module observations at ' + phase)
        loaded = [name for line, name in zip(lines, names) if line.startswith('system ')]
        if 'kernel32.dll' not in loaded:
            raise ValueError('missing known loaded Windows module at ' + phase)
        phases[phase] = loaded
    return dict(candidates=names, systemModules=phases)


def run(build, folder, inventory):
    names = candidates(inventory)
    private = folder / 'private'
    private.mkdir()
    (folder / 'module-candidates.txt').write_bytes(('\n'.join(names) + '\n').encode('ascii'))
    program = build / 'TabWindowTest.exe'
    env = dict(os.environ, LOCALAPPDATA=str(private), APPDATA=str(private), USERPROFILE=str(private),
               HOME=str(private), TMP=str(private), TEMP=str(private), ZAN_GUI_BACKEND='cpu')
    subprocess.run([program], cwd=folder, timeout=35, check=True, env=env)
    print((folder / 'window-pass').read_text())
    report = observations(folder, names)
    report['testSHA256'] = sha256(program.read_bytes()).hexdigest()
    (build / 'tab-modules.json').write_bytes((json.dumps(report, indent=2, sort_keys=True) + '\n').encode())
    print('PASS offscreen Windows module locations across', len(PHASES), 'phases')
