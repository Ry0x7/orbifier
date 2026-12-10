"""Exercise the real Tk controls without networking or launching placeholders."""
import pytest

from orbifier import gui


@pytest.fixture(scope="module")
def app(gui_app):
    return gui_app


class _LiveProc:
    """Stand-in for a launched fake process that is still running."""
    def poll(self):
        return None


@pytest.mark.parametrize("width", [gui.WIN_W, gui.DEFAULT_W])
def test_changed_screens_fit_window(app, width):
    for name in ("manual", "database", "steam"):
        app.show(name)
        app.root.update_idletasks()
        screen = app.screens[name]
        assert screen.winfo_reqwidth() <= width, (name, width, screen.winfo_reqwidth())
        assert screen.winfo_reqheight() <= gui.HOST_H, (name, screen.winfo_reqheight())


def test_steam_app_id_entry_does_not_need_store_search(app):
    app.steam_query.insert(0, "4080220")
    app.steam_search()
    assert app.steam_results[0]["id"] == 4080220
    assert app.steam_list.curselection() == (0,)


def test_steam_confirmation_previews_fc27_layout(app, tmp_path, monkeypatch):
    steamapps = tmp_path / "steamapps"
    steamapps.mkdir()
    app.steam_path.insert(0, str(steamapps))
    app.steam_query.delete(0, "end")
    app.steam_query.insert(0, "4080220")
    app.steam_search()
    app.steam_install.insert(0, "EA SPORTS FC 27")
    app.steam_override.insert(0, r"..\EA SPORTS FC 27\fc27.exe")
    monkeypatch.setattr(app, "run_task", lambda label, fn, done: done(fn()))
    monkeypatch.setattr(gui.steam, "fetch_steam_app_info", lambda appid: None)
    confirmations = []
    monkeypatch.setattr(gui.messagebox, "askyesno",
                        lambda title, text, **kw: confirmations.append(text) or False)
    app.steam_create()
    assert len(confirmations) == 1
    text = confirmations[0]
    assert str(tmp_path / "steamapps/common/EA SPORTS FC 27/fc27.exe") in text
    assert "Manifest mode: Installed" in text
    assert not any(steamapps.iterdir())


def test_steam_create_refuses_a_missing_library(app, tmp_path, monkeypatch):
    missing = tmp_path / "missing-steam"
    app.steam_path.delete(0, "end")
    app.steam_path.insert(0, str(missing))
    app.steam_query.delete(0, "end")
    app.steam_query.insert(0, "4080220")
    app.steam_search()
    confirmations = []
    monkeypatch.setattr(gui.messagebox, "askyesno",
                        lambda *a, **kw: confirmations.append(a) or True)

    app.steam_create()

    assert confirmations == []
    assert not missing.exists()
    assert "Steam library not found" in app.log_text.get("1.0", "end")


def test_steam_create_overwrites_existing_manifest_and_exe(app, tmp_path, monkeypatch):
    steamapps = tmp_path / "steamapps"
    steamapps.mkdir(parents=True)
    acf = steamapps / "appmanifest_4080220.acf"
    acf.write_text("old manifest")
    exe = steamapps / "common/EA SPORTS FC 27/fc27.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"old exe")

    app.steam_path.delete(0, "end")
    app.steam_path.insert(0, str(steamapps))
    app.steam_query.delete(0, "end")
    app.steam_query.insert(0, "4080220")
    app.steam_search()
    app.steam_install.delete(0, "end")
    app.steam_install.insert(0, "EA SPORTS FC 27")
    app.steam_override.delete(0, "end")
    app.steam_override.insert(0, r"..\EA SPORTS FC 27\fc27.exe")

    monkeypatch.setattr(app, "run_task", lambda label, fn, done, *a: done(fn()))
    monkeypatch.setattr(gui.steam, "fetch_steam_app_info", lambda appid: None)
    # A launch that succeeds must not roll the setup back, so return a live proc.
    monkeypatch.setattr(app.faker, "launch_executable", lambda path, **kw: _LiveProc())
    confirmations = []
    monkeypatch.setattr(gui.messagebox, "askyesno",
                        lambda title, text, **kw: confirmations.append(text) or True)

    before = len(app.quests.quests)
    app.steam_create()
    try:
        assert len(confirmations) == 1
        assert "replaced" in confirmations[0]
        assert "AppState" in acf.read_text()
        assert exe.exists()
    finally:
        for quest in app.quests.quests[before:]:
            app.quests.remove(quest)


def test_steam_failed_launch_removes_created_setup(app, tmp_path, monkeypatch):
    steamapps = tmp_path / "steamapps"
    steamapps.mkdir(parents=True)

    app.steam_path.delete(0, "end")
    app.steam_path.insert(0, str(steamapps))
    app.steam_query.delete(0, "end")
    app.steam_query.insert(0, "4080220")
    app.steam_search()
    app.steam_install.delete(0, "end")
    app.steam_install.insert(0, "EA SPORTS FC 27")
    app.steam_override.delete(0, "end")
    app.steam_override.insert(0, r"..\EA SPORTS FC 27\fc27.exe")

    monkeypatch.setattr(app, "run_task", lambda label, fn, done, *a: done(fn()))
    monkeypatch.setattr(gui.steam, "fetch_steam_app_info", lambda appid: None)
    monkeypatch.setattr(app.faker, "launch_executable", lambda path, **kw: None)
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: True)

    before = len(app.quests.quests)
    app.steam_create()

    acf = steamapps / "appmanifest_4080220.acf"
    exe = steamapps / "common/EA SPORTS FC 27/fc27.exe"
    log = app.log_text.get("1.0", "end")
    assert not acf.exists()
    assert not exe.exists()
    assert not (steamapps / "common/EA SPORTS FC 27").exists()
    assert "did not start" in log
    assert len(app.quests.quests) == before


