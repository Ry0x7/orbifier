#!/usr/bin/env python3
"""
Entry point for orbifier-cli.exe: the terminal-only build (no Tk, no GUI).

Never imports tkinter, orbifier.gui, orbifier.timer or orbifier.tray; those are
excluded from orbifier-cli.spec. Fake game copies of this exe re-launch it with
--headless-timer.
"""

import sys


def main() -> int:
    if "--timer-mode" in sys.argv:  # the Tk timer is not bundled here
        sys.argv[sys.argv.index("--timer-mode")] = "--headless-timer"
    if "--headless-timer" in sys.argv:
        from orbifier.headless_timer import run_headless_timer
        return run_headless_timer()
    from orbifier.__main__ import run_cli
    return run_cli(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
