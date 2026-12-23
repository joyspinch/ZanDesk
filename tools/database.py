"""Validate and snapshot a live ZanDesk database or restore a copy to a new file.

Run under the service account. Use a private, encrypted backup volume. Never
replace a running instance. TLS identity and configuration are managed separately.
"""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile


def check(db):
    tables = {row[0] for row in db.execute("select name from sqlite_schema where type='table'")}
    if not {'users', 'devices', 'sessions', 'bindings'} <= tables:
        raise ValueError('Not a current ZanDesk database')
    if db.execute('pragma integrity_check').fetchall() != [('ok',)] or db.execute('pragma foreign_key_check').fetchone():
        raise ValueError('Database failed consistency checks')


def snapshot(source, destination, restore=False):
    source, destination = source.resolve(strict=True), destination.absolute()
    if any(Path(str(destination) + suffix).exists() for suffix in ('', '-shm', '-wal', '-journal')):
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp) / 'snapshot.db'
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as db, closing(sqlite3.connect(stage)) as copy:
            db.backup(copy, pages=512)
            check(copy)
            if restore:
                # Recovery must not reactivate sessions revoked after the snapshot.
                copy.execute('update bindings set active_session=null')
                copy.execute('delete from sessions')
                copy.commit()
                check(copy)
        if os.name != 'nt':
            stage.chmod(0o600)
        with stage.open('rb+') as f:
            os.fsync(f.fileno())
        os.link(stage, destination)
        if os.name != 'nt':
            fd = os.open(destination.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['backup', 'restore'])
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    snapshot(args.source, args.destination, args.operation == 'restore')
    print('Verified', args.operation, args.destination)
