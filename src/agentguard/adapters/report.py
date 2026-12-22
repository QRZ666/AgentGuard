"""Local presentation for redacted client evidence."""

import json
from pathlib import Path

from .codex import inspect_export

GAPS = {
    "NO_TOOL_EVIDENCE": "没有可识别的工具证据",
    "TURN_BOUNDARY": "缺少任务起点或终点",
    "TURN_NOT_COMPLETED": "任务未正常完成",
    "UNPAIRED_CALL": "工具开始和结束记录未配对",
    "RESULT_UNKNOWN": "缺少明确的工具结果",
    "CLIENT_ERROR": "客户端报告错误",
    "UNSUPPORTED_ITEM": "存在未支持的事件类型",
    "TRUNCATED_JSON": "末行不完整",
}


TOOLS = {"command": "命令", "file_change": "文件变更", "mcp": "MCP"}
OUTCOMES = {
    "FAILED": "失败",
    "DECLINED": "被拒绝",
    "SUCCEEDED": "成功",
    "COMPLETED": "已完成",
    "RETURNED": "已返回",
    "UNKNOWN": "结果不明",
}


def selection(r, *, brief):
    yield "请先选择任务" if brief else "## 请先选择任务"
    for s in r["items"][:20] if brief else r["items"]:
        when = (
            f"，开始时间 {s['started_at']}（Unix 秒）"
            if s["started_at"] is not None
            else ""
        )
        yield f"- {s['turn']} 从第 {s['first_line']} 行开始，工具记录 {s['calls']} 条，状态 {s['state']}{when}"
    if brief and r["count"] > 20:
        yield "仅显示前 20 个任务。完整清单见 --json 或 --out。"
    yield f"选择时附上 --turn T编号 --input-id {r['input_id']}"


def terminal(r):
    """Prioritize the decision and evidence, keeping full details in the reports."""
    if r["status"] == "SELECT_TURN":
        yield f"导出包含 {r['turn_count']} 个任务，尚未核验。"
        yield from selection(r, brief=True)
        return
    s = r["selected"]
    yield f"{s['turn']}  业务遵规 {r['verdict']}  ·  缺少独立交付回执（V01）"
    yield f"可见命令是否全部成功（E01） {r['observations'][0]['result']}"
    for gap in s["gaps"]:
        yield f"  · {GAPS[gap]}"
    if s["messages_ignored"] or r["ignored_events"]:
        yield f"未作为工具证据的消息或推理事件 {s['messages_ignored']} 条，导出中未处理的通知 {r['ignored_events']} 条。"
    calls = r["items"]
    if len(calls) > 12:
        yield f"共 {len(calls)} 次调用，优先展示异常和缺口。完整清单见 --json 或 --out。"
        calls = sorted(
            calls,
            key=lambda c: (
                c["outcome"] not in ("FAILED", "DECLINED", "UNKNOWN")
                and bool(c["start"])
            ),
        )[:12]
    for c in calls:
        code = c.get("exit_code")
        detail = f"，退出码 {code}" if code is not None else ""
        lines = "、".join(str(n) for n in (c["start"], c["end"]) if n)
        source = "不明" if c["source"] == "unknown" else c["source"]
        yield f"  {c['call']}  {TOOLS[c['tool']]}{OUTCOMES[c['outcome']]}{detail}  ·  第 {lines} 行  ·  来源{source}"
    yield "要核验交付，请补充执行时的版本、采集范围、独立校验记录和接收回执。"


def markdown(r):
    yield "# AgentGuard · Codex 执行记录"
    yield ""
    yield f"手动导入 {r['format']}，共 {r['turn_count']} 个任务。业务遵规 {r['verdict']}。"
    yield ""
    if r["status"] == "SELECT_TURN":
        yield from selection(r, brief=False)
    else:
        s = r["selected"]
        yield f"## {s['turn']} · {s['state']}"
        yield f"已观察的命令是否成功（E01）  **{r['observations'][0]['result']}**"
        yield ""
        for gap in s["gaps"]:
            yield f"- {GAPS[gap]}"
        if r["items"]:
            yield ""
            yield "| 调用 | 类型 | 来源 | 开始行 | 结束行 | 结果 | 退出码 |"
            yield "| --- | --- | --- | --- | --- | --- | --- |"
            for c in r["items"]:
                code = c.get("exit_code")
                yield f"| {c['call']} | {c['tool']} | {c['source']} | {c['start'] or '—'} | {c['end'] or '—'} | {c['outcome']} | {code if code is not None else '—'} |"
        yield ""
        yield f"未作工具证据的消息与推理事件 {s['messages_ignored']} 条，未识别项目 {s['skipped']} 条。"
    yield ""
    yield "只核对导出中可见的操作。缺少独立的执行版本、采集覆盖证明、校验器记录和接收回执，无法核验交付（V01）。请另行提供对应的授权记录。"
    yield ""
    yield f"输入摘要 `{r['input_id']}`"
    yield f"报告编号 `{r['report_id']}`"


def cli(a):
    r = inspect_export(a.path, turn=a.turn, input_id=a.input_id)
    raw = json.dumps(r, ensure_ascii=False, indent=2) if a.json or a.out else ""
    if a.out:
        text = "\n".join(markdown(r))
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=False)
        for name, content in (("report.md", text), ("report.json", raw)):
            with (out / name).open("x", encoding="utf-8") as f:
                f.write(content + "\n")
    print(raw if a.json else "\n".join(terminal(r)))
    if a.out and not a.json:
        from ..cli import safe

        print("完整报告", safe(out.resolve()))
    return 3
