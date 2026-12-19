"""
cli.py – Fast, scriptable subcommand CLI and streamlined interactive launcher.

Entry point for ``orbifier-cli.exe``, ``orbifier.exe --cli``, and direct CLI
subcommands (``orbifier quests``, ``orbifier db``, ``orbifier manual``,
``orbifier steam``, ``orbifier active``, ``orbifier timer``, ``orbifier stop``,
``orbifier config``).

All CLI launches use the headless Win32 keep-alive (zero Tkinter/GUI popups),
register in ``SessionStore`` for cross-command ``active`` / ``timer`` / ``stop``
control, and skip cosmetic spinner delays.
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext, redirect_stdout
import io
import json
import math
from pathlib import Path
import re
import sys
import time
from typing import Sequence

from . import config, main as interactive_main, steam, textmatch, ui, user_settings
from .discord_db import DiscordGamesDB
from .errors import DatabaseLoadError, OrbifierError
from .faker import GameFaker
from .headless_timer import read_control_state
from .quest_board import QuestBoard, QuestInfo, load_quest_board
from .quest_launch import launch_quest
from .quests import format_mmss
from .session_store import ActiveQuestRecord, SessionStore, is_pid_alive
from .ui import Colors, print_color

_NEG_DELTA_PREFIX = "__ORBIFIER_NEG__"
_NEG_DELTA_RE = re.compile(r"^-(?:\d+(?:\.\d+)?|\.\d+)[smh]?$", re.IGNORECASE)
_TIMER_CMDS = frozenset({"timer", "ttl", "autoclose"})
_GLOBAL_FLAGS_NO_VAL = frozenset({
    "--json", "-q", "--quiet", "--no-color", "--color",
    "--refresh", "--no-update-check",
})


# ── Output & parsing helpers ──────────────────────────────────────────────────

def _emit_json(data: object) -> None:
    print(json.dumps(data, indent=2, default=str))


def _err(message: str, *, json_mode: bool = False) -> int:
    if json_mode:
        _emit_json({"ok": False, "error": message})
    else:
        print(f"[ERROR] {message}", file=sys.stderr)
    return 1


def _validate_minutes(raw: float | None) -> float | None:
    if raw is None:
        return None
    val = float(raw)
    if not math.isfinite(val) or not 0 < val <= 1440:
        raise ValueError("Minutes must be between 0 and 1440.")
    return val


def _resolve_output_dir(explicit: str | None) -> Path | None:
    if explicit:
        return Path(explicit).expanduser()
    configured = str(getattr(config, "OUTPUT_DIR", "") or "").strip()
    return Path(configured).expanduser() if configured else None


def _resolve_auto_close(args) -> bool:
    flag = getattr(args, "auto_close", None)
    return bool(config.AUTO_CLOSE if flag is None else flag)


def _resolve_clean_files(args) -> bool | None:
    return getattr(args, "clean_files", None)


def _suppress_stdout_if(silent: bool):
    return redirect_stdout(io.StringIO()) if silent else nullcontext()


def _preprocess_argv(argv: Sequence[str]) -> list[str]:
    """Allow negative numeric deltas (e.g. ``timer 1 -5``) without argparse flag errors."""
    tokens = [a for a in argv if a != "--cli"]
    cmd = None
    for tok in tokens:
        if tok.startswith("-"):
            continue
        cmd = tok.lower()
        break
    if cmd not in _TIMER_CMDS:
        return tokens

    out: list[str] = []
    seen_cmd = False
    for tok in tokens:
        if not seen_cmd and not tok.startswith("-"):
            seen_cmd = True
            out.append(tok)
            continue
        if seen_cmd and _NEG_DELTA_RE.match(tok):
            out.append(_NEG_DELTA_PREFIX + tok)
        else:
            out.append(tok)
    return out


def _decode_timer_token(tok: str) -> str:
    if tok.startswith(_NEG_DELTA_PREFIX):
        return tok[len(_NEG_DELTA_PREFIX):]
    return tok


def _load_db(*, refresh: bool = False, quiet: bool = True, required: bool = True) -> DiscordGamesDB | None:
    try:
        return DiscordGamesDB(use_cache=True, force_refresh=refresh, quiet=quiet)
    except DatabaseLoadError:
        if required:
            raise
        return None


def _load_board(*, refresh: bool = False) -> QuestBoard:
    try:
        return load_quest_board(use_cache=True, force_refresh=refresh)
    except TypeError:
        return load_quest_board()


def _filter_quests(board: QuestBoard, region: str, query: str, desktop_only: bool) -> list[QuestInfo]:
    results = board.filter(region=(region or "ALL").strip().upper(), desktop_only=desktop_only)
    needle = textmatch.normalize(query or "")
    if not needle:
        return results
    return [
        q for q in results
        if needle in textmatch.normalize(f"{q.name} {q.app_name}")
    ]


def _resolve_quest_target(quests: list[QuestInfo], target: str) -> QuestInfo:
    raw = str(target or "").strip()
    if not raw:
        raise ValueError("Specify a quest index, app ID, or name.")

    # Exact Discord app ID or Steam app ID match takes priority for numeric targets
    # outside list bounds; inside list bounds, check exact app ID first too.
    if raw.isdigit():
        for q in quests:
            if q.app_id == raw or (q.steam_app_id and q.steam_app_id == raw):
                return q
        idx = int(raw)
        if 1 <= idx <= len(quests):
            return quests[idx - 1]
        raise KeyError(
            f"No quest matches index/app ID {raw!r} "
            f"(available indices: 1-{len(quests)})."
        )

    needle = textmatch.normalize(raw)
    exact = [
        q for q in quests
        if textmatch.normalize(q.name) == needle or textmatch.normalize(q.app_name) == needle
    ]
    if exact:
        return exact[0]
    partial = [
        q for q in quests
        if needle in textmatch.normalize(f"{q.name} {q.app_name}")
    ]
    if partial:
        return partial[0]
    raise KeyError(f"No active quest matching {target!r}.")


def _resolve_db_game(db: DiscordGamesDB, target: str) -> dict:
    raw = str(target or "").strip()
    if not raw:
        raise ValueError("Specify a game name or Discord app ID.")
    if raw.isdigit():
        exact = db.get_game_by_app_id(raw)
        if exact is not None:
            return exact
    matches = db.search_games(raw)
    if not matches:
        raise KeyError(f"No game in Discord database matching {target!r}.")
    return matches[0]


def _record_payload(rec: ActiveQuestRecord, *, now: float | None = None, alive: bool = True) -> dict:
    cur = time.time() if now is None else now
    rem = rec.remaining(cur)
    return {
        "id": rec.id,
        "name": rec.name,
        "exe_name": rec.exe_name,
        "exe_path": rec.exe_path,
        "pid": rec.pid,
        "kind": rec.kind,
        "status": rec.status(alive=alive, now=cur),
        "remaining_s": round(rem, 1),
        "remaining": format_mmss(rem),
        "duration_s": round(rec.duration_s, 1),
        "remaining_time_delay_s": round(rec.remaining_time_delay_s, 1),
        "auto_close": rec.auto_close,
    }


def _wait_for_record(
    store: SessionStore,
    rec: ActiveQuestRecord,
    *,
    clean_files: bool | None = None,
    quiet: bool = False,
    json_mode: bool = False,
    poll_s: float = 0.5,
) -> int:
    """Stay attached with a low-CPU live countdown until exit or Ctrl+C."""
    cf_path = Path(rec.control_file) if rec.control_file else None
    is_tty = False
    try:
        is_tty = sys.stdout.isatty() and not quiet and not json_mode
    except Exception:
        is_tty = False

    duration_s = rec.duration_s
    started = rec.started
    auto_close = rec.auto_close
    last_len = 0

    try:
        while store.is_record_alive(rec):
            if cf_path is not None:
                state = read_control_state(cf_path)
                if state:
                    duration_s = state["duration_s"]
                    started = state["started"]
                    auto_close = state["auto_close"]
            rem = max(0.0, duration_s - (time.time() - started))
            if is_tty:
                ac_str = "ON" if auto_close else "OFF"
                line = (
                    f"[{rec.id}] {rec.exe_name}  {format_mmss(rem)} left  "
                    f"auto-close: {ac_str}  (Ctrl+C to stop)"
                )
                pad = max(0, last_len - len(line))
                sys.stdout.write("\r" + line + (" " * pad))
                sys.stdout.flush()
                last_len = len(line)
            time.sleep(poll_s)
    except KeyboardInterrupt:
        if is_tty:
            sys.stdout.write("\n")
            sys.stdout.flush()
        store.stop(rec.id, clean_files=clean_files)
        if json_mode:
            _emit_json({"ok": True, "stopped": rec.id, "interrupted": True})
        elif not quiet:
            print_color(f"[!] Stopped #{rec.id} {rec.name}.", Colors.YELLOW)
        return 130

    if is_tty:
        sys.stdout.write("\n")
        sys.stdout.flush()
    store.list_active(prune=True, auto_clean_dead=clean_files)
    if json_mode:
        _emit_json({"ok": True, "completed": rec.id, "name": rec.name})
    elif not quiet:
        print_color(f"[OK] #{rec.id} {rec.name} completed and exited.", Colors.GREEN)
    return 0


def _print_launch_result(rec: ActiveQuestRecord, *, json_mode: bool, quiet: bool) -> None:
    if json_mode:
        _emit_json({"ok": True, "quest": _record_payload(rec)})
        return
    if quiet:
        print(rec.id)
        return
    ac_text = "ON" if rec.auto_close else "OFF"
    print_color(
        f"[OK] #{rec.id} {rec.name} running as {rec.exe_name} "
        f"(PID {rec.pid}, {format_mmss(rec.remaining())}, auto-close {ac_text})",
        Colors.GREEN,
        bold=True,
    )
    print_color(f"     Path: {rec.exe_path}", Colors.GRAY)
    print_color(
        f"     Adjust timer: orbifier-cli timer {rec.id} +5 | --off   "
        f"Stop: orbifier-cli stop {rec.id}",
        Colors.GRAY,
    )


# ── Subcommand handlers ───────────────────────────────────────────────────────

def _cmd_quests_list(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    refresh = bool(getattr(args, "refresh", False))
    region = (getattr(args, "region", None) or "ALL").strip().upper()
    search = getattr(args, "search", "") or ""
    desktop_only = not bool(getattr(args, "all_tasks", False))

    try:
        board = _load_board(refresh=refresh)
    except OrbifierError as e:
        return _err(f"Quest data could not be loaded: {e}", json_mode=json_mode)

    db = _load_db(refresh=refresh, quiet=True, required=False)
    quests = _filter_quests(board, region, search, desktop_only)

    if json_mode:
        rows = []
        for idx, q in enumerate(quests, 1):
            game = db.get_game_by_app_id(q.app_id) if db else None
            exe = db.get_win32_executable(game) if game else None
            rows.append({
                "index": idx,
                "name": q.name,
                "app_name": q.app_name,
                "app_id": q.app_id,
                "reward": q.reward,
                "supported": q.supported,
                "tasks": sorted(q.tasks),
                "target_seconds": q.target_seconds,
                "recommended_minutes": q.recommended_minutes(config.QUEST_MINUTES),
                "desktop_exe": exe,
                "steam_app_id": q.steam_app_id or None,
                "region": q.availability.label(),
                "expires": q.expires_label(),
            })
        _emit_json({"region": region, "desktop_only": desktop_only, "count": len(rows), "quests": rows})
        return 0

    if not quests:
        print_color(f"[*] 0 quests matching region={region}" + (f" search={search!r}" if search else "") + ".", Colors.YELLOW)
        return 0

    scope = "desktop" if desktop_only else "all tasks"
    print_color(f"Quest Board · {region} · {len(quests)} quests ({scope})", Colors.MAGENTA, bold=True)
    for idx, q in enumerate(quests, 1):
        game = db.get_game_by_app_id(q.app_id) if db else None
        exe = db.get_win32_executable(game) if game else None
        dur = q.duration_label() or f"{config.QUEST_MINUTES:g}m"
        desktop_txt = exe or ("db offline" if db is None else "no exe")
        steam_txt = f"steam:{q.steam_app_id}" if q.steam_app_id else "no steam"
        print(
            f"  {idx:2d}. {q.name:<40s} [{dur:>4s}]  app:{q.app_id}  "
            f"{desktop_txt}  |  {steam_txt}  |  {q.availability.label()}  |  {q.ends_text()}"
        )
    return 0


def _cmd_quests_launch(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    quiet = bool(getattr(args, "quiet", False))
    refresh = bool(getattr(args, "refresh", False))
    region = (getattr(args, "region", None) or "ALL").strip().upper()
    search = getattr(args, "search", "") or ""
    desktop_only = not bool(getattr(args, "all_tasks", False))

    try:
        minutes = _validate_minutes(getattr(args, "minutes", None))
    except ValueError as e:
        return _err(str(e), json_mode=json_mode)

    try:
        board = _load_board(refresh=refresh)
    except OrbifierError as e:
        return _err(f"Quest data could not be loaded: {e}", json_mode=json_mode)

    quests = _filter_quests(board, region, search, desktop_only)
    try:
        quest = _resolve_quest_target(quests, args.target)
    except (KeyError, ValueError) as e:
        return _err(str(e), json_mode=json_mode)

    db = _load_db(refresh=refresh, quiet=True, required=False)
    mode = getattr(args, "mode", "auto") or "auto"
    if mode == "auto":
        game = db.get_game_by_app_id(quest.app_id) if db else None
        has_desktop = bool(game and db.get_win32_executable(game))
        if has_desktop:
            mode = "desktop"
        elif quest.steam_app_id:
            mode = "steam"
        else:
            mode = "desktop"

    out_dir = _resolve_output_dir(getattr(args, "out", None))
    steam_path = None
    if mode == "steam":
        raw_steam = getattr(args, "steam_path", None)
        steam_path = Path(raw_steam).expanduser() if raw_steam else steam.get_steam_path()
        if steam_path is None or not steam.is_steam_library(steam_path):
            return _err(
                "Steam library not found. Pass --steam-path <folder containing steamapps>.",
                json_mode=json_mode,
            )

    faker = GameFaker(headless=True)
    control_file = store.new_control_file(quest.app_name or quest.name)
    auto_close = _resolve_auto_close(args)
    manifest_mode = getattr(args, "manifest", "installed") or "installed"

    try:
        with _suppress_stdout_if(json_mode or quiet):
            result = launch_quest(
                quest,
                mode,
                faker=faker,
                db=db,
                output_dir=out_dir,
                steam_path=steam_path,
                minutes=minutes,
                auto_close=auto_close,
                manifest_mode=manifest_mode,
                cleanup_manifest=True,
                control_file=control_file,
            )
    except OrbifierError as e:
        control_file.unlink(missing_ok=True)
        return _err(str(e), json_mode=json_mode)

    cleanup_root = (
        steam.steamapps_path(steam_path) / "common"
        if mode == "steam" and steam_path is not None
        else (out_dir if out_dir is not None else faker.desktop_path / config.FAKE_EXE_DIR)
    )
    helpers = tuple(faker.owned_helpers(Path(result.exe_path).resolve().parent))
    extra = (result.manifest_path,) if result.manifest_path else ()
    rec = store.register(
        name=result.name,
        exe_path=result.exe_path,
        pid=result.proc.pid,
        duration_s=result.duration_s,
        started=result.started,
        auto_close=result.auto_close,
        control_file=control_file,
        cleanup_root=cleanup_root,
        cleanup_files=helpers,
        cleanup_extra=extra,
        kind=result.kind,
        remaining_time_delay_s=getattr(result, "remaining_time_delay_s", 0.0),
    )

    if getattr(args, "wait", False):
        if not json_mode and not quiet:
            _print_launch_result(rec, json_mode=False, quiet=False)
        return _wait_for_record(
            store, rec,
            clean_files=_resolve_clean_files(args),
            quiet=quiet,
            json_mode=json_mode,
        )

    _print_launch_result(rec, json_mode=json_mode, quiet=quiet)
    return 0


def _cmd_db_search(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    refresh = bool(getattr(args, "refresh", False))
    limit = getattr(args, "limit", None)
    try:
        db = _load_db(refresh=refresh, quiet=True, required=True)
    except DatabaseLoadError as e:
        return _err(str(e), json_mode=json_mode)

    query = args.query
    exact = db.get_game_by_app_id(query) if query.isdigit() else None
    matches = [exact] if exact is not None else db.search_games(query)
    if limit is not None and limit > 0:
        matches = matches[:limit]

    if json_mode:
        rows = [
            {
                "id": str(g.get("id", "")),
                "name": g.get("name", ""),
                "exe": db.get_win32_executable(g),
                "aliases": list(g.get("aliases") or []),
            }
            for g in matches
        ]
        _emit_json({"query": query, "source": db.source, "count": len(rows), "games": rows})
        return 0

    if not matches:
        print_color(f"[!] No games match {query!r}.", Colors.YELLOW)
        return 0

    print_color(f"Found {len(matches)} games ({db.source}):", Colors.GREEN, bold=True)
    for idx, g in enumerate(matches, 1):
        exe = db.get_win32_executable(g) or ("no win32 exe" if sys.platform == "win32" else "no executable")
        print(f"  {idx:2d}. {g.get('name', 'Unknown'):<36s} [{g.get('id', '')}]  {exe}")
    return 0


def _cmd_db_launch(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    quiet = bool(getattr(args, "quiet", False))
    refresh = bool(getattr(args, "refresh", False))

    try:
        minutes = _validate_minutes(getattr(args, "minutes", None))
    except ValueError as e:
        return _err(str(e), json_mode=json_mode)

    try:
        db = _load_db(refresh=refresh, quiet=True, required=True)
        game = _resolve_db_game(db, args.target)
    except (DatabaseLoadError, KeyError, ValueError) as e:
        return _err(str(e), json_mode=json_mode)

    exe_name = getattr(args, "exe", None) or db.get_win32_executable(game)
    if not exe_name:
        return _err(
            f"No Windows executable found for {game.get('name')}. Pass --exe <name>.",
            json_mode=json_mode,
        )

    out_dir = _resolve_output_dir(getattr(args, "out", None))
    faker = GameFaker(headless=True)
    try:
        target_path = faker.game_path(exe_name, out_dir)
    except ValueError as e:
        return _err(str(e), json_mode=json_mode)

    mins = float(config.QUEST_MINUTES if minutes is None else minutes)
    auto_close = _resolve_auto_close(args)
    duration_s = max(1.0, mins * 60.0)
    start_time = time.time()
    control_file = store.new_control_file(game.get("name") or target_path.stem)

    with _suppress_stdout_if(json_mode or quiet):
        created = faker.create_fake_game(exe_name, output_dir=out_dir)
        if not created:
            control_file.unlink(missing_ok=True)
            return _err(f"Could not create {exe_name}.", json_mode=json_mode)
        proc = faker.launch_executable(
            created,
            duration_s=duration_s,
            start_time=start_time,
            auto_close=auto_close,
            announce=False,
            control_file=control_file,
        )

    if not proc:
        faker.delete_fake_game(exe_name, output_dir=out_dir)
        control_file.unlink(missing_ok=True)
        return _err(f"Could not start {created.name}.", json_mode=json_mode)

    cleanup_root = out_dir if out_dir is not None else faker.desktop_path / config.FAKE_EXE_DIR
    helpers = tuple(faker.owned_helpers(created.resolve().parent))
    rec = store.register(
        name=game.get("name") or created.stem,
        exe_path=created,
        pid=proc.pid,
        duration_s=duration_s,
        started=start_time,
        auto_close=auto_close,
        control_file=control_file,
        cleanup_root=cleanup_root,
        cleanup_files=helpers,
        kind="db",
    )

    if getattr(args, "wait", False):
        if not json_mode and not quiet:
            _print_launch_result(rec, json_mode=False, quiet=False)
        return _wait_for_record(
            store, rec,
            clean_files=_resolve_clean_files(args),
            quiet=quiet,
            json_mode=json_mode,
        )

    _print_launch_result(rec, json_mode=json_mode, quiet=quiet)
    return 0


def _cmd_db_delete(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    refresh = bool(getattr(args, "refresh", False))
    try:
        db = _load_db(refresh=refresh, quiet=True, required=True)
        game = _resolve_db_game(db, args.target)
    except (DatabaseLoadError, KeyError, ValueError) as e:
        return _err(str(e), json_mode=json_mode)

    exe_name = getattr(args, "exe", None) or db.get_win32_executable(game)
    if not exe_name:
        return _err(f"No Windows executable for {game.get('name')}. Pass --exe <name>.", json_mode=json_mode)

    out_dir = _resolve_output_dir(getattr(args, "out", None))
    faker = GameFaker(headless=True)
    res = faker.delete_fake_game(exe_name, output_dir=out_dir)
    deleted = bool(res.get("executable") and res["executable"][1])
    path = res["executable"][0] if res.get("executable") else None
    if json_mode:
        _emit_json({"ok": True, "deleted": deleted, "path": str(path) if path else None})
    elif deleted:
        print_color(f"[OK] Deleted game file: {path}", Colors.GREEN)
    else:
        print_color("[!] No game file found to delete.", Colors.YELLOW)
    return 0


def _cmd_manual(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    quiet = bool(getattr(args, "quiet", False))
    out_dir = _resolve_output_dir(getattr(args, "out", None))
    faker = GameFaker(headless=True)

    exe_name = args.exe_name
    is_delete = bool(getattr(args, "delete", False))
    if exe_name.lower() == "delete" and getattr(args, "extra_exe", None):
        is_delete = True
        exe_name = args.extra_exe

    try:
        target_path = faker.game_path(exe_name, out_dir)
    except ValueError as e:
        return _err(str(e), json_mode=json_mode)

    if is_delete:
        res = faker.delete_fake_game(exe_name, output_dir=out_dir)
        deleted = bool(res.get("executable") and res["executable"][1])
        path = res["executable"][0] if res.get("executable") else target_path
        if json_mode:
            _emit_json({"ok": True, "deleted": deleted, "path": str(path) if path else None})
        elif deleted:
            print_color(f"[OK] Deleted game file: {path}", Colors.GREEN)
        else:
            print_color("[!] No game file found to delete.", Colors.YELLOW)
        return 0

    try:
        minutes = _validate_minutes(getattr(args, "minutes", None))
    except ValueError as e:
        return _err(str(e), json_mode=json_mode)

    mins = float(config.QUEST_MINUTES if minutes is None else minutes)
    auto_close = _resolve_auto_close(args)
    duration_s = max(1.0, mins * 60.0)
    start_time = time.time()
    control_file = store.new_control_file(target_path.stem)

    with _suppress_stdout_if(json_mode or quiet):
        created = faker.create_fake_game(exe_name, output_dir=out_dir)
        if not created:
            control_file.unlink(missing_ok=True)
            return _err(f"Could not create {exe_name}.", json_mode=json_mode)
        proc = faker.launch_executable(
            created,
            duration_s=duration_s,
            start_time=start_time,
            auto_close=auto_close,
            announce=False,
            control_file=control_file,
        )

    if not proc:
        faker.delete_fake_game(exe_name, output_dir=out_dir)
        control_file.unlink(missing_ok=True)
        return _err(f"Could not start {created.name}.", json_mode=json_mode)

    cleanup_root = out_dir if out_dir is not None else faker.desktop_path / config.FAKE_EXE_DIR
    helpers = tuple(faker.owned_helpers(created.resolve().parent))
    rec = store.register(
        name=created.stem,
        exe_path=created,
        pid=proc.pid,
        duration_s=duration_s,
        started=start_time,
        auto_close=auto_close,
        control_file=control_file,
        cleanup_root=cleanup_root,
        cleanup_files=helpers,
        kind="manual",
    )

    if getattr(args, "wait", False):
        if not json_mode and not quiet:
            _print_launch_result(rec, json_mode=False, quiet=False)
        return _wait_for_record(
            store, rec,
            clean_files=_resolve_clean_files(args),
            quiet=quiet,
            json_mode=json_mode,
        )

    _print_launch_result(rec, json_mode=json_mode, quiet=quiet)
    return 0


def _cmd_steam_search(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    results = steam.search_steam_games(args.query, quiet=True)
    if json_mode:
        _emit_json({"query": args.query, "count": len(results), "results": results})
        return 0
    if not results:
        print_color(f"[!] No Steam results match {args.query!r}.", Colors.YELLOW)
        return 0
    print_color(f"Found {len(results)} Steam results:", Colors.GREEN, bold=True)
    for idx, g in enumerate(results, 1):
        print(f"  {idx:2d}. {g.get('name', 'Unknown'):<42s} (app ID {g.get('id')})")
    return 0


def _cmd_steam_launch(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    quiet = bool(getattr(args, "quiet", False))
    refresh = bool(getattr(args, "refresh", False))

    try:
        minutes = _validate_minutes(getattr(args, "minutes", None))
    except ValueError as e:
        return _err(str(e), json_mode=json_mode)

    raw_steam = getattr(args, "steam_path", None)
    steam_path = Path(raw_steam).expanduser() if raw_steam else steam.get_steam_path()
    if steam_path is None or not steam.is_steam_library(steam_path):
        return _err(
            "Steam library not found. Pass --steam-path <folder containing steamapps>.",
            json_mode=json_mode,
        )

    target = str(args.target).strip()
    if target.isascii() and target.isdigit() and int(target) > 0:
        appid = int(target)
    else:
        found = steam.search_steam_games(target, quiet=True)
        if not found:
            return _err(f"No Steam game matching {target!r}.", json_mode=json_mode)
        appid = int(found[0]["id"])

    db = _load_db(refresh=refresh, quiet=True, required=False)
    fetched = steam.fetch_steam_app_info(appid, quiet=True)
    if fetched:
        info = dict(fetched)
        info["executable"] = steam.resolve_steam_executable(appid, info, db=db)
    else:
        known = steam.known_steam_app(appid)
        if not known and not (getattr(args, "install_dir", None) and getattr(args, "exe", None)):
            return _err(
                f"Could not fetch Steam metadata for app ID {appid}. "
                "Provide --install-dir and --exe to override.",
                json_mode=json_mode,
            )
        info = dict(known) if known else {
            "name": f"App {appid}",
            "installdir": args.install_dir,
            "executable": args.exe,
            "depot_id": None,
        }

    if getattr(args, "install_dir", None):
        info["installdir"] = args.install_dir
    info["installdir"] = steam.sanitize_installdir(info["installdir"])
    if getattr(args, "exe", None):
        info["executable"] = args.exe.replace("\\", "/")

    return _launch_steam_info(args, store, steam_path, appid, info, minutes=minutes)


def _cmd_steam_manual(args, store: SessionStore) -> int:
    """Launch a Steam setup from values typed by the user, with no Steam lookup."""
    json_mode = bool(getattr(args, "json", False))
    try:
        minutes = _validate_minutes(getattr(args, "minutes", None))
        info = steam.manual_steam_info(
            args.appid, args.install_dir, args.exe, getattr(args, "name", None),
        )
    except ValueError as e:
        return _err(str(e), json_mode=json_mode)

    raw_steam = getattr(args, "steam_path", None)
    steam_path = Path(raw_steam).expanduser() if raw_steam else steam.get_steam_path()
    if steam_path is None or not steam.is_steam_library(steam_path):
        return _err(
            "Steam library not found. Pass --steam-path <folder containing steamapps>.",
            json_mode=json_mode,
        )
    return _launch_steam_info(args, store, steam_path, int(args.appid), info, minutes=minutes)


def _launch_steam_info(args, store: SessionStore, steam_path: Path, appid: int,
                       info: dict, *, minutes) -> int:
    """Write the manifest and game file for *info*, launch it, and register it."""
    json_mode = bool(getattr(args, "json", False))
    quiet = bool(getattr(args, "quiet", False))
    manifest_mode = getattr(args, "manifest", "installed") or "installed"
    try:
        fake_exe = steam.steam_fake_exe_path(steam_path, info["installdir"], info["executable"])
    except ValueError as e:
        return _err(str(e), json_mode=json_mode)

    faker = GameFaker(headless=True)
    mins = float(config.QUEST_MINUTES if minutes is None else minutes)
    auto_close = _resolve_auto_close(args)
    duration_s = max(1.0, mins * 60.0)
    start_time = time.time()
    control_file = store.new_control_file(info["name"])

    acf = steam.generate_appmanifest(
        appid, info["name"], info["installdir"], steam_path,
        depot_id=info.get("depot_id"), manifest_mode=manifest_mode, quiet=True,
    )
    if not acf:
        control_file.unlink(missing_ok=True)
        return _err("Could not create the Steam manifest.", json_mode=json_mode)

    if not steam.create_steam_fake_exe(faker, fake_exe, info["executable"], quiet=True):
        acf.unlink(missing_ok=True)
        control_file.unlink(missing_ok=True)
        return _err("Could not create the Steam game file.", json_mode=json_mode)

    with _suppress_stdout_if(json_mode or quiet):
        proc = faker.launch_executable(
            fake_exe,
            duration_s=duration_s,
            start_time=start_time,
            auto_close=auto_close,
            announce=False,
            control_file=control_file,
        )

    if not proc:
        steam.delete_steam_game(steam_path, appid, info["installdir"], info["executable"])
        control_file.unlink(missing_ok=True)
        return _err(f"Could not start {fake_exe.name}.", json_mode=json_mode)

    cleanup_root = steam.steamapps_path(steam_path) / "common"
    helpers = tuple(faker.owned_helpers(fake_exe.resolve().parent))
    rec = store.register(
        name=info["name"],
        exe_path=fake_exe,
        pid=proc.pid,
        duration_s=duration_s,
        started=start_time,
        auto_close=auto_close,
        control_file=control_file,
        cleanup_root=cleanup_root,
        cleanup_files=helpers,
        cleanup_extra=(acf,),
        kind="steam",
    )

    if getattr(args, "wait", False):
        if not json_mode and not quiet:
            _print_launch_result(rec, json_mode=False, quiet=False)
        return _wait_for_record(
            store, rec,
            clean_files=_resolve_clean_files(args),
            quiet=quiet,
            json_mode=json_mode,
        )

    _print_launch_result(rec, json_mode=json_mode, quiet=quiet)
    return 0


def _cmd_steam_delete(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    raw_steam = getattr(args, "steam_path", None)
    steam_path = Path(raw_steam).expanduser() if raw_steam else steam.get_steam_path()
    if steam_path is None or not steam.is_steam_library(steam_path):
        return _err(
            "Steam library not found. Pass --steam-path <folder containing steamapps>.",
            json_mode=json_mode,
        )

    try:
        appid = int(args.appid)
        if appid <= 0:
            raise ValueError
    except ValueError:
        return _err("Enter a positive numeric Steam app ID.", json_mode=json_mode)

    installdir = getattr(args, "install_dir", None)
    executable = getattr(args, "exe", None)
    if not installdir or not executable:
        known = steam.known_steam_app(appid)
        fetched = known or steam.fetch_steam_app_info(appid, quiet=True) or {}
        installdir = installdir or fetched.get("installdir") or f"App{appid}"
        executable = executable or fetched.get("executable") or "Game.exe"

    res = steam.delete_steam_game(steam_path, appid, installdir, executable)
    manifest_del = bool(res.get("manifest") and res["manifest"][1])
    exe_del = bool(res.get("executable") and res["executable"][1])
    folder_del = bool(res.get("folder") and res["folder"][1])
    if json_mode:
        _emit_json({
            "ok": True,
            "appid": appid,
            "manifest_deleted": manifest_del,
            "executable_deleted": exe_del,
            "folder_deleted": folder_del,
        })
        return 0
    if manifest_del or exe_del or folder_del:
        if manifest_del:
            print_color(f"[OK] Deleted manifest: {res['manifest'][0]}", Colors.GREEN)
        if exe_del:
            print_color(f"[OK] Deleted game file: {res['executable'][0]}", Colors.GREEN)
        if folder_del:
            print_color(f"[OK] Removed empty folder: {res['folder'][0]}", Colors.GREEN)
    else:
        print_color("[!] No Steam files were deleted.", Colors.YELLOW)
    return 0


def _cmd_active(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    prune = not bool(getattr(args, "no_prune", False))
    records = store.list_active(prune=prune)
    now = time.time()

    if json_mode:
        _emit_json({
            "count": len(records),
            "quests": [_record_payload(r, now=now, alive=True) for r in records],
        })
        return 0

    if not records:
        print_color("[*] No active quests running.", Colors.GRAY)
        return 0

    print_color(f"Active Quests ({len(records)}):", Colors.GREEN, bold=True)
    for rec in records:
        rem = format_mmss(rec.remaining(now))
        ac = "ON" if rec.auto_close else "OFF"
        st = rec.status(alive=True, now=now)
        print(
            f"  #{rec.id:<2d} {rec.name:<24s} {rec.exe_name:<20s} "
            f"PID {rec.pid:<6d}  {rem}  auto-close:{ac:<3s}  [{st}]  ({rec.kind})"
        )
    return 0


def _cmd_timer(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    quiet = bool(getattr(args, "quiet", False))

    minutes: float | None = None
    delta: float | None = None
    auto_close: bool | None = getattr(args, "auto_close", None)

    for raw_tok in getattr(args, "values", []) or []:
        tok = _decode_timer_token(raw_tok)
        try:
            m, d, ac = interactive_main.parse_timer_spec(tok)
        except ValueError as e:
            return _err(str(e), json_mode=json_mode)
        if m is not None:
            if minutes is not None or delta is not None:
                return _err("Specify only one duration or delta value.", json_mode=json_mode)
            minutes = m
        if d is not None:
            if minutes is not None or delta is not None:
                return _err("Specify only one duration or delta value.", json_mode=json_mode)
            delta = d
        if ac is not None:
            auto_close = ac

    if minutes is None and delta is None and auto_close is None:
        return _err(
            "Specify a new duration (e.g. 15, +5, -5, 90s, 1h) or --on / --off.",
            json_mode=json_mode,
        )

    try:
        updated = store.update_timer(
            args.target,
            minutes=minutes,
            delta_minutes=delta,
            auto_close=auto_close,
        )
    except (KeyError, ValueError) as e:
        return _err(str(e), json_mode=json_mode)

    now = time.time()
    if json_mode:
        _emit_json({
            "ok": True,
            "updated": [_record_payload(r, now=now, alive=True) for r in updated],
        })
        return 0
    if not quiet:
        for rec in updated:
            ac_text = "ON" if rec.auto_close else "OFF"
            print_color(
                f"[OK] #{rec.id} {rec.name}: {format_mmss(rec.remaining(now))} remaining, "
                f"auto-close {ac_text}.",
                Colors.GREEN,
            )
    return 0


def _cmd_stop(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    quiet = bool(getattr(args, "quiet", False))
    target = "all" if getattr(args, "all", False) else getattr(args, "target", None)
    if not target:
        return _err("Specify a quest ID, name, or 'all' (or --all).", json_mode=json_mode)

    clean = _resolve_clean_files(args)
    try:
        stopped = store.stop(target, clean_files=clean)
    except KeyError as e:
        return _err(str(e), json_mode=json_mode)

    should_clean = config.AUTO_CLEAN if clean is None else bool(clean)
    if json_mode:
        _emit_json({
            "ok": True,
            "cleaned_files": should_clean,
            "stopped": [
                {"id": r.id, "name": r.name, "exe_name": r.exe_name, "pid": r.pid}
                for r in stopped
            ],
        })
        return 0
    if not quiet:
        suffix = "files removed" if should_clean else "files kept"
        for rec in stopped:
            print_color(f"[OK] Stopped #{rec.id} {rec.name} ({suffix}).", Colors.GREEN)
    return 0


def _cmd_config(args, store: SessionStore) -> int:
    json_mode = bool(getattr(args, "json", False))
    action = getattr(args, "config_action", None) or "show"

    if action == "show":
        vals = interactive_main.current_settings_dict()
        path = str(user_settings.settings_path())
        if json_mode:
            _emit_json({"settings": vals, "path": path})
            return 0
        print_color("Orbifier Settings:", Colors.CYAN, bold=True)
        for key in user_settings.SETTINGS_KEYS:
            val = vals[key]
            if key == "QUEST_MINUTES":
                display = f"{val:g} min"
            elif key == "REMAINING_TIME_DELAY":
                display = f"{val:g}s after 00:00"
            else:
                display = val if val != "" else "(Desktop default)"
            print(f"  {key:<22s} {display}")
        print_color(f"File: {path}", Colors.GRAY)
        return 0

    if action == "set":
        try:
            changed = interactive_main.apply_setting_change(args.key, args.value)
        except (ValueError, user_settings.SettingsError) as e:
            return _err(str(e), json_mode=json_mode)
        key, val = next(iter(changed.items()))
        if json_mode:
            _emit_json({"ok": True, "updated": {key: val}, "path": str(user_settings.settings_path())})
        else:
            print_color(f"[OK] {key} = {val!r} (saved).", Colors.GREEN)
        return 0

    if action == "reset":
        removed = user_settings.delete_overrides()
        config.reset_overrides()
        if json_mode:
            _emit_json({"ok": True, "removed_file": removed, "settings": interactive_main.current_settings_dict()})
        else:
            print_color("[OK] Settings reset to defaults.", Colors.GREEN)
        return 0

    return _err(f"Unknown config action: {action}", json_mode=json_mode)


# ── Parser construction ───────────────────────────────────────────────────────

def _add_global_flags(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    d = argparse.SUPPRESS if suppress else False
    dn = argparse.SUPPRESS if suppress else None
    parser.add_argument("--json", action="store_true", default=d, help="Output machine-readable JSON")
    parser.add_argument("-q", "--quiet", action="store_true", default=d, help="Minimal output")
    color_grp = parser.add_mutually_exclusive_group()
    color_grp.add_argument("--no-color", dest="color_mode", action="store_const", const=False, default=dn, help="Disable ANSI colors")
    color_grp.add_argument("--color", dest="color_mode", action="store_const", const=True, default=dn, help="Force ANSI colors")
    parser.add_argument("--refresh", action="store_true", default=d, help="Bypass local disk cache")
    parser.add_argument("--no-update-check", action="store_true", default=d, help="Skip startup update check")


def _add_launch_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-m", "--minutes", type=float, default=None, help="Quest countdown in minutes (default: quest target or QUEST_MINUTES)")
    ac_grp = parser.add_mutually_exclusive_group()
    ac_grp.add_argument("--auto-close", dest="auto_close", action="store_true", default=None, help="Auto-close process when timer finishes")
    ac_grp.add_argument("--no-auto-close", dest="auto_close", action="store_false", default=None, help="Keep process running after timer finishes")
    parser.add_argument("-o", "--out", default=None, help="Output folder for the fake game executable")
    parser.add_argument("--wait", action="store_true", help="Stay attached with live terminal countdown")
    clean_grp = parser.add_mutually_exclusive_group()
    clean_grp.add_argument("--clean", dest="clean_files", action="store_true", default=None, help="Remove fake exe & helpers on exit")
    clean_grp.add_argument("--keep-files", dest="clean_files", action="store_false", default=None, help="Keep fake exe & helpers on exit")


def build_parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False)
    _add_global_flags(shared, suppress=True)

    parser = argparse.ArgumentParser(
        prog="orbifier-cli",
        description="Orbifier headless CLI – fast Discord quest spoofing, Quest Board, and live remaining time control.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"Orbifier {config.VERSION}")
    _add_global_flags(parser, suppress=False)

    sub = parser.add_subparsers(dest="command")

    # 1. quests (q, board)
    p_quests = sub.add_parser("quests", aliases=["q", "board"], parents=[shared], help="List or launch active Discord quests")
    p_quests.add_argument("-r", "--region", default="ALL", help="Region code (ALL, GLOBAL, US, DE, ...)")
    p_quests.add_argument("-s", "--search", default="", help="Filter by quest or game name")
    p_quests.add_argument("--all-tasks", action="store_true", help="Include non-desktop quests")
    p_quests.set_defaults(handler=_cmd_quests_list)
    q_sub = p_quests.add_subparsers(dest="quests_action")

    p_q_list = q_sub.add_parser("list", aliases=["ls"], parents=[shared], help="List active quests")
    p_q_list.add_argument("-r", "--region", default=argparse.SUPPRESS)
    p_q_list.add_argument("-s", "--search", default=argparse.SUPPRESS)
    p_q_list.add_argument("--all-tasks", action="store_true", default=argparse.SUPPRESS)
    p_q_list.set_defaults(handler=_cmd_quests_list)

    p_q_launch = q_sub.add_parser("launch", aliases=["run"], parents=[shared], help="Launch a quest by index, app ID, or name")
    p_q_launch.add_argument("target", help="1-based list index, Discord/Steam app ID, or quest name")
    p_q_launch.add_argument("--mode", choices=("auto", "desktop", "steam"), default="auto")
    p_q_launch.add_argument("--steam-path", default=None, help="Steam library or steamapps folder")
    p_q_launch.add_argument("--manifest", choices=("installed", "legacy"), default="installed")
    p_q_launch.add_argument("-r", "--region", default=argparse.SUPPRESS)
    p_q_launch.add_argument("-s", "--search", default=argparse.SUPPRESS)
    p_q_launch.add_argument("--all-tasks", action="store_true", default=argparse.SUPPRESS)
    _add_launch_flags(p_q_launch)
    p_q_launch.set_defaults(handler=_cmd_quests_launch)

    # 2. db (games) + top-level search shorthand
    p_db = sub.add_parser("db", aliases=["games"], parents=[shared], help="Search, launch, or delete from Discord's game database")
    db_sub = p_db.add_subparsers(dest="db_action", required=True)

    p_db_search = db_sub.add_parser("search", aliases=["find"], parents=[shared], help="Search Discord's game list")
    p_db_search.add_argument("query", help="Game name, abbreviation, or Discord app ID")
    p_db_search.add_argument("--limit", type=int, default=None, help="Maximum results to print")
    p_db_search.set_defaults(handler=_cmd_db_search)

    p_db_launch = db_sub.add_parser("launch", aliases=["run"], parents=[shared], help="Launch a game from Discord's database")
    p_db_launch.add_argument("target", help="Game name or Discord app ID")
    p_db_launch.add_argument("--exe", default=None, help="Override executable filename")
    _add_launch_flags(p_db_launch)
    p_db_launch.set_defaults(handler=_cmd_db_launch)

    p_db_del = db_sub.add_parser("delete", aliases=["rm"], parents=[shared], help="Delete a database fake game file")
    p_db_del.add_argument("target", help="Game name or Discord app ID")
    p_db_del.add_argument("--exe", default=None, help="Override executable filename")
    p_db_del.add_argument("-o", "--out", default=None, help="Output folder")
    p_db_del.set_defaults(handler=_cmd_db_delete)

    p_search = sub.add_parser("search", parents=[shared], help="Shorthand for `db search`")
    p_search.add_argument("query", help="Game name, abbreviation, or Discord app ID")
    p_search.add_argument("--limit", type=int, default=None)
    p_search.set_defaults(handler=_cmd_db_search)

    # 3. manual (run, exe)
    p_manual = sub.add_parser("manual", aliases=["run", "exe"], parents=[shared], help="Launch or delete a custom executable name")
    p_manual.add_argument("exe_name", help="Executable filename (or 'delete' followed by filename)")
    p_manual.add_argument("extra_exe", nargs="?", default=None, help=argparse.SUPPRESS)
    p_manual.add_argument("--delete", action="store_true", help="Delete the fake game file instead of launching")
    _add_launch_flags(p_manual)
    p_manual.set_defaults(handler=_cmd_manual)

    # 4. steam
    p_steam = sub.add_parser("steam", parents=[shared], help="Search, launch, or delete Steam quests")
    s_sub = p_steam.add_subparsers(dest="steam_action", required=True)

    p_s_search = s_sub.add_parser("search", aliases=["find"], parents=[shared], help="Search the Steam store")
    p_s_search.add_argument("query", help="Game name")
    p_s_search.set_defaults(handler=_cmd_steam_search)

    p_s_launch = s_sub.add_parser("launch", aliases=["run"], parents=[shared], help="Write manifest and launch Steam fake game")
    p_s_launch.add_argument("target", help="Game name or numeric Steam app ID")
    p_s_launch.add_argument("--steam-path", default=None, help="Steam library or steamapps folder")
    p_s_launch.add_argument("--install-dir", default=None, help="Override steamapps/common folder name")
    p_s_launch.add_argument("--exe", default=None, help="Override relative executable path")
    p_s_launch.add_argument("--manifest", choices=("installed", "legacy"), default="installed")
    _add_launch_flags(p_s_launch)
    p_s_launch.set_defaults(handler=_cmd_steam_launch)

    p_s_manual = s_sub.add_parser("manual", parents=[shared], help="Launch from a hand-entered app ID, folder and exe (no Steam lookup)")
    p_s_manual.add_argument("appid", help="Numeric Steam app ID")
    p_s_manual.add_argument("--install-dir", required=True, help="Folder name under steamapps/common")
    p_s_manual.add_argument("--exe", required=True, help="Executable path relative to the install folder")
    p_s_manual.add_argument("--name", default=None, help="Game name written to the manifest (default: App <id>)")
    p_s_manual.add_argument("--steam-path", default=None, help="Steam library or steamapps folder")
    p_s_manual.add_argument("--manifest", choices=("installed", "legacy"), default="installed")
    _add_launch_flags(p_s_manual)
    p_s_manual.set_defaults(handler=_cmd_steam_manual)

    p_s_del = s_sub.add_parser("delete", aliases=["rm"], parents=[shared], help="Delete Steam manifest and fake game files")
    p_s_del.add_argument("appid", help="Numeric Steam app ID")
    p_s_del.add_argument("--steam-path", default=None)
    p_s_del.add_argument("--install-dir", default=None)
    p_s_del.add_argument("--exe", default=None)
    p_s_del.set_defaults(handler=_cmd_steam_delete)

    # 5. active (status, ps, ls)
    p_active = sub.add_parser("active", aliases=["status", "ps", "ls"], parents=[shared], help="List running CLI quests")
    p_active.add_argument("--no-prune", action="store_true", help="Do not prune/clean exited quests")
    p_active.set_defaults(handler=_cmd_active)

    # 6. timer (ttl, autoclose)
    p_timer = sub.add_parser("timer", aliases=["ttl", "autoclose"], parents=[shared], help="Change remaining time / auto-close timer live")
    p_timer.add_argument("target", help="Quest ID, name, or 'all'")
    p_timer.add_argument("values", nargs="*", help="Duration (15, +5, -5, 90s, 1h) and/or on/off")
    t_grp = p_timer.add_mutually_exclusive_group()
    t_grp.add_argument("--on", dest="auto_close", action="store_const", const=True, default=None, help="Enable auto-close")
    t_grp.add_argument("--off", dest="auto_close", action="store_const", const=False, default=None, help="Disable auto-close")
    p_timer.set_defaults(handler=_cmd_timer)

    # 7. stop (kill)
    p_stop = sub.add_parser("stop", aliases=["kill"], parents=[shared], help="Stop running CLI quest(s)")
    p_stop.add_argument("target", nargs="?", default=None, help="Quest ID, name, or 'all'")
    p_stop.add_argument("--all", action="store_true", help="Stop all active quests")
    s_clean = p_stop.add_mutually_exclusive_group()
    s_clean.add_argument("--clean", dest="clean_files", action="store_true", default=None, help="Delete fake exe & helpers")
    s_clean.add_argument("--keep-files", dest="clean_files", action="store_false", default=None, help="Keep fake exe & helpers")
    p_stop.set_defaults(handler=_cmd_stop)

    # 8. config (settings)
    p_cfg = sub.add_parser("config", aliases=["settings"], parents=[shared], help="View or edit persistent settings")
    p_cfg.set_defaults(handler=_cmd_config, config_action="show")
    c_sub = p_cfg.add_subparsers(dest="config_action")

    p_c_show = c_sub.add_parser("show", parents=[shared], help="Show current settings")
    p_c_show.set_defaults(handler=_cmd_config, config_action="show")

    p_c_set = c_sub.add_parser("set", parents=[shared], help="Set and persist a setting")
    p_c_set.add_argument("key", help="Setting name or alias (minutes, remaining-time-delay, auto-close, auto-clean, close-on-exit, output-dir, check-updates)")
    p_c_set.add_argument("value", help="New value")
    p_c_set.set_defaults(handler=_cmd_config, config_action="set")

    p_c_reset = c_sub.add_parser("reset", parents=[shared], help="Reset settings to defaults")
    p_c_reset.set_defaults(handler=_cmd_config, config_action="reset")

    # 9. interactive (shell, menu)
    p_inter = sub.add_parser("interactive", aliases=["shell", "menu"], parents=[shared], help="Open streamlined interactive CLI")
    p_inter.set_defaults(handler=None)

    return parser


def cli_main(
    argv: Sequence[str] | None = None,
    *,
    session_store: SessionStore | None = None,
) -> int:
    """Main entry point for the full Orbifier CLI."""
    ui.set_fast_mode(True)
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    processed = _preprocess_argv(raw_argv)

    parser = build_parser()
    try:
        args = parser.parse_args(processed)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0

    color_mode = getattr(args, "color_mode", None)
    if color_mode is not None:
        ui.set_color_enabled(color_mode)

    store = session_store if session_store is not None else SessionStore()
    handler = getattr(args, "handler", None)
    if handler is None:
        interactive_main.main(
            session_store=store,
            check_updates=not bool(getattr(args, "no_update_check", False)),
        )
        return 0

    return int(handler(args, store) or 0)
