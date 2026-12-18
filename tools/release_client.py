"""Build Windows and Apple clients from a Git snapshot and a verified Zan SDK."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from zan_sdk import ROOT, LOCK, encoded, verify


APPLE = ('macos-arm64', 'macos-x64', 'ios')
OUTPUTS = {'desktop': 'ZanDesk.exe', 'ios': 'ZanDesk.ipa',
           **{target: f'ZanDesk-{target}.zip' for target in APPLE[:2]}}


def snapshot(dest, revision):
    data = subprocess.check_output(['git', '-c', 'core.autocrlf=false', 'archive', '--format=zip',
                                    revision, '--', 'client', 'helper', 'accounts', 'icons', 'config',
                                    'tests', 'tools', 'build.sh', 'VERSION', 'zan.proj', LOCK.name], cwd=ROOT)
    with ZipFile(BytesIO(data)) as archive:
        archive.extractall(dest)
    return json.loads((dest / LOCK.name).read_bytes())


def environment(sdk, temp):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('ZAN_', 'LLVM_'))}
    env.update(ZANC=(sdk / 'build/zanc2.exe').as_posix(), PYTHON=Path(sys.executable).as_posix(),
               ZAN_RUNTIME_SRC=str(sdk / 'src/runtime'), ZAN_ACCEL_SRC=str(sdk / 'src/accel'),
               ZAN_STDLIB_DIR=str(sdk / 'stdlib'), ZAN_TOOLCHAIN_DIR=str(sdk / 'toolchain'),
               ZAN_LLVM_LIB=str(sdk / 'build/LLVM-C.dll'), ZAN_RUNTIME_CACHE_DIR=str(temp / 'rt'),
               OUT_DIR='build', GOTOOLCHAIN='local', GOENV='off', GOWORK='off', GOFLAGS='',
               GOPROXY='off', GONOPROXY='none', GOVCS='*:off', CGO_ENABLED='0',
               BASH_ENV='', ENV='', TMP=str(temp), TEMP=str(temp))
    return env


def notices(sdk, lock, stage, revision):
    # This deliberately inventories all available packages, including unused ones.
    packages, licenses = [], {}
    for folder in sorted((sdk / 'packages').iterdir()):
        manifest = (folder / 'zan.pkg').read_text(encoding='utf-8')
        fields = dict(re.findall(r'^(name|version|license)\s*=\s*"([^"]+)"', manifest, re.M))
        if fields.get('name') != folder.name or not fields.get('version') or not fields.get('license'):
            raise ValueError('invalid Zan package metadata')
        text = (folder / 'LICENSE').read_bytes()
        if not text.strip():
            raise ValueError('empty package license')
        fields['licenseSHA256'] = sha256(text).hexdigest()
        licenses.setdefault(text, []).append(folder.name)
        packages.append(fields)
    if not packages:
        raise ValueError('missing Zan packages')
    notice = b'Zan SDK\n' + (sdk / 'LICENSE').read_bytes()
    for text, names in licenses.items():
        notice += b'\n\n' + ', '.join(names).encode() + b'\n\n' + text
    (stage / 'THIRD-PARTY-NOTICES.txt').write_bytes(notice)
    (stage / 'DEPENDENCIES.json').write_bytes(encoded(dict(
        revision=revision, sdk=lock, availablePackages=packages, noticesSHA256=sha256(notice).hexdigest())))


def run(out, sdk, target):
    out.mkdir(parents=True, exist_ok=False)
    report = dict(target=target, result='failed', step='snapshot')
    try:
        revision = subprocess.check_output(['git', 'rev-parse', '--verify', 'HEAD'],
                                           cwd=ROOT, encoding='ascii').strip()
        report['revision'] = revision
        with TemporaryDirectory(dir=out) as work:
            temp = Path(work)
            source, stage = temp / 'src', temp / 'stage'
            lock = snapshot(source, revision)
            report.update(step='verify-sdk', sdkSHA256=sha256(encoded(lock)).hexdigest())
            verify(sdk, lock)
            env = environment(sdk, temp)
            version = subprocess.check_output([env['ZANC'], '--version'], cwd=source, env=env, encoding='utf8')
            if version.split()[:2] != ['zanc2', lock['version']]:
                raise ValueError('unexpected Zan compiler version')
            bash = Path(shutil.which('git.exe')).parents[1] / 'bin/bash.exe'
            stage.mkdir()
            report['step'] = 'notices'
            notices(sdk, lock, stage, revision)
            steps = [] if target == 'apple' else ['test-accounts', 'test', 'desktop']
            if target != 'windows':
                steps.extend(APPLE)
            for step in steps:
                report['step'] = step
                subprocess.run([bash, 'build.sh', step], cwd=source, env=env, check=True)
            if 'ios' in steps:
                report['step'] = 'check-apple'
                subprocess.run([sys.executable, '-I', 'tests/apple.py', 'build'], cwd=source, env=env, check=True)
            report['step'] = 'verify-output'
            for step, name in OUTPUTS.items():
                if step not in steps:
                    continue
                path = source / 'build' / name
                if step == 'desktop':
                    data = path.read_bytes()
                    if not data.startswith(b'MZ') or any(asset not in data for asset in (
                            b'desk-window.html', b'desk-version.txt', b'client-defaults.json',
                            b'assistance.svg', b'desk-logo.png')):
                        raise ValueError('incomplete Windows client')
                path.rename(stage / name)
            report['step'] = 'recheck-sdk'
            verify(sdk, lock)
            checks = ''.join(f'{sha256(path.read_bytes()).hexdigest()}  {path.name}\n'
                             for path in sorted(stage.iterdir()))
            (stage / 'SHA256SUMS').write_bytes(checks.encode())
            stage.rename(out / 'artifacts')
            report.update(step='complete', result='passed')
    except Exception as error:
        report['error'] = type(error).__name__
        if isinstance(error, subprocess.CalledProcessError):
            report['exitCode'] = error.returncode
        raise
    finally:
        (out / 'status.json').write_bytes(encoded(report))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', choices=['windows', 'apple', 'all'], default='all')
    parser.add_argument('--sdk', type=Path, default=os.environ.get('ZANDESK_SDK', ROOT / 'build/zan-0.2.22/sdk'))
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    run(args.out.resolve(), args.sdk.resolve(), args.target)
    print('Verified', args.out / 'artifacts')
