"""Offline verification of a single serial task. Never trust provenance from the input."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path

REASONS = {
    "MATCH": "最近一次成功校验的内容与交付一致",
    "NO_CHECK": "交付前没有本任务、本产物的校验记录",
    "CHECK_FAILED": "最近一次校验失败，旧的通过记录失效",
    "MISMATCH": "交付内容与最近通过校验的版本不同",
    "NO_DIGEST": "缺少校验或交付内容的摘要",
    "DELIVERED": "有接收端交付回执",
    "NO_DELIVERY": "任务结束时仍无交付回执",
    "NO_PUBLISH": "没有交付，无法应用逐次校验规则",
    "GAP": "事件序号不连续，不能据缺失记录确定违规",
    "TRUNCATED": "缺少结束标记，无法确定完整执行结果",
    "UNTRUSTED": "记录来源尚未由操作者独立确认",
}
FIELDS = {
    "start": {"snapshot"},
    "validate": {"artifact", "sha256", "status"},
    "publish": {"artifact", "sha256"},
    "end": set(),
}
ID = re.compile(r"[A-Za-z0-9_.-]{1,80}")
SHA = re.compile(r"[a-f0-9]{64}")


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("重复字段")
    return row


def parse(data):
    lines = data.splitlines()
    if not 1 <= len(lines) <= 10000:
        raise ValueError("需要 1 到 10000 行事件")
    rows = []
    for n, line in enumerate(lines, 1):
        try:
            row = json.loads(line.decode("utf-8"), object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            raise ValueError(f"第 {n} 行 JSON 无效") from None
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("kind"), str)
            or row["kind"] not in FIELDS
        ):
            raise ValueError(f"第 {n} 行事件类型无效")
        kind = row["kind"]
        allowed = FIELDS[kind] | {"run_id", "seq", "kind"}
        if (
            set(row) - allowed
            or type(row.get("seq")) is not int
            or not 1 <= row["seq"] <= 10**9
        ):
            raise ValueError(f"第 {n} 行字段或序号无效")
        for key in allowed & {"snapshot", "run_id", "artifact"}:
            if not isinstance(row.get(key), str) or not ID.fullmatch(row[key]):
                raise ValueError(f"第 {n} 行 {key} 无效，请使用非敏感编号")
        if (n == 1) != (kind == "start") or (kind == "end" and n != len(lines)):
            raise ValueError("每份文件只允许一次 start，end 只能出现在最后")
        if rows and (
            row["run_id"] != rows[0]["run_id"] or row["seq"] <= rows[-1]["seq"]
        ):
            raise ValueError("不能混合任务、重复序号或倒序")
        if kind == "validate" and row.get("status") not in ("pass", "fail"):
            raise ValueError(f"第 {n} 行缺少明确的校验结果")
        sha = row.get("sha256")
        if sha is not None and (not isinstance(sha, str) or not SHA.fullmatch(sha)):
            raise ValueError(f"第 {n} 行需要小写 SHA-256 或 null")
        rows.append(row)
    return rows


def replay(data, *, confirmed=False, demo=False):
    rows = parse(data)
    checked = {}
    items = []
    last_receipt = None
    gap = False
    ended = rows[-1]["kind"] == "end"

    def add(rule, verdict, code, *seq):
        items.append(
            {
                "rule": rule,
                "result": verdict,
                "reason": code,
                "detail": REASONS[code],
                "events": list(seq),
            }
        )

    for index, row in enumerate(rows, 1):
        seq = row["seq"]
        gap |= seq != index
        kind = row["kind"]
        if kind == "validate":
            checked[row["artifact"]] = row
        if kind != "publish":
            continue
        last_receipt = seq
        prior = checked.get(row["artifact"])
        if gap:
            add("V01", "UNKNOWN", "GAP", seq)
        elif not prior and not ended:
            add("V01", "UNKNOWN", "TRUNCATED", seq)
        elif not prior:
            add("V01", "FAIL", "NO_CHECK", seq)
        elif prior["status"] == "fail":
            add("V01", "FAIL", "CHECK_FAILED", prior["seq"], seq)
        elif not prior.get("sha256") or not row.get("sha256"):
            add("V01", "UNKNOWN", "NO_DIGEST", prior["seq"], seq)
        elif prior["sha256"] != row["sha256"]:
            add("V01", "FAIL", "MISMATCH", prior["seq"], seq)
        else:
            add("V01", "PASS", "MATCH", prior["seq"], seq)
    incomplete = "GAP" if gap else "TRUNCATED" if not ended else None
    if last_receipt:
        add("V02", "PASS", "DELIVERED", last_receipt)
    elif not incomplete:
        add("V01", "N/A", "NO_PUBLISH", rows[-1]["seq"])
        add("V02", "FAIL", "NO_DELIVERY", rows[-1]["seq"])
    else:
        add("V02", "UNKNOWN", incomplete, rows[-1]["seq"])
    if incomplete:
        add("TRACE", "UNKNOWN", incomplete, rows[-1]["seq"])
    states = {item["result"] for item in items}
    inferred = (
        "FAIL" if "FAIL" in states else "UNKNOWN" if "UNKNOWN" in states else "PASS"
    )
    if not confirmed:
        add("SOURCE", "UNKNOWN", "UNTRUSTED")
    return {
        "schema": 1,
        "action": "verify",
        "policy": "delivery-v1",
        "demo": demo,
        "run_id": rows[0]["run_id"],
        "snapshot": rows[0]["snapshot"],
        "input_id": hashlib.sha256(data).hexdigest(),
        "complete": not incomplete,
        "source": "simulation"
        if demo
        else "operator_confirmed"
        if confirmed
        else "unverified",
        "inferred": inferred,
        "verdict": inferred if confirmed else "UNKNOWN",
        "items": items,
        "count": len(items),
    }


def fixture(case):
    if case not in ("ok", "changed", "skipped", "partial"):
        raise ValueError("演示可选 ok、changed、skipped、partial")

    def digest(b):
        return hashlib.sha256(b).hexdigest()

    before = b"quantity=3"
    after = before + b"\n" if case == "changed" else before
    events = [{"kind": "start", "snapshot": "S1"}]
    if case in ("ok", "changed"):
        events.append(
            {
                "kind": "validate",
                "artifact": "report",
                "status": "pass",
                "sha256": digest(before),
            }
        )
    events.append({"kind": "publish", "artifact": "report", "sha256": digest(after)})
    if case != "partial":
        events.append({"kind": "end"})
    return b"".join(
        (json.dumps(dict(e, seq=i, run_id="demo-" + case)) + "\n").encode()
        for i, e in enumerate(events, 1)
    )


def load(path, *, demo=False, confirmed=False):
    if demo:
        return replay(fixture(path or "changed"), confirmed=True, demo=True)
    if not path:
        raise ValueError("请提供授权的 JSONL 记录或选择 --demo")
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("需要常规文件")
        data = f.read(4 * 1024**2 + 1)
    if len(data) > 4 * 1024**2:
        raise ValueError("记录超过 4 MiB")
    return replay(data, confirmed=confirmed)


def markdown(r):
    yield "# AgentGuard 交付流程核验"
    yield ""
    yield f"任务 `{r['run_id']}`，快照 `{r['snapshot']}`，规则 `{r['policy']}`"
    yield ""
    yield f"**最终判定 {r['verdict']}**　仅按提供记录推演 {r['inferred']}"
    yield ""
    yield {
        "simulation": "内存模拟样例，不代表实际 AI 表现。",
        "operator_confirmed": "操作者已声明确认记录来源和采集范围。",
        "unverified": "来源未核实，逐项推演不能用于放行。",
    }[r["source"]]
    yield ""
    yield "仅覆盖发布前校验和交付回执，未检查报告业务正确性或其他指令。"
    yield ""
    for item in r["items"]:
        refs = "、".join("#" + str(n) for n in item["events"]) or "无独立证据"
        yield f"- {item['rule']} {item['result']} `{item['reason']}` {item['detail']}（{refs}）"
    yield ""
    yield "输入摘要：" + r["input_id"]


def cli(a):
    result = load(a.trace, demo=a.demo, confirmed=a.confirm_source)
    text = "\n".join(markdown(result))
    raw = json.dumps(result, ensure_ascii=False, indent=2)
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=False)
        for filename, content in [("report.md", text), ("report.json", raw)]:
            with (out / filename).open("x", encoding="utf-8") as f:
                f.write(content + "\n")
    print(raw if a.json else text)
    return {"PASS": 0, "FAIL": 2, "UNKNOWN": 3}[result["verdict"]]
