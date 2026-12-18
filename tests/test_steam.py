"""Tests for steam.py – pure functions only (no network calls)."""

from pathlib import Path
import sys
import pytest
from orbifier import faker, steam

from orbifier.steam import (
    _pick_windows_exe, sanitize_installdir, steam_app_id_from_link,
    steam_fake_exe_path, manual_steam_info,
)
from orbifier.textmatch import match_score, normalize, NO_MATCH, EXACT


class TestSanitize:
    def test_strips_trademarks_and_colon(self):
        assert sanitize_installdir("Call of Duty®: Modern Warfare™ 4") == "Call of Duty Modern Warfare 4"

    def test_invalid_chars_and_trailing_dots(self):
        assert sanitize_installdir('A<b>c|d?e*"f. ') == "A b c d e f"

    def test_empty_falls_back(self):
        assert sanitize_installdir("™®:?", "App1") == "App1"

    def test_reserved_name(self):
        assert sanitize_installdir("CON") == "_CON"

    def test_preserves_double_spaces(self, tmp_path):
        assert sanitize_installdir("Foo  Bar") == "Foo  Bar"
        steam_root = Path("C:/Steam") if sys.platform == "win32" else tmp_path / "Steam"
        p = steam_fake_exe_path(steam_root, "Foo  Bar", "sub  dir/game.exe")
        assert p == steam_root / "steamapps/common/Foo  Bar/sub  dir/game.exe"

    def test_invalid_char_replacement_does_not_collapse_existing_spaces(self):
        # invalid chars adjacent to spaces do not introduce extra collapsing
        assert sanitize_installdir("A:  B") == "A  B"
        assert sanitize_installdir("A :B") == "A B"

    def test_fake_exe_path_valid(self, tmp_path):
        steam_root = Path("C:/Steam") if sys.platform == "win32" else tmp_path / "Steam"
        p = steam_fake_exe_path(steam_root, "Call of Duty®: Modern Warfare™ 4", "Game.exe")
        assert p.parent.name == "Call of Duty Modern Warfare 4"
        tail = str(p)[len(str(steam_root)):]
        assert ":" not in tail

class TestManualSteamInfo:
    def test_builds_info_from_typed_values(self):
        info = manual_steam_info("2399830", "ARK Survival Ascended",
                                 "ShooterGame\\Binaries\\Win64\\ArkAscended.exe", "ARK: Survival Ascended")
        assert info == {
            "name": "ARK: Survival Ascended",
            "installdir": "ARK Survival Ascended",
            "executable": "ShooterGame/Binaries/Win64/ArkAscended.exe",
            "depot_id": None,
        }

    def test_name_defaults_to_app_id(self):
        assert manual_steam_info(42, "Foo", "foo.exe")["name"] == "App 42"
        assert manual_steam_info(42, "Foo", "foo.exe", "  ")["name"] == "App 42"

    def test_installdir_is_sanitized_and_double_spaces_kept(self):
        assert manual_steam_info(1, "Yu-Gi-Oh!  Master Duel", "a.exe")["installdir"] == "Yu-Gi-Oh!  Master Duel"
        assert manual_steam_info(1, "A: B", "a.exe")["installdir"] == "A B"

    @pytest.mark.parametrize("appid", ["", "abc", "0", "-5", None])
    def test_rejects_bad_app_id(self, appid):
        with pytest.raises(ValueError):
            manual_steam_info(appid, "Foo", "foo.exe")

    def test_requires_install_dir_and_exe(self):
        with pytest.raises(ValueError):
            manual_steam_info(1, "  ", "foo.exe")
        with pytest.raises(ValueError):
            manual_steam_info(1, "Foo", "")


class TestSteamLink:
    def test_store_link_returns_app_id(self):
        assert steam_app_id_from_link(
            "https://store.steampowered.com/app/2157830/Toxic_Commando/"
        ) == "2157830"

    def test_non_steam_or_missing_link_returns_blank(self):
        assert steam_app_id_from_link("https://www.minecraft.net/en-us") == ""
        assert steam_app_id_from_link(None) == ""
        assert steam_app_id_from_link("") == ""


