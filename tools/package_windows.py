"""Pack a versioned (optionally signed) Windows program without modifying it."""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import client_inventory
import client_payload
from package_release import (DEPS, NOTICES, archive, check_amd64, check_client,
                             check_config, digest, require, source_files)


def package(exe, revision, output):
    require(exe.name in ('ZanDesk.exe', 'ZanDeskServer.exe'), 'unexpected Windows program')
    client = exe.name == 'ZanDesk.exe'
    folder = exe.parent / ('client-build/artifacts' if client else 'server-input')
    files = {name: (folder / name).read_bytes() for name in (DEPS, NOTICES)}
    info = json.loads(files[DEPS])
    require(info['revision'] == revision and info['noticesSHA256'] == digest(files[NOTICES]),
            'Windows build revision or notices mismatch')
    source = source_files(revision)
    check_config(source['config/app.json'], source['config/server.json'])
    files.update({name: source[name] for name in ('VERSION', 'README.md')})
    files['config/app.json'] = source['config/app.json' if client else 'config/server.json']
    files[exe.name] = exe.read_bytes()
    check_amd64(files[exe.name], True)
    if client:
        check_client(files[exe.name])
        lock = json.loads(source['platforms.lock.json'])['clientInventory']
        client_inventory.validate(info, {exe.name: (folder / exe.name).read_bytes()}, lock, source)
        if 'payload' in lock:
            client_payload.check_tools(lock['payload'], False)
            require(client_payload.evidence(exe.name, files[exe.name], files[exe.name], source, lock['payload'])
                    == info['buildOutputs'][exe.name]['payload'], 'changed Windows client resources')
        # The version resource and optional signature change the digest. Check
        # the outgoing program's imports again, retaining the raw build record.
        client_inventory.inspect(client_inventory.reader(lock['reader']), exe.name, files[exe.name], lock)
    data = archive(files, {exe.name})
    with output.open('xb') as stream:
        stream.write(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exe', type=Path)
    parser.add_argument('revision')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    package(args.exe, args.revision, args.output)
