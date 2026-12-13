"""Pure tests for the Quest Board data layer (no network calls)."""
from datetime import datetime, timezone

import pytest

from orbifier import config
from orbifier.errors import QuestBoardError
from orbifier.quest_board import (
    RegionAvailability,
    build_quest_board,
    load_quest_board,
)

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
LONG_AGO = "2025-01-01T00:00:00+00:00"
FAR = "2030-01-01T00:00:00+00:00"


def make_quest(
    qid,
    *,
    name="Test Quest",
    app_id="123",
    app_name="Test Game",
    reward="100 Orbs",
    starts="2026-01-01T00:00:00+00:00",
    expires=FAR,
    tasks=("PLAY_ON_DESKTOP",),
    age_gate=False,
    link="",
    cta_link="",
):
    return {
        "id": qid,
        "config": {
            "application": {"id": app_id, "name": app_name, "link": link},
            "messages": {"quest_name": name},
            "rewards_config": {"rewards": [{"messages": {"name": reward}}]},
            "task_config_v2": {"tasks": {task: {"type": task} for task in tasks}},
            "starts_at": starts,
            "expires_at": expires,
            "show_age_gate": age_gate,
            "cta_config": {"link": cta_link} if cta_link else {},
        },
    }


def make_region(qid, *, include=(), exclude=(), is_global=False, age=False):
    return {
        "id": qid,
        "is_global": is_global,
        "show_age_gate": age,
        "regions": {"include": list(include), "exclude": list(exclude)},
    }


def known_entries(*codes):
    """Region entries that only exist to publish the known-region set."""
    return [make_region(f"known-{code}", include=[code]) for code in codes]


def build(quests, regions=(), now=NOW):
    return build_quest_board({"quests": quests}, {"quests": list(regions)}, now=now)


def test_active_window_filters_future_and_expired():
    board = build([
        make_quest("active", name="Active"),
        make_quest("future", name="Future", starts="2027-01-01T00:00:00+00:00"),
        make_quest("expired", name="Expired", expires="2026-05-31T00:00:00+00:00"),
    ])
    assert [q.name for q in board.quests] == ["Active"]


def test_missing_dates_are_treated_as_active():
    board = build([
        make_quest("no-dates", name="No Dates", starts=None, expires=None),
    ])
    assert [q.name for q in board.quests] == ["No Dates"]
    assert board.quests[0].expires_label() == "no end date"


def test_task_and_end_labels_are_human_readable():
    board = build([
        make_quest("desktop", name="Desktop",
                   tasks=("PLAY_ON_DESKTOP", "PLAY_ON_PLAYSTATION")),
        make_quest("video", name="Video", tasks=("WATCH_VIDEO",), expires=None),
    ])
    by_name = {q.name: q for q in board.quests}
    assert by_name["Desktop"].task_labels() == "Play on desktop, Play on PlayStation"
    assert by_name["Video"].task_labels() == "Watch a video"
    assert by_name["Video"].ends_text() == "no end date"
    assert by_name["Desktop"].ends_text().startswith("ends ")


def test_missing_region_entry_is_global():
    board = build([make_quest("1")])
    quest = board.quests[0]
    assert quest.availability.is_global
    assert quest.availability.label() == "GLOBAL"
    assert quest.availability.available_in("DE")


def test_global_include_and_exclude_rules():
    board = build(
        [
            make_quest("missing", name="Missing"),
            make_quest("global", name="Global"),
            make_quest("us", name="US"),
            make_quest("not-de", name="Not DE"),
            make_quest("us-de", name="US and DE"),
        ],
        known_entries("US", "DE", "FR")
        + [
            make_region("global", is_global=True),
            make_region("us", include=["US"]),
            make_region("not-de", exclude=["DE"]),
            make_region("us-de", include=["US", "DE"], exclude=["DE"]),
        ],
    )
    by_name = {q.name: q for q in board.quests}

    assert by_name["Missing"].availability.label() == "GLOBAL"
    assert by_name["Global"].availability.label() == "GLOBAL"
    assert by_name["US"].availability.label() == "US"
    assert by_name["US"].availability.available_in("US")
    assert not by_name["US"].availability.available_in("DE")
    assert by_name["Not DE"].availability.label() == "GLOBAL EXCEPT DE"
    assert by_name["Not DE"].availability.available_in("US")
    assert not by_name["Not DE"].availability.available_in("DE")
    assert by_name["US and DE"].availability.label() == "US"


