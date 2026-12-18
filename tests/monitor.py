"""Exercise a release server on loopback with an isolated profile and no real clients."""
from contextlib import closing
from pathlib import Path
import json
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import build_opener, ProxyHandler

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from loopback import service_address


def check(exe):
    with tempfile.TemporaryDirectory() as temp, closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as peer:
        base = Path(temp)
        (base/'config').mkdir()
        loop = '127.0.0.1'
        peer.bind((loop, 0))
        peer.settimeout(1)
        with socket.socket() as monitor:
            monitor.bind((loop, 0))
            host = service_address()
            monitor_port = monitor.getsockname()[1]
        cfg = json.loads(Path('config/server.json').read_text())
        cfg.update(host=loop, port=host[1], tlsIP=loop, monitorPort=monitor_port)
        (base/'config/app.json').write_text(json.dumps(cfg))
        proc = subprocess.Popen([exe], cwd=base, stderr=subprocess.PIPE)
        try:
            root = f'http://{loop}:{monitor_port}'
            opener = build_opener(ProxyHandler({}))
            def request(path):
                with opener.open(root + path, timeout=3) as reply:
                    return reply.read()
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    # Only surface the startup error, never the temporary setup code.
                    errors = [line for line in proc.stderr.read().decode(errors='replace').splitlines()
                              if line.startswith('ZanDeskServer startup failed:')]
                    raise RuntimeError(f'monitor exited with {proc.returncode}: {errors}')
                try:
                    if request('/healthz').strip() != b'ok':
                        raise AssertionError('unexpected health response')
                    break
                except OSError:
                    time.sleep(.1)
            else:
                raise AssertionError('monitor failed to start')
            if '服务运行中' not in request('/').decode():
                raise AssertionError('dashboard missing service status')
            count = cfg['maxRooms']
            start = time.monotonic()
            for _ in range(3):
                for i in range(count):
                    tag = i.to_bytes(16, 'big')
                    peer.sendto(b'ZD\x01\x01' + tag, host)
                    if peer.recvfrom(64) != (b'ZD\x01\x03' + tag, host):
                        raise AssertionError('unexpected registration response or source')
            duration = time.monotonic()-start
            state = json.loads(request('/metrics'))
            if (state['AllocatedRooms'] != count or state['DirectoryRequests'] != count*3
                    or state['RateDrops'] != 0 or state['FullDrops'] != 0
                    or not state['AccountService'] or not state['Healthy']):
                raise AssertionError('unexpected monitor counters or health state')
            print('PASS health, dashboard and metrics. Sequential loopback only:', count, 'room keys,', count*3, 'accepted registration packets in', round(duration,3),'seconds')
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.communicate(timeout=5)


if __name__ == '__main__':
    check(Path(sys.argv[1]).resolve())
