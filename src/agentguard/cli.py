import argparse
import datetime
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from . import review
from .store import connect, project, transaction, usage
from .tracking.diff import render
from .tracking.inventory import SKIP
from .tracking.snapshots import gap, record
from .tracking.watcher import DEFAULT_IDLE, control, running


def safe(value):
    return "".join(
        c if c.isprintable() or c == "\t" else ascii(c)[1:-1] for c in str(value)
    )


def stamp(t):
    return (
        datetime.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")
        if t
        else "—"
    )


def sid(value):
    return int(value.upper().removeprefix("S"))


def parser():
    cmd = argparse.ArgumentParser(
        prog="agentguard", description="本地 Skill 版本追踪预览版"
    )
    cmd.add_argument(
        "--data-dir",
        type=Path,
        default=Path(
            os.getenv(
                "AGENTGUARD_HOME",
                Path.home() / "Library/Application Support/AgentGuard",
            )
        ),
    )
    sub = cmd.add_subparsers(dest="op", required=True)
    from .policy.cli import arguments

    arguments(sub)
    rules = sub.add_parser(
        "rules", help="选取规范或校验并模拟 AI 规则草案", allow_abbrev=False
    )
    rules.add_argument("root", type=Path)
    rules.add_argument("--lines", help="选取正文行，如 3,5,8")
    rules.add_argument(
        "--text", action="store_true", help="包含选中的正文，可能含敏感信息"
    )
    rules.add_argument("--draft", help="draft-v1 JSON 文件，- 表示标准输入")
    rules.add_argument("--json", action="store_true")
    rules.add_argument("--out", type=Path, help="在目标外新建草案报告目录")
    extract = sub.add_parser(
        "extract", help="从 SKILL.md 提取执行规范候选", allow_abbrev=False
    )
    extract.add_argument("root", type=Path)
    extract.add_argument("--json", action="store_true")
    extract.add_argument("--text", action="store_true", help="附带原文，可能含敏感信息")
    scan = sub.add_parser("scan", help="按需只读分析 Skill 目录")
    scan.add_argument("root", type=Path)
    scan.add_argument("--out", type=Path, help="新建报告目录，不能位于待查目录内")
    scan_mode = scan.add_mutually_exclusive_group()
    scan_mode.add_argument("--json", action="store_true")
    scan_mode.add_argument("--verbose", action="store_true", help="显示全部静态证据")
    trace = sub.add_parser(
        "trace", help="只读核对用户选定的 Codex 事件 JSONL", allow_abbrev=False
    )
    trace.add_argument("path", type=Path)
    trace.add_argument("--turn", help="选择一项任务，例如 T2")
    trace.add_argument("--input-id", help="首次查询返回的文件摘要")
    trace.add_argument("--out", type=Path, help="在新目录保存脱敏报告")
    trace.add_argument("--json", action="store_true")
    verify = sub.add_parser(
        "verify", help="离线回放交付校验与回执事件", allow_abbrev=False
    )
    verify.add_argument("trace", nargs="?")
    mode = verify.add_mutually_exclusive_group()
    mode.add_argument(
        "--demo", action="store_true", help="内存示例 ok、changed、skipped、partial"
    )
    mode.add_argument(
        "--confirm-source",
        action="store_true",
        help="仅当已独立确认记录来源、版本和采集范围时使用",
    )
    verify.add_argument("--json", action="store_true")
    verify.add_argument("--out", type=Path)
    review.add_arguments(
        sub.add_parser(
            "review", help="只读查询 Skill 历史，返回 JSON", allow_abbrev=False
        )
    )
    track = sub.add_parser("track", help="登记目录并保存初始版本")
    track.add_argument("root", type=Path)
    track.add_argument("--name")
    track.add_argument(
        "--yes", action="store_true", help="确认在本地保存未排除的文件原文"
    )
    track.add_argument("--exclude", action="append", default=[])
    track.add_argument("--quiet", type=int, default=30)
    track.add_argument("--quota-mib", type=int, default=512)
    daemon = sub.add_parser("daemon", help="事件监听，默认空闲 10 分钟退出")
    daemon.add_argument(
        "--idle-seconds",
        type=int,
        default=DEFAULT_IDLE,
        help="无新快照自动退出秒数，默认 600",
    )
    daemon.add_argument("action", choices=["start", "stop", "run"])
    for op in ("snapshot", "history", "untrack", "status", "batches", "quota"):
        child = sub.add_parser(op)
        child.add_argument("name")
        if op == "history":
            child.add_argument("--json", action="store_true")
        if op == "quota":
            child.add_argument("mib", type=int)
    pin = sub.add_parser("baseline")
    pin.add_argument("action", choices=["set"])
    pin.add_argument("name")
    pin.add_argument("version", type=sid)
    pin.add_argument("--yes", action="store_true")
    diff = sub.add_parser("diff", help="比较两个已保存快照")
    diff.add_argument("--project", dest="name", required=True)
    group = diff.add_mutually_exclusive_group(required=True)
    group.add_argument("--from", dest="left", type=sid)
    group.add_argument("--baseline", action="store_true")
    diff.add_argument("--to", dest="right", type=sid)
    return cmd


