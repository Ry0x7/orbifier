"""session_store.py – Persistent cross-command registry for CLI-launched quests.

Allows separate ``orbifier-cli`` invocations (``active``, ``timer``, ``stop``)
and interactive sessions to inspect live processes, mutate countdown timers via
their shared JSON control files, and safely clean up artifacts when quests end.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import signal
import sys
import threading
import time
import uuid

from . import config
from .cache import atomic_write_json
from .quests import DONE, RUNNING, STOPPED, cleanup_quest_files, write_control_file

PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5
ERROR_INSUFFICIENT_BUFFER = 122
TH32CS_SNAPPROCESS = 0x00000002
LOCK_TIMEOUT_S = 10.0

if sys.platform == "win32":
    from ctypes import wintypes
    import msvcrt

    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32NextW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _fcntl = None
else:
    import fcntl as _fcntl

    INVALID_HANDLE_VALUE = -1
    msvcrt = None
    _kernel32 = None

_SAFE_LABEL_RE = re.compile(r"[^A-Za-z0-9._-]+")


class _PathLockState:
    __slots__ = ("rlock", "depth", "fd")

    def __init__(self) -> None:
        self.rlock = threading.RLock()
        self.depth = 0
        self.fd: int | None = None


_LOCK_STATES_GUARD = threading.Lock()
_LOCK_STATES: dict[Path, _PathLockState] = {}


def _get_lock_state(lock_path: Path) -> _PathLockState:
    key = Path(os.path.normcase(os.path.abspath(str(lock_path))))
    with _LOCK_STATES_GUARD:
        state = _LOCK_STATES.get(key)
        if state is None:
            state = _PathLockState()
            _LOCK_STATES[key] = state
        return state


def _acquire_os_file_lock(lock_path: Path, timeout_s: float = LOCK_TIMEOUT_S) -> int:
    """Open *lock_path* and acquire an exclusive cross-process OS lock."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.fstat(fd).st_size == 0:
            try:
                os.write(fd, b"0")
            except OSError:
                pass
        deadline = time.monotonic() + max(0.1, float(timeout_s))
        delay = 0.005
        while True:
            try:
                if sys.platform == "win32":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                return fd
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for session lock: {lock_path}")
                time.sleep(delay)
                delay = min(0.025, delay * 1.5)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _release_os_file_lock(fd: int) -> None:
    """Release an exclusive OS lock held on *fd* and close it."""
    try:
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            _fcntl.flock(fd, _fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _normalize_image_path(path: str | Path | None) -> str:
    """Canonicalize an executable path for reliable cross-call identity matching."""
    if not path:
        return ""
    raw = str(path).strip()
    if raw.startswith("\\\\?\\"):
        raw = raw[4:]
    try:
        resolved = str(Path(raw).resolve())
    except OSError:
        resolved = os.path.abspath(raw)
    return os.path.normcase(os.path.normpath(resolved))


def _query_windows_process_image(handle) -> str | None:
    size = 1024
    while size <= 32768:
        buf = ctypes.create_unicode_buffer(size)
        out_len = wintypes.DWORD(size)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(out_len)):
            return buf.value
        if ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER:
            return None
        size *= 2
    return None


def _inspect_windows_handle(handle) -> tuple[int | None, str | None] | None:
    """Return ``(create_time, normalized_image)`` for an open process *handle*."""
    code = wintypes.DWORD(0)
    if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
        return None
    if code.value != STILL_ACTIVE:
        return None
    creation = wintypes.FILETIME()
    exit_t = wintypes.FILETIME()
    kernel_t = wintypes.FILETIME()
    user_t = wintypes.FILETIME()
    create_time: int | None = None
    if _kernel32.GetProcessTimes(
        handle,
        ctypes.byref(creation),
        ctypes.byref(exit_t),
        ctypes.byref(kernel_t),
        ctypes.byref(user_t),
    ):
        create_time = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
    image_raw = _query_windows_process_image(handle)
    image = _normalize_image_path(image_raw) if image_raw else None
    return (create_time, image)


