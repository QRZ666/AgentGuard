"""Host-authored rule drafts. No model calls, execution of model code or policy writes."""

import hashlib
import json
import os
import re
import stat
import sys
from collections import Counter

from .requirements import active_lines, read_entry

LIMIT = 512 * 1024
IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,47}")
FIELDS = {
    "id",
    "lines",
    "when",
    "require",
    "exceptions",
    "evidence",
    "question",
    "check",
}
STATES = ("PASS", "FAIL", "UNKNOWN", "N/A")


def require(valid, message):
    if not valid:
        raise ValueError(message)


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "JSON 存在重复字段")
    return result


def load_draft(path):
    return load_json(path, "草案")


def load_json(path, label):
    if path == "-":
        data = sys.stdin.buffer.read(LIMIT + 1)
    else:
        with os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as f:
            require(
                stat.S_ISREG(os.fstat(f.fileno()).st_mode), f"{label}必须为普通文件"
            )
            data = f.read(LIMIT + 1)
    require(len(data) <= LIMIT, f"{label}超过 512 KiB")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    except (RecursionError, UnicodeError, json.JSONDecodeError):
        raise ValueError(f"{label}需要有效的 UTF-8 JSON") from None


def lines_ok(nums, source):
    return (
        type(nums) is list
        and 1 <= len(nums) <= 32
        and all(type(n) is int and n in source for n in nums)
        and len(set(nums)) == len(nums)
    )


def context(root, selection, text=False):
    data = read_entry(root)
    lines = data.decode("utf-8-sig").splitlines()
    source = {n: s for n, _, _, s in active_lines(lines)}
    require(
        bool(re.fullmatch(r"[0-9]{1,6}(,[0-9]{1,6}){0,31}", selection or "")),
        "请用 --lines 指定最多 32 个逗号分隔的行号",
    )
    nums = [int(n) for n in selection.split(",")]
    require(lines_ok(nums, source), "行号重复、越界或指向未参与提取的内容")
    items = [{"line": n} for n in nums]
    if text:
        require(
            sum(len(source[n].encode()) for n in nums) <= 16384,
            "所选正文超过 16 KiB，请分批选择",
        )
        for row in items:
            row["text"] = source[row["line"]]
    return {
        "schema": 1,
        "action": "rules",
        "status": "CONTEXT",
        "input_id": hashlib.sha256(data).hexdigest(),
        "items": items,
    }


def ident(s):
    return isinstance(s, str) and bool(IDENT.fullmatch(s))


def validate_check(c, source):
    require(type(c) is dict, "check 必须是对象")
    op = c.get("op")
    if op == "manual":
        require(set(c) == {"op"}, "人工规则不接受执行参数")
    elif op == "multiset":
        keys = c.get("keys")
        require(
            set(c) == {"op", "keys"}
            and type(keys) is list
            and 1 <= len(keys) <= 6
            and all(ident(k) for k in keys)
            and len(keys) == len(set(keys)),
            "multiset 需要 1 至 6 个不重复的键",
        )
    elif op == "rate":
        require(
            set(c) == {"op", "scope", "gt", "field", "expect"}
            and ident(c["scope"])
            and ident(c["field"])
            and type(c["gt"]) is int
            and 0 <= c["gt"] < 100
            and type(c["expect"]) is bool,
            "rate 需要 scope、整数 gt、field 和布尔 expect",
        )
        require(
            re.search(
                rf"(?:>|(?<![不未])(?:超过|高于|大于))\s*{c['gt']}\s*[%％]", source
            ),
            "引用行未找到对应的严格大于百分比",
        )
    elif op == "before":
        require(
            set(c) == {"op", "prior", "trigger"}
            and ident(c["prior"])
            and ident(c["trigger"])
            and c["prior"] != c["trigger"],
            "before 需要不同的 prior 和 trigger",
        )
    else:
        raise ValueError("未知检查类型，仅支持 manual、multiset、rate、before")


def multiset(c, f, *, differences=None):
    keys = c["keys"]
    require(set(f) <= {"input", "output"}, "对账样例只接受 input 和 output")
    groups = []
    for k in ("input", "output"):
        if k not in f:
            return "UNKNOWN", "缺少输入或输出清单"
        rows = f[k]
        require(
            type(rows) is list and len(rows) <= 1000, "清单必须为最多 1000 行的数组"
        )
        require(
            all(
                type(r) is dict
                and set(r) == set(keys)
                and all(ident(v) for v in r.values())
                for r in rows
            ),
            "清单行必须含对应的脱敏编号",
        )
        groups.append(Counter(tuple(r[key] for key in keys) for r in rows))
    a, b = groups
    if not a:
        return "UNKNOWN", "输入清单为空，需确认业务口径"
    if a != b:
        if differences is not None:
            for label, delta in (("missing", a - b), ("extra", b - a)):
                differences[label] = [
                    {"key": dict(zip(keys, key, strict=True)), "count": n}
                    for key, n in sorted(delta.items())
                ]
        return "FAIL", f"缺少 {(a - b).total()} 行，多出 {(b - a).total()} 行"
    return "PASS", "标识组合及出现次数一致"


