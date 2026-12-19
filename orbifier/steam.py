"""
steam.py – Steam quest helpers: registry, API, appmanifest, and quest mode UI.
"""

import re
import shutil
import sys
import time
from pathlib import Path, PureWindowsPath

from . import config, textmatch
from .discord_db import is_secondary_exe, is_skipped_exe
from .ui import (
    Colors, print_color, print_boxed_title,
    loading_animation, ask_confirm,
)
from .net import fetch_json
from .errors import NetworkError, SteamNotFoundError

# Windows registry – optional
try:
    import winreg as _winreg
except ImportError:
    _winreg = None


# ── Registry helpers ──────────────────────────────────────────────────────────

def _linux_steam_candidates() -> list[Path]:
    """Return standard Steam installation roots on Linux."""
    return [
        Path("~/.steam/steam").expanduser(),
        Path("~/.local/share/Steam").expanduser(),
        Path("~/.var/app/com.valvesoftware.Steam/.local/share/Steam").expanduser(),
        Path("~/snap/steam/common/.local/share/Steam").expanduser(),
    ]


def get_steam_path() -> Path | None:
    """Read Steam installation path from Windows registry or Linux standard paths."""
    if sys.platform != 'win32':
        for candidate in _linux_steam_candidates():
            if (candidate / "steamapps").is_dir() or (candidate / "config").is_dir():
                return candidate
        return None
    if _winreg is None:
        return None
    try:
        key = _winreg.OpenKey(_winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam")
        value, _ = _winreg.QueryValueEx(key, "SteamPath")
        _winreg.CloseKey(key)
        return Path(value)
    except Exception:
        fallback = Path("C:/Program Files (x86)/Steam")
        return fallback if fallback.exists() else None


def _parse_loginusers_vdf(vdf_path: Path) -> str:
    """Return the most recent SteamID64 from config/loginusers.vdf, or '0'."""
    try:
        text = vdf_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "0"

    users: list[tuple[bool, int, str]] = []
    current_id: str | None = None
    most_recent = False
    timestamp = 0
    brace_depth = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line == "{":
            brace_depth += 1
            continue
        if line == "}":
            if brace_depth == 2 and current_id is not None:
                users.append((most_recent, timestamp, current_id))
                current_id = None
                most_recent = False
                timestamp = 0
            brace_depth = max(0, brace_depth - 1)
            continue

        tokens = re.findall(r'"([^"]*)"', line)
        if not tokens:
            continue
        if brace_depth == 1 and len(tokens) == 1 and tokens[0].isdigit() and len(tokens[0]) == 17:
            current_id = tokens[0]
            most_recent = False
            timestamp = 0
        elif brace_depth == 2 and current_id is not None and len(tokens) >= 2:
            key_name = tokens[0].lower()
            val = tokens[1]
            if key_name == "mostrecent":
                most_recent = val == "1"
            elif key_name == "timestamp":
                try:
                    timestamp = int(val)
                except ValueError:
                    timestamp = 0

    if not users:
        return "0"
    users.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return users[0][2]


def get_steam_user_id() -> str:
    """Read the currently logged-in Steam user ID from registry or loginusers.vdf."""
    if sys.platform != 'win32':
        steam_path = get_steam_path()
        if steam_path is None:
            return "0"
        return _parse_loginusers_vdf(steam_path / "config" / "loginusers.vdf")
    if _winreg is None:
        return "0"
    try:
        key = _winreg.OpenKey(_winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess")
        value, _ = _winreg.QueryValueEx(key, "ActiveUser")
        _winreg.CloseKey(key)
        steam_id_64 = int(value) + 76561197960265728
        return str(steam_id_64)
    except Exception:
        return "0"


# ── API helpers ───────────────────────────────────────────────────────────────

# Known Steam overrides where SteamCMD only advertises a URI launcher or a
# wrapper launcher instead of the actual game executable Discord detects.
KNOWN_STEAM_APPS: dict[int, dict[str, str]] = {
    4080220: {
        "name": "EA SPORTS FC™ 27",
        "installdir": "EA SPORTS FC 27",
        "executable": "fc27.exe",
    },
    3065800: {
        "name": "Marathon",
        "installdir": "Marathon",
        "executable": "Marathon.exe",
    },
    4254230: {
        "name": "Marathon Server Slam",
        "installdir": "Marathon Server Slam",
        "executable": "Marathon.exe",
    },
}

_SKIP_LAUNCH_TYPES = frozenset({"manual", "config", "editor", "server", "tool", "other"})
_LAUNCHER_SUFFIX_RE = re.compile(r"[\s._-]*(?:pre)?launcher$", re.IGNORECASE)


def known_steam_app(appid: int) -> dict[str, str] | None:
    """Return a copy of the built-in metadata override for *appid*, if any."""
    try:
        entry = KNOWN_STEAM_APPS.get(int(appid))
    except (TypeError, ValueError):
        return None
    return dict(entry) if entry else None


def _launch_sort_key(key) -> tuple[int, int | str]:
    text = str(key)
    return (0, int(text)) if text.isdigit() else (1, text)


def _iter_windows_launch_exes(launch: dict):
    """Yield (normalized_exe, entry) for Windows .exe entries in numeric order."""
    if not isinstance(launch, dict):
        return
    for key in sorted(launch.keys(), key=_launch_sort_key):
        entry = launch[key]
        if not isinstance(entry, dict):
            continue
        cfg = entry.get("config")
        if not isinstance(cfg, dict):
            cfg = {}
        oslist = str(cfg.get("oslist", "windows") or "").lower()
        if "windows" not in oslist and oslist != "":
            continue
        exe = str(entry.get("executable", "") or "").strip()
        if exe.lower().endswith(".exe"):
            yield exe.replace("\\", "/"), entry


def _pick_windows_exe(launch: dict) -> str | None:
    """Return the best main-game Windows .exe from a SteamCMD launch dict.

    Skips launchers, anti-cheat bootstrappers, installers, crash handlers, and
    non-game tools/extras; ranks base-game default release binaries ahead of
    DLC, beta-branch, dev/test/server, or alternate launch options.
    """
    candidates = []
    for idx, (exe, entry) in enumerate(_iter_windows_launch_exes(launch)):
        launch_type = str(entry.get("type", "") or "").lower()
        if launch_type in _SKIP_LAUNCH_TYPES or is_skipped_exe(exe):
            continue
        cfg = entry.get("config") if isinstance(entry.get("config"), dict) else {}
        rank = (
            bool(cfg.get("ownsdlc")),
            bool(cfg.get("betakey")),
            is_secondary_exe(exe),
            launch_type not in ("", "default"),
            idx,
        )
        candidates.append((rank, exe))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _iter_linux_launch_exes(launch: dict):
    """Yield (normalized_exe, entry) for Linux launch entries in numeric order."""
    if not isinstance(launch, dict):
        return
    for key in sorted(launch.keys(), key=_launch_sort_key):
        entry = launch[key]
        if not isinstance(entry, dict):
            continue
        cfg = entry.get("config")
        if not isinstance(cfg, dict):
            cfg = {}
        oslist = str(cfg.get("oslist", "") or "").lower()
        if "linux" not in oslist:
            continue
        exe = str(entry.get("executable", "") or "").strip()
        lower = exe.lower()
        if not exe or "://" in exe or lower.endswith((".app", ".bat", ".cmd", ".exe")):
            continue
        yield exe.replace("\\", "/"), entry


def _pick_linux_exe(launch: dict) -> str | None:
    """Return the best native Linux executable from a SteamCMD launch dict.

    Skips launchers, anti-cheat bootstrappers, installers, crash handlers, and
    non-game tools/extras; ranks native binaries ahead of shell wrappers (.sh).
    """
    candidates = []
    for idx, (exe, entry) in enumerate(_iter_linux_launch_exes(launch)):
        launch_type = str(entry.get("type", "") or "").lower()
        if launch_type in _SKIP_LAUNCH_TYPES or is_skipped_exe(exe):
            continue
        cfg = entry.get("config") if isinstance(entry.get("config"), dict) else {}
        rank = (
            bool(cfg.get("ownsdlc")),
            bool(cfg.get("betakey")),
            is_secondary_exe(exe),
            exe.lower().endswith(".sh"),
            launch_type not in ("", "default"),
            idx,
        )
        candidates.append((rank, exe))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _exe_from_launcher_name(launch: dict, installdir: str, name: str) -> str | None:
    """Derive `<Game>.exe` (or `<Game>` on Linux) from a matching launcher entry."""
    entries = (
        list(_iter_linux_launch_exes(launch)) + list(_iter_windows_launch_exes(launch))
        if sys.platform.startswith("linux")
        else list(_iter_windows_launch_exes(launch))
    )
    for exe, _entry in entries:
        base = exe.rsplit("/", 1)[-1]
        is_exe = base.lower().endswith(".exe")
        stem = base[:-4] if is_exe else base
        stripped = _LAUNCHER_SUFFIX_RE.sub("", stem).strip(" _-.")
        if not stripped or stripped.lower() == stem.lower():
            continue
        candidate = f"{stripped}.exe" if is_exe else stripped
        if is_skipped_exe(candidate):
            continue
        if (textmatch.match_score(stripped, installdir) != textmatch.NO_MATCH
                or textmatch.match_score(stripped, name) != textmatch.NO_MATCH):
            return candidate
    return None


def _strip_installdir_prefix(executable: str, installdir: str) -> str:
    """Drop a redundant leading `<installdir>/` segment from a Discord exe path."""
    cleaned = executable.replace("\\", "/").lstrip("/")
    if "/" not in cleaned or not installdir:
        return cleaned
    head, rest = cleaned.split("/", 1)
    if rest and textmatch.normalize(head) == textmatch.normalize(installdir):
        return rest
    return cleaned


def _exes_match(steam_exe: str, discord_exe: str) -> bool:
    """True when *steam_exe* already points to the executable Discord expects."""
    s = (steam_exe or "").replace("\\", "/").lower()
    d = (discord_exe or "").replace("\\", "/").lower()
    if not s or not d:
        return False
    if "/" in d:
        return s == d or s.endswith("/" + d)
    return s.rsplit("/", 1)[-1] == d


def resolve_steam_executable(
    appid: int,
    info: dict,
    *,
    db=None,
    discord_app_id=None,
) -> str:
    """Pick the best Windows executable for a Steam app, consulting *db* when loaded.

    Known Steam overrides win first. Otherwise, if Discord's detectable database
    has a Windows executable for the app (matched by *discord_app_id* or Steam
    SKU), keep SteamCMD's clean path when it already ends in that executable, or
    use Discord's executable so Discord recognizes the running process.
    """
    known = known_steam_app(appid)
    if known:
        return known["executable"]

    current = str(info.get("executable", "") or "")
    if db is not None:
        game = None
        if discord_app_id is not None:
            getter = getattr(db, "get_game_by_app_id", None)
            if callable(getter):
                game = getter(discord_app_id)
        if game is None:
            steam_getter = getattr(db, "get_game_by_steam_app_id", None)
            if callable(steam_getter):
                game = steam_getter(appid)
        if game is not None:
            exe_getter = getattr(db, "get_win32_executable", None)
            discord_exe = exe_getter(game) if callable(exe_getter) else None
            if discord_exe:
                if current and not is_skipped_exe(current) and _exes_match(current, discord_exe):
                    return current
                return _strip_installdir_prefix(discord_exe, str(info.get("installdir", "")))
    return current


def fetch_steam_app_info(appid: int, *, quiet: bool = False) -> dict | None:
    """Fetch app info from SteamCMD API. Returns dict or None on failure."""
    url = f"{config.STEAMCMD_API_URL}/{appid}"
    try:
        if not quiet:
            loading_animation(f"Fetching Steam app info for app ID {appid}", 1.2)
        data = fetch_json(url)

        app_data   = data.get("data", {}).get(str(appid), {})
        common_cfg = app_data.get("common", {})
        app_cfg    = app_data.get("config", {})

        name       = common_cfg.get("name", f"App {appid}")
        installdir = app_cfg.get("installdir", name)
        launch     = app_cfg.get("launch", {})
        known      = known_steam_app(appid)
        if known:
            executable = known["executable"]
        elif sys.platform.startswith("linux"):
            executable = (
                _pick_linux_exe(launch)
                or _pick_windows_exe(launch)
                or _exe_from_launcher_name(launch, installdir, name)
                or sanitize_installdir(installdir)
            )
        else:
            executable = (
                _pick_windows_exe(launch)
                or _exe_from_launcher_name(launch, installdir, name)
                or f"{sanitize_installdir(installdir)}.exe"
            )

        depot_id = next(
            (k for k, v in app_data.get("depots", {}).items()
             if k.isdigit() and isinstance(v, dict)),
            None,
        )
        return {"name": name, "installdir": installdir, "executable": executable, "depot_id": depot_id}

    except NetworkError as e:
        if not quiet:
            print_color(f"[!] SteamCMD API error: {e}", Colors.YELLOW)
        return None


def _store_search(term: str) -> list:
    data = fetch_json(
        config.STEAM_STORE_SEARCH_URL,
        params={"term": term, "l": "english", "cc": "US"},
    )
    return data.get("items", []) or []


def search_steam_games(query: str, *, quiet: bool = False) -> list:
    """Search Steam store. Returns list of {id, name} dicts.

    Punctuation, symbols (®, ™, :, -, ...) and case are ignored; results are
    re-ranked locally so the closest name match comes first.
    """
    try:
        if not quiet:
            loading_animation(f"Searching Steam for '{query}'", 1.0)
        cleaned = textmatch.normalize(query)
        results = _store_search(cleaned) if cleaned else []
        if not results and query.strip() and query.strip().lower() != cleaned:
            results = _store_search(query.strip())
        # stable sort: keeps Steam's order among equally good matches
        return sorted(results, key=lambda g: textmatch.match_score(query, g.get("name", "")))
    except NetworkError as e:
        if not quiet:
            print_color(f"[!] Steam search error: {e}", Colors.YELLOW)
        return []


# ── Appmanifest generation ────────────────────────────────────────────────────

_ACF_TEMPLATE = '''"AppState"
{{
\t"appid"\t\t"{appid}"
\t"universe"\t\t"1"
\t"LauncherPath"\t\t"{launcher}"
\t"name"\t\t"{name}"
\t"StateFlags"\t\t"1026"
\t"installdir"\t\t"{installdir}"
\t"LastUpdated"\t\t"0"
\t"LastPlayed"\t\t"0"
\t"SizeOnDisk"\t\t"0"
\t"StagingSize"\t\t"1073741824"
\t"buildid"\t\t"0"
\t"LastOwner"\t\t"{owner}"
\t"DownloadType"\t\t"1"
\t"UpdateResult"\t\t"4"
\t"BytesToDownload"\t\t"1073741824"
\t"BytesDownloaded"\t\t"27262976"
\t"BytesToStage"\t\t"1073741824"
\t"BytesStaged"\t\t"27262976"
\t"TargetBuildID"\t\t"0"
\t"AutoUpdateBehavior"\t\t"0"
\t"AllowOtherDownloadsWhileRunning"\t\t"0"
\t"ScheduledAutoUpdate"\t\t"0"
\t"InstalledDepots"
\t{{
\t}}
\t"StagedDepots"
\t{{{staged}
\t}}
\t"UserConfig"
\t{{
\t}}
\t"MountedConfig"
\t{{
\t}}
}}
'''

_STAGED_DEPOT_TEMPLATE = '''
\t\t"{depot_id}"
\t\t{{
\t\t\t"manifest"\t\t"0"
\t\t\t"size"\t\t"1073741824"
\t\t\t"dlcappid"\t\t"0"
\t\t}}'''


_INVALID_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_STEAM_STORE_APP_RE = re.compile(r"store\.steampowered\.com/app/(\d+)", re.IGNORECASE)


def steam_app_id_from_link(link: object) -> str:
    """Return the Steam app ID embedded in a store link, or "" when absent."""
    if not isinstance(link, str):
        return ""
    match = _STEAM_STORE_APP_RE.search(link)
    return match.group(1) if match else ""


_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL",
                   *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def sanitize_path_component(part: str, fallback: str = "Game") -> str:
    """Make *part* a valid Windows file/folder name.

    Drops trademark symbols and characters Windows rejects (``: ? * " < > |``),
    replaces invalid characters without collapsing intentional spaces, and strips
    trailing dots/spaces.
    """
    part = (part or "").translate(str.maketrans("", "", "®™©℠“”"))
    out: list[str] = []
    i = 0
    while i < len(part):
        if _INVALID_PATH_CHARS.match(part[i]):
            while i < len(part) and _INVALID_PATH_CHARS.match(part[i]):
                i += 1
            prev_space = bool(out) and out[-1] == " "
            next_space = i < len(part) and part[i] == " "
            if out and i < len(part) and not prev_space and not next_space:
                out.append(" ")
        else:
            out.append(part[i])
            i += 1
    part = "".join(out).lstrip().rstrip(". ")
    if not part:
        return fallback
    if part.split(".")[0].upper() in _RESERVED_NAMES:
        part = f"_{part}"
    return part


def sanitize_installdir(installdir: str, fallback: str = "Game") -> str:
    """Single valid folder name for steamapps/common/<installdir>."""
    return sanitize_path_component(installdir, fallback)


def steamapps_path(steam_path: Path) -> Path:
    """Accept either a Steam/library root or its steamapps directory."""
    path = Path(steam_path).expanduser()
    return path if path.name.lower() == "steamapps" else path / "steamapps"


def is_steam_library(path: Path) -> bool:
    """True when *path* is a Steam library root or its steamapps folder."""
    path = Path(path).expanduser()
    return path.is_dir() and (
        path.name.lower() == "steamapps" or (path / "steamapps").is_dir()
    )


def generate_appmanifest(appid, name, installdir, steam_path, depot_id=None,
                         manifest_mode="legacy", *, quiet: bool = False):
    """Write an appmanifest; overwrites any existing manifest for this app ID."""
    if not str(appid).isascii() or not str(appid).isdigit() or int(appid) <= 0:
        raise ValueError("Enter a positive Steam app ID.")
    if manifest_mode not in ("legacy", "installed"):
        raise ValueError("Choose installed or legacy manifest mode.")
    name = name.replace('"', "'").replace("\\", "/").replace("\n", " ").replace("\r", " ")
    steam_root = get_steam_path() or steamapps_path(steam_path).parent
    if sys.platform == "win32":
        launcher = str(steam_root / "steam.exe").replace("/", "\\\\")
    else:
        launcher = str(steam_root / "steam.sh")
    acf_content = _ACF_TEMPLATE.format(
        appid=appid,
        launcher=launcher,
        name=name.replace('"', "'"),
        installdir=sanitize_installdir(installdir),  # must match steam_fake_exe_path
        owner=get_steam_user_id(),
        staged=_STAGED_DEPOT_TEMPLATE.format(depot_id=depot_id) if depot_id else "",
    )
    if manifest_mode == "installed":
        acf_content = ('"AppState"\n{\n'
                       f'\t"appid"\t\t"{int(appid)}"\n'
                       f'\t"name"\t\t"{name}"\n'
                       '\t"StateFlags"\t\t"4"\n'
                       f'\t"installdir"\t\t"{sanitize_installdir(installdir)}"\n'
                       '}\n')
    acf_path = steamapps_path(steam_path) / f"appmanifest_{int(appid)}.acf"
    try:
        acf_path.parent.mkdir(parents=True, exist_ok=True)
        if acf_path.is_dir():
            shutil.rmtree(acf_path)
        with open(acf_path, "w", encoding="utf-8") as f:
            f.write(acf_content)
        if not quiet:
            print_color(f"[OK] Created Steam manifest: {acf_path}", Colors.GREEN, bold=True)
        return acf_path
    except Exception as e:
        if not quiet:
            print_color(f"[ERROR] Could not write the Steam manifest: {e}", Colors.RED, bold=True)
        return None


# ── Fake exe placement (shared by CLI and GUI) ───────────────────────────────

def steam_fake_exe_path(steam_path: Path, installdir: str, executable: str) -> Path:
    """Return steamapps/common/<installdir>/<executable> under *steam_path*.

    Both parts are sanitized so names like "Call of Duty®: Modern Warfare®"
    become valid Windows paths.
    """
    install = steamapps_path(steam_path) / "common" / sanitize_installdir(installdir)
    return executable_path(install, executable)


def executable_path(directory: Path, executable: str) -> Path:
    """Resolve a relative EXE path without silently discarding parent segments.

    Parent segments may return to the selected directory, as in
    ../EA SPORTS FC 27/fc27.exe, but the final path must stay inside it.
    """
    raw = executable.strip().replace("\\", "/")
    windows_path = PureWindowsPath(raw)
    if windows_path.drive or windows_path.root:
        raise ValueError("Enter an executable path relative to the selected folder.")
    parts = [p if p in (".", "..") else sanitize_path_component(p)
             for p in raw.split("/") if p]
    if not parts or parts[-1] in (".", ".."):
        raise ValueError("Enter an executable filename (for example, fc27.exe).")
    if sys.platform == "win32" and not parts[-1].lower().endswith(".exe"):
        parts[-1] += ".exe"
    base = Path(directory).expanduser().resolve()
    target = base.joinpath(*parts).resolve()
    if not target.is_relative_to(base):
        raise ValueError("Executable path must stay inside the selected install/output folder.")
    return target


def manual_steam_info(appid, installdir: str, executable: str, name: str | None = None) -> dict:
    """Build the app info for a hand-entered Steam setup (no Steam lookup).

    Used when the user supplies the app ID, install folder and executable
    themselves, for example from a community guide. Raises ValueError with a
    user-facing message when a required value is missing or invalid.
    """
    try:
        app = int(str(appid).strip())
    except (TypeError, ValueError):
        raise ValueError("Enter a positive numeric Steam app ID.") from None
    if app <= 0:
        raise ValueError("Enter a positive numeric Steam app ID.")
    if not (installdir or "").strip():
        raise ValueError("Enter the install folder (the name under steamapps/common).")
    exe = (executable or "").strip().replace("\\", "/")
    if not exe:
        raise ValueError("Enter the executable path, relative to the install folder.")
    return {
        "name": (name or "").strip() or f"App {app}",
        "installdir": sanitize_installdir(installdir),
        "executable": exe,
        "depot_id": None,
    }


def create_steam_fake_exe(faker, fake_exe_path: Path, executable: str, *, quiet: bool = False) -> bool:
    """Copy the faker exe to *fake_exe_path*. Returns True on success."""
    try:
        if not quiet:
            loading_animation(f"Creating {executable.split('/')[-1]}", 0.8)
        faker.copy_exe_to(fake_exe_path)
        if not quiet:
            print_color(f"[OK] Created game file: {fake_exe_path}", Colors.GREEN, bold=True)
        return True
    except Exception as e:
        if not quiet:
            print_color(f"[ERROR] Could not create the game file: {e}", Colors.RED, bold=True)
        return False


def delete_steam_game(steam_path: Path, appid: int, installdir: str, executable: str) -> dict:
    """Delete fake executable, helper files, manifest, and empty install folder.

    Returns a dict with paths and boolean statuses:
    {
        "manifest": (Path, bool),
        "executable": (Path, bool),
        "helpers": list[Path],
        "folder": (Path, bool),
    }
    """
    results = {
        "manifest": (None, False),
        "executable": (None, False),
        "helpers": [],
        "folder": (None, False),
    }

    # 1. Manifest
    try:
        acf_path = steamapps_path(steam_path) / f"appmanifest_{int(appid)}.acf"
        if acf_path.exists():
            if acf_path.is_dir():
                shutil.rmtree(acf_path)
            else:
                acf_path.unlink()
            results["manifest"] = (acf_path, True)
        else:
            results["manifest"] = (acf_path, False)
    except Exception:
        results["manifest"] = (None, False)

    # 2. Executable & helper files
    try:
        fake_exe = steam_fake_exe_path(steam_path, installdir, executable)
        if fake_exe.exists():
            if fake_exe.is_dir():
                shutil.rmtree(fake_exe)
            else:
                fake_exe.unlink()
            results["executable"] = (fake_exe, True)
        else:
            results["executable"] = (fake_exe, False)

        parent = fake_exe.parent
        try:
            from .faker import remove_owned_helpers
            results["helpers"].extend(remove_owned_helpers(parent))
        except Exception:
            pass

        # 3. Clean up empty install dir and parent dirs up to steamapps/common
        common_dir = steamapps_path(steam_path) / "common"
        install_dir = common_dir / sanitize_installdir(installdir)
        folder_deleted = False
        curr = parent
        while curr != common_dir and curr.parent != curr and curr.is_relative_to(common_dir):
            try:
                if not any(curr.iterdir()):
                    curr.rmdir()
                    if curr == install_dir:
                        folder_deleted = True
                    curr = curr.parent
                else:
                    break
            except Exception:
                break
        results["folder"] = (install_dir, folder_deleted)
    except Exception:
        pass

    return results


# ── Interactive UI for Steam Quest Mode ───────────────────────────────────────

def _resolve_steam_path(*, prompt_if_detected: bool = True) -> Path | None:
    """Auto-detect Steam library, prompting when missing (or when *prompt_if_detected*)."""
    steam_path = get_steam_path()
    if steam_path and is_steam_library(steam_path):
        if not prompt_if_detected:
            return steam_path
        print_color(f"[*] Steam library: {steam_path}", Colors.CYAN)
    else:
        steam_path = None
        print_color("[!] Steam was not detected.", Colors.YELLOW)
    manual = input(
        f"{Colors.BOLD}Steam library or steamapps folder{Colors.RESET}"
        f"{' (blank = use detected)' if steam_path else ''}: "
    ).strip().strip('"')
    if not manual:
        if steam_path:
            return steam_path
        print_color("[!] No Steam library provided. Returning to the menu.", Colors.YELLOW)
        return None
    path = Path(manual).expanduser()
    if not is_steam_library(path):
        print_color(
            f"[ERROR] Steam library not found: {path}. "
            "Choose the Steam folder that contains steamapps.",
            Colors.RED,
        )
        return None
    return path


def _pick_steam_game(query: str) -> dict | None:
    """Search Steam and let the user choose a game."""
    if query.isascii() and query.isdigit() and int(query) > 0:
        return {"id": int(query), "name": f"App {int(query)}"}
    results = search_steam_games(query)
    if not results:
        print_color(f"[!] No Steam results match \"{query}\".", Colors.YELLOW)
        return None

    found = f"{len(results)} {'result' if len(results) == 1 else 'results'}"
    print(f"\n{Colors.BOLD}{Colors.GREEN}Found {found}:{Colors.RESET}")
    for idx, game in enumerate(results, 1):
        print(f"  {Colors.BOLD}{Colors.CYAN}{idx:2d}.{Colors.RESET} {Colors.WHITE}{game['name']}{Colors.RESET}  {Colors.GRAY}(app ID {game['id']}){Colors.RESET}")
    print()

    raw = input(f"{Colors.BOLD}Select a game{Colors.RESET} [1-{len(results)}] (b = back): ").strip()
    if raw.lower() in ('back', 'b', ''):
        return None
    try:
        idx = int(raw)
        if not 1 <= idx <= len(results):
            raise ValueError
    except ValueError:
        print_color(f"[ERROR] Choose a number from 1 to {len(results)}.", Colors.RED)
        return None
    return results[idx - 1]


def _prompt_app_info_manually(appid: int) -> dict:
    """Fallback: ask user to type Steam app info."""
    print_color("[!] Could not fetch Steam app info.", Colors.YELLOW)
    print_color("[*] Enter the details manually:", Colors.CYAN)
    default_exe = "Game.exe" if sys.platform == "win32" else "Game"
    exe_example = "Bin/Game.exe" if sys.platform == "win32" else "bin/game or Game.exe"
    return {
        "name":       input(f"  {Colors.BOLD}Game name{Colors.RESET}: ").strip() or f"App {appid}",
        "installdir": input(f"  {Colors.BOLD}Install folder{Colors.RESET} (under steamapps/common): ").strip() or f"App{appid}",
        "executable": input(f"  {Colors.BOLD}Executable{Colors.RESET} (for example, {exe_example}): ").strip() or default_exe,
        "depot_id":   None,
    }


def steam_quest_mode(
    faker,
    db=None,
    *,
    tracker=None,
    session_store=None,
    minutes: float | None = None,
    auto_close: bool | None = None,
) -> None:
    """Write a Steam manifest and headless game file for a Steam quest."""
    print_boxed_title("STEAM QUEST", width=55, color=Colors.CYAN)

    try:
        steam_path = _resolve_steam_path(prompt_if_detected=False)
    except TypeError:
        steam_path = _resolve_steam_path()
    if not steam_path:
        return
    print_color(f"[*] Steam library: {steam_path} (type 'path <dir>' to change)", Colors.GRAY)

    while True:
        query = input(f"\n{Colors.BOLD}Game name or Steam app ID{Colors.RESET} (b = back): ").strip()
        if query.lower() in ('back', 'b', ''):
            return
        if query.lower().startswith("path "):
            candidate = Path(query[5:].strip().strip('"')).expanduser()
            if is_steam_library(candidate):
                steam_path = candidate
                print_color(f"[OK] Steam library: {steam_path}", Colors.GREEN)
            else:
                print_color(f"[ERROR] Steam library not found: {candidate}.", Colors.RED)
            continue

        game = _pick_steam_game(query)
        if not game:
            continue

        appid = int(game['id'])
        fetched = fetch_steam_app_info(appid)
        if fetched:
            info = dict(fetched)
            info["executable"] = resolve_steam_executable(appid, info, db=db)
        else:
            info = _prompt_app_info_manually(appid)
        info['installdir'] = sanitize_installdir(info['installdir'])
        mode = "installed"

        while True:
            try:
                fake_exe_path = steam_fake_exe_path(steam_path, info['installdir'], info['executable'])
            except ValueError as e:
                print_color(f"[ERROR] {e}", Colors.RED)
                break
            acf_path = steamapps_path(steam_path) / f'appmanifest_{appid}.acf'
            print(f"\n  {Colors.BOLD}{info['name']}{Colors.RESET} (app ID {appid}) · mode: {mode}")
            print(f"  Manifest:  {Colors.GRAY}{acf_path}{Colors.RESET}")
            print(f"  Game file: {Colors.GRAY}{fake_exe_path}{Colors.RESET}")

            raw_action = input(
                f"{Colors.BOLD}Action{Colors.RESET} [Enter/l] launch  [e] edit overrides  [d] delete  [b] back: "
            ).strip().lower()
            if raw_action in ("b", "back"):
                break
            if raw_action in ("e", "edit"):
                install_override = input(f"  Install folder [{info['installdir']}]: ").strip()
                if install_override:
                    info['installdir'] = sanitize_installdir(install_override)
                override = input(f"  Executable [{info['executable']}]: ").strip()
                if override:
                    info['executable'] = override.replace("\\", "/")
                new_mode = input(f"  Manifest style [installed/legacy] [{mode}]: ").strip().lower()
                if new_mode in ("installed", "legacy"):
                    mode = new_mode
                elif new_mode:
                    print_color("[ERROR] Choose installed or legacy.", Colors.RED)
                continue
            if raw_action in ("d", "delete"):
                res = delete_steam_game(steam_path, appid, info['installdir'], info['executable'])
                deleted = False
                if res.get("manifest") and res["manifest"][1]:
                    print_color(f"[OK] Deleted manifest: {res['manifest'][0]}", Colors.GREEN)
                    deleted = True
                if res.get("executable") and res["executable"][1]:
                    print_color(f"[OK] Deleted game file: {res['executable'][0]}", Colors.GREEN)
                    deleted = True
                if res.get("folder") and res["folder"][1]:
                    print_color(f"[OK] Removed empty folder: {res['folder'][0]}", Colors.GREEN)
                    deleted = True
                if not deleted:
                    print_color("[!] No Steam files were deleted.", Colors.YELLOW)
                break
            if raw_action not in ("", "l", "launch", "y", "yes"):
                print_color("[ERROR] Enter l, e, d, or b.", Colors.RED)
                continue

            acf = generate_appmanifest(
                appid, info['name'], info['installdir'], steam_path,
                depot_id=info.get('depot_id'), manifest_mode=mode,
            )
            if not acf:
                print_color("[ERROR] Could not create the Steam manifest.", Colors.RED)
                break

            if not create_steam_fake_exe(faker, fake_exe_path, info['executable']):
                acf.unlink(missing_ok=True)
                break

            mins = float(config.QUEST_MINUTES if minutes is None else minutes)
            close = bool(config.AUTO_CLOSE if auto_close is None else auto_close)
            duration_s = max(1.0, mins * 60.0)
            start_time = time.time()
            control_file = (
                session_store.new_control_file(info['name'])
                if session_store is not None
                else None
            )
            launch_kwargs = {
                "duration_s": duration_s,
                "start_time": start_time,
                "auto_close": close,
                "announce": False,
            }
            if control_file is not None:
                launch_kwargs["control_file"] = control_file
            try:
                proc = faker.launch_executable(fake_exe_path, **launch_kwargs)
            except TypeError:
                proc = faker.launch_executable(fake_exe_path)
            if not proc:
                delete_steam_game(steam_path, appid, info['installdir'], info['executable'])
                break

            cleanup_root = steamapps_path(steam_path) / "common"
            helpers = (
                tuple(faker.owned_helpers(fake_exe_path.resolve().parent))
                if hasattr(faker, "owned_helpers")
                else ()
            )
            if tracker is not None and proc:
                extra_kw = {}
                if control_file is not None:
                    extra_kw["control_file"] = control_file
                    extra_kw["wall_started"] = start_time
                tracker.add(
                    fake_exe_path.name,
                    proc,
                    fake_exe_path,
                    duration_s=duration_s,
                    auto_close=close,
                    cleanup_root=cleanup_root,
                    cleanup_files=helpers,
                    cleanup_extra=(acf,),
                    remaining_time_delay_s=config.remaining_time_delay_s(),
                    **extra_kw,
                )

            rec_id = None
            if session_store is not None and proc and getattr(proc, "pid", None):
                rec = session_store.register(
                    name=info['name'],
                    exe_path=fake_exe_path,
                    pid=proc.pid,
                    duration_s=duration_s,
                    started=start_time,
                    auto_close=close,
                    control_file=control_file,
                    cleanup_root=cleanup_root,
                    cleanup_files=helpers,
                    cleanup_extra=(acf,),
                    kind="steam",
                )
                rec_id = rec.id

            id_tag = f"#{rec_id} " if rec_id is not None else ""
            ac_text = "auto-close ON" if close else "auto-close OFF"
            print_color(
                f"[OK] {id_tag}{info['name']} running through Steam (app ID {appid}, "
                f"{mins:g}m, {ac_text}).",
                Colors.GREEN,
                bold=True,
            )
            break
