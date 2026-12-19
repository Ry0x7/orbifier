"""
orbifier – central configuration.

Reads user-editable values from the root-level ``settings.py``.
If a value is missing there, the default defined below is used.
Internal-only constants (API URLs, headers, timeouts) live here
and are NOT exposed in settings.py.
"""

import importlib
import math
import sys

from . import user_settings

# ── Load user settings (root-level settings.py) ──────────────────────────────
# This lets the user edit a single, visible file at the project root.
try:
    import settings as _user  # root-level settings.py
except ImportError:
    _user = None  # no user settings file – use all defaults

# Values saved from the SETTINGS screen win over settings.py.
_overrides: dict = user_settings.load_overrides()
# The settings.py/default values, kept so RESET can restore them.
_BASE: dict = {}


def _get(name: str, default):
    """Return the stored override, else the settings.py value, else *default*."""
    base = getattr(_user, name, default) if _user else default
    _BASE[name] = base
    return _overrides.get(name, base)


# ── App identity ──────────────────────────────────────────────────────────────
VERSION   = _get("VERSION",   "1.13.0")
DEVELOPER = _get("DEVELOPER", "Ry0x7")

# ── GitHub repo ───────────────────────────────────────────────────────────────
GITHUB_REPO_OWNER = _get("GITHUB_REPO_OWNER", "Ry0x7")
GITHUB_REPO_NAME  = _get("GITHUB_REPO_NAME",  "orbifier")
REPO_URL          = f"https://github.com/{GITHUB_REPO_OWNER}/{GITHUB_REPO_NAME}"

# ── Support ───────────────────────────────────────────────────────────────────
KOFI_URL = "https://ko-fi.com/ry0x7"

# ── Network endpoints (internal – not in settings.py) ─────────────────────────
DISCORD_API_URL           = "https://discord.com/api/v9/applications/detectable"
DISCORD_QUEST_API_URL     = "https://api.discordquest.com/api/quests"
DISCORD_QUEST_REGIONS_URL = "https://api.discordquest.com/api/regions"
GITHUB_BACKUP_URL         = (
    "https://gist.githubusercontent.com/Cynosphere/"
    "c1e77f77f0e565ddaac2822977961e76/raw/gameslist.json"
)
STEAMCMD_API_URL          = "https://api.steamcmd.net/v1/info"
STEAM_STORE_SEARCH_URL    = "https://store.steampowered.com/api/storesearch"

# ── HTTP settings (internal) ─────────────────────────────────────────────────
REQUEST_TIMEOUT      = 10
REQUEST_TIMEOUT_LONG = 20
QUEST_API_TIMEOUT    = 20
QUEST_CACHE_SECONDS  = 300

DISCORD_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept":          "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer":         "https://discord.com/",
    "Origin":          "https://discord.com",
}

# ── UI / UX (user-editable via settings.py) ───────────────────────────────────
SLEEP_SHORT        = _get("SLEEP_SHORT",        1.0)
SLEEP_LONG         = _get("SLEEP_LONG",         2.0)
FAKE_EXE_DIR       = _get("FAKE_EXE_DIR",       "Win64")
MAX_SEARCH_RESULTS = _get("MAX_SEARCH_RESULTS", 50)
QUEST_MINUTES      = _get("QUEST_MINUTES",      15)  # countdown shown in ACTIVE QUESTS
# Legacy SELF_DESTRUCT_DELAY in an old settings.py still works as the fallback.
REMAINING_TIME_DELAY = _get(
    "REMAINING_TIME_DELAY",
    getattr(_user, "SELF_DESTRUCT_DELAY", 15) if _user else 15,
)  # extra remaining-time seconds after 00:00 before the process auto-closes
AUTO_CLOSE         = _get("AUTO_CLOSE",         True)
AUTO_CLEAN         = _get("AUTO_CLEAN",         True)
CLOSE_QUESTS_ON_EXIT = _get("CLOSE_QUESTS_ON_EXIT", True)
OUTPUT_DIR           = _get("OUTPUT_DIR",           "")  # blank = Desktop\<FAKE_EXE_DIR>
CHECK_UPDATES        = _get("CHECK_UPDATES",        True)


def apply_overrides(values: dict) -> None:
    """Apply validated settings to the live module attributes."""
    normalized = user_settings.validate(values)
    for key, value in normalized.items():
        globals()[key] = value
        _overrides[key] = value


def remaining_time_delay_s() -> float:
    """Extra seconds between the quest countdown hitting 00:00 and auto-close.

    The delay rides alongside ``duration_s`` (which stays the clean quest
    time) so a 15-minute quest closes at 15m15s without anyone
    typing 15.25 minutes. Hand-edited junk falls back to the 15s default.
    """
    try:
        value = float(REMAINING_TIME_DELAY)
    except (TypeError, ValueError):
        return 15.0
    if not math.isfinite(value):
        return 15.0
    return max(0.0, min(value, 3600.0))


def reset_overrides() -> None:
    """Drop every override and restore the settings.py/default values."""
    _overrides.clear()
    for key in user_settings.SETTINGS_KEYS:
        if key in _BASE:
            globals()[key] = _BASE[key]
