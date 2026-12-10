#!/usr/bin/env python3
"""
Backward-compatible entry point.

Usage:
    python orbifier.py              (desktop GUI)
    python orbifier.py --cli        (terminal menu)
    python orbifier.py <command>    (CLI subcommand, e.g. `ls`, `quests`, `--help`)
    python -m orbifier              (package-style, same flags)

When launched with --headless-timer or --timer-mode (by a renamed copy of
itself), it runs the fake game keep-alive instead of the GUI or menu.
Dispatch lives in orbifier/__main__.py.
"""

from orbifier.__main__ import main

if __name__ == "__main__":
    main()
