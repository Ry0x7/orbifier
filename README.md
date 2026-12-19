<p align="center">
  <img src="docs/banner.png" alt="Orbifier" width="100%"/>
</p>

<p align="center">
  <a href="https://github.com/Ry0x7/orbifier/releases/latest"><img src="https://img.shields.io/github/v/release/Ry0x7/orbifier" alt="release"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-blue" alt="license"/></a>
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-blue" alt="platform"/>
  <a href="https://ko-fi.com/ry0x7"><img src="https://img.shields.io/badge/Ko--fi-support-FF5E5B?logo=ko-fi&logoColor=white" alt="Ko-fi"/></a>
</p>

> [!WARNING]
> **Educational use only, at your own risk.** Faking game activity can break Discord's Terms of Service and quest rules, so rewards may be withheld or your account actioned. Steam mode writes files into your real Steam library. See [Legal](#legal).

Orbifier is a fork of [orbshacker](https://github.com/strykey/orbshacker) by [Strykey](https://github.com/strykey). It adds a pixel-art window, a Quest Board, several quests at once and Steam support.

## How it works

Discord works out what you're playing from the names of running programs. Orbifier copies itself under the name Discord expects, runs that copy while a countdown ticks, then cleans up.

## Screens

| | |
|---|---|
| ![Home](docs/screenshot-home.png) | ![Quest Board](docs/screenshot-quests.png) |
| **Home** | **Quest Board** |
| ![Game Database](docs/screenshot-database.png) | ![Steam Quest](docs/screenshot-steam.png) |
| **Game Database** | **Steam Quest** |
| ![Active quests](docs/screenshot-active.png) | ![Console menu (CLI)](docs/screenshot-cli.png) |
| **Active quests** | **CLI** |

## Get it

- **Prebuilt:** download from [Releases](https://github.com/Ry0x7/orbifier/releases) and run. `orbifier.exe` is the app with the CLI built in. `orbifier-cli.exe` is terminal only. Windows may warn that it's unsigned.
- **From source (Windows):** run `run.bat` (needs Python 3). `run.bat --cli` opens the CLI.
- **From source (Linux):** GUI and CLI, Steam mode included. No packaged build yet.
  ```bash
  git clone https://github.com/Ry0x7/orbifier.git && cd orbifier
  python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
  python orbifier.py          # GUI (needs python3-tk / tk)
  python orbifier.py --cli    # CLI only
  ```

## Use it

**In the window:**

1. Pick a game on the **Quest Board** or **Game Database** screen.
2. Check the app ID matches the quest. Several games share a name.
3. Launch it and let the countdown finish. **Active Quests** shows time left.

**In the terminal:** `orbifier-cli` opens a menu, or takes commands. From source, use `python orbifier.py --cli` instead of `orbifier-cli`.

```bash
orbifier-cli quests                 # list active quests
orbifier-cli quests launch 1        # launch one by number or name
orbifier-cli active                 # see what's running
orbifier-cli timer all +5           # add 5 minutes to the time left
orbifier-cli stop all
```

`timer` sets time remaining, so `15` means 15 minutes from now.

Discord has to be running. Don't run Orbifier as administrator, or Discord can't see the game.

The [guide](docs/GUIDE.md) covers Steam quests, the full CLI and building.

For quest availability and details, check [r/DiscordQuests](https://www.reddit.com/r/DiscordQuests).

## Settings

Change these in **SETTINGS** or with `orbifier-cli config set <key> <value>`.

| Key | Default | Meaning |
|---|---|---|
| `VERSION` | `"1.13.0"` | Shown in the window and used by the update check. |
| `DEVELOPER` | `"Ry0x7"` | Name in the status bar. |
| `GITHUB_REPO_OWNER` | `"Ry0x7"` | Where update checks look. |
| `GITHUB_REPO_NAME` | `"orbifier"` | Where update checks look. |
| `FAKE_EXE_DIR` | `"Win64"` | Desktop folder for the game files. |
| `SLEEP_SHORT` | `1.0` | Short console pause, seconds. |
| `SLEEP_LONG` | `2.0` | Long console pause, seconds. |
| `MAX_SEARCH_RESULTS` | `50` | Results per database search. |
| `QUEST_MINUTES` | `15` | Countdown length when the quest doesn't set one. |
| `REMAINING_TIME_DELAY` | `15` | Extra remaining time after 00:00 before auto-close (0 to 3600). |
| `AUTO_CLOSE` | `True` | Close the game process when time is up. |
| `AUTO_CLEAN` | `True` | Delete the game file after any stop. |
| `CLOSE_QUESTS_ON_EXIT` | `True` | Stop quests when Orbifier closes. |
| `OUTPUT_DIR` | `""` | Output folder. Blank means `Desktop\<FAKE_EXE_DIR>`. |
| `CHECK_UPDATES` | `True` | Check for updates at startup. |

## Credits

The process-name technique, the research into Discord's detectable games and the original tool are [Strykey](https://github.com/strykey)'s work. Quest and region data comes from the unofficial [discordquest.com](https://discordquest.com) dataset.

## Support

Orbifier is free. If it saved you time, you can sponsor on [GitHub Sponsors](https://github.com/sponsors/Ry0x7) or [leave a tip on Ko-fi](https://ko-fi.com/ry0x7).

## Legal

This software shows how process-name game detection can be fooled. You're responsible for how you use it. The author isn't affiliated with Discord, Valve or any publisher, and there is no warranty. The Steam Quest screen and GUI Quest Board leave files in your Steam library that you have to remove yourself.

## License

Copyright (C) 2026 Strykey
Copyright (C) 2026 Ry0x7

GPL-3.0 or later, without any warranty. See [LICENSE](LICENSE).
