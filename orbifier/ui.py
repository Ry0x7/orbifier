"""
ui.py – Terminal UI helpers: colors, banners, animations, menus, credits.
"""

import os
import sys
import time

from . import config


class Colors:
    RESET   = '\033[0m'
    BOLD    = '\033[1m'
    RED     = '\033[91m'
    GREEN   = '\033[92m'
    YELLOW  = '\033[93m'
    BLUE    = '\033[94m'
    MAGENTA = '\033[95m'
    CYAN    = '\033[96m'
    WHITE   = '\033[97m'
    GRAY    = '\033[90m'


class _NoColors:
    """Same attribute names as Colors, but every value is empty (plain text)."""
    RESET = BOLD = RED = GREEN = YELLOW = BLUE = MAGENTA = CYAN = WHITE = GRAY = ''


# Optional output hook (set by the GUI). When set, print_color() also forwards
# (text, color) to it, and loading_animation() skips the terminal spinner.
# The CLI never sets it, so terminal behaviour is unchanged.
_output_hook = None


def set_output_hook(hook) -> None:
    """Register a callable(text, color) that receives every print_color() message."""
    global _output_hook
    _output_hook = hook


# Fast mode (set by the scriptable CLI): skip cosmetic spinners and delays.
_fast_mode: bool = False

# None = auto: colors unless NO_COLOR is set or stdout is not a terminal.
_color_enabled: bool | None = None


def set_fast_mode(enabled: bool) -> None:
    """Skip loading_animation() delays when *enabled*."""
    global _fast_mode
    _fast_mode = bool(enabled)


def is_fast_mode() -> bool:
    return _fast_mode


def set_color_enabled(enabled: bool | None) -> None:
    """Force colors on/off, or pass None to auto-detect."""
    global _color_enabled
    _color_enabled = enabled


def color_enabled() -> bool:
    """True when terminal output should carry ANSI color codes."""
    if _color_enabled is not None:
        return _color_enabled
    if os.environ.get("NO_COLOR"):
        return False
    try:
        return sys.stdout.isatty()
    except Exception:
        return False


def _palette():
    return Colors if color_enabled() else _NoColors


def enable_windows_ansi() -> None:
    """Turn on VT100 escape processing for stdout's Windows console (no-op elsewhere)."""
    if os.name != "nt":
        return
    try:
        if not sys.stdout.isatty():
            return
        import ctypes
        import msvcrt
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdout.fileno()))
        mode = ctypes.c_uint32()
        kernel32 = ctypes.windll.kernel32
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
            kernel32.SetConsoleMode(handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING)
    except Exception:
        pass


def print_color(text, color=Colors.WHITE, bold=False):
    """Print colored text."""
    if color_enabled():
        style = Colors.BOLD if bold else ''
        print(f"{style}{color}{text}{Colors.RESET}")
    else:
        print(text)
    if _output_hook is not None:
        _output_hook(text, color)


def print_boxed_title(title, width=50, color=Colors.CYAN):
    """Print a boxed title with ASCII borders."""
    c = _palette()
    color = color if c is Colors else ''
    border = f"{c.BOLD}{color}{'+' + '-' * (width - 2) + '+'}{c.RESET}"
    title_padding = (width - len(title) - 4) // 2
    extra_space = (width - len(title) - 4) % 2
    title_line = (
        f"{c.BOLD}{color}|{c.RESET}"
        f"{' ' * title_padding}{c.BOLD}{title}{c.RESET}"
        f"{' ' * (title_padding + extra_space)}"
        f"{c.BOLD}{color}|{c.RESET}"
    )
    print(f"\n{border}")
    print(title_line)
    print(f"{border}\n")


def print_banner():
    """Display ASCII banner."""
    banner = f"""
{Colors.CYAN}{Colors.BOLD}
                                                                
 _____ _____ _____ _____ _____ _____ _____ _____ 
|     | __  | __  |     |   __|     |   __| __  |
|  |  |    -| __ -|-   -|   __|-   -|   __|    -|
|_____|__|__|_____|_____|__|  |_____|_____|__|__|
                                                                
{Colors.RESET}
    {Colors.GRAY}Developer: {Colors.CYAN}{config.DEVELOPER}{Colors.RESET}
    {Colors.GRAY}Version: {Colors.WHITE}{config.VERSION}{Colors.RESET}
    {Colors.GRAY}Database: {Colors.GREEN}Discord API + GitHub backup{Colors.RESET}
    {Colors.BOLD}{Colors.RED}EDUCATIONAL USE ONLY - USE AT YOUR OWN RISK{Colors.RESET}
"""
    print(banner)

    from .faker import is_process_elevated, ELEVATED_WARNING  # lazy: faker imports ui
    if is_process_elevated():
        print_color(f"    [!] {ELEVATED_WARNING}\n", Colors.YELLOW, bold=True)


