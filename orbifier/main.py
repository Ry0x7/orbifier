"""
main.py – Streamlined, fast, headless interactive CLI for Orbifier.

Zero artificial sleeps, zero screen wipes, lazy disk-cached database loading,
headless Win32 keep-alive launches across all modes, built-in live timer /
auto-close management, and persistent settings.
"""

from __future__ import annotations

import math
from pathlib import Path
import re
import threading
import time

from . import config, ui, user_settings
from .discord_db import DiscordGamesDB, database_mode
from .errors import DatabaseLoadError
from .faker import ELEVATED_WARNING, GameFaker, is_process_elevated
from .quest_board_cli import quest_board_mode, session_cleanup
from .quests import QuestTracker, format_mmss
from .session_store import SessionStore
from .steam import steam_quest_mode
from .ui import Colors, print_color, show_credits
from .updater import auto_update


# ── Shared CLI parsing helpers (used by both interactive mode and cli.py) ─────

CONFIG_KEY_ALIASES: dict[str, str] = {
    "quest_minutes": "QUEST_MINUTES",
    "minutes": "QUEST_MINUTES",
    "mins": "QUEST_MINUTES",
    "timer": "QUEST_MINUTES",
    "duration": "QUEST_MINUTES",
    "remaining_time_delay": "REMAINING_TIME_DELAY",
    "remaining-time-delay": "REMAINING_TIME_DELAY",
    "remaining-time": "REMAINING_TIME_DELAY",
    "remaining_time": "REMAINING_TIME_DELAY",
    # Legacy aliases kept so existing scripts still work after the rename.
    "self_destruct_delay": "REMAINING_TIME_DELAY",
    "self-destruct-delay": "REMAINING_TIME_DELAY",
    "self-destruct": "REMAINING_TIME_DELAY",
    "self_destruct": "REMAINING_TIME_DELAY",
    "destruct-delay": "REMAINING_TIME_DELAY",
    "destruct": "REMAINING_TIME_DELAY",
    "auto_close": "AUTO_CLOSE",
    "auto-close": "AUTO_CLOSE",
    "autoclose": "AUTO_CLOSE",
    "auto_clean": "AUTO_CLEAN",
    "auto-clean": "AUTO_CLEAN",
    "autoclean": "AUTO_CLEAN",
    "close_quests_on_exit": "CLOSE_QUESTS_ON_EXIT",
    "close-quests-on-exit": "CLOSE_QUESTS_ON_EXIT",
    "close-on-exit": "CLOSE_QUESTS_ON_EXIT",
    "close_on_exit": "CLOSE_QUESTS_ON_EXIT",
    "output_dir": "OUTPUT_DIR",
    "output-dir": "OUTPUT_DIR",
    "output": "OUTPUT_DIR",
    "out": "OUTPUT_DIR",
    "check_updates": "CHECK_UPDATES",
    "check-updates": "CHECK_UPDATES",
    "updates": "CHECK_UPDATES",
}

_DURATION_RE = re.compile(
    r"^(?P<sign>[+-])?(?P<num>\d+(?:\.\d+)?|\.\d+)(?P<unit>[smh])?$",
    re.IGNORECASE,
)


def resolve_config_key(raw: str) -> str:
    """Resolve a user-supplied setting key or alias to a canonical SETTINGS_KEYS name."""
    cleaned = str(raw or "").strip()
    upper = cleaned.upper()
    if upper in user_settings.SETTINGS_KEYS:
        return upper
    alias = CONFIG_KEY_ALIASES.get(cleaned.lower())
    if alias:
        return alias
    valid = ", ".join(user_settings.SETTINGS_KEYS)
    raise ValueError(f"Unknown setting {raw!r}. Valid keys: {valid}")


def parse_bool_value(raw: str) -> bool:
    """Parse common CLI boolean spellings."""
    token = str(raw or "").strip().lower()
    if token in ("1", "true", "t", "yes", "y", "on"):
        return True
    if token in ("0", "false", "f", "no", "n", "off"):
        return False
    raise ValueError(f"Expected true/false or on/off, got {raw!r}.")


def parse_setting_value(key: str, raw: str):
    """Parse and validate a raw CLI string for canonical setting *key*."""
    if key == "QUEST_MINUTES":
        try:
            mins = float(raw)
        except ValueError as exc:
            raise ValueError(user_settings.MINUTES_MESSAGE) from exc
        validated = user_settings.validate({key: mins})
        return validated[key]
    if key == "REMAINING_TIME_DELAY":
        token = str(raw).strip()
        if token[-1:] in ("s", "S"):
            token = token[:-1]
        validated = user_settings.validate({key: token})
        return validated[key]
    if key in user_settings.BOOLEAN_KEYS:
        return parse_bool_value(raw)
    if key == "OUTPUT_DIR":
        cleaned = raw.strip().strip('"')
        if cleaned.lower() in ("default", "none", "desktop", '""', "''"):
            return ""
        return cleaned
    raise ValueError(f"Unsupported setting: {key}")


