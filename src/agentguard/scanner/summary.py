"""Prioritize review without removing evidence or changing policy by directory."""

from collections import Counter

GAPS = {"SKIP", "LIMIT", "PARSE", "UNSUPPORTED"}
FOCUS = {"REF", "ENTRY", "NET", "PROC", "MODE"} | GAPS


def group(item):
    folder = item["file"].partition("/")[0]
    return folder if folder in {"_legacy", "docs"} else "main"


def key(item):
    category = group(item)
    priority = {"ENTRY": 0, "REF": 1, "PARSE": 2, "UNSUPPORTED": 3, "NET": 4, "PROC": 5}
    return (
        category != "main",
        priority.get(item["rule"], 6 if item["rule"] in FOCUS else 7),
        item["file"],
        item["line"] or 0,
    )


def location(item):
    return item["file"] + (f":{item['line']}" if item["line"] else "")


def summary(items):
    groups = {
        name: Counter(f["rule"] for f in items if group(f) == name)
        for name in ("main", "_legacy", "docs")
    }
    primary = [f for f in items if group(f) == "main"]
    lines = []
    for code, label, question in (
        ({"ENTRY", "REF"}, "文档引用", "核对引用路径和打包清单"),
        (GAPS, "分析缺口", "这些文件尚未完整检查"),
        ({"NET"}, "网络", "是否允许联网？配置的目标是否符合预期？"),
        ({"PROC"}, "进程", "复核启动程序与参数来源"),
        ({"MODE"}, "文件模式", "确认运行时是否允许写入"),
    ):
        matches = [f for f in primary if f["rule"] in code]
        if not matches:
            continue
        lines.append(f"{label} {len(matches)}  {question}")
        for f in matches[:2]:
            lines.append("  " + location(f) + "  " + (f["api"] or f["detail"]))
        if len(matches) > 2:
            lines.append(f"  另有 {len(matches) - 2} 处，详见 --verbose")
    counts = groups["main"]
    files = [f for f in primary if f["rule"] in {"READ", "WRITE"}]
    if files:
        unresolved = sum(f["detail"] == "动态目标" for f in files)
        lines.append(
            f"文件调用  读 {counts['READ']}，写 {counts['WRITE']}，其中 {unresolved} 处目标待运行时确定"
        )
        unusual = [f for f in files if f["detail"] not in {"动态目标", "相对路径"}]
        if unusual:
            lines.append(
                f"  {len(unusual)} 处含绝对路径、主目录或父目录引用，先看 {location(unusual[0])}"
            )
    for name in ("_legacy", "docs"):
        c = groups[name]
        if c:
            lines.append(
                f"{name}/ 单列 {sum(c.values())} 条  网络 {c['NET']}，进程 {c['PROC']}，写入 {c['WRITE']}，缺口 {sum(c[k] for k in GAPS)}"
            )
    return lines


def terminal(r, verbose=False):
    yield f"AgentGuard  {r['verdict']}   {r['python_files']} 个 Python 文件，{r['count']} 条静态记录"
    yield "目录分组不代表实际执行范围。未运行脚本，无法判断是否遵规。"
    yield ""
    yield from r["summary"]
    if verbose:
        yield ""
        for f in r["items"]:
            yield f"{f['rule']:12} {location(f)}  {f['api']} {f['detail']}  {f['advice']}"
    elif r["count"]:
        yield ""
        yield "查看逐条证据加 --verbose，保存报告加 --out 新目录"
