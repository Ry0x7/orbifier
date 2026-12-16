"""
discord_db.py – DiscordGamesDB class and database search mode.
"""

from pathlib import Path
import re
import sys
import time

from . import cache, config, textmatch
from .ui import (
    Colors, print_color, print_boxed_title,
    loading_animation, ask_confirm,
)
from .net import fetch_json
from .errors import NetworkError, DatabaseLoadError

# Known Windows executables for Discord app IDs whose public detectable entry
# has no usable win32 executable yet.
KNOWN_DISCORD_EXECUTABLES: dict[str, str] = {
    "1451409609632911453": "Marathon.exe",
}

# Executables that are launchers, anti-cheat bootstrappers, installers, crash
# reporters, or non-game extras rather than the main game binary.
_SKIP_EXE_PATTERNS = (
    '_be.exe', '_eac.exe', 'start_protected_game', 'easyanticheat',
    'anticheat', 'battleye', 'eac_eos', 'launcher', 'unins',
    'crash', 'bugsplat', 'report', 'update', 'setup', 'install',
    'redist', 'prereq', 'bootstrap', 'artbook', 'soundtrack', 'advguide',
)
_SKIP_EXE_TOKEN_RE = re.compile(
    r"(?<![a-z0-9])eac(?![a-z0-9])|[_-]be(?:\.exe)?$",
    re.IGNORECASE,
)
# Never usable as a fallback: installers, redistributables, and uninstallers.
# Anti-cheat names such as ``*_be.exe`` are NOT listed here: when Discord's
# entry lists only that process (e.g. ARK: Survival Ascended), it is the one
# Discord detects.
_NEVER_EXE_PATTERNS = (
    'unins', 'setup', 'install', 'redist', 'prereq', 'vcredist', 'dotnetfx',
)

# Secondary/non-default executables: deprioritized below clean main-game exes,
# but still kept as a fallback if nothing better exists.
_SECONDARY_EXE_TOKEN_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    r"test|dev|debug|staging|profile|ptr|pts|beta|demo|trial|"
    r"server|dedicated|editor|benchmark|config|helper|tool|tools|sdk|manual|guide|ost"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)


def is_skipped_exe(name: str) -> bool:
    """True when *name* looks like a launcher, anti-cheat, installer, or extra."""
    lower = (name or "").replace("\\", "/").lower()
    if not lower:
        return True
    if any(p in lower for p in _SKIP_EXE_PATTERNS):
        return True
    base = lower.rsplit("/", 1)[-1]
    return bool(_SKIP_EXE_TOKEN_RE.search(base))


def is_secondary_exe(name: str) -> bool:
    """True when *name* looks like a test, dev, server, or helper build."""
    lower = (name or "").replace("\\", "/").lower()
    if not lower:
        return False
    return bool(_SECONDARY_EXE_TOKEN_RE.search(lower))


