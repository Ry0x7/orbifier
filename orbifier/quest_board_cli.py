"""
quest_board_cli.py – fast, streamlined interactive Quest Board for the CLI.

Uses the same public quest dataset and shared launch core as the GUI, shows
active desktop quests immediately without pre-filter prompts, and supports
one-step keyboard shortcuts (d <num>, s <num>, r <REGION>, /<text>, a, t, ref).
"""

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


def _default_output_dir() -> Path | None:
    raw = str(getattr(config, "OUTPUT_DIR", "") or "").strip()
    return Path(raw).expanduser() if raw else None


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


def _duration_tag(quest, minutes_override: float | None = None) -> str:
    if minutes_override is not None:
        return f"{minutes_override:g}m*"
    label = quest.duration_label() if hasattr(quest, "duration_label") else ""
    if label:
        return label
    return f"{config.QUEST_MINUTES:g}m"


def _print_quests(
    quests,
    db,
    region: str,
    desktop_only: bool,
    *,
    query: str = "",
    minutes_override: float | None = None,
    auto_close_override: bool | None = None,
) -> None:
    """Print the numbered quest list with app ID, duration, region, exe, and Steam data."""
    print_boxed_title(f"QUEST BOARD · {region}", width=WIDTH, color=Colors.MAGENTA)
    scope = "desktop quests only" if desktop_only else "all task types"
    summary = f"{len(quests)} {'quest' if len(quests) == 1 else 'quests'}"
    extras = [summary, scope]
    if query:
        extras.append(f"search={query!r}")
    if minutes_override is not None:
        extras.append(f"timer={minutes_override:g}m")
    if auto_close_override is not None:
        extras.append(f"auto-close={'ON' if auto_close_override else 'OFF'}")
    print_color(f"[*] {' · '.join(extras)}.", Colors.GRAY)
    print()

    for index, quest in enumerate(quests, 1):
        dur = _duration_tag(quest, minutes_override)
        print(
            f"{Colors.BOLD}{Colors.CYAN}{index:2d}.{Colors.RESET} "
            f"{Colors.WHITE}{_short(quest.name, 50)}{Colors.RESET} "
            f"{Colors.GRAY}[{dur}]{Colors.RESET}"
        )
        print(
            f"    {Colors.GRAY}app ID {quest.app_id} · {quest.availability.label()}"
            f" · {quest.ends_text()}{Colors.RESET}"
        )
        desktop = f"Desktop: {_desktop_text(quest, db)}"
        steam_txt = (
            f"Steam: app ID {quest.steam_app_id}"
            if quest.steam_app_id
            else "Steam: no store link"
        )
        print(f"    {Colors.GRAY}{desktop} · {steam_txt}{Colors.RESET}")
        if not quest.supported:
            print(f"    {Colors.GRAY}Task: {quest.task_labels()} · not a desktop quest{Colors.RESET}")
        print()


def _print_detail(quest, db, *, minutes_override: float | None = None) -> None:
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
        ("Duration:", _duration_tag(quest, minutes_override)),
        ("Task:", tasks),
        ("Region:", f"{quest.availability.label()} · Ends: {quest.expires_label()}"),
        ("Desktop:", _desktop_text(quest, db)),
        ("Steam:", f"app ID {quest.steam_app_id}" if quest.steam_app_id else "no store link"),
    )
    for label, value in rows:
        print(f"  {Colors.BOLD}{label:<10}{Colors.RESET}{value}")
    print()


