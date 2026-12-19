"""
faker.py – GameFaker class, manual_mode, and executable launching.

In frozen (.exe) mode:   copies orbifier.exe itself → GameName.exe (--timer-mode)
In source mode:           copies pythonw.exe → GameName.exe + _orbifier_timer.pyw,
                          plus one shared _orbifier_runtime_<ver> folder per
                          output folder that holds the DLLs and Tcl/Tk data.
"""

import os
import shutil
import subprocess
import sys
import sysconfig
import time
from pathlib import Path

from . import config
from .headless_timer import HEADLESS_TIMER_PYW_CODE
from .ui import (
    Colors, print_color, print_boxed_title,
    loading_animation, ask_confirm,
)

# Timer code embedded for source mode – written as a standalone .pyw file
# so that the renamed pythonw.exe can run it without any package dependency.
_TIMER_PYW_CODE = '''# Orbifier fake game process: countdown timer window for Discord detection.
import math
import os
import signal
import sys
import time
from pathlib import Path

try:
    import tkinter as tk
except ImportError:
    tk = None

BG_COLOR      = "#0f101a"
PANEL_COLOR   = "#161826"
TEXT_COLOR    = "#f0f2f5"
ACCENT_COLOR  = "#00e5ff"
GREEN_COLOR   = "#4ade80"
MUTED_COLOR   = "#8b90a0"
DONE_COLOR    = "#ff6b8b"
DEFAULT_MINS  = 15
UI_FONT       = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"
MONO_FONT     = "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono"


def _watched_pid_alive(pid):
    if pid is None:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    if sys.platform.startswith("linux"):
        try:
            stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="ignore")
            rparen = stat_text.rfind(")")
            if rparen != -1:
                fields = stat_text[rparen + 2:].split()
                if fields and fields[0] in ("Z", "X"):
                    return False
        except OSError:
            pass
    return True


def _stop_watched_pid(pid):
    if pid is None:
        return
    try:
        os.kill(pid, getattr(signal, "SIGTERM", 15))
    except OSError:
        pass


def _run_headless_fallback(duration_s, started, auto_close, remaining_time_delay_s, watch_pid):
    start_ts = started if started is not None else time.time()
    deadline = start_ts + duration_s + max(0.0, float(remaining_time_delay_s))
    prev_sigterm = None
    sigterm = getattr(signal, "SIGTERM", None)
    if sigterm is not None:
        try:
            prev_sigterm = signal.signal(sigterm, lambda _s, _f: (_ for _ in ()).throw(SystemExit(0)))
        except (OSError, ValueError):
            prev_sigterm = None
    try:
        while True:
            if watch_pid is not None and not _watched_pid_alive(watch_pid):
                break
            if auto_close:
                remaining = deadline - time.time()
                if remaining <= 0:
                    break
                time.sleep(min(0.25, remaining))
            else:
                time.sleep(0.25)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        if sigterm is not None and prev_sigterm is not None:
            try:
                signal.signal(sigterm, prev_sigterm)
            except (OSError, ValueError):
                pass
        _stop_watched_pid(watch_pid)


class TimerApp:
    def __init__(self, root, name="", duration_s=DEFAULT_MINS * 60, started=None, auto_close=True, remaining_time_delay_s=0.0, watch_pid=None):
        self.root = root
        self.name = name or self._detect_name()
        self.duration_s = float(duration_s)
        self.started = float(started) if started is not None else time.time()
        self.auto_close = auto_close
        self.watch_pid = watch_pid
        try:
            self.remaining_time_delay_s = max(0.0, float(remaining_time_delay_s))
        except (TypeError, ValueError):
            self.remaining_time_delay_s = 0.0
        self.tray = None
        self._saved_geometry = None

        self.root.title(f"Orbifier – {self.name}")
        self.root.geometry("380x230")
        self.root.resizable(False, False)
        self.root.configure(bg=BG_COLOR)

        self.root.update_idletasks()
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.root.geometry(f"+{x}+{y}")

        self.name_label = tk.Label(
            root, text=self.name,
            font=(UI_FONT, 12, "bold"), fg=ACCENT_COLOR, bg=BG_COLOR,
            wraplength=350,
        )
        self.name_label.pack(pady=(14, 2))

        initial_rem = max(0, int(self.duration_s - (time.time() - self.started)))
        m, s = divmod(initial_rem, 60)
        self.timer_label = tk.Label(
            root, text=f"{m:02d}:{s:02d}",
            font=(MONO_FONT, 38, "bold"), fg=TEXT_COLOR, bg=BG_COLOR,
        )
        self.timer_label.pack(pady=2)

        self.status_label = tk.Label(
            root, text="● Spoofing active (Discord detecting game)",
            font=(UI_FONT, 9, "bold"), fg=GREEN_COLOR, bg=BG_COLOR,
        )
        self.status_label.pack(pady=(2, 6))

        btn_row = tk.Frame(root, bg=BG_COLOR)
        btn_row.pack(side="top", pady=(0, 4))

        self.tray_btn = tk.Button(
            btn_row,
            text="🗕 HIDE TO TRAY" if sys.platform == "win32" else "MINIMIZE",
            command=self.hide_to_tray,
            bg=PANEL_COLOR,
            fg=ACCENT_COLOR,
            activebackground=BG_COLOR,
            activeforeground=TEXT_COLOR,
            font=(UI_FONT, 8, "bold"),
            relief="groove",
            bd=1,
            padx=10,
            pady=3,
            cursor="hand2",
        )
        self.tray_btn.pack(side="left", padx=4)

        tip_text = (
            "Keep open or in tray. Close window to stop quest."
            if sys.platform == "win32"
            else "Keep open or minimized. Close window to stop quest."
        )
        self.tip_label = tk.Label(
            root, text=tip_text,
            font=(UI_FONT, 8), fg=MUTED_COLOR, bg=BG_COLOR,
        )
        self.tip_label.pack(side="bottom", pady=(0, 8))

        self.root.protocol("WM_DELETE_WINDOW", self.stop_and_exit)
        self._tick()

    def _detect_name(self):
        for i, arg in enumerate(sys.argv):
            if arg == "--name" and i + 1 < len(sys.argv):
                return sys.argv[i + 1]
        stem = Path(sys.argv[0]).stem
        if stem and stem.lower() not in ("orbifier", "python", "pythonw", "_orbifier_timer"):
            return stem
        return "Game"

    def _tick(self):
        if self.watch_pid is not None and not self._watched_pid_alive():
            self.stop_and_exit()
            return
        elapsed = time.time() - self.started
        remaining = max(0, int(self.duration_s - elapsed))
        self.remaining = remaining
        m, s = divmod(remaining, 60)
        time_str = f"{m:02d}:{s:02d}"
        self.timer_label.config(text=time_str)

        if self.tray and getattr(self.tray, "_running", False):
            self.tray.update_tooltip(f"Orbifier – {self.name} ({time_str})")

        if remaining > 0:
            self.root.after(1000, self._tick)
        else:
            self.timer_label.config(fg=DONE_COLOR)
            if not self.auto_close:
                self.status_label.config(text="✓ Quest time complete (keep open if needed)", fg=ACCENT_COLOR)
                if self.watch_pid is not None:
                    self.root.after(1000, self._tick)
            elif self.remaining_time_delay_s > 0:
                eff = self.duration_s + self.remaining_time_delay_s - elapsed
                if eff > 0:
                    self.status_label.config(text=f"✓ Quest complete! Remaining time in {math.ceil(eff)}s...", fg=ACCENT_COLOR)
                    self.root.after(int(min(1000, max(50, eff * 1000))), self._tick)
                else:
                    self.stop_and_exit()
            else:
                self.status_label.config(text="✓ Quest complete! Auto-closing in 2s...", fg=ACCENT_COLOR)
                self.root.after(2000, self.stop_and_exit)

    def hide_to_tray(self):
        if sys.platform != "win32":
            self.root.iconify()
            return
        self._saved_geometry = self.root.geometry()
        self.root.attributes("-toolwindow", True)
        self.root.geometry("+50000+50000")

        rem = max(0, int(self.duration_s - (time.time() - self.started)))
        m, s = divmod(rem, 60)
        try:
            from orbifier.tray import TrayIcon
            def _open():
                self.root.after(0, self.restore_from_tray)
            def _exit():
                self.root.after(0, self.stop_and_exit)
            self.tray = TrayIcon(
                tooltip=f"Orbifier – {self.name} ({m:02d}:{s:02d})",
                on_open=_open,
                on_exit=_exit,
            )
            self.tray.start()
        except Exception:
            pass

    def restore_from_tray(self):
        if self.tray:
            self.tray.stop()
            self.tray = None
        self.root.attributes("-toolwindow", False)
        self.root.geometry(self._saved_geometry or "380x230")
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _watched_pid_alive(self):
        return _watched_pid_alive(self.watch_pid)

    def _stop_watched_pid(self):
        _stop_watched_pid(self.watch_pid)

    def stop_and_exit(self):
        self._stop_watched_pid()
        if self.tray:
            self.tray.stop()
            self.tray = None
        try:
            self.root.destroy()
        except Exception:
            pass
        sys.exit(0)

name = ""
duration_s = float(DEFAULT_MINS * 60)
started = None
auto_close = True
remaining_time_delay_s = 0.0
watch_pid = None

for i, arg in enumerate(sys.argv):
    if arg == "--name" and i + 1 < len(sys.argv):
        name = sys.argv[i + 1]
    elif arg == "--duration" and i + 1 < len(sys.argv):
        try:
            duration_s = float(sys.argv[i + 1])
        except ValueError:
            pass
    elif arg == "--started" and i + 1 < len(sys.argv):
        try:
            started = float(sys.argv[i + 1])
        except ValueError:
            pass
    elif arg == "--auto-close" and i + 1 < len(sys.argv):
        auto_close = sys.argv[i + 1] in ("1", "true", "True")
    elif arg in ("--remaining-time-delay", "--self-destruct-delay") and i + 1 < len(sys.argv):
        try:
            remaining_time_delay_s = max(0.0, float(sys.argv[i + 1]))
        except ValueError:
            pass
    elif arg == "--watch-pid" and i + 1 < len(sys.argv):
        try:
            watch_pid = int(sys.argv[i + 1])
        except ValueError:
            pass

if tk is None:
    _run_headless_fallback(duration_s, started, auto_close, remaining_time_delay_s, watch_pid)
else:
    try:
        root = tk.Tk()
    except tk.TclError:
        _run_headless_fallback(duration_s, started, auto_close, remaining_time_delay_s, watch_pid)
    else:
        TimerApp(root, name=name, duration_s=duration_s, started=started, auto_close=auto_close, remaining_time_delay_s=remaining_time_delay_s, watch_pid=watch_pid)
        root.mainloop()
'''


