"""Read-only JSON queries shared by the installed skill and CLI."""

import argparse
import datetime
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from .store import SCHEMA, manifest, project
from .tracking.diff import changes, render
from .tracking.inventory import digest
from .tracking.snapshots import record


def timestamp(t):
    return (
        datetime.datetime.fromtimestamp(t, datetime.UTC).isoformat(timespec="seconds")
        if t is not None
        else None
    )


def demo_db():
    """Exercise the real snapshot and comparison code without touching user storage."""
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    db.execute(
        "INSERT INTO projects(name,root,quiet,quota,excludes) VALUES('inventory','',30,1048576,'[]')"
    )
    for i, count in enumerate((3, 4, 3)):
        data = f"库存数量为 {count}。交付前必须校验报告。\n".encode()
        h = digest(data)
        record(
            db,
            "inventory",
            "demo",
            now=1700000000 + i,
            inventory=({"SKILL.md": [h, 0]}, {h: data}),
        )
    db.execute("UPDATE projects SET baseline=1")
    return db


def open_existing(base):
    path = base / "index.sqlite3"
    if not path.is_file() or path.is_symlink():
        raise ValueError("未找到可用的本地索引。请核对数据区或先通过 CLI 登记项目。")
    return sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro", uri=True, isolation_level=None
    )


def add_arguments(parser):
    parser.add_argument(
        "action",
        choices=[
            "projects",
            "status",
            "history",
            "batches",
            "diff",
            "scan",
            "verify",
            "trace",
            "extract",
            "rules",
            "policy",
        ],
    )
    parser.add_argument("name", nargs="?")
    parser.add_argument("--draft", choices=["-"], help="从标准输入校验规则草案")
    parser.add_argument("--input-id", help="绑定入口或客户端导出版本")
    parser.add_argument("--turn", help="选择客户端导出中的任务")
    parser.add_argument("--facts", type=Path, help="核对明确指定的脱敏记录")
    parser.add_argument("--lines", help="用户指定的规范正文行号")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--from", dest="left")
    parser.add_argument("--to", dest="right")
    parser.add_argument(
        "--text", action="store_true", help="包含所选正文或历史文本差异，可能含敏感信息"
    )


def resolve(ref, p):
    if ref == "first":
        return 1
    if ref == "baseline":
        if p["baseline"] is None:
            raise ValueError("没有已批准的基准")
        return p["baseline"]
    if ref == "latest":
        return p["head"]
    if ref == "previous":
        if p["head"] < 2:
            raise ValueError("不足两个快照，无法对比最近一次修改")
        return p["head"] - 1
    raw = ref.upper().removeprefix("S")
    if not raw.isdecimal() or int(raw) < 1:
        raise ValueError("未知快照，使用 S1、first、previous、baseline 或 latest")
    return int(raw)


def query(db, a):
    if not (1 <= a.limit <= 100 and a.offset >= 0):
        raise ValueError("limit 为 1 到 100，offset 不得为负数")
    if a.action != "diff" and (a.left or a.right or a.text):
        raise ValueError("只有 diff 支持对比参数")
    result = {"schema": 1, "demo": a.demo, "action": a.action}

    def page(sql, params=()):
        rows = [
            dict(r)
            for r in db.execute(
                sql + " LIMIT ? OFFSET ?", (*params, a.limit + 1, a.offset)
            )
        ]
        result.update(items=rows[: a.limit], more=len(rows) > a.limit)

    if a.action == "projects":
        if a.name:
            raise ValueError("projects 不接受项目名")
        page("SELECT name,active,head,baseline FROM projects ORDER BY name")
        return result
    name = a.name or ("inventory" if a.demo else None)
    if not name:
        raise ValueError("请指定已登记的项目名")
    p = project(db, name)
    result.update(
        project=name,
        head=p["head"],
        baseline=p["baseline"],
        registered=bool(p["active"]),
        checked_utc=timestamp(p["checked"]),
        collection_issue=bool(p["error"]),
        gaps=db.execute(
            "SELECT count(*) FROM gaps WHERE project=?", (name,)
        ).fetchone()[0],
    )
    if a.action == "status":
        result["last_gap"] = next(
            (
                {"since": timestamp(r[0]), "until": timestamp(r[1])}
                for r in db.execute(
                    "SELECT since,until FROM gaps WHERE project=? ORDER BY since DESC LIMIT 1",
                    (name,),
                )
            ),
            None,
        )
    if a.action == "history":
        page(
            "SELECT id,time,method,batch,manifest IS NULL AS expired FROM versions WHERE project=? ORDER BY id DESC",
            (name,),
        )
        for item in result["items"]:
            item["time_utc"] = timestamp(item.pop("time"))
    if a.action == "batches":
        page(
            "SELECT id,start,end,closed FROM batches WHERE project=? ORDER BY id DESC",
            (name,),
        )
        for item in result["items"]:
            item["closed_utc"] = timestamp(item.pop("closed"))
    if a.action == "diff":
        left = resolve(a.left or "previous", p)
        right = resolve(a.right or "latest", p)
        delta = changes(manifest(db, name, left), manifest(db, name, right))
        result.update(
            left=left,
            right=right,
            count=len(delta),
            changes=dict(list(delta.items())[a.offset : a.offset + a.limit]),
            more=len(delta) > a.offset + a.limit,
        )
        if a.text:
            text = []
            size = 0
            for line in render(db, name, left, right):
                size += len(line) + 1
                if size > 8000:
                    result["truncated"] = True
                    break
                text.append(line)
            result["text"] = "\n".join(text)
    return result