def _steam_library(*, prompt_if_detected: bool = False) -> Path | None:
    """Resolve Steam library, using the detected install directly unless missing."""
    detected = steam.get_steam_path()
    if detected and steam.is_steam_library(detected) and not prompt_if_detected:
        return detected
    hint = f" (blank = detected: {detected})" if detected else " (required)"
    raw = input(
        f"{Colors.BOLD}Steam library or steamapps folder{Colors.RESET}{hint}: "
    ).strip().strip('"')
    path = Path(raw).expanduser() if raw else detected
    if path is None:
        print_color(
            "[ERROR] Steam was not detected. Enter a Steam library path, "
            "or pass --steam-path.",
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


def _register_store_launch(session_store, faker, result, *, cleanup_root: Path | None) -> int | None:
    if session_store is None:
        return None
    pid = getattr(result.proc, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        return None
    parent = Path(result.exe_path).resolve().parent
    helpers = tuple(faker.owned_helpers(parent)) if hasattr(faker, "owned_helpers") else ()
    extra = (result.manifest_path,) if (result.manifest_path and CLEANUP_STEAM_MANIFEST) else ()
    rec = session_store.register(
        name=result.name,
        exe_path=result.exe_path,
        pid=pid,
        duration_s=result.duration_s,
        started=result.started,
        auto_close=result.auto_close,
        control_file=result.control_file,
        cleanup_root=cleanup_root,
        cleanup_files=helpers,
        cleanup_extra=extra,
        kind=result.kind,
        self_destruct_delay_s=getattr(result, "self_destruct_delay_s", 0.0),
    )
    return rec.id


def _board_launch(
    quest,
    mode: str,
    db,
    faker,
    *,
    tracker=None,
    output_dir=None,
    steam_path=None,
    minutes=None,
    auto_close=None,
    control_file=None,
):
    """The CLI's single path into the shared Quest Board launch core."""
    kwargs = {
        "db": db,
        "faker": faker,
        "output_dir": output_dir,
        "steam_path": steam_path,
        "minutes": minutes,
        "auto_close": config.AUTO_CLOSE if auto_close is None else auto_close,
        "cleanup_manifest": CLEANUP_STEAM_MANIFEST,
        "tracker": tracker,
    }
    if control_file is not None:
        kwargs["control_file"] = control_file
    return launch_quest(quest, mode, **kwargs)


def _launch_desktop(
    quest,
    db,
    faker,
    tracker=None,
    *,
    session_store=None,
    output_dir: Path | None = None,
    minutes: float | None = None,
    auto_close: bool | None = None,
):
    """Launch desktop quest immediately using configured output dir (no extra prompt)."""
    resolved_out = output_dir if output_dir is not None else _default_output_dir()
    control_file = (
        session_store.new_control_file(quest.app_name or quest.name)
        if session_store is not None
        else None
    )
    try:
        result = _board_launch(
            quest,
            "desktop",
            db,
            faker,
            tracker=tracker,
            output_dir=resolved_out,
            minutes=minutes,
            auto_close=auto_close,
            control_file=control_file,
        )
    except OrbifierError as e:
        print_color(f"[ERROR] {e}", Colors.RED, bold=True)
        if quest.steam_app_id:
            print_color("[*] Tip: use `s <num>` to launch this quest through Steam.", Colors.CYAN)
        return None

    cleanup_root = (
        resolved_out
        if resolved_out is not None
        else getattr(faker, "desktop_path", Path.home() / "Desktop") / config.FAKE_EXE_DIR
    )
    rec_id = _register_store_launch(session_store, faker, result, cleanup_root=cleanup_root)
    id_tag = f"#{rec_id} " if rec_id is not None else ""
    ac_text = "auto-close ON" if result.auto_close else "auto-close OFF"
    print_color(
        f"[OK] {id_tag}{quest.name} is running as {result.exe_path.name} "
        f"({result.minutes:g}m, {ac_text}).",
        Colors.GREEN,
        bold=True,
    )
    hint = _session_cleanup_line(tracker)
    if hint:
        print_color(hint, Colors.GRAY)
    return result


def _launch_steam(
    quest,
    faker,
    tracker=None,
    db=None,
    *,
    session_store=None,
    steam_path: Path | None = None,
    minutes: float | None = None,
    auto_close: bool | None = None,
):
    """Resolve Steam library automatically and launch through the shared core."""
    resolved_steam = steam_path if steam_path is not None else _steam_library()
    if resolved_steam is None:
        return None
    control_file = (
        session_store.new_control_file(quest.app_name or quest.name)
        if session_store is not None
        else None
    )
    try:
        result = _board_launch(
            quest,
            "steam",
            db=db,
            faker=faker,
            tracker=tracker,
            steam_path=resolved_steam,
            minutes=minutes,
            auto_close=auto_close,
            control_file=control_file,
        )
    except OrbifierError as e:
        print_color(f"[ERROR] {e}", Colors.RED, bold=True)
        return None

    cleanup_root = steam.steamapps_path(resolved_steam) / "common"
    rec_id = _register_store_launch(session_store, faker, result, cleanup_root=cleanup_root)
    id_tag = f"#{rec_id} " if rec_id is not None else ""
    ac_text = "auto-close ON" if result.auto_close else "auto-close OFF"
    print_color(
        f"[OK] {id_tag}{result.name} is running through Steam "
        f"(app ID {result.steam_app_id}, {result.minutes:g}m, {ac_text}).",
        Colors.GREEN,
        bold=True,
    )
    hint = _session_cleanup_line(tracker)
    if hint:
        print_color(hint, Colors.GRAY)
    return result


def _quest_action(
    quest,
    db,
    faker,
    tracker=None,
    *,
    session_store=None,
    minutes: float | None = None,
    auto_close: bool | None = None,
) -> None:
    """Show launch availability and run the chosen launch."""
    if not quest.supported:
        tasks = quest.task_labels()
        print_color(
            f"[!] Orbifier can only launch desktop quests; this quest is {tasks}.",
            Colors.YELLOW,
        )
        return

    exe = _resolved_exe(quest, db)
    desktop_ready = bool(exe)
    steam_ready = bool(quest.steam_app_id)

    if db is None:
        print_color("[!] Desktop launch unavailable: the game database is not loaded.", Colors.YELLOW)
    elif desktop_ready:
        print_color(f"[*] Desktop ready: {exe}", Colors.GREEN)
    else:
        reason = (
            "this app ID is not in the game database"
            if db.get_game_by_app_id(quest.app_id) is None
            else "this game has no Windows executable"
        )
        print_color(f"[!] Desktop launch unavailable: {reason}.", Colors.YELLOW)

    if steam_ready:
        print_color(f"[*] Steam ready: app ID {quest.steam_app_id}", Colors.GREEN)
    else:
        print_color("[!] Steam launch unavailable: no store link.", Colors.YELLOW)

    if not (desktop_ready or steam_ready):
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
            print_color("[ERROR] Desktop launch is unavailable for this quest.", Colors.RED)
            return
        _launch_desktop(
            quest, db, faker, tracker,
            session_store=session_store, minutes=minutes, auto_close=auto_close,
        )
    elif raw in ("s", "steam", "2"):
        if not steam_ready:
            print_color("[ERROR] Steam launch is unavailable for this quest.", Colors.RED)
            return
        _launch_steam(
            quest, faker, tracker, db=db,
            session_store=session_store, minutes=minutes, auto_close=auto_close,
        )
    else:
        print_color("[ERROR] Enter d, s, or b.", Colors.RED)


def _parse_timer_shortcut(arg: str) -> tuple[float | None, bool | None, bool]:
    """Parse `t <value>` -> (minutes_override, auto_close_override, reset)."""
    token = arg.strip().lower()
    if token in ("reset", "default", "auto"):
        return None, None, True
    if token in ("off", "none", "no-close"):
        return None, False, False
    if token in ("on", "close"):
        return None, True, False
    if token.endswith("m") and len(token) > 1:
        token = token[:-1]
    val = float(token)
    if not 0 < val <= 1440:
        raise ValueError("Minutes must be between 0 and 1440.")
    return val, None, False


def _load_board(force_refresh: bool = False) -> QuestBoard:
    """Load the Quest Board with disk cache, tolerant of 0-arg monkeypatches in tests."""
    try:
        return load_quest_board(use_cache=True, force_refresh=force_refresh)
    except TypeError:
        return load_quest_board()


def quest_board_mode(
    db,
    faker,
    tracker=None,
    *,
    session_store=None,
    region: str = "ALL",
    query: str = "",
    desktop_only: bool = True,
) -> None:
    """Fast interactive Quest Board for the CLI (zero pre-filter interrogation)."""
    try:
        board = _load_board(force_refresh=False)
    except OrbifierError as e:
        print_color(f"[ERROR] Quest data could not be loaded: {e}", Colors.RED, bold=True)
        print_color("[!] Check your connection, then try again.", Colors.YELLOW)
        return

    if not board.quests:
        print_color("[!] 0 active quests right now. Try again later.", Colors.YELLOW)
        return

    region = (region or "ALL").strip().upper()
    minutes_override: float | None = None
    auto_close_override: bool | None = None

    while True:
        results = _filter_quests(board, region, query, desktop_only)
        _print_quests(
            results,
            db,
            region,
            desktop_only,
            query=query,
            minutes_override=minutes_override,
            auto_close_override=auto_close_override,
        )
        if not results:
            print_color(
                "[!] No quests match these filters. Try `r ALL`, `/` (clear search), or `a` (all tasks).",
                Colors.YELLOW,
            )

        raw = input(
            f"{Colors.BOLD}Quest{Colors.RESET} [<num> detail | d/s <num> launch | "
            "r <REG> | /<text> | a tasks | t <min|off> | ref | b]: "
        ).strip()
        if not raw or raw.lower() in ("b", "back", "q", "quit"):
            return

        lower = raw.lower()
        if lower in ("a", "all"):
            desktop_only = not desktop_only
            continue
        if lower in ("ref", "refresh"):
            try:
                board = _load_board(force_refresh=True)
                print_color(f"[OK] Refreshed ({len(board.quests)} active quests).", Colors.GREEN)
            except OrbifierError as e:
                print_color(f"[ERROR] Refresh failed: {e}", Colors.RED)
            continue
        if raw.startswith("/"):
            query = raw[1:].strip()
            continue
        if lower.startswith("r ") or lower == "r":
            candidate = raw[1:].strip().upper() or "ALL"
            if candidate not in {"ALL", "GLOBAL", *board.regions}:
                print_color(
                    f"[!] Unknown region \"{candidate}\". Available: ALL, GLOBAL, "
                    + ", ".join(board.regions[:12])
                    + (" ..." if len(board.regions) > 12 else ""),
                    Colors.YELLOW,
                )
            else:
                region = candidate
            continue
        if lower.startswith("t ") or lower == "t":
            arg = raw[1:].strip()
            if not arg:
                print_color("[!] Usage: t <minutes> | t off | t on | t reset", Colors.YELLOW)
                continue
            try:
                mins, ac, reset = _parse_timer_shortcut(arg)
            except ValueError as e:
                print_color(f"[ERROR] {e}", Colors.RED)
                continue
            if reset:
                minutes_override = None
                auto_close_override = None
                print_color("[OK] Launch timer reset to quest/config default.", Colors.GREEN)
            else:
                if mins is not None:
                    minutes_override = mins
                if ac is not None:
                    auto_close_override = ac
                print_color("[OK] Updated session launch timer.", Colors.GREEN)
            continue

        parts = raw.split()
        if len(parts) == 2 and parts[0].lower() in ("d", "desktop", "s", "steam"):
            mode = "desktop" if parts[0].lower() in ("d", "desktop") else "steam"
            try:
                index = int(parts[1])
                if not 1 <= index <= len(results):
                    raise ValueError
            except ValueError:
                print_color(f"[ERROR] Choose a quest number from 1 to {len(results)}.", Colors.RED)
                continue
            quest = results[index - 1]
            if mode == "desktop":
                _launch_desktop(
                    quest, db, faker, tracker,
                    session_store=session_store,
                    minutes=minutes_override,
                    auto_close=auto_close_override,
                )
            else:
                _launch_steam(
                    quest, faker, tracker, db=db,
                    session_store=session_store,
                    minutes=minutes_override,
                    auto_close=auto_close_override,
                )
            continue

        try:
            index = int(raw)
        except ValueError:
            print_color("[ERROR] Unknown command. Use <num>, d <num>, s <num>, r <REG>, /<text>, a, t <min>, ref, or b.", Colors.RED)
            continue
        if not 1 <= index <= len(results):
            print_color(f"[ERROR] Choose a number from 1 to {len(results)}.", Colors.RED)
            continue

        quest = results[index - 1]
        _print_detail(quest, db, minutes_override=minutes_override)
        _quest_action(
            quest, db, faker, tracker,
            session_store=session_store,
            minutes=minutes_override,
            auto_close=auto_close_override,
        )