class DiscordGamesDB:
    """Loads and searches the Discord-detectable games database."""

    def __init__(
        self,
        *,
        use_cache: bool = False,
        force_refresh: bool = False,
        quiet: bool = False,
    ):
        self.games: list = []
        self.source: str | None = None
        self._use_cache = bool(use_cache)
        self._force_refresh = bool(force_refresh)
        self._quiet = bool(quiet)
        self._load()

    def _say(self, text: str, color=Colors.WHITE, bold: bool = False) -> None:
        if not self._quiet:
            print_color(text, color, bold=bold)

    def _load(self):
        """Load games from local disk cache (when enabled), Discord API, or GitHub backup."""
        if self._use_cache and not self._force_refresh:
            cached = cache.read_cache("discord_games", cache.DB_CACHE_TTL_S)
            if isinstance(cached, list) and cached:
                self.games = cached
                self.source = "Cache"
                return

        self._say("\n[*] Loading the game database...", Colors.YELLOW)
        if self._load_from_discord_api():
            if self._use_cache:
                cache.write_cache("discord_games", self.games)
            return
        self._say("[!] Discord API unavailable. Using the GitHub backup...", Colors.YELLOW)
        if self._load_from_github():
            if self._use_cache:
                cache.write_cache("discord_games", self.games)
            return
        raise DatabaseLoadError("Could not load the game database from any source.")

    def _load_from_discord_api(self) -> bool:
        try:
            if not self._quiet:
                loading_animation("Connecting to Discord API", 1.0)
            self.games = fetch_json(config.DISCORD_API_URL, headers=config.DISCORD_HEADERS)
            self.source = "Discord API"
            self._say(f"[OK] Loaded {len(self.games):,} games from the Discord API.", Colors.GREEN, bold=True)
            return True
        except NetworkError as e:
            self._say(f"[!] Discord API unavailable: {e}", Colors.YELLOW)
            return False

    def _load_from_github(self) -> bool:
        try:
            if not self._quiet:
                loading_animation("Fetching GitHub backup", 1.0)
            self.games = fetch_json(config.GITHUB_BACKUP_URL, timeout=config.REQUEST_TIMEOUT_LONG)
            self.source = "GitHub backup"
            self._say(f"[OK] Loaded {len(self.games):,} games from the GitHub backup.", Colors.GREEN, bold=True)
            return True
        except NetworkError as e:
            self._say(f"[ERROR] GitHub backup failed: {e}", Colors.RED)
            return False

    def search_games(self, query: str) -> list:
        """Search for games by name or alias, returning up to MAX_SEARCH_RESULTS matches.

        Case, punctuation and symbols (®, ™, :, -, ...) are ignored, and the
        query words don't need to be adjacent. Results are ranked: exact name,
        exact alias, name prefix, name contains, alias contains, then name /
        alias containing every query word. Ties keep database order, and the
        cap is applied after ranking.
        """
        scored: dict = {}
        for idx, game in enumerate(self.games):
            tier = self._match_tier(query, game)
            if tier is None:
                continue
            game_id = game.get('id')
            if game_id not in scored or tier < scored[game_id][0]:
                scored[game_id] = (tier, idx, game)
        ranked = sorted(scored.values(), key=lambda item: (item[0], item[1]))
        return [game for _, _, game in ranked][:config.MAX_SEARCH_RESULTS]

    @staticmethod
    def _match_tier(query: str, game: dict) -> int | None:
        """Rank tier of *game* for *query* (lower is better), or None if no match."""
        name_score = textmatch.match_score(query, game.get('name', ''))
        alias_score = textmatch.best_score(query, list(game.get('aliases', []) or []))
        if name_score == textmatch.EXACT:
            return 0
        if alias_score == textmatch.EXACT:
            return 1
        if name_score == textmatch.PREFIX:
            return 2
        if name_score in (textmatch.CONTAINS, textmatch.COMPACT):
            return 3
        if alias_score in (textmatch.PREFIX, textmatch.CONTAINS, textmatch.COMPACT):
            return 4
        if name_score == textmatch.TOKENS:
            return 5
        if alias_score == textmatch.TOKENS:
            return 6
        return None

    # ── executable helpers ────────────────────────────────────────────────────
    _SKIP_EXE_PATTERNS = list(_SKIP_EXE_PATTERNS)

    def _filter_win32_exes(self, game: dict, skip_patterns: bool = True) -> list:
        candidates, seen = [], set()
        for idx, exe in enumerate(game.get('executables', [])):
            if not isinstance(exe, dict) or exe.get('os') != 'win32':
                continue
            name = exe.get('name', '')
            if name.startswith('>'):
                name = name[1:]
            name = name.replace('\\', '/').strip()
            if not name:
                continue
            if skip_patterns and (exe.get('is_launcher') or is_skipped_exe(name)):
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            if skip_patterns:
                rank = (
                    bool(exe.get('arguments')),
                    is_secondary_exe(name),
                    idx,
                )
                candidates.append((rank, name))
            else:
                candidates.append((idx, name))

        if candidates:
            if skip_patterns:
                candidates.sort(key=lambda item: item[0])
            return [name for _, name in candidates]

        if skip_patterns:
            # Everything was filtered out, so the skip patterns would leave
            # the game with no executable at all. Discord detects the process
            # names in its own list, so fall back to the least-bad entries.
            fallback = self._fallback_win32_exes(game)
            if fallback:
                return fallback

        known = KNOWN_DISCORD_EXECUTABLES.get(str(game.get('id', '')))
        return [known] if known else []

    @staticmethod
    def _fallback_win32_exes(game: dict) -> list:
        """Windows exes kept when the normal skip filter removes every entry.

        Honors Discord's ``is_launcher`` flag and drops installers and
        redistributables, but keeps anti-cheat bootstrappers and names that
        only contain a skip word (``crash`` in ``crashbandicoot4.exe``).
        """
        found, seen = [], set()
        for exe in game.get('executables', []):
            if not isinstance(exe, dict) or exe.get('os') != 'win32':
                continue
            if exe.get('is_launcher'):
                continue
            name = str(exe.get('name', '')).replace('\\', '/').strip()
            if name.startswith('>'):
                name = name[1:]
            base = name.lower().rsplit('/', 1)[-1]
            if not name or any(p in base for p in _NEVER_EXE_PATTERNS):
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            found.append((bool(exe.get('arguments')), is_secondary_exe(name), len(found), name))
        found.sort(key=lambda item: item[:3])
        return [item[3] for item in found]

    def get_win32_executable(self, game: dict) -> str | None:
        candidates = self._filter_win32_exes(game, skip_patterns=True)
        return candidates[0] if candidates else None

    def get_all_executables(self, game: dict) -> list:
        return self._filter_win32_exes(game, skip_patterns=False)

    def get_game_by_app_id(self, app_id) -> dict | None:
        """Return the game whose Discord application id matches *app_id*."""
        if app_id is None:
            return None
        key = str(app_id)
        for game in self.games:
            if str(game.get("id")) == key:
                return game
        return None

    def get_game_by_steam_app_id(self, steam_app_id) -> dict | None:
        """Return the game whose third_party_skus includes Steam *steam_app_id*."""
        if steam_app_id is None:
            return None
        key = str(steam_app_id).strip()
        if not key:
            return None
        fallback = None
        for game in self.games:
            for sku in game.get("third_party_skus") or ():
                if (isinstance(sku, dict)
                        and str(sku.get("distributor", "")).lower() == "steam"
                        and str(sku.get("id", "")) == key):
                    if self.get_win32_executable(game):
                        return game
                    if fallback is None:
                        fallback = game
                    break
        return fallback


