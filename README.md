<p align="center">
  <img src="docs/banner.png" alt="Orbifier" width="100%"/>
</p>

<p align="center">
  <a href="https://github.com/Ry0x7/orbifier/releases/latest"><img src="https://img.shields.io/github/v/release/Ry0x7/orbifier" alt="release"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-blue" alt="license"/></a>
  <img src="https://img.shields.io/badge/platform-Windows-blue" alt="platform"/>
  <a href="https://ko-fi.com/ry0x7"><img src="https://img.shields.io/badge/Ko--fi-support-FF5E5B?logo=ko-fi&logoColor=white" alt="Ko-fi"/></a>
</p>

> [!WARNING]
> **EDUCATIONAL USE ONLY. USE AT YOUR OWN RISK.**
> Orbifier exists to demonstrate how process-name based game detection works. Faking game activity can violate Discord's Terms of Service and individual quest rules, and may get rewards withheld or your account actioned. Steam mode writes files into your real Steam library. The author takes no responsibility for any consequences. See [Legal](#legal).

> [!NOTE]
> **Attribution & Original Source:** Orbifier is directly based on and forked from **[orbshacker](https://github.com/strykey/orbshacker)** created by **[Strykey](https://github.com/strykey)**. All credit for the original game-spoofing technique, research into Discord's detectable game registry, and initial design goes to Strykey. Orbifier extends the original concept under GPL-3.0 with a retro pixel-art interface, a regional Quest Board, multi-quest tracking, Steam integration, synchronized keep-alive timer windows with system tray support, and automatic workspace clean up.

## What it is

Discord decides which game you are playing by inspecting visible top-level windows and process names. Orb quests only need that executable name to be detected. Orbifier looks up the exact executable name Discord expects for a game, copies a small game file under that name, starts it, and lists it in an ACTIVE QUESTS panel with a countdown so you can track and stop it when you are done.
It is an **educational project** based on Strykey's [orbshacker](https://github.com/strykey/orbshacker); **use it at your own risk** and read the [Legal](#legal) section before you do.

## Screens

| | |
|---|---|
| ![Home](docs/screenshot-home.png) | ![Quest Board](docs/screenshot-quests.png) |
| **Home**: the six-button main menu, SETTINGS and TRAY, and a live strip of active quests. | **Quest Board**: active quests grouped by campaign, with region filters, quest details, and one-click desktop or Steam launches. |
| ![Game Database](docs/screenshot-database.png) | ![Steam Quest](docs/screenshot-steam.png) |
| **Game Database**: search Discord's official game list, choose the output folder, set the timer, and launch or delete the game file. | **Steam Quest**: search the Steam store, choose the install folder and manifest mode, then create and launch the game file. |
| ![Active quests](docs/screenshot-active.png) | ![Console menu (CLI)](docs/screenshot-cli.png) |
| **Active quests**: multi-quest tracking with live block progress, countdowns, and STOP / STOP ALL controls. | **CLI (`orbifier-cli.exe` / `--cli`)**: terminal Quest Board, Game Database, Manual EXE, and Steam Quest without opening the GUI window. |

The **Quest Board** screen is reachable from the **QUEST BOARD** button. It lists active
quests across regions and can launch a quest's desktop game file or Steam setup directly.

## Get it

- **Prebuilt:** grab one or both from the [Releases](https://github.com/Ry0x7/orbifier/releases)
  page and run it. Nothing to install. Windows SmartScreen may warn about an unsigned exe.
  - `orbifier.exe`: the desktop GUI plus the full CLI (`orbifier.exe --cli` or any subcommand).
  - `orbifier-cli.exe`: a lightweight terminal-only binary (`console=True`, no GUI/Tk payload)
    that runs natively in PowerShell, cmd, Windows Terminal, or over SSH.
- **From source:** clone the repo and run `run.bat`. On first run it creates a `.venv` and
  installs `requirements.txt` (Python 3 required). `run.bat --cli` opens the CLI.

| Flag | What happens |
|---|---|
| *(none)* | `orbifier.exe`: opens the pixel-art window. `orbifier-cli.exe`: opens the interactive CLI. |
| `--cli` | Opens the CLI (the GUI exe attaches a console for it). |
| `<subcommand>` | Runs a [CLI](#cli-orbifier-cliexe----cli) subcommand (`quests`, `db`, `manual`, `steam`, `active`, `timer`, `stop`, `config`, ...); `-h` / `--help` and `-V` / `--version` also work. |
| `--headless-timer` | Internal: runs the windowless keep-alive. CLI launches start their game-file copies with it; you do not need it yourself. |
| `--timer-mode` | Internal: runs the Tk keep-alive window used by GUI launches (`orbifier-cli.exe` maps it to `--headless-timer`). |

## How a quest run works

1. You pick a game on the Game Database screen (or type an executable name on Manual EXE) and select the timer duration.
2. Orbifier copies itself (the frozen exe) or `pythonw.exe` (source run) into
   the selected **OUTPUT FOLDER** under the game's executable name, e.g. `hollow_knight.exe`.
   That copy is the **game file**.
   Manual EXE and Game Database screens share this folder selection; it defaults to the
   `OUTPUT_DIR` setting when set, otherwise `Desktop\<FAKE_EXE_DIR>\`.
   Use **BROWSE** or type a directory. The CLI also prompts for an optional output folder.
   On a source run, the copied interpreter's runtime DLLs and Tcl/Tk files live once in
   `_orbifier_runtime_<version>` inside that output folder, so a second game in the same
   folder reuses it instead of copying again. That folder is removed once the last game
   file in it is deleted, and files that were already there are left alone.
3. It launches that copy with a compact keep-alive window displaying the active game title and countdown timer.
4. Discord scans running top-level windows, detects the game process name, and treats the game as actively played.
   Discord has to be running for detection to work.
5. You can keep the timer window open, minimize it, or click **TRAY** to tuck it into the notification area (Discord continues detection while in tray).
6. ACTIVE QUESTS counts down in perfect sync with the keep-alive window. When time elapses:
   - If **AUTO-CLOSE** is on (default), the process terminates; **AUTO-CLEAN**
     removes the `.exe` and empty directories when it is on.
   - If off, STOP terminates the process. STOP and STOP ALL respect **AUTO-CLEAN**;
     when it is off, CLEAR dismisses a stopped row without deleting files.
   - Explicit DELETE in the setup screens still removes the game file and helper files.
   - Closing the keep-alive window manually is also a stop; **AUTO-CLEAN** removes
     files when it is on.
   - Closing Orbifier stops active quests when **CLOSE_QUESTS_ON_EXIT** is on (default).

The quest only progresses when the detected process maps to the quest's exact Discord
app ID. Several games share a name (there are multiple "Call of Duty" entries), so
check the app ID shown next to each search result and in the Game Database launch
confirmation, and pick the entry for the exact title the quest names. Search results are
ranked (exact name first) and capped at 50.

### Troubleshooting

- Do not run Orbifier as administrator. Discord, running normally, cannot see elevated
  processes, so the game never shows up. Orbifier warns on startup if it is elevated.

## Quest Board

**QUEST BOARD** is a discovery and launch screen for active Discord quests. It uses the
public, unofficial [discordquest.com](https://discordquest.com) dataset and does **not**
log in to Discord or use a token. It shows:

- quest name, game, Discord app ID, reward, task type, and end time;
- a region filter with `ALL`, `GLOBAL`, and the country codes seen in the data;
- **DESKTOP ONLY** (default), which hides watch-video, console, and activity quests;
- a **SEARCH** box that live-filters rows by quest or game name as you type
  (`Esc` in the box clears it), over an aligned QUEST / GAME / REGION / ENDS table.

Regional variants of one campaign are grouped into a single row. The region line shows
either `GLOBAL`, a short country list, `GLOBAL EXCEPT ...`, or `N REGIONS`. Region data is
informational: Discord decides eligibility, and Orbifier does not bypass region locks.

For **Play on desktop** quests, **DESKTOP LAUNCH** resolves the Discord app ID in the game
database and creates and starts the game file in one click; the log shows the executable,
timer, and game-file path. **STEAM LAUNCH** is enabled when the quest links to a Steam
store page: it reads that Steam app ID, fetches the app metadata, writes the manifest and
game file into Steam (installed manifest mode), and starts it, using the path from the
**STEAM QUEST** screen or the auto-detected library. Neither button asks for confirmation,
and both add the quest to ACTIVE QUESTS. If the app ID or executable is missing,
**OPEN DATABASE** opens Game Database with the game name filled in. Watch-video, console,
and activity quests can be inspected when **DESKTOP ONLY** is off, but cannot be launched
by Orbifier. Orbifier does not auto-claim quests.

The CLI Quest Board (`orbifier-cli quests`) shows the same rows with each quest's app ID,
desktop executable, and Steam availability, with region and name filters, and calls the
same launch core as the GUI. See [CLI](#cli-orbifier-cliexe----cli).

The board is cached in memory for five minutes; **REFRESH** forces a reload. If a refresh
fails, the previous data stays on screen. Quest and region data:
[discordquest.com](https://discordquest.com) (unofficial public dataset).

## Steam quests

Some quests also check that the game looks installed through Steam. Steam mode writes two
extra things into your Steam folder:

- `steamapps\appmanifest_<appid>.acf`, a minimal manifest for the chosen app ID
- the game file at `steamapps\common\<installdir>\<exe>`

Choose your Steam installation, another Steam library root, or its `steamapps` folder
using **STEAM PATH** and **BROWSE**. Enter a game name or a numeric Steam app ID in
**NAME / APP ID**, then click **SEARCH**. A numeric app ID works without a store search.
**INSTALL FOLDER** overrides the folder name under `steamapps\common`; leave it blank
to use the detected name. **OVERRIDE EXE** accepts a relative path, including subfolders.
The resolved path is shown before files are created. Paths ending outside the selected
install folder are rejected.

**INSTALLED MANIFEST** is selected by default and writes the minimal `AppState` fields
with `StateFlags "4"`. Uncheck it for the previous staged manifest (`StateFlags "1026"`).
The CLI offers the same settings. If an executable, manifest, or install folder
already exists from a previous setup, Orbifier overwrites it cleanly without error.
You can also use the **DELETE** button (or the delete option in the CLI) to remove the
game file, helper files, manifest, and install folder.

For the EA SPORTS FC 27 instructions:

1. Choose your Steam library or `steamapps` folder.
2. Search for app ID `4080220`.
3. Set **INSTALL FOLDER** to `EA SPORTS FC 27` (or keep the detected value).
4. Use `fc27.exe` as the executable. It is mapped automatically for this app ID;
   `..\EA SPORTS FC 27\fc27.exe` also resolves to the same destination.
5. Keep **INSTALLED MANIFEST** checked, then **CREATE & LAUNCH**.

This creates `steamapps\appmanifest_4080220.acf` and
`steamapps\common\EA SPORTS FC 27\fc27.exe` without duplicating the game folder.

**Manual setup.** Some quests need a specific folder and exe that Steam's metadata does not
give (for example ARK: Survival Ascended, which wants
`ShooterGame\Binaries\Win64\ArkAscended.exe` under `ARK Survival Ascended`). Tick
**MANUAL SETUP (NO STEAM LOOKUP)**, type the numeric app ID in **NAME / APP ID**, fill
**INSTALL FOLDER** and **OVERRIDE EXE**, and optionally a **GAME NAME** for the manifest.
Nothing is fetched from Steam, and **DELETE** uses the same fields. The CLI equivalent is
`orbifier-cli steam manual <appid> --install-dir <folder> --exe <relative\path.exe> [--name <name>]`.

The **STEAM QUEST** screen and the GUI **QUEST BOARD** do **not** remove the manifest
automatically. STOP removes the game file when **AUTO_CLEAN** is on, but the `.acf` file
remains until you delete it, and Steam may show the game as installed in the meantime.
Empty game subfolders may be removed during cleanup; the selected output folder and the
library's `common` directory are preserved. The SETTINGS auto-clean and close-on-exit
options do not remove an appmanifest created there; use the **DELETE** button on
**STEAM QUEST** for that. The console Quest Board is different: its tracked launches
remove the manifest when session cleanup runs.

## CLI (`orbifier-cli.exe` / `--cli`)

Use the terminal-only `orbifier-cli.exe` (no GUI/Tk, instant startup), or `orbifier.exe --cli`
/ `run.bat --cli`. Both share the same game database, Quest Board launch core, and Steam
manifest writer as the GUI.

**Headless keep-alive.** CLI launches do not open the Tk timer popup. The game file runs a
windowless Win32 keep-alive (no Tk/Tcl, instant startup, minimal RAM) that still parks a
hidden off-screen visible window, so Discord's `EnumWindows` detection keeps working. The
GUI keeps its popup timer window.

**Subcommands** (non-interactive; use `orbifier-cli` or `orbifier.exe`):

```bat
orbifier-cli quests [--region US] [--search TEXT] [--all-tasks] [--json]
orbifier-cli quests launch <index|name|appid> [--mode auto|desktop|steam] [-m 15] [--no-auto-close] [--wait]

orbifier-cli db search <query>
orbifier-cli db launch <query|appid> [-m 15]
orbifier-cli db delete <query|appid>

orbifier-cli manual <Game.exe> [-m 15] [--wait]

orbifier-cli steam search <query>
orbifier-cli steam launch <name|appid> [-m 15]
orbifier-cli steam manual <appid> --install-dir <folder> --exe <path.exe> [--name <name>] [-m 15]
orbifier-cli steam delete <appid>

orbifier-cli active                      (or: status / ps) running quests, countdown, auto-close state
orbifier-cli timer <id|name|all> <minutes|+minutes|-minutes> [--on|--off]
orbifier-cli stop <id|name|all> [--clean|--keep-files]

orbifier-cli config                      show settings
orbifier-cli config set <key> <value>
orbifier-cli config reset
```

`timer` adjusts the self-destruct / auto-close countdown of an already-running quest live:
`15` sets it to 15 minutes from now, `+5` / `-5` extend or shorten it, and `--on` / `--off`
toggles auto-close. `active` and `stop` see quests started by earlier `orbifier-cli`
invocations through a persistent session registry.

The countdown itself is always the clean quest time. Separately, when auto-close is on,
the process self-destructs `SELF_DESTRUCT_DELAY` seconds **after** the countdown reaches
00:00 (default 15s), so a 15-minute quest lives 15m15s without anyone typing `15.25`
minutes. Set it in GUI **SETTINGS** ("SELF-DESTRUCT DELAY (SEC)"), in `settings.py`, or with
`orbifier-cli config set self-destruct-delay 15` (`15s` works too). `0` self-destructs right
at 00:00 (plus the timer window's legacy 2s close grace); the delay only applies while
auto-close is on, and a live `timer` change keeps the delay the quest launched with.

**Interactive CLI** (`orbifier-cli` or `orbifier --cli` with no subcommand): databases are
loaded lazily and cached, the Quest Board shows instantly with inline shortcuts, and the menu
also offers Active Quests with a live Timer manager and persistent Settings.

| Quest Board shortcut | What it does |
|---|---|
| `<num>` | Show the quest's details. |
| `d <num>` / `s <num>` | Launch the quest via desktop or Steam. |
| `r <REGION>` | Filter by region. |
| `/<text>` | Filter by name or game. |
| `a` | Toggle all tasks / desktop only. |
| `t <mins>` | Set the launch timer in minutes. |
| `ref` | Refresh the board. |

## Settings

Open **SETTINGS** from the home screen to edit the timer, self-destruct delay, auto-close,
auto-clean, close-on-exit, output-folder, and update-check defaults. Changes are
saved to `%APPDATA%\Orbifier\settings.json` (or `~/.orbifier/settings.json`) and
override `settings.py`; the bundled `settings.py` remains the fallback.
**RESET** deletes the JSON file and restores the built-in defaults from `settings.py`
(the shipped defaults unless you edited that file). External edits to `settings.py`
are picked up on the next launch when no JSON override exists. Both the GUI and
CLI honor `QUEST_MINUTES`, `SELF_DESTRUCT_DELAY`, `AUTO_CLOSE`, `AUTO_CLEAN`,
`CLOSE_QUESTS_ON_EXIT`, `OUTPUT_DIR`, and `CHECK_UPDATES`. Change settings from the CLI with
`orbifier-cli config set <key> <value>` (or from the interactive CLI's Settings menu).

| Key | Default | Meaning |
|---|---|---|
| `VERSION` | `"1.11.0"` | Version shown in the window and used by the update check. |
| `DEVELOPER` | `"Ry0x7"` | Name shown in the status bar. |
| `GITHUB_REPO_OWNER` | `"Ry0x7"` | Owner of the repo the exe checks for updates. |
| `GITHUB_REPO_NAME` | `"orbifier"` | Repo the exe checks for updates. |
| `FAKE_EXE_DIR` | `"Win64"` | Folder on the Desktop that holds the game-file copies. |
| `SLEEP_SHORT` | `1.0` | Short pause (seconds) in the console menu. |
| `SLEEP_LONG` | `2.0` | Long pause (seconds) in the console menu. |
| `MAX_SEARCH_RESULTS` | `50` | Maximum games listed per database search. |
| `QUEST_MINUTES` | `15` | Default length of the ACTIVE QUESTS countdown per game. Quest Board quests use the quest's target play duration when available and fall back to this. |
| `SELF_DESTRUCT_DELAY` | `15` | Extra seconds after the countdown reaches 00:00 before auto-close self-destructs the process (0–3600). Only applies while `AUTO_CLOSE` is on; the displayed countdown stays clean (a 15m quest destructs at 15m15s by default instead of needing `15.25` minutes). |
| `AUTO_CLOSE` | `True` | Automatically close the game process when the timer completes. |
| `AUTO_CLEAN` | `True` | Remove the game file and owned helper files after any stop (STOP, timer end, external close, or app exit when close-on-exit is on). |
| `CLOSE_QUESTS_ON_EXIT` | `True` | Stop active quests when Orbifier closes. |
| `OUTPUT_DIR` | `""` | Default output folder for GUI and CLI; blank uses `Desktop\<FAKE_EXE_DIR>`. |
| `CHECK_UPDATES` | `True` | Check for updates at startup in the GUI and CLI. |

### Versioning

Releases are tagged `vMAJOR.MINOR.PATCH` and classified by what changes for the user:
**patch** for fixes with no new capability (e.g. `1.7.1`), **minor** for any new
user-visible feature, however small (e.g. the self-destruct-delay setting in `1.9.0`),
**major** for breaking changes. Documentation-only and test-only commits never bump the
version. The version lives in `settings.py`, the fallback in `orbifier/config.py`, and the
table above; a consistency test keeps the three aligned.

## Build it yourself

- `build.bat` creates a `.venv`, installs PyInstaller and builds `dist\orbifier.exe` and
  `dist\orbifier-cli.exe`. `build.bat gui` or `build.bat cli` builds just one.
- `orbifier.spec` (GUI + CLI) and `orbifier-cli.spec` (terminal only, excludes Tk and the GUI
  modules) are the PyInstaller recipes. Both must stay one-file: the exe copies itself to
  make the game files.
- Tests: `python -m pytest tests -q`.

## Project layout

```
orbifier.py              entry point (GUI, --cli, --timer-mode, --headless-timer)
orbifier_cli.py          entry point of orbifier-cli.exe (terminal only, no Tk)
settings.py              user settings
orbifier.spec            PyInstaller spec (GUI + CLI)
orbifier-cli.spec        PyInstaller spec (terminal-only CLI)
build.bat / run.bat      build the exes / run from source
requirements.txt
orbifier/
  gui.py                 pixel-art window, screens, ACTIVE QUESTS panel
  quest_board.py         public Discord quest/region dataset, grouping and filtering
  quest_launch.py        shared Quest Board launch core (desktop + Steam)
  quest_board_cli.py     console Quest Board list, filters and launch prompts
  quests.py              quest bookkeeping: countdown, status, stop and cleanup
  faker.py               copies and launches the game file
  timer.py               keep-alive window with countdown and tray support
  tray.py                lightweight Windows system tray integration
  discord_db.py          Discord detectable-games list and search
  steam.py               Steam path, store search, appmanifest writer
  cli.py                 CLI subcommands and interactive menu
  headless_timer.py      windowless Win32 keep-alive for CLI launches
  session_store.py       persistent registry of CLI-launched quests (active, timer, stop)
  cache.py               atomic JSON disk cache for the databases
  main.py                legacy console menu
  ui.py                  console colours, banner, credits text
  config.py              defaults merged with settings.py and user settings
  user_settings.py       %APPDATA% settings overrides and validation
  updater.py             release update check for the exe
  net.py, errors.py      HTTP helpers, error types
  __init__.py, __main__.py
docs/                    banner, icon, screenshots
tests/                   pytest suite
.github/workflows/release.yml   builds and publishes both exes on a version tag
CONTRIBUTING.md, LICENSE
```

## Credits & Attribution

Orbifier is fundamentally based on and powered by the original research and implementation of **[orbshacker](https://github.com/strykey/orbshacker)** created by **[Strykey](https://github.com/strykey)**.

Huge credit and special thanks go to **Strykey** for pioneering the process-name spoofing technique for Discord Orb quests, mapping Discord's detectable application endpoints, and creating the original tool. Orbifier builds on Strykey's groundwork under the terms of the GNU General Public License v3.0 (GPL-3.0).

- **Original Project Repository:** [https://github.com/strykey/orbshacker](https://github.com/strykey/orbshacker)
- **Original Author:** [Strykey](https://github.com/strykey)

The **Quest Board** uses the public, unofficial [discordquest.com](https://discordquest.com)
dataset for quest and region information. Region availability is informational; Discord
decides final eligibility.

## Support

Orbifier is free. If it saved you some time and you want to say thanks, you can leave a tip on
[Ko-fi](https://ko-fi.com/ry0x7).

<a href="https://ko-fi.com/ry0x7"><img src="https://ko-fi.com/img/githubbutton_sm.svg" alt="Support me on Ko-fi"/></a>

## Legal

**This software is for educational use only. Use it at your own risk.**

Orbifier is provided for educational purposes, to show how process-name based game
detection can be fooled. Faking game activity may break Discord's Terms of Service and
the rules of individual quests, and can get rewards withheld or an account actioned.
You are responsible for how you use it. The author is not affiliated with Discord, Valve
or any game publisher, and the software comes with no warranty.
The Steam Quest screen and GUI Quest Board leave an appmanifest file and a game-file
folder in your Steam library, which you must remove yourself.

## License

Copyright (C) 2026 Strykey
Copyright (C) 2026 Ry0x7

This program is free software: you can redistribute it and/or modify it under the terms
of the GNU General Public License as published by the Free Software Foundation, either
version 3 of the License, or (at your option) any later version. It is distributed
WITHOUT ANY WARRANTY. See [LICENSE](LICENSE) for the full text.
