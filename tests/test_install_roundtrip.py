"""`init` and `uninstall` against real files: what is written, what is left alone."""

import json
import sys
from pathlib import Path

import pytest

from attnroute import installer, levers

THEIRS = {"type": "command", "command": "my-own-hook"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(installer, "SETTINGS_FILE", tmp_path / ".claude" / "settings.json")
    monkeypatch.setattr(installer, "AGY_HOOKS_FILE", tmp_path / "agy" / "hooks.json")
    monkeypatch.setattr(installer, "TELEMETRY_DIR", tmp_path / ".claude" / "telemetry")
    monkeypatch.setattr(installer, "detect_runtimes", lambda: {"claude": True, "agy": False})
    return tmp_path


def settings(home, data=None):
    p = home / ".claude" / "settings.json"
    if data is not None:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return json.loads(p.read_text(encoding="utf-8"))


def modules(s):
    return sorted((event, installer.own_module(h)) for event, groups in s["hooks"].items()
                  for g in groups for h in g["hooks"] if installer.own_module(h))


LEAN = sorted([("PreToolUse", "output_cap"), ("PostToolUse", "output_cap"),
               ("SessionStart", "session_state"), ("PreCompact", "session_state"),
               ("Stop", "session_state")])


def test_a_fresh_install_gets_the_cap_and_the_handback(home):
    assert installer.main(target="claude") == 0
    s = settings(home)
    assert modules(s) == LEAN
    assert levers.resolve("cap_act")["on"] is True
    for groups in s["hooks"].values():
        assert Path(sys.executable).as_posix() in groups[0]["hooks"][0]["command"]


def test_installing_twice_changes_nothing(home):
    installer.main(target="claude")
    first = settings(home)
    installer.main(target="claude")
    assert settings(home) == first


def test_a_file_with_a_typo_is_never_overwritten(home):
    p = home / ".claude" / "settings.json"
    p.parent.mkdir(parents=True)
    broken = '{"model": "opus", "env": {"A": "1",}}'
    p.write_text(broken, encoding="utf-8")
    for action in (lambda: installer.main(target="claude"), installer.uninstall):
        with pytest.raises(installer.SettingsUnreadable):
            action()
        assert p.read_text(encoding="utf-8") == broken


def test_an_old_interpreter_is_replaced_and_other_hooks_stay(home):
    settings(home, {"model": "opus", "hooks": {
        "Stop": [{"hooks": [THEIRS, {"type": "command",
                                     "command": "py -3 -m attnroute.session_state"}]}]}})
    installer.main(target="claude")
    s = settings(home)
    assert modules(s) == LEAN and s["model"] == "opus"
    assert THEIRS in [h for g in s["hooks"]["Stop"] for h in g["hooks"]]
    assert "py -3" not in json.dumps(s)


def test_an_existing_router_is_kept_unless_asked_otherwise(home):
    installer.main(target="claude", router=True)
    installer.main(target="claude")
    assert ("UserPromptSubmit", "context_router") in modules(settings(home))
    installer.main(target="claude", router=False)
    assert modules(settings(home)) == LEAN


def test_a_switch_somebody_turned_off_stays_off(home):
    levers.set_lever("cap_act", False)
    installer.main(target="claude")
    assert levers.resolve("cap_act")["on"] is False


def test_uninstall_removes_only_what_is_ours(home):
    before = settings(home, {"model": "opus", "hooks": {"Stop": [{"hooks": [THEIRS]}],
                                                        "Notification": [{"hooks": [THEIRS]}]}})
    installer.main(target="claude")
    assert installer.uninstall() == 0
    assert settings(home) == before


def test_uninstall_leaves_no_empty_hooks_behind(home):
    installer.main(target="claude")
    installer.uninstall()
    assert "hooks" not in settings(home)
