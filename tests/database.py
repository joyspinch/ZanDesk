from contextlib import closing
from pathlib import Path
import runpy
import sqlite3
import tempfile

snapshot = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tools/database.py'))['snapshot']
with tempfile.TemporaryDirectory() as d:
    original, backup, restored = [Path(d) / n for n in ('source.db', 'copy.db', 'restore.db')]
    with closing(sqlite3.connect(original)) as db:
        db.executescript('''pragma journal_mode=wal;
        create table users(id integer primary key);
        create table devices(note text);
        create table sessions(digest blob primary key);
        create table bindings(active_session blob references sessions(digest) on delete set null);
        insert into sessions values(x'11');
        insert into bindings values(x'11');
        insert into devices values('保留备注');''')
        snapshot(original, backup)
        db.execute('delete from devices')
        db.commit()
        snapshot(backup, restored, True)
        assert db.execute('select count(*) from sessions').fetchone() == (1,)
    with closing(sqlite3.connect(restored)) as db:
        assert db.execute('select * from devices').fetchone() == ('保留备注',)
        assert db.execute('select * from bindings').fetchone() == (None,)
        assert not db.execute('select * from sessions').fetchone()
    try:
        snapshot(backup, original, True)
    except FileExistsError:
        pass
    else:
        raise AssertionError('Overwrote original')
    print('PASS live WAL snapshot, isolated restore, session expiry, no overwrite')