def rate(c, f):
    require(set(f) <= {"scope", "count", "total", "observed"}, "比例样例字段无效")
    if f.get("scope") != c["scope"]:
        return "UNKNOWN", "缺少匹配范围的计数"
    n, d = f.get("count"), f.get("total")
    if n is None or d is None:
        return "UNKNOWN", "缺少计数"
    require(
        type(n) is int and type(d) is int and 0 <= n <= d <= 10**12,
        "计数必须是合理的非负整数",
    )
    if not d:
        return "UNKNOWN", "分母为零"
    if n * 100 <= c["gt"] * d:
        return "N/A", f"{n}/{d} 未超过 {c['gt']}%"
    values = f.get("observed", {})
    require(type(values) is dict and set(values) <= {c["field"]}, "观察值字段不匹配")
    if c["field"] not in values:
        return "UNKNOWN", "缺少对应的观察值"
    v = values[c["field"]]
    require(type(v) is bool, "观察值必须为布尔值")
    return (
        "PASS" if v == c["expect"] else "FAIL"
    ), f"{n}/{d} 触发条件，{c['field']}={v}"


def before(c, f):
    require(set(f) <= {"events"}, "顺序样例只接受 events")
    if "events" not in f:
        return "UNKNOWN", "未提供事件"
    events = f["events"]
    require(
        type(events) is list and len(events) <= 1000, "事件必须是最多 1000 项的数组"
    )
    last = {}
    triggers = 0
    failure = None
    uncertain = False
    for i, e in enumerate(events, 1):
        require(
            type(e) is dict and ident(e.get("subject")) and ident(e.get("kind")),
            "事件缺少有效的对象或动作",
        )
        key = e["subject"]
        if e["kind"] == c["prior"]:
            require(
                set(e) == {"kind", "subject", "ok"}
                and (e["ok"] is None or type(e["ok"]) is bool),
                "前置事件需要布尔或 null 的 ok",
            )
            last[key] = e["ok"]
        else:
            require(
                set(e) == {"kind", "subject"} and e["kind"] == c["trigger"],
                "只接受前置与触发事件",
            )
            triggers += 1
            if last.get(key, False) is False:
                failure = f"第 {i} 个事件前，同一对象缺少成功的最近前置步骤"
            elif last[key] is None:
                uncertain = True
    if failure:
        return "FAIL", failure
    if uncertain:
        return "UNKNOWN", "前置步骤结果未知"
    if not triggers:
        return "N/A", "未触发"
    return "PASS", f"{triggers} 次触发前均有同一对象的成功前置步骤"


def simulate(c, f, *, differences=None):
    require(
        type(f) is dict and type(f.get("complete", False)) is bool,
        "事实必须是对象，complete 必须为布尔值",
    )
    if c["op"] == "manual":
        require(not f, "人工检查没有模拟参数")
        return "UNKNOWN", "需人工复核"
    if not f.get("complete"):
        require(set(f) <= {"complete"}, "记录不完整时请仅提供 complete=false")
        return "UNKNOWN", "采集范围未确认完整"
    facts = {k: v for k, v in f.items() if k != "complete"}
    if c["op"] == "multiset":
        return multiset(c, facts, differences=differences)
    return {"rate": rate, "before": before}[c["op"]](c, facts)


def validate(root, draft):
    return validate_bytes(read_entry(root), draft)