def parse_timer_spec(raw: str) -> tuple[float | None, float | None, bool | None]:
    """Parse a timer expression into ``(minutes, delta_minutes, auto_close)``.

    Examples:
      - ``"25"`` / ``"25m"`` / ``"90s"`` / ``"1.5h"`` -> ``(minutes, None, None)``
      - ``"+10"`` / ``"+5m"`` / ``"-5"`` / ``"-30s"`` -> ``(None, delta_minutes, None)``
      - ``"on"`` / ``"off"`` -> ``(None, None, True/False)``
    """
    token = str(raw or "").strip().lower()
    if not token:
        raise ValueError("Specify a duration (e.g. 15, +5, -5, 90s, 1h) or on/off.")
    if token in ("on", "enable", "enabled", "true"):
        return None, None, True
    if token in ("off", "disable", "disabled", "false", "never", "inf"):
        return None, None, False

    match = _DURATION_RE.match(token)
    if not match:
        raise ValueError(
            f"Invalid timer value {raw!r}. Use minutes (15), delta (+5 / -5), "
            "units (90s / 1h), or on/off."
        )
    sign = match.group("sign")
    num = float(match.group("num"))
    unit = (match.group("unit") or "m").lower()
    if not math.isfinite(num):
        raise ValueError("Timer value must be finite.")

    if unit == "s":
        minutes = num / 60.0
    elif unit == "h":
        minutes = num * 60.0
    else:
        minutes = num

    if sign:
        delta = minutes if sign == "+" else -minutes
        return None, delta, None

    if minutes <= 0 or minutes > 1440:
        raise ValueError("Timer must be between 0 and 1440 minutes.")
    return minutes, None, None


def current_settings_dict() -> dict:
    """Snapshot the live values for all user-configurable settings."""
    return {key: getattr(config, key) for key in user_settings.SETTINGS_KEYS}


def apply_setting_change(key: str, raw_value: str) -> dict:
    """Validate, persist, and apply a single setting override."""
    canonical = resolve_config_key(key)
    parsed = parse_setting_value(canonical, raw_value)
    merged = current_settings_dict()
    merged[canonical] = parsed
    user_settings.save_overrides(merged)
    config.apply_overrides(merged)
    return {canonical: parsed}


# ── Startup / teardown helpers ────────────────────────────────────────────────

def _run_update_check(*, async_mode: bool = False) -> None:
    """Run the startup update check unless disabled."""
    if not config.CHECK_UPDATES:
        return

    def _check():
        try:
            auto_update()
        except Exception:
            pass

    if async_mode:
        thread = threading.Thread(target=_check, daemon=True)
        thread.start()
    else:
        _check()


def _cleanup_session_quests(tracker: QuestTracker, session_store: SessionStore | None = None) -> None:
    """Apply the single session-cleanup decision when interactive mode closes."""
    if not tracker.quests:
        return
    cleanup = session_cleanup()
    count = len(tracker.quests)
    stopped_pids = {
        getattr(q.proc, "pid", None)
        for q in tracker.quests
        if getattr(q.proc, "pid", None)
    }
    if cleanup.stop_quests:
        tracker.stop_all(clean_files=cleanup.clean_files)
        if session_store is not None and stopped_pids:
            try:
                remaining = [
                    rec for rec in session_store.load()
                    if rec.pid not in stopped_pids
                ]
                session_store.save(remaining)
            except Exception:
                pass
    print_color(cleanup.exit_text(count), cleanup.exit_color)


def _default_output_dir() -> Path | None:
    raw = str(getattr(config, "OUTPUT_DIR", "") or "").strip()
    return Path(raw).expanduser() if raw else None


def _make_faker() -> GameFaker:
    try:
        return GameFaker(headless=True)
    except TypeError:
        return GameFaker()


def _make_db(*, force_refresh: bool = False):
    try:
        return DiscordGamesDB(use_cache=True, force_refresh=force_refresh, quiet=False)
    except TypeError:
        return DiscordGamesDB()


