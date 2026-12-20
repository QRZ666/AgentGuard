"""Install a local copy, binding it to this project's Python environment."""

import os
import shutil
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
source = root / "skills/agentguard"
dest = (
    Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()
    / "skills/agentguard"
)
python = root / ".venv/bin/python"
if not python.is_file():
    sys.exit("请先安装本地 .venv 和 AgentGuard Core")
if dest.exists() or dest.is_symlink():
    sys.exit("已存在同名 Skill，未覆盖")
shutil.copytree(
    source, dest, ignore=shutil.ignore_patterns("__pycache__", "python-path")
)
(dest / "scripts/python-path").write_text(str(python) + "\n")
print(dest)
