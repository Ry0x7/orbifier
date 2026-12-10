"""
main.py – Application entry point and main loop.
"""

import os
import time

from . import config
from .ui import Colors, print_color, print_banner, print_menu, show_credits
from .faker import GameFaker, manual_mode
from .discord_db import DiscordGamesDB, database_mode
from .quest_board_cli import quest_board_mode, session_cleanup
from .quests import QuestTracker
from .steam import steam_quest_mode
from .updater import auto_update
from .errors import DatabaseLoadError


def _run_update_check() -> None:
    """Run the startup update check unless the user turned it off."""
    if not config.CHECK_UPDATES:
        return
    try:
        auto_update()
    except Exception:
        pass


def _cleanup_session_quests(tracker) -> None:
    """Apply the one session-cleanup decision when the menu closes."""
    if not tracker.quests:
        return
    cleanup = session_cleanup()
    count = len(tracker.quests)
    if cleanup.stop_quests:
        tracker.stop_all(clean_files=cleanup.clean_files)
    print_color(cleanup.exit_text(count), cleanup.exit_color)


def main() -> None:
    """Main application loop."""
    _run_update_check()

    print_banner()

    db = None
    try:
        db = DiscordGamesDB()
    except DatabaseLoadError as e:
        print_color(f"[!] Game database unavailable: {e}", Colors.YELLOW)
        print_color("[*] Starting without it; Quest Board and Steam Quest still work.", Colors.GRAY)

    faker = GameFaker()
    tracker = QuestTracker(config.QUEST_MINUTES * 60)
    print_color("[OK] Ready.", Colors.GREEN)
    time.sleep(0.5)

    try:
        while True:
            try:
                os.system('cls' if os.name == 'nt' else 'clear')
                print_banner()

                if db is not None and db.source:
                    print_color(f"[*] Active database: {db.source} · {len(db.games):,} games", Colors.GRAY)

                print_menu()
                choice = input(f"{Colors.BOLD}Select an option{Colors.RESET} [1-6]: ").strip().lstrip('\ufeff')

                if choice == '1':
                    if db is None:
                        try:
                            db = DiscordGamesDB()
                        except DatabaseLoadError as e:
                            print_color(f"[ERROR] Game database unavailable: {e}", Colors.RED, bold=True)
                            print_color("[!] Check your connection, then try again.", Colors.YELLOW)
                            time.sleep(config.SLEEP_LONG)
                            continue
                        print_color(f"[OK] Game database loaded: {db.source} · {len(db.games):,} games.", Colors.GREEN)
                        time.sleep(config.SLEEP_SHORT)
                    database_mode(db, faker)
                elif choice == '2':
                    quest_board_mode(db, faker, tracker)
                elif choice == '3':
                    manual_mode(faker)
                elif choice == '4':
                    steam_quest_mode(faker, db=db)
                elif choice == '5':
                    show_credits()
                elif choice == '6':
                    print_color(f"\n[*] Thanks for using Orbifier.", Colors.CYAN, bold=True)
                    print_color(f"[*] Developed by {config.DEVELOPER}.", Colors.GRAY)
                    print_color("[*] May your orbs be plentiful.", Colors.MAGENTA)
                    break
                else:
                    print_color("\n[ERROR] Enter a number from 1 to 6.", Colors.RED)
                    time.sleep(config.SLEEP_SHORT)

            except KeyboardInterrupt:
                print_color("\n\n[!] Interrupted.", Colors.YELLOW)
                print_color("[*] Thanks for using Orbifier.\n", Colors.CYAN)
                break
    finally:
        _cleanup_session_quests(tracker)
