"""Settings for local scripts.

Locally, secrets like RAILRADAR_API_KEY live in a git-ignored `.env` file.
On AWS they come from Lambda environment variables instead.
"""

import os
from pathlib import Path


def load_env_file(path: str | Path) -> None:
    """Read KEY=VALUE lines from `path` into os.environ.

    Skips blank lines and # comments, strips optional quotes, and never
    overrides a variable that is already set. A missing file is fine.
    """
    path = Path(path)
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        key, value = key.strip(), value.strip().strip("'\"")
        os.environ.setdefault(key, value)
