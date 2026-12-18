from pathlib import Path
import sys
from zipfile import ZipFile

base = Path(sys.argv[1])
for package, exe, config in zip(sys.argv[2:], ['ZanDesk.exe', 'ZanDeskServer.exe'], ['app', 'server']):
    files = {exe: base / exe, 'config/app.json': Path(f'config/{config}.json'),
             'README.md': Path('README.md'), 'VERSION': Path('VERSION')}
    source = base / ('server-input' if config == 'server' else 'client-build/artifacts')
    for name in ('DEPENDENCIES.json', 'THIRD-PARTY-NOTICES.txt'):
        files[name] = source / name
    with ZipFile(base / package) as z:
        assert not z.testzip()
        assert sorted(i.filename for i in z.infolist() if not i.is_dir()) == sorted(files)
        for name, path in files.items():
            assert z.read(name) == path.read_bytes(), name
        if config == 'app':
            for asset in [b'client-defaults.json', b'desk-window.html', b'assistance.svg', b'desk-logo.png', b'desk-version.txt']:
                assert asset in z.read(exe), asset
