"""Local, on-demand Skill audit. The report contains no input snippets."""

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import unquote

from ..tracking.inventory import collect
from .behavior import analyze
from .context import clauses
from .summary import key as priority
from .summary import summary

TIPS = {
    "READ": "核对读取范围与任务输入",
    "WRITE": "核对实际输出目录与覆盖行为",
    "MODE": "确认运行时文件模式",
    "NET": "确认是否需要联网及允许的目标",
    "PROC": "人工复查调用程序和参数来源",
    "REF": "核对该行的本地文件引用",
    "ENTRY": "补充可读的 SKILL.md",
    "PARSE": "人工检查语法、编码或文件复杂度",
    "LIMIT": "超出解析上限，单独复核",
    "UNSUPPORTED": "该脚本类型未分析",
    "SKIP": "链接或特殊文件未读取",
}
LINK = re.compile(
    r'\]\(<?([^\s)>]+)>?(?:\s+"[^"]*")?\)|`((?:\./)?(?:scripts|references|assets)/[^`\s]+)`'
)
OTHER = (".sh", ".bash", ".zsh", ".ps1", ".js", ".ts", ".mjs", ".rb", ".py.template")


def scan(path):
    root = Path(path).expanduser()
    if root.is_symlink() or not root.is_dir():
        raise ValueError("请指定真实的 Skill 目录")
    paths = set()
    skipped = {}
    findings = []
    hints = None

    def issue(code, file, line, detail, api=""):
        findings.append(
            {
                "rule": code,
                "file": file,
                "line": line,
                "detail": detail,
                "api": api,
                "advice": TIPS[code],
            }
        )

    def selected(name, size):
        paths.add(name)
        if name != "SKILL.md" and not name.endswith(".py"):
            if name.lower().endswith(OTHER):
                issue("UNSUPPORTED", name, None, "未支持的脚本")
            return False
        if size > 512 * 1024:
            issue("LIMIT", name, None, "超过 512 KiB")
            return False
        return True

    entries, objects = collect(
        root.resolve(strict=True), skipped=skipped, select=selected
    )
    for name, why in skipped.items():
        if why == "link_or_special":
            issue("SKIP", name, None, "未跟随链接或特殊文件")
    if "SKILL.md" not in entries:
        issue("ENTRY", "SKILL.md", None, "入口文件缺失或不可读")
    for name, (key, _) in entries.items():
        data = objects[key]
        if name == "SKILL.md":
            try:
                lines = data.decode("utf-8-sig").splitlines()
            except UnicodeError:
                issue("ENTRY", name, None, "入口文档不是 UTF-8")
                continue
            hints = clauses(lines)
            for no, line in enumerate(lines, 1):
                # Only ignore explicitly struck-through spans, not the rest of the line.
                active = re.sub(r"~~[^~]+~~", "", line)
                for match in LINK.finditer(active):
                    ref = unquote((match[1] or match[2]).split("#")[0].split("?")[0])
                    if (
                        not ref
                        or ref.startswith("//")
                        or re.match(r"^[a-zA-Z][\w+.-]*:", ref)
                    ):
                        continue
                    file = Path(ref)
                    if file.is_absolute() or ".." in file.parts:
                        issue("REF", name, no, "引用含绝对路径或父目录，未跟随")
                    elif str(file) not in paths and not ref.endswith("/"):
                        issue("REF", name, no, "引用文件缺失、被排除或不是常规文件")
        else:

            def emit(code, line, detail, api, file=name):
                issue(code, file, line, detail, api)

            analyze(data, emit)
    findings.sort(key=priority)
    review = any(f["rule"] != "READ" or f["detail"] != "相对路径" for f in findings)
    identity = json.dumps([entries, sorted(paths), skipped], sort_keys=True).encode()
    return {
        "schema": 1,
        "action": "scan",
        "scope": "SKILL.md + Python，静态推断，未执行脚本",
        "input_id": hashlib.sha256(identity).hexdigest(),
        "files": len(paths),
        "python_files": sum(k.endswith(".py") for k in entries),
        "excluded": sum(x == "excluded" for x in skipped.values()),
        "verdict": "REVIEW" if review else "NO_REVIEW_ITEMS",
        "count": len(findings),
        "items": findings,
        "instruction_hints": hints,
        "summary": summary(findings),
    }


def markdown(r):
    yield "# AgentGuard 静态检查"
    yield ""
    yield f"检查范围：{r['scope']}。共 {r['files']} 个常规文件，送入分析的 Python 文件 {r['python_files']} 个，按规则排除 {r['excluded']} 项。"
    yield ""
    yield f"判断：{r['verdict']}。命中表示潜在行为或覆盖缺口，不能证明发生了违规。无命中也不保证安全。"
    yield ""
    yield "输入标识：" + r["input_id"]
    yield ""
    for f in r["items"]:
        file = re.sub(r"[^\w./ -]", lambda m: f"%{ord(m[0]):02X}", f["file"])
        loc = file + (":" + str(f["line"]) if f["line"] else "")
        yield f"- **{f['rule']}** `{loc}` {f['api']} {f['detail']}。{f['advice']}"


def write_reports(root, out, result):
    target = out.expanduser().resolve()
    if target.is_relative_to(root.expanduser().resolve()):
        raise ValueError("输出目录不能位于待检查目录内")
    target.mkdir(parents=True, exist_ok=False)
    with (target / "report.json").open("x") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    with (target / "report.md").open("x") as f:
        f.write("\n".join(markdown(result)) + "\n")
