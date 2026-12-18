"""Tk tests for the resizable window and expandable result lists."""
from types import SimpleNamespace

import pytest

from orbifier import gui


@pytest.fixture(scope="module")
def app(gui_app):
    return gui_app


@pytest.mark.parametrize(
    ("screen", "expected"),
    [
        ((1920, 1080), (900, 640)),
        ((1280, 720), (900, 600)),
        ((800, 600), (800, 560)),
    ],
)
def test_initial_window_size_clamps_to_display(screen, expected):
    assert gui.initial_window_size(*screen) == expected


def test_window_is_resizable_with_minimum_size(app):
    assert all(app.root.resizable())
    assert app.root.minsize() == (gui.WIN_W, gui.WIN_H)
    assert int(app.host.pack_info()["expand"]) == 1
    assert int(app.log_wrap.pack_info()["expand"]) == 0
    assert int(app.status_bar.pack_info()["expand"]) == 0


def test_result_lists_expand_vertically(app):
    for widget in (app.quest_list, app.db_list, app.steam_list):
        assert int(widget.pack_info()["expand"]) == 1


def test_quest_detail_rewraps_to_width(app):
    app._resize_quest_detail(SimpleNamespace(width=1000))
    assert int(app.quest_detail_label.cget("wraplength")) == 952

    app._resize_quest_detail(SimpleNamespace(width=200))
    assert int(app.quest_detail_label.cget("wraplength")) == 400

    app._resize_quest_detail(SimpleNamespace(width=gui.DEFAULT_W))


def test_linux_gui_loads_png_icon(app):
    import sys
    if sys.platform != "win32":
        assert hasattr(app, "_icon_image")
        assert app._icon_image.width() == 256


def test_missing_tkinter_prints_helpful_message(monkeypatch, capsys):
    import sys
    import orbifier.__main__ as entry

    monkeypatch.setattr(sys, "argv", ["orbifier.py"])
    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "orbifier.gui":
            raise ModuleNotFoundError("No module named 'tkinter'", name="tkinter")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    with pytest.raises(SystemExit) as exc:
        entry.main()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "python3-tk" in err
    assert "--cli" in err


def test_tray_icon_is_supported_and_pystray_lifecycle(monkeypatch):
    import sys
    import types
    from orbifier.sni_tray import StatusNotifierTray
    from orbifier.tray import TrayIcon

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(StatusNotifierTray, "is_available", staticmethod(lambda: False))
    monkeypatch.setattr("orbifier.tray.importlib.util.find_spec", lambda name: None)
    assert TrayIcon.is_supported() is False

    # Simulate pystray + PIL available
    fake_pil_img = types.SimpleNamespace(open=lambda p: "img", new=lambda *a: "blank_img")
    fake_pil = types.ModuleType("PIL")
    fake_pil.Image = fake_pil_img

    stopped = []

    class FakePystrayIcon:
        def __init__(self, name, image, title, menu):
            self.name = name
            self.image = image
            self.title = title
            self.menu = menu
            self.visible = False

        def run(self, setup=None):
            if setup:
                setup(self)

        def stop(self):
            stopped.append(True)

    fake_pystray = types.ModuleType("pystray")
    fake_pystray.Icon = FakePystrayIcon
    fake_pystray.Menu = lambda *items: items
    fake_pystray.MenuItem = lambda text, action, default=False: (text, action, default)

    monkeypatch.setattr("orbifier.tray.importlib.util.find_spec", lambda name: object())
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setitem(sys.modules, "PIL", fake_pil)
    monkeypatch.setitem(sys.modules, "PIL.Image", fake_pil_img)
    monkeypatch.setitem(sys.modules, "pystray", fake_pystray)

    assert TrayIcon.is_supported() is True
    tray = TrayIcon(tooltip="Orbifier (1 active quest)")
    tray.start()
    assert tray._running is True
    tray.update_tooltip("Orbifier (2 active quests)")
    assert tray._pystray_icon.title == "Orbifier (2 active quests)"
    tray.stop()
    assert tray._running is False
    assert stopped == [True]


