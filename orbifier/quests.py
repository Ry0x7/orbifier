"""
quests.py – Pure bookkeeping for fake game processes launched by the GUI.

No tkinter here: the GUI renders whatever QuestTracker reports, and the
tests drive it with a fake clock and fake process objects.
"""

import math
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cache import atomic_write_json

RUNNING = "RUNNING"   # process alive, quest timer still counting down
DONE    = "DONE"      # timer elapsed, process still alive
STOPPED = "STOPPED"   # process exited (stopped by us or externally)

KILL_AFTER = 2.0      # seconds to wait after terminate() before kill()


def format_mmss(seconds: float) -> str:
    """Format a remaining-seconds value as MM:SS (rounded up, never negative)."""
    total = max(0, int(seconds + 0.999))
    m, s = divmod(total, 60)
    return f"{m:02d}:{s:02d}"


@dataclass
class Quest:
    qid: int
    name: str
    proc: Any                # anything with poll() / terminate() / kill() / wait()
    exe_path: Path | None
    started: float
    duration: float = 1200.0  # duration in seconds
    auto_close: bool = True
    cleanup_root: Path | None = None
    cleanup_files: tuple[Path, ...] = ()
    cleanup_extra: tuple[Path, ...] = ()
    control_file: Path | None = None
    wall_started: float | None = None
    # Extra seconds after the quest countdown (duration) reaches zero before
    # auto-close closes the process. 0 = close at 00:00.
    remaining_time_delay_s: float = 0.0


def write_control_file(
    path: Path,
    *,
    duration_s: float,
    started: float,
    auto_close: bool,
    stop: bool = False,
    remaining_time_delay_s: float = 0.0,
) -> Path:
    """Atomically write the shared timer control JSON payload to *path*."""
    payload = {
        "duration_s": float(duration_s),
        "started": float(started),
        "auto_close": bool(auto_close),
        "stop": bool(stop),
        "remaining_time_delay_s": float(remaining_time_delay_s),
    }
    return atomic_write_json(Path(path), payload)


def cleanup_quest_files(
    exe_path: Path | None,
    *,
    cleanup_root: Path | None = None,
    cleanup_files: tuple[Path, ...] = (),
    cleanup_extra: tuple[Path, ...] = (),
    live_exe_paths: set[Path] | frozenset[Path] = frozenset(),
    live_parents: set[Path] | frozenset[Path] = frozenset(),
    live_extras: set[Path] | frozenset[Path] = frozenset(),
) -> None:
    """Remove a stopped quest's exe, direct helpers, empty dirs, and extras."""
    if exe_path is not None:
        try:
            p = Path(exe_path).resolve()
            if p not in live_exe_paths:
                if p.exists():
                    p.unlink()

                parent = p.parent
                # Only remove files this session created, once this folder is unused.
                if parent not in live_parents:
                    for helper in cleanup_files:
                        try:
                            helper_path = Path(helper)
                            # Only direct children of this quest's folder are owned
                            # helpers; nested quests keep their own helpers.
                            if helper_path.parent.resolve() != parent:
                                continue
                            if helper_path.is_dir():
                                shutil.rmtree(helper_path, ignore_errors=True)
                            else:
                                helper_path.unlink(missing_ok=True)
                        except Exception:
                            pass

                # Remove empty descendants, preserving the selected cleanup boundary.
                boundary = (
                    Path(cleanup_root).expanduser().resolve()
                    if cleanup_root is not None
                    else (Path.home() / "Desktop").resolve()
                )
                curr = parent
                while (
                    curr != boundary
                    and curr.parent != curr
                    and (cleanup_root is None or curr.is_relative_to(boundary))
                ):
                    try:
                        if not any(curr.iterdir()):
                            curr.rmdir()
                            curr = curr.parent
                        else:
                            break
                    except Exception:
                        break
        except Exception:
            pass

    # Files registered outside the quest folder (e.g. a Steam manifest) are
    # removed unless another live quest still owns the same path.
    for extra in cleanup_extra:
        try:
            extra_path = Path(extra)
            if extra_path.resolve() in live_extras:
                continue
            extra_path.unlink(missing_ok=True)
        except Exception:
            pass


def _tree_kill(proc) -> None:
    """Windows: kill the process tree (a frozen onefile exe has a child process)."""
    pid = getattr(proc, "pid", None)
    if sys.platform != "win32" or not isinstance(pid, int):
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
            timeout=5,
        )
    except Exception:
        pass


def stop_process(proc, kill_after: float = KILL_AFTER) -> None:
    """Terminate *proc*; kill it if it is still alive after *kill_after* seconds."""
    if proc.poll() is not None:
        return
    _tree_kill(proc)
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=kill_after)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=kill_after)
        except Exception:
            pass


