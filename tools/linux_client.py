"""Link the pinned Linux objects on Ubuntu and smoke-test on a private Xvfb display."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


OBJECTS = ('zanc2_zanrt_core.o', 'zanrt_mem.o', 'zanrt_file.o', 'zanrt_decimal.o',
           'zanrt_io_mt.o', 'zanrt_sync.o', 'zan_inflate.o', 'libzancrash.a',
           'libzantimer.a', 'libzancrypto.a')
LIBRARIES = ('-lpthread', '-lm', '-ldl')
TOOL_ENV = dict(PATH='/usr/bin:/bin', LANG='C.UTF-8')
PROGRAMS = ('g++-13', 'ld', 'strip', 'readelf', 'python3', 'dpkg-query',
            'xvfb-run', 'Xvfb', 'xauth', 'xwininfo', 'sh')
GCC_HELPERS = ('collect2', 'lto-wrapper', 'liblto_plugin.so')
VERSION_FLAGS = {'g++-13': '-dumpfullversion', 'ld': '--version', 'strip': '--version',
                 'readelf': '--version', 'python3': '--version', 'dpkg-query': '--version',
                 'xauth': '-V', 'xwininfo': '-version'}


def query_tool(*args):
    return subprocess.check_output(args, env=TOOL_ENV, encoding='utf-8', timeout=15).splitlines()


def toolchain():
    versions = query_tool('/usr/bin/dpkg-query', '-W', '-f=${Package}=${Version}\n', 'g++-13', 'binutils',
                          'libc6-dev', 'libstdc++-13-dev', 'libgcc-13-dev')
    return dict(line.split('=', 1) for line in versions)


def tool_file(path, expected, root=Path('/usr')):
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError('unexpected Ubuntu tool path: ' + path.name)
    record = dict(file=resolved.relative_to(root).as_posix(), sha256=sha256(resolved.read_bytes()).hexdigest())
    if record != expected:
        raise ValueError('Ubuntu tool path or checksum changed: ' + path.name)
    return record


def tool_packages(paths):
    owners = {}
    for line in query_tool('/usr/bin/dpkg-query', '-S', *sorted(paths)):
        package, _, path = line.partition(': ')
        if path not in paths or path in owners or not re.fullmatch(r'[a-z0-9][a-z0-9+.-]*', package):
            raise ValueError('unexpected Ubuntu tool ownership')
        owners[path] = package
    if set(owners) != set(paths):
        raise ValueError('missing Ubuntu tool ownership')
    versions = {}
    for line in query_tool('/usr/bin/dpkg-query', '-W', '-f=${Package}=${db:Status-Status}=${Version}\n',
                           *sorted(set(owners.values()))):
        package, state, version = line.split('=')
        if state != 'installed' or not version or package in versions:
            raise ValueError('invalid Ubuntu tool package status')
        versions[package] = version
    if set(versions) != set(owners.values()):
        raise ValueError('missing Ubuntu tool package version')
    return {name: owners[path] for path, name in paths.items()}, versions


def verify_tools(expected):
    """Verify program bytes before version probes and check the driver's own helper selection."""
    files = expected['files']
    if set(files) != set(PROGRAMS + GCC_HELPERS):
        raise ValueError('incomplete Ubuntu tool lock')
    actual = {}
    for name in PROGRAMS:
        path = Path('/bin/sh') if name == 'sh' else Path('/usr/bin') / name
        actual[name] = tool_file(path, files[name])
    if Path(sys.executable).resolve(strict=True) != Path('/usr') / actual['python3']['file']:
        raise ValueError('unexpected Ubuntu Python interpreter')
    for name in (*GCC_HELPERS, 'ld'):
        flag = '-print-file-name=' if name.endswith('.so') else '-print-prog-name='
        selection, = query_tool('/usr/bin/g++-13', flag + name)
        if name == 'ld' and selection == 'ld':
            selection = '/usr/bin/ld'
        if not Path(selection).is_absolute():
            raise ValueError('unexpected GCC helper selection: ' + name)
        actual[name] = tool_file(Path(selection), files[name])
    paths = {'/usr/' + item['file']: name for name, item in actual.items()}
    if len(paths) != len(actual):
        raise ValueError('duplicate Ubuntu tool file')
    owners, packages = tool_packages(paths)
    versions = {name: query_tool('/usr/bin/' + name, flag)[0] for name, flag in VERSION_FLAGS.items()}
    versions['target'], = query_tool('/usr/bin/g++-13', '-dumpmachine')
    result = dict(files=actual, owners=owners, packages=packages, versions=versions)
    if result != expected:
        raise ValueError('Ubuntu tool version or ownership drift')
    return result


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


