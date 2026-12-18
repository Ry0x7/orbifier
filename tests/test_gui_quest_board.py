"""Tk-level tests for the Quest Board screen (no network or launching)."""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from orbifier import gui
from orbifier.quest_board import QuestBoard, QuestInfo, RegionAvailability

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
KNOWN = frozenset({"DE", "FR", "US"})


class FakeDB:
    def __init__(self):
        self.games = {
            "111": {"id": "111", "name": "US Game",
                    "executables": [{"os": "win32", "name": "usgame.exe"}]},
            "222": {"id": "222", "name": "DE Game",
                    "executables": [{"os": "win32", "name": "degame.exe"}]},
            "333": {"id": "333", "name": "Global Game",
                    "executables": [{"os": "win32", "name": "global.exe"}]},
            "444": {"id": "444", "name": "Video Game",
                    "executables": [{"os": "win32", "name": "video.exe"}]},
        }

    def get_game_by_app_id(self, app_id):
        return self.games.get(str(app_id))

    def get_win32_executable(self, game):
        for exe in game.get("executables", []):
            if exe.get("os") == "win32":
                return exe["name"]
        return None

    def _filter_win32_exes(self, game, skip_patterns=True):
        return [
            exe["name"] for exe in game.get("executables", [])
            if exe.get("os") == "win32"
        ]


