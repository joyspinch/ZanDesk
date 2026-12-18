package main

import (
	"database/sql"
	"errors"
	"time"

	_ "modernc.org/sqlite"
)

const historyLimit = 100

type device struct {
	ID   string `json:"id"`
	Note string `json:"note"`
}

type snapshot struct {
	device
	Presence string `json:"presence,omitempty"`
}

var bindingConflict = errors.New("binding unavailable")

type store struct{ db *sql.DB }

func openStore(path string) (*store, error) {
	db, err := sql.Open("sqlite", path)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	_, err = db.Exec(`PRAGMA foreign_keys=ON;
    PRAGMA busy_timeout=3000;
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
        salt BLOB NOT NULL, argon2id_v1 BLOB NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions(
        digest BLOB PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        expires INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS expiry ON sessions(expires);
    CREATE TABLE IF NOT EXISTS devices(
        owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        id TEXT NOT NULL, note TEXT NOT NULL, seen INTEGER NOT NULL,
        PRIMARY KEY(owner,id));
    CREATE INDEX IF NOT EXISTS history ON devices(owner,seen DESC,id);
    CREATE TABLE IF NOT EXISTS bindings(
        owner INTEGER NOT NULL, id TEXT NOT NULL, proof_digest BLOB NOT NULL,
        active_session BLOB REFERENCES sessions(digest) ON DELETE SET NULL,
        updated INTEGER NOT NULL, PRIMARY KEY(owner,id),
        FOREIGN KEY(owner,id) REFERENCES devices(owner,id) ON DELETE CASCADE);
    CREATE INDEX IF NOT EXISTS binding_session ON bindings(active_session);`)
	if err != nil {
		db.Close()
		return nil, err
	}
	return &store{db}, nil
}

func (s *store) credentials(name string) (int64, []byte, []byte, error) {
	var id int64
	var salt, hash []byte
	err := s.db.QueryRow(`SELECT id,salt,argon2id_v1 FROM users WHERE name=?`, name).Scan(&id, &salt, &hash)
	return id, salt, hash, err
}

var duplicate = errors.New("duplicate name")

func (s *store) issue(name string, owner int64, salt, hash, digest []byte) (int64, error) {
	tx, err := s.db.Begin()
	if err != nil {
		return 0, err
	}
	defer tx.Rollback()
	if owner == 0 {
		err = tx.QueryRow(`INSERT INTO users(name,salt,argon2id_v1) VALUES(?,?,?) ON CONFLICT(name) DO NOTHING RETURNING id`, name, salt, hash).Scan(&owner)
		if err == sql.ErrNoRows {
			return 0, duplicate
		}
		if err != nil {
			return 0, err
		}
	}
	now := time.Now().Unix()
	if _, err = tx.Exec(`DELETE FROM sessions WHERE expires<=?`, now); err != nil {
		return 0, err
	}
	_, err = tx.Exec(`INSERT INTO sessions(digest,owner,expires) VALUES(?,?,?)`, digest, owner, now+86400)
	if err != nil {
		return 0, err
	}
	return owner, tx.Commit()
}

func (s *store) session(digest []byte, logout bool) (int64, error) {
	var owner int64
	if logout {
		_, err := s.db.Exec(`DELETE FROM sessions WHERE digest=?`, digest)
		return 0, err
	}
	err := s.db.QueryRow(`SELECT owner FROM sessions WHERE digest=? AND expires>?`, digest, time.Now().Unix()).Scan(&owner)
	return owner, err
}

