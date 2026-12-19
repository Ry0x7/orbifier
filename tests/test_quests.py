"""Tests for quests.py – QuestTracker logic with a fake clock and fake processes."""
import json
import sys
from pathlib import Path

import pytest

from orbifier.quests import (
    QuestTracker, format_mmss, RUNNING, DONE, STOPPED,
)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeProc:
    def __init__(self):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 1

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def make_tracker(duration=900):
    clock = FakeClock()
    return QuestTracker(duration, clock=clock), clock


class TestFormatMmss:
    def test_full(self):
        assert format_mmss(900) == "15:00"

    def test_rounds_up_partial_seconds(self):
        assert format_mmss(59.2) == "01:00"

    def test_zero_and_negative(self):
        assert format_mmss(0) == "00:00"
        assert format_mmss(-5) == "00:00"


class TestQuestTracker:
    def test_remaining_counts_down(self):
        tracker, clock = make_tracker()
        q = tracker.add("Game.exe", FakeProc())
        assert tracker.remaining(q) == 900
        clock.now += 61
        assert tracker.remaining(q) == 839
        assert format_mmss(tracker.remaining(q)) == "13:59"

    def test_fraction_left(self):
        tracker, clock = make_tracker(100)
        q = tracker.add("Game.exe", FakeProc())
        assert tracker.fraction_left(q) == 1.0
        clock.now += 25
        assert tracker.fraction_left(q) == 0.75
        clock.now += 500
        assert tracker.fraction_left(q) == 0.0

    def test_status_running_then_done(self):
        tracker, clock = make_tracker(60)
        q = tracker.add("Game.exe", FakeProc())
        assert tracker.status(q) == RUNNING
        clock.now += 60
        assert tracker.status(q) == DONE
        assert tracker.remaining(q) == 0

    def test_remaining_time_delay_grace_after_countdown(self, tmp_path):
        # Countdown hits 00:00 at 60s, but auto-close remaining time is at 75s.
        tracker, clock = make_tracker(60)
        cf = tmp_path / "quest.json"
        q = tracker.add(
            "Game.exe", FakeProc(), duration_s=60, auto_close=True,
            control_file=cf, wall_started=5000.0, remaining_time_delay_s=15,
        )
        tracker.set_auto_close(q, True)  # syncs the control file
        assert json.loads(cf.read_text(encoding="utf-8"))["remaining_time_delay_s"] == 15.0
        clock.now += 60
        assert tracker.remaining(q) == 0
        assert tracker.effective_remaining(q) == 15.0
        assert tracker.status(q) == RUNNING
        clock.now += 15
        assert tracker.effective_remaining(q) == 0.0
        assert tracker.status(q) == DONE

    def test_remaining_time_delay_ignored_without_auto_close(self):
        tracker, clock = make_tracker(60)
        q = tracker.add(
            "Game.exe", FakeProc(), duration_s=60, auto_close=False,
            remaining_time_delay_s=15,
        )
        clock.now += 60
        assert tracker.status(q) == DONE

    def test_status_stopped_when_process_exits(self):
        tracker, _clock = make_tracker()
        proc = FakeProc()
        q = tracker.add("Game.exe", proc)
        proc.returncode = 0
        assert tracker.status(q) == STOPPED

    def test_stop_terminates_removes_and_deletes_exe(self, tmp_path):
        tracker, _clock = make_tracker()
        exe = tmp_path / "Game.exe"
        exe.write_bytes(b"x")
        proc = FakeProc()
        q = tracker.add("Game.exe", proc, exe)
        tracker.stop(q)
        assert proc.terminated
        assert tracker.quests == []
        assert not exe.exists()

    def test_stop_keeps_exe_shared_with_live_quest(self, tmp_path):
        tracker, _clock = make_tracker()
        exe = tmp_path / "Game.exe"
        exe.write_bytes(b"x")
        q1 = tracker.add("Game.exe", FakeProc(), exe)
        tracker.add("Game.exe", FakeProc(), exe)
        tracker.stop(q1)
        assert exe.exists()
        assert len(tracker.quests) == 1

    def test_stop_all(self):
        tracker, _clock = make_tracker()
        procs = [FakeProc(), FakeProc()]
        for i, p in enumerate(procs):
            tracker.add(f"Game{i}.exe", p)
        tracker.stop_all()
        assert tracker.quests == []
        assert all(p.terminated for p in procs)

    def test_ids_are_unique_and_get_works(self):
        tracker, _clock = make_tracker()
        a = tracker.add("A.exe", FakeProc())
        b = tracker.add("B.exe", FakeProc())
        assert a.qid != b.qid
        assert tracker.get(b.qid) is b
        assert tracker.get(999) is None

    def test_custom_duration(self):
        tracker, clock = make_tracker(900)
        q = tracker.add("Custom.exe", FakeProc(), duration_s=300)
        assert tracker.remaining(q) == 300
        clock.now += 100
        assert tracker.remaining(q) == 200

    def test_stop_cleans_empty_parent_directories(self, tmp_path):
        tracker, _clock = make_tracker()
        sub = tmp_path / "Win64" / "nested"
        sub.mkdir(parents=True)
        exe = sub / "Game.exe"
        exe.write_bytes(b"x")
        proc = FakeProc()
        q = tracker.add("Game.exe", proc, exe)
        tracker.stop(q)
        assert not exe.exists()
        assert not sub.exists()

    def test_stop_preserves_selected_output_directory(self, tmp_path):
        tracker, _clock = make_tracker()
        output = tmp_path / "chosen"
        exe = output / "Bin/game.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"placeholder")
        quest = tracker.add("Game", FakeProc(), exe, cleanup_root=output)
        tracker.stop(quest)
        assert output.is_dir()
        assert not exe.parent.exists()

    def test_cleanup_preserves_unowned_helper_files(self, tmp_path):
        tracker, _clock = make_tracker()
        exe = tmp_path / "game.exe"
        exe.write_bytes(b"placeholder")
        config = tmp_path / "pyvenv.cfg"
        config.write_text("existing environment")
        quest = tracker.add("Game", FakeProc(), exe, cleanup_root=tmp_path)
        tracker.stop(quest)
        assert config.read_text() == "existing environment"

    def test_owned_helpers_are_removed_after_last_quest_in_folder(self, tmp_path):
        tracker, _clock = make_tracker()
        helper = tmp_path / "_orbifier_timer.pyw"
        helper.write_text("owned helper")
        a, b = tmp_path / "a.exe", tmp_path / "b.exe"
        a.write_bytes(b"placeholder")
        b.write_bytes(b"placeholder")
        first = tracker.add("A", FakeProc(), a, cleanup_root=tmp_path,
                            cleanup_files=(helper,))
        second = tracker.add("B", FakeProc(), b, cleanup_root=tmp_path,
                             cleanup_files=(helper,))
        tracker.stop(first)
        assert helper.exists()
        tracker.stop(second)
        assert not helper.exists()
        assert tmp_path.exists()

    def test_owned_helper_directories_are_removed(self, tmp_path):
        tracker, _clock = make_tracker()
        helper_root = tmp_path / "_orbifier_tcl"
        tcl_dir = helper_root / "tcl8.6"
        tcl_dir.mkdir(parents=True)
        (tcl_dir / "init.tcl").write_text("tcl library")
        exe = tmp_path / "game.exe"
        exe.write_bytes(b"placeholder")
        quest = tracker.add("Game", FakeProc(), exe, cleanup_root=tmp_path,
                            cleanup_files=(helper_root, tcl_dir))
        tracker.stop(quest)
        assert not helper_root.exists()
        assert not exe.exists()

    def test_tilde_output_folder_is_preserved(self, tmp_path, monkeypatch):
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setenv("HOME", str(tmp_path))
        output = tmp_path / "selected"
        output.mkdir()
        exe = output / "game.exe"
        exe.write_bytes(b"placeholder")
        tracker, _clock = make_tracker()
        quest = tracker.add("Game", FakeProc(), exe, cleanup_root=Path("~/selected"))
        tracker.stop(quest)
        assert output.is_dir()

    def test_cleanup_removes_only_direct_helpers(self, tmp_path):
        tracker, _clock = make_tracker()
        sub = tmp_path / "Sub"
        sub.mkdir()
        exe = sub / "game.exe"
        exe.write_bytes(b"placeholder")
        direct = sub / "_orbifier_timer.pyw"
        direct.write_text("owned helper")
        outside = tmp_path / "_orbifier_timer.pyw"
        outside.write_text("other quest's helper")
        quest = tracker.add("Game", FakeProc(), exe, cleanup_root=tmp_path,
                            cleanup_files=(direct, outside))
        tracker.stop(quest)
        assert not direct.exists()
        assert outside.read_text() == "other quest's helper"

    def test_outer_quest_cleanup_preserves_nested_live_quest_helpers(self, tmp_path):
        tracker, _clock = make_tracker()
        outer_exe = tmp_path / "game.exe"
        outer_exe.write_bytes(b"placeholder")
        outer_helper = tmp_path / "_orbifier_timer.pyw"
        outer_helper.write_text("outer helper")

        nested_dir = tmp_path / "Sub"
        nested_dir.mkdir()
        nested_exe = nested_dir / "nested.exe"
        nested_exe.write_bytes(b"placeholder")
        nested_helper = nested_dir / "_orbifier_timer.pyw"
        nested_helper.write_text("nested helper")

        outer = tracker.add("Outer", FakeProc(), outer_exe, cleanup_root=tmp_path,
                            cleanup_files=(outer_helper,))
        nested = tracker.add("Nested", FakeProc(), nested_exe, cleanup_root=tmp_path,
                             cleanup_files=(nested_helper,))

        tracker.stop(outer)
        assert not outer_helper.exists()
        assert nested_helper.read_text() == "nested helper"
        assert nested_exe.exists()
        assert nested in tracker.quests

    def test_shared_runtime_directory_is_removed_after_last_quest(self, tmp_path):
        tracker, _clock = make_tracker()
        exe = tmp_path / "game.exe"
        exe.write_bytes(b"placeholder")
        runtime_dir = tmp_path / "_orbifier_runtime_{}{}".format(
            sys.version_info.major, sys.version_info.minor)
        runtime_dir.mkdir()
        (runtime_dir / "python3.dll").write_bytes(b"runtime")
        (runtime_dir / ".orbifier-runtime").write_text("orbifier runtime")
        quest = tracker.add("Game", FakeProc(), exe, cleanup_root=tmp_path,
                            cleanup_files=(runtime_dir,))
        tracker.stop(quest)
        assert not runtime_dir.exists()
        assert not exe.exists()

    def test_stop_removes_registered_extra_paths(self, tmp_path):
        tracker, _clock = make_tracker()
        exe = tmp_path / "game.exe"
        exe.write_bytes(b"x")
        manifest = tmp_path / "steamapps" / "appmanifest_123.acf"
        manifest.parent.mkdir()
        manifest.write_text("manifest")
        quest = tracker.add("Game", FakeProc(), exe, cleanup_root=tmp_path,
                            cleanup_extra=(manifest,))
        tracker.stop(quest)
        assert not exe.exists()
        assert not manifest.exists()

    def test_stop_without_clean_stops_process_and_keeps_files(self, tmp_path):
        tracker, _clock = make_tracker()
        exe = tmp_path / "game.exe"
        exe.write_bytes(b"x")
        helper = tmp_path / "helper.pyw"
        helper.write_text("x")
        manifest = tmp_path / "appmanifest_1.acf"
        manifest.write_text("x")
        proc = FakeProc()
        quest = tracker.add("Game", proc, exe, cleanup_root=tmp_path,
                            cleanup_files=(helper,), cleanup_extra=(manifest,))
        tracker.stop(quest, clean_files=False)
        assert proc.terminated
        assert tracker.quests == []
        assert exe.exists()
        assert helper.exists()
        assert manifest.exists()

    def test_stop_all_without_clean_keeps_each_exe(self, tmp_path):
        tracker, _clock = make_tracker()
        exes = []
        for i in range(2):
            exe = tmp_path / f"game{i}.exe"
            exe.write_bytes(b"x")
            tracker.add(f"Game{i}", FakeProc(), exe)
            exes.append(exe)
        tracker.stop_all(clean_files=False)
        assert tracker.quests == []
        assert all(exe.exists() for exe in exes)

    def test_set_remaining_extend_and_auto_close_sync_control_file(self, tmp_path):
        tracker, clock = make_tracker(900)
        cf = tmp_path / "quest.json"
        q = tracker.add(
            "Game.exe", FakeProc(), control_file=cf, wall_started=5000.0, auto_close=True,
        )
        assert q.control_file == cf
        assert q.wall_started == 5000.0

        # After 200s elapsed, set remaining to exact 10m (600s) and turn auto_close off
        clock.now += 200
        tracker.set_remaining(q, 10, auto_close=False)
        assert tracker.remaining(q) == 600.0
        assert q.duration == 800.0
        assert q.auto_close is False
        assert json.loads(cf.read_text(encoding="utf-8")) == {
            "duration_s": 800.0, "started": 5000.0, "auto_close": False, "stop": False,
            "remaining_time_delay_s": 0.0,
        }

        # Extend by +5m -> remaining 900s
        tracker.extend(q, 5)
        assert tracker.remaining(q) == 900.0
        assert json.loads(cf.read_text(encoding="utf-8"))["duration_s"] == 1100.0

        # Toggle auto_close back on
        tracker.set_auto_close(q, True)
        assert q.auto_close is True
        assert json.loads(cf.read_text(encoding="utf-8"))["auto_close"] is True

        # Negative extend clamps remaining to 0.0 -> status becomes DONE
        tracker.extend(q, -20)
        assert tracker.remaining(q) == 0.0
        assert tracker.status(q) == DONE
        assert json.loads(cf.read_text(encoding="utf-8"))["duration_s"] == 200.0

        with pytest.raises(ValueError):
            tracker.set_remaining(q, 0)
        with pytest.raises(ValueError):
            tracker.set_remaining(q, -5)

    def test_cleanup_writes_stop_before_stopper_and_unlinks_control_file(self, tmp_path):
        clock = FakeClock()
        cf = tmp_path / "quest.json"
        exe = tmp_path / "game.exe"
        exe.write_bytes(b"x")
        seen_before_stop = []

        def fake_stopper(proc):
            seen_before_stop.append(json.loads(cf.read_text(encoding="utf-8")))
            proc.terminate()

        tracker = QuestTracker(600, clock=clock, stopper=fake_stopper)
        q = tracker.add(
            "game.exe", FakeProc(), exe, control_file=cf, wall_started=2000.0,
        )
        # Even with clean_files=False, internal control_file is signaled and deleted
        tracker.stop(q, clean_files=False)
        assert seen_before_stop == [{
            "duration_s": 600.0, "started": 2000.0, "auto_close": True, "stop": True,
            "remaining_time_delay_s": 0.0,
        }]
        assert not cf.exists()
        assert exe.exists()