class TestTextMatch:
    def test_normalize(self):
        assert normalize("Call of Duty®: Modern-Warfare™ 4") == "call of duty modern warfare 4"

    def test_punctuation_insensitive_exact(self):
        assert match_score("call of duty modern warfare 4", "Call of Duty®: Modern Warfare® 4") == EXACT

    def test_compact_match(self):
        assert match_score("spiderman", "Marvel's Spider-Man") != NO_MATCH

    def test_non_adjacent_words(self):
        assert match_score("cod warfare", "COD: Modern Warfare") != NO_MATCH

    def test_no_match(self):
        assert match_score("fortnite", "Minecraft") == NO_MATCH


class TestPickWindowsExe:
    def test_finds_first_windows_exe(self):
        launch = {
            "0": {
                "executable": "game.exe",
                "config": {"oslist": "windows"},
            },
            "1": {
                "executable": "game_server.exe",
                "config": {"oslist": "windows"},
            },
        }
        assert _pick_windows_exe(launch) == "game.exe"

    def test_skips_non_windows(self):
        launch = {
            "0": {
                "executable": "game.app",
                "config": {"oslist": "macos"},
            },
            "1": {
                "executable": "game.exe",
                "config": {"oslist": "windows"},
            },
        }
        assert _pick_windows_exe(launch) == "game.exe"

    def test_skips_non_exe(self):
        launch = {
            "0": {
                "executable": "game.sh",
                "config": {"oslist": "windows"},
            },
        }
        assert _pick_windows_exe(launch) is None

    def test_empty_launch(self):
        assert _pick_windows_exe({}) is None

    def test_skips_launcher_and_picks_real_exe(self):
        launch = {
            "1": {"executable": "redprelauncher.exe", "type": "default", "config": {"oslist": "windows"}},
            "2": {"executable": r"bin\x64\Cyberpunk2077.exe", "type": "default"},
            "3": {"executable": "Cyberpunk2077.app", "config": {"oslist": "macos"}},
        }
        assert _pick_windows_exe(launch) == "bin/x64/Cyberpunk2077.exe"

    def test_skips_anticheat_and_bonus_extras(self):
        launch = {
            "0": {"executable": "Game/start_protected_game.exe", "type": "default"},
            "1": {"executable": "ArtbookOST/ELDEN RING Digital Artbook & Soundtrack.exe"},
            "2": {"executable": "AdvGuide/ELDEN RING Adventure Guide.exe"},
        }
        assert _pick_windows_exe(launch) is None

    def test_sorts_launch_keys_numerically_and_ranks_release_before_dev(self):
        launch = {
            "0": {"executable": "start_protected_game.exe", "type": "default", "config": {"oslist": "windows"}},
            "7": {"executable": r"bin\dev\game_dev.exe", "type": "option1", "config": {"oslist": "windows"}},
            "8": {"executable": r"bin\release\game_release.exe", "type": "option3", "config": {"oslist": "windows"}},
            "9": {"executable": r"bin\profile\game_profile.exe", "type": "option2", "config": {"oslist": "windows"}},
        }
        assert _pick_windows_exe(launch) == "bin/release/game_release.exe"

        numeric = {
            "10": {"executable": "later.exe", "config": {"oslist": "windows"}},
            "2": {"executable": "earlier.EXE", "config": {"oslist": "windows"}},
        }
        assert _pick_windows_exe(numeric) == "earlier.EXE"

    def test_deprioritizes_dlc_and_beta_launch_entries(self):
        launch = {
            "0": {"executable": "dlc_tool.exe", "config": {"oslist": "windows", "ownsdlc": "999"}},
            "1": {"executable": "beta_client.exe", "config": {"oslist": "windows", "betakey": "beta"}},
            "2": {"executable": "game.exe", "config": {"oslist": "windows"}},
        }
        assert _pick_windows_exe(launch) == "game.exe"


