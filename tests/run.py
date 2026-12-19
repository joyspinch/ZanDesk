"""Launch only local test processes, with a private directory and UDP port."""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
build = root / 'build' / 'test'
ext = '.exe' if os.name == 'nt' else ''
sys.dont_write_bytecode = True
sys.path.insert(0, str(root / 'tools'))
import tab_modules


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


def wait_file(path, proc):
    deadline = time.monotonic() + 6
    while not path.exists():
        if proc.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError(f'{path.name} missing, exit={proc.poll()}')
        time.sleep(.02)


def check_directory(endpoint):
    def no_reply(peer):
        try:
            reply = peer.recv(64)
        except socket.timeout:
            return
        raise AssertionError(f'Unexpected directory reply: {reply!r}')

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as a, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as b, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as other:
        for peer in (a, b, other):
            peer.settimeout(.2)
            peer.bind(('127.0.0.1', 0))
        tag = os.urandom(16)
        host = b'ZD\x01\x01' + tag
        guest = b'ZD\x01\x02' + tag
        cancel = b'ZD\x01\x06' + tag
        waiting = b'ZD\x01\x03' + tag
        # Keep startup retries on another socket. Delayed readiness replies must
        # not be confused with replies to the endpoint-isolation checks below.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.settimeout(.2)
            for _ in range(25):
                probe.sendto(guest, endpoint)
                try:
                    assert probe.recv(64) == b'ZD\x01\x05' + tag
                    break
                except (socket.timeout, ConnectionResetError):
                    time.sleep(.05)
            else:
                raise RuntimeError('No directory response')
        a.sendto(host, endpoint)
        assert a.recv(64) == waiting

        other.sendto(cancel, endpoint)
        no_reply(other)
        other.sendto(host, endpoint)
        assert other.recv(64) == b'ZD\x01\x07' + tag
        a.sendto(guest, endpoint)
        no_reply(a)

        reply = b'ZD\x01\x04' + tag + socket.inet_aton('127.0.0.1')
        b.sendto(guest, endpoint)
        assert b.recv(64) == reply + a.getsockname()[1].to_bytes(2, 'big')
        b.sendto(cancel, endpoint)
        other.sendto(cancel, endpoint)
        other.sendto(guest, endpoint)
        other.sendto(host, endpoint)
        other.sendto(host + b'frame', endpoint)
        a.sendto(b'input' + tag, endpoint)
        for peer in (other, a, b):
            no_reply(peer)
        a.sendto(host, endpoint)
        assert a.recv(64) == reply + b.getsockname()[1].to_bytes(2, 'big')

        a.sendto(cancel, endpoint)
        no_reply(a)
        b.sendto(guest, endpoint)
        assert b.recv(64) == b'ZD\x01\x05' + tag
        other.sendto(host, endpoint)
        assert other.recv(64) == waiting
        other.sendto(cancel, endpoint)
        other.sendto(cancel, endpoint)
        no_reply(other)
        b.sendto(guest, endpoint)
        assert b.recv(64) == b'ZD\x01\x05' + tag
        print('PASS directory v1 packet format, tag conflicts, endpoint isolation and unregister')


def check_remap(work, during_proof=False, host_first=False):
    # Simulate a changed UDP mapping either before the first public value
    # or between that value and the encrypted proof.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as directory, \
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stale:
        for sock in (directory, stale):
            sock.bind(('127.0.0.1', 0))
            sock.settimeout(3)
        (work / 'config').mkdir()
        (work / 'config/app.json').write_text(json.dumps({'port': directory.getsockname()[1]}))
        client = subprocess.Popen([build / ('LinkTest' + ext)], cwd=work)
        try:
            header, host = directory.recvfrom(64)
            guest_query, guest = directory.recvfrom(64)
            tag = hashlib.sha256(b'ZanDesk/2/00123456').digest()[:16]
            assert header == b'ZD\x01\x01' + tag and guest_query == b'ZD\x01\x02' + tag
            directory.sendto(b'ZD\x01\x03' + header[4:], host)
            reply = b'ZD\x01\x04' + header[4:] + socket.inet_aton('127.0.0.1')
            directory.sendto(reply + stale.getsockname()[1].to_bytes(2, 'big'), host)
            directory.sendto(reply + host[1].to_bytes(2, 'big'), guest)
            wait_file(work / 'paired', client)
            if host_first:
                # Delay the guest offer so the host challenge always arrives first.
                (work / 'host-first').touch()
            (work / 'stopped').touch()
            if during_proof:
                # Forward only the challenge. Replies to this mapping are lost.
                challenge, source = stale.recvfrom(1200)
                assert source == host and challenge[:4] == b'ZD\x02\x01'
                stale.sendto(challenge, guest)
            assert client.wait(timeout=8) == 0
            assert (work / 'passed').exists()
            phase = 'during proof' if during_proof else 'before handshake'
            print('PASS direct encrypted round trip after port remap', phase + (', host first' if host_first else ''))
        finally:
            stop(client)


