"""Run isolated startup checks against an already-built ZanDeskServer executable."""

import argparse
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time


LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 8765
ERROR_LOG = "ZanDeskServer.error.log"
TIMEOUT = 5


def udp_socket():
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def config_ports():
    with udp_socket() as first, udp_socket() as second:
        first.bind((LOOPBACK, 0))
        second.bind((LOOPBACK, 0))
        return first.getsockname()[1], second.getsockname()[1]


def write_config(base, port, host=LOOPBACK, **overrides):
    path = base / "config" / "app.json"
    path.parent.mkdir(exist_ok=True)
    config = {
        "host": host,
        "port": port,
        "maxRooms": 1024,
        "requestsPerSecond": 500,
        "inviteSeconds": 300,
        "pairSeconds": 20,
    }
    config.update(overrides)
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


@contextmanager
def start(exe, cwd, env):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with subprocess.Popen([exe], cwd=cwd, env=env, creationflags=flags,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=TIMEOUT)


def wait_for_registration(proc, client, endpoint, request):
    expected = b"ZD\x01\x03" + request[4:]
    client.settimeout(0.15)
    deadline = time.monotonic() + TIMEOUT
    while proc.poll() is None and time.monotonic() < deadline:
        client.sendto(request, endpoint)
        try:
            reply, peer = client.recvfrom(64)
        except (socket.timeout, ConnectionResetError):
            continue
        assert peer == endpoint and reply == expected, (peer, reply)
        return
    if proc.poll() is None:
        proc.kill()
    output, _ = proc.communicate(timeout=TIMEOUT)
    raise AssertionError(f"No UDP reply on {endpoint}, exit {proc.returncode}: {output!r}")


def check_listening(exe, cwd, env, port):
    request = b"ZD\x01\x01" + os.urandom(16)
    started = time.monotonic()
    with start(exe, cwd, env) as proc, udp_socket() as client:
        wait_for_registration(proc, client, (LOOPBACK, port), request)
        ready_seconds = time.monotonic() - started
        # A service started on the port must reject a later reusable bind.
        with udp_socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                other.bind((LOOPBACK, port))
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EADDRINUSE, 10013, 10048):
                    raise
            else:
                raise AssertionError(f"UDP port {port} could be shared")
        return ready_seconds


def check_leases(exe, cwd, env, port):
    endpoint = (LOOPBACK, port)
    prefix = b"ZD\x01"
    tag = os.urandom(16)
    register = prefix + b"\x01" + tag
    join = prefix + b"\x02" + tag
    with start(exe, cwd, env) as proc, udp_socket() as host, udp_socket() as guest:
        for peer in (host, guest):
            peer.bind((LOOPBACK, 0))
            peer.settimeout(1)
        wait_for_registration(proc, host, endpoint, register)
        host.settimeout(1)
        time.sleep(1.2)
        host.sendto(register, endpoint)
        assert host.recv(64) == prefix + b"\x03" + tag
        time.sleep(1.2)  # Past the original 2-second invite, within the renewal.
        guest.sendto(join, endpoint)
        reply = prefix + b"\x04" + tag + socket.inet_aton(LOOPBACK)
        assert guest.recv(64) == reply + host.getsockname()[1].to_bytes(2, "big")
        time.sleep(1.2)
        host.sendto(register, endpoint)
        assert host.recv(64) == reply + guest.getsockname()[1].to_bytes(2, "big")
        time.sleep(1.2)  # Past the original 2-second pair lease.
        guest.sendto(join, endpoint)
        assert guest.recv(64) == prefix + b"\x05" + tag


def check_failure(exe, cwd, env, *details, log_dir=None):
    log = (exe.parent if log_dir is None else log_dir) / ERROR_LOG
    log.unlink(missing_ok=True)
    with start(exe, cwd, env) as proc:
        output, _ = proc.communicate(timeout=TIMEOUT)
    assert proc.returncode == 1, (proc.returncode, output)
    assert log.is_file(), (log, output)
    message = log.read_text(encoding="utf-8")
    for text in ("startup failed", *details):
        assert text in message and text.encode() in output, (text, message, output)