def link_trace(text, system_root=Path('/usr/lib')):
    """Parse GNU ld's double --trace output, including extracted archive members."""
    local = {'gui.o', *OBJECTS}
    seen, system, extracted = {}, {}, {}
    for line in text.splitlines():
        match = re.fullmatch(r'\(([^()]+\.a)\)([\w+-][\w.+-]*)', line)
        if match:
            archive, member = match.groups()
            if archive not in seen:
                raise ValueError('unreported archive in Linux link trace')
            extracted[seen[archive]].append(member)
            continue
        if line in seen:  # ld may search system archives more than once.
            continue
        if line in local:
            key = ('source/' if line == 'gui.o' else 'runtime/') + line
        else:
            path = Path(line)
            if not path.is_absolute():
                raise ValueError('unexpected Linux link input')
            path = path.resolve(strict=True)
            if not path.is_relative_to(system_root) or not path.is_file():
                raise ValueError('Linux link input outside system libraries')
            key = 'system/' + path.relative_to(system_root).as_posix()
            system[key] = sha256(path.read_bytes()).hexdigest()
        seen[line] = key
        if line.endswith('.a'):
            extracted.setdefault(key, [])
    if not local.issubset(seen) or not system:
        raise ValueError('incomplete Linux link trace')
    return dict(systemFiles=system, extractedMembers=extracted)


def mapped_libraries(lines, program, root=Path('/usr/lib')):
    """Consider only file-backed executable mappings of the test child."""
    libraries = {}
    found = False
    for line in lines:
        fields = line.split(None, 5)
        if len(fields) < 5:
            raise ValueError('invalid Linux mapping')
        if 'x' not in fields[1] or fields[4] == '0':
            continue
        if len(fields) != 6 or not Path(fields[5]).is_absolute():
            raise ValueError('missing mapped file')
        path = Path(fields[5]).resolve(strict=True)
        meta = path.stat()
        device = tuple(int(x, 16) for x in fields[3].split(':'))
        if (not path.is_file() or int(fields[4]) != meta.st_ino
                or device != (os.major(meta.st_dev), os.minor(meta.st_dev))):
            raise ValueError('mapped file changed')
        if path == program:
            found = True
            continue
        if not path.is_relative_to(root) or not re.fullmatch(r'[\w.+-]+\.so(?:\.\d+)*', path.name):
            raise ValueError('unexpected executable mapping')
        libraries[path] = sha256(path.read_bytes()).hexdigest()
    if not found or not libraries:
        raise ValueError('incomplete startup mappings')
    return libraries


def package_records(libraries):
    """Bind observed system files to Ubuntu package versions and notice files."""
    def query(*args):
        return subprocess.check_output(['dpkg-query', *args], encoding='ascii', timeout=15).splitlines()

    records = {}
    for line in query('-S', *sorted(libraries)):
        package, _, filename = line.partition(': ')
        path = Path(filename)
        if path not in libraries or not re.fullmatch(r'[a-z0-9][a-z0-9+.-]*:amd64', package):
            raise ValueError('ambiguous system library ownership')
        key = 'system/' + path.relative_to('/usr/lib').as_posix()
        if key in records:
            raise ValueError('duplicate system library ownership')
        records[key] = dict(package=package, sha256=libraries[path])
    packages = {item['package'] for item in records.values()}
    versions = dict(line.split('=', 1) for line in query(
        '-W', '-f=${Package}:${Architecture}=${Version}\n', *sorted(packages)))
    if len(records) != len(libraries) or set(versions) != packages:
        raise ValueError('incomplete system package records')
    notices = {}
    root = Path('/usr/share/doc')
    for package, version in versions.items():
        notice = (root / package.split(':')[0] / 'copyright').resolve(strict=True)
        if not notice.is_relative_to(root) or not notice.is_file() or not notice.stat().st_size:
            raise ValueError('missing system package notice')
        notices[package] = dict(version=version, copyright=notice.relative_to(root).as_posix(),
                                copyrightSHA256=sha256(notice.read_bytes()).hexdigest())
    return dict(libraries=records, packages=notices)


