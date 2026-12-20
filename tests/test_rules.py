import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agentguard.rules import context, load_draft, validate
from agentguard.verifier import fixture, replay

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "docs/examples/inventory"
DRAFT = SAMPLE.parent / "inventory-draft.json"


class RulesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.entry = self.work / "SKILL.md"
        self.entry.write_text("# 测试\n\n超过 50% 应暂停\nsecret\n~~~\n必须忽略\n~~~")
        self.d = load_draft(DRAFT)
        self.d["input_id"] = context(self.work, "3")["input_id"]

    def command(self, *args, code=0, data=None):
        out = subprocess.run(
            [sys.executable, "-I", *args],
            cwd=self.work,
            env=dict(os.environ, AGENTGUARD_HOME=str(self.work / "db")),
            input=data,
            text=True,
            capture_output=True,
            check=False,
            timeout=8,
        )
        self.assertEqual(out.returncode, code, out.stderr)
        return out.stdout

    def test_context_and_pinning(self):
        self.assertNotIn("secret", str(context(self.work, "3,4")))
        for arg in ["", "2", "3,3", "6", "0", "99", "3-4"]:
            with self.assertRaises(ValueError):
                context(self.work, arg)
        host = (
            ROOT / "skills/agentguard/scripts/invoke.py",
            "rules",
            self.work,
            "--lines",
            "3",
            "--text",
        )
        self.command(*host, code=1)
        self.command(*host, "--input-id", "x", code=1)
        got = self.command(*host, "--input-id", self.d["input_id"])
        self.assertIn("超过", got)
        self.assertNotIn("secret", got)
        self.entry.write_text(self.entry.read_text() + "\n!")
        with self.assertRaisesRegex(ValueError, "版本"):
            validate(self.work, self.d)

    def test_isolation_and_parity(self):
        baseline = replay(fixture("changed"))
        raw = DRAFT.read_text()
        script = ROOT / "skills/agentguard/scripts/invoke.py"
        host = json.loads(
            self.command(script, "rules", SAMPLE, "--draft", "-", data=raw)
        )
        cli = ("-m", "agentguard.cli", "rules", SAMPLE, "--draft", DRAFT)
        report = self.work / "report"
        o = json.loads(self.command(*cli, "--json", "--out", report))
        self.assertEqual(o, host)
        self.assertFalse(o["approved"])
        self.assertEqual(o["status"], "DRAFT")
        self.assertEqual(o["mismatches"], 0)
        self.assertIn("缺少 1 行，多出 1 行", (report / "report.md").read_text())
        self.assertEqual(load_draft(report / "draft.json"), load_draft(DRAFT))
        self.command(*cli, "--out", report, code=1)
        self.command(*cli, "--out", SAMPLE / "bad", code=1)
        self.assertEqual(replay(fixture("changed")), baseline)
        self.assertFalse((self.work / "db").exists())

    def test_invalid(self):
        for patch in [
            {"approved": True},
            {"check": {"op": "shell"}},
            {"check": {"op": "manual", "code": "x"}},
            {"question": "未确认"},
            {"lines": [True]},
            {"lines": [2]},
            {"lines": [6]},
            {"id": "W03"},
            {"when": "\n"},
        ]:
            bad = self.d | {"rules": [self.d["rules"][0] | patch, self.d["rules"][1]]}
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                validate(self.work, bad)
        self.command(
            "-m",
            "agentguard.cli",
            "rules",
            self.work,
            "--draft",
            "-",
            data='{"a":1,"a":2}',
            code=1,
        )

    def test_mismatch(self):
        self.d["examples"][0]["expected"] = "FAIL"
        result = json.loads(
            self.command(
                "-m",
                "agentguard.cli",
                "rules",
                self.work,
                "--draft",
                "-",
                "--json",
                data=json.dumps(self.d),
                code=3,
            )
        )
        self.assertEqual(result["mismatches"], 1)
        self.assertEqual(result["missing_positive_or_negative"], ["W02"])

    def simulate(self, check, samples):
        self.d["rules"][0]["check"] = check
        self.d["examples"] = [
            {"rule": "W02", "facts": {"complete": True, **facts}, "expected": expected}
            for facts, expected in samples
        ]
        result = validate(self.work, self.d)
        self.assertEqual(result["mismatches"], 0, result["simulations"])

    def test_rate(self):
        check = {
            "op": "rate",
            "gt": 50,
            "field": "paused",
            "expect": True,
            "scope": "batch",
        }
        good = {"scope": "batch", "count": 6, "total": 10, "observed": {"paused": True}}
        self.simulate(
            check,
            [
                (good, "PASS"),
                (good | {"observed": {"paused": False}}, "FAIL"),
                (good | {"count": 5}, "N/A"),
                (good | {"count": 0, "total": 0}, "UNKNOWN"),
                (good | {"scope": "case"}, "UNKNOWN"),
                (good | {"observed": {}}, "UNKNOWN"),
            ],
        )
        for gt in (True, 49):
            with self.assertRaises(ValueError):
                self.simulate(check | {"gt": gt}, [])
        with self.assertRaises(ValueError):
            self.simulate(check, [(good | {"count": True}, "FAIL")])

    def test_order(self):
        check = {"op": "before", "prior": "validate", "trigger": "render"}
        v = {"kind": "validate", "subject": "V1", "ok": True}
        r = {"kind": "render", "subject": "V1"}
        cases = [
            ([v, r], "PASS"),
            ([r, v, r], "FAIL"),
            ([v, v | {"ok": False}, r], "FAIL"),
            ([v | {"ok": None}, r], "UNKNOWN"),
            ([v, r | {"subject": "V2"}], "FAIL"),
            ([v], "N/A"),
        ]
        self.simulate(
            check,
            [({"events": events}, expected) for events, expected in cases]
            + [({"complete": False}, "UNKNOWN")],
        )