def check_link_failure(work):
    (work / 'config').mkdir()
    (work / 'config/app.json').write_text('{"port":0}')
    result = subprocess.run([build / ('LinkTest' + ext)], cwd=work, timeout=5, stdout=subprocess.PIPE)
    if (result.returncode != 1 or b'FAIL link test: Config port' not in result.stdout
            or (work / 'paired').exists() or (work / 'passed').exists()):
        raise RuntimeError('LinkTest did not report a failed configuration check')
    print('PASS invalid port fails before pairing')


def run(work, tabs_only=False):
    cfg = json.loads((root / 'config/server.json').read_text())
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(('127.0.0.1', 0))
        cfg.update(host='127.0.0.1', tlsIP='127.0.0.1', port=sock.getsockname()[1])
    (work / 'config').mkdir()
    (work / 'config/app.json').write_text(json.dumps(cfg))
    if tabs_only:
        (work / 'tabs').touch()
        server = subprocess.Popen([build / 'ZanDeskServer.exe'], cwd=work)
        try:
            tab_modules.run(build, work, json.loads((root / 'platforms.lock.json').read_bytes())['clientInventory'])
        finally:
            stop(server)
        return
    server = subprocess.Popen([build / ('ZanDeskServer' + ext)], cwd=work)
    try:
        check_directory((cfg['host'], cfg['port']))
        client = subprocess.Popen([build / ('LinkTest' + ext)], cwd=work)
        try:
            wait_file(work / 'paired', client)
            stop(server)
            (work / 'stopped').touch()
            assert client.wait(timeout=8) == 0
            print((work / 'passed').read_text())
        finally:
            stop(client)
    finally:
        stop(server)
    server = subprocess.Popen([build / ('ZanDeskServer' + ext)], cwd=work)
    try:
        subprocess.run([build / ('SessionTest' + ext)], cwd=work, timeout=70, check=True)
        print((work / 'session-pass').read_text())
        multi = work / 'multi'
        (multi / 'config').mkdir(parents=True)
        (multi / 'config/app.json').write_text(json.dumps(cfg))
        (multi / 'tabs').touch()
        subprocess.run([build / ('SessionTest' + ext)], cwd=multi, timeout=45, check=True)
        print((multi / 'tabs-pass').read_text())
        if os.name == 'nt':
            tab_modules.run(build, multi, json.loads((root / 'platforms.lock.json').read_bytes())['clientInventory'])
    finally:
        stop(server)


if __name__ == '__main__':
    if os.name == 'nt' and sys.argv[1:] == ['--tabs-only']:
        with tempfile.TemporaryDirectory() as folder:
            run(Path(folder), tabs_only=True)
        sys.exit(0)
    if sys.argv[1:]:
        raise ValueError('unexpected test arguments')
    with tempfile.TemporaryDirectory() as folder:
        check_link_failure(Path(folder))
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
    # The test build redirects LAN discovery to loopback. No directory or external network.
    for mode in ('automatic', 'manual'):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            (work / 'lan').touch()
            if mode == 'manual':
                (work / 'manual').touch()
            subprocess.run([build / ('SessionTest' + ext)], cwd=work, timeout=70, check=True)
            print('LAN', mode, (work / 'session-pass').read_text())
    with tempfile.TemporaryDirectory() as folder:
        check_remap(Path(folder))
    with tempfile.TemporaryDirectory() as folder:
        check_remap(Path(folder), during_proof=True)
    with tempfile.TemporaryDirectory() as folder:
        check_remap(Path(folder), during_proof=True, host_first=True)