def make_quest(qid, name, app_id, *, tasks=("PLAY_ON_DESKTOP",),
               is_global=False, include=(), exclude=(), steam_app_id="",
               target_seconds=None):
    if is_global:
        availability = RegionAvailability(True, frozenset(), KNOWN)
    elif include:
        availability = RegionAvailability(False, frozenset(include), KNOWN)
    else:
        availability = RegionAvailability(
            False, KNOWN - frozenset(exclude), KNOWN, exclude_based=True
        )
    return QuestInfo(
        quest_ids=(qid,),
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


class _LiveProc:
    """Stand-in for a launched fake process that is still running."""
    def poll(self):
        return None


@pytest.fixture(scope="module")
def app(gui_app):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(gui_app, "ensure_quests_loaded", lambda force=False: None)
    monkeypatch.setattr(gui_app, "ensure_db_loaded", lambda: None)
    yield gui_app
    monkeypatch.undo()


@pytest.fixture
def board():
    return QuestBoard(
        quests=(
            make_quest("1", "US Quest", "111", include=("US",)),
            make_quest("2", "DE Quest", "222", include=("DE",)),
            make_quest("3", "Global Quest", "333", is_global=True),
            make_quest("4", "Video Quest", "444", tasks=("WATCH_VIDEO",), include=("DE",)),
        ),
        regions=tuple(sorted(KNOWN)),
        fetched_at=NOW,
    )


def load_board(app, board):
    app.quest_board_data = board
    app.db = FakeDB()
    app.db_loading = False
    app._rebuild_quest_region_menu(board)
    app._refresh_quest_list()


def test_quest_board_screen_fits_window(app):
    long_name = "A Very Long Quest Name That Still Has To Wrap Correctly " * 2
    load_board(
        app,
        QuestBoard(
            quests=(make_quest("long", long_name, "111", is_global=True,
                               steam_app_id="2157830"),),
            regions=tuple(sorted(KNOWN)),
            fetched_at=NOW,
        ),
    )
    app.show("quests")
    app._resize_quest_detail(SimpleNamespace(width=gui.WIN_W))
    app.root.update_idletasks()
    screen = app.screens["quests"]
    assert screen.winfo_reqwidth() <= gui.WIN_W, screen.winfo_reqwidth()

    app._resize_quest_detail(SimpleNamespace(width=gui.DEFAULT_W))
    app.root.update_idletasks()
    assert screen.winfo_reqwidth() <= gui.DEFAULT_W, screen.winfo_reqwidth()
    assert screen.winfo_reqheight() <= gui.HOST_H, screen.winfo_reqheight()


def test_home_grid_has_quest_board_button(app):
    assert "quests" in app.home_buttons
    assert app.screens["quests"] is not None


def test_empty_board_shows_the_calm_empty_state(app):
    load_board(app, QuestBoard(quests=(), regions=(), fetched_at=NOW))
    assert app.quest_list.size() == 0
    assert app.quest_detail_var.get() == (
        "No active quests right now. Press REFRESH to check again."
    )


def test_populated_board_defaults_to_desktop_only(app, board):
    load_board(app, board)
    assert app.quest_desktop_only.get()
    assert app.quest_list.size() == 3
    labels = [app.quest_list.get(i) for i in range(app.quest_list.size())]
    assert any("US Quest" in label for label in labels)
    assert any("DE Quest" in label for label in labels)
    assert any("Global Quest" in label for label in labels)
    assert not any("Video Quest" in label for label in labels)
    assert "1 hidden" in app.quest_status_var.get()


def test_region_filter_changes_visible_rows(app, board):
    load_board(app, board)

    app._set_quest_region("US")
    labels = [app.quest_list.get(i) for i in range(app.quest_list.size())]
    assert len(labels) == 2
    assert any("US Quest" in label for label in labels)
    assert any("Global Quest" in label for label in labels)
    assert not any("DE Quest" in label for label in labels)

    app._set_quest_region("DE")
    labels = [app.quest_list.get(i) for i in range(app.quest_list.size())]
    assert len(labels) == 2
    assert any("DE Quest" in label for label in labels)
    assert any("Global Quest" in label for label in labels)
    assert not any("US Quest" in label for label in labels)

    app.quest_desktop_only.set(False)
    app._refresh_quest_list()
    labels = [app.quest_list.get(i) for i in range(app.quest_list.size())]
    assert len(labels) == 3
    assert any("Video Quest" in label and "not a desktop quest" in label for label in labels)


def test_search_entry_filters_rows_by_quest_and_game(app, board):
    app._set_quest_region("ALL")
    app.quest_desktop_only.set(True)
    app.quest_search_entry.delete(0, "end")
    load_board(app, board)
    assert app.quest_list.size() == 3

    app.quest_search_entry.delete(0, "end")
    app.quest_search_entry.insert(0, "global")
    app._refresh_quest_list()
    labels = [app.quest_list.get(i) for i in range(app.quest_list.size())]
    assert len(labels) == 1
    assert "Global Quest" in labels[0]
    assert "hidden by SEARCH" in app.quest_status_var.get()

    # Game (app) name search: every fixture game is "<Quest name> Game".
    app.quest_search_entry.delete(0, "end")
    app.quest_search_entry.insert(0, "us quest game")
    app._refresh_quest_list()
    labels = [app.quest_list.get(i) for i in range(app.quest_list.size())]
    assert len(labels) == 1
    assert "US Quest" in labels[0]

    app._clear_quest_search()
    assert app.quest_search_entry.get() == ""
    assert app.quest_list.size() == 3


def test_quest_rows_use_aligned_columns(app, board):
    app._set_quest_region("ALL")
    app.quest_desktop_only.set(True)
    app.quest_search_entry.delete(0, "end")
    load_board(app, board)
    labels = [app.quest_list.get(i) for i in range(app.quest_list.size())]
    ends_starts = {label.index("ends ") for label in labels}
    assert len(ends_starts) == 1, labels
    game_col = app.QUEST_COL_WIDTHS[0] + 1
    for label in labels:
        # Game column starts at the same character on every row.
        assert label[game_col - 1] == " "


def test_selection_updates_detail_and_launch_state(app, board):
    load_board(app, board)
    app._set_quest_region("US")
    for index in range(app.quest_list.size()):
        if "US Quest" in app.quest_list.get(index):
            app.quest_list.selection_clear(0, "end")
            app.quest_list.selection_set(index)
            break
    app._quest_selection_changed()

    assert "US Quest" in app.quest_detail_var.get()
    assert "usgame.exe" in app.quest_detail_var.get()
    assert app.quest_launch_btn.enabled
    assert not app.quest_steam_btn.enabled


def test_launch_is_one_click_and_auto_creates_the_database_app(app, monkeypatch):
    board = QuestBoard(
        quests=(make_quest("one", "Click Quest", "333", is_global=True),),
        regions=tuple(sorted(KNOWN)),
        fetched_at=NOW,
    )
    load_board(app, board)
    app.quest_list.selection_set(0)
    app._quest_selection_changed()

    launched, confirmations = [], []

    class Result:
        exe_path = Path("C:/tmp/global.exe")

    monkeypatch.setattr(
        gui, "launch_quest",
        lambda *a, **kw: launched.append((a, kw)) or Result(),
    )
    monkeypatch.setattr(app, "run_task",
                        lambda label, fn, done=None, on_error=None: done(fn()))
    monkeypatch.setattr(gui.messagebox, "askyesno",
                        lambda *a, **kw: confirmations.append(a) or True)

    app.quest_launch()

    assert confirmations == []
    assert len(launched) == 1
    args, kwargs = launched[0]
    quest, mode = args
    assert quest.name == "Click Quest"
    assert mode == "desktop"
    assert kwargs["db"] is app.db and kwargs["faker"] is app.faker
    assert kwargs["output_dir"] == Path(app.output_directory.get())
    assert kwargs["minutes"] is None
    assert kwargs["tracker"] is app.quests


def test_gui_quest_launch_uses_quest_target_duration(app, tmp_path, monkeypatch):
    board = QuestBoard(
        quests=(make_quest("timed", "Timed Quest", "333", is_global=True, target_seconds=1800),),
        regions=tuple(sorted(KNOWN)),
        fetched_at=NOW,
    )
    load_board(app, board)
    app.quest_list.selection_set(0)
    app._quest_selection_changed()

    monkeypatch.setattr(app, "run_task", lambda label, fn, done, *a: done(fn()))
    out_dir = tmp_path / "Win64"
    app.output_directory.set(str(out_dir))
    exe = out_dir / "global.exe"

    def fake_create(exe_name, output_dir=None):
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"fake")
        return exe

    launched_durations = []
    monkeypatch.setattr(app.faker, "game_path", lambda name, d=None: exe)
    monkeypatch.setattr(app.faker, "create_fake_game", fake_create)
    monkeypatch.setattr(
        app.faker,
        "launch_executable",
        lambda path, **kw: (launched_durations.append(kw.get("duration_s")), _LiveProc())[1],
    )

    before = len(app.quests.quests)
    app.quest_launch()
    try:
        assert launched_durations == [1800.0]
        assert len(app.quests.quests) == before + 1
        assert app.quests.quests[-1].duration == pytest.approx(1800.0)
        log = app.log_text.get("1.0", "end")
        assert "Timed Quest" in log and "30 min" in log
    finally:
        for quest in app.quests.quests[before:]:
            app.quests.remove(quest)


