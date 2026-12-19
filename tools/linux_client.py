"""Link the pinned Linux objects on Ubuntu and smoke-test on a private Xvfb display."""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


OBJECTS = ('zanc2_zanrt_core.o', 'zanrt_mem.o', 'zanrt_file.o', 'zanrt_decimal.o',
           'zanrt_io_mt.o', 'zanrt_sync.o', 'zan_inflate.o', 'libzancrash.a',
           'libzantimer.a', 'libzancrypto.a')
LIBRARIES = ('-lpthread', '-lm', '-ldl')


def toolchain():
    versions = subprocess.check_output(
        ['dpkg-query', '-W', '-f=${Package}=${Version}\n', 'g++-13', 'binutils',
         'libc6-dev', 'libstdc++-13-dev', 'libgcc-13-dev'], encoding='ascii')
    return dict(line.split('=', 1) for line in versions.splitlines())


def verify_runtime(runtime):
    lines = (runtime / 'zan-runtime.sha256').read_text().splitlines()
    if not lines[0].startswith('# zan-runtime-v1 x86_64-unknown-linux-gnu '):
        raise ValueError('expected x86_64 Linux GNU runtime')
    entries = dict(line.split('  ', 1)[::-1] for line in lines[1:])
    if len(entries) != len(lines) - 1:
        raise ValueError('duplicate runtime record')
    for name in OBJECTS:
        if entries.get(name) != sha256((runtime / name).read_bytes()).hexdigest():
            raise ValueError('runtime checksum mismatch: ' + name)


def smoke():
    # Only invoked inside xvfb-run. Never inherit the WSLg desktop or user profile.
    with subprocess.Popen(['./ZanDesk'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            for _ in range(60):
                if process.poll() is not None:
                    break
                tree = subprocess.check_output(['xwininfo', '-root', '-tree'], timeout=3)
                if b'"ZanDesk"' in tree:
                    time.sleep(.5)
                    if process.poll() is None:
                        print('PASS Linux Xvfb window on isolated display')
                        return
                time.sleep(.15)
            raise RuntimeError('Linux preview failed to open')
        finally:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()


def link(build):
    expected = json.loads(Path('platforms.lock.json').read_bytes())['linux']
    if toolchain() != expected:
        raise ValueError('Ubuntu linker or development package drift')
    with TemporaryDirectory() as work:
        base = Path(work)
        runtime = build / 'rtlinux'
        for name in (*OBJECTS, 'zan-runtime.sha256'):
            shutil.copyfile(runtime / name, base / name)
        verify_runtime(base)
        shutil.copyfile(build / 'gui.o', base / 'gui.o')
        env = dict(PATH='/usr/bin:/bin', HOME=work, TMPDIR=work, LANG='C.UTF-8',
                   ZAN_GUI_BACKEND='cpu', XDG_CONFIG_HOME=work, XDG_DATA_HOME=work,
                   XDG_CACHE_HOME=work, XDG_RUNTIME_DIR=work)
        subprocess.run(['g++-13', '-no-pie', '-Wl,--gc-sections',
                        '-Wl,--wrap=malloc,--wrap=free,--wrap=calloc,--wrap=realloc',
                        'gui.o', *OBJECTS, *LIBRARIES, '-o', 'ZanDesk.symbols'],
                       cwd=base, env=env, check=True)
        subprocess.run(['strip', '-o', 'ZanDesk', 'ZanDesk.symbols'], cwd=base, env=env, check=True)
        dynamic = subprocess.check_output(['readelf', '-d', 'ZanDesk'], cwd=base, env=env)
        if b'[libc.so.6]' not in dynamic or b'RPATH' in dynamic or b'RUNPATH' in dynamic:
            raise ValueError('expected dynamically linked system libc')
        (base / 'config').mkdir()
        (base / 'config/app.json').write_text('{"host":"127.0.0.1","port":8765}')
        subprocess.run(['xvfb-run', '-a', '-s', '-screen 0 1280x960x24 -nolisten tcp',
                        sys.executable, '-I', Path(__file__).resolve(), 'smoke'],
                       cwd=base, env=env, check=True, timeout=30)
        shutil.copyfile(base / 'ZanDesk', build / 'ZanDesk')


if __name__ == '__main__':
    if sys.argv[1:] == ['smoke']:
        smoke()
    elif sys.argv[1:] == ['link']:
        link(Path('build'))
    elif sys.argv[1:] == ['versions']:
        print(json.dumps(toolchain()))
    else:
        raise SystemExit('expected link or versions')