// Serialize each mutation with its snapshot. Assistance moves a row to the top
// without changing its note. A stale edit cannot revive a deleted row.
func (s *store) devices(owner int64, op string, in request) ([]snapshot, error) {
	tx, err := s.db.Begin()
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()
	switch op {
	case "bind", "heartbeat":
		// The installation proof only asserts presence within this account.
		// Neither an ID nor a binding grants access to a remote desktop.
		if op == "bind" {
			_, err = tx.Exec(`INSERT INTO devices(owner,id,note,seen) VALUES(?,?,'',?)
                ON CONFLICT(owner,id) DO NOTHING`, owner, in.ID, time.Now().UnixNano())
			if err != nil {
				return nil, err
			}
			_, err = tx.Exec(`INSERT INTO bindings(owner,id,proof_digest,updated)
                SELECT ?,?,?,0 WHERE (SELECT COUNT(*) FROM bindings WHERE owner=?) < ?
                ON CONFLICT(owner,id) DO NOTHING`, owner, in.ID, fingerprint(in.Proof), owner, historyLimit-1)
			if err != nil {
				return nil, err
			}
		}
		var r sql.Result
		r, err = tx.Exec(`UPDATE bindings SET active_session=?,updated=?
            WHERE owner=? AND id=? AND proof_digest=? AND EXISTS
            (SELECT 1 FROM sessions WHERE digest=? AND owner=? AND expires>?)`,
			in.sessionDigest, time.Now().Unix(), owner, in.ID, fingerprint(in.Proof), in.sessionDigest, owner, time.Now().Unix())
		if err == nil {
			if n, _ := r.RowsAffected(); n != 1 {
				return nil, bindingConflict
			}
		}
	case "unbind":
		_, err = tx.Exec(`DELETE FROM bindings WHERE owner=? AND id=?`, owner, in.ID)
	case "seen":
		_, err = tx.Exec(`INSERT INTO devices(owner,id,note,seen) VALUES(?,?,'',?)
            ON CONFLICT(owner,id) DO UPDATE SET seen=excluded.seen`, owner, in.ID, time.Now().UnixNano())
	case "edit":
		var r sql.Result
		r, err = tx.Exec(`UPDATE devices SET note=? WHERE owner=? AND id=?`, in.Note, owner, in.ID)
		if err == nil {
			if n, _ := r.RowsAffected(); n == 0 {
				return nil, sql.ErrNoRows
			}
		}
	case "delete":
		_, err = tx.Exec(`DELETE FROM devices WHERE owner=? AND id=?`, owner, in.ID)
	case "import":
		// Keep existing cloud notes and chronology ahead of imported rows.
		var oldest int64
		err = tx.QueryRow(`SELECT COALESCE(MIN(seen),?) FROM devices WHERE owner=?`, time.Now().UnixNano(), owner).Scan(&oldest)
		if err != nil {
			return nil, err
		}
		for i, d := range in.Devices {
			_, err = tx.Exec(`INSERT INTO devices(owner,id,note,seen) VALUES(?,?,?,?) ON CONFLICT(owner,id) DO NOTHING`, owner, d.ID, d.Note, oldest-int64(i)-1)
			if err != nil {
				return nil, err
			}
		}
	}
	if err != nil {
		return nil, err
	}
	if op == "import" || op == "seen" || op == "bind" {
		_, err = tx.Exec(`DELETE FROM devices WHERE owner=? AND id IN (SELECT d.id FROM devices d LEFT JOIN bindings b USING(owner,id) WHERE d.owner=? ORDER BY (b.id IS NOT NULL) DESC,d.seen DESC,d.id LIMIT -1 OFFSET ?)`, owner, owner, historyLimit)
		if err != nil {
			return nil, err
		}
	}
	now := time.Now().Unix()
	rows, err := tx.Query(`SELECT d.id,d.note, CASE WHEN b.id IS NULL THEN ''
        WHEN b.updated>? AND s.expires>? THEN 'online' ELSE 'offline' END
        FROM devices d LEFT JOIN bindings b USING(owner,id)
        LEFT JOIN sessions s ON s.digest=b.active_session AND s.owner=d.owner
        WHERE d.owner=? ORDER BY d.seen DESC,d.id LIMIT ?`, now-90, now, owner, historyLimit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	list := []snapshot{}
	for rows.Next() {
		var d snapshot
		if err = rows.Scan(&d.ID, &d.Note, &d.Presence); err != nil {
			return nil, err
		}
		list = append(list, d)
	}
	if err = rows.Err(); err != nil {
		return nil, err
	}
	return list, tx.Commit()
}
