"""SQLite keeps objects, manifests and history in one atomic transaction."""

import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
 name TEXT PRIMARY KEY, root TEXT UNIQUE, active INTEGER DEFAULT 1,
 quiet REAL, quota INTEGER, excludes TEXT, checked REAL, error TEXT,
 baseline INTEGER, head INTEGER DEFAULT 0, generation INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS versions(
 project TEXT, id INTEGER, time REAL, method TEXT, manifest TEXT, batch INTEGER,
 PRIMARY KEY(project,id));
CREATE TABLE IF NOT EXISTS objects(
 project TEXT, hash TEXT, data BLOB, PRIMARY KEY(project,hash));
CREATE TABLE IF NOT EXISTS batches(
 id INTEGER PRIMARY KEY, project TEXT, start INTEGER, end INTEGER, changed REAL, closed REAL, summary TEXT);
CREATE TABLE IF NOT EXISTS policy_revisions(
 project TEXT NOT NULL, revision INTEGER NOT NULL, stamp REAL NOT NULL,
 version INTEGER, payload TEXT NOT NULL, policy_id TEXT NOT NULL,
 PRIMARY KEY(project,revision));
CREATE TABLE IF NOT EXISTS pins(project TEXT, version INTEGER, time REAL);
CREATE TABLE IF NOT EXISTS gaps(project TEXT, since REAL, until REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS service(id INTEGER PRIMARY KEY,stop INTEGER, pid INTEGER);
"""


def connect(base):
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(base / "index.sqlite3", timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def project(db, name):
    row = db.execute("SELECT * FROM projects WHERE name=?", (name,)).fetchone()
    if not row:
        raise ValueError("未登记项目")
    return row


def manifest(db, name, n):
    import json

    row = db.execute(
        "SELECT manifest FROM versions WHERE project=? AND id=?", (name, n)
    ).fetchone()
    if not row or row[0] is None:
        raise ValueError(f"S{n} 不存在或已过期")
    return json.loads(row[0])


def usage(db, name):
    return db.execute(
        "SELECT coalesce(sum(length(data)),0) FROM objects WHERE project=?", (name,)
    ).fetchone()[0]


def prune(db, p, now):
    """Expire oldest unpinned manifests. Never remove a referenced object."""
    name = p["name"]
    rows = db.execute(
        """SELECT id,time FROM versions WHERE project=? AND manifest IS NOT NULL AND id<>?
    AND id NOT IN (SELECT version FROM pins WHERE project=?)
    AND NOT EXISTS(SELECT 1 FROM policy_revisions r
        WHERE r.project=versions.project AND r.version=versions.id)
    AND NOT EXISTS(SELECT 1 FROM batches WHERE project=? AND closed IS NULL
    AND versions.id BETWEEN start AND end) ORDER BY id""",
        (name, p["head"], name, name),
    ).fetchall()
    for row in rows:
        if now - row["time"] < 30 * 86400 and usage(db, name) <= p["quota"]:
            break
        db.execute(
            "UPDATE versions SET manifest=NULL WHERE project=? AND id=?",
            (name, row["id"]),
        )
        db.execute(
            """DELETE FROM objects WHERE project=? AND hash NOT IN
        (SELECT json_extract(j.value,'$[0]') FROM versions v,json_each(v.manifest) j
         WHERE v.project=?)""",
            (name, name),
        )
    if usage(db, name) > p["quota"]:
        raise ValueError("配额不足，请增容后恢复")
