"""Policy maintenance stays in the local terminal, outside the host Skill."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from .. import review
from ..rules import load_draft, require
from ..store import connect, project
from . import baseline, fingerprint, inspect, prepare, retirement, save, unpack
from .evidence import check_file, demo_run, template


def number(prefix):
    def convert(raw):
        digits = raw.upper().removeprefix(prefix)
        if not digits.isdecimal() or not 0 < int(digits) <= 10**9:
            raise argparse.ArgumentTypeError(f"请使用 {prefix}1 这样的编号")
        return int(digits)

    return convert


def arguments(sub):
    p = sub.add_parser("policy", help="审批和检查独立规则基准", allow_abbrev=False)
    actions = p.add_subparsers(dest="command", required=True)
    for name, desc in [
        ("demo", "演示改动后按旧规则查漏验与漏行"),
        ("status", "对比规则来源与当前入口"),
        ("history", "查看规则版本记录"),
        ("check", "按已批准规则核对脱敏记录"),
        ("template", "生成待填充的脱敏记录模板"),
        ("approve", "逐条审核草案，确认后生效"),
        ("retire", "明确停用一条规则"),
    ]:
        child = actions.add_parser(name, help=desc, allow_abbrev=False)
        if name != "demo":
            child.add_argument("name", help="已登记项目名")
        if name in ("approve", "retire"):
            child.add_argument("--preview", action="store_true", help="仅预览，不保存")
        elif name != "template":
            child.add_argument("--json", action="store_true")
        if name == "template":
            child.add_argument("--run-id", required=True)
        if name in ("status", "check", "template"):
            child.add_argument(
                "--revision", type=number("R"), help="规则版本，如 R1，默认最新"
            )
            child.add_argument(
                "--at", type=number("S"), help="目标快照，如 S2，默认读取磁盘入口"
            )
        if name == "status":
            child.add_argument(
                "--details", action="store_true", help="在本机显示批准的规则正文"
            )
        if name == "approve":
            child.add_argument("--draft", required=True, type=Path)
            child.add_argument(
                "--rule",
                required=True,
                action="append",
                help="要批准的编号，可重复指定",
            )
        if name == "retire":
            child.add_argument("--rule", required=True)
            child.add_argument("--reason", required=True)
        if name == "check":
            child.add_argument("--facts", required=True, type=Path)
            child.add_argument(
                "--confirm-source",
                action="store_true",
                help="已独立确认记录来源、采集范围、运行版本和适用条件",
            )


def describe(entry):
    r = entry["rule"]
    yield f"  S{entry['version']} SKILL.md 第 {', '.join(map(str, r['lines']))} 行"
    yield f"  适用条件  {r['when']}"
    yield f"  要求  {r['require']}"
    yield f"  例外  {r['exceptions']}"
    yield f"  证据  {r['evidence']}"
    yield f"  检查  {json.dumps(r['check'], ensure_ascii=False)}"


def edit(a, safe):
    with closing(review.open_existing(a.data_dir)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        p = project(db, a.name)
        old = baseline(db, a.name)
        if a.command == "approve":
            require(
                not a.draft.resolve().is_relative_to(Path(p["root"])),
                "请在目标目录外独立保存并复核草案",
            )
            new = prepare(db, a.name, load_draft(a.draft), a.rule)
        else:
            new = retirement(old, a.rule, a.reason)
    print(safe(f"{a.name}  R{old['revision']} → R{new['revision']}"))
    for key in new["changed"]:
        if key in old["rules"]:
            print(f"原规则 {key}")
            for line in describe(old["rules"][key]):
                print(safe(line))
        if key in new["rules"]:
            print(f"待批准 {key}")
            for line in describe(new["rules"][key]):
                print(safe(line))
        else:
            print("待停用", key, safe(new["reason"]))
    retained = sorted(old["rules"].keys() - set(new["changed"]))
    if retained:
        print("继续保留", ", ".join(retained))
    if a.preview:
        print("仅预览，未修改基准。")
        return 0
    code = fingerprint(new)[:10]
    print("规则将保存在本机数据区，来源快照将保留。仅核验已建模的部分。")
    require(
        sys.stdin.isatty() and sys.stdout.isatty(),
        "请在交互终端审核，或使用 --preview 只读预览",
    )
    try:
        answer = input(f"核对后输入 {code} 确认，直接回车取消：")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    require(answer == code, "未确认，基准不变")
    with closing(connect(a.data_dir)) as db:
        save(db, new)
    print(f"已保存 R{new['revision']}，当前生效 {len(new['rules'])} 条。")
    return 0


def history(db, name):
    items = []
    if baseline(db, name)["revision"]:
        for row in db.execute(
            "SELECT * FROM policy_revisions WHERE project=? ORDER BY revision DESC",
            (name,),
        ):
            state = unpack(row)
            items.append(
                {
                    k: state[k]
                    for k in ("revision", "version", "operation", "changed", "reason")
                }
                | {"utc": review.timestamp(row["stamp"]), "policy_id": row["policy_id"]}
            )
    return {"schema": 1, "project": name, "action": "policy-history", "items": items}


def display(r):
    if r["action"] == "policy-history":
        if not r["items"]:
            yield "尚无规则审批记录。"
        for x in r["items"]:
            yield f"R{x['revision']}  {x['utc']}  {x['operation']}  {', '.join(x['changed'])}  {x['reason']}"
        return
    if r.get("demo"):
        yield "虚构库存演示，内存模拟，不改动真实基准。"
        yield "只插入注释 → " + "、".join(
            f"{i['id']} 移至第 {i['current_lines'][0]} 行" for i in r["comment_only"]
        )
        yield "再删除校验指令，按原规则检查漏验和相同总数的错行"
    yield f"{r['project']}  R{r['revision']}  {r['status']}"
    if r["status"] == "EMPTY":
        yield "当前没有生效规则，未评估。"
        return
    if r["status"] == "UNAVAILABLE":
        yield "入口不可用，保留原规则。未核验记录。"
    if r["status"] == "REVIEW":
        yield "入口正文有变化，原规则继续生效，请复核上下文。"
    for x in r["items"]:
        lines = ", ".join(str(n) if n else "?" for n in x["current_lines"])
        msg = {
            "REVIEW": "原文未唯一匹配，可能已改写或删除",
            "MATCH": "正文匹配",
            "SHIFTED": "仅行号移动",
            "CONTEXT": "原句仍在，其他正文有变",
            "UNAVAILABLE": "无法对比",
        }[x["status"]]
        origin = ", ".join(map(str, x["lines"]))
        yield f"{x['id']}  {x['op']}  S{x['version']} 第 {origin} 行 → {lines}  {msg}"
        if "details" in x:
            yield from describe(x["details"])
        if "result" in x:
            yield f"  推演 {x['result']}  {x['reason']}"
            for field, label in [("missing", "缺少"), ("extra", "多出")]:
                for d in x.get(field, []):
                    keys = " / ".join(f"{k}={v}" for k, v in d["key"].items())
                    yield f"  {label} {keys} × {d['count']}"
    if "verdict" in r and r["status"] != "UNAVAILABLE":
        source = {
            "simulation": "虚构数据",
            "operator_confirmed": "用户已确认",
            "unverified": "未经核实",
        }[r["source"]]
        yield f"判定 {r['verdict']}  按记录推演 {r['inferred']}  来源 {source}"
        if r["source"] == "unverified":
            yield "记录来源未经核实，不能据此放行。"


def cli(a, safe):
    if a.command in ("approve", "retire"):
        return edit(a, safe)
    if a.command == "demo":
        result = demo_run()
    else:
        with closing(review.open_existing(a.data_dir)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            project(db, a.name)
            if a.command == "history":
                result = history(db, a.name)
            else:
                state, result = inspect(db, a.name, a.revision, a.at)
                if a.command == "template":
                    print(
                        json.dumps(
                            template(state, result, a.run_id),
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    return 0
                if a.command == "status" and a.details:
                    for item in result["items"]:
                        item["details"] = state["rules"][item["id"]]
                if a.command == "check":
                    result = check_file(
                        state, result, a.facts, confirmed=a.confirm_source
                    )
    print(
        json.dumps(result, ensure_ascii=False)
        if a.json
        else "\n".join(safe(line) for line in display(result))
    )
    if a.command == "history" or a.command == "demo":
        return 0
    if a.command == "check":
        return {"PASS": 0, "FAIL": 2}.get(result.get("verdict"), 3)
    return 0 if result["status"] == "MATCH" else 3
