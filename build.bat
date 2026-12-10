@echo off
rem Builds dist\orbifier.exe (GUI + CLI, orbifier.spec) and
rem dist\orbifier-cli.exe (terminal only, orbifier-cli.spec) with PyInstaller.
rem Usage: build.bat [gui^|cli]   (no argument builds both)
setlocal
cd /d "%~dp0"

set "TARGETS=orbifier orbifier-cli"
if /i "%~1"=="gui" set "TARGETS=orbifier"
if /i "%~1"=="cli" set "TARGETS=orbifier-cli"
if not "%~1"=="" if /i not "%~1"=="gui" if /i not "%~1"=="cli" (
    echo Usage: build.bat [gui^|cli]   ^(no argument builds both^)
    exit /b 1
)

set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY (
    python --version >nul 2>&1 && set "PY=python"
)
if not defined PY (
    echo [ERROR] Python 3 was not found. Install it from https://www.python.org/downloads/
    goto :fail
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    %PY% -m venv .venv || goto :fail
)

if not exist ".venv\.deps-installed" (
    echo Installing dependencies ...
    ".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r requirements.txt || goto :fail
    type nul > ".venv\.deps-installed"
)

echo Installing PyInstaller ...
".venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check pyinstaller || goto :fail

for %%T in (%TARGETS%) do (
    echo Building %%T.exe ...
    ".venv\Scripts\python.exe" -m PyInstaller --noconfirm %%T.spec || goto :fail
)

for %%T in (%TARGETS%) do (
    if not exist "dist\%%T.exe" (
        echo [ERROR] Build finished but dist\%%T.exe was not found.
        goto :fail
    )
)

echo.
echo Build complete:
for %%T in (%TARGETS%) do echo   %CD%\dist\%%T.exe
exit /b 0

:fail
echo.
echo [ERROR] Build failed.
pause
exit /b 1
