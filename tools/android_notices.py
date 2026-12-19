"""Prepare local Android license review material from a verified preview build."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import android_client
import client_inventory
import package_release as bundle


def linked_files(evidence, arch, hashes):
    """Match explicit linker inputs and replay records to the corresponding sysroot."""
    inputs = {}
    generated = {}
    for item in evidence['inputs']:
        group, name = item['location'].split('/', 1)
        if group == 'generated':
            generated[name] = item['sha256']
        elif group == 'toolchain':
            inputs[name] = item['sha256']
        else:
            raise ValueError('unclassified Android link input')
    trace = evidence['trace']
    for entry in trace['resolvedLibraries'].values():
        if inputs.get(entry['file']) != entry['sha256']:
            raise ValueError('Android library resolution mismatch')
    for name, digest in trace['archiveSHA256'].items():
        if name in generated:
            if name in inputs or generated[name] != digest:
                raise ValueError('Android generated archive mismatch')
        elif inputs.setdefault(name, digest) != digest:
            raise ValueError('Android link archive mismatch')
    for name, digest in inputs.items():
        if hashes.get(arch + '/' + name) != digest:
            raise ValueError('Android sysroot mismatch: ' + name)
    return dict(sysrootSHA256=inputs, generatedSHA256=generated, extractedMembers=trace['extractedMembers'])


def collect(lock, sdk, repo, revision):
    """Keep SDK build notices separate from copyright headers in native source files."""
    texts, tools, headers = {}, {}, {}
    for group, part in [('sdk', 'build-tools/' + lock['buildTools']),
                        ('platformFiles', 'platforms/' + lock['platform'])]:
        for name in android_client.TOOL_FILES[group]:
            if not name.endswith('NOTICE.txt'):
                continue
            path = part + '/' + name
            data = (sdk / path).read_bytes()
            checksum = bundle.digest(data)
            if not data.strip() or checksum != lock[group][name]:
                raise ValueError('Android SDK notice mismatch: ' + path)
            tools[path] = checksum
            texts[checksum] = data
    for arch in ('android-arm64', 'android-x64'):
        for ext in ('c', 'h'):
            path = f'{arch}/android_native_app_glue.{ext}'
            data = subprocess.check_output(['git', 'show', revision + ':toolchain/' + path], cwd=repo)
            header, end, _ = data.partition(b'*/')
            if (bundle.digest(data) != lock['toolchainSHA256'][path] or not end
                    or not header.startswith(b'/*') or b'Copyright' not in header or b'License' not in header):
                raise ValueError('Android glue source or header mismatch: ' + path)
            checksum = bundle.digest(header + end)
            headers[path] = dict(sourceSHA256=bundle.digest(data), headerSHA256=checksum)
            texts[checksum] = header + end
    return dict(sdkBuildNotices=tools, nativeSourceHeaders=headers), texts


def review(build, out, sdk, repo):
    status = json.loads((build / 'status.json').read_bytes())
    revision = status['revision']
    bundle.require(status['result'] == 'passed' and status['target'] in ('android', 'all'),
                   'expected a successful Android build')
    source = bundle.source_files(revision)
    zan = json.loads(source['zan-sdk.lock.json'])
    platforms = json.loads(source['platforms.lock.json'])
    lock = platforms['android']
    names = set(bundle.ANDROID) if status['target'] == 'android' else set(client_inventory.BINARIES)
    sides = bundle.SIDE - {'zan-runtime.sha256'} if status['target'] == 'android' else bundle.SIDE
    expected = {k: v for k, v in platforms.items() if status['target'] in ('all', k) or k == 'clientInventory'}
    files = bundle.checked_inputs(build / 'artifacts', names | sides)
    deps = json.loads(files[bundle.DEPS])
    bundle.require(deps['revision'] == revision and deps['sdk'] == zan
                   and deps['noticesSHA256'] == bundle.digest(files[bundle.NOTICES])
                   and status['inventorySHA256'] == bundle.digest(files[bundle.DEPS])
                   and json.loads(files['platforms.lock.json']) == expected
                   and status['androidInputs'] == android_client.input_record(lock, zan['sourceRevision'], source),
                   'inconsistent Android review inputs')
    client_inventory.validate(deps, {name: files[name] for name in names}, platforms['clientInventory'], source)
    report, texts = collect(lock, sdk, repo, zan['sourceRevision'])
    report.update(revision=revision, sdkRevision=zan['sourceRevision'], licenseReview='pending',
                  inventorySHA256=status['inventorySHA256'], outputs={})
    for apk, arch in [('ZanDesk.apk', 'android-arm64'), ('ZanDesk-x64.apk', 'android-x64')]:
        links = deps['buildOutputs'][apk]['linkEvidence']
        report['outputs'][apk] = dict(sha256=bundle.digest(files[apk]), arch=arch,
                                      **linked_files(links, arch, lock['toolchainSHA256']))
    out.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory(dir=out) as temp:
        stage = Path(temp) / 'notices'
        stage.mkdir()
        for checksum, data in texts.items():
            (stage / (checksum + '.txt')).write_bytes(data)
        (stage / 'index.json').write_bytes(bundle.encode(report))
        stage.rename(out / 'notices')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('build', type=Path)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    home = os.getenv('ANDROID_HOME') or os.getenv('ANDROID_SDK_ROOT') or Path(os.environ['LOCALAPPDATA']) / 'Android/Sdk'
    repo = Path(os.getenv('ZANDESK_ZAN_REPO', bundle.ROOT.parent / 'zan-lang'))
    review(args.build, args.out.resolve(), Path(home), repo)
    print('Review pending:', args.out / 'notices/index.json')
