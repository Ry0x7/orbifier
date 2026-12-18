"""Entry point for `python -m orbifier` and orbifier.py.

GUI by default; a CLI subcommand/flag (or --cli) runs the terminal CLI.
--headless-timer / --timer-mode run the fake game keep-alive process.
"""

import os
import sys

# First argument (or --cli anywhere) that switches to the terminal CLI.
CLI_TRIGGERS = frozenset({
    "--cli", "-h", "--help", "-V", "--version",
    "quests", "q", "board", "db", "search", "games", "manual", "run", "exe",
    "steam", "active", "status", "ps", "ls", "timer", "ttl", "autoclose",
    "stop", "kill", "config", "settings", "interactive", "shell", "menu",
})


def wants_cli(args) -> bool:
    """True when *args* (argv without the program) ask for the terminal CLI."""
    first = next((a for a in args if a.strip()), "")
    return "--cli" in args or first in CLI_TRIGGERS


def _ensure_stdio():
    """Windowed builds (and pythonw) start with None stdio; point it at devnull."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    if sys.stdin is None:
        sys.stdin = open(os.devnull, "r")


def _attach_console_for_cli() -> bool:
    """Give a windowed (console=False) frozen exe a console for CLI use.

    Attaches to the calling terminal first so output lands where the command was
    typed; only opens a new console window when there is no parent console.
    Returns True when a new console window was allocated.
    """
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return False
    try:
        if sys.stdout is not None and sys.stdout.fileno() >= 0:
            return False  # already has a usable stdout
    except Exception:
        pass
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        allocated = False
        if not kernel32.AttachConsole(0xFFFFFFFF):  # ATTACH_PARENT_PROCESS
            if not kernel32.AllocConsole():
                return False
            allocated = True
        sys.stdin = open("CONIN$", "r", encoding="utf-8")
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        return allocated
    except Exception:
        return False


def run_cli(args) -> int:
    """Run the terminal CLI with *args*; returns the process exit code."""
    allocated = _attach_console_for_cli()
    _ensure_stdio()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    from orbifier.ui import enable_windows_ansi
    enable_windows_ansi()

    args = [a for a in args if a != "--cli"]
    try:
        try:
            from orbifier.cli import cli_main
        except ModuleNotFoundError as e:
            if e.name != "orbifier.cli":
                raise
            from orbifier.main import main as menu_main  # pre-subcommand fallback
            menu_main()
            return 0
        return cli_main(args) or 0
    except KeyboardInterrupt:
        print("\n[!] Interrupted", file=sys.stderr)
        return 130
    except Exception as e:
        print(f"[ERROR] {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        if allocated:  # a fresh window closes on exit; let the user read it
            try:
                input("\nPress Enter to exit...")
            except Exception:
                pass


def main() -> None:
    args = sys.argv[1:]
    if "--headless-timer" in args:
        _ensure_stdio()
        from orbifier.headless_timer import run_headless_timer
        sys.exit(run_headless_timer())
    if "--timer-mode" in args:
        _ensure_stdio()
        from orbifier.timer import run_timer
        run_timer()
        return
    if wants_cli(args):
        sys.exit(run_cli(args))

    _ensure_stdio()
    try:
        from orbifier.gui import run_gui
        run_gui()
    except ModuleNotFoundError as e:
        if e.name in ("tkinter", "_tkinter"):
            print(
                "[ERROR] Tkinter is not installed for this Python environment.\n"
                "Install your distro's Tk package (e.g. `sudo apt install python3-tk` "
                "or `sudo pacman -S tk`), or run the CLI instead: `python orbifier.py --cli`",
                file=sys.stderr,
            )
            sys.exit(1)
        import traceback
        _tb = traceback.format_exc()
        try:
            import tkinter as _tk
            from tkinter import messagebox as _mb
            _root = _tk.Tk()
            _root.withdraw()
            _mb.showerror("Orbifier - fatal error", _tb)
            _root.destroy()
        except Exception:
            print(_tb, file=sys.stderr)
        sys.exit(1)
    except Exception:
        import traceback
        _tb = traceback.format_exc()
        try:
            import tkinter as _tk
            from tkinter import messagebox as _mb
            _root = _tk.Tk()
            _root.withdraw()
            _mb.showerror("Orbifier - fatal error", _tb)
            _root.destroy()
        except Exception:
            print(_tb, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
