"""Tests for the shared Quest Board launch core (no Tk, no network)."""

from pathlib import Path

import pytest

from orbifier import config, quest_launch
from orbifier.quest_board import QuestInfo, RegionAvailability
from orbifier.quest_launch import QuestLaunchError, launch_desktop, launch_steam
from orbifier.quests import QuestTracker


def make_quest(*, app_id="111", steam_app_id="", supported=True, target_seconds=None):
    return QuestInfo(
        quest_ids=("1",),
        name="Test Quest",
        app_name="Test Game",
        app_id=app_id,
        reward="100 Orbs",
        tasks=frozenset({"PLAY_ON_DESKTOP"} if supported else {"WATCH_VIDEO"}),
        starts_at=None,
        expires_at=None,
        availability=RegionAvailability(True, frozenset(), frozenset()),
        steam_app_id=steam_app_id,
        target_seconds=target_seconds,
    )


class LiveProc:
    def poll(self):
        return None


class FakeDB:
    def __init__(self, game=None):
        self.game = game if game is not None else {
            "id": "111",
            "name": "Test Game",
            "executables": [{"os": "win32", "name": "game.exe"}],
        }

    def get_game_by_app_id(self, app_id):
        if self.game and str(self.game["id"]) == str(app_id):
            return self.game
        return None

    def get_win32_executable(self, game):
        for exe in game.get("executables", []):
            if exe.get("os") == "win32":
                return exe["name"]
        return None


class FakeFaker:
    def __init__(self, tmp_path, live=True):
        self.desktop_path = tmp_path / "Desktop"
        self.live = live
        self.created = []
        self.deleted = []
        self.launched = []
        self.helpers = set()

    def game_path(self, exe_name, output_dir=None):
        base = Path(output_dir).expanduser() if output_dir else (
            self.desktop_path / config.FAKE_EXE_DIR
        )
        return base / exe_name

    def create_fake_game(self, exe_name, output_dir=None):
        path = self.game_path(exe_name, output_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake")
        self.created.append(path)
        return path

    def launch_executable(self, path, **kwargs):
        self.launched.append((path, kwargs))
        return LiveProc() if self.live else None

    def delete_fake_game(self, exe_name, output_dir=None):
        path = self.game_path(exe_name, output_dir)
        path.unlink(missing_ok=True)
        self.deleted.append((exe_name, output_dir))
        return {}

    def owned_helpers(self, parent):
        return set(self.helpers)


def test_launch_quest_dispatches_and_rejects_unknown_modes(monkeypatch):
    calls = []
    monkeypatch.setattr(
        quest_launch, "launch_desktop",
        lambda *a, **kw: calls.append(("desktop", a, kw)) or "desktop-result",
    )
    monkeypatch.setattr(
        quest_launch, "launch_steam",
        lambda *a, **kw: calls.append(("steam", a, kw)) or "steam-result",
    )
    quest = make_quest()

    result = quest_launch.launch_quest(
        quest, "desktop", db="DB", faker="FAKER", output_dir="OUT",
        minutes=5, tracker="TRACKER",
    )
    assert result == "desktop-result"
    assert calls[0][1] == (quest, "DB", "FAKER", "OUT")
    assert calls[0][2] == {"minutes": 5, "auto_close": None, "tracker": "TRACKER"}

    result = quest_launch.launch_quest(
        quest, "steam", faker="FAKER", steam_path="STEAM", minutes=10,
    )
    assert result == "steam-result"
    assert calls[1][1] == (quest, "STEAM", "FAKER")
    assert calls[1][2] == {
        "minutes": 10, "auto_close": None,
        "manifest_mode": "installed", "cleanup_manifest": False,
        "tracker": None,
    }

    with pytest.raises(QuestLaunchError, match="Unknown Quest Board launch mode"):
        quest_launch.launch_quest(quest, "bogus", faker="FAKER")


def test_desktop_launch_creates_starts_and_tracks(tmp_path):
    faker = FakeFaker(tmp_path)
    tracker = QuestTracker(60)
    result = launch_desktop(
        make_quest(), FakeDB(), faker, tmp_path / "out",
        minutes=5, auto_close=False, tracker=tracker,
    )

    exe = tmp_path / "out" / "game.exe"
    assert result.kind == "desktop"
    assert result.name == "Test Game"
    assert result.exe_path == exe
    assert exe.read_bytes() == b"fake"
    assert result.duration_s == 300
    assert result.minutes == 5
    assert result.auto_close is False
    assert faker.launched[0][0] == exe
    assert len(tracker.quests) == 1
    quest = tracker.quests[0]
    assert quest.exe_path == exe
    assert quest.duration == 300
    assert quest.auto_close is False
    assert quest.cleanup_root == (tmp_path / "out").resolve()

    tracker.stop(quest)
    assert not exe.exists()


def test_desktop_launch_uses_config_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "QUEST_MINUTES", 7)
    monkeypatch.setattr(config, "AUTO_CLOSE", False)
    faker = FakeFaker(tmp_path)

    result = launch_desktop(make_quest(), FakeDB(), faker)

    assert result.minutes == 7
    assert result.auto_close is False
    assert result.exe_path == faker.desktop_path / config.FAKE_EXE_DIR / "game.exe"


