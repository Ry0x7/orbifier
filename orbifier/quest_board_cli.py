"""
quest_board_cli.py – interactive Quest Board for the console menu.

Uses the same public quest dataset and shared launch core as the GUI, so both
front-ends resolve placeholders and Steam setups exactly once.
"""

import time
from dataclasses import dataclass
from pathlib import Path

from . import config, steam, textmatch
from .errors import OrbifierError
from .quest_board import QuestBoard, load_quest_board
from .quest_launch import launch_quest
from .ui import Colors, print_boxed_title, print_color

WIDTH = 78

# The console board owns its Steam manifest cleanup. The GUI board keeps the
# manual-delete contract documented on Steam Quest.
CLEANUP_STEAM_MANIFEST = True


def _short(text: str, limit: int) -> str:
    """Trim *text* to *limit* characters with a visible ellipsis."""
    return text if len(text) <= limit else text[: limit - 1] + "~"


def _resolved_exe(quest, db) -> str | None:
    """Windows executable for *quest* from the loaded Discord database."""
    if db is None:
        return None
    game = db.get_game_by_app_id(quest.app_id)
    return db.get_win32_executable(game) if game else None


def _desktop_text(quest, db) -> str:
    """Desktop availability for list rows and the detail pane."""
    if db is None:
        return "game database unavailable"
    return _resolved_exe(quest, db) or "not in the game database"


def _filter_quests(board: QuestBoard, region: str, query: str, desktop_only: bool):
    """Board rows matching the region, name filter, and task filter."""
    results = board.filter(region=region, desktop_only=desktop_only)
    needle = textmatch.normalize(query)
    if not needle:
        return results
    return [
        quest for quest in results
        if needle in textmatch.normalize(f"{quest.name} {quest.app_name}")
    ]


def _ask_filters(board: QuestBoard) -> tuple[str, str, bool]:
    """Prompt for the region, name filter, and desktop-only scope."""
    print()
    raw = input(f"{Colors.BOLD}Region{Colors.RESET} [ALL]: ").strip().upper()
    region = raw or "ALL"
    if region not in {"ALL", "GLOBAL", *board.regions}:
        print_color(f"[!] Unknown region \"{region}\". Using ALL.", Colors.YELLOW)
        region = "ALL"
    query = input(f"{Colors.BOLD}Name filter{Colors.RESET} (blank for all): ").strip()
    raw = input(f"{Colors.BOLD}Desktop quests only{Colors.RESET} [Y/n]: ").strip().lower()
    return region, query, raw not in ("n", "no")


def _print_quests(quests, db, region: str, desktop_only: bool) -> None:
    """Print the numbered quest list with app ID, region, exe, and Steam data."""
    print_boxed_title(f"QUEST BOARD · {region}", width=WIDTH, color=Colors.MAGENTA)
    scope = "desktop quests only" if desktop_only else "all task types"
    summary = f"{len(quests)} {'quest' if len(quests) == 1 else 'quests'}"
    print_color(f"[*] {summary} · {scope}.", Colors.GRAY)
    print()

    for index, quest in enumerate(quests, 1):
        print(f"{Colors.BOLD}{Colors.CYAN}{index:2d}.{Colors.RESET} "
              f"{Colors.WHITE}{_short(quest.name, 52)}{Colors.RESET}")
        print(f"    {Colors.GRAY}app ID {quest.app_id} · {quest.availability.label()}"
              f" · {quest.ends_text()}{Colors.RESET}")
        desktop = f"Desktop: {_desktop_text(quest, db)}"
        steam = (f"Steam: app ID {quest.steam_app_id}" if quest.steam_app_id
                 else "Steam: no store link")
        print(f"    {Colors.GRAY}{desktop} · {steam}{Colors.RESET}")
        if not quest.supported:
            print(f"    {Colors.GRAY}Task: {quest.task_labels()} · not a desktop quest{Colors.RESET}")
        print()


def _print_detail(quest, db) -> None:
    """Print the selected quest's detail block."""
    tasks = quest.task_labels()
    if not quest.supported:
        tasks += " · not a desktop quest"
    if quest.age_gate:
        tasks += " · 18+"
    print_boxed_title("QUEST DETAIL", width=WIDTH, color=Colors.CYAN)
    rows = (
        ("Quest:", quest.name),
        ("Game:", f"{quest.app_name} · app ID {quest.app_id}"),
        ("Reward:", quest.reward or "No reward listed"),
        ("Task:", tasks),
        ("Region:", f"{quest.availability.label()} · Ends: {quest.expires_label()}"),
        ("Desktop:", _desktop_text(quest, db)),
        ("Steam:", f"app ID {quest.steam_app_id}" if quest.steam_app_id
                    else "no store link"),
    )
    for label, value in rows:
        print(f"  {Colors.BOLD}{label:<9}{Colors.RESET}{value}")
    print()