def run(exe, root):
    app = root / "server bin 服务端"
    cwd = root / "launch dir 启动"
    temp = root / "temp"
    for directory in (app, cwd, temp):
        directory.mkdir()
    env = dict(os.environ, TEMP=str(temp), TMP=str(temp))
    copy = app / exe.name
    shutil.copy2(exe, copy)
    log = app / ERROR_LOG

    # Fail clearly if a local process already owns the fixed default port.
    with udp_socket() as held:
        held.bind((LOOPBACK, DEFAULT_PORT))
    ready_seconds = check_listening(copy, cwd, env, DEFAULT_PORT)
    assert not log.exists() and not (cwd / "config").exists() and not (app / "config").exists()
    print(f"PASS default loopback without configuration, first UDP reply after {ready_seconds * 1000:.0f} ms")

    exe_port, cwd_port = config_ports()
    exe_config = write_config(app, exe_port)
    check_listening(copy, cwd, env, exe_port)
    print("PASS executable directory config from a different cwd")

    cwd_config = write_config(cwd, cwd_port, inviteSeconds=2, pairSeconds=2)
    before = cwd_config.read_bytes(), exe_config.read_bytes()
    ready_seconds = check_listening(copy, cwd, env, cwd_port)
    assert (cwd_config.read_bytes(), exe_config.read_bytes()) == before
    print(f"PASS cwd config takes priority and both files are preserved, first UDP reply after {ready_seconds * 1000:.0f} ms")
    check_leases(copy, cwd, env, cwd_port)
    print("PASS unpaired host renews its invitation and paired host cannot extend the pair lease")

    cwd_config.write_text("{", encoding="utf-8")
    check_failure(copy, cwd, env, "launch dir", "app.json", "Malformed JSON")
    assert cwd_config.read_text(encoding="utf-8") == "{"
    print("PASS malformed cwd config fails even with a valid executable config")

    for invalid_host in ("bad-address", 123):
        write_config(cwd, cwd_port, invalid_host)
        check_failure(copy, cwd, env, "app.json", "Invalid bind address")
    for name, maximum in (("port", 65535), ("maxRooms", 65536), ("requestsPerSecond", 100000),
                          ("inviteSeconds", 3600), ("pairSeconds", 60)):
        for value in (0, maximum + 1, True, "1", 1.5):
            overrides = {name: value}
            write_config(cwd, overrides.pop("port", cwd_port), **overrides)
            check_failure(copy, cwd, env, "app.json", f"Invalid config: {name}")
    print("PASS type and range validation for all six settings")

    cwd_config.unlink()
    cwd_config.mkdir()
    check_failure(copy, cwd, env, "launch dir", "app.json")
    cwd_config.rmdir()
    print("PASS a directory at the explicit config path is diagnosed")

    # TEST-NET-1 is used only for a local bind attempt. No packet is sent there.
    write_config(cwd, cwd_port, "192.0.2.42")
    check_failure(copy, cwd, env, f"Cannot bind UDP 192.0.2.42:{cwd_port}", "socket error")
    print("PASS unassigned bind address is diagnosed")

    with udp_socket() as held:
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind((LOOPBACK, 0))
        port = held.getsockname()[1]
        write_config(cwd, port)
        check_failure(copy, cwd, env, f"Cannot bind UDP {LOOPBACK}:{port}", "socket error")
    print("PASS reusable UDP port conflict exits and writes an error log")

    if os.name == "nt":
        log.unlink()
        log.mkdir()  # Force the executable-directory log write to fail.
        write_config(cwd, 0)
        check_failure(copy, cwd, env, "Invalid config: port", log_dir=temp)
        print("PASS Windows startup log falls back to TEMP")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    exe = parser.parse_args().server.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="startup-", dir=exe.parent) as directory:
        run(exe, Path(directory))


if __name__ == "__main__":
    main()
