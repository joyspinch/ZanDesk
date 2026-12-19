"""Exercise both roles of the baseline and HEAD Windows session code on loopback."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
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
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'tools'))
from fallback import run_relay
from go_toolchain import select_go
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


def build_server(folder, revision, env):
    source = subprocess.check_output(['git', 'archive', '--format=zip', revision, '--',
                                      'accounts/*.go', 'accounts/go.mod', 'accounts/go.sum'], cwd=ROOT)
    with ZipFile(BytesIO(source)) as archive:
        archive.extractall(folder)
    program = folder / 'server.exe'
    subprocess.run(['go', 'build', '-trimpath', '-buildvcs=false', '-o', program, '.'],
                   cwd=folder / 'accounts', env=env, check=True, timeout=180)
    return program


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


def direct(folder, clients):
    with ExitStack() as stack:
        procs = []
        for program, env in clients:
            proc = subprocess.Popen([program], cwd=folder, env=env)
            stack.callback(stop, proc)
            procs.append(proc)
        deadline = monotonic() + 30
        while any(proc.poll() is None for proc in procs):
            if any(proc.poll() not in (None, 0) for proc in procs) or monotonic() > deadline:
                raise RuntimeError(f'peer failure or timeout in {folder.name}')
            sleep(.05)
        if any(proc.returncode for proc in procs):
            raise RuntimeError(f'peer failed in {folder.name}')


def exercise(folder, host, viewer, deny, env, server):
    folder.mkdir()
    if deny:
        (folder / 'deny').touch()
    clients = [(program, dict(env, ZANDESK_TEST_ROLE=role))
               for role, program in (('host', host), ('viewer', viewer))]
    dropped = [0, 0]
    if server is None:
        direct(folder, clients)
    else:
        (folder / 'relay').touch()
        dropped = run_relay(server, folder, clients, (0, 1))
    for role in ('host', 'viewer'):
        if (folder / (role + '-pass')).read_bytes() != b'ok':
            raise RuntimeError(f'incomplete {role} in {folder.name}')
    if any((folder / marker).exists() for marker in ('unexpected', 'events')):
        raise RuntimeError('unexpected simulated input')
    for marker, value in (('captured', b'synthetic'), ('viewed', b'ok'), ('clicked', b'right'),
                          ('revoked', b'ok'), ('resumed', b'ok')):
        path = folder / marker
        if path.exists() == deny or (not deny and path.read_bytes() != value):
            raise RuntimeError(f'unexpected {marker} result in {folder.name}')
    print('PASS', folder.name, flush=True)
    return dropped


def run(sdk):
    head = subprocess.check_output(['git', 'rev-parse', '--verify', 'HEAD'], cwd=ROOT, text=True).strip()
    lock_bytes = subprocess.check_output(['git', 'show', head + ':' + LOCK.name], cwd=ROOT)
    lock = json.loads(lock_bytes)
    verify(sdk, lock)
    with TemporaryDirectory() as work:
        temp = Path(work)
        env = environment(sdk, temp)
        go = select_go(ROOT, env)
        old = build(temp / 'baseline', BASELINE, env)
        new = build(temp / 'head', head, env)
        routes = [('direct', None), ('old-relay', build_server(temp / 'old-service', BASELINE, env)),
                  ('new-relay', build_server(temp / 'new-service', head, env))]
        verify(sdk, lock)
        print('Testing', BASELINE, head, go, flush=True)
        results = []
        for route, server in routes:
            for name, host, viewer in (('old-host', old, new), ('new-host', new, old)):
                for decision in ('deny', 'approve'):
                    dropped = exercise(temp / f'{route}-{name}-{decision}', host, viewer,
                                       decision == 'deny', env, server)
                    results.append(dict(route=route, host=name, decision=decision, droppedDirect=dropped))
        return dict(baseline=BASELINE, revision=head, go=go, sdkLockSHA256=sha256(lock_bytes).hexdigest(),
                    transport='loopback', adapters='synthetic', passed=results)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', type=Path, default=os.environ.get('ZANDESK_SDK', ROOT / 'build/zan-0.2.22/sdk'))
    parser.add_argument('--report', type=Path, help='write a new JSON report only on full success')
    args = parser.parse_args()
    if args.report and args.report.exists():
        parser.error('report already exists')
    report = run(args.sdk.resolve())
    if args.report:
        with args.report.open('x', encoding='utf-8', newline='\n') as output:
            json.dump(report, output, indent=2, sort_keys=True)
            output.write('\n')
