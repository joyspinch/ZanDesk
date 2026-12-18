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


def check(exe):
    with tempfile.TemporaryDirectory() as temp, closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as peer:
        base = Path(temp)
        (base/'config').mkdir()
        loop = '127.0.0.1'
        peer.bind((loop, 0))
        peer.settimeout(1)
        with socket.socket() as monitor, socket.socket() as service:
            monitor.bind((loop, 0))
            service.bind((loop, 0))
            host = service.getsockname()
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
            for _ in range(12):
                try:
                    assert request('/healthz').strip() == b'ok'
                    break
                except OSError:
                    time.sleep(.1)
            else:
                raise AssertionError('monitor failed to start')
            assert '服务运行中' in request('/').decode()
            count = cfg['maxRooms']
            start = time.monotonic()
            for _ in range(3):
                for i in range(count):
                    tag = i.to_bytes(16, 'big')
                    peer.sendto(b'ZD\x01\x01' + tag, host)
                    assert peer.recv(64) == b'ZD\x01\x03' + tag
            duration = time.monotonic()-start
            state = json.loads(request('/metrics'))
            assert state['AllocatedRooms'] == count and state['DirectoryRequests'] == count*3
            assert state['RateDrops'] == state['FullDrops'] == 0
            assert state['AccountService'] and state['Healthy']
            print('PASS health, dashboard and metrics. Sequential loopback only:', count, 'room keys,', count*3, 'accepted registration packets in', round(duration,3),'seconds')
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == '__main__':
    check(Path(sys.argv[1]).resolve())