def test_steam_launch_is_one_click_from_the_board(app, tmp_path, monkeypatch):
    board = QuestBoard(
        quests=(make_quest("steam", "Steam Quest", "999", is_global=True,
                           steam_app_id="2157830"),),
        regions=tuple(sorted(KNOWN)),
        fetched_at=NOW,
    )
    load_board(app, board)
    app.quest_list.selection_set(0)
    app._quest_selection_changed()
    assert app.quest_steam_btn.enabled
    assert not app.quest_launch_btn.enabled
    assert "Steam: app ID 2157830" in app.quest_detail_var.get()

    steamapps = tmp_path / "steamapps"
    steamapps.mkdir(parents=True)
    app.steam_path.delete(0, "end")
    app.steam_path.insert(0, str(steamapps))

    monkeypatch.setattr(app, "run_task", lambda label, fn, done, *a: done(fn()))
    monkeypatch.setattr(gui.steam, "fetch_steam_app_info", lambda appid: {
        "name": "Toxic Commando", "installdir": "Toxic Commando",
        "executable": "Game.exe", "depot_id": None,
    })
    created = []

    def fake_create(faker, path, executable):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake")
        created.append(path)
        return True

    monkeypatch.setattr(gui.steam, "create_steam_fake_exe", fake_create)
    monkeypatch.setattr(app.faker, "launch_executable", lambda path, **kw: _LiveProc())
    confirmations = []
    monkeypatch.setattr(gui.messagebox, "askyesno",
                        lambda *a, **kw: confirmations.append(a) or False)

    before = len(app.quests.quests)
    app.quest_steam_launch()
    try:
        assert confirmations == []
        exe = steamapps / "common/Toxic Commando/Game.exe"
        assert created == [exe]
        assert exe.exists()
        manifest = steamapps / "appmanifest_2157830.acf"
        assert '"StateFlags"\t\t"4"' in manifest.read_text(encoding="utf-8")
        assert len(app.quests.quests) == before + 1
        log = app.log_text.get("1.0", "end")
        assert "Launched Toxic Commando through Steam" in log
        assert "Delete the manifest from Steam Quest when you are done." in log

        quest = app.quests.quests[-1]
        assert quest.cleanup_extra == ()
        app.quests.stop(quest)
        assert not exe.exists()
        assert manifest.exists()
    finally:
        for quest in app.quests.quests[before:]:
            app.quests.remove(quest)