def _find_windows_descendant_pids(root_pid: int) -> list[int]:
    """Return descendant PIDs of *root_pid* via Toolhelp32 (zero subprocess/WMI)."""
    snap = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return []
    children_by_ppid: dict[int, list[int]] = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if _kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                pid = int(entry.th32ProcessID)
                ppid = int(entry.th32ParentProcessID)
                if pid > 0 and pid != ppid:
                    children_by_ppid.setdefault(ppid, []).append(pid)
                if not _kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        _kernel32.CloseHandle(snap)

    descendants: list[int] = []
    seen = {root_pid}
    queue = list(children_by_ppid.get(root_pid, ()))
    while queue:
        child = queue.pop(0)
        if child in seen:
            continue
        seen.add(child)
        descendants.append(child)
        queue.extend(children_by_ppid.get(child, ()))
    return descendants


def _terminate_windows_process_tree(
    pid: int,
    *,
    expected_create_time: int | None = None,
    expected_image: str | None = None,
    expected_exe_path: str | None = None,
) -> bool:
    """Verify identity on an open handle, then terminate descendants and *pid*.

    Holding the handle across identity verification and ``TerminateProcess``
    eliminates PID-reuse TOCTOU races and avoids ``taskkill.exe`` / WMI hangs.
    """
    handle = _kernel32.OpenProcess(
        PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION,
        False,
        pid,
    )
    if not handle:
        return False
    try:
        identity = _inspect_windows_handle(handle)
        if identity is None:
            return False
        live_create_time, live_image = identity
        if expected_create_time is not None:
            if live_create_time is None or live_create_time != expected_create_time:
                return False
        target_image = expected_image or expected_exe_path
        if target_image:
            if not live_image:
                return False
            if _normalize_image_path(live_image) != _normalize_image_path(target_image):
                return False

        for child_pid in reversed(_find_windows_descendant_pids(pid)):
            child_handle = _kernel32.OpenProcess(
                PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION,
                False,
                child_pid,
            )
            if not child_handle:
                continue
            try:
                child_id = _inspect_windows_handle(child_handle)
                if child_id is None:
                    continue
                child_ct, _ = child_id
                if (
                    live_create_time is not None
                    and child_ct is not None
                    and child_ct < live_create_time
                ):
                    continue
                _kernel32.TerminateProcess(child_handle, 1)
            finally:
                _kernel32.CloseHandle(child_handle)

        return bool(_kernel32.TerminateProcess(handle, 1))
    finally:
        _kernel32.CloseHandle(handle)


def get_process_identity(pid: int) -> tuple[int | None, str | None] | None:
    """Return ``(create_time, normalized_image)`` if *pid* is alive, else ``None``.

    On Windows, ``create_time`` is the exact 64-bit ``FILETIME`` (100ns ticks)
    and ``normalized_image`` comes from ``QueryFullProcessImageNameW``.
    Processes that cannot be queried (e.g. ``ERROR_ACCESS_DENIED``) return
    ``None`` so stale records never match elevated or unrelated system apps.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    if sys.platform == "win32":
        handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            return _inspect_windows_handle(handle)
        finally:
            _kernel32.CloseHandle(handle)

    if not is_pid_alive(pid):
        return None
    proc_dir = Path(f"/proc/{pid}")
    if proc_dir.is_dir():
        create_time = None
        image = None
        try:
            stat_text = (proc_dir / "stat").read_text(encoding="utf-8", errors="ignore")
            rparen = stat_text.rfind(")")
            if rparen != -1:
                fields = stat_text[rparen + 2:].split()
                if len(fields) > 19:
                    create_time = int(fields[19])
        except (OSError, ValueError):
            pass
        try:
            exe_target = os.readlink(str(proc_dir / "exe"))
            if exe_target.endswith(" (deleted)"):
                exe_target = exe_target[:-10]
            image = _normalize_image_path(exe_target)
        except OSError:
            pass
        return (create_time, image)
    return (None, None)


def is_process_match(
    pid: int,
    *,
    expected_create_time: int | None = None,
    expected_image: str | None = None,
    expected_exe_path: str | None = None,
) -> bool:
    """Return True only if *pid* is running AND matches the recorded identity."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if expected_create_time is None and not expected_image and not expected_exe_path:
        return is_pid_alive(pid)

    identity = get_process_identity(pid)
    if identity is None:
        return False
    live_create_time, live_image = identity

    if expected_create_time is not None:
        if live_create_time is None or live_create_time != expected_create_time:
            return False

    target_image = expected_image or (expected_exe_path if sys.platform == "win32" else None)
    if target_image:
        if not live_image:
            return False
        if _normalize_image_path(live_image) != _normalize_image_path(target_image):
            return False

    return True