def test_group_merges_regional_variants_and_unions_availability():
    board = build(
        [
            make_quest("1", name="Grouped", app_id="999"),
            make_quest("2", name="Grouped", app_id="999"),
            make_quest("3", name="Grouped", app_id="999"),
            make_quest("4", name="Partial", app_id="998"),
            make_quest("5", name="Partial", app_id="998"),
        ],
        known_entries("US", "DE", "FR")
        + [
            make_region("1", include=["US"]),
            make_region("2", include=["DE"]),
            make_region("3", include=["FR"]),
            make_region("4", include=["US"]),
            make_region("5", include=["DE"]),
        ],
    )
    by_name = {q.name: q for q in board.quests}

    grouped = by_name["Grouped"]
    assert grouped.variant_count == 3
    assert set(grouped.quest_ids) == {"1", "2", "3"}
    assert grouped.availability.is_global
    assert grouped.availability.label() == "GLOBAL"

    partial = by_name["Partial"]
    assert partial.variant_count == 2
    assert partial.availability.label() == "DE, US"
    assert partial.availability.available_in("US")
    assert partial.availability.available_in("DE")
    assert not partial.availability.available_in("FR")


def test_group_covering_all_known_regions_becomes_global():
    board = build(
        [
            make_quest("1", name="Clean Crew", app_id="777"),
            make_quest("2", name="Clean Crew", app_id="777"),
            make_quest("3", name="Clean Crew", app_id="777"),
            make_quest("4", name="Clean Crew", app_id="777"),
        ],
        known_entries("US", "DE", "FR")
        + [
            make_region("1", exclude=["US", "DE", "FR"]),
            make_region("2", include=["US"]),
            make_region("3", include=["DE"]),
            make_region("4", include=["FR"]),
        ],
    )
    quest = board.quests[0]
    assert quest.name == "Clean Crew"
    assert quest.variant_count == 4
    assert quest.availability.is_global
    assert quest.availability.label() == "GLOBAL"


def test_steam_app_id_comes_from_the_application_link():
    board = build([
        make_quest("steam", name="Steam Game",
                   link="https://store.steampowered.com/app/2157830/Toxic_Commando/"),
        make_quest("other", name="Other Game", app_id="124"),
    ])
    by_name = {q.name: q for q in board.quests}
    assert by_name["Steam Game"].steam_app_id == "2157830"
    assert by_name["Other Game"].steam_app_id == ""


def test_steam_app_id_falls_back_to_the_cta_link():
    board = build([
        make_quest("1", name="CTA Game",
                   cta_link="https://store.steampowered.com/app/1283700/SUPERVIVE/"),
    ])
    assert board.quests[0].steam_app_id == "1283700"


def test_grouped_variants_keep_one_steam_app_id():
    link = "https://store.steampowered.com/app/2781620/Risk_of_Rain_2/"
    board = build([
        make_quest("1", name="Grouped", app_id="999", link=link),
        make_quest("2", name="Grouped", app_id="999"),
    ])
    assert board.quests[0].variant_count == 2
    assert board.quests[0].steam_app_id == "2781620"


def test_desktop_only_filter_and_supported_flag():
    board = build([
        make_quest("desktop", name="Desktop", tasks=("PLAY_ON_DESKTOP",)),
        make_quest("video", name="Video", tasks=("WATCH_VIDEO",)),
        make_quest("both", name="Both", tasks=("PLAY_ON_DESKTOP", "WATCH_VIDEO")),
    ])
    by_name = {q.name: q for q in board.quests}

    assert by_name["Desktop"].supported
    assert by_name["Both"].supported
    assert not by_name["Video"].supported
    assert [q.name for q in board.filter(desktop_only=True)] == ["Both", "Desktop"]
    assert [q.name for q in board.filter(desktop_only=False)] == ["Both", "Desktop", "Video"]


