"""Exercise the actual session and server behind a loopback-only UDP loss model."""
from contextlib import ExitStack
from pathlib import Path
import json
import select
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'tests'))
from loopback import service_address

IP = '127.0.0.1'


def run_relay(server, folder, clients, blocked, proof_only=False):
    """Drive one synthetic pair (one or two processes) in a fresh test directory."""
    with ExitStack() as stack:
        def udp():
            sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            sock.bind((IP, 0))
            return sock

        service = folder / 'server'
        (service / 'config').mkdir(parents=True)
        (folder / 'config').mkdir()
        outage = None
        directory = udp()
        upstream = [udp(), udp()]
        direct = [udp(), udp()]
        peers = [None, None]
        cfg = json.loads((ROOT / 'config/server.json').read_text())
        address = service_address()
        cfg.update(host=IP, port=address[1], tlsIP='')
        (service / 'config/app.json').write_text(json.dumps(cfg))
        (folder / 'config/app.json').write_text(json.dumps({'host': IP, 'port': directory.getsockname()[1]}))
        svc = stack.enter_context(subprocess.Popen([server], cwd=service))
        stack.callback(svc.terminate)
        procs = []
        for program, env in clients:
            proc = stack.enter_context(subprocess.Popen([program], cwd=folder, env=env))
            stack.callback(proc.terminate)
            procs.append(proc)
        deadline = time.monotonic() + 30
        dropped = [0, 0]
        while any(proc.poll() is None for proc in procs):
            if time.monotonic() >= deadline or svc.poll() is not None:
                raise RuntimeError(f'relay timeout or server exit in {folder.name}')
            if any(proc.poll() not in (None, 0) for proc in procs):
                raise RuntimeError(f'relay peer failed in {folder.name}')
            for sock in select.select([directory, *upstream, *direct], [], [], .04)[0]:
                try:
                    data, source = sock.recvfrom(1500)
                except ConnectionResetError:
                    continue
                if source[0] != IP:
                    raise RuntimeError('unexpected non-loopback endpoint')
                if outage is None and (folder / 'outage').exists():
                    outage = time.monotonic() + 3.6
                if outage is not None and time.monotonic() < outage:
                    continue
                if sock is directory:
                    if source not in peers:
                        if (len(data) < 4 or data[:3] != b'ZD\x01' or data[3] not in (1, 2)
                                or peers[data[3] - 1] is not None):
                            raise RuntimeError('unexpected test peer registration')
                        peers[data[3] - 1] = source
                    upstream[peers.index(source)].sendto(data, address)
                elif sock in upstream:
                    role = upstream.index(sock)
                    if source != address or peers[role] is None:
                        raise RuntimeError('unexpected test server endpoint')
                    if len(data) == 26 and data[:4] == b'ZD\x01\x04':
                        data = data[:24] + direct[1-role].getsockname()[1].to_bytes(2, 'big')
                    directory.sendto(data, peers[role])
                else:
                    target = direct.index(sock)
                    if source != peers[1-target]:
                        raise RuntimeError('unexpected direct endpoint')
                    if target in blocked and (not proof_only or data[:3] != b'ZD\x02'):
                        dropped[target] += 1
                    else:
                        direct[1-target].sendto(data, peers[target])
        if any(proc.returncode != 0 for proc in procs) or not all(dropped[i] > 0 for i in blocked):
            raise RuntimeError(f'relay test incomplete in {folder.name}, blocked {blocked}, dropped {dropped}')
        print('PASS blocked inbound', blocked, 'proof only', proof_only, 'dropped', dropped, flush=True)
        return dropped


def check(server, client, blocked, proof_only=False):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        (folder / 'fallback').touch()
        if blocked == (0, 1):
            (folder / 'test-outage').touch()
        run_relay(server, folder, [(client, None)], blocked, proof_only)


if __name__ == '__main__':
    for loss in [(0,), (1,), (0, 1)]:
        check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), loss)
    check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), (1,), True)
