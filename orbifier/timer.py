"""
timer.py – Fake game process: countdown timer window for Discord detection.

Discord detects games by scanning visible top-level windows (EnumWindows).
When orbifier copies itself (or pythonw.exe) and renames it to a game's
executable name, the copy opens this window. Keeping the window open (or
minimized to the taskbar/tray) allows Discord to see the process and track the quest.
"""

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


def _watched_pid_alive(pid: int | None) -> bool:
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


def _stop_watched_pid(pid: int | None) -> None:
    if pid is None:
        return
    try:
        os.kill(pid, getattr(signal, "SIGTERM", 15))
    except OSError:
        pass


def _run_headless_fallback(
    duration_s: float,
    started: float | None,
    auto_close: bool,
    remaining_time_delay_s: float,
    watch_pid: int | None = None,
) -> None:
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
    def __init__(
        self,
        root: "tk.Tk",
        name: str = "",
        duration_s: float = DEFAULT_MINS * 60,
        started: float | None = None,
        auto_close: bool = True,
        remaining_time_delay_s: float = 0.0,
        watch_pid: int | None = None,
    ):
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
        if sys.platform != "win32":
            try:
                base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
                png = base / "docs" / "orbifier.png"
                if png.is_file():
                    self._icon_image = tk.PhotoImage(file=str(png))
                    self.root.iconphoto(True, self._icon_image)
            except Exception:
                pass

        # Center on screen
        self.root.update_idletasks()
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.root.geometry(f"+{x}+{y}")

        # Title / Game label
        self.name_label = tk.Label(
            root, text=self.name,
            font=(UI_FONT, 12, "bold"), fg=ACCENT_COLOR, bg=BG_COLOR,
            wraplength=350,
        )
        self.name_label.pack(pady=(14, 2))

        # Big countdown timer
        initial_rem = max(0, int(self.duration_s - (time.time() - self.started)))
        m, s = divmod(initial_rem, 60)
        self.timer_label = tk.Label(
            root, text=f"{m:02d}:{s:02d}",
            font=(MONO_FONT, 38, "bold"), fg=TEXT_COLOR, bg=BG_COLOR,
        )
        self.timer_label.pack(pady=2)

        # Status indicator
        self.status_label = tk.Label(
            root, text="● Spoofing active (Discord detecting game)",
            font=(UI_FONT, 9, "bold"), fg=GREEN_COLOR, bg=BG_COLOR,
        )
        self.status_label.pack(pady=(2, 6))

        # Action buttons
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

        # Tip / minimize note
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

    def _detect_name(self) -> str:
        for i, arg in enumerate(sys.argv):
            if arg == "--name" and i + 1 < len(sys.argv):
                return sys.argv[i + 1]
        stem = Path(sys.argv[0]).stem
        if stem and stem.lower() not in ("orbifier", "python", "pythonw", "_orbifier_timer"):
            return stem
        return "Game"

    def _tick(self):
        if self.watch_pid is not None and not _watched_pid_alive(self.watch_pid):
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
                    self.status_label.config(
                        text=f"✓ Quest complete! Remaining time in {math.ceil(eff)}s...",
                        fg=ACCENT_COLOR,
                    )
                    self.root.after(int(min(1000, max(50, eff * 1000))), self._tick)
                else:
                    self.stop_and_exit()
            else:
                self.status_label.config(text="✓ Quest complete! Auto-closing in 2s...", fg=ACCENT_COLOR)
                self.root.after(2000, self.stop_and_exit)

    def hide_to_tray(self):
        """Hide window to notification tray while keeping IsWindowVisible == 1 for Discord."""
        if sys.platform != "win32":
            self.root.iconify()
            return
        self._saved_geometry = self.root.geometry()
        # Set toolwindow so taskbar entry is removed, move off-screen
        self.root.attributes("-toolwindow", True)
        self.root.geometry("+50000+50000")

        rem = max(0, int(self.duration_s - (time.time() - self.started)))
        m, s = divmod(rem, 60)
        try:
            from .tray import TrayIcon
        except ImportError:
            try:
                from orbifier.tray import TrayIcon
            except ImportError:
                TrayIcon = None

        if TrayIcon:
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

    def restore_from_tray(self):
        """Restore window from system tray."""
        if self.tray:
            self.tray.stop()
            self.tray = None
        self.root.attributes("-toolwindow", False)
        self.root.geometry(self._saved_geometry or "380x230")
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def stop_and_exit(self):
        """Cleanly destroy window and exit."""
        _stop_watched_pid(self.watch_pid)
        if self.tray:
            self.tray.stop()
            self.tray = None
        try:
            self.root.destroy()
        except Exception:
            pass
        sys.exit(0)


def run_timer():
    """Entry point for the fake game process."""
    name = ""
    duration_s = float(DEFAULT_MINS * 60)
    started = None
    auto_close = True
    remaining_time_delay_s = 0.0
    watch_pid = None

    try:
        from . import config
        duration_s = float(getattr(config, "QUEST_MINUTES", DEFAULT_MINS) * 60)
        auto_close = bool(getattr(config, "AUTO_CLOSE", True))
        remaining_time_delay_s = float(config.remaining_time_delay_s())
    except Exception:
        pass

    for i, arg in enumerate(sys.argv):
        if arg == "--name" and i + 1 < len(sys.argv):
            name = sys.argv[i + 1]
        elif arg == "--duration" and i + 1 < len(sys.argv):
            try:
                duration_s = float(sys.argv[i + 1])
            except ValueError:
                pass
        elif arg == "--minutes" and i + 1 < len(sys.argv):
            try:
                duration_s = float(sys.argv[i + 1]) * 60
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
        return

    try:
        root = tk.Tk()
    except tk.TclError:
        _run_headless_fallback(duration_s, started, auto_close, remaining_time_delay_s, watch_pid)
        return
    TimerApp(root, name=name, duration_s=duration_s, started=started,
             auto_close=auto_close, remaining_time_delay_s=remaining_time_delay_s,
             watch_pid=watch_pid)
    root.mainloop()