def review_libraries(inventory, root=Path('/usr/lib')):
    """Reconcile the pinned link and Xvfb inventories with local Ubuntu packages."""
    trace = inventory['linkEvidence']['linux']['trace']
    linked = trace['systemFiles']
    startup = inventory['payload']['linuxXvfbStartup']
    loaded = startup['libraries']
    if not linked or not loaded:
        raise ValueError('missing Linux evidence')
    files = {}
    for key in sorted(set(linked) | set(loaded)):
        if not re.fullmatch(r'system/(?:[\w+-][\w.+-]*/)*[\w+-][\w.+-]*', key):
            raise ValueError('invalid Linux evidence path')
        path = root / key.removeprefix('system/')
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError('unexpected system library path')
        actual = sha256(path.read_bytes()).hexdigest()
        if ((key in linked and linked[key] != actual) or
                (key in loaded and loaded[key]['sha256'] != actual)):
            raise ValueError('system library changed: ' + key)
        files[path] = actual
    report = package_records(files)
    if (any(report['libraries'].get(k) != v for k, v in loaded.items())
            or any(report['packages'].get(k) != v for k, v in startup['packages'].items())):
        raise ValueError('startup package or notice changed')
    for key, record in report['libraries'].items():
        record.update(linked=key in linked, observedAtStartup=key in loaded)
        if key.endswith('.a'):
            record['extractedMembers'] = trace['extractedMembers'][key]
    return report


def collect_notices(report, docs=Path('/usr/share/doc'), common=Path('/usr/share/common-licenses')):
    texts, references = {}, set()
    for record in report['packages'].values():
        path = (docs / record['copyright']).resolve(strict=True)
        if not path.is_relative_to(docs):
            raise ValueError('unexpected notice path')
        text = path.read_bytes()
        if not text or sha256(text).hexdigest() != record['copyrightSHA256']:
            raise ValueError('Ubuntu notice changed during review')
        texts[record['copyrightSHA256']] = text
        references.update(re.findall(r'/usr/share/common-licenses/([A-Za-z0-9][A-Za-z0-9.-]*[A-Za-z0-9])',
                                     text.decode('utf-8', errors='replace')))
    report['commonLicenses'] = {}
    for name in sorted(references):
        path = (common / name).resolve(strict=True)
        if not path.is_relative_to(common) or not path.is_file() or not path.stat().st_size:
            raise ValueError('unexpected common license path')
        data = path.read_bytes()
        checksum = sha256(data).hexdigest()
        report['commonLicenses'][name] = checksum
        texts[checksum] = data
    return texts


