"""The shipped timer default stays consistent across code and credits."""
import settings

from orbifier import config, faker, headless_timer, timer
from orbifier.ui import _NoColors, credits_text


class FakePopen:
    returncode = None
    pid = 12345

    def __init__(self, args, **kwargs):
        self.args = args

    def poll(self):
        return None


def test_default_timer_is_fifteen_minutes():
    assert settings.QUEST_MINUTES == 15
    assert config.QUEST_MINUTES == 15
    assert timer.DEFAULT_MINS == 15
    assert headless_timer.DEFAULT_MINS == 15


def test_credits_mention_fifteen_minutes():
    assert "15 minutes" in credits_text(c=_NoColors, enter_prompt=False)


def test_embedded_timer_defaults_to_fifteen():
    assert "DEFAULT_MINS  = 15" in faker._TIMER_PYW_CODE
    assert "DEFAULT_MINS = 15" in headless_timer.HEADLESS_TIMER_PYW_CODE


def test_launch_uses_configured_timer_default(tmp_path, monkeypatch):
    exe = tmp_path / "Game.exe"
    exe.write_bytes(b"x")
    launched = []

    class RecordingPopen(FakePopen):
        def __init__(self, args, **kwargs):
            super().__init__(args, **kwargs)
            launched.append(self)

    monkeypatch.setattr(faker.subprocess, "Popen", RecordingPopen)
    monkeypatch.setattr(faker, "loading_animation", lambda *a, **k: None)
    monkeypatch.setattr(faker, "print_color", lambda *a, **k: None)

    default_proc = faker.GameFaker().launch_executable(exe, grace_s=0)
    assert default_proc is not None
    timer_proc = next(p for p in launched if "--duration" in p.args)
    assert timer_proc.args[timer_proc.args.index("--duration") + 1] == "900"
    # The clean 15m duration rides alongside the 15s self-destruct delay.
    assert timer_proc.args[
        timer_proc.args.index("--self-destruct-delay") + 1] == "15"

    launched.clear()
    monkeypatch.setattr(config, "QUEST_MINUTES", 25)
    proc = faker.GameFaker().launch_executable(exe, grace_s=0)
    assert proc is not None
    timer_proc = next(p for p in launched if "--duration" in p.args)
    assert timer_proc.args[timer_proc.args.index("--duration") + 1] == "1500"
