"""Tests for updater.py – pure helper functions."""

from pathlib import Path

import pytest
from packaging.version import InvalidVersion

from orbifier.updater import _find_exe_asset, _parse_version, _sha256


class TestSha256:
    def test_consistent_hash(self, tmp_path):
        f = tmp_path / "hello.txt"
        f.write_text("hello world")
        h1 = _sha256(f)
        h2 = _sha256(f)
        assert h1 == h2
        assert len(h1) == 64  # SHA-256 hex digest length

    def test_different_content_different_hash(self, tmp_path):
        f1 = tmp_path / "a.txt"
        f2 = tmp_path / "b.txt"
        f1.write_text("aaa")
        f2.write_text("bbb")
        assert _sha256(f1) != _sha256(f2)


def _assets(*names):
    return [{"name": name} for name in names]


class TestParseVersion:
    def test_v_prefix_variants(self):
        assert _parse_version("v1.10.0") == _parse_version("1.10.0")
        assert _parse_version("V1.10.0") == _parse_version("1.10.0")
        assert _parse_version("  v1.10.0 ") == _parse_version("1.10.0")

    def test_empty_tag_is_invalid(self):
        with pytest.raises(InvalidVersion):
            _parse_version("")
        with pytest.raises(InvalidVersion):
            _parse_version("v")


class TestFindExeAsset:
    def test_matches_running_gui_exe_even_when_cli_listed_first(self):
        assets = _assets("orbifier-cli.exe", "orbifier.exe")
        assert _find_exe_asset(assets, "orbifier.exe")["name"] == "orbifier.exe"

    def test_matches_running_cli_exe(self):
        assets = _assets("orbifier.exe", "orbifier-cli.exe")
        assert _find_exe_asset(assets, "orbifier-cli.exe")["name"] == "orbifier-cli.exe"

    def test_renamed_gui_exe_falls_back_to_orbifier_exe(self):
        assets = _assets("orbifier-cli.exe", "orbifier.exe")
        assert _find_exe_asset(assets, "my-build.exe")["name"] == "orbifier.exe"

    def test_cli_exe_never_gets_the_gui_asset(self):
        assert _find_exe_asset(_assets("orbifier.exe"), "orbifier-cli.exe") is None

    def test_no_exe_assets(self):
        assert _find_exe_asset(_assets("notes.txt"), "orbifier.exe") is None
        assert _find_exe_asset([], "orbifier.exe") is None