def loading_animation(text, duration=1.5):
    """Display loading animation."""
    if _output_hook is not None or _fast_mode:
        return  # GUI shows its own busy indicator; fast CLI skips the delay
    frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
    if (sys.stdout.encoding or '').lower().replace('-', '') != 'utf8':
        frames = ['|', '/', '-', '\\']
    c = _palette()
    end_time = time.time() + duration
    i = 0
    while time.time() < end_time:
        sys.stdout.write(f"\r{c.CYAN}{frames[i % len(frames)]}{c.RESET} {text}")
        sys.stdout.flush()
        time.sleep(0.1)
        i += 1
    sys.stdout.write("\r" + " " * (len(text) + 5) + "\r")
    sys.stdout.flush()


def ask_confirm(prompt="Create and launch?", allow_delete=True) -> bool | str:
    """Ask a confirmation question. Returns True if confirmed, 'delete' if 'd', False otherwise."""
    suffix = " [Y/n] (or 'd' to delete): " if allow_delete else " [Y/n]: "
    answer = input(f"\n{Colors.BOLD}{prompt}{Colors.RESET}{suffix}").strip().lower()
    if allow_delete and answer in ('d', 'delete'):
        return 'delete'
    return answer in ('', 'y', 'yes')


def print_menu():
    """Display main menu."""
    print_boxed_title("MAIN MENU", width=50, color=Colors.CYAN)
    entries = (
        ("1.", Colors.GREEN, "Game Database", "Search Discord's game list"),
        ("2.", Colors.MAGENTA, "Quest Board", "Browse and launch active quests"),
        ("3.", Colors.GREEN, "Manual EXE", "Launch a custom executable"),
        ("4.", Colors.MAGENTA, "Steam Quest", "Write a Steam manifest"),
        ("5.", Colors.YELLOW, "Credits", ""),
        ("6.", Colors.RED, "Exit", ""),
    )
    for number, color, label, description in entries:
        line = f"  {Colors.BOLD}{color}{number}{Colors.RESET} {label}"
        if description:
            line += " " * (17 - len(label)) + f"{Colors.GRAY}{description}{Colors.RESET}"
        print(line)
    print()


def credits_text(c=Colors, enter_prompt=True) -> str:
    """Return the credits text. Pass ``c=_NoColors`` for plain text."""
    text = f"""
    {c.BOLD}Developer:{c.RESET} {c.CYAN}{config.DEVELOPER}{c.RESET}
    {c.BOLD}Version:{c.RESET}   {c.WHITE}{config.VERSION}{c.RESET}

    {c.BOLD}Description:{c.RESET}
    Orbifier copies a small game file under the executable name Discord
    expects and starts it, so Discord detects the game as running.

    {c.BOLD}Before you start:{c.RESET} {c.RED}Discord must be running for detection to work.{c.RESET}

    {c.BOLD}How it works:{c.RESET}
    1. Loads Discord's detectable game list.
    2. Finds the executable name Discord expects for the game.
    3. Copies the game file into OUTPUT FOLDER.
    4. Starts it and tracks a countdown.
    5. Discord sees the process name and treats the game as running.
    6. Keep it running while the quest is active.

    {c.BOLD}Steam Quest:{c.RESET}
    Some quests also need Steam to see the game as installed.
    Steam Quest writes two files into your Steam library:
    1. A minimal appmanifest_<appid>.acf in steamapps/.
    2. A game file in steamapps/common/<installdir>/.
    Discord then sees the manifest and the running process.

    {c.BOLD}Game database sources:{c.RESET}
    • Primary: Discord API
    • Backup:  GitHub Archive by Cynosphere

    {c.BOLD}Quest Board data:{c.RESET}
    • Quest and region data: discordquest.com (unofficial public dataset)
    • Regions are informational only; Discord decides eligibility.
    • No Discord token is used.

    {c.BOLD}Tips:{c.RESET}
    • Use Steam Quest when a quest needs Steam to see the game installed.
    • Find Steam app IDs at https://steamdb.info
    • Launch as many quests as you need; each appears in ACTIVE QUESTS.
    • Each launch uses the timer in SETTINGS (default: {config.QUEST_MINUTES:g} minutes,
      remaining-time delay {config.remaining_time_delay_s():g}s after 00:00 when auto-close is on).

    {c.BOLD}{c.RED}WARNING - EDUCATIONAL USE ONLY - USE AT YOUR OWN RISK{c.RESET}
    • You are responsible for complying with Discord's Terms of Service.
    • The author is not responsible for any consequences.

    {c.BOLD}{c.GREEN}Original author and source:{c.RESET}
    Orbifier is based on and forked from {c.BOLD}orbshacker{c.RESET} by {c.CYAN}Strykey{c.RESET}.
    All core spoofing concepts and original foundations are credited to Strykey:
    {c.CYAN}https://github.com/strykey/orbshacker{c.RESET}

    {c.GRAY}Maintained by: {config.DEVELOPER}{c.RESET}

    {c.BOLD}{c.MAGENTA}Support the project:{c.RESET} {c.CYAN}{config.KOFI_URL}{c.RESET}
"""
    if enter_prompt:
        text += f"    {c.GRAY}Press Enter to return to the menu...{c.RESET}\n"
    return text


def show_credits():
    """Display credits."""
    print_boxed_title("CREDITS", width=65, color=Colors.CYAN)
    print(credits_text())
    input()
