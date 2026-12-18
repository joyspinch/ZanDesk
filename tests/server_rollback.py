"""Test a locally verified native server between two starts of the Git baseline on loopback."""
import argparse
from contextlib import closing
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from zipfile import ZipFile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from database import check, snapshot


BASELINE = '828aab8670b5860368d18edb15e72c824c2c08fb'
LOOP = '127.0.0.1'


def baseline(work):
    source = subprocess.check_output(['git', 'archive', '--format=zip', BASELINE, '--',
                                      'accounts/*.go', 'accounts/go.mod', 'accounts/go.sum'], cwd=ROOT)
    with ZipFile(BytesIO(source)) as archive:
        archive.extractall(work / 'source')
    program = work / ('baseline.exe' if os.name == 'nt' else 'baseline')
    env = dict(os.environ, GOWORK='off', GOTOOLCHAIN='local', GOENV='off', GOFLAGS='',
               GOPROXY='off', GONOPROXY='none', GOVCS='*:off', CGO_ENABLED='0')
    subprocess.run(['go', 'build', '-mod=readonly', '-trimpath', '-buildvcs=false', '-o', program, '.'],
                   cwd=work / 'source/accounts', env=env, check=True)
    return program


def boot(program, profile, config):
    cfg = json.loads(config)
    cfg.update(host=LOOP, tlsIP=LOOP, disableRelay=True, monitorPort=0)
    with socket.socket() as tcp:
        tcp.bind((LOOP, 0))
        cfg['port'] = tcp.getsockname()[1]
    path = profile / 'config/app.json'
    path.parent.mkdir(exist_ok=True)
    settings = json.dumps(cfg).encode()
    path.write_bytes(settings)
    with subprocess.Popen([program], cwd=profile, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
                peer.bind((LOOP, 0))
                peer.settimeout(.25)
                endpoint = (LOOP, cfg['port'])
                tag = bytes(range(16))
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        raise RuntimeError('server exited during compatibility test')
                    peer.sendto(b'ZD\x01\x01' + tag, endpoint)
                    try:
                        packet, address = peer.recvfrom(64)
                    except ConnectionResetError:
                        # Windows reports an ICMP port-unreachable immediately during startup.
                        time.sleep(.05)
                        continue
                    except TimeoutError:
                        continue
                    if packet == b'ZD\x01\x03' + tag and address == endpoint:
                        break
                else:
                    raise RuntimeError('server startup timed out')
            code = (profile / 'data/connection.txt').read_text().strip()
            endpoint, pin = code.split('#')
            if endpoint != f"{LOOP}:{cfg['port']}" or not pin or path.read_bytes() != settings:
                raise RuntimeError('service configuration or identity mismatch')
            return pin
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def run(current, previous=None):
    with TemporaryDirectory() as directory:
        work = Path(directory)
        def isolated(program, name):
            path = work / (name + ('.exe' if os.name == 'nt' else ''))
            shutil.copyfile(program, path)
            path.chmod(0o700)
            return path
        before = baseline(work) if previous is None else isolated(previous, 'previous')
        current = isolated(current, 'current')
        profile = work / 'profile'
        profile.mkdir()
        old_settings = subprocess.check_output(['git', 'show', BASELINE + ':config/server.json'], cwd=ROOT)
        new_settings = (ROOT / 'config/server.json').read_bytes()
        old_pin = boot(before, profile, old_settings)
        database = profile / 'data/ZanDesk.db'
        with closing(sqlite3.connect(database)) as db:
            db.executescript("""
                PRAGMA foreign_keys=ON;
                INSERT INTO users VALUES(1,'fixture',zeroblob(16),zeroblob(32));
                INSERT INTO devices VALUES(1,'0000000000000001','回退前的备注',1);
                INSERT INTO sessions VALUES(zeroblob(32),1,1);
                INSERT INTO bindings VALUES(1,'0000000000000001',zeroblob(32),zeroblob(32),0);
            """)
            check(db)
        backup = work / 'before.db'
        snapshot(database, backup)
        if boot(current, profile, old_settings) != old_pin:
            raise RuntimeError('upgrade changed service identity')
        with closing(sqlite3.connect(database)) as db:
            check(db)
            if db.execute('SELECT note FROM devices').fetchall() != [('回退前的备注',)]:
                raise RuntimeError('upgrade lost device notes')
            db.execute("UPDATE devices SET note='新版备注'")
            db.commit()
        # Restore to a separate profile. Keep the upgraded database and its contents intact.
        restored = work / 'rollback'
        (restored / 'data').mkdir(parents=True)
        # Share only the ephemeral test identity, retaining its protected Windows DACL.
        os.link(profile / 'data/tls-key.pem', restored / 'data/tls-key.pem')
        copy = restored / 'data/ZanDesk.db'
        snapshot(backup, copy, restore=True)
        if boot(before, restored, new_settings) != old_pin:
            raise RuntimeError('rollback changed service identity')
        with closing(sqlite3.connect(copy)) as db:
            check(db)
            if (db.execute('SELECT note FROM devices').fetchall() != [('回退前的备注',)]
                    or db.execute('SELECT 1 FROM sessions').fetchone()
                    or db.execute('SELECT active_session FROM bindings').fetchall() != [(None,)]):
                raise RuntimeError('rollback data or session cleanup failed')
        with closing(sqlite3.connect(database)) as db:
            if db.execute('SELECT note FROM devices').fetchall() != [('新版备注',)]:
                raise RuntimeError('rollback overwrote upgraded database')
        print('PASS baseline, upgrade and restored baseline on loopback, identity and notes preserved, sessions cleared')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('current', type=Path)
    parser.add_argument('--baseline', type=Path, help='locally verified 828aab8 program for a host without Go')
    args = parser.parse_args()
    run(args.current, args.baseline)