def test_unsupported_quest_is_blocked(app, board, monkeypatch):
    load_board(app, board)
    app.quest_desktop_only.set(False)
    app._set_quest_region("DE")
    app._refresh_quest_list()

    for index in range(app.quest_list.size()):
        if "Video Quest" in app.quest_list.get(index):
            app.quest_list.selection_clear(0, "end")
            app.quest_list.selection_set(index)
            break
    app._quest_selection_changed()

    confirmations = []
    monkeypatch.setattr(gui.messagebox, "askyesno",
                        lambda *a, **kw: confirmations.append(a) or False)
    app.quest_launch()

    assert not app.quest_launch_btn.enabled
    assert confirmations == []


def test_unresolved_app_id_is_blocked(app, monkeypatch):
    board = QuestBoard(
        quests=(make_quest("missing", "Missing Game", "999", is_global=True),),
        regions=tuple(sorted(KNOWN)),
        fetched_at=NOW,
    )
    load_board(app, board)
    app.quest_list.selection_set(0)
    app._quest_selection_changed()

    confirmations = []
    monkeypatch.setattr(gui.messagebox, "askyesno",
                        lambda *a, **kw: confirmations.append(a) or False)
    app.quest_launch()

    assert "Not in the game database" in app.quest_detail_var.get()
    assert not app.quest_launch_btn.enabled
    assert confirmations == []


def test_find_game_opens_database(app, board):
    load_board(app, board)
    app.quest_list.selection_set(0)
    app._quest_selection_changed()

    app.quest_find_game()

    assert app.current == "database"
    assert app.db_query.get() == app.quest_board_results[0].app_name


def test_quest_list_binds_x11_scroll_and_handles_scroll_events(app, monkeypatch):
    assert app.quest_list.bind("<Button-4>")
    assert app.quest_list.bind("<Button-5>")
    assert app.quest_list.bind("<MouseWheel>")

    scrolled = []
    monkeypatch.setattr(app.quest_list, "yview_scroll", lambda n, what: scrolled.append((n, what)))

    assert app._scroll_quest_list(SimpleNamespace(num=4, delta=0)) == "break"
    assert app._scroll_quest_list(SimpleNamespace(num=5, delta=0)) == "break"
    assert app._scroll_quest_list(SimpleNamespace(num=0, delta=-120)) == "break"
    assert app._scroll_quest_list(SimpleNamespace(num=0, delta=1)) == "break"
    assert scrolled == [(-1, "units"), (1, "units"), (1, "units"), (-1, "units")]

    monkeypatch.setattr(gui.sys, "platform", "linux")
    assert "tray" not in app._keep_running_hint().lower()
    assert "minimized" in app._keep_running_hint().lower()