class TestCustomSteamSetup:
    def test_cli_fc27_setup_writes_matching_manifest_and_executable(self, tmp_path, monkeypatch):
        monkeypatch.setattr(steam, "_resolve_steam_path", lambda: tmp_path / "steamapps")
        monkeypatch.setattr(steam, "fetch_steam_app_info", lambda appid: {
            "name": "EA SPORTS FC™ 27", "installdir": "EA SPORTS FC 27",
            "executable": "fc27.exe", "depot_id": None})
        answers = iter([
            "4080220",
            "e", "EA SPORTS FC 27", r"..\EA SPORTS FC 27\fc27.exe", "",
            "l",
            "b",
        ])
        monkeypatch.setattr("builtins.input", lambda *a: next(answers))
        monkeypatch.setattr(steam, "loading_animation", lambda *a: None)
        launched = []

        class Placeholder:
            def copy_exe_to(self, path):
                path.parent.mkdir(parents=True)
                path.write_bytes(b"test placeholder")

            def launch_executable(self, path):
                launched.append(path)
                return object()

        steam.steam_quest_mode(Placeholder())
        expected = tmp_path / "steamapps/common/EA SPORTS FC 27/fc27.exe"
        assert launched == [expected]
        assert expected.read_bytes() == b"test placeholder"
        manifest = tmp_path / "steamapps/appmanifest_4080220.acf"
        assert '"StateFlags"\t\t"4"' in manifest.read_text(encoding="utf-8")

    def test_cli_can_override_detected_library(self, tmp_path, monkeypatch):
        detected = tmp_path / "Steam"
        (detected / "steamapps").mkdir(parents=True)
        chosen = tmp_path / "OtherLibrary"
        (chosen / "steamapps").mkdir(parents=True)
        monkeypatch.setattr(steam, "get_steam_path", lambda: detected)
        monkeypatch.setattr("builtins.input", lambda *a: str(chosen))
        assert steam._resolve_steam_path() == chosen

    def test_cli_rejects_a_missing_typed_library(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(steam, "get_steam_path", lambda: None)
        missing = tmp_path / "MissingLibrary"
        monkeypatch.setattr("builtins.input", lambda *a: str(missing))
        assert steam._resolve_steam_path() is None
        assert "Steam library not found" in capsys.readouterr().out

    def test_cli_rejects_a_folder_without_steamapps(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(steam, "get_steam_path", lambda: None)
        folder = tmp_path / "Documents"
        folder.mkdir()
        monkeypatch.setattr("builtins.input", lambda *a: str(folder))
        assert steam._resolve_steam_path() is None
        assert "Steam library not found" in capsys.readouterr().out

    def test_fc27_metadata_uses_actual_exe(self, monkeypatch):
        monkeypatch.setattr(steam, "loading_animation", lambda *a: None)
        monkeypatch.setattr(steam, "fetch_json", lambda *a: {
            "data": {"4080220": {"common": {"name": "EA SPORTS FC™ 27"},
                "config": {"installdir": "EA SPORTS FC 27", "launch": {
                    "0": {"executable": "link2ea://launch"}}}}}})
        assert steam.fetch_steam_app_info(4080220)["executable"] == "fc27.exe"

    @pytest.mark.parametrize("appid,installdir", [
        (3065800, "Marathon"),
        (4254230, "Marathon Server Slam"),
    ])
    def test_marathon_metadata_uses_marathon_exe_instead_of_launcher(self, monkeypatch, appid, installdir):
        monkeypatch.setattr(steam, "loading_animation", lambda *a: None)
        monkeypatch.setattr(steam, "fetch_json", lambda *a: {
            "data": {str(appid): {"common": {"name": installdir},
                "config": {"installdir": installdir, "launch": {
                    "0": {"executable": "MarathonLauncher.exe", "config": {"oslist": "windows"}}}}}}})
        assert steam.fetch_steam_app_info(appid)["executable"] == "Marathon.exe"

    def test_generic_launcher_only_steam_app_derives_game_exe(self, monkeypatch):
        monkeypatch.setattr(steam, "loading_animation", lambda *a: None)
        monkeypatch.setattr(steam, "fetch_json", lambda *a: {
            "data": {"999001": {"common": {"name": "Starbound Saga"},
                "config": {"installdir": "Starbound Saga Playtest", "launch": {
                    "0": {"executable": "StarboundSagaLauncher.exe", "config": {"oslist": "windows"}}}}}}})
        assert steam.fetch_steam_app_info(999001)["executable"] == "StarboundSaga.exe"

    def test_unrelated_launcher_prefix_falls_back_to_installdir(self, monkeypatch):
        monkeypatch.setattr(steam, "loading_animation", lambda *a: None)
        monkeypatch.setattr(steam, "fetch_json", lambda *a: {
            "data": {"1086940": {"common": {"name": "Baldur's Gate 3"},
                "config": {"installdir": "Baldurs Gate 3", "launch": {
                    "0": {"executable": r"Launcher\LariLauncher.exe", "config": {"oslist": "windows"}}}}}}})
        assert steam.fetch_steam_app_info(1086940)["executable"] == "Baldurs Gate 3.exe"

    def test_resolve_steam_executable_prefers_discord_db_and_keeps_matching_subpath(self):
        from orbifier.discord_db import DiscordGamesDB
        db = object.__new__(DiscordGamesDB)
        db.games = [
            {
                "id": "hd2",
                "name": "HELLDIVERS 2",
                "executables": [{"os": "win32", "name": "bin/helldivers2.exe"}],
                "third_party_skus": [{"distributor": "steam", "id": "553850"}],
            },
            {
                "id": "wwm",
                "name": "Where Winds Meet",
                "executables": [{"os": "win32", "name": "wwm.exe"}],
                "third_party_skus": [{"distributor": "steam", "id": "3564740"}],
            },
            {
                "id": "squad",
                "name": "Squad",
                "executables": [
                    {"os": "win32", "name": "squad/squad_launcher.exe", "is_launcher": True},
                    {"os": "win32", "name": "squad/squadgame/binaries/win64/squadgame.exe", "is_launcher": False},
                ],
                "third_party_skus": [{"distributor": "steam", "id": "393380"}],
            },
        ]

        # Mismatching SteamCMD exe -> Discord DB wins
        assert steam.resolve_steam_executable(
            553850,
            {"installdir": "Helldivers 2", "executable": "bin/release/stingray_win64_release.exe"},
            db=db,
        ) == "bin/helldivers2.exe"

        # Matching basename -> preserve SteamCMD's exact relative path
        assert steam.resolve_steam_executable(
            3564740,
            {"installdir": "Where Winds Meet", "executable": "Engine/Binaries/Win64r/wwm.exe"},
            db=db,
        ) == "Engine/Binaries/Win64r/wwm.exe"

        # Redundant leading <installdir>/ from Discord DB is stripped
        assert steam.resolve_steam_executable(
            393380,
            {"installdir": "Squad", "executable": "Squad.exe"},
            db=db,
        ) == "squadgame/binaries/win64/squadgame.exe"

    def test_parent_relative_path_does_not_duplicate_folder(self, tmp_path):
        target = steam_fake_exe_path(tmp_path, "EA SPORTS FC 27",
                                     r"..\EA SPORTS FC 27\fc27.exe")
        assert target == tmp_path / "steamapps/common/EA SPORTS FC 27/fc27.exe"

    @pytest.mark.parametrize("exe", ["../../outside.exe", "../Other/game.exe",
                                      "C:/outside.exe", "//server/share/game.exe"])
    def test_rejects_path_outside_install_directory(self, tmp_path, exe):
        with pytest.raises(ValueError):
            steam_fake_exe_path(tmp_path, "Game", exe)

    def test_accepts_steamapps_or_library_root(self, tmp_path):
        expected = tmp_path / "steamapps/common/Game/game.exe"
        assert steam_fake_exe_path(tmp_path / "steamapps", "Game", "game.exe") == expected

    def test_minimal_installed_manifest_matches_instructions(self, tmp_path):
        path = steam.generate_appmanifest(4080220, "EA SPORTS FC™ 27", "EA SPORTS FC 27",
                                          tmp_path / "steamapps", manifest_mode="installed")
        assert path == tmp_path / "steamapps/appmanifest_4080220.acf"
        content = path.read_text(encoding="utf-8")
        assert '"StateFlags"\t\t"4"' in content
        assert '"name"\t\t"EA SPORTS FC™ 27"' in content
        assert '"installdir"\t\t"EA SPORTS FC 27"' in content
        assert "StagedDepots" not in content

    def test_legacy_manifest_is_still_available(self, tmp_path):
        path = steam.generate_appmanifest(123, "Game", "Game", tmp_path)
        assert '"StateFlags"\t\t"1026"' in path.read_text()

    def test_overwrites_existing_manifest(self, tmp_path):
        path = tmp_path / "steamapps/appmanifest_123.acf"
        path.parent.mkdir()
        path.write_text("existing installation")
        manifest = steam.generate_appmanifest(123, "Game", "Game", tmp_path)
        assert manifest == path
        assert '"appid"\t\t"123"' in path.read_text()
        assert "existing installation" not in path.read_text()

    @staticmethod
    def _write_source_helpers(fake_exe):
        """Write the shared runtime folder and helper files for a fake exe."""
        runtime_dir = faker._source_runtime_dir(fake_exe.parent)
        runtime_dir.mkdir(parents=True, exist_ok=True)
        (runtime_dir / "python3.dll").write_bytes(b"runtime")
        (runtime_dir / faker.RUNTIME_MARKER).write_text("orbifier runtime\n")
        timer = fake_exe.parent / faker.TIMER_SCRIPT
        timer.write_text(faker._TIMER_PYW_CODE, encoding="utf-8")
        cfg_text = faker._source_pyvenv_text()
        assert cfg_text is not None
        cfg = fake_exe.parent / faker.PYVENV_CFG
        cfg.write_text(cfg_text, encoding="utf-8")
        return runtime_dir, timer, cfg

    def test_delete_steam_game(self, tmp_path):
        manifest = steam.generate_appmanifest(123, "Game", "GameDir", tmp_path)
        fake_exe = tmp_path / "steamapps/common/GameDir/game.exe"
        fake_exe.parent.mkdir(parents=True, exist_ok=True)
        fake_exe.write_bytes(b"placeholder")
        runtime_dir, timer, cfg = self._write_source_helpers(fake_exe)

        res = steam.delete_steam_game(tmp_path, 123, "GameDir", "game.exe")
        assert res["manifest"][1] is True
        assert res["executable"][1] is True
        assert not manifest.exists()
        assert not fake_exe.exists()
        assert not timer.exists()
        assert not cfg.exists()
        assert not runtime_dir.exists()
        assert not (tmp_path / "steamapps/common/GameDir").exists()

    def test_delete_keeps_runtime_while_another_fake_remains(self, tmp_path):
        steam.generate_appmanifest(123, "Game", "GameDir", tmp_path)
        fake_exe = tmp_path / "steamapps/common/GameDir/game.exe"
        fake_exe.parent.mkdir(parents=True, exist_ok=True)
        fake_exe.write_bytes(b"placeholder")
        runtime_dir, timer, cfg = self._write_source_helpers(fake_exe)
        other = fake_exe.parent / "other.exe"
        other.write_bytes(b"another fake")

        res = steam.delete_steam_game(tmp_path, 123, "GameDir", "game.exe")

        assert res["executable"][1] is True
        assert not fake_exe.exists()
        assert other.exists()
        assert runtime_dir.is_dir()
        assert (runtime_dir / "python3.dll").exists()
        assert not timer.exists()
        assert not cfg.exists()

    def test_delete_preserves_loose_user_runtime_files(self, tmp_path):
        steam.generate_appmanifest(123, "Game", "GameDir", tmp_path)
        fake_exe = tmp_path / "steamapps/common/GameDir/game.exe"
        fake_exe.parent.mkdir(parents=True, exist_ok=True)
        fake_exe.write_bytes(b"placeholder")
        loose = [fake_exe.parent / "python3.dll", fake_exe.parent / "zlib1.dll"]
        for path in loose:
            path.write_bytes(b"user runtime")
        user_timer = fake_exe.parent / faker.TIMER_SCRIPT
        user_timer.write_text("unrelated user file", encoding="utf-8")

        res = steam.delete_steam_game(tmp_path, 123, "GameDir", "game.exe")

        assert res["executable"][1] is True
        assert not fake_exe.exists()
        assert all(path.exists() for path in loose)
        assert user_timer.read_text(encoding="utf-8") == "unrelated user file"

    def test_normalises_backslashes(self):
        launch = {
            "0": {
                "executable": "Bin\\Win64\\game.exe",
                "config": {"oslist": "windows"},
            },
        }
        assert _pick_windows_exe(launch) == "Bin/Win64/game.exe"

    def test_empty_oslist_counts_as_windows(self):
        launch = {
            "0": {
                "executable": "game.exe",
                "config": {"oslist": ""},
            },
        }
        assert _pick_windows_exe(launch) == "game.exe"


class TestLinuxSteamSupport:
    def test_get_steam_path_linux_picks_first_valid_candidate(self, tmp_path, monkeypatch):
        missing = tmp_path / "missing"
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        valid = tmp_path / "valid_steam"
        (valid / "steamapps").mkdir(parents=True)

        monkeypatch.setattr(steam.sys, "platform", "linux")
        monkeypatch.setattr(steam, "_linux_steam_candidates", lambda: [missing, empty_dir, valid])
        assert steam.get_steam_path() == valid

    def test_get_steam_user_id_linux_parses_loginusers_vdf(self, tmp_path, monkeypatch):
        steam_root = tmp_path / "Steam"
        (steam_root / "config").mkdir(parents=True)
        (steam_root / "config" / "loginusers.vdf").write_text(
            '"users"\n'
            '{\n'
            '\t"76561198000000001"\n'
            '\t{\n'
            '\t\t"AccountName"\t\t"older"\n'
            '\t\t"MostRecent"\t\t"0"\n'
            '\t\t"Timestamp"\t\t"100"\n'
            '\t}\n'
            '\t"76561198000000002"\n'
            '\t{\n'
            '\t\t"AccountName"\t\t"active"\n'
            '\t\t"MostRecent"\t\t"1"\n'
            '\t\t"Timestamp"\t\t"50"\n'
            '\t}\n'
            '}\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(steam.sys, "platform", "linux")
        monkeypatch.setattr(steam, "get_steam_path", lambda: steam_root)
        assert steam.get_steam_user_id() == "76561198000000002"

    def test_get_steam_user_id_linux_falls_back_to_highest_timestamp(self, tmp_path, monkeypatch):
        steam_root = tmp_path / "Steam"
        (steam_root / "config").mkdir(parents=True)
        (steam_root / "config" / "loginusers.vdf").write_text(
            '"users"\n'
            '{\n'
            '\t"76561198000000001"\n'
            '\t{\n'
            '\t\t"MostRecent"\t\t"0"\n'
            '\t\t"Timestamp"\t\t"200"\n'
            '\t}\n'
            '\t"76561198000000002"\n'
            '\t{\n'
            '\t\t"MostRecent"\t\t"0"\n'
            '\t\t"Timestamp"\t\t"150"\n'
            '\t}\n'
            '}\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(steam.sys, "platform", "linux")
        monkeypatch.setattr(steam, "get_steam_path", lambda: steam_root)
        assert steam.get_steam_user_id() == "76561198000000001"

    def test_generate_appmanifest_uses_platform_launcher(self, tmp_path, monkeypatch):
        monkeypatch.setattr(steam, "get_steam_path", lambda: tmp_path)
        monkeypatch.setattr(steam, "get_steam_user_id", lambda: "76561198000000002")

        monkeypatch.setattr(steam.sys, "platform", "linux")
        acf_linux = steam.generate_appmanifest(123, "Game", "GameDir", tmp_path, quiet=True)
        assert f'"LauncherPath"\t\t"{tmp_path / "steam.sh"}"' in acf_linux.read_text(encoding="utf-8")

        monkeypatch.setattr(steam.sys, "platform", "win32")
        acf_win = steam.generate_appmanifest(123, "Game", "GameDir", tmp_path, quiet=True)
        expected_win = str(tmp_path / "steam.exe").replace("/", "\\\\")
        assert f'"LauncherPath"\t\t"{expected_win}"' in acf_win.read_text(encoding="utf-8")

    def test_executable_path_does_not_force_exe_on_linux(self, tmp_path, monkeypatch):
        monkeypatch.setattr(steam.sys, "platform", "linux")
        assert steam.executable_path(tmp_path, "my_game") == tmp_path.resolve() / "my_game"
        assert steam.executable_path(tmp_path, "my_game.exe") == tmp_path.resolve() / "my_game.exe"

        monkeypatch.setattr(steam.sys, "platform", "win32")
        assert steam.executable_path(tmp_path, "my_game") == tmp_path.resolve() / "my_game.exe"

    def test_pick_linux_exe_prefers_native_binary_over_shell_and_skips_bad_entries(self):
        launch = {
            "0": {"executable": "game.exe", "config": {"oslist": "windows"}},
            "1": {"executable": "start.sh", "config": {"oslist": "linux"}},
            "2": {"executable": "game_be.x86_64", "config": {"oslist": "linux"}},
            "3": {"executable": "bin/linuxsteamrt64/cs2", "config": {"oslist": "linux"}},
            "4": {"executable": "link2ea://launch", "config": {"oslist": "linux"}},
        }
        assert steam._pick_linux_exe(launch) == "bin/linuxsteamrt64/cs2"

        sh_only = {"0": {"executable": "run.sh", "config": {"oslist": "linux"}}}
        assert steam._pick_linux_exe(sh_only) == "run.sh"

    def test_fetch_steam_app_info_linux_prefers_linux_then_falls_back(self, monkeypatch):
        monkeypatch.setattr(steam.sys, "platform", "linux")
        monkeypatch.setattr(steam, "loading_animation", lambda *a: None)

        # Native Linux binary preferred over Windows exe
        monkeypatch.setattr(steam, "fetch_json", lambda *a: {
            "data": {"730": {"common": {"name": "Counter-Strike 2"},
                "config": {"installdir": "Counter-Strike Global Offensive", "launch": {
                    "0": {"executable": r"game\bin\win64\cs2.exe", "config": {"oslist": "windows"}},
                    "1": {"executable": "game/bin/linuxsteamrt64/cs2", "config": {"oslist": "linux"}},
                }}}}})
        assert steam.fetch_steam_app_info(730)["executable"] == "game/bin/linuxsteamrt64/cs2"

        # Proton/Windows-only game falls back to Windows .exe
        monkeypatch.setattr(steam, "fetch_json", lambda *a: {
            "data": {"553850": {"common": {"name": "HELLDIVERS 2"},
                "config": {"installdir": "Helldivers 2", "launch": {
                    "0": {"executable": r"bin\helldivers2.exe", "config": {"oslist": "windows"}},
                }}}}})
        assert steam.fetch_steam_app_info(553850)["executable"] == "bin/helldivers2.exe"

        # No launch entries -> installdir without forced .exe on Linux
        monkeypatch.setattr(steam, "fetch_json", lambda *a: {
            "data": {"999002": {"common": {"name": "Indie Game"},
                "config": {"installdir": "Indie Game", "launch": {}}}}})
        assert steam.fetch_steam_app_info(999002)["executable"] == "Indie Game"
