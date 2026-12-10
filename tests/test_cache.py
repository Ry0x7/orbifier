"""Tests for orbifier.cache disk JSON caching."""

import json
import os
from pathlib import Path

import pytest

from orbifier import cache


def test_cache_dir_precedence(tmp_path, monkeypatch):
    custom = tmp_path / "custom-cache"
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(custom))
    assert cache.cache_dir() == custom

    monkeypatch.delenv("ORBIFIER_CACHE_DIR", raising=False)
    local = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert cache.cache_dir() == local / "Orbifier" / "cache"

    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    assert cache.cache_dir() == tmp_path / "home" / ".orbifier" / "cache"


def test_read_write_hit_miss_and_ttl_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(tmp_path))
    now = [1000.0]
    monkeypatch.setattr(cache.time, "time", lambda: now[0])

    assert cache.read_cache("quest_board", 300) is None

    written = cache.write_cache("quest_board", {"items": [1, 2, 3]})
    assert written == tmp_path / "quest_board.json"
    envelope = json.loads(written.read_text(encoding="utf-8"))
    assert envelope == {"saved_at": 1000.0, "data": {"items": [1, 2, 3]}}

    # Fresh hit at edge of TTL
    now[0] = 1300.0
    assert cache.read_cache("quest_board", 300) == {"items": [1, 2, 3]}

    # Expired just past TTL
    now[0] = 1300.1
    assert cache.read_cache("quest_board", 300) is None

    # Non-positive TTL always misses
    now[0] = 1000.0
    assert cache.read_cache("quest_board", 0) is None
    assert cache.read_cache("quest_board", -10) is None


def test_falsy_cached_values_are_preserved(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(tmp_path))
    cache.write_cache("empty_list", [])
    cache.write_cache("zero_val", 0)
    cache.write_cache("false_val", False)

    assert cache.read_cache("empty_list", 60) == []
    assert cache.read_cache("zero_val", 60) == 0
    assert cache.read_cache("false_val", 60) is False


def test_atomic_write_uses_tmp_and_replace_and_cleans_up_on_error(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(tmp_path))
    replaces = []
    real_replace = os.replace

    def tracking_replace(src, dst):
        replaces.append((Path(src), Path(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(cache.os, "replace", tracking_replace)
    path = cache.write_cache("db", {"games": []})
    assert path is not None
    assert len(replaces) == 1
    assert replaces[0][0].suffix == ".tmp"
    assert replaces[0][1] == path
    assert list(tmp_path.glob("*.tmp")) == []

    # Failed replace returns None and removes its temp file
    monkeypatch.setattr(cache.os, "replace", lambda src, dst: (_ for _ in ()).throw(OSError("disk full")))
    assert cache.write_cache("db_fail", {"x": 1}) is None
    assert list(tmp_path.glob("*.tmp")) == []


def test_corrupt_json_and_bad_envelopes_return_none(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(tmp_path))
    bad = tmp_path / "broken.json"
    bad.write_text("{not valid json", encoding="utf-8")
    assert cache.read_cache("broken", 60) is None

    bad.write_text(json.dumps({"only": "partial"}), encoding="utf-8")
    assert cache.read_cache("broken", 60) is None

    bad.write_text(json.dumps({"saved_at": True, "data": 1}), encoding="utf-8")
    assert cache.read_cache("broken", 60) is None

    bad.write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
    assert cache.read_cache("broken", 60) is None


def test_clear_cache_single_and_all(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(tmp_path))
    p1 = cache.write_cache("one", 1)
    p2 = cache.write_cache("two", 2)
    other = tmp_path / "keep.txt"
    other.write_text("keep", encoding="utf-8")

    cache.clear_cache("one")
    assert not p1.exists()
    assert p2.exists()

    cache.clear_cache()
    assert not p2.exists()
    assert other.exists()


def test_rejects_path_traversal_cache_names(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        cache.write_cache("../escape", {})
    with pytest.raises(ValueError):
        cache.read_cache("sub/file", 60)