def _sync_tracker_record(tracker: QuestTracker, rec) -> None:
    """Keep any matching in-memory QuestTracker item in sync with *rec*."""
    for quest in tracker.quests:
        if getattr(quest.proc, "pid", None) == rec.pid:
            elapsed = max(0.0, tracker._clock() - quest.started)
            quest.duration = elapsed + rec.remaining()
            quest.auto_close = rec.auto_close
            quest.remaining_time_delay_s = rec.remaining_time_delay_s


# ── Interactive modes ─────────────────────────────────────────────────────────

def _manual_mode_fast(
    faker,
    tracker: QuestTracker,
    session_store: SessionStore,
) -> None:
    """Fast headless Manual EXE mode without output-folder or confirm spam."""
    ui.print_boxed_title("MANUAL EXE", width=54, color=Colors.CYAN)
    out_dir = _default_output_dir()
    out_label = str(out_dir) if out_dir else f"Desktop\\{config.FAKE_EXE_DIR}"
    print_color(
        f"[*] Output: {out_label} · Enter exe name (e.g. TslGame.exe), "
        "'d <exe>' to delete, or 'b' back.",
        Colors.GRAY,
    )

    while True:
        raw = input(f"\n{Colors.BOLD}Executable{Colors.RESET} (or d <exe>, b = back): ").strip()
        if not raw or raw.lower() in ("b", "back"):
            return

        if raw.lower().startswith(("d ", "del ", "delete ")):
            exe_name = raw.split(None, 1)[1].strip()
            res = faker.delete_fake_game(exe_name, output_dir=out_dir)
            if res.get("executable") and res["executable"][1]:
                print_color(f"[OK] Deleted game file: {res['executable'][0]}", Colors.GREEN)
            else:
                print_color("[!] No game file found to delete.", Colors.YELLOW)
            continue

        exe_name = raw
        try:
            faker.game_path(exe_name, out_dir)
        except ValueError as e:
            print_color(f"[ERROR] {e}", Colors.RED)
            continue

        result = faker.create_fake_game(exe_name, output_dir=out_dir)
        if not result:
            continue

        mins = float(config.QUEST_MINUTES)
        close = bool(config.AUTO_CLOSE)
        duration_s = max(1.0, mins * 60.0)
        start_time = time.time()
        control_file = session_store.new_control_file(result.stem)
        launch_kwargs = {
            "duration_s": duration_s,
            "start_time": start_time,
            "auto_close": close,
            "announce": False,
            "control_file": control_file,
        }
        proc = faker.launch_executable(result, **launch_kwargs)
        if not proc:
            continue

        cleanup_root = out_dir if out_dir is not None else faker.desktop_path / config.FAKE_EXE_DIR
        helpers = tuple(faker.owned_helpers(result.resolve().parent))
        tracker.add(
            result.name,
            proc,
            result,
            duration_s=duration_s,
            auto_close=close,
            cleanup_root=cleanup_root,
            cleanup_files=helpers,
            control_file=control_file,
            wall_started=start_time,
            remaining_time_delay_s=config.remaining_time_delay_s(),
        )
        rec_id = None
        if getattr(proc, "pid", None):
            rec = session_store.register(
                name=result.stem,
                exe_path=result,
                pid=proc.pid,
                duration_s=duration_s,
                started=start_time,
                auto_close=close,
                control_file=control_file,
                cleanup_root=cleanup_root,
                cleanup_files=helpers,
                kind="manual",
            )
            rec_id = rec.id
        id_tag = f"#{rec_id} " if rec_id is not None else ""
        ac_text = "auto-close ON" if close else "auto-close OFF"
        print_color(
            f"[OK] {id_tag}{result.name} running ({mins:g}m, {ac_text}).",
            Colors.GREEN,
            bold=True,
        )


