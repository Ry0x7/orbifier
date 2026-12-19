"""
quest_launch.py – shared Quest Board launch core.

Resolves a board quest to a game file through Discord's game database or a
quest's Steam store link, creates it, starts it, and registers it with a
QuestTracker when one is supplied. Both the GUI and the console menu call
this module; neither front-end owns launch preparation.
"""

import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import config, steam
from .errors import OrbifierError
from .quest_board import QuestInfo


class QuestLaunchError(OrbifierError):
    """A Quest Board launch could not be prepared or started."""


@dataclass(frozen=True)
class LaunchResult:
    """One successfully started quest, regardless of launch kind."""

    kind: str                 # "desktop" or "steam"
    quest: QuestInfo
    name: str                 # game name (desktop) or store name (Steam)
    app_id: str               # Discord application id
    exe_path: Path
    proc: object
    duration_s: float
    minutes: float
    auto_close: bool
    manifest_path: Path | None = None
    steam_app_id: int | None = None
    control_file: Path | None = None
    started: float | None = None
    remaining_time_delay_s: float = 0.0


def register_launched(
    tracker,
    faker,
    exe_path: Path,
    proc,
    *,
    duration_s: float,
    auto_close: bool,
    cleanup_root: Path | None = None,
    cleanup_extra: tuple[Path, ...] = (),
    control_file: Path | None = None,
    wall_started: float | None = None,
    remaining_time_delay_s: float | None = None,
):
    """Add a started game process to *tracker*; return the Quest or None."""
    if tracker is None or not proc:
        return None
    parent = Path(exe_path).resolve().parent
    extra_kwargs = {}
    if control_file is not None:
        extra_kwargs["control_file"] = control_file
        if wall_started is not None:
            extra_kwargs["wall_started"] = wall_started
    return tracker.add(
        Path(exe_path).name,
        proc,
        Path(exe_path),
        duration_s=duration_s,
        auto_close=auto_close,
        cleanup_root=cleanup_root,
        # Only this quest's own folder: nested folders belong to other quests
        # and their helpers must survive this cleanup.
        cleanup_files=tuple(faker.owned_helpers(parent)),
        cleanup_extra=cleanup_extra,
        remaining_time_delay_s=(
            config.remaining_time_delay_s()
            if remaining_time_delay_s is None
            else float(remaining_time_delay_s)
        ),
        **extra_kwargs,
    )


def _bounds(
    minutes,
    auto_close,
    *,
    quest: QuestInfo | None = None,
) -> tuple[float, bool, float]:
    if minutes is None:
        mins = (
            quest.recommended_minutes(config.QUEST_MINUTES)
            if quest is not None
            else float(config.QUEST_MINUTES)
        )
    else:
        mins = float(minutes)
    if mins <= 0:
        mins = float(config.QUEST_MINUTES)
    close = bool(config.AUTO_CLOSE if auto_close is None else auto_close)
    return mins, close, max(1.0, mins * 60.0)


def _desktop_cleanup_root(faker, output_dir) -> Path:
    if output_dir is not None:
        return Path(output_dir).expanduser()
    return faker.desktop_path / config.FAKE_EXE_DIR


def launch_quest(
    quest: QuestInfo,
    mode: str,
    *,
    faker,
    db=None,
    output_dir: Path | None = None,
    steam_path: Path | None = None,
    minutes=None,
    auto_close=None,
    manifest_mode: str = "installed",
    cleanup_manifest: bool = False,
    tracker=None,
    control_file: Path | None = None,
) -> LaunchResult:
    """Single entry point for Quest Board launches.

    ``mode`` is "desktop" (Discord game database) or "steam" (the quest's
    Steam store link). Both front-ends use this function, so launch
    preparation exists in one place.

    ``cleanup_manifest`` opts a tracked Steam launch into removing its
    appmanifest. It defaults to False so the GUI board keeps its existing
    manual-delete behavior; the console board passes True.
    """
    if mode == "desktop":
        desktop_kwargs = {
            "minutes": minutes,
            "auto_close": auto_close,
            "tracker": tracker,
        }
        if control_file is not None:
            desktop_kwargs["control_file"] = control_file
        return launch_desktop(quest, db, faker, output_dir, **desktop_kwargs)
    if mode == "steam":
        steam_kwargs = {
            "minutes": minutes,
            "auto_close": auto_close,
            "manifest_mode": manifest_mode,
            "cleanup_manifest": cleanup_manifest,
            "tracker": tracker,
        }
        if db is not None:
            steam_kwargs["db"] = db
        if control_file is not None:
            steam_kwargs["control_file"] = control_file
        return launch_steam(quest, steam_path, faker, **steam_kwargs)
    raise QuestLaunchError(f"Unknown Quest Board launch mode: {mode}")


