"""Packaging and entrypoint regression tests for orbifier.exe and orbifier-cli.exe."""

import ast
import runpy
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from orbifier import __main__ as entry
from orbifier import ui

ROOT = Path(__file__).resolve().parent.parent
GUI_MODULES = {"orbifier.gui", "orbifier.timer", "orbifier.tray"}
SUBCOMMANDS = ["quests", "db", "manual", "steam", "active", "status", "timer",
               "stop", "config", "interactive"]


def _read(*parts):
    return ROOT.joinpath(*parts).read_text(encoding="utf-8", errors="replace")


def _imported_modules(tree):
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


# --- orbifier-cli.spec ------------------------------------------------------

def _spec_excludes(tree):
    """String values of the Analysis(excludes=[...]) list, resolving *NAME."""
    assigned = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, (ast.Tuple, ast.List))
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Analysis":
            excludes = next(k.value for k in node.keywords if k.arg == "excludes")
            out = set()
            for item in excludes.elts:
                if isinstance(item, ast.Starred):
                    out.update(assigned[item.value.id])
                else:
                    out.add(ast.literal_eval(item))
            return out
    raise AssertionError("no Analysis(excludes=...) in orbifier-cli.spec")


def test_cli_spec_is_console_build_without_gui():
    source = _read("orbifier-cli.spec")
    tree = ast.parse(source)
    assert "console=True" in source
    assert "name='orbifier-cli'" in source
    assert {"tkinter", "_tkinter", *GUI_MODULES} <= _spec_excludes(tree)


# --- orbifier_cli.py --------------------------------------------------------

def test_cli_entry_has_no_gui_imports():
    imported = _imported_modules(ast.parse(_read("orbifier_cli.py")))
    assert not imported & ({"tkinter"} | GUI_MODULES)


def test_cli_entry_does_not_load_tkinter():
    code = (
        "import sys, importlib, pkgutil, orbifier, orbifier_cli\n"
        "skip = {'orbifier.gui', 'orbifier.timer', 'orbifier.tray'}\n"
        "for m in pkgutil.iter_modules(orbifier.__path__, 'orbifier.'):\n"
        "    if m.name not in skip:\n"
        "        importlib.import_module(m.name)\n"
        "sys.argv = ['orbifier_cli.py', '--help']\n"
        "try:\n"
        "    orbifier_cli.main()\n"
        "except SystemExit:\n"
        "    pass\n"
        "print('TK_LOADED' if 'tkinter' in sys.modules else 'TK_CLEAN')\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=60)
    assert "TK_CLEAN" in result.stdout, result.stdout + result.stderr


def test_cli_entry_redirects_timer_mode_to_headless(monkeypatch):
    seen = []
    monkeypatch.setattr("orbifier.headless_timer.run_headless_timer",
                        lambda: seen.append(list(sys.argv)) or 0)
    monkeypatch.setattr(sys, "argv", ["orbifier-cli.exe", "--timer-mode", "--name", "x"])
    assert runpy.run_path(str(ROOT / "orbifier_cli.py"), run_name="cli")["main"]() == 0
    assert seen == [["orbifier-cli.exe", "--headless-timer", "--name", "x"]]


# --- orbifier/__main__.py and orbifier.py -----------------------------------

@pytest.mark.parametrize("arg", ["--cli", "-h", "--help", "-V", "--version", *SUBCOMMANDS])
def test_wants_cli_true(arg):
    assert entry.wants_cli([arg])


def test_wants_cli_false_for_empty_args():
    assert entry.wants_cli([]) is False


def test_headless_timer_takes_priority(monkeypatch):
    def fail(*_):
        raise AssertionError("dispatched to CLI/GUI instead of headless timer")

    monkeypatch.setattr("orbifier.headless_timer.run_headless_timer", lambda: 7)
    monkeypatch.setattr(entry, "run_cli", fail)
    monkeypatch.setattr("orbifier.gui.run_gui", fail)
    monkeypatch.setattr(sys, "argv", ["orbifier.exe", "--cli", "--headless-timer"])
    with pytest.raises(SystemExit) as exc:
        entry.main()
    assert exc.value.code == 7


def test_orbifier_py_delegates_to_package_main():
    assert runpy.run_path(str(ROOT / "orbifier.py"), run_name="shim")["main"] is entry.main


def _fake_cli(monkeypatch, cli_main):
    monkeypatch.setitem(sys.modules, "orbifier.cli", types.SimpleNamespace(cli_main=cli_main))
    monkeypatch.setattr(entry, "_attach_console_for_cli", lambda: False)


def test_run_cli_strips_cli_flag(monkeypatch):
    got = []
    _fake_cli(monkeypatch, lambda args: got.append(args) or 0)
    assert entry.run_cli(["--cli", "quests", "--json"]) == 0
    assert got == [["quests", "--json"]]


@pytest.mark.parametrize("exc, code", [(KeyboardInterrupt(), 130), (RuntimeError("boom"), 1)])
def test_run_cli_exit_codes(monkeypatch, exc, code):
    def raiser(_args):
        raise exc

    _fake_cli(monkeypatch, raiser)
    assert entry.run_cli(["active"]) == code


# --- orbifier/ui.py ---------------------------------------------------------

@pytest.fixture
def plain_ui(monkeypatch):
    monkeypatch.setattr(ui, "_output_hook", None)
    monkeypatch.setattr(ui, "_fast_mode", False)
    monkeypatch.setattr(ui, "_color_enabled", None)


def test_fast_mode_skips_loading_animation(plain_ui):
    ui.set_fast_mode(True)
    start = time.perf_counter()
    ui.loading_animation("x", duration=5.0)
    assert time.perf_counter() - start < 0.1


@pytest.mark.parametrize("via_env", [True, False])
def test_no_color_disables_ansi(plain_ui, monkeypatch, capsys, via_env):
    if via_env:
        monkeypatch.setenv("NO_COLOR", "1")
    else:
        ui.set_color_enabled(False)
    ui.print_color("hello", ui.Colors.RED, bold=True)
    ui.print_boxed_title("title")
    out = capsys.readouterr().out
    assert "hello" in out and "title" in out
    assert "\x1b" not in out


# --- build.bat, release.yml, .gitignore -------------------------------------

def test_build_bat_builds_both_targets():
    text = _read("build.bat")
    assert 'set "TARGETS=orbifier orbifier-cli"' in text
    assert "%%T.spec" in text


def test_release_workflow_builds_and_uploads_both_exes():
    text = _read(".github", "workflows", "release.yml")
    for needle in ("orbifier.spec", "orbifier-cli.spec", "dist/orbifier.exe", "dist/orbifier-cli.exe"):
        assert needle in text


@pytest.mark.parametrize("spec", ["orbifier.spec", "orbifier-cli.spec"])
def test_spec_files_are_not_git_ignored(spec):
    result = subprocess.run(["git", "check-ignore", "-q", spec], cwd=ROOT)
    assert result.returncode != 0
