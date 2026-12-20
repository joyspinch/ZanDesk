"""Build the client matrix from a Git snapshot and a verified Zan SDK on Windows."""
import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import android_client
import client_inventory
import client_payload
import lld_trace
import loader_sources
import tab_modules
from go_toolchain import select_go
from zan_sdk import ROOT, LOCK, encoded, files, is_notice, verify


APPLE = ('macos-arm64', 'macos-x64', 'ios')
ANDROID = ('android', 'android-x64')
TARGETS = {'windows': ('test-accounts', 'test', 'desktop'), 'apple': APPLE,
           'linux': ('linux-objects',), 'android': ANDROID}
TEST_PHASES = {
    'test-accounts': ('build-server', 'go-tests', 'build-devices', 'devices'),
    'test': ('build-server', 'go-tests', 'build-input', 'input', 'build-tabs', 'build-link',
             'build-session', 'build-frames', 'frames', 'sessions', 'relay', 'startup'),
}
OUTPUTS = {'desktop': 'ZanDesk.exe', 'ios': 'ZanDesk.ipa',
           'linux-objects': 'ZanDesk', 'android': 'ZanDesk.apk', 'android-x64': 'ZanDesk-x64.apk',
           **{target: f'ZanDesk-{target}.zip' for target in APPLE[:2]}}


def snapshot(dest, revision):
    data = subprocess.check_output(['git', '-c', 'core.autocrlf=false', 'archive', '--format=zip',
                                    revision, '--', 'client', 'helper', 'accounts', 'icons', 'config',
                                    'tests', 'tools', 'build.sh', 'VERSION', 'zan.proj', LOCK.name,
                                    'platforms.lock.json', '.go-version'], cwd=ROOT)
    with ZipFile(BytesIO(data)) as archive:
        archive.extractall(dest)
    return json.loads((dest / LOCK.name).read_bytes())


def environment(sdk, temp):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('ZAN_', 'LLVM_', 'LLD_'))
           and k.upper() not in ('ZANDESK_DEPS_FILE', 'ZANDESK_VERBOSE', 'LIB', 'LINK', '_LINK_')}
    env.pop('ZANDESK_CHECK_RESOURCES', None)
    env.update(ZANC=(sdk / 'build/zanc2.exe').as_posix(), PYTHON=Path(sys.executable).as_posix(),
               ZAN_RUNTIME_SRC=str(sdk / 'src/runtime'), ZAN_ACCEL_SRC=str(sdk / 'src/accel'),
               ZAN_STDLIB_DIR=str(sdk / 'stdlib'), ZAN_TOOLCHAIN_DIR=str(sdk / 'toolchain'),
               ZAN_LLVM_LIB=str(sdk / 'build/LLVM-C.dll'), ZAN_RUNTIME_CACHE_DIR=str(temp / 'rt'),
               OUT_DIR='build', GOTOOLCHAIN='local', GOENV='off', GOWORK='off', GOFLAGS='',
               GOPROXY='off', GONOPROXY='none', GOVCS='*:off', CGO_ENABLED='0',
               BASH_ENV='', ENV='', TMP=str(temp), TEMP=str(temp))
    return env


def windows_client(data):
    """Drop only LLD's wall clock from a fresh, unsigned x64 client."""
    if len(data) < 64 or not data.startswith(b'MZ'):
        raise ValueError('expected DOS header')
    pe, = struct.unpack_from('<I', data, 60)
    opt = pe + 24
    table = opt + 240
    if pe < 64 or table > len(data) or data[pe:pe+6] != b'PE\0\0\x64\x86':
        raise ValueError('expected amd64 PE header')
    sections, = struct.unpack_from('<H', data, pe + 6)
    size, flags, magic = struct.unpack_from('<HHH', data, pe + 20)
    headers, checksum = struct.unpack_from('<II', data, opt + 60)
    directories, = struct.unpack_from('<I', data, opt + 108)
    if (size != 240 or magic != 0x20b or flags & 0x2002 != 2 or directories != 16
            or not 1 <= sections <= 96 or not table + 40 * sections <= headers <= len(data)):
        raise ValueError('unexpected PE32+ executable layout')
    if checksum or any(data[opt+144:opt+152]):
        raise ValueError('expected unsigned client without PE checksum or certificate')
    end = headers
    for index in range(sections):
        length, offset = struct.unpack_from('<II', data, table + 40 * index + 16)
        if length:
            if offset < end or offset + length > len(data):
                raise ValueError('invalid PE section bounds')
            end = offset + length
    if end != len(data) or end == headers:
        raise ValueError('unexpected PE payload size')
    return data[:pe+8] + bytes(4) + data[pe+12:]