# ── Interactive UI ────────────────────────────────────────────────────────────

def _default_output_dir() -> Path | None:
    raw = str(getattr(config, "OUTPUT_DIR", "") or "").strip()
    return Path(raw).expanduser() if raw else None


def _pick_discord_game(db: DiscordGamesDB, query: str) -> tuple[dict | None, str]:
    """Search the Discord DB and let the user choose a game or delete action.

    Returns ``(game, action)`` where *action* is ``"launch"`` or ``"delete"``.
    """
    loading_animation(f"Searching for '{query}'", 0.8)
    exact = db.get_game_by_app_id(query) if query.isdigit() else None
    matches = [exact] if exact is not None else db.search_games(query)
    if not matches:
        print_color(f"\n[!] No games match \"{query}\". Try a shorter name or an abbreviation.",
                    Colors.YELLOW)
        return None, "launch"

    found = f"{len(matches)} {'game' if len(matches) == 1 else 'games'}"
    print(f"\n{Colors.BOLD}{Colors.GREEN}Found {found}:{Colors.RESET}")
    for idx, game in enumerate(matches, 1):
        name = game.get('name', 'Unknown')
        game_id = game.get('id', 'N/A')
        exe = db.get_win32_executable(game) or "no win32 exe"
        print(
            f"  {Colors.BOLD}{Colors.CYAN}{idx:2d}.{Colors.RESET} "
            f"{Colors.WHITE}{name}{Colors.RESET} "
            f"{Colors.GRAY}[{game_id}] · {exe}{Colors.RESET}"
        )
    print()

    raw = input(
        f"{Colors.BOLD}Launch{Colors.RESET} [1-{len(matches)}], "
        "d <num> delete, or b back: "
    ).strip()
    if raw.lower() in ('back', 'b', ''):
        return None, "launch"

    action = "launch"
    parts = raw.split()
    if len(parts) == 2 and parts[0].lower() in ("d", "del", "delete"):
        action = "delete"
        raw_idx = parts[1]
    else:
        raw_idx = raw

    try:
        idx = int(raw_idx)
        if not 1 <= idx <= len(matches):
            raise ValueError
    except ValueError:
        print_color(f"[ERROR] Choose a number from 1 to {len(matches)}.", Colors.RED)
        return None, "launch"
    return matches[idx - 1], action


