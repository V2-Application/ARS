"""
This server's own settings, kept in its backend/.env.

Several ARS servers (prod, developer PCs) share one database, but a few values
must differ per machine:
  * SCHEDULERS_ENABLED          — whether this server runs scheduled work
  * SNOWFLAKE_PRIVATE_KEY_PATH  — where this server's Snowflake key file is

Settings → Snowflake edits both through write_values(), on
the server that serves the page. The values are read straight from the file on
every call (read_value / read_bool), so a save, or a hand edit of .env, applies
without a restart and without the cached Settings object. As in pydantic
settings, a process environment variable wins over the file.
"""
import os
import socket
import threading
from typing import Any, Dict, List, Optional

from dotenv import dotenv_values

# __file__ = backend/app/core/server_env.py → backend/
BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ENV_FILE = os.path.join(BACKEND_ROOT, ".env")

SCHEDULERS_KEY = "SCHEDULERS_ENABLED"
SNOWFLAKE_KEY_PATH_KEY = "SNOWFLAKE_PRIVATE_KEY_PATH"

_TRUE = {"1", "true", "yes", "on", "y", "t"}
_FALSE = {"0", "false", "no", "off", "n", "f"}
_write_lock = threading.Lock()


def host_name() -> str:
    try:
        return socket.gethostname()
    except Exception:
        return "unknown"


def _file_values() -> Dict[str, Optional[str]]:
    if not os.path.exists(ENV_FILE):
        return {}
    try:
        return dict(dotenv_values(ENV_FILE, encoding="utf-8"))
    except Exception:
        return {}


def source(key: str) -> str:
    """Where `key` comes from: 'process' (environment variable — the file can't
    change it), 'env_file', or 'unset'."""
    if key in os.environ:
        return "process"
    return "env_file" if _file_values().get(key) is not None else "unset"


def read_value(key: str) -> Optional[str]:
    if key in os.environ:
        return os.environ[key]
    return _file_values().get(key)


def parse_bool(value: Optional[str], default: bool) -> bool:
    if value is None:
        return default
    s = str(value).strip().lower()
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    return default


def read_bool(key: str, default: bool) -> bool:
    return parse_bool(read_value(key), default)


def format_value(value: Any) -> str:
    """Quote a value only if it would break a bare KEY=VAL line. Windows paths
    stay bare (inside double quotes \\t, \\n … would become escapes)."""
    s = "" if value is None else str(value)
    if s == "":
        return ""
    needs_quote = any(c in s for c in (" ", "\t", "#", '"', "'", "$"))
    if needs_quote:
        escaped = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return s


def write_values(updates: Dict[str, Any]) -> str:
    """Set keys in backend/.env, keeping every other line (comments, blanks,
    other keys). Creates the file if missing. Returns the file path."""
    for k, v in updates.items():
        if "\n" in str(k) or "\r" in str(k) or "\n" in str(v or "") or "\r" in str(v or ""):
            raise ValueError(f"{k}: line breaks are not allowed in .env values")
    with _write_lock:
        lines: List[str] = []
        if os.path.exists(ENV_FILE):
            with open(ENV_FILE, "r", encoding="utf-8") as f:
                lines = f.readlines()

        seen: set = set()
        out: List[str] = []
        for line in lines:
            stripped = line.lstrip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                out.append(line)
                continue
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                if key not in seen:                 # one line per key
                    out.append(f"{key}={format_value(updates[key])}\n")
                seen.add(key)
            else:
                out.append(line)

        missing = [k for k in updates.keys() if k not in seen]
        if missing:
            if out and not out[-1].endswith("\n"):
                out.append("\n")
            if out and out[-1].strip() != "":
                out.append("\n")
            out.append("# --- Updated by Settings UI ---\n")
            for k in missing:
                out.append(f"{k}={format_value(updates[k])}\n")

        with open(ENV_FILE, "w", encoding="utf-8") as f:
            f.writelines(out)

    # Keep the cached Settings object in step with the file.
    try:
        from app.core.config import get_settings
        get_settings.cache_clear()
    except Exception:
        pass
    return ENV_FILE
