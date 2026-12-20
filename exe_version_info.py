"""Windows version-resource data for the Orbifier executables.

PyInstaller specs call :func:`make_version_info` and pass the result as
``version=`` to ``EXE(...)`` so every build embeds the same complete
``VS_VERSION_INFO``: publisher ``Chryypt``, product/description fields and a
quad version derived from the canonical ``VERSION`` in ``settings.py``.

The pure helpers (quad parsing, string table) import nothing outside the
standard library, so tests run without PyInstaller installed. PyInstaller
classes are imported lazily inside :func:`make_version_info` only.
"""

import re
from datetime import date
from pathlib import Path

PUBLISHER = "Chryypt"

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_VERSION_LINE_RE = re.compile(r'^VERSION\s*=\s*"([^"]+)"', re.MULTILINE)
_UINT16_MAX = 65535


def parse_version_quad(version):
    """Return ``(major, minor, patch, 0)`` for a strict ``X.Y.Z`` semver.

    Windows version fields are four 16-bit integers, hence the trailing 0
    and the range check.
    """
    match = _SEMVER_RE.match(version or "")
    if match is None:
        raise ValueError(f"expected strict semver X.Y.Z, got {version!r}")
    quad = tuple(int(part) for part in match.groups()) + (0,)
    if any(part > _UINT16_MAX for part in quad):
        raise ValueError(f"version component out of range for exe version resource: {version!r}")
    return quad


def format_version_quad(quad):
    return ".".join(str(part) for part in quad)


def read_canonical_version(settings_path=None):
    """Read ``VERSION`` from ``settings.py`` (the single version source)."""
    path = Path(settings_path) if settings_path else Path(__file__).with_name("settings.py")
    match = _VERSION_LINE_RE.search(path.read_text(encoding="utf-8"))
    if match is None:
        raise ValueError(f"VERSION not found in {path}")
    version = match.group(1)
    parse_version_quad(version)  # fail loudly here, not at exe build time
    return version


def version_strings(product_name, file_description, internal_name, original_filename, version, year=None):
    """Ordered ``VS_VERSION_INFO`` strings for one executable."""
    quad_text = format_version_quad(parse_version_quad(version))
    return {
        "CompanyName": PUBLISHER,
        "FileDescription": file_description,
        "FileVersion": quad_text,
        "InternalName": internal_name,
        "LegalCopyright": f"Copyright © {year or date.today().year} {PUBLISHER}",
        "OriginalFilename": original_filename,
        "ProductName": product_name,
        "ProductVersion": quad_text,
    }


def make_version_info(product_name, file_description, internal_name, original_filename, version, year=None):
    """Build a PyInstaller ``VSVersionInfo`` object for ``EXE(version=...)``."""
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )

    quad = parse_version_quad(version)
    strings = version_strings(
        product_name, file_description, internal_name, original_filename, version, year=year
    )
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=quad, prodvers=quad),
        kids=[
            StringFileInfo(
                kids=[
                    StringTable(
                        "040904B0",
                        [StringStruct(name=name, val=value) for name, value in strings.items()],
                    )
                ]
            ),
            VarFileInfo(kids=[VarStruct("Translation", [1033, 1200])]),
        ],
    )