def execute(a, base):
    if a.facts and (a.action != "policy" or a.demo):
        raise ValueError("只有非演示 policy 支持 --facts")
    if a.action == "trace":
        from .adapters.codex import inspect_export

        if (
            not a.name
            or a.demo
            or a.text
            or any(x is not None for x in (a.left, a.right, a.draft, a.lines))
            or a.offset < 0
            or not 1 <= a.limit <= 100
        ):
            raise ValueError("trace 仅支持文件路径、任务选择和分页参数")
        result = inspect_export(a.name, turn=a.turn, input_id=a.input_id)
        if a.offset and not a.input_id:
            raise ValueError("翻页必须附上原导出的 --input-id")
        return page_items(result, a)
    if a.turn is not None:
        raise ValueError("只有 trace 支持 --turn")
    if a.action == "rules":
        from .rules import context, load_draft, validate

        if not a.name or a.demo or a.left or a.right or a.offset or a.limit != 20:
            raise ValueError(
                "rules 需要目标目录，仅支持 --lines 与 --text 或 --draft -"
            )
        if a.draft:
            if a.lines is not None or a.text or a.input_id is not None:
                raise ValueError("草案校验不接受原文选项")
            result = validate(a.name, load_draft(a.draft))
        else:
            result = context(a.name, a.lines, a.text)
            if (a.text or a.input_id is not None) and a.input_id != result["input_id"]:
                raise ValueError("读取正文必须使用与当前版本匹配的 --input-id")
        return result
    if a.lines is not None or a.draft or a.input_id is not None:
        raise ValueError("只有 rules 支持 --lines 和 --draft")
    if a.action == "policy":
        from .policy import inspect
        from .policy.evidence import check_file, demo_run

        if (
            a.left is not None
            or a.right is not None
            or a.text
            or a.offset
            or a.limit != 20
            or bool(a.name) == a.demo
        ):
            raise ValueError("policy 仅支持项目名或 --demo")
        if a.demo:
            result = demo_run()
        else:
            with closing(open_existing(base)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("BEGIN")
                state, result = inspect(db, a.name)
                if a.facts:
                    result = check_file(state, result, a.facts)
                    # Keep raw object and run identifiers in the local CLI.
                    result.pop("run_id", None)
                    for item in result["items"]:
                        item.pop("missing", None)
                        item.pop("extra", None)
        return result
    if a.action == "verify":
        from .verifier import load

        if a.left or a.right or a.text or a.offset < 0 or not 1 <= a.limit <= 100:
            raise ValueError("verify 参数无效")
        result = load(a.name, demo=a.demo)
        return page_items(result, a)
    if a.action in ("scan", "extract"):
        from .requirements import extract
        from .scanner import scan

        if (
            not a.name
            or a.demo
            or a.left
            or a.right
            or a.text
            or not 1 <= a.limit <= 100
            or a.offset < 0
        ):
            raise ValueError(f"{a.action} 需要目标目录，仅支持 --limit 和 --offset")
        result = scan(a.name) if a.action == "scan" else extract(a.name)
        return page_items(result, a)
    with closing(demo_db() if a.demo else open_existing(base)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        return query(db, a)


def page_items(result, a):
    result["items"] = result["items"][a.offset : a.offset + a.limit]
    result["more"] = a.offset + a.limit < result["count"]
    return result


def run(a, base):
    print(json.dumps(execute(a, base), ensure_ascii=False))


def envelope(request_id, argv, result):
    raw = json.dumps(
        [request_id, argv, result], sort_keys=True, separators=(",", ":")
    ).encode()
    return {
        "request_id": request_id,
        "report_id": hashlib.sha256(raw).hexdigest(),
        "result": result,
    }


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    add_arguments(parser)
    a = parser.parse_args()
    base = Path(
        os.environ.get(
            "AGENTGUARD_HOME", Path.home() / "Library/Application Support/AgentGuard"
        )
    )
    try:
        result = execute(a, base.expanduser())
        if request_id := os.getenv("AGENTGUARD_REQUEST_ID"):
            result = envelope(request_id, sys.argv[1:], result)
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
