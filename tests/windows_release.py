from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

if len(sys.argv) != 4:
    raise ValueError('expected output directory and two Windows packages')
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
            for asset in [b'client-defaults.json', b'desk-window.html', b'assistance.svg', b'desk-logo.png', b'desk-version.txt']:
                if asset not in files[exe]:
                    raise ValueError('missing Windows asset ' + asset.decode())
