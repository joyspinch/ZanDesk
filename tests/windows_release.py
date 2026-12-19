from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

if len(sys.argv) not in (4, 5):
    raise ValueError('expected output directory, two Windows ZIPs and optional unsigned MSIX')
base = Path(sys.argv[1])
for package, exe, config in zip(sys.argv[2:], ['ZanDesk.exe', 'ZanDeskServer.exe'], ['app', 'server']):
    files = {exe: (base / exe).read_bytes()}
    for path in ('README.md', 'VERSION', f'config/{config}.json'):
        files['config/app.json' if path.startswith('config/') else path] = subprocess.check_output(
            ['git', 'show', 'HEAD:' + path])
    source = base / ('server-input' if config == 'server' else 'client-build/artifacts')
    for name in ('DEPENDENCIES.json', 'THIRD-PARTY-NOTICES.txt'):
        files[name] = (source / name).read_bytes()
    with ZipFile(base / package) as z:
        if z.testzip() or z.namelist() != sorted(files):
            raise ValueError('unexpected Windows archive contents or order')
        for item in z.infolist():
            mode = 0o100755 if item.filename == exe else 0o100644
            if (item.date_time != (1980, 1, 1, 0, 0, 0) or item.external_attr >> 16 != mode
                    or z.read(item) != files[item.filename]):
                raise ValueError('unexpected Windows entry ' + item.filename)
        if config == 'app':
            if len(sys.argv) == 5:
                msix = base / sys.argv[4]
                evidence = json.loads((base / (msix.name + '.tools.json')).read_bytes())
                lock = json.loads(subprocess.check_output(['git', 'show', 'HEAD:platforms.lock.json']))
                with ZipFile(msix) as package:
                    if (evidence['unsignedSHA256'] != sha256(msix.read_bytes()).hexdigest()
                            or evidence['tools'] != lock['clientInventory']['payload']['tools']
                            or any(evidence[k] != v for k, v in lock['windowsPackaging'].items())
                            or evidence['unpackedFiles'] != sorted(set(package.namelist()) - {'[Content_Types].xml'})):
                        raise ValueError('incorrect MSIX build evidence')
                    for name in (exe, 'config/app.json', 'DEPENDENCIES.json', 'THIRD-PARTY-NOTICES.txt'):
                        if package.read(name) != files[name]:
                            raise ValueError('MSIX differs from portable ZIP for ' + name)
            for asset in [b'client-defaults.json', b'desk-window.html', b'assistance.svg', b'desk-logo.png', b'desk-version.txt']:
                if asset not in files[exe]:
                    raise ValueError('missing Windows asset ' + asset.decode())