def _resolve_discord_exe(db: DiscordGamesDB, game: dict) -> str | None:
    """Return the primary exe, prompting the user if none found."""
    exe_name = db.get_win32_executable(game)
    if exe_name:
        return exe_name
    print_color("\n[!] No Windows executable for this game. "
                "It may not have a Windows build.", Colors.YELLOW)
    exe_name = input(f"{Colors.BOLD}Executable name{Colors.RESET} (blank to cancel): ").strip()
    if not exe_name:
        print_color("[!] Launch cancelled.", Colors.YELLOW)
        return None
    return exe_name


def database_mode(
    db: DiscordGamesDB,
    faker,
    *,
    tracker=None,
    session_store=None,
    minutes: float | None = None,
    auto_close: bool | None = None,
    output_dir: Path | None = None,
) -> None:
    """Search Discord's detectable game database and launch or delete quickly."""
    print_boxed_title("GAME DATABASE", width=54, color=Colors.CYAN)
    print_color(f"[*] {db.source} · {len(db.games):,} games (name, abbreviation, or Discord app ID).", Colors.GRAY)

    out_dir = output_dir if output_dir is not None else _default_output_dir()
    while True:
        query = input(f"\n{Colors.BOLD}Search{Colors.RESET} (b = back): ").strip()
        if query.lower() in ('back', 'b', ''):
            return

        selected, action = _pick_discord_game(db, query)
        if not selected:
            continue

        exe_name = _resolve_discord_exe(db, selected)
        if not exe_name:
            continue

        try:
            faker.game_path(exe_name, out_dir)
        except ValueError as e:
            print_color(f"[ERROR] {e}", Colors.RED)
            continue

        if action == "delete":
            res = faker.delete_fake_game(exe_name, output_dir=out_dir)
            if res.get("executable") and res["executable"][1]:
                print_color(f"[OK] Deleted game file: {res['executable'][0]}", Colors.GREEN)
            else:
                print_color("[!] No game file found to delete.", Colors.YELLOW)
            continue

        mins = float(config.QUEST_MINUTES if minutes is None else minutes)
        close = bool(config.AUTO_CLOSE if auto_close is None else auto_close)
        duration_s = max(1.0, mins * 60.0)
        start_time = time.time()

        result = faker.create_fake_game(exe_name, output_dir=out_dir)
        if not result:
            continue

        control_file = (
            session_store.new_control_file(selected.get("name") or result.stem)
            if session_store is not None
            else None
        )
        launch_kwargs = {
            "duration_s": duration_s,
            "start_time": start_time,
            "auto_close": close,
            "announce": False,
        }
        if control_file is not None:
            launch_kwargs["control_file"] = control_file
        proc = faker.launch_executable(result, **launch_kwargs)
        if not proc:
            continue

        cleanup_root = out_dir if out_dir is not None else faker.desktop_path / config.FAKE_EXE_DIR
        helpers = tuple(faker.owned_helpers(result.resolve().parent))
        if tracker is not None:
            extra_kw = {}
            if control_file is not None:
                extra_kw["control_file"] = control_file
                extra_kw["wall_started"] = start_time
            tracker.add(
                result.name,
                proc,
                result,
                duration_s=duration_s,
                auto_close=close,
                cleanup_root=cleanup_root,
                cleanup_files=helpers,
                self_destruct_delay_s=config.self_destruct_delay_s(),
                **extra_kw,
            )

        rec_id = None
        if session_store is not None and getattr(proc, "pid", None):
            rec = session_store.register(
                name=selected.get("name") or result.stem,
                exe_path=result,
                pid=proc.pid,
                duration_s=duration_s,
                started=start_time,
                auto_close=close,
                control_file=control_file,
                cleanup_root=cleanup_root,
                cleanup_files=helpers,
                kind="db",
            )
            rec_id = rec.id

        id_tag = f"#{rec_id} " if rec_id is not None else ""
        ac_text = "auto-close ON" if close else "auto-close OFF"
        print_color(
            f"[OK] {id_tag}{selected.get('name')} running as {result.name} "
            f"({mins:g}m, {ac_text}).",
            Colors.GREEN,
            bold=True,
        )
