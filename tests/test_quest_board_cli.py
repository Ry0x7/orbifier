"""Tests for the streamlined console Quest Board (no network, no launches)."""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from orbifier import config, quest_board_cli
from orbifier.errors import QuestBoardError
from orbifier.quest_board import QuestBoard, QuestInfo, RegionAvailability

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
KNOWN = frozenset({"DE", "US"})
STEAM_APP = "12345"


def make_quest(
    name,
    app_id,
    *,
    tasks=("PLAY_ON_DESKTOP",),
    include=("US",),
    steam_app_id="",
    target_seconds=None,
):
    availability = RegionAvailability(False, frozenset(include), KNOWN)
    return QuestInfo(
        quest_ids=(app_id,),
        name=name,
        app_name=f"{name} Game",
        app_id=app_id,
        reward="100 Orbs",
        tasks=frozenset(tasks),
        starts_at=None,
        expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
        availability=availability,
        steam_app_id=steam_app_id,
        target_seconds=target_seconds,
    )


class FakeDB:
    def __init__(self, games=None):
        self.games = games if games is not None else {
            "111": {"id": "111", "name": "US Game",
                    "executables": [{"os": "win32", "name": "usgame.exe"}]},
            "222": {"id": "222", "name": "DE Game",
                    "executables": [{"os": "win32", "name": "degame.exe"}]},
            "333": {"id": "333", "name": "Video Game",
                    "executables": [{"os": "win32", "name": "video.exe"}]},
        }

    def get_game_by_app_id(self, app_id):
        return self.games.get(str(app_id))

    def get_win32_executable(self, game):
        for exe in game.get("executables", []):
            if exe.get("os") == "win32":
                return exe["name"]
        return None


@pytest.fixture
def board():
    return QuestBoard(
        quests=(
            make_quest("US Quest", "111", steam_app_id=STEAM_APP, target_seconds=900),
            make_quest("DE Quest", "222", include=("DE",)),
            make_quest("Video Quest", "333", tasks=("WATCH_VIDEO",)),
        ),
        regions=tuple(sorted(KNOWN)),
        fetched_at=NOW,
    )


@pytest.fixture
def db():
    return FakeDB()


@pytest.fixture
def faker():
    return object()


def feed_inputs(monkeypatch, answers):
    values = iter(answers)
    monkeypatch.setattr("builtins.input", lambda *a, **kw: next(values))


def test_filter_quests_by_region_name_and_desktop_scope(board):
    assert [q.name for q in quest_board_cli._filter_quests(board, "US", "", True)] == [
        "US Quest",
    ]
    assert [q.name for q in quest_board_cli._filter_quests(board, "US", "video", False)] == [
        "Video Quest",
    ]
    assert [q.name for q in quest_board_cli._filter_quests(board, "ALL", "de", True)] == [
        "DE Quest",
    ]
    assert [q.name for q in quest_board_cli._filter_quests(board, "GLOBAL", "", True)] == []


def test_quest_list_shows_app_id_duration_and_steam_availability(board, db, capsys):
    quest_board_cli._print_quests(
        board.filter(region="US", desktop_only=True), db, "US", True
    )
    out = capsys.readouterr().out
    assert "app ID 111" in out
    assert "[15m]" in out
    assert f"Steam: app ID {STEAM_APP}" in out
    assert "Desktop: usgame.exe" in out
    assert "desktop quests only" in out


def test_quest_list_marks_missing_steam_link(board, db, capsys):
    de_quest = next(q for q in board.quests if q.name == "DE Quest")
    quest_board_cli._print_quests([de_quest], db, "DE", True)
    assert "Steam: no store link" in capsys.readouterr().out


def test_quest_list_reports_an_unavailable_game_database(board, capsys):
    quest_board_cli._print_quests(
        board.filter(region="US", desktop_only=True), None, "US", True
    )
    out = capsys.readouterr().out
    assert "Desktop: game database unavailable" in out
    assert "not in the game database" not in out


def test_quest_detail_reports_an_unavailable_game_database(board, capsys):
    quest = next(q for q in board.quests if q.name == "US Quest")
    quest_board_cli._print_detail(quest, None)
    out = capsys.readouterr().out
    assert "game database unavailable" in out
    assert "not in the game database" not in out