def test_desktop_launch_missing_game_does_not_create(tmp_path):
    faker = FakeFaker(tmp_path)
    with pytest.raises(QuestLaunchError, match="not in the game database"):
        launch_desktop(make_quest(app_id="999"), FakeDB(), faker, tmp_path / "out")
    assert faker.created == []


def test_desktop_launch_failed_start_removes_placeholder(tmp_path):
    faker = FakeFaker(tmp_path, live=False)
    with pytest.raises(QuestLaunchError, match="did not start"):
        launch_desktop(make_quest(), FakeDB(), faker, tmp_path / "out")
    assert faker.deleted == [("game.exe", tmp_path / "out")]
    assert not (tmp_path / "out" / "game.exe").exists()


def test_desktop_launch_rejects_unsupported_quest(tmp_path):
    with pytest.raises(QuestLaunchError, match="desktop quests"):
        launch_desktop(make_quest(supported=False), FakeDB(), FakeFaker(tmp_path), tmp_path)


def test_steam_launch_writes_manifest_and_tracks(tmp_path, monkeypatch):
    faker = FakeFaker(tmp_path)
    steam_path = tmp_path / "Steam"
    (steam_path / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_launch.steam, "fetch_steam_app_info", lambda appid: {
        "name": "Steam Game",
        "installdir": "Steam Game",
        "executable": "Bin/game.exe",
        "depot_id": "999",
    })

    def fake_create(faker_arg, path, executable):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake")
        return True

    monkeypatch.setattr(quest_launch.steam, "create_steam_fake_exe", fake_create)
    tracker = QuestTracker(60)
    result = launch_steam(
        make_quest(steam_app_id="12345"), steam_path, faker,
        minutes=10, cleanup_manifest=True, tracker=tracker,
    )

    fake_exe = steam_path / "steamapps/common/Steam Game/Bin/game.exe"
    manifest = steam_path / "steamapps/appmanifest_12345.acf"
    assert result.kind == "steam"
    assert result.name == "Steam Game"
    assert result.steam_app_id == 12345
    assert result.exe_path == fake_exe
    assert result.manifest_path == manifest
    assert fake_exe.read_bytes() == b"fake"
    assert '"StateFlags"\t\t"4"' in manifest.read_text(encoding="utf-8")
    assert len(tracker.quests) == 1
    assert tracker.quests[0].cleanup_root == (
        steam_path / "steamapps/common"
    ).resolve()
    assert tracker.quests[0].cleanup_extra == (manifest,)

    tracker.stop(tracker.quests[0])
    assert not fake_exe.exists()
    assert not manifest.exists()