def compiler_warnings(log):
    """Keep only Zan diagnostic codes and counts, never local paths or log contents."""
    codes = re.findall(rb'\bwarning:\s*\[([A-Z][0-9]{4})\]', log.read_bytes())
    return dict(Counter(code.decode('ascii') for code in codes))


def failed_test_phase(step, log):
    """Only report a known prefix of the Windows run, never copy arbitrary log values."""
    expected = TEST_PHASES.get(step, ())
    markers = [line.split(b'=', 1)[1] for line in log.read_bytes().splitlines()
               if line.startswith(b'ZANDESK_TEST_PHASE=')]
    if markers and markers == [phase.encode() for phase in expected[:len(markers)]]:
        return expected[len(markers) - 1]
    return 'unknown'


def check_windows_warnings(step, counts):
    if step in TARGETS['windows']:
        regressions = {'K0004', 'S0203', 'W2216'}.intersection(counts)
        if regressions:
            raise ValueError(f'{step} compiler warnings: ' + ', '.join(sorted(regressions)))


def windows_resources(exe, temp, env):
    # Only run a freshly compiled, verified local build. Offline packaging never executes inputs.
    with TemporaryDirectory(dir=temp) as folder:
        private = dict(env, ZANDESK_CHECK_RESOURCES='1', LOCALAPPDATA=folder, APPDATA=folder,
                       USERPROFILE=folder, HOME=folder, TMP=folder, TEMP=folder)
        return subprocess.run([exe], cwd=folder, env=private, stdout=subprocess.PIPE, check=True,
                              timeout=15, creationflags=subprocess.CREATE_NO_WINDOW).stdout


