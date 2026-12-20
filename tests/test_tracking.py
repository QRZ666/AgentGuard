import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


class TrackingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.data = self.home / "state"
        self.root = self.home / "inventory"
        shutil.copytree(Path(__file__).parent / "fixtures/inventory", self.root)
        self.file = self.root / "SKILL.md"
        self.original = self.file.read_text()

    def cli(self, *args, ok=True):
        result = subprocess.run(
            [sys.executable, "-m", "agentguard.cli", "--data-dir", self.data, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=12,
        )
        self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
        return result.stdout if ok else result.stderr

    def track(self, *extra):
        self.cli("track", self.root, "--yes", *extra)

    def history(self):
        return json.loads(self.cli("history", "inventory", "--json"))

    def change(self, value):
        self.file.write_text(self.original.replace("3", value))

    def test_history(self):
        self.track()
        self.track()
        self.change("4")
        self.cli("snapshot", "inventory")
        self.cli("snapshot", "inventory")
        self.change("3")
        self.cli("snapshot", "inventory")
        self.assertEqual([s["id"] for s in self.history()], [1, 2, 3])
        diff = self.cli("diff", "--project", "inventory", "--from", "S1", "--to", "S2")
        self.assertIn("-库存数量为 3", diff)
        self.assertIn("+库存数量为 4", diff)
        self.assertEqual(self.file.read_text(), self.original)

    def test_exclusions(self):
        self.track()
        secret = b"FAKE-DO-NOT-STORE"
        for n in (".env", ".env.local", "secret.pem", "edit.tmp", ".DS_Store"):
            (self.root / n).write_bytes(secret)
        other = self.home / "out"
        other.write_bytes(secret)
        (self.root / "link").symlink_to(other)
        (self.root / "outside").symlink_to(self.home)
        self.file.touch()
        self.cli("snapshot", "inventory")
        self.assertEqual(len(self.history()), 1)
        for f in self.data.rglob("*"):
            if f.is_file():
                self.assertNotIn(secret, f.read_bytes())

    def test_batch_clock(self):
        from agentguard.store import connect
        from agentguard.tracking.snapshots import record, seal_due

        self.track()
        db = connect(self.data)
        self.addCleanup(db.close)
        for n, t in [("4", 10), ("3", 30)]:
            self.change(n)
            record(db, "inventory", "watch", now=t)
        seal_due(db, 59)
        self.assertEqual(
            db.execute("select count(*) from batches where closed is null").fetchone()[
                0
            ],
            1,
        )
        seal_due(db, 60)
        batch = db.execute("select * from batches").fetchone()
        self.assertEqual((batch["start"], batch["end"], batch["closed"]), (1, 3, 60))

    def test_auto(self):
        self.track()
        self.cli("daemon", "start")
        self.addCleanup(self.cli, "daemon", "stop")
        self.change("4")
        self.wait_for(2)
        tmp = self.root / "editor.tmp"
        tmp.write_text(self.original)
        tmp.replace(self.file)
        self.wait_for(3)
        self.cli("daemon", "stop")
        self.change("5")
        self.change("6")
        self.cli("daemon", "start")
        self.wait_for(4)
        self.assertIn("缺口", self.cli("status", "inventory"))

    def wait_for(self, n):
        for _ in range(25):
            time.sleep(0.15)
            if len(self.history()) == n:
                return
        self.fail(str(self.history()))

    def test_moves(self):
        self.track()
        self.cli("daemon", "start")
        self.addCleanup(self.cli, "daemon", "stop")
        x = self.root / "add.txt"
        x.write_text("one")
        self.wait_for(2)
        x = x.rename(self.root / "move.txt")
        self.wait_for(3)
        x.unlink()
        self.wait_for(4)
        self.assertIn(
            "无差异",
            self.cli("diff", "--project", "inventory", "--from", "1", "--to", "4"),
        )
        change = self.cli("diff", "--project", "inventory", "--from", "2", "--to", "3")
        self.assertIn("新增 move.txt", change)
        self.assertIn("删除 add.txt", change)

    def test_baseline(self):
        self.track()
        self.cli("baseline", "set", "inventory", "S1", "--yes")
        self.change("4")
        self.cli("snapshot", "inventory")
        self.assertIn(
            "S1 → S2", self.cli("diff", "--project", "inventory", "--baseline")
        )
        self.assertIn(
            "S2 → S1",
            self.cli("diff", "--project", "inventory", "--from", "2", "--to", "1"),
        )

    def test_quota(self):
        self.track("--quota-mib", "1")
        self.cli("baseline", "set", "inventory", "1", "--yes")
        payload = self.root / "blob"
        payload.write_bytes(b"x" * 600000)
        self.cli("snapshot", "inventory")
        payload.write_bytes(b"y" * 600000)
        self.assertIn("配额", self.cli("snapshot", "inventory", ok=False))
        self.assertEqual(len(self.history()), 2)
        self.cli("quota", "inventory", "2")
        self.cli("snapshot", "inventory")
        self.assertEqual(len(self.history()), 3)
        self.assertIn(
            "S1 → S3", self.cli("diff", "--project", "inventory", "--baseline")
        )

    def test_expiry(self):
        from agentguard.store import connect
        from agentguard.tracking.snapshots import record

        self.track()
        self.cli("baseline", "set", "inventory", "1", "--yes")
        db = connect(self.data)
        self.addCleanup(db.close)
        f = self.root / "note"
        for i in range(3):
            f.write_text(str(i))
            record(db, "inventory", "manual", now=time.time() + i * 31 * 86400)
        history = self.history()
        self.assertEqual([x["expired"] for x in history], [0, 1, 0, 0])
        self.assertIn(
            "新增 note", self.cli("diff", "--project", "inventory", "--baseline")
        )

    def test_root_missing_and_untrack(self):
        self.track()
        self.cli("daemon", "start")
        self.addCleanup(self.cli, "daemon", "stop")
        gone = self.root.rename(self.home / "gone")
        time.sleep(0.8)
        self.assertEqual(len(self.history()), 1)
        gone.rename(self.root)
        self.change("4")
        self.wait_for(2)
        self.cli("untrack", "inventory")
        self.change("5")
        time.sleep(0.8)
        self.assertEqual(len(self.history()), 2)

    def test_overlap(self):
        self.cli("track", self.home, "--yes", ok=False)
        self.assertFalse(self.data.exists())

    def test_crash_recovery(self):
        self.track()
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "agentguard.cli",
                "--data-dir",
                self.data,
                "daemon",
                "run",
            ],
            stdout=subprocess.DEVNULL,
        )
        try:
            self.change("4")
            self.wait_for(2)
        finally:
            process.kill()
            process.wait(timeout=4)
        self.change("5")
        self.cli("daemon", "start")
        self.addCleanup(self.cli, "daemon", "stop")
        self.wait_for(3)
        self.assertIn("异常结束", self.cli("status", "inventory"))

    def test_pause_resume(self):
        self.track("--quota-mib", "1")
        self.cli("daemon", "start")
        self.addCleanup(self.cli, "daemon", "stop")
        (self.root / "large").write_bytes(b"x" * 1100000)
        for _ in range(25):
            time.sleep(0.15)
            if "配额不足" in self.cli("status", "inventory"):
                break
        self.assertIn("异常暂停", self.cli("status", "inventory"))
        self.assertEqual(len(self.history()), 1)
        self.cli("quota", "inventory", "2")
        self.wait_for(2)
        self.assertIn("监听中", self.cli("status", "inventory"))

    def test_idle_exit_and_no_idle_scans(self):
        import sqlite3

        self.track()
        self.cli("daemon", "start", "--idle-seconds", "3")
        self.addCleanup(self.cli, "daemon", "stop")
        self.change("4")
        self.wait_for(2)
        db = sqlite3.connect(self.data / "index.sqlite3")
        self.addCleanup(db.close)

        def checked():
            return db.execute("select checked from projects").fetchone()[0]

        time.sleep(0.6)
        last = checked()
        self.file.touch()
        time.sleep(0.7)
        last = checked()
        time.sleep(0.8)
        self.assertEqual(last, checked())
        for _ in range(20):
            if not db.execute("select 1 from service").fetchone():
                break
            time.sleep(0.15)
        self.assertIn("空闲自动退出", self.cli("status", "inventory"))
        self.assertEqual(len(self.history()), 2)

    def test_cached_inventory(self):
        from unittest.mock import patch

        from agentguard.tracking.inventory import collect, digest

        (self.root / "same.txt").write_text("unchanged")
        cache = {}
        collect(self.root, fresh=cache)
        self.change("4")
        with patch("agentguard.tracking.inventory.digest", wraps=digest) as sha:
            files, objects = collect(self.root, previous=cache, fresh={})
            self.assertEqual(sha.call_count, 1)
        self.assertEqual(len(objects), 1)
        self.assertEqual(files, collect(self.root)[0])
