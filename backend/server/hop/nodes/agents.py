"""When a machine counts as online, and which agent version is current."""
from __future__ import annotations

import ast
import re
from pathlib import Path


ONLINE_SECONDS = 95
REGISTER_SECONDS = 900


def parse_semver(raw: str | None) -> tuple[int, int, int]:
    """Parse a major.minor.patch agent version string into a sortable tuple."""
    if not isinstance(raw, str):
        return (0, 0, 0)
    m = re.match(r'\s*v?(\d+)\.(\d+)(?:\.(\d+))?', raw)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def read_latest_agent_version(agent_path: Path) -> str:
    """Read the authoritative VERSION constant directly from agent.py."""
    try:
        tree = ast.parse(agent_path.read_text(encoding='utf-8'))
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == 'VERSION' for t in stmt.targets
            ):
                val = ast.literal_eval(stmt.value)
                if isinstance(val, str) and re.fullmatch(r'\d+(?:\.\d+){1,2}', val.strip()):
                    return val.strip()
    except Exception:
        pass
    return ''
