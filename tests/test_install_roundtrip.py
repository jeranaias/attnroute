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


def agy(home, text):
    p = home / "agy" / "hooks.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_antigravity_hooks_survive_a_byte_order_mark(home):
    p = agy(home, "\ufeff" + json.dumps({"mine": {"enabled": True}}))
    installer.main(target="all")
    got = json.loads(p.read_text(encoding="utf-8"))
    assert got["mine"] == {"enabled": True} and "attnroute" in got
    assert "PreInvocation" not in got["attnroute"]
    installer.main(target="all", router=True)
    installer.main(target="all")
    assert "PreInvocation" in json.loads(p.read_text(encoding="utf-8"))["attnroute"]


def test_one_broken_file_stops_everything(home):
    before = settings(home, {"model": "opus"})
    p = agy(home, "{broken")
    for action in (lambda: installer.main(target="all"), installer.uninstall):
        with pytest.raises(installer.SettingsUnreadable):
            action()
    assert settings(home) == before and p.read_text(encoding="utf-8") == "{broken"


def test_half_a_surrogate_pair_does_not_empty_the_file(home):
    settings(home, '{"note": "\\ud83d", "name": "é"}')
    installer.main(target="claude")
    s = settings(home)
    assert s["note"] == "\ud83d" and s["name"] == "é" and modules(s) == LEAN


def test_a_symlinked_settings_file_stays_one(home):
    real = home / "dotfiles.json"
    real.write_text("{}", encoding="utf-8")
    link = home / ".claude" / "settings.json"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("this account may not create symlinks")
    installer.main(target="claude")
    assert link.is_symlink() and "output_cap" in real.read_text(encoding="utf-8")


def test_project_local_hooks_are_removed_too(home, monkeypatch):
    monkeypatch.chdir(home)
    installer.main(target="agy", project_local=True)
    p = home / ".agents" / "hooks.json"
    assert "attnroute" in json.loads(p.read_text(encoding="utf-8"))
    installer.uninstall()
    assert json.loads(p.read_text(encoding="utf-8")) == {}


def test_the_interpreter_is_quoted_only_when_it_must_be(monkeypatch):
    monkeypatch.setattr(installer, "_short_path", lambda p: p)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", "C:/tools/venv/python.exe")
    assert installer.hook_python() == "C:/tools/venv/python.exe"
    monkeypatch.setattr(sys, "executable", "C:/My Tools/python.exe")
    assert installer.hook_python() == '"C:/My Tools/python.exe"'


def test_the_skill_comes_and_goes_with_the_hooks(home):
    installer.main(target="claude")
    path = home / ".claude" / "skills" / "attnroute" / "SKILL.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\nname: attnroute\n") and installer.hook_python() in text
    installer.uninstall()
    assert not path.parent.exists()


def test_somebody_elses_skill_of_that_name_is_left_alone(home):
    path = home / ".claude" / "skills" / "attnroute" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("mine", encoding="utf-8")
    installer.main(target="claude")
    installer.uninstall()
    assert path.read_text(encoding="utf-8") == "mine"
