"""Assemble a same-commit offline preview, or restore one by its trusted SHA-256."""
import argparse
from base64 import b64decode, b64encode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import android_client
import apple_client
import client_inventory
import client_payload
import lld_trace


ROOT = Path(__file__).resolve().parents[1]
FULL = 'ZanDesk-full.zip'
DEPS = 'DEPENDENCIES.json'
NOTICES = 'THIRD-PARTY-NOTICES.txt'
SIDE = {DEPS, NOTICES, 'platforms.lock.json', 'zan-runtime.sha256'}
ANDROID = {'ZanDesk.apk': ('arm64-v8a', 183), 'ZanDesk-x64.apk': ('x86_64', 62)}
APPLE = {'ZanDesk-macos-arm64.zip': 12, 'ZanDesk-macos-x64.zip': 7, 'ZanDesk.ipa': 12}
MOBILE_MAC = set(ANDROID) | set(APPLE)
DESKTOP = {'win-x64': 'ZanDesk.exe', 'linux-x64': 'ZanDesk'}
PACKAGES = {f'{app}-{target}.zip' for app in ('ZanDesk', 'ZanDeskServer') for target in DESKTOP}
PAYLOAD = PACKAGES | MOBILE_MAC | SIDE | {'README.md', 'VERSION', 'RELEASE.json'}
LAUNCHER = b'''#!/bin/sh
set -eu
cd "$(dirname "$0")"
export ZAN_GUI_BACKEND="${ZAN_GUI_BACKEND:-cpu}"
exec ./ZanDesk "$@"
'''


def require(condition, message):
    if not condition:
        raise ValueError(message)