def launch_desktop(
    quest: QuestInfo,
    db,
    faker,
    output_dir: Path | None = None,
    *,
    minutes=None,
    auto_close=None,
    tracker=None,
    control_file: Path | None = None,
) -> LaunchResult:
    """Create and launch the database executable for *quest*.

    Raises QuestLaunchError with a user-facing reason when the quest cannot be
    resolved or the started process is not alive. A failed start removes the
    game file it just created.
    """
    if not quest.supported:
        raise QuestLaunchError("Orbifier can only launch desktop quests.")
    if db is None:
        raise QuestLaunchError("The game database is not loaded. Try again in a moment.")

    game = db.get_game_by_app_id(quest.app_id)
    if game is None:
        raise QuestLaunchError(
            f"Discord app ID {quest.app_id} is not in the game database. "
            "Search for the game in Game Database."
        )
    exe_name = db.get_win32_executable(game)
    if not exe_name:
        label = "Windows executable" if sys.platform == "win32" else "executable"
        raise QuestLaunchError(f"No {label} for {game.get('name')}.")

    try:
        # Validate the destination before create_fake_game copies anything.
        faker.game_path(exe_name, output_dir)
    except ValueError as e:
        raise QuestLaunchError(str(e)) from e

    mins, close, duration_s = _bounds(minutes, auto_close, quest=quest)
    delay_s = config.remaining_time_delay_s()
    start_time = time.time()
    cf = Path(control_file) if control_file is not None else None
    path = faker.create_fake_game(exe_name, output_dir=output_dir)
    if not path:
        raise QuestLaunchError(f"Could not create {exe_name}.")

    launch_kwargs = {
        "duration_s": duration_s,
        "start_time": start_time,
        "auto_close": close,
        "announce": False,
        "remaining_time_delay_s": delay_s,
    }
    if cf is not None:
        launch_kwargs["control_file"] = cf
    proc = faker.launch_executable(path, **launch_kwargs)
    if not proc or proc.poll() is not None:
        faker.delete_fake_game(exe_name, output_dir=output_dir)
        raise QuestLaunchError(f"{exe_name} did not start. The game file was removed.")

    result = LaunchResult(
        kind="desktop",
        quest=quest,
        name=game.get("name") or quest.app_name,
        app_id=quest.app_id,
        exe_path=path,
        proc=proc,
        duration_s=duration_s,
        minutes=mins,
        auto_close=close,
        control_file=cf,
        started=start_time,
        remaining_time_delay_s=delay_s,
    )
    reg_kwargs = {"control_file": cf, "wall_started": start_time} if cf is not None else {}
    register_launched(
        tracker, faker, path, proc,
        duration_s=duration_s,
        auto_close=close,
        cleanup_root=_desktop_cleanup_root(faker, output_dir),
        remaining_time_delay_s=delay_s,
        **reg_kwargs,
    )
    return result


def launch_steam(
    quest: QuestInfo,
    steam_path: Path,
    faker,
    *,
    minutes=None,
    auto_close=None,
    manifest_mode: str = "installed",
    cleanup_manifest: bool = False,
    tracker=None,
    db=None,
    control_file: Path | None = None,
) -> LaunchResult:
    """Write the Steam manifest and game file for *quest*, then start it.

    Raises QuestLaunchError with a user-facing reason when the quest has no
    Steam link, the library is missing, or metadata/creation/launch fails. A
    failed start removes the manifest and game file it just created.

    ``cleanup_manifest`` registers the manifest with the tracker so cleanup
    removes it too; the GUI board leaves it for manual deletion.
    """
    if not quest.supported:
        raise QuestLaunchError("Orbifier can only launch desktop quests.")
    if not quest.steam_app_id:
        raise QuestLaunchError("This quest has no Steam store link.")
    if steam_path is None:
        raise QuestLaunchError(
            "Steam was not detected. Choose a Steam library and try again."
        )

    steam_path = Path(steam_path).expanduser()
    if not steam_path.exists():
        raise QuestLaunchError(f"Steam library not found: {steam_path}.")

    appid = int(quest.steam_app_id)
    info = steam.fetch_steam_app_info(appid)
    if not info:
        raise QuestLaunchError(f"Could not fetch Steam app info for app ID {appid}.")
    info = dict(info)
    info["executable"] = steam.resolve_steam_executable(
        appid, info, db=db, discord_app_id=quest.app_id,
    )

    try:
        fake_exe = steam.steam_fake_exe_path(
            steam_path, info["installdir"], info["executable"]
        )
    except ValueError as e:
        raise QuestLaunchError(str(e)) from e

    try:
        manifest = steam.generate_appmanifest(
            appid, info["name"], info["installdir"], steam_path,
            depot_id=info.get("depot_id"), manifest_mode=manifest_mode,
        )
    except ValueError as e:
        raise QuestLaunchError(str(e)) from e
    if not manifest:
        raise QuestLaunchError("Could not create the Steam manifest.")

    if not steam.create_steam_fake_exe(faker, fake_exe, info["executable"]):
        manifest.unlink(missing_ok=True)
        raise QuestLaunchError("Could not create the game file.")

    mins, close, duration_s = _bounds(minutes, auto_close, quest=quest)
    delay_s = config.remaining_time_delay_s()
    start_time = time.time()
    cf = Path(control_file) if control_file is not None else None
    launch_kwargs = {
        "duration_s": duration_s,
        "start_time": start_time,
        "auto_close": close,
        "announce": False,
        "remaining_time_delay_s": delay_s,
    }
    if cf is not None:
        launch_kwargs["control_file"] = cf
    proc = faker.launch_executable(fake_exe, **launch_kwargs)
    if not proc or proc.poll() is not None:
        steam.delete_steam_game(
            steam_path, appid, info["installdir"], info["executable"]
        )
        raise QuestLaunchError(
            f"{info['name']} did not start. The Steam files were removed."
        )

    result = LaunchResult(
        kind="steam",
        quest=quest,
        name=info["name"],
        app_id=quest.app_id,
        exe_path=fake_exe,
        proc=proc,
        duration_s=duration_s,
        minutes=mins,
        auto_close=close,
        manifest_path=manifest,
        steam_app_id=appid,
        control_file=cf,
        started=start_time,
        remaining_time_delay_s=delay_s,
    )
    reg_kwargs = {"control_file": cf, "wall_started": start_time} if cf is not None else {}
    register_launched(
        tracker, faker, fake_exe, proc,
        duration_s=duration_s,
        auto_close=close,
        cleanup_root=steam.steamapps_path(steam_path) / "common",
        cleanup_extra=(manifest,) if cleanup_manifest else (),
        remaining_time_delay_s=delay_s,
        **reg_kwargs,
    )
    return result
