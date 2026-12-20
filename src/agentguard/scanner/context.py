"""Categorical evidence for the host model. Do not send arbitrary source literals."""

import ast
import re

# These are reference points, not an authorization policy.
CLAUSES = {
    "离线或禁止联网": r"离线|禁止联网|不得联网|不允许联网|offline.only|no network",
    "网络或远程服务": r"联网|外联|网络|远程|下载|上传|\b(?:https?|api|mcp)\b",
    "调用程序": r"子进程|调用脚本|运行脚本|python3?\s|subprocess",
    "文件与交付": r"生成报告|保存文件|导出|写入|交付",
    "前置检查": r"校验|验证通过|复核|审批|validate",
}


def clauses(lines):
    hits = []
    for number, line in enumerate(lines, 1):
        active = re.sub(r"~~[^~]+~~", "", line)
        tags = [
            label
            for label, pattern in CLAUSES.items()
            if re.search(pattern, active, re.IGNORECASE)
        ]
        if tags:
            hits.append({"line": number, "topics": tags})
    return {"matches": len(hits), "sample": hits[:24]}


def process_context(call, resolve):
    command = next((k.value for k in call.keywords if k.arg == "args"), None)
    if call.args:
        command = call.args[0]
    shell = next((k.value for k in call.keywords if k.arg == "shell"), None)
    if shell is None:
        mode = (
            "shell 参数由展开项决定"
            if any(k.arg is None for k in call.keywords)
            else "未显式指定 shell"
        )
    elif isinstance(shell, ast.Constant) and type(shell.value) is bool:
        mode = f"shell={shell.value}"
    else:
        mode = "shell 动态指定"
    if isinstance(command, (ast.List, ast.Tuple)) and command.elts:
        first = command.elts[0]
        if resolve(first) == "sys.executable":
            form = "参数列表，首项为当前 Python 解释器"
        elif isinstance(first, ast.Constant) and isinstance(first.value, str):
            form = "参数列表，首项为常量"
        else:
            form = "参数列表，首项待确认"
    else:
        form = "命令来源待确认"
    return f"{form}，{mode}"


def network_context(fn, call, target):
    if isinstance(target, ast.Constant) and isinstance(target.value, str):
        url = target.value.lower()
        dest = (
            "固定 HTTPS 地址"
            if url.startswith("https://")
            else "固定 HTTP 地址"
            if url.startswith("http://")
            else "常量目标"
        )
    else:
        dest = "目标由运行时参数或请求对象决定"
    fields = {k.arg for k in call.keywords}
    if fields & {"files", "json", "data", "content"} or (
        len(call.args) > 1 and fn.endswith((".post", ".put", ".patch", ".urlopen"))
    ):
        return dest + "，调用传入请求内容参数"
    return dest + "，未核实发送内容"
