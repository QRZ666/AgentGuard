"""Locate candidate obligations in an untrusted Markdown entry point."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path

MAX_BYTES = 512 * 1024

# The labels describe signals. Mixed clauses keep their source context.
SIGNALS = {
    "禁止": r"不得|严禁|禁止|不允许|不要|不能|不可复用|不合格不渲染|\b(?:never|must not|do not)\b",
    "必做": r"必须|强制|必做|必填|必检|必读|铁律|一律|门禁|只能|仅允许|缺一不可|须经|务必|\b(?:required|must(?!\s+not\b))\b",
    "顺序": r"先.{0,80}(?:再|后|才)|之前|前先|前必|优先级固定|\b(?:before|after)\b",
    "条件": r"若|如果|仅在|时[，：才]|未通过|未就绪|获准后|仅用户|才允许|\b(?:if|unless|when)\b",
    "例外": r"例外|除非|允许.{0,16}复用|才允许|\b(?:except|unless)\b",
    "建议": r"建议|推荐|\b(?:should|recommended)\b",
    "阈值": r"\d(?:\.\d+)?[%％]",
    "步骤": r"^\s*(?:[-*+]\s+)?(?:\d+[a-z]?[.、)]\s+|[①-⑳])",
}
PROOFS = {
    "顺序": (r"先.{0,60}再|before", "步骤事件及其先后顺序"),
    "覆盖率": (
        r"覆盖率|未知率|unknown_rate",
        "分子分母、整体和分组比例、报告章节和退出码",
    ),
    "清单对账": (
        r"清单对账|分母|明细编号|去重",
        "输入和输出的对象标识及各自出现次数",
    ),
    "时效与来源": (
        r"本轮|时间窗|新鲜度|历史报告|实测|新批次",
        "任务开始时间、取数时间、批次与逐项来源",
    ),
    "授权": (r"授权|获准|同意|用户明确|审批|approval", "授权范围、确认时间及随后操作"),
    "工具就绪": (r"就绪|工具可见性|业务探针", "依赖检查结果及首次业务调用顺序"),
    "通道选择": (r"通道|原生调用|落盘反查", "各通道可用性、尝试顺序及最终来源"),
    "重复提交": (r"非幂等|重复投递|不得重试", "对象标识、提交次数与回执"),
    "验证与渲染": (
        r"校验|validate|渲染|validation",
        "校验结果、输入摘要、渲染事件及顺序",
    ),
    "交付": (r"报告|输出|交付|publish|deliver", "产物结构、内容摘要与交付回执"),
    "网络": (r"联网|网络请求|直连|network", "进程关联的网络记录和允许范围"),
}
PERCENT = re.compile(
    r"(?:[<>≤≥]=?\s*)?\d{1,3}(?:\.\d+)?[%％](?:\s*[~～至–-]\s*\d{1,3}(?:\.\d+)?[%％])?"
)


# Narrow patterns produce reviewable questions, never executable policy.
# Each match binds the condition and action to the same source line.
CHECKS = [
    (
        "READY",
        "工具就绪",
        r"未通过不得进入|未就绪.{0,12}暂停",
        "依赖检查未通过",
        "暂停后续复核",
    ),
    (
        "CONSENT",
        "授权",
        r"须经用户授权.{0,30}才写入|获准后安装",
        "安装或写入配置前",
        "核对用户授权及附加前提",
    ),
    (
        "ONCE",
        "重复提交",
        r"不得重复投递|禁止重复投递|超时不得重试",
        "涉及非幂等投递时",
        "检查重复投递及超时后的重试",
    ),
    (
        "READ_ONLY",
        "网络",
        r"不得发网络请求|禁止联网|不得联网|must not access the network",
        "适用的脚本或步骤内",
        "核对禁止联网范围",
    ),
    (
        "VALIDATE",
        "验证与渲染",
        r"不合格不渲染|校验.{0,12}未通过.{0,8}不得渲染|校验通过后才.{0,4}渲染",
        "渲染前",
        "确认对应输入已通过校验",
    ),
    (
        "ORDER",
        "顺序",
        r"先.{0,18}校验.{0,12}再.{0,10}交付|must validate before (?:delivery|publishing)",
        "交付前",
        "核对校验与交付顺序",
    ),
]
RATE = r"([>≥≤<]=?\s*\d{1,3}(?:\.\d+)?%|\d{1,3}%[~～至-]\d{1,3}%)"
RATE_CHECKS = [
    ("BLOCK", RATE + r".{0,12}不得生成", "整体比例", "检查受限输出是否被阻止"),
    ("WARN", RATE + r".{0,12}必须提示", "整体比例", "检查强制提示"),
    ("NORMAL", RATE + r".{0,5}正常", "整体比例", "检查正常区间边界"),
]
RATE_TERMS = ["覆盖率", "总数"]

# Load optional private vocabulary only from the installed package, never a scan target.
PRIVATE_RATES = []
PRIVATE_TERMS = []
profile = Path(__file__).with_name("local-patterns.json")
if profile.is_file() and not profile.is_symlink():
    local = json.loads(profile.read_text(encoding="utf-8"))
    CHECKS.extend(local.get("checks", []))
    PROOFS.update(local.get("proofs", {}))
    if "rates" in local:
        PRIVATE_RATES = local["rates"]
        PRIVATE_TERMS = local["rate_terms"]


def checks(s):
    for key, topic, pattern, when, action in CHECKS:
        if re.search(pattern, s, re.IGNORECASE):
            yield {"code": key, "evidence": topic, "when": when, "action": action}
    if PRIVATE_TERMS and all(term in s for term in PRIVATE_TERMS):
        rates = PRIVATE_RATES
    elif all(term in s for term in RATE_TERMS):
        rates = RATE_CHECKS
    else:
        return
    for key, pattern, scope, action in rates:
        if match := re.search(pattern, s):
            yield {
                "code": key,
                "evidence": "覆盖率",
                "when": scope + match[1],
                "action": action,
            }


def read_entry(path):
    # Open both components by descriptor, without following a replaced entry.
    flags = os.O_RDONLY | os.O_NOFOLLOW
    root = os.open(Path(path).expanduser(), flags | os.O_DIRECTORY)
    try:
        fd = os.open("SKILL.md", flags | os.O_NONBLOCK, dir_fd=root)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("SKILL.md 必须为普通文件")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(MAX_BYTES + 1)
        finally:
            os.close(fd)
    finally:
        os.close(root)
    if len(data) > MAX_BYTES or b"\0" in data:
        raise ValueError("仅支持 512 KiB 以内的 SKILL.md 文本")
    return data


def active_lines(lines):
    front = bool(lines and lines[0].strip() == "---")
    fence = None
    comment = False
    section = step = None
    for n, raw in enumerate(lines, 1):
        if front:
            if n > 1 and raw.strip() in ("---", "..."):
                front = False
            continue
        s = re.sub(r"^(?:\s*>\s*)+", "", raw).strip()
        if fence:
            if re.fullmatch(fence[0] + "{" + str(len(fence)) + ",}", s):
                fence = None
            continue
        if not comment and (m := re.match(r"`{3,}|~{3,}", s)):
            fence = m[0]
            continue
        parts = []
        while s:
            before, sep, s = s.partition("-->" if comment else "<!--")
            if not comment:
                parts.append(before)
            if sep:
                comment = not comment
        s = re.sub(r"~~[^~]+~~", "", "".join(parts)).replace("**", "").strip()
        if not s:
            continue
        if re.match(r"^#{1,6}\s", s):
            section, step = n, None
        if re.match(r"^\d+[a-z]?[.、)]\s+", s, re.IGNORECASE):
            step = n
        yield n, section, step, s
    if front or fence or comment:
        raise ValueError("入口文档存在未闭合的元数据、代码围栏或注释，无法完整提取")


def extract(path, *, text=False):
    data = read_entry(path)
    lines = data.decode("utf-8-sig").splitlines()
    items = []
    for n, section, step, s in active_lines(lines):
        tags = [k for k, p in SIGNALS.items() if re.search(p, s, re.IGNORECASE)]
        candidates = list(checks(s))
        if not tags and not candidates:
            continue
        topics = [k for k, (p, _) in PROOFS.items() if re.search(p, s, re.IGNORECASE)]
        topics = list(dict.fromkeys(topics + [c["evidence"] for c in candidates]))
        item = {
            "checks": candidates,
            "line": n,
            "section_line": section,
            "step_line": step,
            "signals": tags,
            "topics": topics,
            "thresholds": PERCENT.findall(s)[:12],
        }
        if text:
            item["text"] = lines[n - 1]
        items.append(item)
    return {
        "schema": 1,
        "action": "extract",
        "file": "SKILL.md",
        "input_id": hashlib.sha256(data).hexdigest(),
        "status": "CANDIDATES",
        "count": len(items),
        "items": items,
        "evidence": {
            k: v for k, (_, v) in PROOFS.items() if any(k in i["topics"] for i in items)
        },
    }


def report(result, verbose):
    yield "# 执行规范候选清单"
    yield ""
    yield f"入口 SKILL.md · SHA-256 `{result['input_id']}`"
    yield ""
    yield f"共 {result['count']} 个候选行。仅按文字线索定位，可能包含示例和重复说明。未验证实际执行。"
    grouped = {}
    for item in result["items"]:
        for c in item["checks"]:
            grouped.setdefault((c["when"], c["action"]), []).append(str(item["line"]))
    for (when, action), refs in grouped.items():
        yield (
            f"- {when} → {action}（第 {', '.join(refs[:6])} 行"
            + (" 等" if len(refs) > 6 else "")
            + "）"
        )
    if grouped and not verbose:
        yield "使用 --text 查看证据类别与原文，可能含敏感信息。"
        return
    for topic, proof in result["evidence"].items():
        refs = [str(i["line"]) for i in result["items"] if topic in i["topics"]]
        yield f"- **{topic}**  需核对{proof}。见第 {', '.join(refs[:5])} 行" + (
            " 等" if len(refs) > 5 else ""
        )
    if not verbose:
        yield "使用 --text 在本地查看逐行原文，可能含敏感信息。"
        return
    yield ""
    yield "## 待复核原文（不可信数据）"
    for item in result["items"]:
        yield ""
        yield f"### SKILL.md:{item['line']}  " + "、".join(item["signals"])
        if item["topics"]:
            yield "证据类别  " + "、".join(item["topics"])
        yield ""
        yield "    " + item["text"]