def test_steam_launch_keeps_manifest_without_the_console_opt_in(tmp_path, monkeypatch):
    faker = FakeFaker(tmp_path)
    steam_path = tmp_path / "Steam"
    (steam_path / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_launch.steam, "fetch_steam_app_info", lambda appid: {
        "name": "Steam Game",
        "installdir": "Steam Game",
        "executable": "game.exe",
        "depot_id": None,
    })

    def fake_create(faker_arg, path, executable):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake")
        return True

    monkeypatch.setattr(quest_launch.steam, "create_steam_fake_exe", fake_create)
    tracker = QuestTracker(60)
    launch_steam(make_quest(steam_app_id="12345"), steam_path, faker, tracker=tracker)

    fake_exe = steam_path / "steamapps/common/Steam Game/game.exe"
    manifest = steam_path / "steamapps/appmanifest_12345.acf"
    assert tracker.quests[0].cleanup_extra == ()

    tracker.stop(tracker.quests[0])
    assert not fake_exe.exists()
    assert manifest.exists()


def test_steam_launch_requires_a_store_link(tmp_path):
    with pytest.raises(QuestLaunchError, match="no Steam store link"):
        launch_steam(make_quest(), tmp_path, FakeFaker(tmp_path))


def test_steam_launch_requires_an_existing_library(tmp_path):
    with pytest.raises(QuestLaunchError, match="Steam library not found"):
        launch_steam(make_quest(steam_app_id="12345"), tmp_path / "missing",
                     FakeFaker(tmp_path))


def test_steam_failed_start_rolls_the_setup_back(tmp_path, monkeypatch):
    faker = FakeFaker(tmp_path, live=False)
    steam_path = tmp_path / "Steam"
    (steam_path / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_launch.steam, "fetch_steam_app_info", lambda appid: {
        "name": "Steam Game",
        "installdir": "Steam Game",
        "executable": "game.exe",
        "depot_id": None,
    })

    def fake_create(faker_arg, path, executable):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake")
        return True

    monkeypatch.setattr(quest_launch.steam, "create_steam_fake_exe", fake_create)
    deleted = []
    monkeypatch.setattr(
        quest_launch.steam, "delete_steam_game",
        lambda path, appid, installdir, executable: deleted.append(
            (path, appid, installdir, executable)
        ),
    )

    with pytest.raises(QuestLaunchError, match="did not start"):
        launch_steam(make_quest(steam_app_id="12345"), steam_path, faker)

    assert deleted == [(steam_path, 12345, "Steam Game", "game.exe")]


def test_steam_launch_uses_discord_db_when_steam_reports_launcher(tmp_path, monkeypatch):
    faker = FakeFaker(tmp_path)
    steam_path = tmp_path / "Steam"
    (steam_path / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_launch.steam, "fetch_steam_app_info", lambda appid: {
        "name": "Warframe",
        "installdir": "Warframe",
        "executable": "Tools/Launcher.exe",
        "depot_id": None,
    })

    def fake_create(faker_arg, path, executable):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake")
        return True

    monkeypatch.setattr(quest_launch.steam, "create_steam_fake_exe", fake_create)
    db = FakeDB({
        "id": "1402418586244612216",
        "name": "Warframe",
        "executables": [{"os": "win32", "name": "warframe.exe"}],
    })
    result = quest_launch.launch_quest(
        make_quest(app_id="1402418586244612216", steam_app_id="230410"),
        "steam",
        db=db,
        faker=faker,
        steam_path=steam_path,
    )
    assert result.exe_path == steam_path / "steamapps/common/Warframe/warframe.exe"


def test_steam_launch_for_marathon_creates_marathon_exe(tmp_path, monkeypatch):
    faker = FakeFaker(tmp_path)
    steam_path = tmp_path / "Steam"
    (steam_path / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_launch.steam, "fetch_steam_app_info", lambda appid: {
        "name": "Marathon",
        "installdir": "Marathon",
        "executable": "MarathonLauncher.exe",
        "depot_id": None,
    })

    def fake_create(faker_arg, path, executable):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake")
        return True

    monkeypatch.setattr(quest_launch.steam, "create_steam_fake_exe", fake_create)
    result = launch_steam(
        make_quest(app_id="1451409609632911453", steam_app_id="3065800"),
        steam_path,
        faker,
    )
    assert result.exe_path == steam_path / "steamapps/common/Marathon/Marathon.exe"


