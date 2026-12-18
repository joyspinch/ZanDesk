"""Exercise both roles of the baseline and HEAD Windows session code on loopback."""
import argparse
from contextlib import ExitStack
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from zipfile import ZipFile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from release_client import environment
from zan_sdk import LOCK, verify


BASELINE = '828aab8670b5860368d18edb15e72c824c2c08fb'
CLIENT = ['client/' + name + '.zan' for name in
          ('Pairing', 'PeerLink', 'AssistTools', 'DeskSession', 'FileTransfer')]


def build(folder, revision, env):
    source = subprocess.check_output(['git', 'archive', '--format=zip', revision, '--', *CLIENT], cwd=ROOT)
    with ZipFile(BytesIO(source)) as archive:
        archive.extractall(folder)
    # Never link platform capture, input or UI implementations into these tests.
    program = folder / 'peer.exe'
    flags = ['-D', 'ZANDESK_LAN_TEST']
    if revision == BASELINE:
        flags.extend(['-D', 'ZANDESK_BASELINE'])
    subprocess.run([env['ZANC'], '--auto-stdlib', '-O0', *flags, *CLIENT,
                    ROOT / 'tests/SessionAdapters.zan', ROOT / 'tests/ClientCompatibility.zan',
                    '-o', program], cwd=folder, env=env, check=True, timeout=180)
    return program


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


def exercise(folder, host, viewer, deny, env):
    folder.mkdir()
    if deny:
        (folder / 'deny').touch()
    with ExitStack() as stack:
        procs = []
        for role, program in (('host', host), ('viewer', viewer)):
            proc = subprocess.Popen([program], cwd=folder, env=dict(env, ZANDESK_TEST_ROLE=role))
            stack.callback(stop, proc)
            procs.append(proc)
        deadline = monotonic() + 30
        while any(proc.poll() is None for proc in procs):
            if any(proc.poll() not in (None, 0) for proc in procs) or monotonic() > deadline:
                raise RuntimeError(f'peer failure or timeout in {folder.name}')
            sleep(.05)
        if any(proc.returncode for proc in procs):
            raise RuntimeError(f'peer failed in {folder.name}')
    for role in ('host', 'viewer'):
        if (folder / (role + '-pass')).read_bytes() != b'ok':
            raise RuntimeError(f'incomplete {role} in {folder.name}')
    if any((folder / marker).exists() for marker in ('unexpected', 'events')):
        raise RuntimeError('unexpected simulated input')
    for marker in ('captured', 'viewed', 'clicked', 'revoked', 'resumed'):
        if (folder / marker).exists() == deny:
            raise RuntimeError(f'unexpected {marker} result in {folder.name}')
    print('PASS', folder.name)


def run(sdk):
    head = subprocess.check_output(['git', 'rev-parse', '--verify', 'HEAD'], cwd=ROOT, text=True).strip()
    lock = json.loads(subprocess.check_output(['git', 'show', head + ':' + LOCK.name], cwd=ROOT))
    verify(sdk, lock)
    with TemporaryDirectory() as work:
        temp = Path(work)
        env = environment(sdk, temp)
        old = build(temp / 'baseline', BASELINE, env)
        new = build(temp / 'head', head, env)
        verify(sdk, lock)
        print('Testing', BASELINE, head)
        for name, host, viewer in (('old-host', old, new), ('new-host', new, old)):
            exercise(temp / (name + '-deny'), host, viewer, True, env)
            exercise(temp / (name + '-approve'), host, viewer, False, env)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', type=Path, default=os.environ.get('ZANDESK_SDK', ROOT / 'build/zan-0.2.22/sdk'))
    run(parser.parse_args().sdk.resolve())
