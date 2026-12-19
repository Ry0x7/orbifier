"""Tests for orbifier.session_store persistent CLI quest registry."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from orbifier import config, session_store
from orbifier.quests import DONE, RUNNING, STOPPED
from orbifier.session_store import (
    ActiveQuestRecord,
    SessionStore,
    get_process_identity,
    is_pid_alive,
    is_process_match,
    stop_pid,
)


class FakeClock:
    def __init__(self, start: float = 1_700_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


def _make_store(tmp_path, alive_pids: set[int], stopped_calls: list, clock: FakeClock):
    return SessionStore(
        state_file=tmp_path / "cli_active.json",
        pid_checker=lambda pid: pid in alive_pids,
        pid_stopper=lambda pid, cf: (stopped_calls.append((pid, cf)), alive_pids.discard(pid)),
        clock=clock,
    )


def test_state_path_precedence(tmp_path, monkeypatch):
    custom = tmp_path / "custom_state.json"
    monkeypatch.setenv("ORBIFIER_STATE", str(custom))
    assert session_store.state_path() == custom

    monkeypatch.delenv("ORBIFIER_STATE", raising=False)
    local = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert session_store.state_path() == local / "Orbifier" / "cli_active.json"

    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    assert session_store.state_path() == tmp_path / "home" / ".orbifier" / "cli_active.json"


def test_is_pid_alive_real_process_and_invalid_pids():
    assert is_pid_alive(os.getpid()) is True
    assert is_pid_alive(0) is False
    assert is_pid_alive(-1) is False
    assert is_pid_alive(False) is False

    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait(timeout=10)
    assert is_pid_alive(proc.pid) is False


def test_active_quest_record_status_remaining_and_roundtrip():
    rec = ActiveQuestRecord(
        id=1,
        name="Alpha",
        exe_name="alpha.exe",
        exe_path="C:/Games/alpha.exe",
        pid=1234,
        started=1000.0,
        duration_s=900.0,
        auto_close=True,
        control_file="C:/ctrl/1.json",
        cleanup_root="C:/Games",
        cleanup_files=("C:/Games/helper.py",),
        cleanup_extra=("C:/Steam/appmanifest_1.acf",),
        kind="steam",
    )
    assert rec.remaining(1300.0) == 600.0
    assert rec.status(alive=True, now=1300.0) == RUNNING
    assert rec.remaining(2000.0) == 0.0
    assert rec.status(alive=True, now=2000.0) == DONE
    assert rec.status(alive=False, now=1300.0) == STOPPED

    restored = ActiveQuestRecord.from_dict(rec.to_dict())
    assert restored == rec


def test_record_remaining_time_delay_grace_and_legacy_default():
    rec = ActiveQuestRecord(
        id=2, name="Beta", exe_name="beta.exe", exe_path="C:/Games/beta.exe",
        pid=99, started=1000.0, duration_s=900.0, auto_close=True,
        control_file="C:/ctrl/2.json", remaining_time_delay_s=15.0,
    )
    # Quest countdown ends at 1900; remaining time is 15s later.
    assert rec.remaining(1900.0) == 0.0
    assert rec.effective_remaining(1900.0) == 15.0
    assert rec.status(alive=True, now=1900.0) == RUNNING
    assert rec.status(alive=True, now=1915.0) == DONE
    assert ActiveQuestRecord.from_dict(rec.to_dict()) == rec

    legacy = rec.to_dict()
    legacy.pop("remaining_time_delay_s")
    assert ActiveQuestRecord.from_dict(legacy).remaining_time_delay_s == 0.0

    legacy_key = rec.to_dict()
    legacy_key["self_destruct_delay_s"] = legacy_key.pop("remaining_time_delay_s")
    assert ActiveQuestRecord.from_dict(legacy_key).remaining_time_delay_s == 15.0


def test_register_list_active_and_dead_pruning_with_auto_clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUTO_CLEAN", True)
    clock = FakeClock()
    alive = {101, 202}
    stopped = []
    store = _make_store(tmp_path, alive, stopped, clock)

    root = tmp_path / "Win64"
    exe1 = root / "Game1" / "game1.exe"
    exe2 = root / "Game2" / "game2.exe"
    exe1.parent.mkdir(parents=True)
    exe2.parent.mkdir(parents=True)
    exe1.write_bytes(b"1")
    exe2.write_bytes(b"2")
    helper1 = exe1.parent / "_orbifier_helper.py"
    helper1.write_text("h", encoding="utf-8")

    cf1 = store.new_control_file("Game1")
    cf2 = store.new_control_file("Game2")
    r1 = store.register(
        name="Game One", exe_path=exe1, pid=101, duration_s=900.0,
        started=clock.now, auto_close=True, control_file=cf1,
        cleanup_root=root, cleanup_files=(helper1,),
    )
    r2 = store.register(
        name="Game Two", exe_path=exe2, pid=202, duration_s=600.0,
        started=clock.now, auto_close=False, control_file=cf2,
        cleanup_root=root,
    )
    assert (r1.id, r2.id) == (1, 2)
    assert json.loads(cf1.read_text(encoding="utf-8")) == {
        "duration_s": 900.0, "started": clock.now, "auto_close": True, "stop": False,
        "remaining_time_delay_s": 15.0,
    }

    # Simulate PID 101 dying externally; inspect without pruning first
    alive.remove(101)
    assert [r.id for r in store.list_active(prune=False)] == [2]
    assert len(store.load()) == 2
    assert exe1.exists() and cf1.exists()

    # Now prune with auto_clean_dead=True (via config.AUTO_CLEAN)
    active = store.list_active(prune=True)
    assert [r.id for r in active] == [2]
    assert len(store.load()) == 1
    assert not cf1.exists()
    assert not exe1.exists()
    assert not helper1.exists()
    assert not exe1.parent.exists()
    assert root.is_dir()  # cleanup_root preserved
    assert exe2.exists() and cf2.exists()


def test_dead_pruning_respects_keep_files_and_still_removes_control_file(tmp_path):
    clock = FakeClock()
    alive = {101}
    store = _make_store(tmp_path, alive, [], clock)

    exe = tmp_path / "out" / "game.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    cf = store.new_control_file("Game")
    store.register(
        name="Game", exe_path=exe, pid=101, duration_s=300.0,
        started=clock.now, auto_close=True, control_file=cf,
        cleanup_root=tmp_path / "out",
    )

    alive.clear()
    assert store.list_active(prune=True, auto_clean_dead=False) == []
    assert exe.exists()
    assert not cf.exists()


def test_shared_exe_folder_and_manifest_protection(tmp_path):
    clock = FakeClock()
    alive = {101, 102, 103}
    store = _make_store(tmp_path, alive, [], clock)

    folder = tmp_path / "shared"
    folder.mkdir()
    exe_shared = folder / "same.exe"
    exe_other = folder / "other.exe"
    helper = folder / "_orbifier_timer.py"
    manifest = tmp_path / "appmanifest_55.acf"
    exe_shared.write_bytes(b"s")
    exe_other.write_bytes(b"o")
    helper.write_text("h", encoding="utf-8")
    manifest.write_text("m", encoding="utf-8")

    r1 = store.register(
        name="Shared A", exe_path=exe_shared, pid=101, duration_s=300.0,
        started=clock.now, auto_close=True, control_file=store.new_control_file("a"),
        cleanup_root=tmp_path, cleanup_files=(helper,), cleanup_extra=(manifest,),
    )
    r2 = store.register(
        name="Shared B", exe_path=exe_shared, pid=102, duration_s=300.0,
        started=clock.now, auto_close=True, control_file=store.new_control_file("b"),
        cleanup_root=tmp_path, cleanup_files=(helper,), cleanup_extra=(manifest,),
    )
    r3 = store.register(
        name="Other", exe_path=exe_other, pid=103, duration_s=300.0,
        started=clock.now, auto_close=True, control_file=store.new_control_file("c"),
        cleanup_root=tmp_path, cleanup_files=(helper,),
    )

    # Stopping r1 keeps shared exe, helper, and manifest because r2/r3 are live
    store.stop(r1.id, clean_files=True)
    assert exe_shared.exists()
    assert helper.exists()
    assert manifest.exists()

    # Stopping r2 removes shared exe & manifest, but keeps helper while r3 is in folder
    store.stop(r2.id, clean_files=True)
    assert not exe_shared.exists()
    assert not manifest.exists()
    assert helper.exists()
    assert exe_other.exists()

    # Stopping r3 removes remaining exe, helper, and empty folder (keeping tmp_path)
    store.stop(r3.id, clean_files=True)
    assert not exe_other.exists()
    assert not helper.exists()
    assert not folder.exists()
    assert tmp_path.is_dir()


def test_update_timer_exact_delta_toggle_and_all(tmp_path):
    clock = FakeClock(1000.0)
    alive = {11, 22}
    store = _make_store(tmp_path, alive, [], clock)

    cf1 = store.new_control_file("Alpha")
    cf2 = store.new_control_file("Beta")
    r1 = store.register(
        name="Alpha Quest", exe_path=tmp_path / "alpha.exe", pid=11,
        duration_s=900.0, started=1000.0, auto_close=True, control_file=cf1,
    )
    r2 = store.register(
        name="Beta Quest", exe_path=tmp_path / "beta.exe", pid=22,
        duration_s=600.0, started=1000.0, auto_close=True, control_file=cf2,
    )

    # Advance 120s (r1 rem=780, r2 rem=480)
    clock.now = 1120.0

    # Set exact remaining minutes on ID 1
    updated = store.update_timer(r1.id, minutes=20)
    assert [r.id for r in updated] == [1]
    assert updated[0].remaining(clock.now) == pytest.approx(1200.0)
    assert json.loads(cf1.read_text(encoding="utf-8")) == {
        "duration_s": 1320.0, "started": 1000.0, "auto_close": True, "stop": False,
        "remaining_time_delay_s": 15.0,
    }

    # +5 minutes delta by substring match
    updated = store.update_timer("beta", delta_minutes=5)
    assert [r.id for r in updated] == [2]
    assert updated[0].remaining(clock.now) == pytest.approx(780.0)

    # Negative delta clamps remaining at 0.0
    updated = store.update_timer("beta.exe", delta_minutes=-99)
    assert updated[0].remaining(clock.now) == 0.0
    assert json.loads(cf2.read_text(encoding="utf-8"))["duration_s"] == pytest.approx(120.0)

    # Toggle auto_close off for all, then back on for ID 1
    all_updated = store.update_timer("all", auto_close=False)
    assert len(all_updated) == 2
    assert all(not r.auto_close for r in all_updated)
    assert json.loads(cf1.read_text(encoding="utf-8"))["auto_close"] is False
    assert json.loads(cf2.read_text(encoding="utf-8"))["auto_close"] is False

    store.update_timer("1", auto_close=True)
    reloaded = {r.id: r for r in store.load()}
    assert reloaded[1].auto_close is True
    assert reloaded[2].auto_close is False

    # Validation and missing targets
    with pytest.raises(ValueError):
        store.update_timer(1, minutes=0)
    with pytest.raises(ValueError):
        store.update_timer(1, minutes=5, delta_minutes=1)
    with pytest.raises(KeyError):
        store.update_timer("nonexistent", minutes=5)
    with pytest.raises(KeyError):
        store.update_timer(999, minutes=5)


def test_stop_single_and_stop_all_with_manifest_and_keep_files(tmp_path):
    clock = FakeClock()
    alive = {1, 2}
    stopped = []
    store = _make_store(tmp_path, alive, stopped, clock)

    exe1 = tmp_path / "a" / "a.exe"
    exe2 = tmp_path / "b" / "b.exe"
    manifest = tmp_path / "appmanifest_77.acf"
    exe1.parent.mkdir()
    exe2.parent.mkdir()
    exe1.write_bytes(b"a")
    exe2.write_bytes(b"b")
    manifest.write_text("acf", encoding="utf-8")
    cf1 = store.new_control_file("a")
    cf2 = store.new_control_file("b")

    store.register(
        name="A", exe_path=exe1, pid=1, duration_s=600.0, started=clock.now,
        auto_close=True, control_file=cf1, cleanup_root=tmp_path,
    )
    store.register(
        name="B", exe_path=exe2, pid=2, duration_s=600.0, started=clock.now,
        auto_close=True, control_file=cf2, cleanup_root=tmp_path,
        cleanup_extra=(manifest,), kind="steam",
    )

    # Stop A keeping files
    res = store.stop(1, clean_files=False)
    assert [r.id for r in res] == [1]
    assert stopped == [(1, cf1)]
    assert exe1.exists()
    assert not cf1.exists()

    # Stop all remaining (B) with cleanup
    res = store.stop("*", clean_files=True)
    assert [r.id for r in res] == [2]
    assert not exe2.exists()
    assert not manifest.exists()
    assert not cf2.exists()
    assert store.load() == []


def test_stop_pid_graceful_control_file_skips_force_kill(tmp_path, monkeypatch):
    cf = tmp_path / "ctrl.json"
    cf.write_text(json.dumps({
        "duration_s": 900.0, "started": 1000.0, "auto_close": True, "stop": False,
    }), encoding="utf-8")

    kill_calls = []
    monkeypatch.setattr(
        session_store,
        "_terminate_windows_process_tree",
        lambda *a, **kw: (kill_calls.append((a, kw)), True)[1],
    )
    monkeypatch.setattr(
        session_store.os,
        "kill",
        lambda pid, sig=0, *a, **kw: (
            kill_calls.append(((pid, sig, *a), kw)) if sig != 0 else None
        ),
    )
    # Alive check sees stop=True has been written and reports exited
    monkeypatch.setattr(session_store, "is_pid_alive", lambda pid: False)

    stop_pid(12345, control_file=cf)
    payload = json.loads(cf.read_text(encoding="utf-8"))
    assert payload["stop"] is True
    assert payload["duration_s"] == 900.0
    assert kill_calls == []


def test_pid_reuse_mismatch_blocks_alive_and_stop(tmp_path, monkeypatch):
    """A stale/reused PID belonging to another process is pruned and never killed."""
    my_pid = os.getpid()
    identity = get_process_identity(my_pid)
    assert identity is not None
    live_ct, live_img = identity
    if sys.platform == "win32":
        assert isinstance(live_ct, int) and live_ct > 0
        assert live_img

    kill_calls = []
    monkeypatch.setattr(
        session_store,
        "_terminate_windows_process_tree",
        lambda *a, **kw: (kill_calls.append((a, kw)), True)[1],
    )
    monkeypatch.setattr(
        session_store.os,
        "kill",
        lambda pid, sig=0, *a, **kw: (
            kill_calls.append(((pid, sig, *a), kw)) if sig != 0 else None
        ),
    )

    # 1. Wrong process creation time -> not a match and stop_pid refuses to kill
    if live_ct is not None:
        assert is_process_match(
            my_pid,
            expected_create_time=live_ct - 123456,
            expected_image=live_img,
        ) is False
        stop_pid(
            my_pid,
            expected_create_time=live_ct - 123456,
            expected_image=live_img,
        )
        assert kill_calls == []

    # 2. Stale record pointing to current process PID with an unrelated fake game exe
    store = SessionStore(state_file=tmp_path / "cli_active.json")
    stale = ActiveQuestRecord(
        id=1,
        name="Stale Quest",
        exe_name="fakegame.exe",
        exe_path=str(tmp_path / "fakegame.exe"),
        pid=my_pid,
        started=1000.0,
        duration_s=900.0,
        auto_close=True,
        control_file=str(tmp_path / "stale_ctrl.json"),
        process_create_time=(live_ct - 999999) if live_ct is not None else None,
        process_image=str(tmp_path / "fakegame.exe"),
    )
    store.save([stale])

    # Treated as dead and pruned (never mistaken for live, never stopped)
    assert store.list_active(prune=True, auto_clean_dead=False) == []
    assert store.load() == []

    # 3. Legacy v1 record (no process_create_time / process_image) with mismatched exe_path
    if sys.platform == "win32":
        legacy = ActiveQuestRecord(
            id=2,
            name="Legacy Stale",
            exe_name="unrelated_game.exe",
            exe_path=str(tmp_path / "unrelated_game.exe"),
            pid=my_pid,
            started=1000.0,
            duration_s=900.0,
            auto_close=True,
            control_file="",
        )
        assert store.is_record_alive(legacy) is False
        stop_pid(my_pid, expected_exe_path=legacy.exe_path)
        assert kill_calls == []


def test_real_process_identity_capture_and_stop(tmp_path):
    """Real registered process captures identity, matches while live, and stops cleanly."""
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        store = SessionStore(state_file=tmp_path / "cli_active.json")
        rec = store.register(
            name="Real Child",
            exe_path=tmp_path / "child.exe",
            pid=proc.pid,
            duration_s=600.0,
            auto_close=True,
        )
        if sys.platform == "win32":
            assert isinstance(rec.process_create_time, int) and rec.process_create_time > 0
            assert rec.process_image
        assert [r.id for r in store.list_active(prune=True)] == [rec.id]

        stopped = store.stop(rec.id, clean_files=False)
        assert [r.id for r in stopped] == [rec.id]
        proc.wait(timeout=10)
        assert store.list_active(prune=True) == []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_concurrent_subprocess_registrations_preserve_all_records(tmp_path):
    """Concurrent CLI processes writing the same registry lose zero updates."""
    state_file = tmp_path / "cli_active.json"
    worker_code = (
        "import os, sys; "
        "from pathlib import Path; "
        "from orbifier.session_store import SessionStore; "
        "store = SessionStore(state_file=Path(sys.argv[1]), pid_checker=lambda p: True); "
        "rec = store.register(name=f'Quest-{sys.argv[2]}', "
        "exe_path=Path(sys.argv[3]), pid=int(sys.argv[4]), duration_s=900.0); "
        "print(rec.id)"
    )
    count = 6
    procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                worker_code,
                str(state_file),
                str(i),
                str(tmp_path / f"game{i}.exe"),
                str(50000 + i),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for i in range(count)
    ]

    assigned_ids = []
    for proc in procs:
        out, err = proc.communicate(timeout=20)
        assert proc.returncode == 0, f"Worker failed: {err}"
        assigned_ids.append(int(out.strip()))

    assert sorted(assigned_ids) == list(range(1, count + 1))

    store = SessionStore(state_file=state_file, pid_checker=lambda p: True)
    saved = store.load()
    assert len(saved) == count
    assert sorted(r.id for r in saved) == list(range(1, count + 1))
    assert sorted(r.name for r in saved) == [f"Quest-{i}" for i in range(count)]