def test_gui_hide_to_tray_falls_back_to_iconify_when_unsupported(app, monkeypatch):
    import sys
    from orbifier.tray import TrayIcon

    if sys.platform == "win32":
        pytest.skip("Linux/non-Windows minimize fallback check")

    iconified = []
    monkeypatch.setattr(TrayIcon, "is_supported", staticmethod(lambda: False))
    monkeypatch.setattr(app.root, "iconify", lambda: iconified.append(True))
    app.hide_to_tray()
    assert iconified == [True]


def test_tray_icon_wayland_without_gi_is_unsupported(monkeypatch):
    import sys
    from orbifier.sni_tray import StatusNotifierTray
    from orbifier.tray import TrayIcon

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(StatusNotifierTray, "is_available", staticmethod(lambda: False))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.delenv("PYSTRAY_BACKEND", raising=False)
    monkeypatch.setattr(
        "orbifier.tray.importlib.util.find_spec",
        lambda name: None if name == "gi" else object(),
    )
    assert TrayIcon.is_supported() is False


def test_tray_icon_stops_when_xorg_docking_fails(monkeypatch):
    import sys
    import types
    from orbifier.sni_tray import StatusNotifierTray
    from orbifier.tray import TrayIcon

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(StatusNotifierTray, "is_available", staticmethod(lambda: False))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr("orbifier.tray.importlib.util.find_spec", lambda name: None if name == "gi" else object())

    fake_pil_img = types.SimpleNamespace(open=lambda p: "img", new=lambda *a: "blank_img")
    fake_pil = types.ModuleType("PIL")
    fake_pil.Image = fake_pil_img

    class UnmanagedXorgIcon:
        _systray_manager = None

        def __init__(self, name, image, title, menu):
            self.visible = False

        def run(self, setup=None):
            if setup:
                setup(self)

        def stop(self):
            pass

    fake_pystray = types.ModuleType("pystray")
    fake_pystray.Icon = UnmanagedXorgIcon
    fake_pystray.Menu = lambda *items: items
    fake_pystray.MenuItem = lambda text, action, default=False: (text, action, default)

    monkeypatch.setitem(sys.modules, "PIL", fake_pil)
    monkeypatch.setitem(sys.modules, "PIL.Image", fake_pil_img)
    monkeypatch.setitem(sys.modules, "pystray", fake_pystray)

    tray = TrayIcon(tooltip="Orbifier")
    tray.start()
    assert tray._running is False


def test_sni_tray_decodes_orbifier_png_and_delegates(monkeypatch):
    import sys
    from pathlib import Path
    from orbifier.sni_tray import StatusNotifierTray, _decode_png_argb32
    from orbifier.tray import TrayIcon

    png = Path(__file__).resolve().parent.parent / "docs" / "orbifier.png"
    decoded = _decode_png_argb32(png)
    assert decoded is not None
    w, h, argb = decoded
    assert (w, h) == (256, 256)
    assert len(argb) == 256 * 256 * 4

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(StatusNotifierTray, "is_available", staticmethod(lambda: True))
    events = []

    class FakeSNI:
        is_available = staticmethod(lambda: True)

        def __init__(self, **kw):
            events.append(("init", kw["tooltip"]))

        def start(self):
            events.append("start")
            return True

        def update_tooltip(self, text):
            events.append(("tip", text))

        def stop(self):
            events.append("stop")

    monkeypatch.setattr("orbifier.tray.StatusNotifierTray", FakeSNI)
    tray = TrayIcon(tooltip="Orbifier")
    tray.start()
    assert tray._running is True
    tray.update_tooltip("Orbifier (1 active quest)")
    tray.stop()
    assert events == [
        ("init", "Orbifier"),
        "start",
        ("tip", "Orbifier (1 active quest)"),
        "stop",
    ]
