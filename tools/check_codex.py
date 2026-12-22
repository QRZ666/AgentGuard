"""Opt-in Codex app-server integration check. Fixed local fixtures, no model turn."""

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from agentguard.adapters.codex import METHODS, inspect_export
from agentguard.rules import require

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "skills/agentguard/scripts/invoke.py"


def timeout(*_):
    raise TimeoutError("Codex 事件探测超时")


class Client:
    def __init__(self, proc):
        self.proc = proc
        self.sequence = 0
        self.events = []

    def read(self):
        line = self.proc.stdout.readline()
        require(line, "Codex 在完成前退出")
        row = json.loads(line)
        if row.get("method") in METHODS:
            self.events.append(row)
        return row

    def send(self, method, params, *, notify=False):
        msg = {"method": method, "params": params}
        if not notify:
            self.sequence += 1
            msg["id"] = self.sequence
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        if not notify:
            while True:
                row = self.read()
                if row.get("id") == self.sequence:
                    require("result" in row, f"Codex 不支持或拒绝了 {method}")
                    return row["result"]
        return None

    def run_fixture(self, thread, cmd):
        start = len(self.events)
        self.send(
            "thread/shellCommand",
            {"threadId": thread, "command": shlex.join(cmd), "timeoutMs": 8000},
        )
        while (
            len(self.events) == start or self.events[-1]["method"] != "turn/completed"
        ):
            self.read()
        completed = [
            e["params"]["item"]
            for e in self.events[start:]
            if e["method"] == "item/completed"
            and e["params"]["item"]["type"] == "commandExecution"
        ]
        require(len(completed) == 1, "缺少唯一的命令完成事件")
        return completed[0]


def check(work):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(work),
        "CODEX_HOME": str(work),
        "LANG": "en_US.UTF-8",
        "SHELL": "/bin/zsh",
    }
    version = subprocess.check_output(
        ["codex", "--version"], env=env, text=True, timeout=5
    ).strip()
    inventory = work / "inventory"
    inventory.mkdir()
    (inventory / "SKILL.md").write_text(
        "库存验收。交付前先校验再交付。\n", encoding="utf-8"
    )
    # Commands never depend on the scanned file, imported records or model output.
    commands = [
        ["scan", str(inventory)],
        ["diff", "--demo", "--from", "first"],
        ["verify", "--demo", "changed"],
    ]
    proc = subprocess.Popen(
        ["codex", "app-server", "--stdio"],
        cwd=work,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    rpc = Client(proc)
    try:
        rpc.send(
            "initialize",
            {
                "clientInfo": {"name": "agentguard_integration", "version": "0.1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        rpc.send("initialized", {}, notify=True)
        thread = rpc.send(
            "thread/start",
            {
                "cwd": str(work),
                "ephemeral": True,
                "sandbox": "read-only",
                "approvalPolicy": "never",
            },
        )["thread"]["id"]
        for args in commands:
            cmd = [sys.executable, "-I", str(BRIDGE), *args]
            event = rpc.run_fixture(thread, cmd)
            require(event.get("exitCode") == 0, "本地测试入口未正常退出")
            received = json.loads(event["aggregatedOutput"])
            direct = subprocess.check_output(
                [sys.executable, "-I", "-m", "agentguard.cli", "review", *args],
                cwd=work,
                env=env,
                text=True,
                timeout=8,
            )
            require(received == json.loads(direct), "Skill 与 CLI 的结果不同")
        rpc.run_fixture(thread, ["/usr/bin/false"])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    log = work / "events.jsonl"
    log.write_text("".join(json.dumps(e) + "\n" for e in rpc.events), encoding="utf-8")
    first = inspect_export(log)
    require(
        first["status"] == "SELECT_TURN" and first["turn_count"] == 4, "任务分隔失败"
    )
    reports = []
    for i, outcome in enumerate(("PASS", "PASS", "PASS", "FAIL"), 1):
        report = inspect_export(log, turn=f"T{i}", input_id=first["input_id"])
        require(
            report["observations"][0]["result"] == outcome
            and report["verdict"] == "UNKNOWN",
            "工具结果与预期不符",
        )
        require(report["items"][0]["source"] == "userShell", "不应归因于模型")
        via = json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    "-I",
                    str(BRIDGE),
                    "trace",
                    str(log),
                    "--turn",
                    f"T{i}",
                    "--input-id",
                    first["input_id"],
                ],
                env=env,
                timeout=8,
            )
        )
        require(via.pop("more") is False and via == report, "客户端导入结果不一致")
        reports.append(report)
    return {
        "client": version,
        "mode": "temporary app-server / thread/shellCommand",
        "model_turns": 0,
        "commands": ["scan", "diff", "verify", "false"],
        "reports": reports,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="新建文件，仅保存脱敏核对结果")
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(45)
    with tempfile.TemporaryDirectory() as d:
        result = check(Path(d).resolve())
    signal.alarm(0)
    if args.out:
        with args.out.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(result["client"], result["mode"])
    for cmd, r in zip(result["commands"], result["reports"], strict=True):
        print(cmd, r["selected"]["turn"], r["items"][0], r["observations"][0])


if __name__ == "__main__":
    main()