def test_quest_action_reports_an_unavailable_game_database(board, capsys):
    quest = next(q for q in board.quests if q.name == "DE Quest")
    quest_board_cli._quest_action(quest, None, object())
    assert "the game database is not loaded" in capsys.readouterr().out


def test_steam_library_refuses_when_nothing_is_detected(monkeypatch, capsys):
    monkeypatch.setattr(quest_board_cli.steam, "get_steam_path", lambda: None)
    feed_inputs(monkeypatch, [""])
    assert quest_board_cli._steam_library() is None
    assert "[ERROR] Steam was not detected" in capsys.readouterr().out


def test_steam_library_auto_uses_detected_without_prompt(tmp_path, monkeypatch):
    detected = tmp_path / "Steam"
    (detected / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_board_cli.steam, "get_steam_path", lambda: detected)
    # Should not call input() at all when Steam is detected!
    monkeypatch.setattr("builtins.input", lambda *a: (_ for _ in ()).throw(AssertionError("unexpected prompt")))
    assert quest_board_cli._steam_library() == detected


def test_steam_library_refuses_a_missing_typed_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(quest_board_cli.steam, "get_steam_path", lambda: None)
    missing = tmp_path / "missing-library"
    feed_inputs(monkeypatch, [str(missing)])
    assert quest_board_cli._steam_library() is None
    out = capsys.readouterr().out
    assert "Steam library not found" in out
    assert "[OK]" not in out


def test_launch_desktop_uses_the_shared_core_with_zero_prompts(tmp_path, monkeypatch, db, faker, capsys):
    calls = []
    tracker = object()
    result = SimpleNamespace(
        exe_path=tmp_path / "usgame.exe",
        minutes=15.0,
        auto_close=True,
        proc=SimpleNamespace(pid=None),
    )
    monkeypatch.setattr(
        quest_board_cli, "launch_quest",
        lambda *a, **kw: calls.append((a, kw)) or result,
    )
    monkeypatch.setattr("builtins.input", lambda *a: (_ for _ in ()).throw(AssertionError("unexpected prompt")))

    quest = make_quest("US Quest", "111")
    quest_board_cli._launch_desktop(quest, db, faker, tracker, output_dir=tmp_path)

    args, kwargs = calls[0]
    assert args == (quest, "desktop")
    assert kwargs == {
        "db": db,
        "faker": faker,
        "output_dir": tmp_path,
        "steam_path": None,
        "minutes": None,
        "auto_close": config.AUTO_CLOSE,
        "cleanup_manifest": True,
        "tracker": tracker,
    }
    out = capsys.readouterr().out
    assert "[OK] US Quest is running as usgame.exe" in out
    assert "cleaned up when you exit this console session" in out


def test_launch_steam_uses_the_shared_core_with_zero_prompts(tmp_path, monkeypatch, faker, capsys):
    steam_path = tmp_path / "Steam"
    (steam_path / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_board_cli.steam, "get_steam_path", lambda: steam_path)
    calls = []
    result = SimpleNamespace(
        name="Steam Game",
        steam_app_id=STEAM_APP,
        manifest_path=steam_path / "appmanifest_12345.acf",
        exe_path=steam_path / "game.exe",
        minutes=15.0,
        auto_close=True,
        proc=SimpleNamespace(pid=None),
    )
    monkeypatch.setattr(
        quest_board_cli, "launch_quest",
        lambda *a, **kw: calls.append((a, kw)) or result,
    )
    monkeypatch.setattr("builtins.input", lambda *a: (_ for _ in ()).throw(AssertionError("unexpected prompt")))

    quest = make_quest("US Quest", "111", steam_app_id=STEAM_APP)
    tracker = object()
    quest_board_cli._launch_steam(quest, faker, tracker)

    args, kwargs = calls[0]
    assert args == (quest, "steam")
    assert kwargs == {
        "db": None,
        "faker": faker,
        "output_dir": None,
        "steam_path": steam_path,
        "minutes": None,
        "auto_close": config.AUTO_CLOSE,
        "cleanup_manifest": True,
        "tracker": tracker,
    }
    out = capsys.readouterr().out
    assert "Steam Game is running through Steam" in out
    assert "cleaned up when you exit this console session" in out


