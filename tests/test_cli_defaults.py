from types import SimpleNamespace

from orbifier import config, faker, main, ui
from orbifier.errors import DatabaseLoadError


class FakePopen:
    def __init__(self, args, **kwargs):
        self.args = args

    def poll(self):
        return None


def _game(monkeypatch):
    monkeypatch.setattr(faker.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(faker, "loading_animation", lambda *a, **k: None)
    monkeypatch.setattr(faker, "print_color", lambda *a, **k: None)
    return faker.GameFaker()


def test_launch_auto_close_uses_config(tmp_path, monkeypatch):
    exe = tmp_path / "Game.exe"
    exe.write_bytes(b"x")
    monkeypatch.setattr(config, "AUTO_CLOSE", False)
    proc = _game(monkeypatch).launch_executable(exe)
    assert proc.args[proc.args.index("--auto-close") + 1] == "0"


def test_menu_lists_the_quest_board(capsys):
    ui.print_menu()
    output = capsys.readouterr().out
    assert "Quest Board" in output
    assert "Game Database" in output
    assert "Manual EXE" in output
    assert "Steam Quest" in output
    assert "6." in output


def test_main_dispatches_quest_board(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "_run_update_check", lambda: None)
    monkeypatch.setattr(main, "print_banner", lambda: None)
    monkeypatch.setattr(main, "DiscordGamesDB",
                        lambda: SimpleNamespace(source="Test", games=[]))
    monkeypatch.setattr(main, "GameFaker", lambda: object())
    monkeypatch.setattr(main, "quest_board_mode",
                        lambda db, fake, tracker: calls.append(("board", tracker)))
    monkeypatch.setattr(main.os, "system", lambda *a: None)
    monkeypatch.setattr(main.time, "sleep", lambda *a: None)
    answers = iter(["2", "6"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))

    main.main()

    assert calls[0][0] == "board"
    assert calls[0][1] is not None


def test_main_still_opens_the_board_when_the_database_fails(monkeypatch):
    calls = []

    class OfflineDatabase:
        def __init__(self):
            raise DatabaseLoadError("database request failed")

    monkeypatch.setattr(main, "_run_update_check", lambda: None)
    monkeypatch.setattr(main, "print_banner", lambda: None)
    monkeypatch.setattr(main, "DiscordGamesDB", OfflineDatabase)
    monkeypatch.setattr(main, "GameFaker", lambda: object())
    monkeypatch.setattr(main, "quest_board_mode",
                        lambda db, fake, tracker: calls.append(db))
    monkeypatch.setattr(main.os, "system", lambda *a: None)
    monkeypatch.setattr(main.time, "sleep", lambda *a: None)
    answers = iter(["2", "6"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))

    main.main()

    assert calls == [None]


class CleanProc:
    def __init__(self):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def test_main_cleans_board_launches_on_exit(tmp_path, monkeypatch, capsys):
    exe = tmp_path / "game.exe"
    exe.write_bytes(b"x")
    proc = CleanProc()

    def board(db, fake, tracker):
        tracker.add("game.exe", proc, exe, cleanup_root=tmp_path)

    monkeypatch.setattr(main, "_run_update_check", lambda: None)
    monkeypatch.setattr(main, "print_banner", lambda: None)
    monkeypatch.setattr(main, "DiscordGamesDB",
                        lambda: SimpleNamespace(source="Test", games=[]))
    monkeypatch.setattr(main, "GameFaker", lambda: object())
    monkeypatch.setattr(main, "quest_board_mode", board)
    monkeypatch.setattr(main.os, "system", lambda *a: None)
    monkeypatch.setattr(main.time, "sleep", lambda *a: None)
    answers = iter(["2", "6"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))

    main.main()

    assert proc.terminated
    assert not exe.exists()
    assert "Stopped 1 active quest; files removed." in capsys.readouterr().out


def test_session_cleanup_keeps_files_when_auto_clean_is_off(tmp_path, monkeypatch, capsys):
    exe = tmp_path / "game.exe"
    exe.write_bytes(b"x")
    proc = CleanProc()
    tracker = main.QuestTracker(60)
    tracker.add("game.exe", proc, exe, cleanup_root=tmp_path)
    monkeypatch.setattr(config, "AUTO_CLEAN", False)

    main._cleanup_session_quests(tracker)

    assert proc.terminated
    assert exe.exists()
    assert "files kept (AUTO_CLEAN is off)" in capsys.readouterr().out


def test_session_cleanup_leaves_quests_alone_when_close_on_exit_is_off(
    tmp_path, monkeypatch, capsys
):
    exe = tmp_path / "game.exe"
    exe.write_bytes(b"x")
    proc = CleanProc()
    tracker = main.QuestTracker(60)
    tracker.add("game.exe", proc, exe, cleanup_root=tmp_path)
    monkeypatch.setattr(config, "CLOSE_QUESTS_ON_EXIT", False)

    main._cleanup_session_quests(tracker)

    assert not proc.terminated
    assert exe.exists()
    assert "left running (CLOSE_QUESTS_ON_EXIT is off)" in capsys.readouterr().out


def test_update_check_can_be_disabled(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "auto_update", lambda: calls.append(1))
    monkeypatch.setattr(config, "CHECK_UPDATES", False)
    main._run_update_check()
    assert calls == []
    monkeypatch.setattr(config, "CHECK_UPDATES", True)
    main._run_update_check()
    assert calls == [1]
