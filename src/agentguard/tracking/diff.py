import difflib

from agentguard.store import manifest

from .inventory import digest


def changes(a, b):
    return {
        path: ("新增" if path not in a else "删除" if path not in b else "修改")
        for path in sorted(a.keys() | b.keys())
        if a.get(path) != b.get(path)
    }


def render(db, name, left, right):
    a, b = manifest(db, name, left), manifest(db, name, right)

    def lines(entry):
        if not entry:
            return []
        row = db.execute(
            "SELECT data FROM objects WHERE project=? AND hash=?", (name, entry[0])
        ).fetchone()
        if not row or digest(row[0]) != entry[0]:
            raise ValueError("历史对象缺失或损坏")
        if len(row[0]) > 256 * 1024 or b"\0" in row[0]:
            return None
        try:
            return row[0].decode().splitlines(keepends=True)
        except UnicodeDecodeError:
            return None

    yield f"{name}  S{left} → S{right}"
    delta = changes(a, b)
    if not delta:
        yield "无差异"
    for path, kind in delta.items():
        yield f"{kind} {path}"
        old, new = lines(a.get(path)), lines(b.get(path))
        if old is None or new is None:
            yield "二进制、非 UTF-8 或大文件，省略正文"
        else:
            for line in difflib.unified_diff(
                old, new, "S" + str(left), "S" + str(right)
            ):
                yield line.rstrip("\n") + (
                    "" if line.endswith("\n") else " [无结尾换行]"
                )
        if path in a and path in b and a[path][1] != b[path][1]:
            yield "执行位变化"
