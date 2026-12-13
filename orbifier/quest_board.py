"""
quest_board.py – Read-only Discord quest discovery.

Fetches the public DiscordQuest dataset, normalizes active quests, groups
regional variants of the same campaign, and exposes region-aware filtering.
No Tkinter here; the GUI renders whatever QuestBoard reports.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math

from . import cache, config
from .errors import QuestBoardError
from .net import fetch_json
from .steam import steam_app_id_from_link
from .textmatch import normalize as _normalize_text

SUPPORTED_TASKS = frozenset({"PLAY_ON_DESKTOP"})
REGION_ALL = "ALL"
REGION_GLOBAL = "GLOBAL"

# Human labels for the raw task keys in the public dataset. Unknown keys fall
# back to a readable form of the key itself.
TASK_LABELS = {
    "PLAY_ON_DESKTOP": "Play on desktop",
    "PLAY_ON_CONSOLE": "Play on console",
    "PLAY_ON_PLAYSTATION": "Play on PlayStation",
    "PLAY_ON_XBOX": "Play on Xbox",
    "PLAY_ON_MOBILE": "Play on mobile",
    "WATCH_VIDEO": "Watch a video",
    "WATCH_VIDEO_ON_MOBILE": "Watch a video on mobile",
    "PLAY_ACTIVITY": "Play an activity",
    "ACHIEVEMENT_IN_GAME": "Earn an in-game achievement",
}


@dataclass(frozen=True)
class RegionAvailability:
    """Where a quest can be completed according to the public dataset."""

    is_global: bool
    regions: frozenset[str] = frozenset()
    known_regions: frozenset[str] = frozenset()
    exclude_based: bool = False

    def available_in(self, code: str) -> bool:
        """Return True when *code* is covered by this availability rule."""
        key = str(code or "").strip().upper()
        if key == REGION_ALL:
            return True
        if key == REGION_GLOBAL:
            return self.is_global
        return self.is_global or key in self.regions

    def label(self) -> str:
        """Short human-readable region summary for the list and detail panes."""
        if self.is_global:
            return REGION_GLOBAL
        if not self.regions:
            return "UNAVAILABLE"

        missing = self.known_regions - self.regions
        huge_majority = len(self.regions) >= max(4, len(self.known_regions) - 2)
        if missing and len(missing) <= 6 and (self.exclude_based or huge_majority):
            return "GLOBAL EXCEPT " + ", ".join(sorted(missing))

        if len(self.regions) <= 6:
            return ", ".join(sorted(self.regions))
        return f"{len(self.regions)} REGIONS"


@dataclass(frozen=True)
class QuestInfo:
    """One campaign after regional variants have been grouped together."""

    quest_ids: tuple[str, ...]
    name: str
    app_name: str
    app_id: str
    reward: str
    tasks: frozenset[str]
    starts_at: datetime | None
    expires_at: datetime | None
    availability: RegionAvailability
    age_gate: bool = False
    steam_app_id: str = ""
    target_seconds: int | None = None

    @property
    def supported(self) -> bool:
        """True when Orbifier can progress this quest with a game process."""
        return bool(self.tasks & SUPPORTED_TASKS)

    @property
    def variant_count(self) -> int:
        return len(self.quest_ids)

    def recommended_minutes(self, fallback: float | None = None) -> float:
        """Return quest target duration in minutes, or *fallback* / config default."""
        if self.target_seconds is not None and self.target_seconds > 0:
            return round(self.target_seconds / 60.0, 2)
        return float(config.QUEST_MINUTES if fallback is None else fallback)

    def duration_label(self) -> str:
        """Human-readable required duration (e.g. '15m', '1m30s'), or '' if unknown."""
        if self.target_seconds is None or self.target_seconds <= 0:
            return ""
        mins, secs = divmod(int(self.target_seconds), 60)
        if mins and secs:
            return f"{mins}m{secs}s"
        if mins:
            return f"{mins}m"
        return f"{secs}s"

    def expires_label(self) -> str:
        """Local end date/time, or "no end date" when the dataset has none."""
        if self.expires_at is None:
            return "no end date"
        return self.expires_at.astimezone().strftime("%Y-%m-%d %H:%M")

    def ends_text(self) -> str:
        """End time phrased for a compact row, or "no end date"."""
        if self.expires_at is None:
            return "no end date"
        return f"ends {self.expires_label()}"

    def task_labels(self) -> str:
        """Human task names, or "No task listed" when the dataset has none."""
        labels = [
            TASK_LABELS.get(task, task.replace("_", " ").capitalize())
            for task in sorted(self.tasks)
        ]
        return ", ".join(labels) if labels else "No task listed"


@dataclass(frozen=True)
class QuestBoard:
    """A snapshot of the active quests and the region codes they reference."""

    quests: tuple[QuestInfo, ...]
    regions: tuple[str, ...] = ()
    fetched_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    skipped: int = 0

    def filter(
        self,
        region: str = REGION_ALL,
        desktop_only: bool = True,
        query: str = "",
    ) -> list[QuestInfo]:
        """Return quests matching the region, support, and search filters.

        *query* is a forgiving text search over the quest name and game
        (app) name, so typing a game name filters the board to its quests.
        """
        key = str(region or REGION_ALL).strip().upper()
        result = [q for q in self.quests if not desktop_only or q.supported]
        if key != REGION_ALL:
            result = [q for q in result if q.availability.available_in(key)]
        needle = _normalize_text(query)
        if needle:
            result = [
                q for q in result
                if needle in _normalize_text(f"{q.name} {q.app_name}")
            ]
        return sorted(result, key=lambda q: (not q.supported, q.name.casefold(), q.app_id))


def load_quest_board(
    fetcher=fetch_json,
    now: datetime | None = None,
    *,
    use_cache: bool = False,
    force_refresh: bool = False,
) -> QuestBoard:
    """Fetch both public datasets and build a board snapshot."""
    if use_cache and not force_refresh:
        cached = cache.read_cache("quest_board", cache.QUEST_BOARD_CACHE_TTL_S)
        if isinstance(cached, Mapping) and "quests" in cached and "regions" in cached:
            try:
                return build_quest_board(cached["quests"], cached["regions"], now=now)
            except QuestBoardError:
                pass

    quests_payload = fetcher(
        config.DISCORD_QUEST_API_URL,
        timeout=config.QUEST_API_TIMEOUT,
    )
    regions_payload = fetcher(
        config.DISCORD_QUEST_REGIONS_URL,
        timeout=config.QUEST_API_TIMEOUT,
    )
    board = build_quest_board(quests_payload, regions_payload, now=now)
    if use_cache:
        cache.write_cache(
            "quest_board",
            {"quests": quests_payload, "regions": regions_payload},
        )
    return board


def build_quest_board(
    quests_payload: object,
    regions_payload: object,
    now: datetime | None = None,
) -> QuestBoard:
    """Normalize the two API payloads into a grouped, active-only board."""
    if isinstance(quests_payload, Mapping):
        quests_payload = quests_payload.get("quests")
    if not isinstance(quests_payload, list):
        raise QuestBoardError("The quest dataset has an unexpected format.")
    if not isinstance(regions_payload, Mapping):
        raise QuestBoardError("The region dataset has an unexpected format.")

    moment = _as_utc(now)
    region_map = _region_entries(regions_payload)
    known = _known_regions(region_map)

    parsed: list[QuestInfo] = []
    skipped = 0
    for entry in quests_payload:
        quest = _parse_quest(entry, region_map, known)
        if quest is None:
            skipped += 1
            continue
        if not _is_active(quest, moment):
            continue
        parsed.append(quest)

    if skipped and skipped == len(quests_payload):
        raise QuestBoardError("The quest dataset contained no usable entries.")

    grouped = _group_quests(parsed, known)
    grouped = tuple(sorted(grouped, key=lambda q: (not q.supported, q.name.casefold(), q.app_id)))
    return QuestBoard(grouped, tuple(sorted(known)), moment, skipped)


# ── Parsing helpers ──────────────────────────────────────────────────────────

def _clean(value: object) -> str:
    return str(value).strip() if value is not None else ""


def _as_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_dt(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _task_keys(cfg: Mapping) -> frozenset[str]:
    for section in ("task_config_v2", "task_config"):
        part = cfg.get(section)
        if not isinstance(part, Mapping):
            continue
        tasks = part.get("tasks")
        if isinstance(tasks, Mapping):
            keys = {str(key).strip().upper() for key in tasks if str(key).strip()}
            if keys:
                return frozenset(keys)
        elif isinstance(tasks, list):
            keys = set()
            for item in tasks:
                if isinstance(item, str) and item.strip():
                    keys.add(item.strip().upper())
                elif isinstance(item, Mapping) and item.get("type"):
                    keys.add(str(item["type"]).strip().upper())
            if keys:
                return frozenset(keys)
    return frozenset()


def _positive_seconds(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return max(1, int(round(value)))


def _task_target_seconds(cfg: Mapping) -> int | None:
    """Extract required task duration in seconds, preferring PLAY_ON_DESKTOP."""
    for section in ("task_config_v2", "task_config"):
        part = cfg.get(section)
        if not isinstance(part, Mapping):
            continue
        tasks = part.get("tasks")
        fallback: int | None = None
        if isinstance(tasks, Mapping):
            for key, spec in tasks.items():
                if not isinstance(spec, Mapping):
                    continue
                secs = _positive_seconds(spec.get("target"))
                if secs is None:
                    continue
                if str(key).strip().upper() == "PLAY_ON_DESKTOP":
                    return secs
                if fallback is None:
                    fallback = secs
        elif isinstance(tasks, list):
            for item in tasks:
                if not isinstance(item, Mapping):
                    continue
                secs = _positive_seconds(item.get("target"))
                if secs is None:
                    continue
                if str(item.get("type") or "").strip().upper() == "PLAY_ON_DESKTOP":
                    return secs
                if fallback is None:
                    fallback = secs
        if fallback is not None:
            return fallback
    return None


def _reward_name(cfg: Mapping) -> str:
    rewards_config = cfg.get("rewards_config")
    if not isinstance(rewards_config, Mapping):
        return ""
    rewards = rewards_config.get("rewards")
    if not isinstance(rewards, list) or not rewards:
        return ""
    first = rewards[0]
    if not isinstance(first, Mapping):
        return ""
    messages = first.get("messages")
    if isinstance(messages, Mapping):
        name = _clean(messages.get("name"))
        if name:
            return name
    return _clean(first.get("name"))


def _region_entries(payload: Mapping) -> dict[str, Mapping]:
    entries = payload.get("quests")
    if not isinstance(entries, list):
        return {}
    result: dict[str, Mapping] = {}
    for entry in entries:
        if isinstance(entry, Mapping) and entry.get("id") is not None:
            result[str(entry["id"])] = entry
    return result


def _known_regions(region_map: Mapping[str, Mapping]) -> frozenset[str]:
    codes: set[str] = set()
    for entry in region_map.values():
        regions = entry.get("regions")
        if isinstance(regions, Mapping):
            for key in ("include", "exclude"):
                values = regions.get(key)
                if isinstance(values, list):
                    codes.update(
                        str(value).strip().upper()
                        for value in values
                        if str(value).strip()
                    )
        elif isinstance(regions, list):
            codes.update(
                str(value).strip().upper()
                for value in regions
                if str(value).strip()
            )
    return frozenset(codes)


def _region_rule(
    entry: Mapping | None,
    known: frozenset[str],
) -> tuple[bool, frozenset[str], bool]:
    """Return (is_global, available regions, exclude-based rule)."""
    if not isinstance(entry, Mapping) or entry.get("is_global"):
        return True, known, False

    regions = entry.get("regions")
    include: set[str] = set()
    exclude: set[str] = set()
    if isinstance(regions, Mapping):
        include = {
            str(value).strip().upper()
            for value in (regions.get("include") or [])
            if str(value).strip()
        }
        exclude = {
            str(value).strip().upper()
            for value in (regions.get("exclude") or [])
            if str(value).strip()
        }
    elif isinstance(regions, list):
        include = {
            str(value).strip().upper()
            for value in regions
            if str(value).strip()
        }
    else:
        return True, known, False

    if not include and not exclude:
        return True, known, False

    if include:
        available = include - exclude
        exclude_based = False
    else:
        available = set(known) - exclude
        exclude_based = True

    if known:
        available &= set(known)
    return False, frozenset(available), exclude_based


def _parse_quest(
    entry: object,
    region_map: Mapping[str, Mapping],
    known: frozenset[str],
) -> QuestInfo | None:
    if not isinstance(entry, Mapping):
        return None
    quest_id = _clean(entry.get("id"))
    cfg = entry.get("config")
    if not quest_id or not isinstance(cfg, Mapping):
        return None

    application = cfg.get("application")
    if not isinstance(application, Mapping):
        return None
    app_id = _clean(application.get("id"))
    if not app_id:
        return None

    messages = cfg.get("messages")
    if not isinstance(messages, Mapping):
        messages = {}
    name = _clean(messages.get("quest_name")) or _clean(messages.get("name"))
    if not name:
        return None

    app_name = _clean(application.get("name")) or "Unknown game"
    is_global, available, exclude_based = _region_rule(region_map.get(quest_id), known)
    rule = region_map.get(quest_id)
    age_gate = bool(rule.get("show_age_gate")) if isinstance(rule, Mapping) else False
    cta = cfg.get("cta_config")
    steam_app_id = steam_app_id_from_link(application.get("link"))
    if not steam_app_id and isinstance(cta, Mapping):
        steam_app_id = steam_app_id_from_link(cta.get("link"))

    return QuestInfo(
        quest_ids=(quest_id,),
        name=name,
        app_name=app_name,
        app_id=app_id,
        reward=_reward_name(cfg),
        tasks=_task_keys(cfg),
        starts_at=_parse_dt(cfg.get("starts_at")),
        expires_at=_parse_dt(cfg.get("expires_at")),
        availability=RegionAvailability(is_global, available, known, exclude_based),
        age_gate=age_gate,
        steam_app_id=steam_app_id,
        target_seconds=_task_target_seconds(cfg),
    )


def _is_active(quest: QuestInfo, now: datetime) -> bool:
    if quest.starts_at is not None and quest.starts_at > now:
        return False
    if quest.expires_at is not None and quest.expires_at <= now:
        return False
    return True


def _group_key(quest: QuestInfo) -> tuple:
    return (
        quest.name.casefold(),
        quest.app_id,
        quest.reward.casefold(),
        quest.expires_at,
        quest.tasks,
    )


def _group_quests(quests: list[QuestInfo], known: frozenset[str]) -> tuple[QuestInfo, ...]:
    groups: dict[tuple, list[QuestInfo]] = {}
    for quest in quests:
        groups.setdefault(_group_key(quest), []).append(quest)

    grouped: list[QuestInfo] = []
    for items in groups.values():
        global_flag = any(item.availability.is_global for item in items)
        available: set[str] = set(known) if global_flag else set()
        if not global_flag:
            for item in items:
                available.update(item.availability.regions)
            if known and available >= set(known):
                global_flag = True
                available = set(known)

        starts = [item.starts_at for item in items if item.starts_at is not None]
        targets = [
            item.target_seconds for item in items
            if item.target_seconds is not None and item.target_seconds > 0
        ]
        grouped.append(QuestInfo(
            quest_ids=tuple(sorted({qid for item in items for qid in item.quest_ids})),
            name=items[0].name,
            app_name=items[0].app_name,
            app_id=items[0].app_id,
            reward=items[0].reward,
            tasks=frozenset().union(*(item.tasks for item in items)),
            starts_at=min(starts) if starts else None,
            expires_at=items[0].expires_at,
            availability=RegionAvailability(
                is_global=global_flag,
                regions=frozenset(available),
                known_regions=known,
                exclude_based=all(item.availability.exclude_based for item in items),
            ),
            age_gate=any(item.age_gate for item in items),
            steam_app_id=next((item.steam_app_id for item in items if item.steam_app_id), ""),
            target_seconds=max(targets) if targets else None,
        ))
    return tuple(grouped)
