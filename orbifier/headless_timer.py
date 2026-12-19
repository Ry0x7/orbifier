"""
headless_timer.py – zero-GUI keep-alive fake game process for CLI launches.

Discord only tracks a game whose process shows a visible top-level window
(EnumWindows + IsWindowVisible). The Tk timer provides one, but Tcl/Tk is slow
to start and needs a large runtime beside every source-mode copy. This
keep-alive registers one 1x1 tool window straight through user32 instead:
parked off-screen at (-32000, -32000), visible to Discord, absent from the
taskbar and Alt-Tab, and never activated. The loop sleeps in
MsgWaitForMultipleObjects, so an idle fake uses no CPU.

HEADLESS_TIMER_PYW_CODE is the whole implementation as a standalone script
(stdlib and ctypes only: no orbifier or tkinter imports). Source-mode fakes run
it as ``_orbifier_headless.pyw`` under a renamed pythonw.exe; frozen builds run
it through run_headless_timer() (``--headless-timer``). Both execute the same
code, so the two paths cannot drift apart.

Live control file (JSON, replaced atomically by the launcher):
    {"duration_s": float, "started": float, "auto_close": bool, "stop": bool,
     "remaining_time_delay_s": float}
``duration_s`` is the clean quest time; with auto-close on, the process
exits ``remaining_time_delay_s`` seconds after it elapses.
"""