def state_path() -> Path:
    """Return the active CLI session registry JSON path."""
    override = os.environ.get("ORBIFIER_STATE", "").strip()
    if override:
        return Path(override).expanduser()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "Orbifier" / "cli_active.json"
    return Path.home() / ".orbifier" / "cli_active.json"


def is_pid_alive(pid: int) -> bool:
    """Fast, zero-subprocess check for whether *pid* is currently running."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if sys.platform == "win32":
        handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD(0)
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            _kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def stop_pid(
    pid: int,
    control_file: Path | None = None,
    kill_after: float = 1.5,
    *,
    expected_create_time: int | None = None,
    expected_image: str | None = None,
    expected_exe_path: str | None = None,
) -> None:
    """Request graceful stop via *control_file*, then force-kill if still alive.

    When identity fields (*expected_create_time*, *expected_image*, or
    *expected_exe_path*) are supplied, verifies that *pid* still belongs to the
    same process before signalling or force-killing so reused PIDs never hit an
    unrelated application.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return

    has_identity = (
        expected_create_time is not None
        or bool(expected_image)
        or bool(expected_exe_path)
    )

    def _target_alive() -> bool:
        if not is_pid_alive(pid):
            return False
        if not has_identity:
            return True
        return is_process_match(
            pid,
            expected_create_time=expected_create_time,
            expected_image=expected_image,
            expected_exe_path=expected_exe_path,
        )

    if has_identity and not _target_alive():
        return

    if control_file is not None:
        cf = Path(control_file)
        if cf.exists():
            duration_s, started, auto_close, delay_s = 0.0, 0.0, True, 0.0
            try:
                raw = json.loads(cf.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    duration_s = float(raw.get("duration_s", 0.0))
                    started = float(raw.get("started", 0.0))
                    auto_close = bool(raw.get("auto_close", True))
                    # Legacy key accepted from control files written before the rename.
                    delay_s = float(raw.get("remaining_time_delay_s", raw.get("self_destruct_delay_s", 0.0)) or 0.0)
            except (OSError, ValueError, TypeError):
                pass
            try:
                write_control_file(
                    cf,
                    duration_s=duration_s,
                    started=started,
                    auto_close=auto_close,
                    stop=True,
                    remaining_time_delay_s=delay_s,
                )
            except OSError:
                pass
            deadline = time.monotonic() + min(0.4, max(0.0, float(kill_after)))
            while time.monotonic() < deadline:
                if not _target_alive():
                    return
                time.sleep(0.04)

    if not _target_alive():
        return

    if sys.platform == "win32":
        _terminate_windows_process_tree(
            pid,
            expected_create_time=expected_create_time,
            expected_image=expected_image,
            expected_exe_path=expected_exe_path,
        )
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return
        deadline = time.monotonic() + max(0.0, float(kill_after))
        while time.monotonic() < deadline:
            if not _target_alive():
                return
            time.sleep(0.05)
        if not _target_alive():
            return
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


@dataclass
class ActiveQuestRecord:
    """One persistent CLI-launched quest entry."""

    id: int
    name: str
    exe_name: str
    exe_path: str
    pid: int
    started: float
    duration_s: float
    auto_close: bool
    control_file: str
    cleanup_root: str | None = None
    cleanup_files: tuple[str, ...] = ()
    cleanup_extra: tuple[str, ...] = ()
    kind: str = "desktop"
    process_create_time: int | None = None
    process_image: str | None = None
    # Seconds after the quest countdown reaches zero before auto-close
    # closes. Records written before this setting existed read as 0.
    remaining_time_delay_s: float = 0.0

    def remaining(self, now: float | None = None) -> float:
        """Seconds left on the quest countdown (clamped at 0.0)."""
        current = time.time() if now is None else float(now)
        return max(0.0, self.duration_s - (current - self.started))

    def effective_remaining(self, now: float | None = None) -> float:
        """Seconds until auto-close (quest time plus delay, if armed)."""
        current = time.time() if now is None else float(now)
        delay = self.remaining_time_delay_s if self.auto_close else 0.0
        return max(0.0, self.duration_s + delay - (current - self.started))

    def status(self, alive: bool = True, now: float | None = None) -> str:
        """Return RUNNING, DONE, or STOPPED."""
        if not alive:
            return STOPPED
        if self.effective_remaining(now) <= 0:
            return DONE
        return RUNNING

    def to_dict(self) -> dict:
        data = {
            "id": self.id,
            "name": self.name,
            "exe_name": self.exe_name,
            "exe_path": self.exe_path,
            "pid": self.pid,
            "started": self.started,
            "duration_s": self.duration_s,
            "auto_close": self.auto_close,
            "control_file": self.control_file,
            "cleanup_root": self.cleanup_root,
            "cleanup_files": list(self.cleanup_files),
            "cleanup_extra": list(self.cleanup_extra),
            "kind": self.kind,
            "remaining_time_delay_s": float(self.remaining_time_delay_s),
        }
        if self.process_create_time is not None:
            data["process_create_time"] = self.process_create_time
        if self.process_image is not None:
            data["process_image"] = self.process_image
        return data

    @classmethod
    def from_dict(cls, data: Mapping) -> ActiveQuestRecord:
        if not isinstance(data, Mapping):
            raise ValueError("ActiveQuestRecord data must be a mapping.")
        rec_id = data["id"]
        pid = data["pid"]
        started = data["started"]
        duration_s = data["duration_s"]
        if isinstance(rec_id, bool) or not isinstance(rec_id, int):
            raise ValueError("Invalid record id.")
        if isinstance(pid, bool) or not isinstance(pid, int):
            raise ValueError("Invalid record pid.")
        if (
            isinstance(started, bool)
            or not isinstance(started, (int, float))
            or not math.isfinite(started)
        ):
            raise ValueError("Invalid record started timestamp.")
        if (
            isinstance(duration_s, bool)
            or not isinstance(duration_s, (int, float))
            or not math.isfinite(duration_s)
        ):
            raise ValueError("Invalid record duration_s.")
        exe_path = str(data.get("exe_path") or "")
        exe_name = str(data.get("exe_name") or (Path(exe_path).name if exe_path else ""))
        cleanup_root = data.get("cleanup_root")
        cleanup_files = data.get("cleanup_files") or ()
        cleanup_extra = data.get("cleanup_extra") or ()
        if not isinstance(cleanup_files, (list, tuple)) or not isinstance(cleanup_extra, (list, tuple)):
            raise ValueError("Invalid cleanup list.")
        raw_ct = data.get("process_create_time")
        if raw_ct is None:
            process_create_time = None
        elif isinstance(raw_ct, bool) or not isinstance(raw_ct, int):
            raise ValueError("Invalid record process_create_time.")
        else:
            process_create_time = raw_ct
        raw_img = data.get("process_image")
        process_image = str(raw_img) if raw_img else None
        # Legacy key accepted from records written before the rename.
        raw_delay = data.get("remaining_time_delay_s", data.get("self_destruct_delay_s", 0.0))
        if (
            isinstance(raw_delay, bool)
            or not isinstance(raw_delay, (int, float))
            or not math.isfinite(raw_delay)
            or raw_delay < 0
        ):
            raise ValueError("Invalid record remaining_time_delay_s.")
        return cls(
            id=rec_id,
            name=str(data.get("name") or exe_name),
            exe_name=exe_name,
            exe_path=exe_path,
            pid=pid,
            started=float(started),
            duration_s=float(duration_s),
            auto_close=bool(data.get("auto_close", True)),
            control_file=str(data.get("control_file") or ""),
            cleanup_root=str(cleanup_root) if cleanup_root else None,
            cleanup_files=tuple(str(p) for p in cleanup_files if p),
            cleanup_extra=tuple(str(p) for p in cleanup_extra if p),
            kind=str(data.get("kind") or "desktop"),
            process_create_time=process_create_time,
            process_image=process_image,
            remaining_time_delay_s=float(raw_delay),
        )


class SessionStore:
    """Persistent registry of active CLI quests backed by an atomic JSON file."""

    def __init__(
        self,
        state_file: Path | None = None,
        pid_checker=is_pid_alive,
        pid_stopper=stop_pid,
        clock=time.time,
    ):
        self._state_file = Path(state_file).expanduser() if state_file is not None else None
        self._pid_checker = pid_checker
        self._pid_stopper = pid_stopper
        self._clock = clock

    @property
    def state_file(self) -> Path:
        return self._state_file if self._state_file is not None else state_path()

    @property
    def controls_dir(self) -> Path:
        return self.state_file.parent / "cli_controls"

    @property
    def lock_file(self) -> Path:
        return self.state_file.with_name(self.state_file.name + ".lock")

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """Re-entrant cross-thread and cross-process lock around state updates."""
        state = _get_lock_state(self.lock_file)
        with state.rlock:
            if state.depth == 0:
                state.fd = _acquire_os_file_lock(self.lock_file)
            state.depth += 1
            try:
                yield
            finally:
                state.depth -= 1
                if state.depth == 0 and state.fd is not None:
                    fd = state.fd
                    state.fd = None
                    _release_os_file_lock(fd)

    def is_record_alive(self, rec: ActiveQuestRecord) -> bool:
        """Return True iff *rec*'s process is alive and matches its recorded identity."""
        if self._pid_checker is is_pid_alive:
            return is_process_match(
                rec.pid,
                expected_create_time=rec.process_create_time,
                expected_image=rec.process_image,
                expected_exe_path=rec.exe_path or None,
            )
        return bool(self._pid_checker(rec.pid))

    def _stop_record(self, rec: ActiveQuestRecord, control_file: Path | None) -> None:
        if self._pid_stopper is stop_pid:
            stop_pid(
                rec.pid,
                control_file,
                expected_create_time=rec.process_create_time,
                expected_image=rec.process_image,
                expected_exe_path=rec.exe_path or None,
            )
        else:
            self._pid_stopper(rec.pid, control_file)

    def new_control_file(self, label: str = "quest") -> Path:
        """Create the controls directory and return a unique JSON control path."""
        directory = self.controls_dir
        directory.mkdir(parents=True, exist_ok=True)
        safe = _SAFE_LABEL_RE.sub("_", str(label or "quest").strip()).strip("._-") or "quest"
        safe = safe[:40]
        return directory / f"{safe}-{os.getpid()}-{uuid.uuid4().hex[:8]}.json"

    def load(self) -> list[ActiveQuestRecord]:
        """Read all stored records; returns [] on missing or unreadable state."""
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return []
        entries = raw.get("records") if isinstance(raw, Mapping) else raw
        if not isinstance(entries, list):
            return []
        records: list[ActiveQuestRecord] = []
        for item in entries:
            try:
                records.append(ActiveQuestRecord.from_dict(item))
            except (KeyError, TypeError, ValueError):
                continue
        return records

    def save(self, records: list[ActiveQuestRecord]) -> Path:
        """Atomically persist *records* to the registry file."""
        payload = {"version": 1, "records": [rec.to_dict() for rec in records]}
        return atomic_write_json(self.state_file, payload, indent=2)

    def _list_active_unlocked(
        self,
        *,
        prune: bool = True,
        auto_clean_dead: bool | None = None,
    ) -> list[ActiveQuestRecord]:
        records = self.load()
        live: list[ActiveQuestRecord] = []
        dead: list[ActiveQuestRecord] = []
        for rec in records:
            if self.is_record_alive(rec):
                live.append(rec)
            else:
                dead.append(rec)

        if prune and dead:
            self.save(live)
            should_clean = config.AUTO_CLEAN if auto_clean_dead is None else bool(auto_clean_dead)
            for rec in dead:
                if rec.control_file:
                    try:
                        Path(rec.control_file).unlink(missing_ok=True)
                    except OSError:
                        pass
                if should_clean:
                    self.cleanup_record_files(rec, live)
        return live

    def list_active(
        self,
        *,
        prune: bool = True,
        auto_clean_dead: bool | None = None,
    ) -> list[ActiveQuestRecord]:
        """Return currently live records, optionally pruning and cleaning dead ones."""
        if not self.state_file.exists() and not self.lock_file.exists():
            return []
        with self._locked():
            return self._list_active_unlocked(prune=prune, auto_clean_dead=auto_clean_dead)

    def register(
        self,
        *,
        name: str,
        exe_path: Path | str,
        pid: int,
        duration_s: float,
        started: float | None = None,
        auto_close: bool = True,
        control_file: Path | str | None = None,
        cleanup_root: Path | str | None = None,
        cleanup_files: tuple[Path | str, ...] = (),
        cleanup_extra: tuple[Path | str, ...] = (),
        kind: str = "desktop",
        process_create_time: int | None = None,
        process_image: str | None = None,
        remaining_time_delay_s: float | None = None,
    ) -> ActiveQuestRecord:
        """Prune dead quests, allocate an ID, write control JSON, and persist."""
        pid_int = int(pid)
        if (
            self._pid_checker is is_pid_alive
            and (process_create_time is None or process_image is None)
        ):
            identity = get_process_identity(pid_int)
            if identity is not None:
                live_ct, live_img = identity
                if process_create_time is None:
                    process_create_time = live_ct
                if process_image is None:
                    process_image = live_img

        with self._locked():
            live = self._list_active_unlocked(prune=True)
            next_id = max((rec.id for rec in live), default=0) + 1
            exe_p = Path(exe_path)
            cf_p = Path(control_file) if control_file is not None else self.new_control_file(name)
            started_ts = float(self._clock() if started is None else started)
            root_str = (
                str(Path(cleanup_root).expanduser().resolve())
                if cleanup_root is not None
                else None
            )
            record = ActiveQuestRecord(
                id=next_id,
                name=str(name),
                exe_name=exe_p.name,
                exe_path=str(exe_p),
                pid=pid_int,
                started=started_ts,
                duration_s=float(duration_s),
                auto_close=bool(auto_close),
                control_file=str(cf_p),
                cleanup_root=root_str,
                cleanup_files=tuple(str(Path(p)) for p in cleanup_files),
                cleanup_extra=tuple(str(Path(p)) for p in cleanup_extra),
                kind=str(kind or "desktop"),
                process_create_time=process_create_time,
                process_image=process_image,
                remaining_time_delay_s=(
                    config.remaining_time_delay_s()
                    if remaining_time_delay_s is None
                    else max(0.0, float(remaining_time_delay_s))
                ),
            )
            write_control_file(
                cf_p,
                duration_s=record.duration_s,
                started=record.started,
                auto_close=record.auto_close,
                stop=False,
                remaining_time_delay_s=record.remaining_time_delay_s,
            )
            live.append(record)
            self.save(live)
            return record

    def resolve_targets(
        self,
        target: str | int,
        *,
        live: list[ActiveQuestRecord] | None = None,
    ) -> list[ActiveQuestRecord]:
        """Resolve 'all'/'*', an integer ID, or a case-insensitive name/exe match."""
        records = self.list_active(prune=True) if live is None else list(live)
        if not records:
            raise KeyError(f"No active quests running (target: {target!r}).")

        if isinstance(target, int) and not isinstance(target, bool):
            matches = [rec for rec in records if rec.id == target]
            if matches:
                return matches
            raise KeyError(f"No active quest with ID {target}.")

        if isinstance(target, str):
            raw = target.strip()
            if raw.lower() in ("all", "*"):
                return list(records)
            if raw.isdigit():
                tid = int(raw)
                matches = [rec for rec in records if rec.id == tid]
                if matches:
                    return matches
            needle = raw.casefold()
            if needle:
                matches = [
                    rec for rec in records
                    if needle in rec.name.casefold() or needle in rec.exe_name.casefold()
                ]
                if matches:
                    return matches
            if raw.isdigit():
                raise KeyError(f"No active quest with ID {int(raw)}.")
            raise KeyError(f"No active quest matching {target!r}.")

        raise KeyError(f"No active quest matching {target!r}.")

    def update_timer(
        self,
        target: str | int,
        *,
        minutes: float | None = None,
        delta_minutes: float | None = None,
        auto_close: bool | None = None,
    ) -> list[ActiveQuestRecord]:
        """Mutate remaining time and/or auto-close on matching live record(s)."""
        if minutes is not None and delta_minutes is not None:
            raise ValueError("Specify either minutes or delta_minutes, not both.")
        if minutes is not None and (
            isinstance(minutes, bool)
            or not isinstance(minutes, (int, float))
            or not math.isfinite(minutes)
            or minutes <= 0
        ):
            raise ValueError("minutes must be a positive number.")
        if delta_minutes is not None and (
            isinstance(delta_minutes, bool)
            or not isinstance(delta_minutes, (int, float))
            or not math.isfinite(delta_minutes)
        ):
            raise ValueError("delta_minutes must be a finite number.")

        with self._locked():
            live = self._list_active_unlocked(prune=True)
            matches = self.resolve_targets(target, live=live)
            now = float(self._clock())
            for rec in matches:
                elapsed = max(0.0, now - rec.started)
                if minutes is not None:
                    rec.duration_s = elapsed + float(minutes) * 60.0
                elif delta_minutes is not None:
                    new_rem = max(0.0, rec.remaining(now) + float(delta_minutes) * 60.0)
                    rec.duration_s = elapsed + new_rem
                if auto_close is not None:
                    rec.auto_close = bool(auto_close)
                if rec.control_file:
                    write_control_file(
                        Path(rec.control_file),
                        duration_s=rec.duration_s,
                        started=rec.started,
                        auto_close=rec.auto_close,
                        stop=False,
                        remaining_time_delay_s=rec.remaining_time_delay_s,
                    )
            self.save(live)
            return matches

    def stop(
        self,
        target: str | int,
        *,
        clean_files: bool | None = None,
    ) -> list[ActiveQuestRecord]:
        """Stop matching live quest(s), remove from registry, and optionally clean files."""
        with self._locked():
            live = self._list_active_unlocked(prune=True)
            matches = self.resolve_targets(target, live=live)
            match_ids = {rec.id for rec in matches}
            remaining_live = [rec for rec in live if rec.id not in match_ids]
            should_clean = config.AUTO_CLEAN if clean_files is None else bool(clean_files)

            for rec in matches:
                cf = Path(rec.control_file) if rec.control_file else None
                try:
                    self._stop_record(rec, cf)
                finally:
                    if cf is not None:
                        try:
                            cf.unlink(missing_ok=True)
                        except OSError:
                            pass

            self.save(remaining_live)
            if should_clean:
                for rec in matches:
                    self.cleanup_record_files(rec, remaining_live)
            return matches

    def cleanup_record_files(
        self,
        rec: ActiveQuestRecord,
        remaining_live: list[ActiveQuestRecord],
    ) -> None:
        """Clean *rec*'s artifacts while preserving paths still used by *remaining_live*."""
        cleanup_quest_files(
            Path(rec.exe_path) if rec.exe_path else None,
            cleanup_root=Path(rec.cleanup_root) if rec.cleanup_root else None,
            cleanup_files=tuple(Path(p) for p in rec.cleanup_files),
            cleanup_extra=tuple(Path(p) for p in rec.cleanup_extra),
            live_exe_paths={Path(r.exe_path).resolve() for r in remaining_live if r.exe_path},
            live_parents={Path(r.exe_path).resolve().parent for r in remaining_live if r.exe_path},
            live_extras={Path(e).resolve() for r in remaining_live for e in r.cleanup_extra if e},
        )
