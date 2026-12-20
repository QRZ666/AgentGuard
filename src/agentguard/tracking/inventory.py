"""Descriptor-relative reads: never import a tracked file or follow a symlink."""

import fnmatch
import hashlib
import os
import stat
from pathlib import Path

SKIP = (
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
    ".ds_store",
    ".env*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "id_dsa*",
    "*.tmp",
    "*.swp",
    ".*.sw?",
    "*~",
    ".#*",
    "._*",
    "credentials.json",
)
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_FILE = 16 * 1024**2
MAX_TOTAL = 128 * 1024**2


def digest(data):
    return hashlib.sha256(data).hexdigest()


def signature(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def collect(
    root: Path, extra=(), *, previous=None, fresh=None, skipped=None, select=None
):
    entries, objects = {}, {}
    total = 0
    count = 0

    def walk(fd, prefix, depth):
        nonlocal total, count
        if depth > 32:
            raise ValueError("目录深度超过 32")
        before = signature(os.fstat(fd))
        for name in sorted(os.listdir(fd)):
            count += 1
            if count > 10000:
                raise ValueError("目录条目超过 10000")
            path = prefix + name
            if any(fnmatch.fnmatchcase(name.lower(), pat) for pat in SKIP) or any(
                fnmatch.fnmatchcase(path, pat) for pat in extra
            ):
                if skipped is not None:
                    skipped[path] = "excluded"
                continue
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                sub = os.open(name, DIR_FLAGS, dir_fd=fd)
                try:
                    walk(sub, path + "/", depth + 1)
                finally:
                    os.close(sub)
            elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                if select is not None and not select(path, st.st_size):
                    continue
                total += st.st_size
                if st.st_size > MAX_FILE or total > MAX_TOTAL:
                    raise ValueError("超过单文件 16 MiB 或目录 128 MiB 的读取上限")
                sig = signature(st)
                cached = previous.get(path) if previous else None
                if cached and cached[0] == sig:
                    entries[path] = cached[1]
                    fresh[path] = cached
                    continue
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
                    actual = os.fstat(stream.fileno())
                    if not stat.S_ISREG(actual.st_mode) or signature(st) != signature(
                        actual
                    ):
                        raise ValueError("文件已替换")
                    data = stream.read(st.st_size + 1)
                    if len(data) != st.st_size or signature(st) != signature(
                        os.fstat(stream.fileno())
                    ):
                        raise ValueError("文件写入中")
                key = digest(data)
                entries[path] = [key, st.st_mode & 0o111]
                objects[key] = data
                if fresh is not None:
                    fresh[path] = (sig, entries[path])
            elif skipped is not None:
                skipped[path] = "link_or_special"
        if before != signature(os.fstat(fd)):
            raise ValueError("目录变化中")

    fd = os.open(root, DIR_FLAGS)
    try:
        walk(fd, "", 0)
    finally:
        os.close(fd)
    return entries, objects
