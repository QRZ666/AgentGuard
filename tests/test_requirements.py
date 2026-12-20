import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agentguard.requirements import extract, report


class ExtractTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.entry = self.root / "SKILL.md"

    def test_context(self):
        self.entry.write_text("""---
description: 必须忽略
---
# 流程
1. 准备
> **必须**保留 fake-secret
~~禁止上传~~
```sh
必须跳过
```
<!--
必须忽略
-->
建议确认
""")
        a = extract(self.root)
        self.assertEqual([5, 6, 14], [i["line"] for i in a["items"]])
        self.assertEqual(a["items"][1]["step_line"], 5)
        self.assertEqual(a["items"][1]["section_line"], 4)
        self.assertEqual(a["items"][2]["signals"], ["建议"])
        self.assertNotIn("fake-secret", str(a))
        b = extract(self.root, text=True)
        self.assertIn("fake-secret", "".join(report(b, True)))
        self.assertEqual(a["input_id"], b["input_id"])
        self.entry.write_text("Do not publish. You must validate before delivery.")
        c = extract(self.root)
        self.assertNotEqual(a["input_id"], c["input_id"])
        self.assertIn("禁止", c["items"][0]["signals"])
        self.assertEqual(c["items"][0]["checks"][0]["code"], "ORDER")

    def test_branches(self):
        self.entry.write_text(
            "覆盖率检查 缺失行数/总数。>63% 不得生成报告；15%~63% 必须提示；≤15% 正常。"
        )
        found = extract(self.root)["items"][0]["checks"]
        self.assertEqual(
            [c["when"] for c in found],
            ["整体比例>63%", "整体比例15%~63%", "整体比例≤15%"],
        )

    def test_reject(self):
        self.entry.symlink_to(self.root / "other")
        (self.root / "other").write_text("禁止")
        with self.assertRaises(OSError):
            extract(self.root)
        self.entry.unlink()
        for data in [b"\xff", b"x" * 524289, b"~~~\na", b"\0"]:
            self.entry.write_bytes(data)
            with self.assertRaises(ValueError):
                extract(self.root)

    def test_read_only(self):
        self.entry.write_text("必须检查 fake-secret\n未通过不得进入\n先校验再交付")
        (self.root / "bad.py").write_text("raise Exception()")
        state = self.root / "db"

        def run(*args):
            return subprocess.run(
                [sys.executable, "-I", "-m", "agentguard.cli", *args],
                env=dict(os.environ, AGENTGUARD_HOME=str(state)),
                check=False,
                capture_output=True,
                text=True,
            )

        cli = run("extract", self.root, "--json")
        result = json.loads(cli.stdout)
        args = ["review", "extract", self.root]
        part = json.loads(run(*args, "--offset", "1", "--limit", "1").stdout)
        self.assertTrue(part["more"])
        self.assertEqual(part["items"], result["items"][1:2])
        self.assertNotIn("fake-secret", cli.stdout)
        for opt in ("--text", "--demo", "--from"):
            self.assertNotEqual(run(*args, opt).returncode, 0)
        self.assertFalse(state.exists())