def encode(value):
    return (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()


def digest(data):
    return sha256(data).hexdigest()


def sums(files):
    return ''.join(f'{digest(files[name])}  {name}\n' for name in sorted(files)).encode()


def checked_inputs(folder, expected):
    require({p.name for p in folder.iterdir()} == expected | {'SHA256SUMS'}, 'unexpected build files')
    files = {name: (folder / name).read_bytes() for name in expected}
    # Go sorts checksum lines by digest, the client sorts by filename.
    require(sorted((folder / 'SHA256SUMS').read_bytes().splitlines()) == sorted(sums(files).splitlines()),
            'build checksum mismatch')
    return files


def archive(files, executable=(), compression=ZIP_DEFLATED):
    stream = BytesIO()
    with ZipFile(stream, 'w') as z:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (0o100755 if name in executable else 0o100644) << 16
            z.writestr(entry, data, compress_type=compression)
    return stream.getvalue()


def checked_zip(data, names, *, executable=None):
    with ZipFile(BytesIO(data)) as z:
        require(sorted(z.namelist()) == sorted(names), 'unexpected or duplicate archive entries')
        require(sum(item.file_size for item in z.infolist()) <= 256 * 1024 * 1024, 'archive too large')
        if executable is not None:
            for item in z.infolist():
                mode = 0o100755 if item.filename in executable else 0o100644
                require(item.create_system == 3 and item.external_attr >> 16 == mode,
                        'unexpected file mode for ' + item.filename)
        return {name: z.read(name) for name in names}


def git_files(revision, names):
    require(re.fullmatch('[0-9a-f]{40}', revision), 'expected full Git revision')
    data = subprocess.check_output(['git', '-c', 'core.autocrlf=false', 'archive', '--format=zip',
                                    revision, '--', *sorted(names)], cwd=ROOT)
    with ZipFile(BytesIO(data)) as z:
        return {name: z.read(name) for name in names}


def source_files(revision):
    names = {'config/app.json', 'config/server.json', 'README.md', 'VERSION', '.go-version',
             'zan-sdk.lock.json', 'platforms.lock.json', 'accounts/go.sum', *client_payload.SOURCE_FILES}
    source = git_files(revision, names)
    platforms = json.loads(source['platforms.lock.json'])
    if 'toolchainSHA256' in platforms.get('android', {}):
        source.update(git_files(revision, set(android_client.PROJECT) - names))
    return source


def check_config(client, server):
    app, svc = json.loads(client), json.loads(server)
    require(set(app) in ({'host', 'port'}, {'host', 'port', 'accountServer', 'accountPin'}),
            'unexpected client configuration')
    require(isinstance(app['host'], str) and app['host'] and type(app['port']) is int
            and 0 < app['port'] <= 65535 and svc['host'] == '0.0.0.0'
            and (svc['tlsIP'], svc['port']) == (app['host'], app['port']), 'inconsistent endpoints')
    if 'accountPin' in app:
        pin = b64decode(app['accountPin'], validate=True)
        require(len(pin) == 32 and b64encode(pin).decode() == app['accountPin']
                and app['accountServer'] == f"{app['host']}:{app['port']}", 'invalid pinned endpoint')


def check_client(data):
    for asset in (b'client-defaults.json', b'desk-window.html', b'assistance.svg',
                  b'desk-logo.png', b'desk-version.txt'):
        require(asset in data, 'missing embedded client asset')


def check_amd64(data, windows):
    if windows:
        pe = int.from_bytes(data[60:64], 'little')
        require(data.startswith(b'MZ') and data[pe:pe+6] == b'PE\0\0\x64\x86'
                and data[pe+24:pe+26] == b'\x0b\x02', 'expected Windows amd64 executable')
    else:
        require(data.startswith(b'\x7fELF\x02\x01') and data[18:20] == b'\x3e\x00',
                'expected Linux amd64 executable')


def check_platform(name, data, version):
    if name in ANDROID:
        abi, machine = ANDROID[name]
        binary = f'lib/{abi}/libmain.so'
        icons = {f'res/mipmap-{dpi}-v4/ic_launcher.png' for dpi in
                 ('mdpi', 'hdpi', 'xhdpi', 'xxhdpi', 'xxxhdpi')}
        files = checked_zip(data, icons | {binary, 'classes.dex', 'AndroidManifest.xml', 'resources.arsc'})
        program = files[binary]
        require(program.startswith(b'\x7fELF\x02\x01') and int.from_bytes(program[18:20], 'little') == machine,
                'Android ABI mismatch')
    else:
        root = 'Payload/ZanDesk.app/' if name.endswith('.ipa') else 'ZanDesk.app/Contents/'
        if name.endswith('.ipa'):
            binary = root + 'ZanDesk'
            assets = {'PkgInfo', 'AppIcon.png', 'AppIcon83.5x83.5@2x~ipad.png'}
            for size in (20, 29, 40, 60, 76):
                if size != 76:
                    assets.update(f'AppIcon{size}x{size}@{scale}x.png' for scale in (2, 3))
                if size != 60:
                    assets.update(f'AppIcon{size}x{size}{s}~ipad.png' for s in ('', '@2x'))
        else:
            binary = root + 'MacOS/ZanDesk'
            assets = {'Resources/ZanDesk.icns'}
        files = checked_zip(data, {binary, root + 'Info.plist'} | {root + n for n in assets})
        info = plistlib.loads(files[root + 'Info.plist'])
        program = files[binary]
        require(info['CFBundleIdentifier'] == 'dev.zan.zandesk'
                and info['CFBundleShortVersionString'] == info['CFBundleVersion'] == version
                and program[:8] == b'\xcf\xfa\xed\xfe' + bytes([APPLE[name], 0, 0, 1]),
                'Apple platform or version mismatch')
    check_client(program)
    return files


def check_server(data, program, target, common, meta, source=None):
    files = checked_zip(data, {program, DEPS, NOTICES, 'config/app.json', *common}, executable={program})
    info = json.loads(files[DEPS])
    require(all(files[k] == v for k, v in common.items())
            and info['revision'] == meta['revision'] and info['version'] == meta['version']
            and info['target'] == target + '/amd64' and info['go'] == meta['go']
            and info['noticesSHA256'] == digest(files[NOTICES]) and info['modules'],
            'inconsistent server package')
    check_amd64(files[program], target == 'windows')
    if source is not None:
        require(files['config/app.json'] == source['config/server.json'], 'inconsistent server package')
        locked = set(source['accounts/go.sum'].decode().splitlines())
        require(all(f"{m['path']} {m['version']} {m['sum']}" in locked
                    for m in info['modules']), 'server dependency mismatch')
    return files['config/app.json']


def assemble(matrix):
    client = json.loads((matrix / 'client/status.json').read_bytes())
    server = json.loads((matrix / 'server/status.json').read_bytes())
    revision = client['revision']
    require(client['result'] == server['result'] == 'passed' and server['revision'] == revision
            and client['target'] == 'all' and sorted(server['targets']) == ['linux', 'windows'],
            'need successful full client and server builds from one commit')
    source = source_files(revision)
    check_config(source['config/app.json'], source['config/server.json'])
    common = {name: source[name] for name in ('README.md', 'VERSION')}
    version = common['VERSION'].decode().strip()
    require(re.fullmatch(r'\d+\.\d+\.\d+', version), 'invalid release version')
    sdk = json.loads(source['zan-sdk.lock.json'])
    meta = dict(schema=1, channel='preview', revision=revision, version=version,
                sdkSHA256=digest(encode(sdk)), go='go' + source['.go-version'].decode().strip())
    files = checked_inputs(matrix / 'client/artifacts', set(DESKTOP.values()) | MOBILE_MAC | SIDE)
    server_names = {os: f'ZanDeskServer-{version}-{revision[:12]}-{os}-amd64.zip'
                    for os in ('windows', 'linux')}
    servers = checked_inputs(matrix / 'server/packages', set(server_names.values()))
    deps = json.loads(files[DEPS])
    platforms = json.loads(source['platforms.lock.json'])
    require(deps['revision'] == revision and deps['sdk'] == sdk and deps['availablePackages']
            and client['sdkSHA256'] == meta['sdkSHA256'] and server['go'] == meta['go']
            and client.get('go', meta['go']) == meta['go']  # Older clients did not record test Go.
            and deps['noticesSHA256'] == digest(files[NOTICES])
            and json.loads(files['platforms.lock.json']) == platforms,
            'build metadata or toolchain mismatch')
    if 'toolchainSHA256' in platforms.get('android', {}):
        expected = android_client.input_record(platforms['android'], sdk['sourceRevision'], source)
        require(client.get('androidInputs') == expected, 'Android build inputs mismatch')
    # Preserve reassembly of older builds that predate the inventory lock.
    if 'clientInventory' in platforms:
        inventory = platforms['clientInventory']
        require(client.get('reader') == inventory['reader'], 'client reader mismatch')
        if 'nativeTools' in inventory:
            require(client.get('nativeTools') == inventory['nativeTools']
                    and inventory['nativeTools']['ld.lld.exe'] == inventory['payload']['appleBuild']['lld'],
                    'client native tool mismatch')
        if 'payload' in inventory:
            client_payload.check_tools(inventory['payload'], False)
        client_inventory.validate(deps, {name: files[name] for name in client_inventory.BINARIES}, inventory, source)
        if 'linkEvidence' in inventory:
            require(client.get('inventorySHA256') == digest(files[DEPS]), 'client inventory checksum mismatch')
    meta['inputSHA256'] = {k: digest(v) for k, v in {**files, **servers}.items()}
    result = {**common, 'RELEASE.json': encode(meta), **{k: files[k] for k in SIDE | MOBILE_MAC}}
    for name in MOBILE_MAC:
        check_platform(name, files[name], version)
    for target, binary in DESKTOP.items():
        windows = target == 'win-x64'
        system = 'windows' if windows else 'linux'
        check_client(files[binary])
        check_amd64(files[binary], windows)
        contents = {**common, DEPS: files[DEPS], NOTICES: files[NOTICES], binary: files[binary],
                    'config/app.json': source['config/app.json']}
        if not windows:
            contents['ZanDesk.sh'] = LAUNCHER
        result[f'ZanDesk-{target}.zip'] = archive(contents, {binary, 'ZanDesk.sh'})
        service = servers[server_names[system]]
        check_server(service, 'ZanDeskServer.exe' if windows else 'ZanDeskServer', system, common, meta, source)
        result[f'ZanDeskServer-{target}.zip'] = service
    result['SHA256SUMS'] = sums(result)
    return archive(result, compression=ZIP_STORED)


def verify_packed_resources(binary, payload, policy):
    if 'packedResources' in policy:
        actual = client_payload.check_packed_resources(binary, payload['embedded'], policy)
        require(actual == payload.get('packedResources'), 'restored packed resource inventory mismatch')


def verify_platform_files(name, data, version, policy, records):
    """Recompute the archive evidence without Git, platform SDKs or executing any payload."""
    entries = check_platform(name, data, version)
    member = client_inventory.BINARIES[name][2]
    checksum = digest(entries[member])
    if 'archiveFilesSHA256' not in policy:
        require('packedResources' not in policy, 'missing archive policy for packed resources')
        return checksum  # Older archives can still carry a native inventory.
    kind = name.rsplit('.', 1)[1]
    record = records[name]
    require(record['native']['member'] == member and record['native']['sha256'] == checksum,
            'restored native image mismatch for ' + name)
    if name in ANDROID and 'androidSelfLookup' in policy:
        require(record.get('androidSelfLookup') == android_client.lookup_record(
            entries[member], policy['androidSelfLookup']), 'restored Android self lookup mismatch for ' + name)
    payload = record['payload']
    verify_packed_resources(entries[member], payload, policy)
    images = {path: digest(blob) for path, blob in entries.items() if path.endswith(('.png', '.icns'))}
    require(images == payload['icons']['imagesSHA256']
            and lld_trace.digest(payload['icons']) == policy['iconSHA256'][kind],
            'restored icon mismatch for ' + name)
    actual = client_payload.archive_files(kind, data, member, images, policy['archiveFilesSHA256'][kind])
    require(actual == payload.get('archiveFilesSHA256'), 'restored archive inventory mismatch for ' + name)
    if name in APPLE and 'appleBuild' in policy:
        plist = next(path for path in actual if path.endswith('/Info.plist'))
        build = apple_client.evidence(name, entries[member], entries[plist], policy['appleBuild'])
        require(build == payload.get('appleBuild'), 'restored Apple build mismatch for ' + name)
    return checksum


def verify_desktop_resources(binary, client, policy, records):
    """Compare recorded runtime reads with the portable files, never run a restored app."""
    if 'runtimeResourceChecks' not in policy:
        require('packedResources' not in policy, 'missing desktop policy for packed resources')
        return
    require(sorted(policy['runtimeResourceChecks']) == sorted(DESKTOP.values()),
            'incomplete desktop runtime policy')
    record = records[binary]
    require(record['native']['sha256'] == digest(client[binary]), 'restored desktop image mismatch')
    verify_packed_resources(client[binary], record['payload'], policy)
    embedded = record['payload']['embedded']
    require(set(embedded) == set(client_payload.EMBEDS) | set(policy['guiSources']),
            'incomplete desktop resource inventory')
    require(all(embedded[alias]['sourceSHA256'] == checksum
                for alias, checksum in policy['guiSources'].items()), 'restored GUI source mismatch')
    expected = client_payload.resource_hashes(embedded, policy['publishedCssSHA256'])
    require(record.get('runtimeResourceSHA256') == expected, 'restored desktop resource mismatch')
    for alias in ('desk-version.txt', 'client-defaults.json'):
        path = client_payload.EMBEDS[alias]
        require(expected[alias] == digest(client[path]), 'restored desktop file mismatch for ' + path)


def verify(data, expected):
    require(digest(data) == expected, 'offline archive SHA-256 mismatch')
    files = checked_zip(data, PAYLOAD | {'SHA256SUMS'}, executable=set())
    require(files['SHA256SUMS'] == sums({k: files[k] for k in PAYLOAD}), 'offline content hash mismatch')
    meta = json.loads(files['RELEASE.json'])
    deps = json.loads(files[DEPS])
    require(meta['schema'] == 1 and meta['channel'] == 'preview'
            and meta['version'] == files['VERSION'].decode().strip()
            and meta['revision'] == deps['revision'] and meta['sdkSHA256'] == digest(encode(deps['sdk']))
            and deps['noticesSHA256'] == digest(files[NOTICES]), 'inconsistent offline metadata')
    inputs = {name: digest(files[name]) for name in SIDE | MOBILE_MAC}
    platforms = json.loads(files['platforms.lock.json'])
    inventory = platforms.get('clientInventory', {})
    policy = inventory.get('payload', {})
    records = deps.get('buildOutputs', {})
    linux = inventory.get('linkEvidence', {}).get('linux', {})
    if 'tools' in linux:
        require(records.get('ZanDesk', {}).get('linkEvidence', {}).get('tools') == linux['tools'],
                'restored Linux tool inventory mismatch')
    known = None
    if 'clientInventory' in platforms or 'buildOutputs' in deps:
        known = client_inventory.inventory_packages(deps, client_inventory.BINARIES, inventory)
    common = {key: files[key] for key in ('VERSION', 'README.md')}
    configs = set()
    for target, binary in DESKTOP.items():
        windows = target == 'win-x64'
        system = 'windows' if windows else 'linux'
        names = {binary, DEPS, NOTICES, 'VERSION', 'README.md', 'config/app.json'}
        if not windows:
            names.add('ZanDesk.sh')
        client = checked_zip(files[f'ZanDesk-{target}.zip'], names,
                             executable={binary} if windows else {binary, 'ZanDesk.sh'})
        require(all(client[k] == files[k] for k in (DEPS, NOTICES, 'VERSION', 'README.md')),
                'inconsistent desktop metadata')
        require(windows or client['ZanDesk.sh'] == LAUNCHER, 'inconsistent Linux launcher')
        check_amd64(client[binary], windows)
        check_client(client[binary])
        verify_desktop_resources(binary, client, policy, records)
        inputs[binary] = digest(client[binary])
        name = f"ZanDeskServer-{meta['version']}-{meta['revision'][:12]}-{system}-amd64.zip"
        service = files[f'ZanDeskServer-{target}.zip']
        inputs[name] = digest(service)
        server_config = check_server(service, 'ZanDeskServer.exe' if windows else 'ZanDeskServer',
                                     system, common, meta)
        check_config(client['config/app.json'], server_config)
        configs.add((client['config/app.json'], server_config))
    require(len(configs) == 1, 'inconsistent cross-platform configurations')
    require(inputs == meta['inputSHA256'], 'release inputs do not match the bundled files')
    native_hashes = {name: inputs[name] for name in DESKTOP.values()}
    for name in MOBILE_MAC:
        native_hashes[name] = verify_platform_files(name, files[name], meta['version'], policy, records)
    if known is not None:
        for name, checksum in native_hashes.items():
            client_inventory.validate_output(name, checksum, records[name], known, inventory)
    return files


def release(source, out, expected=None):
    out.mkdir(parents=True, exist_ok=False)
    report = dict(result='failed', step='assemble' if expected is None else 'restore')
    try:
        data = assemble(source) if expected is None else source.read_bytes()
        report['step'] = 'verify'
        checksum = digest(data) if expected is None else expected
        files = verify(data, checksum)
        meta = json.loads(files['RELEASE.json'])
        report.update(step='stage', revision=meta['revision'], version=meta['version'], sha256=checksum)
        with TemporaryDirectory(dir=out) as work:
            stage = Path(work) / 'packages'
            stage.mkdir()
            for name, payload in {**files, FULL: data, FULL + '.sha256': sums({FULL: data})}.items():
                path = stage / name
                path.write_bytes(payload)
                require(path.read_bytes() == payload, 'offline package write failed')
            stage.rename(out / 'packages')
        report.update(step='complete', result='passed')
    except Exception as error:
        report['error'] = type(error).__name__
        raise
    finally:
        (out / 'status.json').write_bytes(encode(report))
    return checksum


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='matrix directory containing client/ and server/, or a full ZIP')
    parser.add_argument('--out', required=True, type=Path, help='new run directory')
    parser.add_argument('--restore-sha256', help='restore a previously verified preview using its recorded SHA-256')
    args = parser.parse_args()
    sha = release(args.source.resolve(), args.out.resolve(), args.restore_sha256)
    print('Verified', args.out / 'packages' / FULL, sha)
