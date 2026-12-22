"""Reduce Codex JSONL to structural facts. Never infer business actions from text."""

import hashlib
import json
import os
import stat
from collections import Counter
from dataclasses import dataclass, field

from ..rules import require, unique
from ..tracking.inventory import signature

LIMIT = 8 * 1024 * 1024
TOOLS = {
    "commandExecution": "command",
    "command_execution": "command",
    "mcpToolCall": "mcp",
    "mcp_tool_call": "mcp",
    "fileChange": "file_change",
    "file_change": "file_change",
}
MESSAGES = {
    "agent_message",
    "agentMessage",
    "user_message",
    "userMessage",
    "reasoning",
    "plan",
    "todo_list",
}
METHODS = {
    "turn/started",
    "turn/completed",
    "turn/failed",
    "item/started",
    "item/completed",
}
SOURCES = {"agent", "userShell", "unifiedExecStartup", "unifiedExecInteraction"}


def read_export(path):
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        require(
            stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "请指定常规 JSONL 导出文件"
        )
        before = signature(os.fstat(stream.fileno()))
        data = stream.read(LIMIT + 1)
        require(
            before == signature(os.fstat(stream.fileno())),
            "导出文件正在变化，请在写入完成后重试",
        )
    require(0 < len(data) <= LIMIT, "导出文件应非空且不超过 8 MiB")
    return data


def ref(value):
    require(
        isinstance(value, str) and value.strip() and len(value) <= 512,
        "缺少有效的事件编号",
    )
    return value


def integer(value):
    return value if type(value) is int and 0 <= value < 10**14 else None


def exit_code(item):
    require(not ("exitCode" in item and "exit_code" in item), "不能混合两种退出码字段")
    code = item.get("exitCode", item.get("exit_code"))
    return code if type(code) is int and -(2**31) <= code < 2**31 else None


def outcome(tool, item):
    status = item.get("status")
    if status in ("declined", "denied", "rejected"):
        return "DECLINED"
    if status in ("failed", "error") or item.get("error") is not None:
        return "FAILED"
    if status != "completed":
        return "UNKNOWN"
    if tool == "command":
        code = exit_code(item)
        if type(code) is not int:
            return "UNKNOWN"
        return "SUCCEEDED" if code == 0 else "FAILED"
    if tool == "mcp":
        result = item.get("result")
        if not isinstance(result, dict):
            return "UNKNOWN"
        if result.get("isError") is True or result.get("is_error") is True:
            return "FAILED"
        # The transport completion alone cannot prove the business result.
        return "RETURNED"
    return "COMPLETED"


@dataclass
class Turn:
    first: int
    start: int | None = None
    end: int | None = None
    started_at: int | None = None
    state: str = "open"
    skipped: int = 0
    messages: int = 0
    calls: dict = field(default_factory=dict)
    gaps: set = field(default_factory=set)

    def event(self, kind, row, n):
        require(not self.end, "同一任务结束后又出现事件")
        if kind == "turn/started":
            require(n == self.first and not self.start, "任务开始事件重复或乱序")
            self.start = n
            self.started_at = integer(row.get("startedAt"))
            return
        if kind.startswith("turn/"):
            self.end = n
            status = row.get("status")
            self.state = (
                "failed"
                if kind == "turn/failed"
                else status
                if status in ("completed", "failed", "interrupted")
                else "unknown"
            )
            return
        name = row.get("type")
        require(isinstance(name, str), "工具事件缺少类型")
        if name in MESSAGES:
            self.messages += 1
            return
        if name not in TOOLS:
            self.skipped += 1
            self.gaps.add("UNSUPPORTED_ITEM")
            return
        key = ref(row.get("id"))
        tool = TOOLS[name]
        source = row.get("source")
        source = source if isinstance(source, str) and source in SOURCES else "unknown"
        call = self.calls.setdefault(
            key,
            {
                "call": f"C{len(self.calls) + 1}",
                "tool": tool,
                "source": source,
                "start": None,
                "end": None,
                "outcome": "UNKNOWN",
            },
        )
        require(
            call["tool"] == tool and not call["end"], "调用编号重复、乱序或类型不一致"
        )
        require(
            source == "unknown" or call["source"] in ("unknown", source),
            "同一调用的来源冲突",
        )
        if source != "unknown":
            call["source"] = source
        if kind == "item/started":
            require(not call["start"], "重复的工具开始事件")
            call["start"] = n
        else:
            call["end"] = n
            call["outcome"] = outcome(tool, row)
            if tool == "command":
                call["exit_code"] = exit_code(row)

    def summary(self, number):
        gaps = self.gaps.copy()
        if not self.start or not self.end:
            gaps.add("TURN_BOUNDARY")
        if self.end and self.state != "completed":
            gaps.add("TURN_NOT_COMPLETED")
        if not self.calls:
            gaps.add("NO_TOOL_EVIDENCE")
        if any(not c["start"] or not c["end"] for c in self.calls.values()):
            gaps.add("UNPAIRED_CALL")
        if any(c["outcome"] == "UNKNOWN" for c in self.calls.values()):
            gaps.add("RESULT_UNKNOWN")
        return {
            "turn": f"T{number}",
            "first_line": self.first,
            "start": self.start,
            "end": self.end,
            "started_at": self.started_at,
            "state": self.state,
            "skipped": self.skipped,
            "messages_ignored": self.messages,
            "calls": len(self.calls),
            "gaps": sorted(gaps),
        }


