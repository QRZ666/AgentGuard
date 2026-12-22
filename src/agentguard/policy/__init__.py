"""Human-selected rule baselines independent of mutable Skill files."""

import json
import re
import time
from collections import defaultdict
from pathlib import Path

from ..requirements import MAX_BYTES, active_lines, read_entry
from ..rules import require, validate_bytes
from ..store import manifest, project, transaction
from ..tracking.inventory import digest


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def fingerprint(value):
    return digest(encode(value).encode())


def unpack(row):
    require(digest(row["payload"].encode()) == row["policy_id"], "规则基准摘要不符")
    state = json.loads(row["payload"])
    require(
        (state["project"], state["revision"], state["version"])
        == (row["project"], row["revision"], row["version"]),
        "规则基准记录不匹配",
    )
    return state


def baseline(db, name, revision=None):
    # Older read-only databases need no migration until an actual approval.
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='policy_revisions'"
    ).fetchone():
        row = db.execute(
            """SELECT * FROM policy_revisions WHERE project=? AND (? IS NULL OR revision=?)
            ORDER BY revision DESC LIMIT 1""",
            (name, revision, revision),
        ).fetchone()
        if row:
            return unpack(row)
    require(revision is None, "该规则版本不存在")
    return {"project": name, "revision": 0, "rules": {}}


def snapshot_entry(db, name, version):
    entry = manifest(db, name, version).get("SKILL.md")
    require(entry, f"S{version} 未收录 SKILL.md，请检查排除设置或保存新快照")
    row = db.execute(
        "SELECT data FROM objects WHERE project=? AND hash=?", (name, entry[0])
    ).fetchone()
    require(row and digest(row[0]) == entry[0], "入口快照缺失或损坏")
    require(len(row[0]) <= MAX_BYTES and b"\0" not in row[0], "入口快照不是支持的文本")
    return row[0]


def live_entry(p):
    root = Path(p["root"])
    require(p["active"], "项目已取消登记，请选择历史快照")
    require(root.resolve(strict=True) == root, "项目路径已替换")
    return read_entry(root)


def proposal(previous, version, data, draft, selected):
    """Merge selected rules. Absence from a new draft never revokes approval."""
    result = validate_bytes(data, draft)
    additions = {r["id"]: r for r in result["items"] if r["id"] in selected}
    require(
        selected and len(additions) == len(selected),
        "请选择草案中存在且不重复的规则编号",
    )
    bad = {x["rule"] for x in result["simulations"] if x["expected"] != x["actual"]}
    updated = previous["rules"].copy()
    for key, r in additions.items():
        require(not r["question"], f"{key} 存在待确认问题")
        require(key not in bad, f"{key} 用例与预期不符")
        require(
            key not in result["missing_positive_or_negative"],
            f"{key} 缺少匹配预期的正例或反例",
        )
        item = {
            "rule": r,
            "version": version,
            "input_id": result["input_id"],
            "draft_id": result["draft_id"],
        }
        require(item != updated.get(key), f"{key} 已按此版本批准")
        updated[key] = item
    require(len(updated) <= 100, "每个项目最多 100 条生效规则")
    return revision_for(previous, updated, version, sorted(additions), "approve", "")


def retirement(previous, key, reason):
    require(key in previous["rules"], "没有该生效规则")
    require(
        reason.strip() and len(reason) <= 300 and reason.isprintable(),
        "请填写 1 至 300 字单行停用理由",
    )
    updated = previous["rules"].copy()
    del updated[key]
    return revision_for(previous, updated, None, [key], "retire", reason)


def revision_for(previous, updated, version, keys, action, reason):
    return {
        "project": previous["project"],
        "revision": previous["revision"] + 1,
        "parent": fingerprint(previous),
        "version": version,
        "rules": updated,
        "changed": keys,
        "operation": action,
        "reason": reason,
    }


