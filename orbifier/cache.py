"""cache.py – Lightweight atomic JSON disk cache for Orbifier.

Stores timestamped JSON envelopes under ``%LOCALAPPDATA%\\Orbifier\\cache``
(or ``~/.orbifier/cache``), overridable via ``ORBIFIER_CACHE_DIR``.
Read/write failures are tolerated cleanly so caching never breaks the app.
"""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from pathlib import Path

DB_CACHE_TTL_S = 3600
QUEST_BOARD_CACHE_TTL_S = 300


def cache_dir() -> Path:
    """Return the active cache directory."""
    override = os.environ.get("ORBIFIER_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "Orbifier" / "cache"
    return Path.home() / ".orbifier" / "cache"


def _cache_path(name: str) -> Path:
    clean = str(name or "").strip()
    if not clean or "/" in clean or "\\" in clean or clean in (".", ".."):
        raise ValueError(f"Invalid cache name: {name!r}")
    filename = clean if clean.endswith(".json") else f"{clean}.json"
    return cache_dir() / filename


def atomic_write_json(
    path: Path,
    payload: object,
    *,
    indent: int | None = None,
) -> Path:
    """Write *payload* as UTF-8 JSON to *path* atomically via a temp file."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = (
        json.dumps(payload, indent=indent) + "\n"
        if indent is not None
        else json.dumps(payload, separators=(",", ":"))
    )
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        # Windows readers can briefly hold a handle while polling a JSON file.
        for attempt in range(4):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.01)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def read_cache(name: str, max_age_s: float) -> object | None:
    """Return cached data for *name* if present and fresher than *max_age_s*."""
    if isinstance(max_age_s, bool) or not isinstance(max_age_s, (int, float)):
        return None
    if not math.isfinite(max_age_s) or max_age_s <= 0:
        return None
    path = _cache_path(name)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or "saved_at" not in raw or "data" not in raw:
        return None
    saved_at = raw["saved_at"]
    if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
        return None
    if not math.isfinite(saved_at):
        return None
    if (time.time() - float(saved_at)) > max_age_s:
        return None
    return raw["data"]


def write_cache(name: str, data: object) -> Path | None:
    """Atomically save *data* under *name*; return its path or None on failure."""
    path = _cache_path(name)
    envelope = {"saved_at": time.time(), "data": data}
    try:
        return atomic_write_json(path, envelope)
    except (OSError, TypeError, ValueError):
        return None


def clear_cache(name: str | None = None) -> None:
    """Remove one cache entry, or all cache files when *name* is None."""
    if name is not None:
        try:
            _cache_path(name).unlink(missing_ok=True)
        except OSError:
            pass
        return
    directory = cache_dir()
    if not directory.is_dir():
        return
    try:
        entries = list(directory.iterdir())
    except OSError:
        return
    for entry in entries:
        if entry.is_file() and entry.suffix in (".json", ".tmp"):
            try:
                entry.unlink(missing_ok=True)
            except OSError:
                pass