class Reader:
    """App-server turns have explicit keys. exec JSONL requires serial boundaries."""

    def __init__(self):
        self.format = None
        self.turns = {}
        self.serial = None
        self.thread_ref = None
        self.turn_ref = None
        self.ignored = 0
        self.truncated = False

    def feed(self, row, n):
        require(
            type(row) is dict and not ("method" in row and "type" in row),
            "事件格式不明确",
        )
        if "method" in row:
            self.select("app-server")
            kind = row["method"]
            require(isinstance(kind, str), "无效的通知类型")
            if kind not in METHODS:
                self.ignored += 1
                return
            params = row.get("params")
            require(type(params) is dict, "缺少通知参数")
            is_turn = kind.startswith("turn/")
            payload = params.get("turn" if is_turn else "item")
            require(type(payload) is dict, "缺少任务或工具记录")
            key = (
                ref(params.get("threadId")),
                ref(payload.get("id") if is_turn else params.get("turnId")),
            )
            turn = self.turns.setdefault(key, Turn(n))
        else:
            self.select("exec")
            name = row.get("type")
            require(isinstance(name, str), "只支持 Codex exec 或 app-server 事件 JSONL")
            kind = name.replace(".", "/")
            if kind == "thread/started":
                require(
                    not self.serial or self.serial.end, "先前任务尚未结束，无法区分线程"
                )
                self.serial = None
                self.thread_ref = ref(row["thread_id"]) if "thread_id" in row else None
                self.turn_ref = None
                return
            if kind not in METHODS:
                self.ignored += 1
                if kind == "error" and self.serial:
                    self.serial.gaps.add("CLIENT_ERROR")
                return
            if kind == "turn/started":
                require(
                    not self.serial or self.serial.end,
                    "并行或截断的 exec 任务，不能合并",
                )
            if kind == "turn/started" or self.serial is None:
                self.serial = Turn(n)
                self.turn_ref = None
                self.turns[n] = self.serial
            if "thread_id" in row:
                thread_ref = ref(row["thread_id"])
                require(self.thread_ref in (None, thread_ref), "混合线程")
                self.thread_ref = thread_ref
            if "turn_id" in row:
                turn_ref = ref(row["turn_id"])
                require(self.turn_ref in (None, turn_ref), "混合任务")
                self.turn_ref = turn_ref
            turn = self.serial
            payload = (
                row.get("item")
                if kind.startswith("item/")
                else {
                    "status": row.get("status", "completed"),
                    "startedAt": row.get("started_at"),
                }
            )
            require(type(payload) is dict, "缺少工具记录")
        turn.event(kind, payload, n)
        require(len(self.turns) <= 500, "一次最多导入 500 个任务")

    def select(self, kind):
        require(self.format in (None, kind), "禁止混用两种事件格式")
        self.format = kind

    def parse(self, data):
        require(
            data.count(b"\n") <= 20000 and data.count(b"\r") <= 20000,
            "一次最多导入 20000 行",
        )
        lines = data.splitlines()
        require(0 < len(lines) <= 20000, "一次最多导入 20000 行")
        for n, line in enumerate(lines, 1):
            try:
                self.feed(json.loads(line.decode("utf-8"), object_pairs_hook=unique), n)
            except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
                if self.turns and n == len(lines) and not data.endswith(b"\n"):
                    self.truncated = True
                    break
                raise ValueError(f"第 {n} 行 JSON 无效，未完成检查") from None
            except ValueError as exc:
                raise ValueError(f"第 {n} 行事件无效，请检查格式、顺序或编号") from exc
        require(self.turns, "没有可识别的 Codex 任务或工具事件")


def inspect_export(path, *, turn=None, input_id=None):
    data = read_export(path)
    sha = hashlib.sha256(data).hexdigest()
    require(input_id is None or input_id == sha, "导出内容已变化，请重新列出任务")
    reader = Reader()
    reader.parse(data)
    choices = {f"T{i}": task for i, task in enumerate(reader.turns.values(), 1)}
    summaries = [t.summary(i) for i, t in enumerate(choices.values(), 1)]
    if reader.truncated:
        for s in summaries:
            s["gaps"].append("TRUNCATED_JSON")
    report = {
        "schema": 1,
        "action": "trace",
        "adapter": "codex-v1",
        "client": "codex",
        "client_version": None,
        "format": reader.format,
        "source": "manual_import",
        "input_id": sha,
        "ignored_events": reader.ignored,
        "skill_digest": None,
        "policy_digest": None,
        "verdict": "UNKNOWN",
        "coverage": "UNVERIFIED",
        "turn_count": len(choices),
    }
    if len(choices) > 1 and turn is None:
        report.update(status="SELECT_TURN", items=summaries)
    else:
        key = turn if turn is not None else "T1"
        require(key in choices, "未找到所选任务")
        require(
            turn is None or input_id == sha,
            "指定任务须附上首次列出的 --input-id",
        )
        t = choices[key]
        summary = summaries[int(key[1:]) - 1]
        items = list(t.calls.values())
        codes = Counter(c["outcome"] for c in items)
        commands = [c for c in items if c["tool"] == "command"]
        failed = [c["end"] for c in commands if c["outcome"] == "FAILED"]
        rule = (
            "FAIL"
            if failed
            else "UNKNOWN"
            if summary["gaps"]
            or not commands
            or any(c["outcome"] != "SUCCEEDED" for c in commands)
            else "PASS"
        )
        report.update(
            status="INSPECTED",
            selected=summary,
            items=items,
            counts=dict(codes),
            observations=[
                {
                    "rule": "E01",
                    "result": rule,
                    "lines": (failed or [c["end"] or c["start"] for c in commands])[
                        :100
                    ],
                    "lines_truncated": len(failed or commands) > 100,
                },
                {
                    "rule": "V01",
                    "result": "UNKNOWN",
                    "reason": "NO_INDEPENDENT_RECEIPTS",
                },
            ],
        )
    report["count"] = len(report["items"])
    report["report_id"] = hashlib.sha256(
        json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return report