def review_notices(out):
    """Write a local review packet. Never include it in client distributions."""
    lock = Path('platforms.lock.json').read_bytes()
    report = review_libraries(json.loads(lock)['clientInventory'])
    report.update(platformsLockSHA256=sha256(lock).hexdigest(), licenseReview='pending')
    texts = collect_notices(report)
    out.mkdir()
    with TemporaryDirectory(dir=out) as work:
        stage = Path(work) / 'notices'
        stage.mkdir()
        for checksum, text in texts.items():
            (stage / (checksum + '.txt')).write_bytes(text)
        (stage / 'index.json').write_bytes((json.dumps(report, sort_keys=True, indent=2) + '\n').encode())
        stage.rename(out / 'notices')
    print('PASS Ubuntu notices for', len(report['libraries']), 'files and', len(report['packages']), 'packages')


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
                        maps = Path(f'/proc/{process.pid}/maps').read_text().splitlines()
                        libraries = mapped_libraries(maps, Path('ZanDesk').resolve(strict=True))
                        startup = package_records(libraries)
                        Path('startup.json').write_text(json.dumps(startup, sort_keys=True), encoding='utf-8')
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
    platforms = json.loads(Path('platforms.lock.json').read_bytes())
    policy = platforms['clientInventory']['linkEvidence']['linux']
    tools = verify_tools(policy['tools'])
    if toolchain() != platforms['linux']:
        raise ValueError('Ubuntu linker or development package drift')
    with TemporaryDirectory() as work:
        base = Path(work)
        runtime = build / 'rtlinux'
        for name in (*OBJECTS, 'zan-runtime.sha256'):
            shutil.copyfile(runtime / name, base / name)
        verify_runtime(base)
        shutil.copyfile(build / 'gui.o', base / 'gui.o')
        env = dict(TOOL_ENV, HOME=work, TMPDIR=work,
                   ZAN_GUI_BACKEND='cpu', XDG_CONFIG_HOME=work, XDG_DATA_HOME=work,
                   XDG_CACHE_HOME=work, XDG_RUNTIME_DIR=work)
        trace = subprocess.check_output(
            ['g++-13', '-no-pie', '-Wl,--gc-sections,--trace,--trace',
             '-Wl,--wrap=malloc,--wrap=free,--wrap=calloc,--wrap=realloc',
             'gui.o', *OBJECTS, *LIBRARIES, '-o', 'ZanDesk.symbols'],
            cwd=base, env=env, encoding='utf-8')
        actual = link_trace(trace)
        if actual != policy['trace']:
            raise ValueError('Linux system libraries or extracted archive members changed')
        subprocess.run(['strip', '-o', 'ZanDesk', 'ZanDesk.symbols'], cwd=base, env=env, check=True)
        dynamic = subprocess.check_output(['readelf', '-d', 'ZanDesk'], cwd=base, env=env)
        if b'[libc.so.6]' not in dynamic or b'RPATH' in dynamic or b'RUNPATH' in dynamic:
            raise ValueError('expected dynamically linked system libc')
        resources = subprocess.run(['./ZanDesk'], cwd=base, env=dict(env, ZANDESK_CHECK_RESOURCES='1'),
                                   check=True, timeout=15, stdout=subprocess.PIPE)
        (build / 'linux-resources.txt').write_bytes(resources.stdout)
        startup = isolated_startup(base, env)
        if startup != platforms['clientInventory']['payload']['linuxXvfbStartup']:
            raise ValueError('Linux startup libraries or notices changed')
        verify_tools(tools)
        if toolchain() != platforms['linux']:
            raise ValueError('Ubuntu development packages changed during link')
        (build / 'linux-tools.json').write_text(json.dumps(tools, sort_keys=True), encoding='utf-8')
        shutil.copyfile(base / 'startup.json', build / 'linux-startup.json')
        (build / 'linux-link.json').write_text(json.dumps(actual, sort_keys=True), encoding='utf-8')
        shutil.copyfile(base / 'ZanDesk', build / 'ZanDesk')


def isolated_startup(base, env):
    (base / 'config').mkdir()
    (base / 'config/app.json').write_text('{"host":"127.0.0.1","port":8765}')
    subprocess.run(['xvfb-run', '-a', '-s', '-screen 0 1280x960x24 -nolisten tcp',
                    sys.executable, '-I', Path(__file__).resolve(), 'smoke'],
                   cwd=base, env=env, check=True, timeout=30)
    return json.loads((base / 'startup.json').read_bytes())


if __name__ == '__main__':
    if sys.argv[1:] == ['smoke']:
        smoke()
    elif sys.argv[1:] == ['link']:
        link(Path('build'))
    elif sys.argv[1:] == ['versions']:
        print(json.dumps(toolchain()))
    elif sys.argv[1:] == ['verify-tools']:
        lock = json.loads(Path('platforms.lock.json').read_bytes())
        print(json.dumps(verify_tools(lock['clientInventory']['linkEvidence']['linux']['tools']), sort_keys=True))
    elif len(sys.argv) == 3 and sys.argv[1] == 'review-notices':
        review_notices(Path(sys.argv[2]).absolute())
    else:
        raise SystemExit('expected link, versions, verify-tools or review-notices OUTPUT')