def test_board_mode_shows_quests_immediately_and_filters_inline(board, db, faker, monkeypatch, capsys):
    monkeypatch.setattr(quest_board_cli, "load_quest_board", lambda **kw: board)
    # No pre-filter prompts! Immediately lists quests, then r US filters, then b exits.
    feed_inputs(monkeypatch, ["r US", "b"])

    quest_board_cli.quest_board_mode(db, faker)

    out = capsys.readouterr().out
    assert "US Quest" in out
    assert "app ID 111" in out
    assert "QUEST BOARD · US" in out


def test_board_mode_one_step_desktop_and_steam_shortcuts(
    board, db, faker, tmp_path, monkeypatch, capsys
):
    steam_path = tmp_path / "Steam"
    (steam_path / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_board_cli, "load_quest_board", lambda **kw: board)
    monkeypatch.setattr(quest_board_cli.steam, "get_steam_path", lambda: steam_path)
    calls = []

    def fake_launch(quest, mode, **kw):
        calls.append((quest.name, mode, kw))
        return SimpleNamespace(
            name=quest.app_name,
            steam_app_id=STEAM_APP,
            manifest_path=steam_path / "manifest.acf",
            exe_path=tmp_path / "usgame.exe",
            minutes=kw.get("minutes") or 15.0,
            auto_close=kw.get("auto_close", True),
            proc=SimpleNamespace(pid=None),
        )

    monkeypatch.setattr(quest_board_cli, "launch_quest", fake_launch)
    # Filter to US, set custom timer 22m, launch desktop directly (d 1), launch steam directly (s 1), back!
    feed_inputs(monkeypatch, ["r US", "t 22", "d 1", "s 1", "b"])

    quest_board_cli.quest_board_mode(db, faker)

    assert len(calls) == 2
    assert calls[0][0] == "US Quest" and calls[0][1] == "desktop" and calls[0][2]["minutes"] == 22.0
    assert calls[1][0] == "US Quest" and calls[1][1] == "steam" and calls[1][2]["minutes"] == 22.0


def test_board_mode_reports_load_errors(db, faker, monkeypatch, capsys):
    def explode(**kw):
        raise QuestBoardError("dataset unavailable")

    monkeypatch.setattr(quest_board_cli, "load_quest_board", explode)

    quest_board_cli.quest_board_mode(db, faker)

    out = capsys.readouterr().out
    assert "Quest data could not be loaded: dataset unavailable" in out
    assert "Check your connection" in out


def test_board_mode_handles_empty_filter_result_inline(board, db, faker, monkeypatch, capsys):
    monkeypatch.setattr(quest_board_cli, "load_quest_board", lambda **kw: board)
    feed_inputs(monkeypatch, ["r GLOBAL", "r US", "b"])

    quest_board_cli.quest_board_mode(db, faker)

    out = capsys.readouterr().out
    assert "0 quests" in out
    assert "No quests match these filters" in out
    assert "US Quest" in out


def test_board_mode_shows_empty_board_cleanly(db, faker, monkeypatch, capsys):
    empty = QuestBoard(quests=(), regions=())
    monkeypatch.setattr(quest_board_cli, "load_quest_board", lambda **kw: empty)

    quest_board_cli.quest_board_mode(db, faker)

    out = capsys.readouterr().out
    assert "0 active quests" in out
    assert "could not be loaded" not in out


def test_board_mode_reaches_all_quests_and_toggles_all_tasks(db, faker, monkeypatch, capsys):
    quests = tuple(make_quest(f"Quest {index}", str(index)) for index in range(1, 37))
    full = QuestBoard(quests=quests, regions=tuple(sorted(KNOWN)), fetched_at=NOW)
    monkeypatch.setattr(quest_board_cli, "load_quest_board", lambda **kw: full)
    feed_inputs(monkeypatch, ["a", "36", "b", "b"])

    quest_board_cli.quest_board_mode(db, faker)

    out = capsys.readouterr().out
    assert "36 quests" in out
    assert "Quest 36" in out
