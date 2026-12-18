"""Assemble desktop/server archives and a checked, complete offline release."""
from base64 import b64decode, b64encode
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
import argparse
import json
import shutil

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('source', type=Path, help='directory containing compiled executables and mobile/Apple packages')
parser.add_argument('--out', type=Path, default=root / 'build/release')
args = parser.parse_args()
src, out = args.source.resolve(), args.out.resolve()
out.mkdir(parents=True, exist_ok=True)
client = (root / 'config/app.json').read_bytes()
server = (root / 'config/server.json').read_bytes()
readme = (root / 'README.md').read_bytes()
defaults = json.loads(client)
assert set(defaults) in ({'host', 'port'}, {'host', 'port', 'accountServer', 'accountPin'})
assert json.loads(server)['tlsIP'] == defaults['host']
if 'accountPin' in defaults:
    pin = b64decode(defaults['accountPin'], validate=True)
    assert len(pin) == 32 and b64encode(pin).decode() == defaults['accountPin']
    assert defaults['accountServer'] == f"{defaults['host']}:{defaults['port']}"
assert json.loads(server)['port'] == json.loads(client)['port']
assert json.loads(server)['host'] == '0.0.0.0'
launcher = b'''#!/bin/sh
set -eu
cd "$(dirname "$0")"
export ZAN_GUI_BACKEND="${ZAN_GUI_BACKEND:-cpu}"
exec ./ZanDesk "$@"
'''


def archive(name, contents):
    with ZipFile(out / name, 'w') as z:
        for path, data in contents.items():
            info = ZipInfo(path)
            info.create_system = 3
            info.external_attr = (0o100755 if path.startswith('ZanDesk') else 0o100644) << 16
            z.writestr(info, data, compress_type=ZIP_DEFLATED)
    with ZipFile(out / name) as z:
        assert z.testzip() is None and set(z.namelist()) == set(contents)
        assert all(z.read(path) == data for path, data in contents.items())
    return name


def check_client(data):
    for asset in (b'client-defaults.json', b'desk-window.html', b'assistance.svg'):
        assert asset in data, asset


files = []
for platform, binary, srv in [('win-x64', 'ZanDesk.exe', 'ZanDeskServer.exe'),
                              ('linux-x64', 'ZanDesk', 'ZanDeskServer-linux-x64')]:
    data = (src / binary).read_bytes()
    check_client(data)
    contents = {binary: data, 'config/app.json': client, 'README.md': readme}
    if platform == 'linux-x64':
        contents['ZanDesk.sh'] = launcher
    files.append(archive(f'ZanDesk-{platform}.zip', contents))
    program = 'ZanDeskServer' if platform == 'linux-x64' else srv
    files.append(archive(f'ZanDeskServer-{platform}.zip', {
        program: (src / srv).read_bytes(), 'config/app.json': server, 'README.md': readme}))

for name, binary in [('ZanDesk.apk', 'lib/arm64-v8a/libmain.so'),
                     ('ZanDesk-x64.apk', 'lib/x86_64/libmain.so'),
                     ('ZanDesk.ipa', 'Payload/ZanDesk.app/ZanDesk'),
                     ('ZanDesk-macos-arm64.zip', 'ZanDesk.app/Contents/MacOS/ZanDesk'),
                     ('ZanDesk-macos-x64.zip', 'ZanDesk.app/Contents/MacOS/ZanDesk')]:
    with ZipFile(src / name) as z:
        assert z.testzip() is None
        check_client(z.read(binary))
        assert not any(n.lower().endswith(('.db', '.pem', '.key', 'connection.txt')) for n in z.namelist())
    if src != out:
        shutil.copy2(src / name, out / name)
    files.append(name)

(out / 'README.md').write_bytes(readme)
files.append('README.md')
checks = ''.join(sha256((out / name).read_bytes()).hexdigest() + '  ' + name + '\n' for name in sorted(files))
(out / 'SHA256SUMS').write_bytes(checks.encode())
files.append('SHA256SUMS')
with ZipFile(out / 'ZanDesk-full.zip', 'w', compression=ZIP_DEFLATED) as z:
    for name in files:
        z.write(out / name, name)
with ZipFile(out / 'ZanDesk-full.zip') as z:
    assert z.testzip() is None and set(z.namelist()) == set(files)
    for line in checks.splitlines():
        digest, name = line.split()
        assert sha256(z.read(name)).hexdigest() == digest
print('PASS release', out, sorted(files))