def notices(sdk, lock, stage, revision, *, reader=None, outputs=None):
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
    sdk_license = (sdk / 'LICENSE').read_bytes()
    if not sdk_license.strip():
        raise ValueError('empty SDK license')
    notice = b'Zan SDK\n' + sdk_license
    for text, names in licenses.items():
        notice += b'\n\n' + ', '.join(names).encode() + b'\n\n' + text
    extra = []
    for path in files(sdk):
        if not is_notice(path) or path == sdk / 'LICENSE':
            continue
        if path.name == 'LICENSE' and path.parent.parent == sdk / 'packages':
            continue
        relative = path.relative_to(sdk).as_posix()
        text = path.read_bytes()
        if not text.strip():
            raise ValueError('empty SDK notice')
        extra.append(dict(path=relative, sha256=sha256(text).hexdigest()))
        notice += b'\n\n' + relative.encode() + b'\n\n' + text
    metadata = dict(revision=revision, sdk=lock, availablePackages=packages, additionalNotices=extra,
                    noticesSHA256=sha256(notice).hexdigest(), reader=reader, buildOutputs=outputs)
    (stage / 'THIRD-PARTY-NOTICES.txt').write_bytes(notice)
    (stage / 'DEPENDENCIES.json').write_bytes(encoded(metadata))
    return metadata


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
            steps = TARGETS[target] if target != 'all' else sum(TARGETS.values(), ())
            if 'desktop' in steps:
                report['step'] = 'go-toolchain'
                report['go'] = select_go(source, env)
            platforms = json.loads((source / 'platforms.lock.json').read_bytes())
            inventory = platforms['clientInventory']
            report['step'] = 'verify-native-tools'
            report['nativeTools'] = client_inventory.native_tools(sdk, lock, inventory['nativeTools'])
            report['step'] = 'verify-payload-inputs'
            policy = inventory['payload']
            if not policy.get('packedResources'):
                raise ValueError('missing packed resource policy')
            if policy['appleBuild']['lld'] != report['nativeTools']['ld.lld.exe']:
                raise ValueError('Apple linker version differs from SDK')
            if set(policy['archiveFilesSHA256']) != {'zip', 'ipa', 'apk'}:
                raise ValueError('missing archive file policy')
            client_payload.check_tools(policy, 'ios' in steps or 'android' in steps)
            if client_payload.gui_sources(sdk) != policy['guiSources']:
                raise ValueError('Zan.Gui embedded resources changed')
            resources = {key: (source / key).read_bytes() for key in client_payload.SOURCE_FILES}
            client_payload.check_embed_arguments(resources['build.sh'])
            report['step'] = 'verify-reader'
            reader = client_inventory.reader(inventory['reader'])
            report['reader'] = inventory['reader']
            outputs = {}
            mobile_env = env.copy()
            if 'android' in steps:
                report['step'] = 'android-toolchain'
                repo = Path(os.getenv('ZANDESK_ZAN_REPO', ROOT.parent / 'zan-lang'))
                android_client.prepare(temp, mobile_env, platforms['android'], lock['sourceRevision'], repo)

                def android_inputs():
                    project = {key: (source / key).read_bytes() for key in android_client.PROJECT}
                    return android_client.input_record(platforms['android'], lock['sourceRevision'], project)

                report['androidInputs'] = android_inputs()
            for step in steps:
                report['step'] = step
                step_env = (mobile_env if step in ANDROID else env).copy()
                if step in OUTPUTS:
                    step_env['ZANDESK_DEPS_FILE'] = f'build/{step}.deps'
                    step_env['ZANDESK_VERBOSE'] = '1'
                    if step != 'linux-objects':
                        capture = temp / step / 'link.tar'
                        capture.parent.mkdir()
                        step_env['LLD_REPRODUCE'] = capture.as_posix()
                log = temp / (step + '.log')
                try:
                    with log.open('w', encoding='utf-8') as output:
                        subprocess.run([bash, 'build.sh', step], cwd=source, env=step_env,
                                       stdout=output, stderr=subprocess.STDOUT, check=True)
                except subprocess.CalledProcessError:
                    if step in TEST_PHASES:
                        report['failedTestPhase'] = failed_test_phase(step, log)
                    raise
                finally:
                    if log.is_file():
                        report.setdefault('zanWarnings', {})[step] = compiler_warnings(log)
                check_windows_warnings(step, report['zanWarnings'][step])
                if step == 'test':
                    report['windowsOffscreenTabs'] = json.loads((source / 'build/test/tab-modules.json').read_bytes())
                if step in OUTPUTS:
                    report['step'] = 'compiler-inputs-' + step
                    manifest = source / step_env['ZANDESK_DEPS_FILE']
                    paths = {}
                    inputs = client_inventory.compiler_inputs(manifest, source, sdk, paths=paths)
                    if step == 'desktop':
                        report['windowsRuntimeSources'] = tab_modules.verify_runtime_sources(
                            sdk, manifest, inventory, report['windowsOffscreenTabs'])
                    report['step'] = 'loader-sources-' + step
                    report.setdefault('loaderSources', {})[OUTPUTS[step]] = loader_sources.review(
                        paths, policy['libraryLiterals'][OUTPUTS[step]],
                        report['windowsRuntimeSources'] if step == 'desktop' else None,
                        target=step, android_lookup=policy['androidSelfLookup'] if step in ANDROID else None)
                    outputs[OUTPUTS[step]] = dict(compilerInputs=inputs)
                    if step != 'linux-objects':
                        report['step'] = 'link-evidence-' + step
                        name = OUTPUTS[step]
                        evidence = client_inventory.link_evidence(log, source, sdk)
                        system = client_inventory.BINARIES[name][0]
                        expected = inventory['linkEvidence'][system]
                        report['step'] = 'replay-' + step
                        binary = client_inventory.native(name, (source / 'build' / name).read_bytes())
                        evidence['trace'] = lld_trace.evidence(
                            capture, sdk, system, expected['lldReplay'][name], evidence, binary,
                            windows_client if system == 'windows' else bytes)
                        client_inventory.validate_links(name, evidence, expected)
                        outputs[name]['linkEvidence'] = evidence
            build = source / 'build'
            if 'linux-objects' in steps:
                report['step'] = 'link-linux'
                subprocess.run(['wsl.exe', '-d', 'Ubuntu', '--exec', '/usr/bin/python3', '-I',
                                'tools/linux_client.py', 'link'], cwd=source, check=True, timeout=300)
                shutil.copyfile(build / 'rtlinux/zan-runtime.sha256', stage / 'zan-runtime.sha256')
                report['step'] = 'link-evidence-linux'
                outputs['ZanDesk']['linkEvidence'] = client_inventory.linux_evidence(build, sdk)
            if 'android' in steps:
                report['step'] = 'check-android'
                android_client.check_apks(build, mobile_env, platforms['android'],
                                          (source / 'VERSION').read_text().strip())
                android_client.recheck_toolchain(temp / 'toolchain', platforms['android']['toolchainSHA256'])
                if android_inputs() != report['androidInputs']:
                    raise ValueError('Android project files changed during build')
            if 'android' in steps or 'linux-objects' in steps:
                (stage / 'platforms.lock.json').write_bytes(encoded(
                    {k: v for k, v in platforms.items() if target in (k, 'all') or k == 'clientInventory'}))
            if 'ios' in steps:
                report['step'] = 'check-apple'
                subprocess.run([sys.executable, '-I', 'tests/apple.py', 'build'], cwd=source, env=env, check=True)
            for step, name in OUTPUTS.items():
                if step not in steps:
                    continue
                report['step'] = 'verify-output-' + step
                path = build / name
                if step in ('desktop', 'linux-objects'):
                    data = path.read_bytes()
                    magic = b'MZ' if step == 'desktop' else b'\x7fELF\x02\x01'
                    if not data.startswith(magic) or any(asset not in data for asset in (
                            b'desk-window.html', b'desk-version.txt', b'client-defaults.json',
                            b'assistance.svg', b'desk-logo.png')):
                        raise ValueError('incomplete desktop client')
                if step == 'desktop':
                    (stage / name).write_bytes(windows_client(data))
                else:
                    path.rename(stage / name)
                report['step'] = 'inspect-' + step
                data = (stage / name).read_bytes()
                outputs[name]['native'] = client_inventory.inspect(reader, name, data, inventory)
                if step in ANDROID:
                    report['step'] = 'android-self-lookup-' + step
                    outputs[name]['androidSelfLookup'] = android_client.inspect_lookup(
                        reader, client_inventory.native(name, data), outputs[name]['native']['format'],
                        policy['androidSelfLookup'])
                report['step'] = 'payload-' + step
                startup = json.loads((build / 'linux-startup.json').read_bytes()) if name == 'ZanDesk' else None
                outputs[name]['payload'] = client_payload.evidence(
                    name, client_inventory.native(name, data), data, resources, policy, startup,
                    member=outputs[name]['native']['member'])
                if name in policy['runtimeResourceChecks']:
                    report['step'] = 'runtime-resources-' + step
                    output = (windows_resources(stage / name, temp, env) if step == 'desktop'
                              else (build / 'linux-resources.txt').read_bytes())
                    outputs[name]['runtimeResourceSHA256'] = client_payload.verify_runtime_resources(
                        output, outputs[name]['payload']['embedded'], policy['publishedCssSHA256'])
            report['step'] = 'notices'
            metadata = notices(sdk, lock, stage, revision, reader=inventory['reader'], outputs=outputs)
            client_inventory.validate(metadata, {name: (stage / name).read_bytes() for name in outputs},
                                      inventory, resources)
            report['inventorySHA256'] = sha256((stage / 'DEPENDENCIES.json').read_bytes()).hexdigest()
            report['step'] = 'recheck-sdk'
            if client_inventory.reader(inventory['reader']) != reader:
                raise ValueError('llvm-readobj changed during build')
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
    parser.add_argument('--target', choices=[*TARGETS, 'all'], default='all')
    parser.add_argument('--sdk', type=Path, default=os.environ.get('ZANDESK_SDK', ROOT / 'build/zan-0.2.22/sdk'))
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    run(args.out.resolve(), args.sdk.resolve(), args.target)
    print('Verified', args.out / 'artifacts')
