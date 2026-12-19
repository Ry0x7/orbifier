"""Tests for the headless Win32 keep-alive timer and headless GameFaker path."""
import ast
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from orbifier import faker, headless_timer
from orbifier.headless_timer import (
    HEADLESS_TIMER_PYW_CODE,
    make_next_wait,
    parse_args,
    read_control_state,
    write_control_state,
)


def _imports_tkinter(source: str) -> bool:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] == "tkinter" for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.module.split(".")[0] == "tkinter":
                return True
    return False


def _descendant_pids(root_pid: int) -> set[int]:
    """Return *root_pid* plus any descendant PIDs (handles venv launcher shims)."""
    pids = {root_pid}
    if sys.platform != "win32":
        return pids

    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap in (0, -1, ctypes.c_void_p(-1).value):
        return pids
    children: dict[int, list[int]] = {}
    try:
        entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                children.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)

    queue = [root_pid]
    while queue:
        parent = queue.pop()
        for child in children.get(parent, ()):
            if child not in pids:
                pids.add(child)
                queue.append(child)
    return pids


def _find_visible_windows(root_pid: int) -> list[dict]:
    """Enumerate visible top-level windows owned by *root_pid* or its children."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    GWL_EXSTYLE = -20
    pids = _descendant_pids(root_pid)
    windows: list[dict] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, title, 256)
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            windows.append({
                "hwnd": int(hwnd),
                "pid": pid.value,
                "title": title.value,
                "rect": (rect.left, rect.top, rect.right, rect.bottom),
                "exstyle": exstyle,
            })
        return True

    user32.EnumWindows(callback, 0)
    return windows


def _wait_for_visible_window(proc: subprocess.Popen, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"headless process exited early with code {proc.returncode}")
        windows = _find_visible_windows(proc.pid)
        if windows:
            return windows[0]
        time.sleep(0.02)
    pytest.fail(f"no visible top-level HWND appeared for PID {proc.pid} within {timeout}s")


def _cleanup_proc(proc: subprocess.Popen, control_file: Path | None = None) -> None:
    if proc.poll() is not None:
        return
    if control_file is not None:
        try:
            write_control_state(
                control_file, duration_s=1.0, started=time.time(), auto_close=True, stop=True
            )
            proc.wait(timeout=3)
            return
        except Exception:
            pass
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


# ── Module hygiene & CLI parsing ─────────────────────────────────────────────

def test_no_tkinter_imports_in_headless_or_faker():
    assert not _imports_tkinter(HEADLESS_TIMER_PYW_CODE)
    assert not _imports_tkinter(Path(headless_timer.__file__).read_text(encoding="utf-8"))
    assert not _imports_tkinter(Path(faker.__file__).read_text(encoding="utf-8"))


def test_parse_args_flags_and_name_fallback(monkeypatch):
    parsed = parse_args([
        "--name", "Valorant",
        "--minutes", "2.5",
        "--started", "1234.5",
        "--auto-close", "false",
        "--control-file", "state.json",
    ])
    assert parsed["name"] == "Valorant"
    assert parsed["duration_s"] == 150.0
    assert parsed["started"] == 1234.5
    assert parsed["auto_close"] is False
    assert parsed["control_file"] == "state.json"

    parsed_dur = parse_args(["--name", "Apex", "--duration", "42.5", "--auto-close", "1"])
    assert parsed_dur["duration_s"] == 42.5
    assert parsed_dur["auto_close"] is True

    monkeypatch.setattr(sys, "argv", ["E:/Games/FakeGame.exe"])
    assert parse_args([])["name"] == "FakeGame"

    monkeypatch.setattr(sys, "argv", ["_orbifier_headless.pyw"])
    monkeypatch.setattr(sys, "executable", "C:/Python/pythonw.exe")
    fallback = parse_args([])
    assert fallback["name"] == "Game"
    assert fallback["duration_s"] == 15 * 60.0


# ── Control file protocol ────────────────────────────────────────────────────

def test_control_file_round_trip_and_atomic_overwrite(tmp_path):
    ctrl = tmp_path / "nested" / "control.json"
    written = write_control_state(
        ctrl, duration_s=900, started=1000.5, auto_close=True, stop=False
    )
    assert written == ctrl
    assert read_control_state(ctrl) == {
        "duration_s": 900.0,
        "started": 1000.5,
        "auto_close": True,
        "stop": False,
        "remaining_time_delay_s": 0.0,
    }

    write_control_state(ctrl, duration_s=1200.25, started=1000.5, auto_close=False, stop=True)
    assert read_control_state(ctrl) == {
        "duration_s": 1200.25,
        "started": 1000.5,
        "auto_close": False,
        "stop": True,
        "remaining_time_delay_s": 0.0,
    }
    assert list(ctrl.parent.glob("*.tmp")) == []


def test_control_file_handles_missing_and_corrupt_files(tmp_path):
    missing = tmp_path / "missing.json"
    assert read_control_state(missing) is None

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{truncated", encoding="utf-8")
    assert read_control_state(corrupt) is None

    non_dict = tmp_path / "list.json"
    non_dict.write_text("[1, 2, 3]", encoding="utf-8")
    assert read_control_state(non_dict) is None

    partial = tmp_path / "partial.json"
    partial.write_text('{"duration_s": "bad", "stop": true}', encoding="utf-8")
    assert read_control_state(partial) == {"stop": True}


def test_make_next_wait_reacts_to_control_file_changes(tmp_path):
    ctrl = tmp_path / "ctrl.json"
    now = time.time()
    next_wait = make_next_wait({
        "name": "Game",
        "duration_s": 60.0,
        "started": now,
        "auto_close": True,
        "control_file": str(ctrl),
    })

    wait = next_wait()
    assert wait is not None and 0 < wait <= headless_timer.POLL_S

    # Disable auto-close and set past deadline -> stays alive
    write_control_state(ctrl, duration_s=1.0, started=now - 100.0, auto_close=False, stop=False)
    assert next_wait() == headless_timer.POLL_S

    # Re-enable auto-close while past deadline -> exits immediately
    write_control_state(ctrl, duration_s=1.0, started=now - 100.0, auto_close=True, stop=False)
    assert next_wait() is None

    # Extending duration brings it back, then stop=True exits immediately
    write_control_state(ctrl, duration_s=300.0, started=now, auto_close=False, stop=False)
    assert next_wait() == headless_timer.POLL_S
    write_control_state(ctrl, duration_s=300.0, started=now, auto_close=False, stop=True)
    assert next_wait() is None


def test_remaining_time_delay_extends_headless_deadline(tmp_path):
    parsed = parse_args(["--duration", "60", "--remaining-time-delay", "15"])
    assert parsed["remaining_time_delay_s"] == 15.0

    ctrl = tmp_path / "ctrl.json"
    now = time.time()
    next_wait = make_next_wait({
        "name": "Game",
        "duration_s": 60.0,
        "started": now - 70.0,
        "auto_close": True,
        "control_file": str(ctrl),
        "remaining_time_delay_s": 0.0,
    })
    # Past the clean 60s countdown but inside the 15s remaining time delay.
    write_control_state(
        ctrl, duration_s=60.0, started=now - 70.0, auto_close=True,
        stop=False, remaining_time_delay_s=15.0,
    )
    wait = next_wait()
    assert wait is not None and 0 < wait <= headless_timer.POLL_S

    # Past countdown + delay -> exits.
    write_control_state(
        ctrl, duration_s=60.0, started=now - 90.0, auto_close=True,
        stop=False, remaining_time_delay_s=15.0,
    )
    assert next_wait() is None


# ── Real subprocess & Win32 HWND tests ───────────────────────────────────────

def test_headless_subprocess_live_control_and_hwnd(tmp_path):
    ctrl = tmp_path / "live-control.json"
    start_time = time.time()
    t0 = time.monotonic()
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "orbifier.headless_timer",
            "--name", "LiveTestGame",
            "--duration", "1.0",
            "--started", str(start_time),
            "--auto-close", "1",
            "--control-file", str(ctrl),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    try:
        if sys.platform == "win32":
            win = _wait_for_visible_window(proc, timeout=5.0)
            assert (time.monotonic() - t0) < 3.0
            assert win["title"] == "Orbifier - LiveTestGame"
            assert win["exstyle"] & 0x00000080  # WS_EX_TOOLWINDOW
            assert win["exstyle"] & 0x08000000  # WS_EX_NOACTIVATE
            left, top, right, bottom = win["rect"]
            assert left <= -10000 and top <= -10000
            assert (right - left) == 1 and (bottom - top) == 1
        else:
            time.sleep(0.2)
            assert proc.poll() is None

        # Extend duration past original 1.0s deadline -> stays alive
        write_control_state(
            ctrl, duration_s=5.0, started=start_time, auto_close=True, stop=False
        )
        time.sleep(1.25)
        assert proc.poll() is None

        # Disable auto_close with already-expired deadline -> stays alive
        write_control_state(
            ctrl, duration_s=0.1, started=start_time - 10.0, auto_close=False, stop=False
        )
        time.sleep(0.5)
        assert proc.poll() is None

        # Live stop=True -> exits cleanly within ~1s
        t_stop = time.monotonic()
        write_control_state(
            ctrl, duration_s=0.1, started=start_time - 10.0, auto_close=False, stop=True
        )
        rc = proc.wait(timeout=2.0)
        assert rc == 0
        assert (time.monotonic() - t_stop) < 1.5
    finally:
        _cleanup_proc(proc, ctrl)


def test_source_mode_headless_faker_runs_copied_exe_and_autoclose(tmp_path):
    if sys.platform == "win32" and faker._source_runtime_problem(require_tk=False) is not None:
        pytest.fail("headless source runtime should work on this Windows install")

    ctrl = tmp_path / "autoclose.json"
    instance = faker.GameFaker(headless=True)
    exe = instance.create_fake_game("FastQuest.exe", output_dir=tmp_path)
    assert exe is not None and exe.is_file()
    assert (tmp_path / faker.HEADLESS_TIMER_SCRIPT).is_file()
    assert not (tmp_path / faker.TIMER_SCRIPT).exists()

    if sys.platform == "win32":
        runtime_dir = faker._source_runtime_dir(tmp_path)
        assert runtime_dir.is_dir()
        assert not (runtime_dir / "_tkinter.pyd").exists()
        assert not (runtime_dir / faker.TCL_HELPER_DIR).exists()
        assert not list(runtime_dir.glob("tcl*.dll"))
        assert not list(runtime_dir.glob("tk*.dll"))
        assert not list(runtime_dir.glob("zlib*.dll"))

    proc = instance.launch_executable(
        exe, duration_s=1.0, auto_close=True, announce=False, control_file=ctrl,
        remaining_time_delay_s=0,
    )
    assert proc is not None
    try:
        if sys.platform == "win32":
            win = _wait_for_visible_window(proc, timeout=5.0)
            assert win["title"] == "Orbifier - FastQuest"
            assert win["exstyle"] & 0x00000080  # WS_EX_TOOLWINDOW
            assert win["rect"][0] <= -10000 and win["rect"][1] <= -10000

        # Auto-close exits cleanly right after duration elapses (no 2s GUI delay)
        rc = proc.wait(timeout=3.0)
        assert rc == 0 if sys.platform == "win32" else rc in (0, -15)
    finally:
        _cleanup_proc(proc, ctrl)

    # Clean up removes exe + _orbifier_headless.pyw + pyvenv.cfg + runtime dir
    res = instance.delete_fake_game("FastQuest.exe", output_dir=tmp_path)
    assert res["executable"][1] is True
    assert not exe.exists()
    assert not (tmp_path / faker.HEADLESS_TIMER_SCRIPT).exists()
    assert not (tmp_path / faker.PYVENV_CFG).exists()
    assert not faker._source_runtime_dir(tmp_path).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows WM_CLOSE check")
def test_headless_hwnd_closes_cleanly_on_wm_close(tmp_path):
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.PostMessageW.argtypes = [
        ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t
    ]
    user32.PostMessageW.restype = wintypes.BOOL
    WM_CLOSE = 0x0010

    proc = subprocess.Popen(
        [sys.executable, "-m", "orbifier.headless_timer", "--name", "CloseMe", "--duration", "30"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    try:
        win = _wait_for_visible_window(proc, timeout=5.0)
        assert user32.PostMessageW(win["hwnd"], WM_CLOSE, 0, 0)
        assert proc.wait(timeout=2.0) == 0
    finally:
        _cleanup_proc(proc)


# ── GameFaker headless source/frozen contracts & runtime upgrade ─────────────

class _LivePopen:
    returncode = None
    pid = 12345

    def __init__(self, args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    def poll(self):
        return None


def test_headless_source_faker_launch_args_env_and_announce(tmp_path, monkeypatch):
    source = tmp_path / "pythonw.exe"
    source.write_bytes(b"pythonw")
    out = tmp_path / "out"
    ctrl = tmp_path / "ctrl.json"

    anim_calls = []
    messages = []
    monkeypatch.setattr(faker.sys, "platform", "win32")
    monkeypatch.setattr(faker, "_is_frozen", lambda: False)
    monkeypatch.setattr(faker, "_find_source_exe", lambda: source)
    monkeypatch.setattr(faker, "_source_runtime_problem", lambda require_tk=True: None)
    monkeypatch.setattr(faker, "_source_runtime_files", lambda require_tk=True: [])
    monkeypatch.setattr(faker, "loading_animation", lambda *a, **k: anim_calls.append(a))
    monkeypatch.setattr(faker, "print_color", lambda text, *a, **k: messages.append(str(text)))
    monkeypatch.setattr(faker.subprocess, "Popen", _LivePopen)
    monkeypatch.delenv("TCL_LIBRARY", raising=False)
    monkeypatch.delenv("TK_LIBRARY", raising=False)

    instance = faker.GameFaker(headless=True)
    exe = instance.create_fake_game("Game.exe", output_dir=out)
    assert exe == out / "Game.exe"
    assert (out / faker.HEADLESS_TIMER_SCRIPT).read_text(encoding="utf-8") == HEADLESS_TIMER_PYW_CODE
    assert not (out / faker.TIMER_SCRIPT).exists()

    proc = instance.launch_executable(exe, duration_s=300, control_file=ctrl, grace_s=0)
    assert proc is not None
    assert anim_calls == []
    assert proc.args[0] == str(exe)
    assert proc.args[1] == str(out / faker.HEADLESS_TIMER_SCRIPT)
    assert proc.args[proc.args.index("--control-file") + 1] == str(ctrl)
    assert not any("Keep the timer window open or in the tray" in msg for msg in messages)

    if sys.platform == "win32":
        runtime_dir = faker._source_runtime_dir(out)
        env = proc.kwargs["env"]
        assert env["PATH"].split(os.pathsep)[0] == str(runtime_dir)
        assert env["PYTHONPATH"] == str(runtime_dir)
        assert "TCL_LIBRARY" not in env
        assert "TK_LIBRARY" not in env

    # Fresh instance discovers _orbifier_headless.pyw after restart
    helpers = faker.GameFaker().owned_helpers(out)
    assert (out / faker.HEADLESS_TIMER_SCRIPT).resolve() in helpers


def test_headless_frozen_faker_uses_headless_flag_and_control_file(tmp_path, monkeypatch):
    source = tmp_path / "orbifier-cli.exe"
    source.write_bytes(b"frozen")
    ctrl = tmp_path / "ctrl.json"
    anim_calls = []

    monkeypatch.setattr(faker, "_is_frozen", lambda: True)
    monkeypatch.setattr(faker, "_find_source_exe", lambda: source)
    monkeypatch.setattr(faker, "loading_animation", lambda *a, **k: anim_calls.append(a))
    monkeypatch.setattr(faker, "print_color", lambda *a, **k: None)
    monkeypatch.setattr(faker.subprocess, "Popen", _LivePopen)

    instance = faker.GameFaker(headless=True)
    exe = instance.create_fake_game("FrozenGame.exe", output_dir=tmp_path / "out")
    assert exe == tmp_path / "out" / "FrozenGame.exe"

    proc = instance.launch_executable(exe, duration_s=900, control_file=ctrl, grace_s=0)
    assert proc is not None
    assert anim_calls == []
    assert proc.args[0] == str(exe)
    assert proc.args[1] == "--headless-timer"
    assert "--timer-mode" not in proc.args
    assert proc.args[proc.args.index("--control-file") + 1] == str(ctrl)
    assert proc.kwargs["env"] is None


def test_headless_runtime_dir_upgrades_cleanly_for_gui_faker(tmp_path, monkeypatch):
    """A GUI fake in a folder prepared for headless adds Tk files without touching core DLLs."""
    source_root = tmp_path / "base"
    source_root.mkdir()
    core_files = []
    tk_files = []
    for name, payload, bucket in (
        ("python312.dll", b"python" * 16, core_files),
        ("python3.dll", b"py3" * 8, core_files),
        ("vcruntime140.dll", b"crt" * 8, core_files),
        ("_tkinter.pyd", b"tkinter" * 8, tk_files),
        ("tcl86t.dll", b"tcl" * 8, tk_files),
        ("tk86t.dll", b"tk" * 8, tk_files),
        ("zlib1.dll", b"zlib" * 8, tk_files),
    ):
        path = source_root / name
        path.write_bytes(payload)
        bucket.append(path)

    tcl_dir = source_root / "tcl8.6"
    tcl_dir.mkdir()
    (tcl_dir / "init.tcl").write_text("tcl", encoding="utf-8")
    tk_dir = source_root / "tk8.6"
    tk_dir.mkdir()
    (tk_dir / "tk.tcl").write_text("tk", encoding="utf-8")

    fake_exe_src = tmp_path / "pythonw.exe"
    fake_exe_src.write_bytes(b"pythonw")

    monkeypatch.setattr(faker.sys, "platform", "win32")
    monkeypatch.setattr(faker, "_is_frozen", lambda: False)
    monkeypatch.setattr(faker, "_find_source_exe", lambda: fake_exe_src)
    monkeypatch.setattr(
        faker,
        "_source_runtime_files",
        lambda require_tk=True: list(core_files + tk_files) if require_tk else list(core_files),
    )
    monkeypatch.setattr(faker, "_source_tcl_dirs", lambda: (tcl_dir, tk_dir))
    monkeypatch.setattr(faker, "_source_runtime_problem", lambda require_tk=True: None)

    out = tmp_path / "out"
    runtime_dir = faker._source_runtime_dir(out)

    # Step 1: Headless copy creates ONLY core DLLs + _orbifier_headless.pyw
    faker.GameFaker(headless=True).copy_exe_to(out / "CliGame.exe")
    assert faker._runtime_dir_ready(runtime_dir, require_tk=False) is True
    assert faker._runtime_dir_ready(runtime_dir, require_tk=True) is False
    for core in core_files:
        assert (runtime_dir / core.name).is_file()
    for tkf in tk_files:
        assert not (runtime_dir / tkf.name).exists()
    assert not (runtime_dir / faker.TCL_HELPER_DIR).exists()
    assert (out / faker.HEADLESS_TIMER_SCRIPT).is_file()
    assert not (out / faker.TIMER_SCRIPT).exists()

    # Step 2: GUI copy in the same folder upgrades runtime without rewriting core DLLs
    writes: list[Path] = []
    original_copy2 = faker.shutil.copy2

    def spy_copy2(src, dst, *args, **kwargs):
        writes.append(Path(dst))
        return original_copy2(src, dst, *args, **kwargs)

    monkeypatch.setattr(faker.shutil, "copy2", spy_copy2)

    faker.GameFaker(headless=False).copy_exe_to(out / "GuiGame.exe")
    assert faker._runtime_dir_ready(runtime_dir, require_tk=True) is True
    for core in core_files:
        assert (runtime_dir / core.name) not in writes
    for tkf in tk_files:
        assert (runtime_dir / tkf.name).is_file()
    assert (runtime_dir / faker.TCL_HELPER_DIR / "tcl8.6" / "init.tcl").is_file()
    assert (runtime_dir / faker.TCL_HELPER_DIR / "tk8.6" / "tk.tcl").is_file()
    assert (out / faker.TIMER_SCRIPT).is_file()
    assert (out / faker.HEADLESS_TIMER_SCRIPT).is_file()


def test_source_runtime_problem_headless_does_not_require_tk(tmp_path, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows source-runtime check")
    core = tmp_path / "python312.dll"
    core.write_bytes(b"py")
    monkeypatch.setattr(faker, "_source_runtime_files", lambda require_tk=True: [core])
    monkeypatch.setattr(faker, "_source_tcl_dirs", lambda: (None, None))

    assert faker._source_runtime_problem(require_tk=False) is None
    assert faker._source_runtime_problem(require_tk=True) is not None


def test_set_linux_proc_name_sets_prctl_argtypes_and_preserves_argv(monkeypatch):
    import ctypes

    calls = []

    class FakePrctl:
        argtypes = None
        restype = None

        def __call__(self, *args):
            calls.append(args)
            return 0

    fake_prctl = FakePrctl()

    class FakeLibc:
        prctl = fake_prctl

    monkeypatch.setattr(headless_timer._script["sys"], "platform", "linux")
    monkeypatch.setattr(ctypes, "CDLL", lambda name, use_errno=False: FakeLibc())
    original_argv0 = sys.argv[0]

    # Include NUL byte and multi-byte UTF-8 characters crossing the 15-byte limit
    headless_timer._set_linux_proc_name("Game\x00Nameééééééé")

    assert sys.argv[0] == original_argv0
    assert fake_prctl.argtypes == [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    assert fake_prctl.restype is ctypes.c_int
    assert len(calls) == 1
    option, name_bytes, a3, a4, a5 = calls[0]
    assert option == 15
    assert isinstance(name_bytes, bytes)
    assert b"\x00" not in name_bytes
    assert len(name_bytes) <= 15
    name_bytes.decode("utf-8")  # valid UTF-8, not truncated mid-codepoint
    assert (a3, a4, a5) == (0, 0, 0)


def test_headless_main_skips_proc_naming_when_watching_decoy(monkeypatch):
    named = []
    stopped = []
    monkeypatch.setattr(headless_timer._script["sys"], "platform", "linux")
    monkeypatch.setitem(headless_timer._script, "_set_linux_proc_name", lambda n: named.append(n))
    monkeypatch.setitem(headless_timer._script, "_pid_alive", lambda pid: False)
    monkeypatch.setitem(headless_timer._script, "_stop_pid", lambda pid: stopped.append(pid))

    rc = headless_timer.run_headless_timer(["--name", "DecoyGame", "--watch-pid", "5555"])
    assert rc == 0
    assert named == []
    assert stopped == [5555]
