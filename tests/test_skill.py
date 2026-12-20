import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SkillTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.data = self.work / "state"
        self.env = dict(
            os.environ,
            AGENTGUARD_HOME=str(self.data),
            CODEX_HOME=str(self.work / "codex"),
        )
        self.script = self.work / "codex/skills/agentguard/scripts/invoke.py"
        self.execute(ROOT / "tools/install_skill.py")

    def execute(self, *args, fail=False):
        proc = subprocess.run(
            [sys.executable, "-I", *args],
            env=self.env,
            cwd=self.work,
            text=True,
            capture_output=True,
            timeout=8,
            check=False,
        )
        self.assertEqual(proc.returncode != 0, fail, proc.stderr)
        return proc.stdout

    def ask(self, *args):
        return json.loads(self.execute(self.script, *args))

    def test_demo_no_storage(self):
        self.assertEqual(self.ask("diff", "--demo", "--from", "first")["count"], 0)
        self.assertIn("数量为 4", self.ask("diff", "--demo", "--text")["text"])
        self.assertFalse(self.data.exists())

    def test_refuse_missing_and_writes(self):
        self.execute(self.script, "history", "missing", fail=True)
        for command in ("daemon", "track", "baseline", "untrack", "snapshot", "quota"):
            self.execute(self.script, command, "x", fail=True)
        self.execute(ROOT / "tools/install_skill.py", fail=True)
        self.assertFalse(self.data.exists())

    def test_core_parity(self):
        target = self.work / "test name"
        target.mkdir()
        f = target / "SKILL.md"
        f.write_text("fake-secret 1")
        cli = ("-m", "agentguard.cli")
        self.execute(*cli, "track", target, "--yes")
        self.execute(self.script, "diff", target.name, fail=True)
        self.execute(self.script, "diff", target.name, "--from", "baseline", fail=True)
        self.execute(*cli, "baseline", "set", target.name, "1", "--yes")
        f.write_text("fake-secret 2")
        self.execute(*cli, "snapshot", target.name)
        db = self.data / "index.sqlite3"
        original = db.read_bytes()
        for action in ["history", "diff", "status", "batches"]:
            got = self.ask(action, target.name)
            self.assertEqual(
                got, json.loads(self.execute(*cli, "review", action, target.name))
            )
            self.assertNotIn("fake-secret", str(got))
        self.assertEqual(
            self.ask("diff", target.name, "--from", "baseline")["changes"],
            {"SKILL.md": "修改"},
        )
        self.assertIn("fake-secret 2", self.ask("diff", target.name, "--text")["text"])
        self.assertEqual(self.ask("history", target.name, "--limit", "1")["more"], True)
        self.assertEqual(db.read_bytes(), original)