def _active_quests_mode(session_store: SessionStore, tracker: QuestTracker) -> None:
    """View running quests and adjust their remaining time / auto-close timers live."""
    while True:
        records = session_store.list_active(prune=True)
        ui.print_boxed_title("ACTIVE QUESTS & TIMER", width=70, color=Colors.GREEN)
        if not records:
            print_color("[*] No active quests running.", Colors.GRAY)
            return

        now = time.time()
        for rec in records:
            rem = format_mmss(rec.remaining(now))
            ac = "ON" if rec.auto_close else "OFF"
            status = rec.status(alive=True, now=now)
            print(
                f"  {Colors.BOLD}{Colors.CYAN}#{rec.id:<2d}{Colors.RESET} "
                f"{Colors.WHITE}{rec.name:<24s}{Colors.RESET} "
                f"{Colors.GRAY}{rec.exe_name:<20s}{Colors.RESET} "
                f"PID {rec.pid:<6d}  {rem}  auto-close:{ac}  [{status}]"
            )
        print()
        raw = input(
            f"{Colors.BOLD}Command{Colors.RESET} "
            "[t <id|all> <min|+min|-min|on|off> | x <id|all> stop | r refresh | b back]: "
        ).strip()
        if not raw or raw.lower() in ("b", "back", "q"):
            return
        if raw.lower() in ("r", "refresh"):
            continue

        parts = raw.split()
        cmd = parts[0].lower()
        if cmd in ("t", "timer", "ttl"):
            if len(parts) < 3:
                print_color("[!] Usage: t <id|name|all> <15|+5|-5|90s|1h|on|off>", Colors.YELLOW)
                continue
            target = parts[1]
            spec_tokens = parts[2:]
            mins = None
            delta = None
            ac_flag = None
            try:
                for tok in spec_tokens:
                    m, d, ac = parse_timer_spec(tok)
                    if m is not None:
                        mins = m
                    if d is not None:
                        delta = d
                    if ac is not None:
                        ac_flag = ac
                updated = session_store.update_timer(
                    target, minutes=mins, delta_minutes=delta, auto_close=ac_flag,
                )
            except (KeyError, ValueError) as exc:
                print_color(f"[ERROR] {exc}", Colors.RED)
                continue
            for rec in updated:
                _sync_tracker_record(tracker, rec)
                print_color(
                    f"[OK] #{rec.id} {rec.name}: {format_mmss(rec.remaining())} left, "
                    f"auto-close {'ON' if rec.auto_close else 'OFF'}.",
                    Colors.GREEN,
                )
        elif cmd in ("x", "stop", "kill", "keep"):
            if len(parts) < 2:
                print_color("[!] Usage: x <id|name|all>", Colors.YELLOW)
                continue
            clean = False if cmd == "keep" else None
            try:
                stopped = session_store.stop(parts[1], clean_files=clean)
            except KeyError as exc:
                print_color(f"[ERROR] {exc}", Colors.RED)
                continue
            stopped_pids = {rec.pid for rec in stopped}
            for quest in list(tracker.quests):
                if getattr(quest.proc, "pid", None) in stopped_pids:
                    tracker.remove(quest)
            names = ", ".join(f"#{r.id} {r.name}" for r in stopped)
            print_color(f"[OK] Stopped: {names}", Colors.GREEN)
        else:
            print_color("[ERROR] Unknown command. Use t, x, r, or b.", Colors.RED)


def _settings_mode() -> None:
    """View and update persistent Orbifier settings from the CLI."""
    while True:
        ui.print_boxed_title("SETTINGS", width=62, color=Colors.CYAN)
        vals = current_settings_dict()
        for key in user_settings.SETTINGS_KEYS:
            val = vals[key]
            if key == "QUEST_MINUTES":
                display = f"{val:g} min"
            elif key == "REMAINING_TIME_DELAY":
                display = f"{val:g}s after 00:00"
            else:
                display = val or "(Desktop default)"
            print(f"  {Colors.BOLD}{key:<22s}{Colors.RESET} {display}")
        print_color(f"\n[*] File: {user_settings.settings_path()}", Colors.GRAY)
        raw = input(
            f"{Colors.BOLD}Settings{Colors.RESET} [set <key> <value> | reset | b back]: "
        ).strip()
        if not raw or raw.lower() in ("b", "back", "q"):
            return
        lower = raw.lower()
        if lower == "reset":
            user_settings.delete_overrides()
            config.reset_overrides()
            print_color("[OK] Settings reset to defaults.", Colors.GREEN)
            continue
        parts = raw.split(None, 2)
        if parts[0].lower() == "set" and len(parts) == 3:
            key_arg, val_arg = parts[1], parts[2]
        elif len(parts) == 2:
            key_arg, val_arg = parts[0], parts[1]
        else:
            print_color("[!] Usage: set <key> <value> (e.g. set minutes 15, set auto-close off)", Colors.YELLOW)
            continue
        try:
            changed = apply_setting_change(key_arg, val_arg)
            k, v = next(iter(changed.items()))
            print_color(f"[OK] {k} = {v!r} (saved).", Colors.GREEN)
        except (ValueError, user_settings.SettingsError) as exc:
            print_color(f"[ERROR] {exc}", Colors.RED)