class QuestTracker:
    """Keeps the list of launched fake processes and derives their status."""

    def __init__(self, duration_s: float, clock=time.monotonic, stopper=stop_process):
        self.duration = float(duration_s)
        self._clock = clock
        self._stopper = stopper
        self._next_id = 1
        self.quests: list[Quest] = []

    def add(
        self,
        name: str,
        proc,
        exe_path: Path | None = None,
        duration_s: float | None = None,
        auto_close: bool = True,
        cleanup_root: Path | None = None,
        cleanup_files: tuple[Path, ...] = (),
        cleanup_extra: tuple[Path, ...] = (),
        control_file: Path | None = None,
        wall_started: float | None = None,
        remaining_time_delay_s: float | None = None,
    ) -> Quest:
        dur = float(duration_s) if duration_s is not None else self.duration
        cf = Path(control_file) if control_file is not None else None
        ws = (
            float(wall_started)
            if wall_started is not None
            else (time.time() if cf is not None else None)
        )
        quest = Quest(
            self._next_id,
            name,
            proc,
            exe_path,
            self._clock(),
            dur,
            auto_close,
            Path(cleanup_root).expanduser().resolve() if cleanup_root else None,
            cleanup_files,
            cleanup_extra,
            cf,
            ws,
            float(remaining_time_delay_s) if remaining_time_delay_s is not None else 0.0,
        )
        self._next_id += 1
        self.quests.append(quest)
        return quest

    @staticmethod
    def _sync_control_file(quest: Quest, *, stop: bool = False) -> None:
        """Atomically persist *quest* timer/auto-close state to its control file."""
        if quest.control_file is None:
            return
        if quest.wall_started is None:
            quest.wall_started = time.time()
        write_control_file(
            quest.control_file,
            duration_s=quest.duration,
            started=quest.wall_started,
            auto_close=quest.auto_close,
            stop=stop,
            remaining_time_delay_s=quest.remaining_time_delay_s,
        )

    def set_remaining(
        self,
        quest: Quest,
        minutes: float,
        *,
        auto_close: bool | None = None,
    ) -> None:
        """Reset *quest*'s remaining countdown to *minutes* (> 0) and sync IPC."""
        if (
            isinstance(minutes, bool)
            or not isinstance(minutes, (int, float))
            or not math.isfinite(minutes)
            or minutes <= 0
        ):
            raise ValueError("minutes must be a positive number.")
        elapsed = max(0.0, self._clock() - quest.started)
        quest.duration = elapsed + float(minutes) * 60.0
        if auto_close is not None:
            quest.auto_close = bool(auto_close)
        self._sync_control_file(quest)

    def extend(self, quest: Quest, delta_minutes: float) -> None:
        """Shift *quest*'s remaining countdown by *delta_minutes* (clamped >= 0)."""
        if (
            isinstance(delta_minutes, bool)
            or not isinstance(delta_minutes, (int, float))
            or not math.isfinite(delta_minutes)
        ):
            raise ValueError("delta_minutes must be a finite number.")
        elapsed = max(0.0, self._clock() - quest.started)
        new_rem = max(0.0, self.remaining(quest) + float(delta_minutes) * 60.0)
        quest.duration = elapsed + new_rem
        self._sync_control_file(quest)

    def set_auto_close(self, quest: Quest, enabled: bool) -> None:
        """Toggle *quest*'s auto-close flag and sync its control file."""
        quest.auto_close = bool(enabled)
        self._sync_control_file(quest)

    def get(self, qid: int) -> Quest | None:
        return next((q for q in self.quests if q.qid == qid), None)

    def remaining(self, quest: Quest) -> float:
        """Quest countdown left (clamped at 0.0); excludes the remaining-time delay."""
        return max(0.0, quest.duration - (self._clock() - quest.started))

    def effective_remaining(self, quest: Quest) -> float:
        """Seconds until auto-close (quest time plus the delay, if armed)."""
        delay = quest.remaining_time_delay_s if quest.auto_close else 0.0
        return max(0.0, quest.duration + delay - (self._clock() - quest.started))

    def fraction_left(self, quest: Quest) -> float:
        """1.0 at launch, 0.0 when the quest timer has elapsed."""
        if quest.duration <= 0:
            return 0.0
        return self.remaining(quest) / quest.duration

    def status(self, quest: Quest) -> str:
        if quest.proc.poll() is not None:
            return STOPPED
        if self.effective_remaining(quest) <= 0:
            return DONE
        return RUNNING

    def stop(self, quest: Quest, clean_files: bool = True) -> None:
        """Drop the quest, stop its process and delete its copied exe."""
        self.remove(quest)
        self.cleanup(quest, clean_files=clean_files)

    def cleanup(self, quest: Quest, clean_files: bool = True) -> None:
        """Stop the process, delete its copied exe, and clean up empty directories.

        With ``clean_files=False`` the process is still stopped and the quest is
        still removed, but user artifacts on disk are kept (the internal control
        file is still removed).
        """
        if quest.control_file is not None:
            try:
                self._sync_control_file(quest, stop=True)
            except OSError:
                pass
        try:
            self._stopper(quest.proc)
        finally:
            if quest.control_file is not None:
                try:
                    Path(quest.control_file).unlink(missing_ok=True)
                except OSError:
                    pass
        if not clean_files:
            return
        live = [q for q in list(self.quests) if q.proc.poll() is None]
        cleanup_quest_files(
            quest.exe_path,
            cleanup_root=quest.cleanup_root,
            cleanup_files=quest.cleanup_files,
            cleanup_extra=quest.cleanup_extra,
            live_exe_paths={Path(q.exe_path).resolve() for q in live if q.exe_path},
            live_parents={Path(q.exe_path).resolve().parent for q in live if q.exe_path},
            live_extras={Path(e).resolve() for q in live for e in q.cleanup_extra},
        )

    def stop_all(self, clean_files: bool = True) -> None:
        for quest in list(self.quests):
            self.stop(quest, clean_files=clean_files)

    def remove(self, quest: Quest) -> None:
        if quest in self.quests:
            self.quests.remove(quest)
