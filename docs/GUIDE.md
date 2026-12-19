# Orbifier guide

Read the warning in the [README](../README.md) first.

## Game files

Orbifier copies itself (or `pythonw.exe` from source) into the output folder under the game's exe name, for example `hollow_knight.exe`, and runs it with a small timer window. You can minimize the window or send it to the tray; Discord still sees it.

Closing the window, pressing **STOP** or quitting Orbifier stops the quest. With `AUTO_CLEAN` on, the files are deleted too.

## Quest Board

Lists active quests from [discordquest.com](https://discordquest.com) without logging in to Discord. You can search and filter by region. Region data is only a hint: Discord decides who is eligible, and Orbifier doesn't get around region locks.

- **DESKTOP LAUNCH** creates and starts the game file in one click.
- **STEAM LAUNCH** appears when the quest links to Steam, and sets the game up in your library.
- **OPEN DATABASE** helps when the exe or app ID is missing.

Video, console and activity quests can be viewed but not launched. Orbifier doesn't claim rewards. The list is cached for five minutes.

## Steam quests

Some quests want the game to look installed in Steam. Steam mode writes:

- `steamapps\appmanifest_<appid>.acf`
- the game file in `steamapps\common\<installdir>\<exe>`

Pick your Steam folder, search by name or app ID, then **CREATE & LAUNCH**. Existing files are overwritten. Paths outside the install folder are rejected.

**STOP does not remove the `.acf` file** when you used the Steam Quest screen or GUI Quest Board, so Steam may keep showing the game as installed. Use **DELETE** on the Steam Quest screen. CLI Quest Board launches clean it up themselves.

If Steam's data has the wrong folder or exe, tick **MANUAL SETUP (NO STEAM LOOKUP)** and type them in.

Example for EA SPORTS FC 27: app ID `4080220`, install folder `EA SPORTS FC 27`, exe `fc27.exe`, **INSTALLED MANIFEST** checked.

## CLI

Use `orbifier-cli.exe`, or `--cli` on the main exe. With no subcommand you get an interactive menu.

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

orbifier-cli active                      (or: status / ps)
orbifier-cli timer <id|name|all> <minutes|+minutes|-minutes> [--on|--off]
orbifier-cli stop <id|name|all> [--clean|--keep-files]

orbifier-cli config
orbifier-cli config set <key> <value>
orbifier-cli config reset
```

`timer` changes a running quest: `15` means 15 minutes from now, `+5` and `-5` add or remove time.

CLI launches have no timer window. They run a windowless keep-alive that Discord can still detect.

The process closes `REMAINING_TIME_DELAY` seconds after the countdown ends, so a 15 minute quest lives 15m15s by default. This only applies with auto-close on.

Quest Board menu keys: `<num>` details, `d <num>` desktop, `s <num>` Steam, `r <REGION>` region, `/<text>` search, `a` all tasks, `t <mins>` timer, `ref` refresh.

## Settings files

Saved in `%APPDATA%\Orbifier\settings.json` (or `~/.orbifier/settings.json`), which overrides `settings.py`. **RESET** deletes the JSON file.

## Build and test

```bat
build.bat            (or: build.bat gui / build.bat cli)
python -m pytest tests -q
```

Both exes must stay one-file builds, because the exe copies itself to make game files.

## Versions

Patch for fixes, minor for any new feature, major for breaking changes. Docs and test changes don't bump the version. It lives in `settings.py`, `orbifier/config.py` and the README table, and a test keeps them equal.
