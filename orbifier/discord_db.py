"""
discord_db.py – DiscordGamesDB class and database search mode.
"""

import re
import sys
import time

from . import config, textmatch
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

    def __init__(self):
        self.games: list = []
        self.source: str | None = None
        self._load()

    def _load(self):
        """Load games from Discord API or GitHub backup."""
        print_color("\n[*] Loading the game database...", Colors.YELLOW)
        if self._load_from_discord_api():
            return
        print_color("[!] Discord API unavailable. Using the GitHub backup...", Colors.YELLOW)
        if self._load_from_github():
            return
        raise DatabaseLoadError("Could not load the game database from any source.")

    def _load_from_discord_api(self) -> bool:
        try:
            loading_animation("Connecting to Discord API", 1.0)
            self.games = fetch_json(config.DISCORD_API_URL, headers=config.DISCORD_HEADERS)
            self.source = "Discord API"
            print_color(f"[OK] Loaded {len(self.games):,} games from the Discord API.", Colors.GREEN, bold=True)
            return True
        except NetworkError as e:
            print_color(f"[!] Discord API unavailable: {e}", Colors.YELLOW)
            return False

    def _load_from_github(self) -> bool:
        try:
            loading_animation("Fetching GitHub backup", 1.0)
            self.games = fetch_json(config.GITHUB_BACKUP_URL, timeout=config.REQUEST_TIMEOUT_LONG)
            self.source = "GitHub backup"
            print_color(f"[OK] Loaded {len(self.games):,} games from the GitHub backup.", Colors.GREEN, bold=True)
            return True
        except NetworkError as e:
            print_color(f"[ERROR] GitHub backup failed: {e}", Colors.RED)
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

        known = KNOWN_DISCORD_EXECUTABLES.get(str(game.get('id', '')))
        return [known] if known else []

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

def _pick_discord_game(db: DiscordGamesDB, query: str) -> dict | None:
    """Search the Discord DB and let the user choose a game."""
    loading_animation(f"Searching for '{query}'", 0.8)
    matches = db.search_games(query)
    if not matches:
        print_color(f"\n[!] No games match \"{query}\". Try a shorter name or an abbreviation.",
                    Colors.YELLOW)
        time.sleep(config.SLEEP_LONG)
        return None

    found = f"{len(matches)} {'game' if len(matches) == 1 else 'games'}"
    print(f"\n{Colors.BOLD}{Colors.GREEN}Found {found}:{Colors.RESET}\n")
    print(f"{Colors.GRAY}{'─' * 75}{Colors.RESET}")
    for idx, game in enumerate(matches, 1):
        name    = game.get('name', 'Unknown')
        game_id = game.get('id', 'N/A')
        aliases = game.get('aliases', [])
        print(f"{Colors.BOLD}{Colors.CYAN}{idx:2d}.{Colors.RESET} {Colors.WHITE}{name}{Colors.RESET}"
              f"  {Colors.GRAY}[app ID {game_id}]{Colors.RESET}")
        if aliases:
            alias_str = ', '.join(aliases[:3])
            if len(aliases) > 3:
                alias_str += f" (+{len(aliases) - 3} more)"
            print(f"    {Colors.GRAY}Aliases: {alias_str}{Colors.RESET}")
        if idx < len(matches):
            print(f"{Colors.GRAY}{'─' * 75}{Colors.RESET}")
    print()

    raw = input(f"{Colors.BOLD}Select a game{Colors.RESET} [1-{len(matches)}] "
                "(b = back): ").strip()
    if raw.lower() in ('back', 'b', ''):
        return None
    try:
        idx = int(raw)
        if not 1 <= idx <= len(matches):
            raise ValueError
    except ValueError:
        print_color(f"\n[ERROR] Choose a number from 1 to {len(matches)}.", Colors.RED)
        time.sleep(config.SLEEP_SHORT)
        return None
    return matches[idx - 1]


def _resolve_discord_exe(db: DiscordGamesDB, game: dict) -> str | None:
    """Return the primary exe, prompting the user if none found."""
    exe_name = db.get_win32_executable(game)
    if exe_name:
        return exe_name
    print_color("\n[!] No Windows executable for this game. "
                "It may not have a Windows build.", Colors.YELLOW)
    if ask_confirm("Enter an executable name instead", allow_delete=False):
        exe_name = input(f"{Colors.BOLD}Executable name:{Colors.RESET} ").strip()
        if not exe_name:
            print_color("\n[!] Launch cancelled.", Colors.YELLOW)
            time.sleep(config.SLEEP_SHORT)
            return None
        return exe_name
    return None


def database_mode(db: DiscordGamesDB, faker) -> None:
    """Search Discord's detectable game database."""
    print_boxed_title("GAME DATABASE", width=50, color=Colors.CYAN)
    print_color(f"[*] Source: {db.source} · {len(db.games):,} games.", Colors.CYAN)
    print_color("[*] Search by game name or abbreviation.", Colors.CYAN)
    print_color("[*] Examples: PUBG, Fortnite, League, Valorant, Minecraft", Colors.GRAY)
    print()

    query = input(f"{Colors.BOLD}Search{Colors.RESET} (b = back): ").strip()
    if query.lower() in ('back', 'b', ''):
        return

    selected = _pick_discord_game(db, query)
    if not selected:
        return

    loading_animation("Reading game data", 0.8)
    exe_name = _resolve_discord_exe(db, selected)
    if not exe_name:
        return

    all_exes = db.get_all_executables(selected)

    print(f"\n{Colors.BOLD}Game details:{Colors.RESET}")
    print(f"  Name:            {Colors.CYAN}{selected.get('name')}{Colors.RESET}")
    print(f"  Discord app ID:  {Colors.GRAY}{selected.get('id')}{Colors.RESET}")
    print(f"  Executable:      {Colors.GREEN}{exe_name}{Colors.RESET}")
    if len(all_exes) > 1:
        print(f"  {Colors.GRAY}Other executables: {', '.join(all_exes[1:3])}{Colors.RESET}")
        if len(all_exes) > 3:
            print(f"  {Colors.GRAY}(+{len(all_exes) - 3} more){Colors.RESET}")
    raw_dir = input("Output folder (blank = Desktop default): ").strip().strip('"')
    from pathlib import Path
    output_dir = Path(raw_dir).expanduser() if raw_dir else None
    try:
        target = faker.game_path(exe_name, output_dir)
    except ValueError as e:
        print_color(f"[ERROR] {e}", Colors.RED)
        return
    print(f"  Path: {Colors.GRAY}{target}{Colors.RESET}")
    if target.exists():
        print_color("  [!] An existing game file will be replaced.", Colors.YELLOW)

    choice = ask_confirm()
    if choice == 'delete':
        res = faker.delete_fake_game(exe_name, output_dir=output_dir)
        if res.get("executable") and res["executable"][1]:
            print_color(f"[OK] Deleted game file: {res['executable'][0]}", Colors.GREEN)
        else:
            print_color("[!] No game file found to delete.", Colors.YELLOW)
        time.sleep(config.SLEEP_SHORT)
        return
    elif not choice:
        print_color("\n[!] Launch cancelled.", Colors.YELLOW)
        time.sleep(config.SLEEP_SHORT)
        return

    result = faker.create_fake_game(exe_name, output_dir=output_dir)
    if result:
        print()
        faker.launch_executable(result)

    input(f"\n{Colors.GRAY}Press Enter to continue...{Colors.RESET}")