def _pause(prompt: str = "Press Enter to return to the board...") -> None:
    input(f"{Colors.GRAY}{prompt}{Colors.RESET}")


def _steam_library() -> Path | None:
    """Ask for a Steam library, defaulting to the detected installation."""
    detected = steam.get_steam_path()
    hint = f" (blank = detected: {detected})" if detected else " (required)"
    raw = input(
        f"{Colors.BOLD}Steam library or steamapps folder{Colors.RESET}{hint}: "
    ).strip().strip('"')
    path = Path(raw).expanduser() if raw else detected
    if path is None:
        print_color(
            "[ERROR] Steam was not detected. Enter a Steam library path, "
            "or set STEAM PATH in Steam Quest.",
            Colors.RED,
        )
        return None
    if not steam.is_steam_library(path):
        print_color(
            f"[ERROR] Steam library not found: {path}. "
            "Choose the folder that contains steamapps.",
            Colors.RED,
        )
        return None
    return path


@dataclass(frozen=True)
class SessionCleanup:
    """One decision for both the launch hint and the exit action."""

    stop_quests: bool
    clean_files: bool
    hint: str
    exit_message: str
    exit_color: str

    def exit_text(self, count: int) -> str:
        label = "quest" if count == 1 else "quests"
        return self.exit_message.format(count=count, label=label)


def session_cleanup() -> SessionCleanup:
    """The single session-cleanup decision used by hints and teardown."""
    if not config.CLOSE_QUESTS_ON_EXIT:
        return SessionCleanup(
            stop_quests=False,
            clean_files=False,
            hint=("[*] No cleanup on exit: the game keeps running and its files stay "
                  "(CLOSE_QUESTS_ON_EXIT is off)."),
            exit_message=("[!] {count} active {label} left running "
                          "(CLOSE_QUESTS_ON_EXIT is off)."),
            exit_color=Colors.YELLOW,
        )
    if config.AUTO_CLEAN:
        return SessionCleanup(
            stop_quests=True,
            clean_files=True,
            hint="[*] Stopped and cleaned up when you exit this console session.",
            exit_message="[OK] Stopped {count} active {label}; files removed.",
            exit_color=Colors.GREEN,
        )
    return SessionCleanup(
        stop_quests=True,
        clean_files=False,
        hint="[*] Stopped on exit; its files are kept (AUTO_CLEAN is off).",
        exit_message="[OK] Stopped {count} active {label}; files kept (AUTO_CLEAN is off).",
        exit_color=Colors.GREEN,
    )


def _session_cleanup_line(tracker) -> str | None:
    """The launch hint, or None when this launch is not tracked."""
    if tracker is None:
        return None
    return session_cleanup().hint


def _board_launch(quest, mode: str, db, faker, *, tracker=None,
                  output_dir=None, steam_path=None):
    """The CLI's single path into the shared Quest Board launch core."""
    return launch_quest(
        quest, mode,
        db=db, faker=faker, output_dir=output_dir, steam_path=steam_path,
        minutes=config.QUEST_MINUTES, auto_close=config.AUTO_CLOSE,
        cleanup_manifest=CLEANUP_STEAM_MANIFEST, tracker=tracker,
    )


def _launch_desktop(quest, db, faker, tracker=None) -> None:
    """Prompt for an output folder, then launch through the shared core."""
    raw = input("Output folder (blank = Desktop default): ").strip().strip('"')
    output_dir = Path(raw).expanduser() if raw else None
    try:
        result = _board_launch(quest, "desktop", db, faker, tracker=tracker,
                               output_dir=output_dir)
    except OrbifierError as e:
        print_color(f"[ERROR] {e}", Colors.RED, bold=True)
        if quest.steam_app_id:
            print_color("[*] This quest can also launch through Steam.", Colors.CYAN)
        _pause()
        return

    print()
    print_color(f"[OK] {quest.name} is running as {result.exe_path.name}.",
                Colors.GREEN, bold=True)
    print_color("[!] Discord must be running for detection to work.",
                Colors.YELLOW)
    print_color("[*] Keep it running until the quest completes.",
                Colors.CYAN)
    hint = _session_cleanup_line(tracker)
    if hint:
        print_color(hint, Colors.CYAN)
    _pause()


def _launch_steam(quest, faker, tracker=None, db=None) -> None:
    """Resolve a Steam library, then launch through the shared core."""
    steam_path = _steam_library()
    if steam_path is None:
        _pause()
        return
    try:
        result = _board_launch(quest, "steam", db=db, faker=faker,
                               tracker=tracker, steam_path=steam_path)
    except OrbifierError as e:
        print_color(f"[ERROR] {e}", Colors.RED, bold=True)
        _pause()
        return

    print()
    print_color(f"[OK] {result.name} is running through Steam (app ID {result.steam_app_id}).",
                Colors.GREEN, bold=True)
    print_color("[!] Discord must be running for detection to work.",
                Colors.YELLOW)
    hint = _session_cleanup_line(tracker)
    if hint:
        print_color(hint, Colors.CYAN)
    _pause()