def test_desktop_and_steam_auto_use_quest_target_seconds_when_minutes_none(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(config, "QUEST_MINUTES", 20)
    faker = FakeFaker(tmp_path)

    desktop_res = launch_desktop(
        make_quest(target_seconds=900), FakeDB(), faker, tmp_path / "out",
    )
    assert desktop_res.minutes == 15.0
    assert desktop_res.duration_s == 900.0
    assert "control_file" not in faker.launched[0][1]

    # Explicit minutes still overrides target_seconds
    override_res = launch_desktop(
        make_quest(target_seconds=900), FakeDB(), faker, tmp_path / "out", minutes=5,
    )
    assert override_res.minutes == 5.0
    assert override_res.duration_s == 300.0

    # Steam launch also auto-uses quest.target_seconds when minutes=None
    steam_path = tmp_path / "Steam"
    (steam_path / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_launch.steam, "fetch_steam_app_info", lambda appid: {
        "name": "Steam Game", "installdir": "Steam Game",
        "executable": "game.exe", "depot_id": None,
    })
    monkeypatch.setattr(
        quest_launch.steam, "create_steam_fake_exe",
        lambda faker_arg, path, executable: (
            path.parent.mkdir(parents=True, exist_ok=True),
            path.write_bytes(b"fake"),
        ) and True,
    )
    steam_res = launch_steam(
        make_quest(steam_app_id="12345", target_seconds=600), steam_path, faker,
    )
    assert steam_res.minutes == 10.0
    assert steam_res.duration_s == 600.0

    # Falls back to config.QUEST_MINUTES when target_seconds is None
    steam_fallback = launch_steam(
        make_quest(steam_app_id="12345", target_seconds=None), steam_path, faker,
    )
    assert steam_fallback.minutes == 20.0
    assert steam_fallback.duration_s == 1200.0


def test_control_file_forwarded_to_faker_tracker_and_result(tmp_path, monkeypatch):
    faker = FakeFaker(tmp_path)
    tracker = QuestTracker(60)
    cf = tmp_path / "ctrl" / "quest.json"

    res = quest_launch.launch_quest(
        make_quest(target_seconds=900),
        "desktop",
        db=FakeDB(),
        faker=faker,
        output_dir=tmp_path / "out",
        tracker=tracker,
        control_file=cf,
    )
    assert res.control_file == cf
    assert res.started is not None
    assert faker.launched[0][1]["control_file"] == cf
    assert tracker.quests[0].control_file == cf
    assert tracker.quests[0].wall_started == res.started

    steam_path = tmp_path / "Steam"
    (steam_path / "steamapps").mkdir(parents=True)
    monkeypatch.setattr(quest_launch.steam, "fetch_steam_app_info", lambda appid: {
        "name": "Steam Game", "installdir": "Steam Game",
        "executable": "game.exe", "depot_id": None,
    })
    monkeypatch.setattr(
        quest_launch.steam, "create_steam_fake_exe",
        lambda faker_arg, path, executable: (
            path.parent.mkdir(parents=True, exist_ok=True),
            path.write_bytes(b"fake"),
        ) and True,
    )
    cf_steam = tmp_path / "ctrl" / "steam.json"
    sres = quest_launch.launch_quest(
        make_quest(steam_app_id="12345", target_seconds=300),
        "steam",
        faker=faker,
        steam_path=steam_path,
        tracker=tracker,
        control_file=cf_steam,
    )
    assert sres.control_file == cf_steam
    assert sres.started is not None
    assert faker.launched[1][1]["control_file"] == cf_steam
    assert tracker.quests[1].control_file == cf_steam
    assert tracker.quests[1].wall_started == sres.started