def _is_frozen() -> bool:
    return getattr(sys, 'frozen', False)


ELEVATED_WARNING = (
    "Orbifier is running as administrator. Discord cannot see elevated processes "
    "unless it also runs as administrator. Run Orbifier normally."
)


def is_process_elevated() -> bool:
    """True if this process runs with administrator rights (Windows only)."""
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _find_source_exe() -> Path:
    """Find the executable to copy for fake game processes."""
    if _is_frozen():
        return Path(sys.executable)  # copy ourselves

    if sys.platform != "win32":
        sleep_bin = shutil.which("sleep")
        if sleep_bin and Path(sleep_bin).is_file():
            return Path(sleep_bin)
        for fallback in (Path("/bin/sleep"), Path("/usr/bin/sleep")):
            if fallback.is_file():
                return fallback
        return Path("/bin/sleep")

    # Source mode: prefer pythonw.exe (no console window). The Windows Store
    # exposes app-execution aliases that exist but cannot be opened, so check
    # readability and fall back to the real interpreter under base_prefix.
    candidates = [
        Path(sys.executable).parent / "pythonw.exe",
        Path(sys.base_prefix) / "pythonw.exe",
        Path(sys.executable),
        Path(sys.base_prefix) / "python.exe",
    ]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            with candidate.open("rb"):
                pass
        except OSError:
            continue
        return candidate
    return Path(sys.executable)


