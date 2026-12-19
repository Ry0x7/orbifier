"""Comprehensive tests for the full subcommand CLI (orbifier/cli.py)."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

import pytest

from orbifier import cache, cli, config, faker, main
from orbifier.discord_db import DiscordGamesDB
from orbifier.headless_timer import read_control_state
from orbifier.quest_board import QuestBoard, QuestInfo, RegionAvailability
from orbifier.session_store import SessionStore, is_pid_alive

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
KNOWN = frozenset({"DE", "US"})


class FakeDB:
    def __init__(self, games=None, source="Cache"):
        self.source = source
        self.games = games if games is not None else [
            {
                "id": "111",
                "name": "Valorant",
                "aliases": ["Val"],
                "executables": [{"os": "win32", "name": "VALORANT-Win64-Shipping.exe"}],
            },
            {
                "id": "222",
                "name": "Hollow Knight",
                "aliases": ["HK"],
                "executables": [{"os": "win32", "name": "hollow_knight.exe"}],
            },
        ]

    def search_games(self, query):
        q = query.lower()
        return [g for g in self.games if q in g["name"].lower() or any(q in a.lower() for a in g.get("aliases", []))]

    def get_game_by_app_id(self, app_id):
        for g in self.games:
            if str(g["id"]) == str(app_id):
                return g
        return None

    def get_game_by_steam_app_id(self, steam_app_id):
        return None

    def get_win32_executable(self, game):
        for exe in game.get("executables", []):
            if exe.get("os") == "win32":
                return exe["name"]
        return None


def _make_quest(name, app_id, *, steam_app_id="", include=("US",), target_seconds=900, tasks=("PLAY_ON_DESKTOP",)):
    return QuestInfo(
        quest_ids=(app_id,),
        name=name,
        app_name=name,
        app_id=app_id,
        reward="500 Orbs",
        tasks=frozenset(tasks),
        starts_at=None,
        expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
        availability=RegionAvailability(False, frozenset(include), KNOWN),
        steam_app_id=steam_app_id,
        target_seconds=target_seconds,
    )


class FakePopen:
    _next_pid = 50000

    def __init__(self, args, **kwargs):
        FakePopen._next_pid += 1
        self.pid = FakePopen._next_pid
        self.args = list(args)
        self.returncode = None

    def poll(self):
        return self.returncode


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Isolate settings, session state, cache, and fake process spawning."""
    monkeypatch.setenv("ORBIFIER_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("ORBIFIER_STATE", str(tmp_path / "cli_active.json"))
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(tmp_path / "cache"))
    alive_pids: set[int] = set()
    stopped_pids: list[int] = []
    launched: list[FakePopen] = []

    def fake_popen(args, **kwargs):
        proc = FakePopen(args, **kwargs)
        alive_pids.add(proc.pid)
        launched.append(proc)
        return proc

    source_exe = tmp_path / "source_pythonw.exe"
    source_exe.write_bytes(b"fake-exe")

    monkeypatch.setattr(faker, "_is_frozen", lambda: True)
    monkeypatch.setattr(faker, "_find_source_exe", lambda: source_exe)
    monkeypatch.setattr(faker, "LAUNCH_GRACE_HEADLESS_S", 0.0)
    monkeypatch.setattr(faker.subprocess, "Popen", fake_popen)

    store = SessionStore(
        state_file=tmp_path / "cli_active.json",
        pid_checker=lambda pid: pid in alive_pids,
        pid_stopper=lambda pid, cf=None: (stopped_pids.append(pid), alive_pids.discard(pid)),
    )
    return {
        "tmp_path": tmp_path,
        "store": store,
        "alive_pids": alive_pids,
        "stopped_pids": stopped_pids,
        "launched": launched,
    }


# ── Version, help & parser edge cases ─────────────────────────────────────────

def test_version_flag(capsys):
    rc = cli.cli_main(["--version"])
    assert rc == 0
    assert config.VERSION in capsys.readouterr().out


