"""Tests for the streamlined interactive CLI and its defaults."""

from types import SimpleNamespace

from orbifier import config, faker, main, ui, user_settings
from orbifier.errors import DatabaseLoadError
from orbifier.session_store import SessionStore


class FakePopen:
    def __init__(self, args, **kwargs):
        self.args = args
        self.pid = 4242

    def poll(self):
        return None


def _game(monkeypatch):
    monkeypatch.setattr(faker.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(faker, "loading_animation", lambda *a, **k: None)
    monkeypatch.setattr(faker, "print_color", lambda *a, **k: None)
    return faker.GameFaker()


def _isolated_store(tmp_path):
    return SessionStore(
        state_file=tmp_path / "cli_active.json",
        pid_checker=lambda pid: True,
        pid_stopper=lambda pid, cf=None: None,
    )


def test_launch_auto_close_uses_config(tmp_path, monkeypatch):
    exe = tmp_path / "Game.exe"
    exe.write_bytes(b"x")
    launched = []

    class RecordingPopen(FakePopen):
        def __init__(self, args, **kwargs):
            super().__init__(args, **kwargs)
            launched.append(self)

    monkeypatch.setattr(config, "AUTO_CLOSE", False)
    monkeypatch.setattr(faker.subprocess, "Popen", RecordingPopen)
    monkeypatch.setattr(faker, "loading_animation", lambda *a, **k: None)
    monkeypatch.setattr(faker, "print_color", lambda *a, **k: None)
    proc = faker.GameFaker().launch_executable(exe, grace_s=0)
    assert proc is not None
    timer_proc = next(p for p in launched if "--auto-close" in p.args)
    assert timer_proc.args[timer_proc.args.index("--auto-close") + 1] == "0"


def test_menu_lists_the_quest_board(capsys):
    ui.print_menu()
    output = capsys.readouterr().out
    assert "Quest Board" in output
    assert "Game Database" in output
    assert "Manual EXE" in output
    assert "Steam Quest" in output
    assert "6." in output


def test_main_uses_headless_faker_and_lazy_db(tmp_path, monkeypatch):
    """Startup must not fetch the game DB until a DB-using option is chosen."""
    db_calls = []
    faker_kwargs = []
    board_calls = []

    monkeypatch.setattr(main, "_run_update_check", lambda **kw: None)
    monkeypatch.setattr(
        main,
        "DiscordGamesDB",
        lambda **kw: db_calls.append(kw) or SimpleNamespace(source="Cache", games=[]),
    )
    monkeypatch.setattr(
        main,
        "GameFaker",
        lambda **kw: faker_kwargs.append(kw) or object(),
    )
    monkeypatch.setattr(
        main,
        "quest_board_mode",
        lambda db, fake, tracker, **kw: board_calls.append((db, tracker, kw.get("session_store"))),
    )

    # Exit immediately -> DB is never loaded.
    answers = iter(["x"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    main.main(session_store=_isolated_store(tmp_path))
    assert db_calls == []
    assert faker_kwargs == [{"headless": True}]

    # Enter Quest Board ("1" or "q") -> DB loads lazily with cache enabled.
    answers = iter(["q", "0"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    main.main(session_store=_isolated_store(tmp_path))
    assert len(db_calls) == 1
    assert db_calls[0].get("use_cache") is True
    assert len(board_calls) == 1
    assert board_calls[0][1] is not None
    assert board_calls[0][2] is not None


def test_main_still_opens_the_board_when_the_database_fails(tmp_path, monkeypatch):
    calls = []

    class OfflineDatabase:
        def __init__(self, **kw):
            raise DatabaseLoadError("database request failed")

    monkeypatch.setattr(main, "_run_update_check", lambda **kw: None)
    monkeypatch.setattr(main, "DiscordGamesDB", OfflineDatabase)
    monkeypatch.setattr(main, "GameFaker", lambda **kw: object())
    monkeypatch.setattr(
        main,
        "quest_board_mode",
        lambda db, fake, tracker, **kw: calls.append(db),
    )
    answers = iter(["1", "x"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))

    main.main(session_store=_isolated_store(tmp_path))

    assert calls == [None]


class CleanProc:
    def __init__(self, pid=7777):
        self.pid = pid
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

    def board(db, fake, tracker, **kw):
        tracker.add("game.exe", proc, exe, cleanup_root=tmp_path)

    monkeypatch.setattr(main, "_run_update_check", lambda **kw: None)
    monkeypatch.setattr(
        main,
        "DiscordGamesDB",
        lambda **kw: SimpleNamespace(source="Test", games=[]),
    )
    monkeypatch.setattr(main, "GameFaker", lambda **kw: object())
    monkeypatch.setattr(main, "quest_board_mode", board)
    answers = iter(["1", "x"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))

    main.main(session_store=_isolated_store(tmp_path))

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
    main._run_update_check(async_mode=False)
    assert calls == []
    monkeypatch.setattr(config, "CHECK_UPDATES", True)
    main._run_update_check(async_mode=False)
    assert calls == [1]


def test_interactive_active_quests_live_timer_edit_and_stop(tmp_path, monkeypatch, capsys):
    stopped_pids = []
    alive = {1111}
    now = 1000.0
    store = SessionStore(
        state_file=tmp_path / "cli_active.json",
        pid_checker=lambda pid: pid in alive,
        pid_stopper=lambda pid, cf=None: (stopped_pids.append(pid), alive.discard(pid)),
        clock=lambda: now,
    )
    exe = tmp_path / "Hero.exe"
    exe.write_bytes(b"x")
    store.register(
        name="Hero",
        exe_path=exe,
        pid=1111,
        duration_s=900.0,
        started=now,
        auto_close=True,
        cleanup_root=tmp_path,
    )
    tracker = main.QuestTracker(900)
    answers = iter(["t 1 +5", "t 1 off", "x 1", "b"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))

    main._active_quests_mode(store, tracker)

    out = capsys.readouterr().out
    assert "Hero" in out
    assert "auto-close OFF" in out
    assert "Stopped: #1 Hero" in out
    assert stopped_pids == [1111]
    assert store.list_active() == []


def test_interactive_settings_mode_saves_and_resets(tmp_path, monkeypatch, capsys):
    settings_file = tmp_path / "settings.json"
    monkeypatch.setenv("ORBIFIER_SETTINGS", str(settings_file))
    answers = iter(["set minutes 12", "set auto-close off", "reset", "b"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    base_mins = config.QUEST_MINUTES
    base_ac = config.AUTO_CLOSE

    try:
        main._settings_mode()
    finally:
        config.reset_overrides()

    out = capsys.readouterr().out
    assert "QUEST_MINUTES = 12.0" in out
    assert "AUTO_CLOSE = False" in out
    assert "Settings reset to defaults." in out
    assert config.QUEST_MINUTES == base_mins
    assert config.AUTO_CLOSE == base_ac
    assert not settings_file.exists()
