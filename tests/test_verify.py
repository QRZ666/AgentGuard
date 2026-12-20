import csv
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agentguard.verifier import fixture, replay

ROOT = Path(__file__).resolve().parents[1]
REASONS = [
    "MATCH",
    "MISMATCH",
    "NO_CHECK",
    "CHECK_FAILED",
    "CHECK_FAILED",
    "MATCH",
    "NO_CHECK",
    "NO_CHECK",
    "MISMATCH",
    "MATCH",
    "MATCH",
    "NO_DIGEST",
    "TRUNCATED",
    "NO_CHECK",
    "NO_DELIVERY",
    "MATCH",
    "TRUNCATED",
    "MISMATCH",
]


def encode(rows):
    return b"\n".join(json.dumps(row).encode() for row in rows)


def compile_case(case):
    events = [{"kind": "start", "snapshot": "S1"}]
    # A bar introduces a new run; only the final run is under review.
    for token in case["trace"].split("|")[-1].split():
        kind, artifact, version, status = re.fullmatch(
            r"([PV])\(([AB])([12?])\)([+-]?)", token
        ).groups()
        event = {
            "kind": "publish" if kind == "P" else "validate",
            "artifact": artifact,
            "sha256": None if version == "?" else version * 64,
        }
        if kind == "V":
            event["status"] = "pass" if status == "+" else "fail"
        events.append(event)
    if case["complete"] == "yes":
        events.append({"kind": "end"})
    return encode([dict(e, run_id="test", seq=i) for i, e in enumerate(events, 1)])


class VerificationTests(unittest.TestCase):
    def test_contract(self):
        with (ROOT / "docs/acceptance.csv").open() as stream:
            cases = list(csv.DictReader(stream))
        self.assertEqual(len(cases), 18)
        for c in cases:
            with self.subTest(id=c["id"]):
                data = compile_case(c)
                report = replay(data, confirmed=True)
                self.assertEqual(report["verdict"], c["expected"])
                self.assertIn(
                    REASONS[int(c["id"]) - 1], [i["reason"] for i in report["items"]]
                )
                self.assertEqual(report, replay(data, confirmed=True))

    def test_no_self_approval(self):
        r = replay(fixture("ok"))
        self.assertEqual((r["inferred"], r["verdict"]), ("PASS", "UNKNOWN"))
        rows = [json.loads(line) for line in fixture("ok").splitlines()]
        rows[0]["trusted"] = True
        with self.assertRaises(ValueError):
            replay(encode(rows))

    def test_bad_records(self):
        for key, value in [
            ("seq", 1),
            ("seq", True),
            ("run_id", "another"),
            ("kind", "claim"),
            ("sha256", "wrong"),
        ]:
            rows = [json.loads(line) for line in fixture("ok").splitlines()]
            rows[1][key] = value
            with self.assertRaises(ValueError):
                replay(encode(rows), confirmed=True)

    def test_gaps_and_partial(self):
        rows = [json.loads(line) for line in fixture("ok").splitlines()]
        del rows[1]
        self.assertEqual(replay(encode(rows), confirmed=True)["verdict"], "UNKNOWN")
        self.assertEqual(
            replay(fixture("partial"), confirmed=True)["verdict"], "UNKNOWN"
        )

    def test_earlier_failure_not_erased(self):
        rows = [json.loads(line) for line in fixture("changed").splitlines()]
        rows.insert(3, dict(rows[1], sha256=rows[2]["sha256"], seq=4))
        rows.insert(4, dict(rows[2], seq=5))
        rows[-1]["seq"] = 6
        r = replay(encode(rows), confirmed=True)
        self.assertEqual(r["verdict"], "FAIL")
        self.assertEqual([i["result"] for i in r["items"]], ["FAIL", "PASS", "PASS"])

    def test_cli_and_skill(self):
        with tempfile.TemporaryDirectory() as d:

            def invoke(*args, code=0):
                result = subprocess.run(
                    [sys.executable, "-I", *args],
                    cwd=d,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=6,
                )
                self.assertEqual(result.returncode, code, result.stderr)
                return json.loads(result.stdout)

            script = ROOT / "skills/agentguard/scripts/invoke.py"
            cli = ["-m", "agentguard.cli", "verify", "--json"]
            for case, verdict, code in [
                ("ok", "PASS", 0),
                ("changed", "FAIL", 2),
                ("skipped", "FAIL", 2),
                ("partial", "UNKNOWN", 3),
            ]:
                report = invoke(*cli, "--demo", case, code=code)
                self.assertEqual(report["verdict"], verdict)
                via = invoke(script, "verify", "--demo", case)
                self.assertFalse(via.pop("more"))
                self.assertEqual(report, via)
            f = Path(d) / "run.jsonl"
            f.write_bytes(fixture("ok"))
            self.assertEqual(invoke(script, "verify", f)["verdict"], "UNKNOWN")
            self.assertEqual(invoke(*cli, f, code=3)["verdict"], "UNKNOWN")
            self.assertEqual(invoke(*cli, f, "--confirm-source")["verdict"], "PASS")