def test_track_quest_passes_only_direct_helpers(app, tmp_path):
    previous_output = app.output_directory.get()
    app.output_directory.set(str(tmp_path))
    try:
        top = app.faker.create_fake_game("top.exe", output_dir=tmp_path)
        nested = app.faker.create_fake_game("Sub/nested.exe", output_dir=tmp_path)
        assert top is not None and nested is not None

        before = len(app.quests.quests)
        app._track_quest(top, _LiveProc(), duration_s=60, cleanup_root=tmp_path)
        try:
            quest = app.quests.quests[-1]
            assert len(app.quests.quests) == before + 1
            assert quest.cleanup_files
            parent = top.resolve().parent
            assert all(path.parent == parent for path in quest.cleanup_files)
            assert not any("Sub" in path.parts for path in quest.cleanup_files)
        finally:
            for quest in app.quests.quests[before:]:
                app.quests.remove(quest)
    finally:
        app.output_directory.set(previous_output)


def test_steam_delete_removes_setup(app, tmp_path, monkeypatch):
    steamapps = tmp_path / "steamapps"
    steamapps.mkdir(parents=True)
    acf = steamapps / "appmanifest_4080220.acf"
    acf.write_text("manifest to delete")
    exe = steamapps / "common/EA SPORTS FC 27/fc27.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"exe to delete")

    app.steam_path.delete(0, "end")
    app.steam_path.insert(0, str(steamapps))
    app.steam_query.delete(0, "end")
    app.steam_query.insert(0, "4080220")
    app.steam_search()
    app.steam_install.delete(0, "end")
    app.steam_install.insert(0, "EA SPORTS FC 27")
    app.steam_override.delete(0, "end")
    app.steam_override.insert(0, r"..\EA SPORTS FC 27\fc27.exe")

    monkeypatch.setattr(app, "run_task", lambda label, fn, done, *a: done(fn()))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: True)

    app.steam_delete()
    assert not acf.exists()
    assert not exe.exists()
    assert not (steamapps / "common/EA SPORTS FC 27").exists()


def test_manual_delete_removes_executable(app, tmp_path, monkeypatch):
    out = tmp_path / "manual_out"
    app.output_directory.set(str(out))
    target = app.faker.create_fake_game("testgame.exe", output_dir=out)
    assert target.exists()

    app.manual_exe.delete(0, "end")
    app.manual_exe.insert(0, "testgame.exe")

    monkeypatch.setattr(app, "run_task", lambda label, fn, done, *a: done(fn()))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: True)

    app.manual_delete()
    assert not target.exists()


class _DeadProc:
    def poll(self):
        return 1


@pytest.mark.parametrize("proc", [None, _DeadProc()], ids=["no-process", "dead-process"])
def test_create_and_launch_requires_a_live_process(app, tmp_path, monkeypatch, proc):
    target = tmp_path / "deadgame.exe"
    target.write_bytes(b"x")
    before = len(app.quests.quests)
    sentinel = "SHOULD-NOT-LOG-SUCCESS"
    cleaned = []

    monkeypatch.setattr(app.faker, "create_fake_game", lambda *a, **k: target)
    monkeypatch.setattr(app.faker, "launch_executable", lambda *a, **k: proc)
    monkeypatch.setattr(app.faker, "delete_fake_game",
                        lambda *a, **k: cleaned.append((a, k)) or {})
    monkeypatch.setattr(app, "run_task", lambda label, fn, done, *a: done(fn()))

    app._create_and_launch("deadgame.exe", sentinel, minutes=20)

    log = app.log_text.get("1.0", "end")
    assert sentinel not in log
    assert "did not start. No quest was tracked." in log
    assert len(app.quests.quests) == before
    assert cleaned


def test_steam_marathon_offline_fallback_and_delete_use_marathon_exe(app, tmp_path, monkeypatch):
    steamapps = tmp_path / "steamapps"
    steamapps.mkdir(parents=True)
    app.steam_path.delete(0, "end")
    app.steam_path.insert(0, str(steamapps))
    app.steam_query.delete(0, "end")
    app.steam_query.insert(0, "3065800")
    app.steam_search()
    app.steam_install.delete(0, "end")
    app.steam_override.delete(0, "end")

    monkeypatch.setattr(app, "run_task", lambda label, fn, done, *a: done(fn()))
    monkeypatch.setattr(gui.steam, "fetch_steam_app_info", lambda appid: None)
    confirmations = []
    monkeypatch.setattr(gui.messagebox, "askyesno",
                        lambda title, text, **kw: confirmations.append(text) or False)
    app.steam_create()
    assert len(confirmations) == 1
    assert str(steamapps / "common/Marathon/Marathon.exe") in confirmations[0]

    acf = steamapps / "appmanifest_3065800.acf"
    acf.write_text("manifest")
    exe = steamapps / "common/Marathon/Marathon.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"exe")
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *a, **kw: True)
    app.steam_delete()
    assert not acf.exists()
    assert not exe.exists()