def test_region_filter_all_global_and_country():
    board = build(
        [
            make_quest("global", name="Global"),
            make_quest("us", name="US Only"),
            make_quest("de", name="DE Only"),
        ],
        known_entries("US", "DE", "FR")
        + [
            make_region("global", is_global=True),
            make_region("us", include=["US"]),
            make_region("de", include=["DE"]),
        ],
    )
    assert {q.name for q in board.filter("ALL")} == {"Global", "US Only", "DE Only"}
    assert [q.name for q in board.filter("GLOBAL")] == ["Global"]
    assert {q.name for q in board.filter("US")} == {"Global", "US Only"}
    assert [q.name for q in board.filter("FR")] == ["Global"]
    assert {q.name for q in board.filter("us")} == {"Global", "US Only"}


def test_query_searches_quest_and_game_names():
    board = build([
        make_quest("a", name="Holiday Celebration", app_name="Marvel Rivals"),
        make_quest("b", name="Watch Trailer", app_name="Other Game", tasks=("WATCH_VIDEO",)),
        make_quest("c", name="Season Pass", app_name="Marvel Rivals"),
    ])
    # Matches quest name...
    assert [q.name for q in board.filter(query="holiday")] == ["Holiday Celebration"]
    # ...and game (app) name, case-insensitively.
    assert {q.name for q in board.filter(query="MARVEL rivals")} == {
        "Holiday Celebration", "Season Pass",
    }
    # Search composes with the existing filters instead of replacing them.
    assert board.filter(query="other") == []
    assert [q.name for q in board.filter(query="other", desktop_only=False)] == [
        "Watch Trailer",
    ]
    assert board.filter(query="no such quest") == []
    assert len(board.filter(query="")) == 2  # desktop-only default drops "Watch Trailer"
    assert len(board.filter(query="", desktop_only=False)) == 3


def test_region_label_variants():
    known = frozenset({"US", "CA", "DE", "FR", "IT", "ES", "PL", "UK"})
    assert RegionAvailability(True, frozenset(), known).label() == "GLOBAL"
    assert RegionAvailability(False, frozenset({"US"}), known).label() == "US"
    assert RegionAvailability(False, frozenset({"US", "CA"}), known).label() == "CA, US"
    assert (
        RegionAvailability(False, frozenset({"US", "CA", "DE", "FR", "IT", "ES"}), known).label()
        == "GLOBAL EXCEPT PL, UK"
    )
    assert (
        RegionAvailability(
            False,
            frozenset({"US", "CA", "DE", "FR", "IT", "ES"}),
            frozenset({"US", "CA", "DE", "FR", "IT", "ES"}),
        ).label()
        == "CA, DE, ES, FR, IT, US"
    )
    assert (
        RegionAvailability(
            False,
            frozenset({f"R{i}" for i in range(7)}),
            frozenset({f"R{i}" for i in range(20)}),
        ).label()
        == "7 REGIONS"
    )
    assert RegionAvailability(False, known - {"DE", "FR"}, known).label() == "GLOBAL EXCEPT DE, FR"
    assert RegionAvailability(False, frozenset(), known).label() == "UNAVAILABLE"


def test_malformed_entries_are_skipped():
    board = build([
        None,
        {},
        {"id": "bad-config", "config": {}},
        make_quest("good", name="Good"),
    ])
    assert [q.name for q in board.quests] == ["Good"]
    assert board.skipped == 3


def test_empty_payload_builds_an_empty_board():
    board = build([])
    assert board.quests == ()
    assert board.skipped == 0


def test_fully_malformed_payload_still_raises_quest_board_error():
    with pytest.raises(QuestBoardError):
        build([None, {}])


def test_load_quest_board_uses_injected_fetcher():
    calls = []

    def fake_fetch(url, **kwargs):
        calls.append(url)
        assert kwargs["timeout"] == config.QUEST_API_TIMEOUT
        if url == config.DISCORD_QUEST_API_URL:
            return {"quests": [make_quest("1", name="Fetched")]}
        return {"quests": []}

    board = load_quest_board(fetcher=fake_fetch, now=NOW)
    assert [q.name for q in board.quests] == ["Fetched"]
    assert calls == [
        config.DISCORD_QUEST_API_URL,
        config.DISCORD_QUEST_REGIONS_URL,
    ]