def prepare(db, name, draft, selected):
    p = project(db, name)
    data = live_entry(p)
    require(
        p["head"] and snapshot_entry(db, name, p["head"]) == data,
        "磁盘入口与最新快照不同，请先核对并保存快照",
    )
    return proposal(baseline(db, name), p["head"], data, draft, selected)


def save(db, state):
    # Re-read after the operator prompt, while serializing competing writers.
    name = state["project"]
    with transaction(db):
        previous = baseline(db, name)
        require(
            fingerprint(previous) == state["parent"], "审核期间规则基准变化，请重新审核"
        )
        if state["operation"] == "approve":
            p = project(db, name)
            item = state["rules"][state["changed"][0]]
            require(
                p["head"] == state["version"]
                and digest(snapshot_entry(db, name, p["head"])) == item["input_id"]
                and digest(live_entry(p)) == item["input_id"],
                "审核期间入口或快照变化，请重新审核",
            )
        db.execute(
            """INSERT INTO policy_revisions(project, revision, stamp, version, payload, policy_id)
                      VALUES(?,?,?,?,?,?)""",
            (
                name,
                state["revision"],
                time.time(),
                state["version"],
                encode(state),
                fingerprint(state),
            ),
        )


def body(data):
    return {n: s for n, _, _, s in active_lines(data.decode("utf-8-sig").splitlines())}


def content_lines(data):
    # Include metadata, fenced blocks and indentation in change detection even
    # though they cannot be cited as active instructions.
    return [
        line
        for line in data.decode("utf-8-sig").splitlines()
        if line.strip() and not re.fullmatch(r"\s*<!--(?:(?!-->).)*-->\s*", line)
    ]


def compare(state, current, original):
    """Compare active instruction lines. Never infer semantic equivalence by line number."""
    now = body(current) if current is not None else {}
    entry_id = digest(current) if current is not None else None
    content = content_lines(current) if current is not None else []
    index = defaultdict(list)
    for n, s in now.items():
        index[s].append(n)
    items = []
    changed = False
    # Process one original version at a time to bound memory use.
    by_version = defaultdict(list)
    for key, entry in state["rules"].items():
        by_version[entry["version"]].append((key, entry))
    for version, entries in by_version.items():
        raw = original(version)
        old = body(raw)
        old_hash = digest(raw)
        same_body = content == content_lines(raw) and list(now.values()) == list(
            old.values()
        )
        shifted = dict(zip(old, now, strict=True)) if same_body else {}
        changed |= not same_body
        for key, entry in entries:
            require(old_hash == entry["input_id"], "规则来源快照不匹配")
            r = entry["rule"]
            lines = r["lines"]
            hits = []
            for n in lines:
                if same_body:
                    hits.append(shifted[n])
                else:
                    positions = index[old[n]]
                    hits.append(positions[0] if len(positions) == 1 else None)
            status = (
                "UNAVAILABLE"
                if current is None
                else "REVIEW"
                if None in hits
                else "CONTEXT"
                if not same_body
                else "SHIFTED"
                if hits != lines
                else "MATCH"
            )
            items.append(
                {
                    "id": key,
                    "version": version,
                    "op": r["check"]["op"],
                    "lines": lines,
                    "current_lines": hits,
                    "status": status,
                }
            )
    return {
        "schema": 1,
        "action": "policy",
        "project": state["project"],
        "revision": state["revision"],
        "policy_id": fingerprint(state),
        "input_id": entry_id,
        "status": "EMPTY"
        if not items
        else "UNAVAILABLE"
        if current is None
        else "REVIEW"
        if changed
        else "MATCH",
        "items": sorted(items, key=lambda x: x["id"]),
    }


def inspect(db, name, revision=None, at=None):
    p = project(db, name)
    state = baseline(db, name, revision)
    if at is not None:
        data = snapshot_entry(db, name, at)
    elif not state["rules"]:
        data = None
    else:
        try:
            data = live_entry(p)
        except (ValueError, OSError):
            data = None
    result = compare(state, data, lambda v: snapshot_entry(db, name, v))
    result["at"] = at
    return state, result
