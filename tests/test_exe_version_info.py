"""The built exes must embed complete Windows version metadata.

Publisher is Chryypt, the string table carries product/description/copyright
fields, and FileVersion/ProductVersion are the settings.py VERSION as a quad
(major.minor.patch.0). Before this, both PyInstaller specs passed no version
resource at all, so the exes shipped with empty version info.
"""

from pathlib import Path

import pytest

import settings
from exe_version_info import (
    PUBLISHER,
    format_version_quad,
    make_version_info,
    parse_version_quad,
    read_canonical_version,
    version_strings,
)

ROOT = Path(__file__).resolve().parent.parent


def test_parse_version_quad_appends_zero():
    assert parse_version_quad("1.13.0") == (1, 13, 0, 0)
    assert format_version_quad((1, 13, 0, 0)) == "1.13.0.0"


@pytest.mark.parametrize("bad", ["", "1.13", "v1.13.0", "1.13.0-rc1", "1.13.0.0", "70000.0.0"])
def test_parse_version_quad_rejects_non_semver(bad):
    with pytest.raises(ValueError):
        parse_version_quad(bad)


def test_canonical_version_matches_settings():
    assert read_canonical_version() == settings.VERSION


def test_version_strings_carry_publisher_and_quad():
    strings = version_strings(
        product_name="Orbifier",
        file_description="Orbifier - Discord quest activity timer and Quest Board",
        internal_name="orbifier",
        original_filename="orbifier.exe",
        version=settings.VERSION,
        year=2026,
    )
    quad = f"{settings.VERSION}.0"
    assert strings["CompanyName"] == "Chryypt"
    assert strings["ProductName"] == "Orbifier"
    assert strings["FileDescription"].startswith("Orbifier")
    assert strings["LegalCopyright"] == "Copyright © 2026 Chryypt"
    assert strings["InternalName"] == "orbifier"
    assert strings["OriginalFilename"] == "orbifier.exe"
    assert strings["FileVersion"] == quad
    assert strings["ProductVersion"] == quad
    assert PUBLISHER == "Chryypt"


@pytest.mark.parametrize(
    "spec_name,original_filename",
    [("orbifier.spec", "orbifier.exe"), ("orbifier-cli.spec", "orbifier-cli.exe")],
)
def test_specs_embed_version_info(spec_name, original_filename):
    text = (ROOT / spec_name).read_text(encoding="utf-8")
    assert "version=make_version_info(" in text
    assert f"original_filename='{original_filename}'" in text
    assert "read_canonical_version" in text


def test_make_version_info_structure():
    pytest.importorskip("PyInstaller")
    from PyInstaller.utils.win32.versioninfo import StringStruct

    info = make_version_info(
        product_name="Orbifier",
        file_description="Orbifier - Discord quest activity timer and Quest Board",
        internal_name="orbifier",
        original_filename="orbifier.exe",
        version=settings.VERSION,
        year=2026,
    )
    quad = parse_version_quad(settings.VERSION)
    assert info.ffi.fileVersionMS == (quad[0] << 16) | quad[1]
    assert info.ffi.fileVersionLS == (quad[2] << 16) | quad[3]
    assert info.ffi.productVersionMS == (quad[0] << 16) | quad[1]
    assert info.ffi.productVersionLS == (quad[2] << 16) | quad[3]
    assert info.ffi.fileOS == 0x40004
    assert info.ffi.fileType == 1

    strings = {}

    def walk(node):
        if isinstance(node, StringStruct):
            strings[node.name] = node.val
        for kid in getattr(node, "kids", None) or []:
            walk(kid)

    walk(info)
    assert strings["CompanyName"] == "Chryypt"
    assert strings["OriginalFilename"] == "orbifier.exe"
    assert strings["FileVersion"] == f"{settings.VERSION}.0"