def confirm(yes):
    if not yes and (not sys.stdin.isatty() or input("输入 yes 确认：") != "yes"):
        raise ValueError("操作未确认")


def overlap(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def track(db, a):
    root = a.root
    name = a.name or root.name
    if (
        not name
        or not name.isprintable()
        or name.startswith("-")
        or a.quiet <= 0
        or a.quota_mib <= 0
    ):
        raise ValueError("请检查项目名、分批时间与配额")
    print("目录", safe(root), "数据区", safe(a.data_dir))
    print(
        "保存未排除的文件原文，源码可能包含秘密。排除链接及",
        safe(", ".join([*SKIP, *a.exclude])),
    )
    print(f"普通版本保留 30 天，配额 {a.quota_mib} MiB，空间紧张时提前清理未保护记录")
    confirm(a.yes)
    with transaction(db):
        for p in db.execute("SELECT * FROM projects"):
            if p["root"] == str(root):
                if a.name and a.name != p["name"]:
                    raise ValueError("目录已使用其他名称登记")
                if a.exclude and json.loads(p["excludes"]) != a.exclude:
                    raise ValueError("已有项目排除规则不同，未修改")
                name = p["name"]
                if p["active"] and p["head"]:
                    print(f"{name} 已登记 S{p['head']}")
                    return
                db.execute(
                    "UPDATE projects SET active=1,generation=generation+1 WHERE name=?",
                    (name,),
                )
                break
            if overlap(root, Path(p["root"])) or name == p["name"]:
                raise ValueError("项目名冲突或根目录重叠")
        else:
            db.execute(
                "INSERT INTO projects(name,root,quiet,quota,excludes) VALUES(?,?,?,?,?)",
                (
                    name,
                    str(root),
                    a.quiet,
                    a.quota_mib * 1024**2,
                    json.dumps(a.exclude),
                ),
            )
    try:
        n = record(db, name, "initial" if not project(db, name)["head"] else "recovery")
    except (ValueError, OSError, sqlite3.Error) as exc:
        with transaction(db):
            gap(db, name, str(exc), time.time())
        raise
    print(
        f"{name} S{n or project(db, name)['head']}",
        "监听中" if running(a.data_dir) else "尚未监听，请运行 agentguard daemon start",
    )


def dispatch(db, a):
    if a.op == "track":
        return track(db, a)
    if a.op == "daemon":
        return control(db, a.data_dir, a.action, a.idle_seconds)
    name = a.name
    p = project(db, name)
    if a.op == "snapshot":
        n = record(db, name, "manual")
        if not n:
            raise ValueError("项目状态发生变化，请重试")
        print(f"{name} S{n}")
    elif a.op == "untrack":
        with transaction(db):
            gap(db, name, "已取消登记", time.time())
            db.execute(
                "UPDATE projects SET active=0,generation=generation+1 WHERE name=?",
                (name,),
            )
        print("已停止采集，历史保留")
    elif a.op == "quota":
        if a.mib <= 0:
            raise ValueError("配额须为正数")
        db.execute("UPDATE projects SET quota=? WHERE name=?", (a.mib * 1024**2, name))
    elif a.op == "baseline":
        print(f"将 {name} S{a.version} 标记为已批准的基准，保留历史选择。")
        confirm(a.yes)
        with transaction(db):
            from .store import manifest
            from .tracking.inventory import digest

            for key, _ in manifest(db, name, a.version).values():
                row = db.execute(
                    "SELECT data FROM objects WHERE project=? AND hash=?", (name, key)
                ).fetchone()
                if row is None or digest(row[0]) != key:
                    raise ValueError("基准对象缺失或损坏")
            db.execute("INSERT INTO pins VALUES(?,?,?)", (name, a.version, time.time()))
            db.execute("UPDATE projects SET baseline=? WHERE name=?", (a.version, name))
    elif a.op == "diff":
        left = p["baseline"] if a.baseline else a.left
        if left is None:
            raise ValueError("尚未批准基准")
        with transaction(db):
            for line in render(
                db, name, left, a.right if a.right is not None else p["head"]
            ):
                print(safe(line))
        print("仅比较历史记录，最后核对", stamp(p["checked"]), safe(p["error"] or ""))
    elif a.op == "history":
        rows = [
            dict(row)
            for row in db.execute(
                "SELECT id,time,method,batch,manifest IS NULL AS expired FROM versions WHERE project=? ORDER BY id",
                (name,),
            )
        ]
        if a.json:
            print(json.dumps(rows))
        else:
            for r in rows:
                print(
                    f"S{r['id']}",
                    stamp(r["time"]),
                    r["method"],
                    "批次",
                    r["batch"] or "—",
                    "基准" if r["id"] == p["baseline"] else "",
                    "过期" if r["expired"] else "",
                )
    elif a.op == "batches":
        for row in db.execute(
            "SELECT * FROM batches WHERE project=? ORDER BY id", (name,)
        ):
            print(
                f"#{row['id']} S{row['start']} → S{row['end']}",
                safe(row["summary"] or "未封存"),
            )
    elif a.op == "status":
        state = (
            "已取消"
            if not p["active"]
            else "停止"
            if not running(a.data_dir)
            else "异常暂停，自动重试"
            if p["error"]
            else "监听中"
        )
        print(
            name,
            state,
            safe(p["error"] or ""),
            "最新",
            f"S{p['head']}" if p["head"] else "—",
            "最后核对",
            stamp(p["checked"]),
        )
        print(
            "已用 / 配额",
            usage(db, name),
            "/",
            p["quota"],
            "字节",
            "基准",
            p["baseline"] or "—",
        )
        for row in db.execute(
            "SELECT id FROM batches WHERE project=? AND closed IS NULL", (name,)
        ):
            print("未封存批次", row[0])
        for row in db.execute(
            "SELECT * FROM gaps WHERE project=? ORDER BY since DESC LIMIT 5", (name,)
        ):
            print("缺口", stamp(row["since"]), stamp(row["until"]), safe(row["reason"]))


def main():
    a = parser().parse_args()
    os.umask(0o077)
    try:
        a.data_dir = a.data_dir.expanduser().resolve()
        if a.op == "track":
            if a.root.is_symlink() or not a.root.is_dir():
                raise ValueError("需要真实目录")
            a.root = a.root.resolve(strict=True)
            if overlap(a.root, a.data_dir):
                raise ValueError("项目与存储区不可重叠")
        if a.op == "policy":
            from .policy.cli import cli

            return cli(a, safe)
        if a.op == "rules":
            from .rules import cli

            return cli(a)
        if a.op == "extract":
            from .requirements import extract, report

            result = extract(a.root, text=a.text)
            print(
                json.dumps(result, ensure_ascii=False)
                if a.json
                else "\n".join(safe(line) for line in report(result, a.text))
            )
            return 0
        if a.op == "trace":
            from .adapters.report import cli

            return cli(a)
        if a.op == "verify":
            from .verifier import cli

            return cli(a)
        if a.op == "scan":
            from .scanner import scan, write_reports
            from .scanner.summary import terminal

            result = scan(a.root)
            if a.out:
                write_reports(a.root, a.out, result)
            print(
                json.dumps(result, ensure_ascii=False)
                if a.json
                else "\n".join(safe(line) for line in terminal(result, a.verbose))
            )
            return 3 if result["verdict"] == "REVIEW" else 0
        if a.op == "review":
            review.run(a, a.data_dir)
            return 0
        db = connect(a.data_dir)
        try:
            dispatch(db, a)
        finally:
            db.close()
    except (OSError, ValueError, sqlite3.Error, RuntimeError, OverflowError) as exc:
        print("错误：", safe(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
