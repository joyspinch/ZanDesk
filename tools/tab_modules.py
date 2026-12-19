"""Observe locked Windows DLL names in the synthetic offscreen tab fixture only."""
from hashlib import sha256
import json
import os
import re
import subprocess


PHASES = ('ready', 'pending', 'view', 'two-grants', 'switched', 'closed')


def candidates(inventory):
    imports = inventory['neededLibraries']['windows']
    literals = inventory['payload']['libraryLiterals']['ZanDesk.exe']
    names = sorted({name.lower() for name in imports + literals})
    if (not {'kernel32.dll', 'user32.dll'} <= set(names) or len(names) > 128
            or any(not re.fullmatch(r'[a-z0-9][a-z0-9._-]*\.dll', name) for name in names)):
        raise ValueError('invalid Windows DLL candidates')
    return names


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
