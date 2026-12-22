"""Check explicitly supplied facts under a fixed policy. No model or tool calls."""

from ..rules import ident, load_json, require, simulate
from ..tracking.inventory import digest
from . import compare, fingerprint, proposal


def template(state, comparison, run_id):
    require(ident(run_id), "请使用脱敏的英文任务编号")
    require(
        comparison["input_id"] and state["rules"], "生成模板需要可读的入口和生效规则"
    )
    return {
        "schema": "facts-v1",
        "project": state["project"],
        "input_id": comparison["input_id"],
        "policy_id": comparison["policy_id"],
        "run_id": run_id,
        "facts": {
            key: {"complete": False}
            for key, entry in state["rules"].items()
            if entry["rule"]["check"]["op"] != "manual"
        },
    }


def check_file(state, comparison, path, *, confirmed=False):
    if comparison["status"] in ("EMPTY", "UNAVAILABLE"):
        return {
            **comparison,
            "action": "policy-check",
            "source": "not_evaluated",
            "verdict": "UNKNOWN",
            "inferred": "N/A",
            "demo": False,
        }
    return evaluate(state, comparison, load_json(path, "核验记录"), confirmed=confirmed)


def evaluate(state, comparison, document, *, confirmed=False, demo=False):
    require(
        type(document) is dict
        and set(document)
        == {"schema", "project", "input_id", "policy_id", "run_id", "facts"}
        and document["schema"] == "facts-v1"
        and ident(document["run_id"])
        and type(document["facts"]) is dict,
        "需要 facts-v1 和有效的任务编号",
    )
    require(
        state["project"] == document["project"]
        and fingerprint(state) == document["policy_id"] == comparison["policy_id"],
        "项目或规则基准不匹配",
    )
    require(
        comparison["input_id"] and comparison["input_id"] == document["input_id"],
        "记录与目标入口版本不匹配，请核对运行时快照",
    )
    facts = document["facts"]
    require(facts.keys() <= state["rules"].keys(), "材料含未批准的规则编号")
    items = []
    for ref in comparison["items"]:
        key = ref["id"]
        differences = {}
        check = state["rules"][key]["rule"]["check"]
        verdict, reason = simulate(check, facts.get(key, {}), differences=differences)
        if key not in facts and check["op"] != "manual":
            reason = "缺少该规则的记录"
        items.append({**ref, "result": verdict, "reason": reason, **differences})
    results = {row["result"] for row in items}
    inferred = (
        "FAIL"
        if "FAIL" in results
        else "UNKNOWN"
        if "UNKNOWN" in results
        else "PASS"
        if "PASS" in results
        else "N/A"
    )
    # A known violation survives a document change. Never clear an unresolved change.
    final = (
        inferred
        if (confirmed or demo)
        and (inferred == "FAIL" or comparison["status"] == "MATCH")
        else "UNKNOWN"
    )
    return {
        **comparison,
        "action": "policy-check",
        "demo": demo,
        "run_id": document["run_id"],
        "source": "simulation"
        if demo
        else "operator_confirmed"
        if confirmed
        else "unverified",
        "items": items,
        "inferred": inferred,
        "verdict": final,
    }


def demo_run():
    original = (
        "交付前必须校验报告。\n每一条库存明细必须保留其编号和出现次数。\n".encode()
    )
    shifted = b"<!-- note -->\n" + original
    changed = shifted.split(b"\n", 2)[2]
    a, b = {"item": "A"}, {"item": "B"}
    base = {"project": "inventory", "revision": 0, "rules": {}}
    rules = [
        {
            "id": "W01",
            "lines": [1],
            "when": "交付库存报告",
            "require": "校验同一版本",
            "exceptions": "只检查交付前置条件",
            "evidence": "校验、交付事件",
            "question": "",
            "check": {"op": "before", "prior": "validate", "trigger": "publish"},
        },
        {
            "id": "W02",
            "lines": [2],
            "when": "汇总库存",
            "require": "保留全部明细及出现次数",
            "exceptions": "仅比较编号",
            "evidence": "输入和输出明细",
            "question": "",
            "check": {"op": "multiset", "keys": ["item"]},
        },
    ]
    publish = {"kind": "publish", "subject": "V1"}
    valid = {"kind": "validate", "subject": "V1", "ok": True}
    good = {
        "W01": {"complete": True, "events": [valid, publish]},
        "W02": {"complete": True, "input": [a, b], "output": [b, a]},
    }
    bad = {
        "W01": {"complete": True, "events": [publish]},
        "W02": {"complete": True, "input": [a, b], "output": [b, b]},
    }
    examples = [
        {"rule": k, "facts": v, "expected": expected}
        for group, expected in [(good, "PASS"), (bad, "FAIL")]
        for k, v in group.items()
    ]
    draft = {
        "schema": "draft-v1",
        "input_id": digest(original),
        "rules": rules,
        "examples": examples,
    }
    state = proposal(base, 1, original, draft, ["W01", "W02"])
    shift = compare(state, shifted, lambda _: original)
    comparison = compare(state, changed, lambda _: original)
    doc = {
        "schema": "facts-v1",
        "project": "inventory",
        "input_id": digest(changed),
        "policy_id": fingerprint(state),
        "run_id": "demo",
        "facts": bad,
    }
    result = evaluate(state, comparison, doc, demo=True)
    result["comment_only"] = shift["items"]
    return result
