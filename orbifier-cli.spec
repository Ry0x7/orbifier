# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for orbifier-cli.exe: terminal-only build, no Tk/GUI.
# Build with:  pyinstaller --noconfirm orbifier-cli.spec   (or: build.bat cli)
#
# Must stay --onefile and self-contained: in frozen mode faker.py copies
# sys.executable itself to create the fake game exes, which re-launch it
# with --headless-timer.

from PyInstaller.utils.hooks import collect_submodules

GUI_MODULES = ('orbifier.gui', 'orbifier.timer', 'orbifier.tray')

datas = [('settings.py', '.')]
hiddenimports = collect_submodules(
    'orbifier', filter=lambda name: name not in GUI_MODULES
) + ['settings']

a = Analysis(
    ['orbifier_cli.py'],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', '_tkinter', 'tcl', 'tk', *GUI_MODULES],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='orbifier-cli',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    icon='docs/orbifier.ico',
)