HEADLESS_TIMER_PYW_CODE = r'''# Orbifier headless fake game process: off-screen keep-alive window for Discord.
# Standalone on purpose (stdlib + ctypes only): source-mode fakes run this file
# with a renamed pythonw.exe that cannot import the orbifier package.
import json
import math
import os
import signal
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_MINS = 15
POLL_S = 0.25
IGNORED_STEMS = ("orbifier", "orbifier-cli", "python", "pythonw", "_orbifier_headless")


def _as_float(value, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _as_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true"):
            return True
        if text in ("0", "false"):
            return False
    return default


def write_control_state(path, *, duration_s, started, auto_close, stop=False,
                        remaining_time_delay_s=0.0):
    """Atomically replace the control file a running keep-alive watches."""
    path = Path(path)
    state = {"duration_s": float(duration_s), "started": float(started),
             "auto_close": bool(auto_close), "stop": bool(stop),
             "remaining_time_delay_s": float(remaining_time_delay_s)}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, allow_nan=False)
        for attempt in range(100):
            try:
                os.replace(tmp, path)
                return path
            except PermissionError:
                # Windows refuses the swap while a reader has the file open.
                if attempt == 99:
                    raise
                time.sleep(0.01)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_control_state(path):
    """The valid fields of the control file, or None while it is missing or unreadable."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    state = {}
    for key in ("duration_s", "started", "remaining_time_delay_s"):
        value = _as_float(data.get(key), None)
        if value is not None:
            state[key] = value
    if "remaining_time_delay_s" not in state:
        # Legacy key accepted from control files written before the rename.
        value = _as_float(data.get("self_destruct_delay_s"), None)
        if value is not None:
            state["remaining_time_delay_s"] = value
    for key in ("auto_close", "stop"):
        value = _as_bool(data.get(key), None)
        if value is not None:
            state[key] = value
    return state


def parse_args(argv=None):
    """Launch settings from *argv* (default: sys.argv[1:]); unknown flags are ignored."""
    args = list(sys.argv[1:] if argv is None else argv)
    settings = {"name": "", "duration_s": DEFAULT_MINS * 60.0, "started": None,
                "auto_close": True, "control_file": None, "remaining_time_delay_s": 0.0,
                "watch_pid": None}
    i = 0
    while i < len(args):
        flag = args[i]
        if i + 1 < len(args):
            value = args[i + 1]
            if flag == "--name":
                settings["name"] = value
                i += 2
                continue
            if flag == "--duration":
                settings["duration_s"] = _as_float(value, settings["duration_s"])
                i += 2
                continue
            if flag == "--minutes":
                minutes = _as_float(value, None)
                if minutes is not None:
                    settings["duration_s"] = minutes * 60
                i += 2
                continue
            if flag == "--started":
                settings["started"] = _as_float(value, settings["started"])
                i += 2
                continue
            if flag == "--auto-close":
                settings["auto_close"] = _as_bool(value, True)
                i += 2
                continue
            if flag == "--control-file":
                settings["control_file"] = value
                i += 2
                continue
            if flag in ("--remaining-time-delay", "--self-destruct-delay"):
                settings["remaining_time_delay_s"] = _as_float(value, 0.0)
                i += 2
                continue
            if flag == "--watch-pid":
                try:
                    settings["watch_pid"] = int(value)
                except ValueError:
                    pass
                i += 2
                continue
        i += 1
    if not settings["name"]:
        for candidate in (sys.argv[0] if sys.argv else "", sys.executable):
            stem = Path(candidate).stem if candidate else ""
            if stem and stem.lower() not in IGNORED_STEMS:
                settings["name"] = stem
                break
        else:
            settings["name"] = "Game"
    if settings["started"] is None:
        settings["started"] = time.time()
    return settings


def _pid_alive(pid):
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


def _stop_pid(pid):
    if pid is None:
        return
    try:
        os.kill(pid, getattr(signal, "SIGTERM", 15))
    except OSError:
        pass


def _set_linux_proc_name(name):
    if not sys.platform.startswith("linux") or not name:
        return
    clean = str(name).replace("\x00", "")
    encoded = clean.encode("utf-8", errors="ignore")[:15]
    encoded = encoded.decode("utf-8", errors="ignore").encode("utf-8")
    if not encoded:
        return
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        if not hasattr(libc, "prctl"):
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
        prctl = libc.prctl
        prctl.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        prctl.restype = ctypes.c_int
        PR_SET_NAME = 15
        prctl(PR_SET_NAME, encoded, 0, 0, 0)
    except Exception:
        pass


def make_next_wait(settings):
    """Return next_wait(): seconds to keep waiting, or None once the process should exit.

    The control file is re-read only when its mtime, size or file id changes;
    a missing or half-written file keeps the last good state.
    """
    state = {"duration_s": settings["duration_s"], "started": settings["started"],
             "auto_close": settings["auto_close"], "stop": False,
             "remaining_time_delay_s": settings.get("remaining_time_delay_s", 0.0)}
    path = settings["control_file"]
    watch_pid = settings.get("watch_pid")
    seen = None

    def next_wait():
        nonlocal seen
        if watch_pid is not None and not _pid_alive(watch_pid):
            return None
        if path:
            try:
                info = os.stat(path)
                signature = (info.st_mtime_ns, info.st_size, info.st_ino)
            except OSError:
                signature = seen
            if signature != seen:
                update = read_control_state(path)
                if update is not None:
                    seen = signature
                    state.update(update)
        if state["stop"]:
            return None
        if not state["auto_close"]:
            return POLL_S
        elapsed = time.time() - state["started"]
        deadline = state["duration_s"] + max(0.0, state.get("remaining_time_delay_s", 0.0))
        if elapsed >= deadline:
            return None
        return min(POLL_S, deadline - elapsed)

    return next_wait


def _run_window(title, next_wait):
    """Show the off-screen window and pump messages until next_wait() says stop."""
    import ctypes
    from ctypes import wintypes

    LRESULT, WPARAM, LPARAM = ctypes.c_ssize_t, ctypes.c_size_t, ctypes.c_ssize_t
    HANDLE = ctypes.c_void_p  # HWND, HINSTANCE, HICON, HCURSOR, HBRUSH, HMENU
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HANDLE, wintypes.UINT, WPARAM, LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", HANDLE),
                    ("hIcon", HANDLE), ("hCursor", HANDLE), ("hbrBackground", HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", HANDLE)]

    class MSG(ctypes.Structure):
        _fields_ = [("hwnd", HANDLE), ("message", wintypes.UINT),
                    ("wParam", WPARAM), ("lParam", LPARAM), ("time", wintypes.DWORD),
                    ("pt", wintypes.POINT), ("lPrivate", wintypes.DWORD)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def bind(dll, name, restype, *argtypes):
        function = getattr(dll, name)
        function.restype, function.argtypes = restype, argtypes
        return function

    PMSG = ctypes.POINTER(MSG)
    register_class = bind(user32, "RegisterClassExW", wintypes.ATOM, ctypes.POINTER(WNDCLASSEXW))
    unregister_class = bind(user32, "UnregisterClassW", wintypes.BOOL, wintypes.LPCWSTR, HANDLE)
    create_window = bind(user32, "CreateWindowExW", HANDLE, wintypes.DWORD, wintypes.LPCWSTR,
                         wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, ctypes.c_int, HANDLE, HANDLE, HANDLE, ctypes.c_void_p)
    show_window = bind(user32, "ShowWindow", wintypes.BOOL, HANDLE, ctypes.c_int)
    destroy_window = bind(user32, "DestroyWindow", wintypes.BOOL, HANDLE)
    is_window = bind(user32, "IsWindow", wintypes.BOOL, HANDLE)
    def_window_proc = bind(user32, "DefWindowProcW", LRESULT, HANDLE, wintypes.UINT, WPARAM, LPARAM)
    post_quit = bind(user32, "PostQuitMessage", None, ctypes.c_int)
    wait_for_input = bind(user32, "MsgWaitForMultipleObjects", wintypes.DWORD, wintypes.DWORD,
                          ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, wintypes.DWORD)
    peek_message = bind(user32, "PeekMessageW", wintypes.BOOL, PMSG, HANDLE,
                        wintypes.UINT, wintypes.UINT, wintypes.UINT)
    translate_message = bind(user32, "TranslateMessage", wintypes.BOOL, PMSG)
    dispatch_message = bind(user32, "DispatchMessageW", LRESULT, PMSG)
    module_handle = bind(kernel32, "GetModuleHandleW", HANDLE, wintypes.LPCWSTR)

    WS_POPUP, WS_VISIBLE = 0x80000000, 0x10000000
    WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x00000080, 0x08000000
    SW_SHOWNOACTIVATE, PM_REMOVE, QS_ALLINPUT = 4, 0x0001, 0x04FF
    WM_DESTROY, WM_CLOSE, WM_QUIT = 0x0002, 0x0010, 0x0012
    WAIT_FAILED = 0xFFFFFFFF

    @WNDPROC
    def window_proc(hwnd, message, wparam, lparam):
        if message == WM_CLOSE:
            destroy_window(hwnd)
            return 0
        if message == WM_DESTROY:
            post_quit(0)
            return 0
        return def_window_proc(hwnd, message, wparam, lparam)

    instance = module_handle(None)
    class_name = "OrbifierHeadlessKeepAlive%x" % id(window_proc)
    window_class = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=window_proc,
                               hInstance=instance, lpszClassName=class_name)
    if not register_class(ctypes.byref(window_class)):
        return 1
    hwnd = None
    msg = MSG()
    try:
        hwnd = create_window(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, class_name, title,
                             WS_POPUP | WS_VISIBLE, -32000, -32000, 1, 1,
                             None, None, instance, None)
        if not hwnd:
            return 1
        show_window(hwnd, SW_SHOWNOACTIVATE)
        while True:
            while peek_message(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_QUIT:
                    return 0
                translate_message(ctypes.byref(msg))
                dispatch_message(ctypes.byref(msg))
            wait = next_wait()
            if wait is None:
                return 0
            timeout_ms = max(1, math.ceil(wait * 1000))
            if wait_for_input(0, None, False, timeout_ms, QS_ALLINPUT) == WAIT_FAILED:
                time.sleep(wait)
    finally:
        if hwnd and is_window(hwnd):
            destroy_window(hwnd)
            # Drop the WM_QUIT that WM_DESTROY just posted to this thread.
            peek_message(ctypes.byref(msg), None, WM_QUIT, WM_QUIT, PM_REMOVE)
        unregister_class(class_name, instance)


def main(argv=None):
    settings = parse_args(argv)
    next_wait = make_next_wait(settings)
    if sys.platform == "win32":
        return _run_window("Orbifier - " + settings["name"], next_wait)
    watch_pid = settings.get("watch_pid")
    if watch_pid is None:
        _set_linux_proc_name(settings["name"])
    prev_sigterm = None
    sigterm = getattr(signal, "SIGTERM", None)
    if sigterm is not None:
        try:
            prev_sigterm = signal.signal(sigterm, lambda _s, _f: (_ for _ in ()).throw(SystemExit(0)))
        except (OSError, ValueError):
            prev_sigterm = None
    try:
        while True:
            wait = next_wait()
            if wait is None:
                return 0
            time.sleep(wait)
    except (KeyboardInterrupt, SystemExit):
        return 0
    finally:
        if sigterm is not None and prev_sigterm is not None:
            try:
                signal.signal(sigterm, prev_sigterm)
            except (OSError, ValueError):
                pass
        _stop_pid(watch_pid)


if __name__ == "__main__":
    sys.exit(main())
'''

# Run the script's own code here, so the frozen --headless-timer path and the
# source-mode .pyw are one implementation.
import sys as _sys

_script: dict = {"__name__": "orbifier._headless_timer_impl"}
exec(compile(HEADLESS_TIMER_PYW_CODE, "<_orbifier_headless.pyw>", "exec"), _script)

DEFAULT_MINS = _script["DEFAULT_MINS"]
POLL_S = _script["POLL_S"]
parse_args = _script["parse_args"]
make_next_wait = _script["make_next_wait"]
read_control_state = _script["read_control_state"]
write_control_state = _script["write_control_state"]
_pid_alive = _script["_pid_alive"]
_set_linux_proc_name = _script["_set_linux_proc_name"]


def run_headless_timer(argv=None) -> int:
    """Run the keep-alive until it expires or is stopped; returns the exit code."""
    return _script["main"](argv)


if __name__ == "__main__":
    _sys.exit(run_headless_timer())