class TestStopProcessNonWindows:
    def test_stop_process_terminates_without_taskkill_on_linux(self, monkeypatch):
        from orbifier import quests

        monkeypatch.setattr(quests.sys, "platform", "linux")
        events = []

        class Proc:
            pid = 999999

            def poll(self):
                return None

            def terminate(self):
                events.append("terminate")

            def wait(self, timeout=None):
                events.append(("wait", timeout))
                return 0

            def kill(self):
                events.append("kill")

        monkeypatch.setattr(
            quests.subprocess,
            "run",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("taskkill must not run on Linux")),
        )
        quests.stop_process(Proc(), kill_after=0.5)
        assert events == ["terminate", ("wait", 0.5)]

    def test_stop_process_falls_back_to_kill_on_wait_timeout(self, monkeypatch):
        from orbifier import quests

        monkeypatch.setattr(quests.sys, "platform", "linux")
        events = []

        class Proc:
            pid = 999999

            def poll(self):
                return None

            def terminate(self):
                events.append("terminate")

            def wait(self, timeout=None):
                events.append(("wait", timeout))
                if "kill" not in events:
                    raise TimeoutError("still alive")
                return -9

            def kill(self):
                events.append("kill")

        quests.stop_process(Proc(), kill_after=0.2)
        assert events == ["terminate", ("wait", 0.2), "kill", ("wait", 0.2)]
