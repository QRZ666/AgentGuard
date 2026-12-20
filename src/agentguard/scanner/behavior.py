"""Best-effort syntax observations. Never import or evaluate the inspected source."""

import ast
from pathlib import PurePosixPath

from .context import network_context, process_context

NET = {"requests", "httpx"}
HTTP = {"get", "post", "put", "delete", "head", "options", "patch", "request"}
PROCESSES = {
    "subprocess." + n for n in ("run", "call", "Popen", "check_call", "check_output")
} | {"os.system", "os.popen"}
PROCESSES.update(
    "os." + prefix + suffix
    for prefix in ("exec", "spawn")
    for suffix in ("v", "ve", "vp", "vpe", "l", "le", "lp", "lpe")
)
PATH_METHODS = {
    "read_text": "READ",
    "read_bytes": "READ",
    "write_text": "WRITE",
    "write_bytes": "WRITE",
    "open": "OPEN",
}


def literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def arg(node, position, key):
    if len(node.args) > position:
        return node.args[position]
    return next((k.value for k in node.keywords if k.arg == key), None)


def scope(path):
    if path is None:
        return "动态目标"
    if path.startswith(("/", "~")):
        return "绝对路径或主目录表达式"
    if ".." in PurePosixPath(path).parts:
        return "含父目录引用"
    return "相对路径"


class Behaviors(ast.NodeVisitor):
    def __init__(self, emit):
        self.names = {"open": "open"}
        self.paths = {}
        self.emit = emit

    def resolve(self, n):
        if isinstance(n, ast.Name):
            return self.names.get(n.id)
        if isinstance(n, ast.Attribute):
            base = self.resolve(n.value)
            if base:
                return base + "." + n.attr
        return None

    def bind(self, name, qualified=None):
        self.paths.pop(name, None)
        self.names[name] = qualified

    def visit_Import(self, node):
        for item in node.names:
            root = item.name.split(".")[0]
            self.bind(item.asname or root, item.name if item.asname else root)

    def visit_ImportFrom(self, node):
        for item in node.names:
            self.bind(
                item.asname or item.name,
                None if node.level else f"{node.module}.{item.name}",
            )

    def visit_FunctionDef(self, node):
        self.bind(node.name)
        old = self.names.copy(), self.paths.copy()
        for a in ast.walk(node.args):
            if isinstance(a, ast.arg):
                self.bind(a.arg)
        self.generic_visit(node)
        self.names, self.paths = old

    visit_AsyncFunctionDef = visit_FunctionDef

    def path_value(self, node):
        if isinstance(node, ast.Call) and self.resolve(node.func) == "pathlib.Path":
            return True, literal(node.args[0]) if len(node.args) == 1 else None
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr
            in {
                "with_name",
                "resolve",
                "absolute",
                "joinpath",
                "expanduser",
                "with_suffix",
            }
        ):
            return self.path_value(node.func.value)[0], None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return self.path_value(node.left)[0], None
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            return self.path_value(node.value)[0], None
        if isinstance(node, ast.Name) and node.id in self.paths:
            return True, self.paths[node.id]
        return False, None

    def visit_Assign(self, node):
        self.visit(node.value)
        ispath, path = self.path_value(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.bind(target.id)
                if ispath:
                    self.paths[target.id] = path

    def visit_Call(self, node):
        fn = self.resolve(node.func)
        op = None
        path = None
        mode = None
        if fn in {"open", "builtins.open", "io.open"}:
            op = "OPEN"
            path = literal(arg(node, 0, "file"))
            mode = arg(node, 1, "mode")
        elif fn in PROCESSES:
            detail = (
                process_context(node, self.resolve)
                if fn.startswith("subprocess.")
                else "进程替换调用"
                if fn.startswith("os.exec")
                else "进程调用或系统命令"
            )
            self.emit("PROC", node.lineno, detail, fn)
        elif fn in {"urllib.request.urlopen", "socket.create_connection"} or (
            fn and fn.partition(".")[0] in NET and fn.partition(".")[2] in HTTP
        ):
            target = arg(node, 1 if fn.endswith(".request") else 0, "url")
            self.emit("NET", node.lineno, network_context(fn, node, target), fn)
        elif isinstance(node.func, ast.Attribute) and node.func.attr in PATH_METHODS:
            ispath, path = self.path_value(node.func.value)
            if ispath:
                op = PATH_METHODS[node.func.attr]
                fn = "Path." + node.func.attr
                mode = arg(node, 0, "mode")
        if op:
            if op == "OPEN":
                m = literal(mode) if mode is not None else "r"
                if not m:
                    ops = ["MODE"]
                elif "+" in m:
                    ops = ["READ", "WRITE"]
                else:
                    ops = ["WRITE" if any(c in m for c in "wax") else "READ"]
            else:
                ops = [op]
            for kind in ops:
                self.emit(kind, node.lineno, scope(path), fn)
        self.generic_visit(node)


def analyze(data, emit):
    try:
        tree = ast.parse(data.decode("utf-8-sig"))
        Behaviors(emit).visit(tree)
    except (SyntaxError, UnicodeError, ValueError, RecursionError) as error:
        emit("PARSE", getattr(error, "lineno", None), "无法完整解析 Python", "")
