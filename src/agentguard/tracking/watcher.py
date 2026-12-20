"""Native filesystem notifications with bounded idle lifetime."""

import fcntl
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time

from agentguard.store import transaction

from .snapshots import gap, read, record, seal_due


def lock(base):
    f = (base / "service.lock").open("a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    return f


def running(base):
    handle = lock(base)
    if handle:
        handle.close()
        return False
    return True


DEFAULT_IDLE = 600
RECHECK = 300
SETTLE = 0.2


class Notifications:
    """Coalesce notifications per project, never enqueue file contents."""

    def __init__(self):
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self.dirty = {}

    def handler(self, name, root):
        from watchdog.events import FileSystemEventHandler

        class Handler(FileSystemEventHandler):
            def on_any_event(_, event):
                if event.event_type not in {
                    "created",
                    "modified",
                    "deleted",
                    "moved",
                    "closed",
                }:
                    return
                reset = event.src_path == root and event.event_type in {
                    "deleted",
                    "moved",
                }
                with self.lock:
                    self.dirty[name] = reset or self.dirty.get(name, False)
                    self.wake.set()

        return Handler()

    def take(self):
        with self.lock:
            changes, self.dirty = self.dirty, {}
            self.wake.clear()
            return changes


def serve(db, base, idle=DEFAULT_IDLE):
    from watchdog.observers import Observer

    handle = lock(base)
    if not handle:
        return
    events = Notifications()
    observer = Observer()
    stopping = False
    reason = "监听已停止"

    def stop(*_):
        nonlocal stopping
        stopping = True
        events.wake.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    observer.start()
    watches = {}
    cache = {}
    due = {}
    full = {}
    activity = time.monotonic()
    with transaction(db):
        startup = (
            "上次服务异常结束"
            if db.execute("SELECT 1 FROM service").fetchone()
            else "监听未覆盖"
        )
        for row in db.execute("SELECT name FROM projects WHERE active=1").fetchall():
            gap(db, row[0], startup, time.time())
        db.execute("INSERT OR REPLACE INTO service VALUES(1,0,?)", (os.getpid(),))
    try:
        while not stopping:
            if db.execute("SELECT stop FROM service").fetchone()[0]:
                break
            now = time.monotonic()
            projects = {
                p["name"]: p
                for p in db.execute("SELECT * FROM projects WHERE active=1")
            }
            dirty = events.take()
            for name, (generation, watch) in list(watches.items()):
                if (
                    name not in projects
                    or generation != projects[name]["generation"]
                    or dirty.get(name)
                ):
                    observer.unschedule(watch)
                    del watches[name]
                    for state in (due, cache, full):
                        state.pop(name, None)
            for name, p in projects.items():
                if name in dirty:
                    due[name] = min(due.get(name, now + SETTLE), now + SETTLE)
                if now < min(due.get(name, float("inf")), full.get(name, 0)):
                    continue
                try:
                    if name not in watches:
                        root = p["root"]
                        if not os.path.isdir(root) or os.path.realpath(root) != root:
                            raise ValueError("根目录不可用")
                        watch = observer.schedule(
                            events.handler(name, root), root, recursive=True
                        )
                        watches[name] = (p["generation"], watch)
                    # Cache only fingerprints of the last committed state. Full
                    # reconciliation always reads bytes, even if metadata matches.
                    fresh = {}
                    previous = cache.get(name)
                    rescan = (
                        now >= full.get(name, 0)
                        or p["error"]
                        or not previous
                        or previous[0] != p["head"]
                    )
                    inventory = read(
                        p, previous=None if rescan else previous[1], fresh=fresh
                    )
                    head = record(
                        db,
                        name,
                        "recovery" if p["error"] else "watch",
                        inventory=inventory,
                        expected=(p["generation"], p["head"]),
                    )
                    del inventory
                    if head is None:
                        full[name] = 0
                        continue
                    if rescan:
                        full[name] = now + RECHECK
                    cache[name] = (head, fresh)
                    due.pop(name, None)
                    if head != p["head"]:
                        activity = time.monotonic()
                        print(f"{name!r} → S{head}", flush=True)
                except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
                    cache.pop(name, None)
                    full[name] = now + (1 if str(exc) != p["error"] else 3)
                    due.pop(name, None)
                    if str(exc) != p["error"]:
                        with transaction(db):
                            gap(db, name, str(exc), time.time())
            if db.execute(
                """SELECT 1 FROM batches b JOIN projects p ON b.project=p.name
                     WHERE b.closed IS NULL AND b.changed+p.quiet<=? LIMIT 1""",
                (time.time(),),
            ).fetchone():
                with transaction(db):
                    seal_due(db, time.time())
            now = time.monotonic()
            if now - activity >= idle and not any(n in projects for n in due):
                reason = "空闲自动退出"
                break
            delay = min(
                [1.0, max(0.05, activity + idle - now)]
                + [max(0, t - now) for n, t in due.items() if n in projects]
            )
            events.wake.wait(delay)
    finally:
        observer.stop()
        observer.join(timeout=2)
        with transaction(db):
            for p in db.execute("SELECT name FROM projects WHERE active=1").fetchall():
                gap(db, p[0], reason, time.time())
            db.execute("DELETE FROM service")
        handle.close()


def control(db, base, action, idle=DEFAULT_IDLE):
    if idle <= 0:
        raise ValueError("空闲时间必须大于零")
    if action == "run":
        return serve(db, base, idle)
    starting = action == "start"
    if starting and not running(base):
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-m",
                "agentguard.cli",
                "--data-dir",
                str(base),
                "daemon",
                "run",
                "--idle-seconds",
                str(idle),
            ],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(100):
            if process.poll() is not None:
                raise ValueError("启动失败，请用 daemon run 查看错误")
            if db.execute(
                "SELECT 1 FROM service WHERE pid=?", (process.pid,)
            ).fetchone():
                break
            time.sleep(0.05)
        else:
            raise ValueError("服务启动超时")
    elif not starting and running(base):
        db.execute("UPDATE service SET stop=1")
        for _ in range(100):
            if not running(base):
                break
            time.sleep(0.05)
        else:
            raise ValueError("服务停止超时")
    print("监听运行中" if running(base) else "监听已停止")