def _print_compact_menu(session_store: SessionStore, db) -> None:
    """Render a compact, high-signal interactive CLI menu without wiping scrollback."""
    active = session_store.list_active(prune=True)
    ac_text = "ON" if config.AUTO_CLOSE else "OFF"
    header = (
        f"Orbifier v{config.VERSION} CLI · headless keep-alive · "
        f"default {config.QUEST_MINUTES:g}m · auto-close {ac_text}"
    )
    print()
    print_color(header, Colors.CYAN, bold=True)
    if is_process_elevated():
        print_color(f"[!] {ELEVATED_WARNING}", Colors.YELLOW, bold=True)
    if active:
        now = time.time()
        shortest = min(active, key=lambda r: r.remaining(now))
        print_color(
            f"[*] Active: {len(active)} running · next {shortest.name} "
            f"({format_mmss(shortest.remaining(now))} left, "
            f"auto-close {'ON' if shortest.auto_close else 'OFF'})",
            Colors.GREEN,
        )
    if db is not None and getattr(db, "source", None):
        print_color(f"[*] DB: {db.source} ({len(db.games):,} games)", Colors.GRAY)

    entries = (
        ("1 / q", Colors.MAGENTA, "Quest Board", "Live quests & 1-key desktop/Steam launch"),
        ("2 / d", Colors.GREEN, "Game Database", "Search Discord's game list (cached)"),
        ("3 / m", Colors.GREEN, "Manual EXE", "Launch a custom executable"),
        ("4 / s", Colors.MAGENTA, "Steam Quest", "Write Steam manifest & launch"),
        ("5 / a", Colors.CYAN, "Active / Timer", "View running quests & change remaining time"),
        ("6 / c", Colors.YELLOW, "Settings", "Edit default timer, auto-close, output dir"),
        ("0 / x", Colors.RED, "Exit", ""),
    )
    for key, color, label, desc in entries:
        line = f"  {Colors.BOLD}{color}{key:<6}{Colors.RESET} {label:<16}"
        if desc:
            line += f"{Colors.GRAY}{desc}{Colors.RESET}"
        print(line)


def main(
    *,
    session_store: SessionStore | None = None,
    check_updates: bool = True,
) -> None:
    """Fast, headless interactive CLI loop."""
    ui.set_fast_mode(True)
    if check_updates:
        _run_update_check(async_mode=True)

    store = session_store if session_store is not None else SessionStore()
    faker = _make_faker()
    tracker = QuestTracker(config.QUEST_MINUTES * 60)
    db = None
    db_failed = False

    def ensure_db(*, force_refresh: bool = False):
        nonlocal db, db_failed
        if db is not None and not force_refresh:
            return db
        try:
            db = _make_db(force_refresh=force_refresh)
            db_failed = False
            return db
        except DatabaseLoadError as e:
            db_failed = True
            print_color(f"[!] Game database unavailable: {e}", Colors.YELLOW)
            return None

    try:
        while True:
            try:
                _print_compact_menu(store, db)
                choice = (
                    input(f"\n{Colors.BOLD}orbifier>{Colors.RESET} ")
                    .strip()
                    .lstrip("\ufeff")
                    .lower()
                )
                if choice in ("1", "q", "quest", "quests", "board"):
                    if db is None and not db_failed:
                        ensure_db()
                    try:
                        quest_board_mode(db, faker, tracker, session_store=store)
                    except TypeError:
                        quest_board_mode(db, faker, tracker)
                elif choice in ("2", "d", "db", "database"):
                    loaded = ensure_db()
                    if loaded is None:
                        continue
                    try:
                        database_mode(loaded, faker, tracker=tracker, session_store=store)
                    except TypeError:
                        database_mode(loaded, faker)
                elif choice in ("3", "m", "manual", "exe"):
                    _manual_mode_fast(faker, tracker, store)
                elif choice in ("4", "s", "steam"):
                    if db is None and not db_failed:
                        ensure_db()
                    try:
                        steam_quest_mode(faker, db=db, tracker=tracker, session_store=store)
                    except TypeError:
                        steam_quest_mode(faker, db=db)
                elif choice in ("5", "a", "active", "status", "timer"):
                    _active_quests_mode(store, tracker)
                elif choice in ("6", "c", "config", "settings"):
                    _settings_mode()
                elif choice in ("7", "credits"):
                    show_credits()
                elif choice in ("0", "x", "exit", "quit"):
                    break
                elif not choice:
                    continue
                else:
                    print_color("[ERROR] Choose 1-6 (or q/d/m/s/a/c/x).", Colors.RED)
            except KeyboardInterrupt:
                print_color("\n[!] Interrupted.", Colors.YELLOW)
                break
            except EOFError:
                break
    finally:
        _cleanup_session_quests(tracker, store)