def test_parse_timer_spec_variants():
    assert main.parse_timer_spec("15") == (15.0, None, None)
    assert main.parse_timer_spec("25m") == (25.0, None, None)
    assert main.parse_timer_spec("90s") == (1.5, None, None)
    assert main.parse_timer_spec("1.5h") == (90.0, None, None)
    assert main.parse_timer_spec("+10") == (None, 10.0, None)
    assert main.parse_timer_spec("-5") == (None, -5.0, None)
    assert main.parse_timer_spec("-30s") == (None, -0.5, None)
    assert main.parse_timer_spec("on") == (None, None, True)
    assert main.parse_timer_spec("off") == (None, None, False)
    with pytest.raises(ValueError):
        main.parse_timer_spec("0")
    with pytest.raises(ValueError):
        main.parse_timer_spec("bogus")


# ── Quests subcommand ─────────────────────────────────────────────────────────

def test_quests_list_json_and_filters(isolated_env, monkeypatch, capsys):
    board = QuestBoard(
        quests=(
            _make_quest("Valorant Quest", "111", include=("US",), target_seconds=1200),
            _make_quest("Hollow Quest", "222", include=("DE",), steam_app_id="367520"),
            _make_quest("Video Quest", "333", include=("US",), tasks=("WATCH_VIDEO",)),
        ),
        regions=("DE", "US"),
        fetched_at=NOW,
    )
    monkeypatch.setattr(cli, "_load_board", lambda refresh=False: board)
    monkeypatch.setattr(cli, "_load_db", lambda **kw: FakeDB())

    rc = cli.cli_main(["quests", "--region", "US", "--json"], session_store=isolated_env["store"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["region"] == "US"
    assert payload["count"] == 1
    assert payload["quests"][0]["name"] == "Valorant Quest"
    assert payload["quests"][0]["recommended_minutes"] == 20.0
    assert payload["quests"][0]["desktop_exe"] == "VALORANT-Win64-Shipping.exe"

    # Global --json BEFORE subcommand also works, plus --all-tasks includes video quests.
    rc = cli.cli_main(["--json", "quests", "--region", "US", "--all-tasks"], session_store=isolated_env["store"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 2


def test_quests_launch_uses_target_duration_and_registers_headless(isolated_env, monkeypatch, capsys):
    board = QuestBoard(
        quests=(_make_quest("Valorant Quest", "111", include=("US",), target_seconds=1800),),
        regions=("US",),
        fetched_at=NOW,
    )
    monkeypatch.setattr(cli, "_load_board", lambda refresh=False: board)
    monkeypatch.setattr(cli, "_load_db", lambda **kw: FakeDB())
    out_dir = isolated_env["tmp_path"] / "out"

    rc = cli.cli_main(
        ["quests", "-r", "US", "launch", "1", "-o", str(out_dir), "--json"],
        session_store=isolated_env["store"],
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["quest"]["id"] == 1
    assert payload["quest"]["duration_s"] == 1800.0
    assert payload["quest"]["auto_close"] is True
    # Launched with --headless-timer and --control-file (zero Tk!).
    proc = isolated_env["launched"][0]
    assert "--headless-timer" in proc.args
    assert "--control-file" in proc.args
    assert "--timer-mode" not in proc.args


# ── DB & Manual subcommands ───────────────────────────────────────────────────

def test_db_search_launch_and_delete(isolated_env, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_load_db", lambda **kw: FakeDB())
    out_dir = isolated_env["tmp_path"] / "dbout"

    assert cli.cli_main(["search", "hollow", "--json"], session_store=isolated_env["store"]) == 0
    search_data = json.loads(capsys.readouterr().out)
    assert search_data["count"] == 1
    assert search_data["games"][0]["exe"] == "hollow_knight.exe"

    assert cli.cli_main(
        ["db", "launch", "222", "-m", "12", "--no-auto-close", "-o", str(out_dir), "--json"],
        session_store=isolated_env["store"],
    ) == 0
    launch_data = json.loads(capsys.readouterr().out)
    assert launch_data["ok"] is True
    assert launch_data["quest"]["duration_s"] == 720.0
    assert launch_data["quest"]["auto_close"] is False
    assert (out_dir / "hollow_knight.exe").is_file()

    assert cli.cli_main(
        ["db", "delete", "222", "-o", str(out_dir), "--json"],
        session_store=isolated_env["store"],
    ) == 0
    del_data = json.loads(capsys.readouterr().out)
    assert del_data["deleted"] is True
    assert not (out_dir / "hollow_knight.exe").exists()


def test_manual_launch_active_timer_and_stop(isolated_env, capsys):
    store = isolated_env["store"]
    out_dir = isolated_env["tmp_path"] / "manualout"

    # Launch two manual games with clean JSON output (no stray stdout!).
    assert cli.cli_main(
        ["manual", "Alpha.exe", "-m", "15", "-o", str(out_dir), "--json"],
        session_store=store,
    ) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["quest"]["id"] == 1

    assert cli.cli_main(
        ["run", "Beta.exe", "-m", "20", "-o", str(out_dir), "--json"],
        session_store=store,
    ) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["quest"]["id"] == 2

    # Active / ps lists both cleanly.
    assert cli.cli_main(["ps", "--json"], session_store=store) == 0
    active = json.loads(capsys.readouterr().out)
    assert active["count"] == 2

    # Live timer adjustment: negative delta `-5`, positive delta `+10`, exact `25`, `--off`, `--on`, `all`!
    assert cli.cli_main(["timer", "1", "-5", "--json"], session_store=store) == 0
    t1 = json.loads(capsys.readouterr().out)["updated"][0]
    assert 580 <= t1["remaining_s"] <= 605

    assert cli.cli_main(["timer", "1", "+10", "--json"], session_store=store) == 0
    t2 = json.loads(capsys.readouterr().out)["updated"][0]
    assert 1180 <= t2["remaining_s"] <= 1205

    assert cli.cli_main(["timer", "1", "--off", "--json"], session_store=store) == 0
    t3 = json.loads(capsys.readouterr().out)["updated"][0]
    assert t3["auto_close"] is False

    assert cli.cli_main(["timer", "all", "90s", "--on", "--json"], session_store=store) == 0
    t_all = json.loads(capsys.readouterr().out)["updated"]
    assert len(t_all) == 2
    assert all(item["auto_close"] is True and 80 <= item["remaining_s"] <= 95 for item in t_all)

    # Verify control file on disk actually received the live update!
    rec1 = store.list_active()[0]
    cf_state = read_control_state(Path(rec1.control_file))
    assert cf_state is not None
    assert cf_state["auto_close"] is True
    assert cf_state["stop"] is False

    # Stop #1 keeping files, then stop --all cleaning files.
    assert cli.cli_main(["stop", "1", "--keep-files", "--json"], session_store=store) == 0
    s1 = json.loads(capsys.readouterr().out)
    assert s1["cleaned_files"] is False
    assert (out_dir / "Alpha.exe").exists()

    assert cli.cli_main(["stop", "--all", "--clean", "--json"], session_store=store) == 0
    s2 = json.loads(capsys.readouterr().out)
    assert s2["cleaned_files"] is True
    assert not (out_dir / "Beta.exe").exists()
    assert store.list_active() == []


def test_manual_delete_subform(isolated_env, capsys):
    out_dir = isolated_env["tmp_path"] / "mdel"
    out_dir.mkdir()
    target = out_dir / "Solo.exe"
    target.write_bytes(b"x")

    assert cli.cli_main(
        ["manual", "delete", "Solo.exe", "-o", str(out_dir), "--json"],
        session_store=isolated_env["store"],
    ) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] is True
    assert not target.exists()


# ── Steam subcommands ─────────────────────────────────────────────────────────

def test_steam_manual_launch_needs_no_steam_lookup(isolated_env, monkeypatch, capsys):
    steam_dir = isolated_env["tmp_path"] / "Steam"
    (steam_dir / "steamapps").mkdir(parents=True)

    def no_network(*a, **kw):
        raise AssertionError("manual setup must not query Steam")

    monkeypatch.setattr(cli.steam, "fetch_steam_app_info", no_network)
    monkeypatch.setattr(cli.steam, "search_steam_games", no_network)

    assert cli.cli_main(
        ["steam", "manual", "2399830", "--install-dir", "ARK Survival Ascended",
         "--exe", "ShooterGame/Binaries/Win64/ArkAscended.exe", "--name", "ARK: Survival Ascended",
         "--steam-path", str(steam_dir), "-m", "15", "--json"],
        session_store=isolated_env["store"],
    ) == 0
    assert json.loads(capsys.readouterr().out)["quest"]["kind"] == "steam"

    acf = steam_dir / "steamapps" / "appmanifest_2399830.acf"
    exe = (steam_dir / "steamapps" / "common" / "ARK Survival Ascended"
           / "ShooterGame" / "Binaries" / "Win64" / "ArkAscended.exe")
    assert acf.is_file() and exe.is_file()
    text = acf.read_text(encoding="utf-8")
    assert '"appid"' in text and "2399830" in text
    assert "ARK: Survival Ascended" in text
    assert "ARK Survival Ascended" in text


def test_steam_manual_requires_install_dir_and_exe(isolated_env, capsys):
    steam_dir = isolated_env["tmp_path"] / "Steam"
    (steam_dir / "steamapps").mkdir(parents=True)
    rc = cli.cli_main(
        ["steam", "manual", "2399830", "--steam-path", str(steam_dir)],
        session_store=isolated_env["store"],
    )
    assert rc != 0
    assert not list((steam_dir / "steamapps").glob("appmanifest_*.acf"))


def test_steam_manual_rejects_bad_app_id(isolated_env, capsys):
    steam_dir = isolated_env["tmp_path"] / "Steam"
    (steam_dir / "steamapps").mkdir(parents=True)
    rc = cli.cli_main(
        ["steam", "manual", "abc", "--install-dir", "X", "--exe", "x.exe",
         "--steam-path", str(steam_dir), "--json"],
        session_store=isolated_env["store"],
    )
    assert rc == 1
    assert not list((steam_dir / "steamapps").glob("appmanifest_*.acf"))

def test_steam_search_launch_and_delete(isolated_env, monkeypatch, capsys):
    steam_dir = isolated_env["tmp_path"] / "Steam"
    (steam_dir / "steamapps").mkdir(parents=True)

    monkeypatch.setattr(cli.steam, "search_steam_games", lambda q, quiet=False: [{"id": 367520, "name": "Hollow Knight"}])
    monkeypatch.setattr(cli.steam, "fetch_steam_app_info", lambda appid, quiet=False: {
        "name": "Hollow Knight",
        "installdir": "Hollow Knight",
        "executable": "hollow_knight.exe",
        "depot_id": None,
    })
    monkeypatch.setattr(cli, "_load_db", lambda **kw: FakeDB())

    assert cli.cli_main(["steam", "search", "hollow", "--json"], session_store=isolated_env["store"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 1

    assert cli.cli_main(
        ["steam", "launch", "367520", "--steam-path", str(steam_dir), "-m", "10", "--json"],
        session_store=isolated_env["store"],
    ) == 0
    launched = json.loads(capsys.readouterr().out)
    assert launched["ok"] is True
    assert launched["quest"]["kind"] == "steam"
    acf = steam_dir / "steamapps" / "appmanifest_367520.acf"
    exe = steam_dir / "steamapps" / "common" / "Hollow Knight" / "hollow_knight.exe"
    assert acf.is_file()
    assert exe.is_file()

    # Stopping the CLI Steam quest cleans BOTH the fake exe and the manifest!
    assert cli.cli_main(["stop", "1", "--clean", "--json"], session_store=isolated_env["store"]) == 0
    capsys.readouterr()
    assert not exe.exists()
    assert not acf.exists()

    # Recreate manifest to test explicit `steam delete`.
    acf.write_text("x", encoding="utf-8")
    assert cli.cli_main(
        ["steam", "delete", "367520", "--steam-path", str(steam_dir), "--json"],
        session_store=isolated_env["store"],
    ) == 0
    del_data = json.loads(capsys.readouterr().out)
    assert del_data["manifest_deleted"] is True
    assert not acf.exists()


# ── Config subcommands ────────────────────────────────────────────────────────

def test_config_show_set_and_reset(isolated_env, capsys):
    base_minutes = config.QUEST_MINUTES
    try:
        assert cli.cli_main(["config", "set", "minutes", "18", "--json"], session_store=isolated_env["store"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["updated"] == {"QUEST_MINUTES": 18.0}
        assert config.QUEST_MINUTES == 18.0

        assert cli.cli_main(["config", "set", "auto-close", "off", "--json"], session_store=isolated_env["store"]) == 0
        assert json.loads(capsys.readouterr().out)["updated"] == {"AUTO_CLOSE": False}

        assert cli.cli_main(["config", "set", "remaining-time-delay", "20s", "--json"], session_store=isolated_env["store"]) == 0
        assert json.loads(capsys.readouterr().out)["updated"] == {"REMAINING_TIME_DELAY": 20}
        assert config.REMAINING_TIME_DELAY == 20
        assert config.remaining_time_delay_s() == 20.0

        assert cli.cli_main(["config", "--json"], session_store=isolated_env["store"]) == 0
        shown = json.loads(capsys.readouterr().out)
        assert shown["settings"]["QUEST_MINUTES"] == 18.0
        assert shown["settings"]["AUTO_CLOSE"] is False

        assert cli.cli_main(["config", "reset", "--json"], session_store=isolated_env["store"]) == 0
        reset = json.loads(capsys.readouterr().out)
        assert reset["ok"] is True
        assert config.QUEST_MINUTES == base_minutes
    finally:
        config.reset_overrides()


def test_config_set_accepts_legacy_self_destruct_delay_alias(isolated_env, capsys):
    try:
        assert cli.cli_main(["config", "set", "self-destruct-delay", "20s", "--json"], session_store=isolated_env["store"]) == 0
        assert json.loads(capsys.readouterr().out)["updated"] == {"REMAINING_TIME_DELAY": 20}
        assert config.REMAINING_TIME_DELAY == 20
        assert config.remaining_time_delay_s() == 20.0
    finally:
        config.reset_overrides()


# ── DiscordGamesDB disk cache ─────────────────────────────────────────────────

def test_discord_db_uses_disk_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(tmp_path / "cache"))
    calls = []

    def fake_fetch(url, **kwargs):
        calls.append(url)
        return [{"id": "1", "name": "CachedGame", "executables": [{"os": "win32", "name": "c.exe"}]}]

    monkeypatch.setattr("orbifier.discord_db.fetch_json", fake_fetch)

    first = DiscordGamesDB(use_cache=True, quiet=True)
    assert first.source == "Discord API"
    assert len(calls) == 1

    second = DiscordGamesDB(use_cache=True, quiet=True)
    assert second.source == "Cache"
    assert len(second.games) == 1
    assert len(calls) == 1  # zero network calls on cache hit!

    refreshed = DiscordGamesDB(use_cache=True, force_refresh=True, quiet=True)
    assert refreshed.source == "Discord API"
    assert len(calls) == 2


# ── Wait loop & error handling ────────────────────────────────────────────────

def test_wait_mode_exits_cleanly_on_process_completion(isolated_env, capsys):
    store = isolated_env["store"]
    out_dir = isolated_env["tmp_path"] / "waitout"
    checks = {"n": 0}

    def flipping_checker(pid):
        checks["n"] += 1
        return checks["n"] < 3  # alive on register & first poll, then exits

    store._pid_checker = flipping_checker
    # Speed up test poll interval.
    orig_wait = cli._wait_for_record
    cli._wait_for_record = lambda s, r, **kw: orig_wait(s, r, poll_s=0.01, **kw)
    try:
        rc = cli.cli_main(
            ["manual", "WaitGame.exe", "-m", "1", "-o", str(out_dir), "--wait", "--json"],
            session_store=store,
        )
    finally:
        cli._wait_for_record = orig_wait

    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True
    assert data["completed"] == 1
    assert not (out_dir / "WaitGame.exe").exists()


def test_errors_return_nonzero_and_json_error_shape(isolated_env, capsys):
    store = isolated_env["store"]
    assert cli.cli_main(["timer", "99", "10", "--json"], session_store=store) == 1
    err = json.loads(capsys.readouterr().out)
    assert err["ok"] is False
    assert "No active quests" in err["error"]

    assert cli.cli_main(["stop", "--json"], session_store=store) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


# ── Real end-to-end live headless process test (Windows) ──────────────────────

@pytest.mark.skipif(sys.platform != "win32", reason="Windows live headless CLI end-to-end check")
def test_e2e_live_headless_launch_live_timer_update_and_stop(tmp_path, monkeypatch, capsys):
    """Spawn a real headless fake exe via cli_main, mutate its timer live, then stop & clean it."""
    if faker._source_runtime_problem(require_tk=False) is not None:
        pytest.skip("Source runtime unavailable")

    monkeypatch.setenv("ORBIFIER_STATE", str(tmp_path / "cli_active.json"))
    out_dir = tmp_path / "live_out"
    store = SessionStore(state_file=tmp_path / "cli_active.json")

    try:
        rc = cli.cli_main(
            ["manual", "LiveCliTest.exe", "-m", "5", "-o", str(out_dir), "--json"],
            session_store=store,
        )
        assert rc == 0
        launched = json.loads(capsys.readouterr().out)
        pid = launched["quest"]["pid"]
        assert is_pid_alive(pid)
        assert (out_dir / "LiveCliTest.exe").is_file()
        # Headless source mode must NOT copy Tcl/Tk files!
        runtime_dir = faker._source_runtime_dir(out_dir)
        assert not (runtime_dir / faker.TCL_HELPER_DIR).exists()

        # Live adjust the remaining-time timer (+10m, then auto-close OFF).
        assert cli.cli_main(["timer", "1", "+10", "--json"], session_store=store) == 0
        updated = json.loads(capsys.readouterr().out)["updated"][0]
        assert updated["remaining_s"] > 800

        assert cli.cli_main(["timer", "1", "--off", "--json"], session_store=store) == 0
        updated2 = json.loads(capsys.readouterr().out)["updated"][0]
        assert updated2["auto_close"] is False
        assert is_pid_alive(pid)

        # Stop & auto-clean removes process + exe + helpers!
        assert cli.cli_main(["stop", "1", "--clean", "--json"], session_store=store) == 0
        stopped = json.loads(capsys.readouterr().out)
        assert stopped["ok"] is True
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and is_pid_alive(pid):
            time.sleep(0.05)
        assert not is_pid_alive(pid)
        assert not (out_dir / "LiveCliTest.exe").exists()
        assert not (out_dir / faker.HEADLESS_TIMER_SCRIPT).exists()
    finally:
        # Safety net: never leave an orphan test process behind.
        try:
            store.stop("all", clean_files=True)
        except Exception:
            pass


def test_cli_help_uses_remaining_time_wording():
    help_text = " ".join(cli.build_parser().format_help().split())
    assert "live remaining time control" in help_text
    assert "Change remaining time / auto-close timer live" in help_text
    assert "self-destruct timer" not in help_text
    assert "Change self-destruct" not in help_text
