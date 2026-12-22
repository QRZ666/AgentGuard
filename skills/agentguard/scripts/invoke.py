"""Read-only bridge. Accept only the response to this exact invocation."""

import hashlib
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path


def verify(raw, request_id, argv):
    envelope = json.loads(raw)
    if not isinstance(envelope, dict) or envelope.get("request_id") != request_id:
        raise ValueError("请求编号不匹配")
    result = envelope.get("result")
    allowed = {argv[0]} if argv else set()
    if "policy" in allowed and (
        "--demo" in argv
        or any(x == "--facts" or x.startswith("--facts=") for x in argv)
    ):
        allowed.add("policy-check")
    if (
        not isinstance(result, dict)
        or result.get("schema") != 1
        or result.get("action") not in allowed
    ):
        raise ValueError("报告类型不匹配")
    canonical = json.dumps(
        [request_id, argv, result], sort_keys=True, separators=(",", ":")
    ).encode()
    if hashlib.sha256(canonical).hexdigest() != envelope.get("report_id"):
        raise ValueError("报告编号不匹配")
    return result


def main(argv):
    here = Path(__file__).resolve()
    binding = here.with_name("python-path")
    python = (
        Path(binding.read_text().strip())
        if binding.is_file()
        else here.parents[3] / ".venv/bin/python"
    )
    if not python.is_absolute() or not python.is_file():
        raise ValueError("Core 不可用，请重新绑定本地环境")
    request_id = secrets.token_hex(16)
    response = subprocess.run(
        [str(python), "-I", "-m", "agentguard.review", *argv],
        env={**os.environ, "AGENTGUARD_REQUEST_ID": request_id},
        capture_output=True,
        timeout=60,
        check=False,
    )
    if response.returncode:
        print("未完成检查。请核对路径、输入版本和请求参数。", file=sys.stderr)
        return 2 if response.returncode == 2 else 1
    result = verify(response.stdout, request_id, argv)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, TypeError, RecursionError, subprocess.TimeoutExpired):
        sys.exit("未完成检查。Core 不可用、超时或返回的报告未通过核对。")