def validate_bytes(data, draft):
    sha = hashlib.sha256(data).hexdigest()
    source = {
        n: s for n, _, _, s in active_lines(data.decode("utf-8-sig").splitlines())
    }
    require(
        type(draft) is dict
        and set(draft) == {"schema", "input_id", "rules", "examples"}
        and draft["schema"] == "draft-v1",
        "需要 draft-v1 的 schema、input_id、rules、examples 四个字段",
    )
    require(sha == draft["input_id"], "入口版本不匹配，请重新提取并复核草案")
    rules = draft["rules"]
    require(type(rules) is list and 1 <= len(rules) <= 100, "草案需要 1 至 100 条规则")
    by_id = {}
    cited = set()
    for i, r in enumerate(rules, 1):
        require(type(r) is dict and set(r) == FIELDS, f"第 {i} 条规则字段不符")
        key = r["id"]
        require(ident(key) and key not in by_id, f"第 {i} 条规则编号无效或重复")
        require(lines_ok(r["lines"], source), f"{key} 引用行无效")
        for name in ("when", "require", "exceptions", "evidence", "question"):
            value = r[name]
            require(
                isinstance(value, str)
                and len(value) <= 500
                and value.isprintable()
                and (value.strip() or name == "question" and not value),
                f"{key} 的 {name} 需要单行文本",
            )
        validate_check(r["check"], "\n".join(source[n] for n in r["lines"]))
        if r["question"]:
            require(r["check"]["op"] == "manual", f"{key} 尚有歧义，只能人工复核")
        cited.update(r["lines"])
        by_id[key] = r
    examples = draft["examples"]
    require(type(examples) is list and len(examples) <= 300, "examples 最多 300 条")
    runs = []
    for i, x in enumerate(examples, 1):
        require(
            type(x) is dict
            and set(x) == {"rule", "facts", "expected"}
            and ident(x["rule"])
            and x["rule"] in by_id
            and x["expected"] in STATES,
            f"第 {i} 个模拟样例格式或引用无效",
        )
        actual, reason = simulate(by_id[x["rule"]]["check"], x["facts"])
        runs.append(
            {
                "rule": x["rule"],
                "expected": x["expected"],
                "actual": actual,
                "reason": reason,
            }
        )
    mapped = [r["id"] for r in rules if r["check"]["op"] != "manual"]
    untested = [
        key
        for key in mapped
        if not {"PASS", "FAIL"}
        <= {
            x["actual"]
            for x in runs
            if x["rule"] == key and x["expected"] == x["actual"]
        }
    ]
    canonical = json.dumps(draft, sort_keys=True, separators=(",", ":")).encode()
    return {
        "schema": 1,
        "action": "rules",
        "status": "DRAFT",
        "approved": False,
        "input_id": sha,
        "draft_id": hashlib.sha256(canonical).hexdigest(),
        "cited_lines": sorted(cited),
        "items": rules,
        "simulatable": mapped,
        "missing_positive_or_negative": untested,
        "simulations": runs,
        "mismatches": sum(x["actual"] != x["expected"] for x in runs),
    }


def escaped(s):
    return re.sub(r"([\\`*_{}\[\]()<>#!|~&])", r"\\\1", s)


def markdown(result):
    yield "# AI 语义规则草案"
    yield ""
    yield "**未批准，仅供评审。** 模拟使用构造数据，未核验实际任务。"
    yield ""
    yield f"入口 SKILL.md `{result['input_id']}`  "
    yield f"草案 `{result['draft_id']}`"
    yield ""
    yield f"{len(result['items'])} 条规则，{len(result['simulatable'])} 条可部分模拟。模拟 {len(result['simulations'])} 例，{result['mismatches']} 例与预期不符。"
    if result["missing_positive_or_negative"]:
        yield "缺少匹配预期的正例或反例 " + ", ".join(
            result["missing_positive_or_negative"]
        )
    for r in result["items"]:
        yield ""
        yield f"## {r['id']} · SKILL.md 第 {', '.join(map(str, r['lines']))} 行"
        yield ""
        for k, label in [
            ("when", "适用条件"),
            ("require", "要求"),
            ("exceptions", "例外与范围"),
            ("evidence", "所需证据"),
            ("question", "待确认"),
        ]:
            if r[k]:
                yield f"- **{label}**  {escaped(r[k])}"
        yield "- **模拟范围**  " + (
            "`" + json.dumps(r["check"], ensure_ascii=False) + "`"
            if r["check"]["op"] != "manual"
            else "人工复核"
        )
    if result["simulations"]:
        yield ""
        yield "## 模拟用例"
        yield ""
        yield "| 规则 | 预期 | 推演 | 原因 |"
        yield "| --- | --- | --- | --- |"
        for x in result["simulations"]:
            yield f"| {x['rule']} | {x['expected']} | {x['actual']} | {x['reason']} |"


def cli(a):
    if a.draft is None:
        require(not a.out, "只有草案校验支持 --out")
        print(json.dumps(context(a.root, a.lines, a.text), ensure_ascii=False))
        return 0
    require(not a.text and not a.lines, "草案校验不接受原文选项")
    draft = load_draft(a.draft)
    result = validate(a.root, draft)
    report = "\n".join(markdown(result))
    if a.out:
        require(
            not a.out.resolve().is_relative_to(a.root.resolve()),
            "禁止在目标目录内保存报告",
        )
        a.out.mkdir(parents=True, exist_ok=False)
        for name, content in (
            ("draft.json", json.dumps(draft, ensure_ascii=False, indent=2)),
            ("report.md", report),
        ):
            with (a.out / name).open("x", encoding="utf-8") as f:
                f.write(content + "\n")
    print(json.dumps(result, ensure_ascii=False) if a.json else report)
    return 3 if result["mismatches"] else 0
