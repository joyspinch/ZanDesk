"""Exercise the actual session and server behind a loopback-only UDP loss model."""
from contextlib import ExitStack
from pathlib import Path
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
IP = '127.0.0.1'


def check(server, client, blocked, proof_only=False):
    with ExitStack() as stack:
        def udp():
            sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            sock.bind((IP, 0))
            return sock

        base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for sub in ['server', 'client']:
            (base / sub / 'config').mkdir(parents=True)
        (base / 'client/fallback').touch()
        outage = None
        if blocked == (0, 1):
            (base / 'client/test-outage').touch()
        directory = udp()
        upstream = [udp(), udp()]
        direct = [udp(), udp()]
        peers = [None, None]
        cfg = json.loads((ROOT / 'config/server.json').read_text())
        with udp() as reserved:
            address = reserved.getsockname()
        cfg.update(host=IP, port=address[1], tlsIP='')
        (base / 'server/config/app.json').write_text(json.dumps(cfg))
        (base / 'client/config/app.json').write_text(json.dumps({'host': IP, 'port': directory.getsockname()[1]}))
        svc = stack.enter_context(subprocess.Popen([server], cwd=base / 'server'))
        stack.callback(svc.terminate)
        proc = stack.enter_context(subprocess.Popen([client], cwd=base / 'client'))
        stack.callback(proc.terminate)
        deadline = time.monotonic() + 26
        dropped = [0, 0]
        while proc.poll() is None:
            assert time.monotonic() < deadline and svc.poll() is None, 'session timed out'
            for sock in select.select([directory, *upstream, *direct], [], [], .04)[0]:
                try:
                    data, source = sock.recvfrom(1500)
                except ConnectionResetError:
                    continue
                if outage is None and (base / 'client/outage').exists():
                    outage = time.monotonic() + 3.6
                if outage is not None and time.monotonic() < outage:
                    continue
                if sock is directory:
                    if source not in peers:
                        assert data[:3] == b'ZD\x01' and data[3] in (1, 2)
                        peers[data[3] - 1] = source
                    upstream[peers.index(source)].sendto(data, address)
                elif sock in upstream:
                    role = upstream.index(sock)
                    if len(data) == 26 and data[:4] == b'ZD\x01\x04':
                        data = data[:24] + direct[1-role].getsockname()[1].to_bytes(2, 'big')
                    directory.sendto(data, peers[role])
                else:
                    target = direct.index(sock)
                    assert source == peers[1-target]
                    if target in blocked and (not proof_only or data[:3] != b'ZD\x02'):
                        dropped[target] += 1
                    else:
                        direct[1-target].sendto(data, peers[target])
        assert proc.returncode == 0 and all(dropped[i] > 0 for i in blocked), (blocked, dropped, proc.returncode)
        print('PASS blocked inbound', blocked, 'proof only', proof_only, 'dropped', dropped, flush=True)


if __name__ == '__main__':
    for loss in [(0,), (1,), (0, 1)]:
        check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), loss)
    check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), (1,), True)