def _source_runtime_files(require_tk: bool = True) -> list[Path]:
    """Runtime files a copied Windows interpreter needs beside it.

    A copied pythonw.exe cannot find ``pythonXY.dll`` or the venv config in the
    original install location, so those have to travel with it. Only the
    interpreter, CRT, and (when *require_tk* is true) Tcl/Tk pieces are copied;
    the whole ``DLLs`` folder is not.
    """
    if sys.platform != "win32":
        return []

    base = Path(sys.base_prefix)
    found: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        if path.is_file():
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(path)

    version_dll = sysconfig.get_config_var("LDLIBRARY")
    if isinstance(version_dll, str) and version_dll:
        add(base / version_dll)
    add(base / f"python{sys.version_info.major}{sys.version_info.minor}.dll")
    add(base / "python3.dll")
    for dll in sorted(base.glob("vcruntime*.dll")):
        add(dll)

    if require_tk:
        dll_dir = base / "DLLs"
        for pattern in ("_tkinter.pyd", "tcl[0-9]*t.dll", "tk[0-9]*t.dll", "zlib*.dll"):
            for dll in sorted(dll_dir.glob(pattern)):
                add(dll)
    return found


def _version_key(name: str, prefix: str) -> tuple[int, ...] | None:
    suffix = name[len(prefix):]
    parts = suffix.split(".")
    if len(parts) < 2 or not all(part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _source_tcl_dirs() -> tuple[Path | None, Path | None]:
    """Locate the Tcl and Tk script libraries used by this interpreter."""
    if sys.platform != "win32":
        return (None, None)
    root = Path(sys.base_prefix) / "tcl"

    def newest(prefix: str) -> Path | None:
        candidates = []
        for path in root.glob(f"{prefix}*"):
            key = _version_key(path.name, prefix)
            if key is not None and path.is_dir():
                candidates.append((key, path))
        return max(candidates, default=(None, None), key=lambda item: item[0])[1]

    return newest("tcl"), newest("tk")


def _source_runtime_problem(require_tk: bool = True) -> str | None:
    """Return why source mode cannot build a runnable copy, or None if it can."""
    if sys.platform != "win32":
        source = _find_source_exe()
        if not source.is_file():
            return (
                f"Cannot find a usable 'sleep' executable (checked PATH and {source}). "
                "Install coreutils/sleep to run Orbifier from source."
            )
        return None

    base = Path(sys.base_prefix)
    files = _source_runtime_files() if require_tk else _source_runtime_files(require_tk=False)
    names = {path.name.lower() for path in files}
    if not any(name.startswith("python") and name.endswith(".dll") for name in names):
        return (
            f"Cannot find the Python runtime DLL under {base}. "
            "Reinstall Python, or run the packaged Orbifier.exe instead."
        )
    if not require_tk:
        return None
    if "_tkinter.pyd" not in names:
        return (
            f"Cannot find Python's Tk support under {base / 'DLLs'}. "
            "Reinstall Python with Tcl/Tk support, or run the packaged Orbifier.exe instead."
        )
    if not any(name.startswith("tcl") and name.endswith(".dll") for name in names):
        return (
            f"Cannot find the Tcl/Tk runtime DLLs under {base / 'DLLs'}. "
            "Reinstall Python with Tcl/Tk support, or run the packaged Orbifier.exe instead."
        )
    tcl_dir, tk_dir = _source_tcl_dirs()
    if tcl_dir is None or tk_dir is None:
        return (
            f"Cannot find the Tcl/Tk script libraries under {base / 'tcl'}. "
            "Reinstall Python with Tcl/Tk support, or run the packaged Orbifier.exe instead."
        )
    return None


RUNTIME_DIR_PREFIX = "_orbifier_runtime_"
RUNTIME_MARKER = ".orbifier-runtime"
TCL_HELPER_DIR = "_orbifier_tcl"
TIMER_SCRIPT = "_orbifier_timer.pyw"
HEADLESS_TIMER_SCRIPT = "_orbifier_headless.pyw"
PYVENV_CFG = "pyvenv.cfg"


def _source_runtime_dir(parent: Path) -> Path:
    """Shared, versioned runtime folder used by every fake in *parent*."""
    version = f"{sys.version_info.major}{sys.version_info.minor}"
    return Path(parent) / f"{RUNTIME_DIR_PREFIX}{version}"


def _runtime_dir_ready(runtime_dir: Path, require_tk: bool = True) -> bool:
    """True when a runtime folder holds every file a fake needs, complete."""
    runtime_dir = Path(runtime_dir)
    if not (runtime_dir / RUNTIME_MARKER).is_file():
        return False
    files = _source_runtime_files() if require_tk else _source_runtime_files(require_tk=False)
    try:
        if any(not (runtime_dir / source.name).is_file() for source in files):
            return False
    except OSError:
        return False
    if not require_tk:
        return True
    # A marker alone is not proof: an interrupted copy or an antivirus sweep
    # can leave an empty Tcl/Tk tree behind, which makes every fake fail.
    tcl_dir, tk_dir = _source_tcl_dirs()
    for source_dir in (tcl_dir, tk_dir):
        if source_dir is None:
            continue
        copied = runtime_dir / TCL_HELPER_DIR / source_dir.name
        try:
            if not any(copied.glob("*.tcl")):
                return False
        except OSError:
            return False
    return True


def _local_tcl_dirs(runtime_dir: Path) -> tuple[Path | None, Path | None]:
    """Locate the Tcl/Tk script libraries inside a copied runtime folder."""
    if sys.platform != "win32":
        return (None, None)
    root = Path(runtime_dir) / TCL_HELPER_DIR

    def newest(prefix: str) -> Path | None:
        candidates = []
        for path in root.glob(f"{prefix}*"):
            key = _version_key(path.name, prefix)
            if key is not None and path.is_dir():
                candidates.append((key, path))
        return max(candidates, default=(None, None), key=lambda item: item[0])[1]

    return newest("tcl"), newest("tk")


def _source_pyvenv_text() -> str | None:
    """The pyvenv.cfg content a copied interpreter needs beside the fake exe."""
    for candidate in (
        Path(sys.executable).parent.parent / PYVENV_CFG,
        Path(sys.executable).parent / PYVENV_CFG,
    ):
        if candidate.is_file():
            try:
                return candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                break
    # A Windows Store base install has no config next to it, so synthesize
    # the same ``home`` pointer the real venv config would contain.
    return f"home = {sys.base_prefix}\n"


def _ensure_source_runtime(parent: Path, require_tk: bool = True) -> list[Path]:
    """Create or reuse the shared runtime folder inside *parent*.

    A second fake in the same folder must not rewrite files that the first
    fake's process has loaded: Windows locks them, and copying over them fails
    with ``WinError 32``. The folder therefore carries a marker written only
    after a complete copy; when it is present nothing is touched. Individual
    files that already match the source by size are reused too, so an
    interrupted copy or headless-to-GUI upgrade can finish without overwriting
    a live DLL.

    Returns the paths this call created.
    """
    if sys.platform != "win32":
        return []
    runtime_dir = _source_runtime_dir(parent)
    ready = (
        _runtime_dir_ready(runtime_dir)
        if require_tk else _runtime_dir_ready(runtime_dir, require_tk=False)
    )
    if ready:
        return []

    created: list[Path] = []
    if not runtime_dir.exists():
        runtime_dir.mkdir(parents=True, exist_ok=True)
        created.append(runtime_dir)

    files = _source_runtime_files() if require_tk else _source_runtime_files(require_tk=False)
    for source in files:
        destination = runtime_dir / source.name
        if destination.exists():
            try:
                if destination.stat().st_size == source.stat().st_size:
                    continue
            except OSError:
                pass
            raise RuntimeError(
                f"{destination} does not match this Python installation. "
                f"Close any running fake game, delete {runtime_dir}, and try again."
            )
        shutil.copy2(source, destination)
        created.append(destination)

    if require_tk:
        tcl_dir, tk_dir = _source_tcl_dirs()
        if tcl_dir is not None and tk_dir is not None:
            helper_root = runtime_dir / TCL_HELPER_DIR
            for source_dir in (tcl_dir, tk_dir):
                destination_dir = helper_root / source_dir.name
                if destination_dir.is_dir() and any(destination_dir.glob("*.tcl")):
                    continue
                existed = destination_dir.is_dir()
                # Fill in a missing or interrupted copy without deleting files a
                # running fake may have mapped.
                shutil.copytree(source_dir, destination_dir, dirs_exist_ok=True)
                if not existed:
                    created.append(destination_dir)

    marker = runtime_dir / RUNTIME_MARKER
    marker_existed = marker.exists()
    marker.write_text(
        f"orbifier runtime {sys.version_info.major}.{sys.version_info.minor}\n",
        encoding="utf-8",
    )
    if not marker_existed:
        created.append(marker)
    return created


def _remove_created(paths: list[Path]) -> None:
    """Undo the files a failed copy created, leaving earlier fakes alone."""
    for path in reversed(paths):
        try:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def _is_owned_helper(path: Path) -> bool:
    """True when *path* is a helper file this app writes, not a user file."""
    try:
        name = path.name.lower()
        if name == TIMER_SCRIPT:
            return path.read_text(encoding="utf-8", errors="replace") == _TIMER_PYW_CODE
        if name == HEADLESS_TIMER_SCRIPT:
            return path.read_text(encoding="utf-8", errors="replace") == HEADLESS_TIMER_PYW_CODE
        if name == PYVENV_CFG:
            expected = _source_pyvenv_text()
            return (expected is not None
                    and path.read_text(encoding="utf-8", errors="replace") == expected)
    except OSError:
        return False
    return False


def _other_exe_remains(parent: Path) -> bool:
    """True if *parent* still holds any fake-game executable."""
    try:
        if sys.platform == "win32":
            return any(path.is_file() and path.suffix.lower() == ".exe"
                       for path in Path(parent).iterdir())
        helper_names = {TIMER_SCRIPT, HEADLESS_TIMER_SCRIPT, PYVENV_CFG}
        return any(
            path.is_file()
            and path.name not in helper_names
            and (path.suffix.lower() == ".exe" or os.access(path, os.X_OK))
            for path in Path(parent).iterdir()
        )
    except OSError:
        return True


def remove_owned_helpers(parent: Path, tracked: set[Path] | None = None) -> list[Path]:
    """Delete the helper files and runtime folder this app owns in *parent*.

    Loose runtime DLLs lying beside an exe are never touched: older builds put
    them there, and they may just as well be the user's own files. The shared
    runtime folder is only removed once no fake exe is left in the folder.
    """
    parent = Path(parent)
    tracked = {Path(path) for path in tracked or ()}
    removed: list[Path] = []

    for name in (TIMER_SCRIPT, HEADLESS_TIMER_SCRIPT, PYVENV_CFG):
        candidate = parent / name
        if not candidate.is_file():
            continue
        if candidate.resolve() not in tracked and not _is_owned_helper(candidate):
            continue
        try:
            candidate.unlink()
            removed.append(candidate)
        except OSError:
            pass

    # Staging files from an interrupted create are never valid.
    for stale in sorted(parent.glob("*.orbifier-tmp")):
        if stale.is_file():
            try:
                stale.unlink()
                removed.append(stale)
            except OSError:
                pass

    if _other_exe_remains(parent):
        return removed

    # Older builds copied the Tcl tree beside the exe; it is app-owned and
    # useless once the last fake is gone.
    legacy_tcl = parent / TCL_HELPER_DIR
    if legacy_tcl.is_dir():
        try:
            shutil.rmtree(legacy_tcl)
            removed.append(legacy_tcl)
        except OSError:
            pass

    for runtime_dir in sorted(parent.glob(f"{RUNTIME_DIR_PREFIX}*")):
        if not runtime_dir.is_dir():
            continue
        try:
            shutil.rmtree(runtime_dir)
            removed.append(runtime_dir)
        except OSError:
            pass
    return removed


def _source_launch_env(exe_path: Path | None = None, require_tk: bool = True) -> dict[str, str] | None:
    """Environment that points the copied timer at its runtime and Tcl data."""
    if sys.platform != "win32":
        return None

    env = os.environ.copy()
    tcl_dir, tk_dir = _source_tcl_dirs() if require_tk else (None, None)
    if exe_path is not None:
        runtime_dir = _source_runtime_dir(Path(exe_path).parent)
        if runtime_dir.is_dir():
            # The copied interpreter keeps its DLLs in the shared runtime
            # folder, so the child's loader has to search there.
            env["PATH"] = str(runtime_dir) + os.pathsep + env.get("PATH", "")
            env["PYTHONPATH"] = str(runtime_dir)
            if require_tk:
                # Windows Store installs keep Tcl inside WindowsApps, which the
                # copied process cannot read; the local copy is preferred.
                local_tcl, local_tk = _local_tcl_dirs(runtime_dir)
                if local_tcl is not None and local_tk is not None:
                    tcl_dir, tk_dir = local_tcl, local_tk

    if require_tk and tcl_dir is not None and tk_dir is not None:
        env["TCL_LIBRARY"] = str(tcl_dir)
        env["TK_LIBRARY"] = str(tk_dir)
    return env


LAUNCH_GRACE_S = 1.0
LAUNCH_GRACE_HEADLESS_S = 0.25
LAUNCH_POLL_S = 0.05
# Portable positive integer for POSIX/BSD/BusyBox/GNU sleep (365 days);
# GNU "infinity" fails on macOS/BSD and minimal BusyBox builds.
_POSIX_SLEEP_SECONDS = "31536000"


def _stop_popen(proc: "subprocess.Popen | None") -> None:
    """Best-effort terminate, reap, and kill fallback for a child Popen."""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
        wait = getattr(proc, "wait", None)
        if callable(wait):
            try:
                wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    wait(timeout=1.0)
                except Exception:
                    pass
    except Exception:
        pass


class GameFaker:
    def __init__(self, headless: bool = False):
        self._frozen = _is_frozen()
        self._source_exe = _find_source_exe()
        self.desktop_path = Path.home() / "Desktop"
        self.created_helpers: set[Path] = set()
        self.headless = bool(headless)

    def _write_source_helpers(
        self, parent: Path, created: list[Path], *, headless: bool = False
    ) -> None:
        """Write the venv config and timer script the copied exe needs."""
        if sys.platform == "win32":
            pyvenv = parent / PYVENV_CFG
            if not pyvenv.exists():
                text = _source_pyvenv_text()
                if text is not None:
                    pyvenv.write_text(text, encoding="utf-8")
                    created.append(pyvenv)

        script_name = HEADLESS_TIMER_SCRIPT if headless else TIMER_SCRIPT
        script_code = HEADLESS_TIMER_PYW_CODE if headless else _TIMER_PYW_CODE
        timer_script = parent / script_name
        existed = timer_script.exists()
        timer_script.write_text(script_code, encoding="utf-8")
        if not existed:
            created.append(timer_script)

    def copy_exe_to(self, target_path: Path, *, headless: bool | None = None) -> None:
        """Copy the faker executable and its helpers to *target_path*.

        Every fake in one folder shares ``_orbifier_runtime_<version>``, so a
        second fake reuses whatever a running first fake already loaded instead
        of overwriting locked DLLs. If anything fails, only the files this call
        created are removed; other fakes in the folder are left intact.
        """
        use_headless = self.headless if headless is None else bool(headless)
        require_tk = not use_headless
        if not self._frozen:
            problem = (
                _source_runtime_problem()
                if require_tk else _source_runtime_problem(require_tk=False)
            )
            if problem:
                raise RuntimeError(problem)

        target_path = Path(target_path)
        parent = target_path.parent
        created: list[Path] = []
        staging: Path | None = None
        wrote_target = False
        try:
            parent.mkdir(parents=True, exist_ok=True)
            if not self._frozen:
                created.extend(
                    _ensure_source_runtime(parent)
                    if require_tk else _ensure_source_runtime(parent, require_tk=False)
                )

            # Stage the exe beside the target so a failed copy never leaves a
            # truncated game file behind, and a locked running fake is not
            # replaced by a half-written one.
            staging = parent / f"{target_path.name}.orbifier-tmp"
            staging.unlink(missing_ok=True)
            shutil.copy2(self._source_exe, staging)
            if target_path.exists() and target_path.is_dir():
                shutil.rmtree(target_path)
            os.replace(staging, target_path)
            if sys.platform != "win32":
                os.chmod(target_path, 0o755)
            staging = None
            wrote_target = True

            if not self._frozen:
                self._write_source_helpers(parent, created, headless=use_headless)
        except Exception as exc:
            if staging is not None:
                try:
                    staging.unlink(missing_ok=True)
                except OSError:
                    pass
            if wrote_target:
                # A fake whose helpers could not be written would only die at
                # launch; do not leave it behind.
                try:
                    target_path.unlink(missing_ok=True)
                except OSError:
                    pass
            _remove_created(created)
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError(
                f"Could not create {target_path.name} in {parent}: {exc}. "
                "Close any running fake game or choose another folder."
            ) from exc

        self.created_helpers.update(path.resolve() for path in created)

    def owned_helpers(self, parent: Path) -> set[Path]:
        """App-owned helpers in *parent*, including ones from earlier runs.

        ``created_helpers`` only knows what this process made, so a fake
        launched after a restart would otherwise lose its cleanup targets.
        """
        parent = Path(parent).resolve()
        helpers = {path for path in self.created_helpers if path.parent == parent}
        for path in (parent / TIMER_SCRIPT, parent / HEADLESS_TIMER_SCRIPT, parent / PYVENV_CFG):
            if path.is_file() and _is_owned_helper(path):
                helpers.add(path)
        for runtime_dir in parent.glob(f"{RUNTIME_DIR_PREFIX}*"):
            if runtime_dir.is_dir():
                helpers.add(runtime_dir)
        return helpers

    def game_path(self, exe_name: str, output_dir: Path | None = None) -> Path:
        """Resolve the same validated destination used by previews and creation."""
        from .steam import executable_path
        return executable_path(output_dir or self.desktop_path / config.FAKE_EXE_DIR, exe_name)

    def delete_fake_game(self, exe_name: str, output_dir: Path | None = None) -> dict:
        """Delete fake game executable, helper files, and clean up empty parent folders."""
        results = {
            "executable": (None, False),
            "helpers": [],
            "folder": (None, False),
        }
        try:
            target = self.game_path(exe_name, output_dir)
            if target.exists():
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
                results["executable"] = (target, True)
            else:
                results["executable"] = (target, False)

            parent = target.parent
            removed_helpers = remove_owned_helpers(parent, tracked=self.created_helpers)
            for helper in removed_helpers:
                self.created_helpers.discard(Path(helper).resolve())
            results["helpers"].extend(removed_helpers)

            desktop = Path(output_dir).expanduser().resolve() if output_dir else (self.desktop_path / config.FAKE_EXE_DIR).resolve()
            folder_deleted = False
            curr = parent
            while curr != desktop and curr.parent != curr and (output_dir is not None or curr.is_relative_to(desktop)):
                try:
                    if not any(curr.iterdir()):
                        curr.rmdir()
                        folder_deleted = True
                        curr = curr.parent
                    else:
                        break
                except Exception:
                    break
            results["folder"] = (parent, folder_deleted)
        except Exception:
            pass
        return results

    def create_fake_game(
        self,
        exe_name: str,
        output_dir: Path | None = None,
        *,
        headless: bool | None = None,
    ) -> Path | None:
        """Create a placeholder in the selected output directory."""
        use_headless = self.headless if headless is None else bool(headless)
        require_tk = not use_headless
        try:
            target_path = self.game_path(exe_name, output_dir)
            if not self._frozen:
                problem = (
                    _source_runtime_problem()
                    if require_tk else _source_runtime_problem(require_tk=False)
                )
                if problem:
                    print_color(f"[ERROR] {problem}", Colors.RED, bold=True)
                    return None
            if not use_headless:
                loading_animation(f"Creating {exe_name.split('/')[-1]}", 0.8)
            self.copy_exe_to(target_path, headless=use_headless)
            print_color(f"[OK] Created game file: {target_path}", Colors.GREEN, bold=True)
            return target_path
        except Exception as e:
            print_color(f"[ERROR] Could not create the game file: {e}", Colors.RED, bold=True)
            print_color("[!] Check the folder permissions and free disk space.", Colors.YELLOW)
            return None

    def launch_executable(
        self,
        exe_path: Path,
        duration_s: float | None = None,
        start_time: float | None = None,
        auto_close: bool | None = None,
        announce: bool = True,
        *,
        headless: bool | None = None,
        control_file: Path | None = None,
        grace_s: float | None = None,
        remaining_time_delay_s: float | None = None,
    ) -> "subprocess.Popen | None":
        """Launch the fake game process in background.

        Returns the Popen object (truthy) on success, or None on failure.
        When *announce* is false, the caller reports the launch itself.
        ``duration_s`` is the clean quest time; *remaining_time_delay_s*
        (default: the REMAINING_TIME_DELAY setting) is how long the process
        stays alive after the countdown reaches 00:00 before auto-closing.
        """
        use_headless = self.headless if headless is None else bool(headless)
        if duration_s is None:
            duration_s = float(config.QUEST_MINUTES) * 60
        if auto_close is None:
            auto_close = bool(config.AUTO_CLOSE)
        proc = None
        watcher = None
        try:
            if not use_headless:
                loading_animation("Launching process", 0.8)

            game_name = exe_path.stem
            start_time = start_time if start_time is not None else time.time()
            close_flag = "1" if auto_close else "0"
            dur = float(duration_s)
            dur_str = str(int(dur)) if dur.is_integer() else str(dur)
            if remaining_time_delay_s is None:
                delay = config.remaining_time_delay_s()
            else:
                try:
                    delay = max(0.0, float(remaining_time_delay_s))
                except (TypeError, ValueError):
                    delay = 0.0
            delay_str = str(int(delay)) if float(delay).is_integer() else str(delay)
            start_str = str(start_time)

            if self._frozen:
                args = [
                    str(exe_path),
                    "--headless-timer" if use_headless else "--timer-mode",
                    "--name", game_name,
                    "--duration", dur_str,
                    "--started", start_str,
                    "--auto-close", close_flag,
                    "--remaining-time-delay", delay_str,
                ]
            else:
                script_name = HEADLESS_TIMER_SCRIPT if use_headless else TIMER_SCRIPT
                timer_script = exe_path.parent / script_name
                args = [
                    str(exe_path),
                    str(timer_script),
                    "--name", game_name,
                    "--duration", dur_str,
                    "--started", start_str,
                    "--auto-close", close_flag,
                    "--remaining-time-delay", delay_str,
                ]
            if control_file is not None:
                args.extend(["--control-file", str(control_file)])

            env = None if self._frozen else (
                _source_launch_env(exe_path, require_tk=False)
                if use_headless else _source_launch_env(exe_path)
            )
            if sys.platform == 'win32':
                DETACHED_PROCESS = 0x00000008
                proc = subprocess.Popen(
                    args,
                    creationflags=DETACHED_PROCESS,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    env=env,
                )
            elif not self._frozen:
                proc = subprocess.Popen(
                    [str(exe_path), _POSIX_SLEEP_SECONDS],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                )
                watcher_args = [
                    sys.executable,
                    str(timer_script),
                    "--name", game_name,
                    "--duration", dur_str,
                    "--started", start_str,
                    "--auto-close", close_flag,
                    "--remaining-time-delay", delay_str,
                    "--watch-pid", str(proc.pid),
                ]
                if control_file is not None:
                    watcher_args.extend(["--control-file", str(control_file)])
                watcher = subprocess.Popen(
                    watcher_args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    env=env,
                )
            else:
                proc = subprocess.Popen(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                    env=env,
                )

            # A copied Store interpreter can exit immediately with a loader
            # error (STATUS_DLL_NOT_FOUND). Give it a moment to fail before
            # telling the user the quest started.
            wait_grace = max(
                0.0,
                float(grace_s) if grace_s is not None
                else (LAUNCH_GRACE_HEADLESS_S if use_headless else LAUNCH_GRACE_S),
            )
            deadline = time.monotonic() + wait_grace
            while True:
                if proc.poll() is not None:
                    _stop_popen(watcher)
                    code = proc.returncode
                    print_color(
                        f"[!] Game process exited immediately (code {code}).",
                        Colors.YELLOW,
                    )
                    if sys.platform == "win32":
                        print_color(
                            "[*] The game file could not start. Delete it and try again; "
                            "if this keeps happening, run the packaged Orbifier.exe.",
                            Colors.CYAN,
                        )
                    else:
                        print_color(
                            "[*] The game file could not start. Delete it and try again.",
                            Colors.CYAN,
                        )
                    print_color(f"[*] You can start it manually: {exe_path}", Colors.CYAN)
                    return None
                if watcher is not None and watcher.poll() is not None:
                    _stop_popen(proc)
                    code = watcher.returncode
                    print_color(
                        f"[!] Timer watcher exited immediately (code {code}).",
                        Colors.YELLOW,
                    )
                    print_color(
                        "[*] The timer helper could not start. Delete the game file and try again.",
                        Colors.CYAN,
                    )
                    return None
                remaining_grace = deadline - time.monotonic()
                if remaining_grace <= 0:
                    break
                time.sleep(min(LAUNCH_POLL_S, remaining_grace))

            if announce:
                print_color("[OK] Game process launched.", Colors.GREEN, bold=True)
                if use_headless:
                    print_color("[!] Discord must be running for detection to work.", Colors.YELLOW)
                else:
                    keep_msg = (
                        "[*] Keep the timer window open or in the tray while the quest runs."
                        if sys.platform == "win32"
                        else "[*] Keep the timer window open while the quest runs."
                    )
                    print_color(keep_msg, Colors.CYAN)
                    print_color("[!] Discord must be running for detection to work.", Colors.YELLOW)
                    print_color("[*] Discord should detect the game within a few seconds.", Colors.CYAN)
            return proc
        except Exception as e:
            _stop_popen(watcher)
            _stop_popen(proc)
            print_color(f"[!] Could not start the game process: {e}", Colors.YELLOW)
            print_color(f"[*] You can start it manually: {exe_path}", Colors.CYAN)
            return None


def manual_mode(faker: GameFaker) -> None:
    """Launch a game process under a custom executable name."""
    print_boxed_title("MANUAL EXE", width=50, color=Colors.CYAN)
    print_color("[*] Enter the exact executable name Discord expects.", Colors.CYAN)
    print_color("[*] Examples:", Colors.GRAY)
    print_color("    • TslGame.exe (PUBG)", Colors.GRAY)
    print_color("    • League of Legends.exe (LoL)", Colors.GRAY)
    print_color("    • Overwatch.exe", Colors.GRAY)
    print_color("[*] Copy the name from the game's install folder.", Colors.GRAY)
    print()

    exe_name = input(f"{Colors.BOLD}Executable name{Colors.RESET} (b = back): ").strip()
    if not exe_name or exe_name.lower() in ('back', 'b'):
        return

    raw_dir = input("Output folder (blank = Desktop default): ").strip().strip('"')
    output_dir = Path(raw_dir).expanduser() if raw_dir else None
    try:
        target = faker.game_path(exe_name, output_dir)
    except ValueError as e:
        print_color(f"[ERROR] {e}", Colors.RED)
        return
    print(f"\n{Colors.BOLD}Summary:{Colors.RESET}")
    print(f"  Executable: {Colors.CYAN}{exe_name}{Colors.RESET}")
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
