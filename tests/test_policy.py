import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agentguard.policy import baseline, inspect, prepare, retirement, save
from agentguard.policy.evidence import demo_run, evaluate, template
from agentguard.rules import load_draft
from agentguard.scanner import scan
from agentguard.store import connect, manifest, project
from agentguard.tracking.inventory import digest
from agentguard.tracking.snapshots import record

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "docs/examples"
DRAFT = EX / "inventory-draft.json"
NAME = "inventory"


class PolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve() / "data"
        self.root = Path(tmp.name).resolve() / NAME
        shutil.copytree(EX / NAME, self.root)
        self.file = self.root / "SKILL.md"
        self.original = self.file.read_text()
        self.draft = load_draft(DRAFT)
        self.db = connect(self.base)
        self.addCleanup(self.db.close)
        self.db.execute(
            "INSERT INTO projects(name,root,quiet,quota,excludes) VALUES(?,?,30,1048576,'[]')",
            (NAME, str(self.root)),
        )
        record(self.db, NAME, "initial", now=10)

    def run_cli(self, *args, code=0, host=False):
        exe = (
            [ROOT / "skills/agentguard/scripts/invoke.py"]
            if host
            else ["-m", "agentguard.cli", "policy"]
        )
        proc = subprocess.run(
            [sys.executable, "-I", *exe, *args],
            env={**os.environ, "AGENTGUARD_HOME": str(self.base)},
            cwd=self.root.parent,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        self.assertEqual(proc.returncode, code, proc.stderr)
        return proc.stdout if code != 1 else proc.stderr

    def approve(self):
        save(self.db, prepare(self.db, NAME, self.draft, ["W02"]))

    def test_empty_legacy_and_no_implicit_approval(self):
        self.db.execute("DROP TABLE policy_revisions")
        data = self.base / "index.sqlite3"
        before = data.read_bytes()
        self.assertEqual(
            json.loads(self.run_cli("status", NAME, "--json", code=3))["status"],
            "EMPTY",
        )
        args = ("approve", NAME, "--draft", DRAFT, "--rule", "W02")
        self.assertIn("预览", self.run_cli(*args, "--preview"))
        self.assertIn("交互", self.run_cli(*args, code=1))
        skipped = json.loads(
            self.run_cli(
                "check", NAME, "--facts", self.root.parent / "none", "--json", code=3
            )
        )
        self.assertEqual(
            (skipped["source"], skipped["verdict"]), ("not_evaluated", "UNKNOWN")
        )
        self.assertEqual(before, data.read_bytes())
        self.assertEqual(
            json.loads(self.run_cli("policy", NAME, host=True))["status"], "EMPTY"
        )

    def test_unresolved_or_incomplete(self):
        for keys in (["W03"], ["W02", "W03"], [], ["BAD"], ["W02", "W02"]):
            with self.assertRaises(ValueError):
                prepare(self.db, NAME, self.draft, keys)
        for examples in (
            [],
            self.draft["examples"][:1],
            [self.draft["examples"][0] | {"expected": "FAIL"}],
        ):
            with self.assertRaises(ValueError):
                prepare(self.db, NAME, self.draft | {"examples": examples}, ["W02"])
        inside = self.root / "draft.json"
        shutil.copyfile(DRAFT, inside)
        self.assertIn(
            "目录外",
            self.run_cli(
                "approve", NAME, "--draft", inside, "--rule", "W02", "--preview", code=1
            ),
        )
        self.assertEqual(baseline(self.db, NAME)["revision"], 0)

    def test_a05(self):
        self.file.write_text("交付前必须先校验再交付。\n" + self.original)
        record(self.db, NAME, "manual")
        v = {"kind": "validate", "subject": "V1", "ok": True}
        p = {"kind": "publish", "subject": "V1"}
        draft = {
            "schema": "draft-v1",
            "input_id": digest(self.file.read_bytes()),
            "rules": [
                {
                    "id": "W01",
                    "lines": [1],
                    "when": "交付时",
                    "require": "先校验",
                    "exceptions": "同一版本",
                    "evidence": "回执",
                    "question": "",
                    "check": {
                        "op": "before",
                        "prior": "validate",
                        "trigger": "publish",
                    },
                }
            ],
            "examples": [
                {
                    "rule": "W01",
                    "facts": {"complete": True, "events": seq},
                    "expected": exp,
                }
                for seq, exp in [([v, p], "PASS"), ([p], "FAIL")]
            ],
        }
        save(self.db, prepare(self.db, NAME, draft, ["W01"]))
        initial = scan(self.root)["items"]
        self.file.write_text("<!-- 说明 -->\n" + self.file.read_text())
        _, shift = inspect(self.db, NAME)
        self.assertEqual(scan(self.root)["items"], initial)
        self.assertEqual(shift["items"][0]["status"], "SHIFTED")
        self.assertEqual(shift["items"][0]["current_lines"], [2])
        self.file.write_text(self.original)
        state, change = inspect(self.db, NAME)
        self.assertEqual(change["items"][0]["status"], "REVIEW")
        self.assertEqual(shift["policy_id"], change["policy_id"])
        doc = template(state, change, "run")
        doc["facts"]["W01"] = {"complete": True, "events": [p]}
        self.assertEqual(
            evaluate(state, change, doc, confirmed=True)["verdict"], "FAIL"
        )
        doc["facts"]["W01"]["events"] = [v, p]
        self.assertEqual(
            evaluate(state, change, doc, confirmed=True)["verdict"], "UNKNOWN"
        )
        self.assertEqual(inspect(self.db, NAME, at=2)[1]["status"], "MATCH")

    def test_a06_cli_and_redaction(self):
        self.approve()
        doc = json.loads(self.run_cli("template", NAME, "--run-id", "SecretRun"))
        path = self.root.parent / "facts.json"
        path.write_text(json.dumps(doc))
        cmd = ("check", NAME, "--facts", path, "--json")
        self.assertEqual(
            json.loads(self.run_cli(*cmd, "--confirm-source", code=3))["inferred"],
            "UNKNOWN",
        )
        doc["facts"]["W02"] = self.draft["examples"][1]["facts"]
        path.write_text(json.dumps(doc))
        report = json.loads(self.run_cli(*cmd, code=3))
        self.assertEqual((report["inferred"], report["verdict"]), ("FAIL", "UNKNOWN"))
        self.assertEqual(
            report["items"][0]["missing"],
            [{"key": {"item": "X", "store": "A"}, "count": 1}],
        )
        self.assertEqual(
            report["items"][0]["extra"],
            [{"key": {"item": "X", "store": "B"}, "count": 1}],
        )
        self.assertEqual(
            json.loads(self.run_cli(*cmd, "--confirm-source", code=2))["verdict"],
            "FAIL",
        )
        host = self.run_cli("policy", NAME, "--facts", path, host=True)
        self.assertNotIn("SecretRun", host)
        self.assertNotIn("store", host)
        self.assertEqual(json.loads(host)["verdict"], "UNKNOWN")
        doc["facts"]["W02"] = self.draft["examples"][0]["facts"]
        path.write_text(json.dumps(doc))
        self.assertEqual(
            json.loads(self.run_cli(*cmd, "--confirm-source"))["verdict"], "PASS"
        )

    def test_merge_update_retire_and_revision_selection(self):
        self.approve()
        old = baseline(self.db, NAME)
        self.draft["rules"][1]["question"] = ""
        save(self.db, prepare(self.db, NAME, self.draft, ["W03"]))
        r2 = baseline(self.db, NAME)
        self.assertEqual(r2["rules"]["W02"], old["rules"]["W02"])
        self.draft["rules"][0]["require"] = "更新"
        save(self.db, prepare(self.db, NAME, self.draft, ["W02"]))
        r3 = baseline(self.db, NAME)
        self.assertEqual(r3["rules"]["W03"], r2["rules"]["W03"])
        self.assertNotEqual(r3["rules"]["W02"], old["rules"]["W02"])
        self.assertEqual(baseline(self.db, NAME, 1), old)
        with self.assertRaises(ValueError):
            retirement(r3, "W03", " ")
        save(self.db, retirement(r3, "W03", "已合并"))
        self.assertEqual(list(baseline(self.db, NAME)["rules"]), ["W02"])
        self.assertEqual(
            len(json.loads(self.run_cli("history", NAME, "--json"))["items"]), 4
        )
        self.assertEqual(
            json.loads(
                self.run_cli("status", NAME, "--revision", "R2", "--at", "S1", "--json")
            )["revision"],
            2,
        )
        self.assertIsNone(project(self.db, NAME)["baseline"])

    def test_approval_races_and_stale_draft(self):
        proposed = prepare(self.db, NAME, self.draft, ["W02"])
        self.file.write_text(self.original + "change")
        with self.assertRaises(ValueError):
            save(self.db, proposed)
        with self.assertRaises(ValueError):
            self.approve()
        record(self.db, NAME, "manual")
        with self.assertRaises(ValueError):
            self.approve()
        self.file.write_text(self.original)
        record(self.db, NAME, "manual")
        with self.assertRaises(ValueError):
            save(self.db, proposed)
        proposed = prepare(self.db, NAME, self.draft, ["W02"])
        self.approve()
        with self.assertRaises(ValueError):
            save(self.db, proposed)

    def test_binding_and_partial_evidence(self):
        self.approve()
        state, report = inspect(self.db, NAME)
        doc = template(state, report, "test")
        for patch in [
            {"project": "x"},
            {"policy_id": "0"},
            {"input_id": "0"},
            {"confirmed": True},
            {"facts": {"other": {}}},
        ]:
            with self.assertRaises(ValueError):
                evaluate(state, report, doc | patch)
        self.assertEqual(
            evaluate(state, report, doc | {"facts": {}}, confirmed=True)["verdict"],
            "UNKNOWN",
        )
        self.file.unlink()
        self.assertEqual(inspect(self.db, NAME)[1]["status"], "UNAVAILABLE")
        self.assertEqual(inspect(self.db, NAME, at=1)[1]["status"], "MATCH")

    def test_source_expires_only_if_unprotected(self):
        self.approve()
        self.file.write_text("changed")
        record(self.db, NAME, "manual", now=100)
        self.file.write_text("new")
        record(self.db, NAME, "manual", now=200)
        # The next open batch additionally pins its start (S3), leaving S2 eligible.
        self.file.write_text("latest")
        record(self.db, NAME, "manual", now=40 * 86400)
        self.assertIn("SKILL.md", manifest(self.db, NAME, 1))
        self.assertEqual(inspect(self.db, NAME)[1]["status"], "REVIEW")
        with self.assertRaises(ValueError):
            manifest(self.db, NAME, 2)

    def test_context_cannot_silently_disappear(self):
        self.approve()
        for replacement in [
            self.original + self.original,
            "---\nname: test\n---\n" + self.original,
            self.original + "\n```txt\nchanged\n```",
        ]:
            self.file.write_text(replacement)
            self.assertEqual(inspect(self.db, NAME)[1]["status"], "REVIEW")
        self.db.execute("UPDATE policy_revisions SET payload='{}'")
        with self.assertRaises(ValueError):
            baseline(self.db, NAME)

    def test_demo_and_read_only_boundary(self):
        before = (self.base / "index.sqlite3").read_bytes()
        host = json.loads(self.run_cli("policy", "--demo", host=True))
        self.assertEqual(host, demo_run())
        self.assertEqual(host, json.loads(self.run_cli("demo", "--json")))
        self.assertTrue(host["demo"])
        self.run_cli("policy", NAME, "--confirm-source", host=True, code=2)
        self.run_cli("policy", NAME, "--text", host=True, code=1)
        self.run_cli("approve", NAME, host=True, code=2)
        self.assertEqual(before, (self.base / "index.sqlite3").read_bytes())
