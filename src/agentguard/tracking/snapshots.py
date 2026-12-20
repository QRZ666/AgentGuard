import json
import time
from pathlib import Path

from agentguard.store import manifest, project, prune, transaction

from .diff import changes
from .inventory import collect


def seal_due(db, now, force=None):
    for b in db.execute(
        """SELECT b.* FROM batches b JOIN projects p ON p.name=b.project
        WHERE closed IS NULL AND (changed+p.quiet<=? OR project=?)""",
        (now, force),
    ).fetchall():
        args = (db, b["project"])
        delta = changes(manifest(*args, b["start"]), manifest(*args, b["end"]))
        db.execute(
            "UPDATE batches SET closed=?,summary=? WHERE id=?",
            (now, json.dumps(delta, ensure_ascii=False), b["id"]),
        )


def gap(db, name, reason, now):
    seal_due(db, now, force=name)
    if not db.execute(
        "SELECT 1 FROM gaps WHERE project=? AND until IS NULL", (name,)
    ).fetchone():
        db.execute(
            "INSERT INTO gaps VALUES(?,?,NULL,?)",
            (name, project(db, name)["checked"] or now, reason),
        )
    db.execute("UPDATE projects SET error=? WHERE name=?", (reason, name))


def read(p, **kwargs):
    root = Path(p["root"])
    if root.resolve(strict=True) != root:
        raise ValueError("目录路径已被替换")
    return collect(root, json.loads(p["excludes"]), **kwargs)


def record(db, name, method, now=None, inventory=None, expected=None):
    now = time.time() if now is None else now
    p = project(db, name)
    if not p["active"]:
        raise ValueError("追踪已取消")
    expected = expected or (p["generation"], p["head"])
    entries, objects = read(p) if inventory is None else inventory
    with transaction(db):
        p = project(db, name)
        if not p["active"] or (p["generation"], p["head"]) != expected:
            return None
        head = p["head"]
        seal_due(db, now)
        previous = manifest(db, name, head) if head else None
        if previous != entries:
            batch = None
            if head:
                active = db.execute(
                    "SELECT id FROM batches WHERE project=? AND closed IS NULL", (name,)
                ).fetchone()
                if active:
                    batch = active[0]
                    db.execute(
                        "UPDATE batches SET end=?,changed=? WHERE id=?",
                        (head + 1, now, batch),
                    )
                else:
                    batch = db.execute(
                        "INSERT INTO batches(project,start,end,changed) VALUES(?,?,?,?)",
                        (name, head, head + 1, now),
                    ).lastrowid
            head += 1
            db.executemany(
                "INSERT OR IGNORE INTO objects VALUES(?,?,?)",
                ((name, h, content) for h, content in objects.items()),
            )
            db.execute(
                "INSERT INTO versions VALUES(?,?,?,?,?,?)",
                (name, head, now, method, json.dumps(entries, sort_keys=True), batch),
            )
            db.execute("UPDATE projects SET head=? WHERE name=?", (head, name))
            if method == "recovery":
                seal_due(db, now, force=name)
            prune(db, project(db, name), now)
        db.execute(
            "UPDATE projects SET checked=?, error=NULL WHERE name=?", (now, name)
        )
        db.execute(
            "UPDATE gaps SET until=? WHERE project=? AND until IS NULL", (now, name)
        )
    return head
