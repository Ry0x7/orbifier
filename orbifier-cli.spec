# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for orbifier-cli.exe: terminal-only build, no Tk/GUI.
# Build with:  pyinstaller --noconfirm orbifier-cli.spec   (or: build.bat cli)
#
# Must stay --onefile and self-contained: in frozen mode faker.py copies
# sys.executable itself to create the fake game exes, which re-launch it
# with --headless-timer.

import os
import sys

from PyInstaller.utils.hooks import collect_submodules

sys.path.insert(0, SPECPATH)
from exe_version_info import make_version_info, read_canonical_version

VERSION = read_canonical_version(os.path.join(SPECPATH, 'settings.py'))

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
    version=make_version_info(
        product_name='Orbifier',
        file_description='Orbifier CLI - terminal-only Discord quest activity timer',
        internal_name='orbifier-cli',
        original_filename='orbifier-cli.exe',
        version=VERSION,
    ),
)
