"""Where the CLI keeps its session: ``$WEANLOG_CONFIG_DIR`` or ``~/.config/weanlog``.

``session.json`` holds the client ID and the rotating refresh token (owner-only permissions).
The password is never stored: ``login`` signs in once, and later runs refresh the session.
If a refresh fails (for example after a long gap), run ``login`` again, or set
``WEANLOG_EMAIL`` and ``WEANLOG_PASSWORD`` so unattended runs can sign in themselves.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def config_dir() -> Path:
    env = os.environ.get("WEANLOG_CONFIG_DIR")
    if env:
        return Path(env)
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "weanlog"


def session_path() -> Path:
    return config_dir() / "session.json"


def load_session() -> dict[str, Any]:
    try:
        data = json.loads(session_path().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_session(data: dict[str, Any]) -> Path:
    path = session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.chmod(0o600)
    tmp.replace(path)
    return path


def clear_session() -> bool:
    try:
        session_path().unlink()
        return True
    except FileNotFoundError:
        return False