def test_task_target_seconds_parsed_from_dict_and_list_configs():
    q_dict = make_quest("1", name="Dict Quest", app_id="1")
    q_dict["config"]["task_config_v2"] = {
        "tasks": {
            "WATCH_VIDEO": {"type": "WATCH_VIDEO", "target": 60},
            "PLAY_ON_DESKTOP": {"type": "PLAY_ON_DESKTOP", "target": 900},
        }
    }
    q_list = make_quest("2", name="List Quest", app_id="2")
    q_list["config"].pop("task_config_v2")
    q_list["config"]["task_config"] = {
        "tasks": [
            {"type": "PLAY_ON_CONSOLE", "target": 300},
            {"type": "PLAY_ON_DESKTOP", "target": 90},
        ]
    }
    q_fallback = make_quest("3", name="Fallback Target", app_id="3")
    q_fallback["config"]["task_config_v2"] = {
        "tasks": {
            "PLAY_ON_DESKTOP": {"type": "PLAY_ON_DESKTOP", "target": 0},
            "PLAY_ON_CONSOLE": {"type": "PLAY_ON_CONSOLE", "target": 45},
        }
    }
    q_invalid = make_quest("4", name="Invalid Target", app_id="4")
    q_invalid["config"]["task_config_v2"] = {
        "tasks": {
            "PLAY_ON_DESKTOP": {"type": "PLAY_ON_DESKTOP", "target": "900"},
            "WATCH_VIDEO": {"type": "WATCH_VIDEO", "target": -10},
            "OTHER": {"type": "OTHER", "target": True},
        }
    }

    board = build([q_dict, q_list, q_fallback, q_invalid])
    by_name = {q.name: q for q in board.quests}

    assert by_name["Dict Quest"].target_seconds == 900
    assert by_name["Dict Quest"].recommended_minutes() == 15.0
    assert by_name["Dict Quest"].duration_label() == "15m"

    assert by_name["List Quest"].target_seconds == 90
    assert by_name["List Quest"].recommended_minutes() == 1.5
    assert by_name["List Quest"].duration_label() == "1m30s"

    assert by_name["Fallback Target"].target_seconds == 45
    assert by_name["Fallback Target"].duration_label() == "45s"

    assert by_name["Invalid Target"].target_seconds is None
    assert by_name["Invalid Target"].duration_label() == ""
    assert by_name["Invalid Target"].recommended_minutes() == float(config.QUEST_MINUTES)
    assert by_name["Invalid Target"].recommended_minutes(fallback=12) == 12.0


def test_group_quests_preserves_max_positive_target_seconds():
    q1 = make_quest("1", name="Grouped", app_id="999")
    q1["config"]["task_config_v2"] = {"tasks": {"PLAY_ON_DESKTOP": {"target": 600}}}
    q2 = make_quest("2", name="Grouped", app_id="999")
    q2["config"]["task_config_v2"] = {"tasks": {"PLAY_ON_DESKTOP": {"target": 900}}}
    q3 = make_quest("3", name="Grouped", app_id="999")

    board = build([q1, q2, q3])
    assert len(board.quests) == 1
    assert board.quests[0].target_seconds == 900


def test_load_quest_board_disk_cache_and_force_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBIFIER_CACHE_DIR", str(tmp_path))
    fetch_count = [0]

    def fake_fetch(url, **kwargs):
        if url == config.DISCORD_QUEST_API_URL:
            fetch_count[0] += 1
            return {"quests": [make_quest("1", name=f"Fetched {fetch_count[0]}")]}
        return {"quests": []}

    # Default use_cache=False never writes or reads disk cache
    b0 = load_quest_board(fetcher=fake_fetch, now=NOW)
    assert [q.name for q in b0.quests] == ["Fetched 1"]
    assert list(tmp_path.glob("*.json")) == []

    # use_cache=True populates cache, then hits without re-fetching
    b1 = load_quest_board(fetcher=fake_fetch, now=NOW, use_cache=True)
    assert [q.name for q in b1.quests] == ["Fetched 2"]
    assert fetch_count[0] == 2

    b2 = load_quest_board(fetcher=fake_fetch, now=NOW, use_cache=True)
    assert [q.name for q in b2.quests] == ["Fetched 2"]
    assert fetch_count[0] == 2

    # force_refresh=True bypasses cache and updates it
    b3 = load_quest_board(fetcher=fake_fetch, now=NOW, use_cache=True, force_refresh=True)
    assert [q.name for q in b3.quests] == ["Fetched 3"]
    assert fetch_count[0] == 3

    b4 = load_quest_board(fetcher=fake_fetch, now=NOW, use_cache=True)
    assert [q.name for q in b4.quests] == ["Fetched 3"]
    assert fetch_count[0] == 3