def _quest_action(quest, db, faker, tracker=None) -> None:
    """Show launch availability and run the chosen launch."""
    if not quest.supported:
        tasks = quest.task_labels()
        print_color(f"[!] Orbifier can only launch desktop quests; "
                    f"this quest is {tasks}.", Colors.YELLOW)
        _pause()
        return

    exe = _resolved_exe(quest, db)
    desktop_ready = bool(exe)
    steam_ready = bool(quest.steam_app_id)

    if db is None:
        print_color("[!] Desktop launch unavailable: the game database is not loaded.",
                    Colors.YELLOW)
    elif desktop_ready:
        print_color("[*] Desktop launch available.", Colors.GREEN)
    else:
        reason = ("this app ID is not in the game database"
                  if db.get_game_by_app_id(quest.app_id) is None
                  else "this game has no Windows executable")
        print_color(f"[!] Desktop launch unavailable: {reason}.", Colors.YELLOW)

    if steam_ready:
        print_color(f"[*] Steam launch available (app ID {quest.steam_app_id}).",
                    Colors.GREEN)
    else:
        print_color("[!] Steam launch unavailable: this quest has no store link.",
                    Colors.YELLOW)

    if not (desktop_ready or steam_ready):
        _pause()
        return

    choices = []
    if desktop_ready:
        choices.append("[d] Desktop")
    if steam_ready:
        choices.append("[s] Steam")
    choices.append("[b] Back")
    raw = input(f"{Colors.BOLD}Launch{Colors.RESET} {'  '.join(choices)}: ").strip().lower()
    if raw in ("b", "back", ""):
        return
    if raw in ("d", "desktop", "1"):
        if not desktop_ready:
            print_color("[ERROR] Desktop launch is unavailable for this quest.",
                        Colors.RED)
            return
        _launch_desktop(quest, db, faker, tracker)
    elif raw in ("s", "steam", "2"):
        if not steam_ready:
            print_color("[ERROR] Steam launch is unavailable for this quest.",
                        Colors.RED)
            return
        _launch_steam(quest, faker, tracker, db=db)
    else:
        print_color("[ERROR] Enter d, s, or b.", Colors.RED)
        time.sleep(config.SLEEP_SHORT)


def quest_board_mode(db, faker, tracker=None) -> None:
    """Interactive Quest Board entry for the console menu."""
    print_boxed_title("QUEST BOARD", width=WIDTH, color=Colors.MAGENTA)
    print_color("[*] Loading active quests from discordquest.com...", Colors.GRAY)
    try:
        board = load_quest_board()
    except OrbifierError as e:
        print_color(f"[ERROR] Quest data could not be loaded: {e}", Colors.RED, bold=True)
        print_color("[!] Check your connection, then try again.", Colors.YELLOW)
        time.sleep(config.SLEEP_LONG)
        return

    quests = f"{len(board.quests)} active {'quest' if len(board.quests) == 1 else 'quests'}"
    regions = f"{len(board.regions)} {'region' if len(board.regions) == 1 else 'regions'}"
    print_color(f"[OK] Loaded {quests} across {regions}.", Colors.GREEN)
    if not board.quests:
        print_color("[!] No active quests right now. Try again later.", Colors.YELLOW)
        _pause("Press Enter to return to the menu...")
        return
    print_color("[*] Regions are informational only; Discord decides eligibility.", Colors.GRAY)
    region, query, desktop_only = _ask_filters(board)

    while True:
        results = _filter_quests(board, region, query, desktop_only)
        _print_quests(results, db, region, desktop_only)
        if not results:
            print_color(
                "[!] No quests match these filters. Change them and try again.",
                Colors.YELLOW,
            )
            region, query, desktop_only = _ask_filters(board)
            continue

        numbers = "1" if len(results) == 1 else f"1-{len(results)}"
        raw = input(
            f"{Colors.BOLD}Select a quest{Colors.RESET} [{numbers}], "
            "f for filters, or b to go back: "
        ).strip().lower()
        if raw in ("b", "back", ""):
            return
        if raw in ("f", "filter"):
            region, query, desktop_only = _ask_filters(board)
            continue
        try:
            index = int(raw)
        except ValueError:
            print_color("[ERROR] Enter a quest number, f, or b.", Colors.RED)
            time.sleep(config.SLEEP_SHORT)
            continue
        if not 1 <= index <= len(results):
            print_color(f"[ERROR] Choose a number from 1 to {len(results)}.", Colors.RED)
            time.sleep(config.SLEEP_SHORT)
            continue

        quest = results[index - 1]
        _print_detail(quest, db)
        _quest_action(quest, db, faker, tracker)
