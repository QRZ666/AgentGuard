"""Use the installed AgentGuard interpreter; never execute a target Skill."""

import os
import sys
from pathlib import Path

here = Path(__file__).resolve()
binding = here.with_name("python-path")
python = (
    Path(binding.read_text().strip())
    if binding.is_file()
    else here.parents[3] / ".venv/bin/python"
)
if not python.is_absolute() or not python.is_file():
    sys.exit("AgentGuard Core 不可用，请重新绑定本地环境。本次检查未完成。")
os.execv(str(python), [str(python), "-I", "-m", "agentguard.review", *sys.argv[1:]])
