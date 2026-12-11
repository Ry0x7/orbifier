"""The version must agree in settings.py, config.py's fallback, and the README.

AGENTS.md requires the three to stay aligned before a release commit; this
test is the automated check (the README "Versioning" section says the same).
"""

import re
from pathlib import Path

import settings

from orbifier import config

ROOT = Path(__file__).resolve().parent.parent
_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def test_version_is_semver_everywhere():
    assert _SEMVER.match(settings.VERSION), settings.VERSION
    assert config.VERSION == settings.VERSION


def test_config_fallback_matches_settings():
    source = (ROOT / "orbifier" / "config.py").read_text(encoding="utf-8")
    match = re.search(r'_get\("VERSION",\s*"([^"]+)"\)', source)
    assert match is not None, "VERSION fallback not found in orbifier/config.py"
    assert match.group(1) == settings.VERSION


def test_readme_version_entry_matches_settings():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    match = re.search(r"\| `VERSION` \| `\"([^\"]+)\"`", readme)
    assert match is not None, "VERSION entry not found in README.md settings table"
    assert match.group(1) == settings.VERSION
