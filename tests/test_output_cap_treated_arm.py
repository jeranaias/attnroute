"""The treated arm must reach the log. PostToolUse carries the command PreToolUse rewrote."""

import json

import pytest

from attnroute import output_cap as oc
from attnroute.savings import arm_contrast


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(oc.Path, "home", lambda: tmp_path)
    monkeypatch.setattr("attnroute.levers.Path.home", lambda: tmp_path)
    monkeypatch.setenv(oc.ACT_ENV, "1")
    return tmp_path


def _arm(monkeypatch, name):
    monkeypatch.setattr(oc, "arm_for", lambda *a, **k: {"arm": name, "bucket": 1, "seed": "t"})


def _pre(cmd):
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "s",
            "tool_input": {"command": cmd}}


def _post(cmd, stdout):
    return {**_pre(cmd), "hook_event_name": "PostToolUse", "tool_response": {"stdout": stdout}}


def _rewrite(cmd):
    return oc.handle(_pre(cmd))["hookSpecificOutput"]["updatedInput"]["command"]


def _records(home):
    f = home / ".claude" / "telemetry" / oc.LOG_NAME
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []


def _capped(full):
    return ("h" * oc.HEAD_CHARS + f"\n...\n[attnroute] output capped: 4000 of {full} chars shown "
            f"(head {oc.HEAD_CHARS} + tail {oc.TAIL_CHARS}). Full output: /x\n...\n"
            + "t" * oc.TAIL_CHARS)


@pytest.mark.parametrize("cmd", ["ls -la", "cat <<'X'\n} > 'f' 2>&1\nX", "echo a  # note", "a\n\nb\n"])
def test_unwrap_is_the_inverse_of_wrap(cmd):
    assert oc.unwrap(oc.wrap(cmd, "/tmp/it's here/o.log")) == cmd
    assert oc.unwrap(oc.wrap(cmd, "/tmp/o.log").rstrip("\n")) == cmd


def test_an_ordinary_command_is_not_unwrapped():
    assert oc.unwrap("ls") is None
    assert oc.unwrap("trap 'x' EXIT; ls") is None


def test_a_capped_result_is_logged_as_treated(home, monkeypatch):
    _arm(monkeypatch, "cap")
    oc.handle(_post(_rewrite("make test"), _capped(40000)))
    r, = _records(home)
    assert (r["arm"], r["acting"], r["capped"]) == ("cap", True, True)
    assert r["full_chars"] == 40000 and r["chars"] < oc.CAP_CHARS
    assert r["saved_tokens_est"] > 10000 and r["would_save_tokens_est"] == 0


def test_a_small_result_in_the_treated_arm_is_logged_too(home, monkeypatch):
    """Dropping these would compare the treated arm's big results with all of the control's."""
    _arm(monkeypatch, "cap")
    oc.handle(_post(_rewrite("echo hi"), "hi\n"))
    r, = _records(home)
    assert (r["arm"], r["acting"], r["capped"], r["saved_tokens_est"]) == ("cap", True, False, 0)


def test_quoting_the_marker_is_not_being_capped(home, monkeypatch):
    _arm(monkeypatch, "held-out")
    oc.handle(_post("cat notes", _capped(40000)))
    r, = _records(home)
    assert r["capped"] is False and r["saved_tokens_est"] == 0


def test_a_lever_turned_off_mid_command_still_logs_the_treatment(home, monkeypatch):
    _arm(monkeypatch, "cap")
    cmd = _rewrite("make test")
    monkeypatch.setenv(oc.ACT_ENV, "0")
    oc.handle(_post(cmd, _capped(9000)))
    assert _records(home)[0]["acting"] is True


def test_a_users_own_trap_is_still_not_logged(home):
    oc.handle(_post("trap 'x' EXIT; ls", "y" * 9000))
    assert _records(home) == []


def test_savings_can_now_compare_the_arms(home, monkeypatch):
    _arm(monkeypatch, "cap")
    oc.handle(_post(_rewrite("make test"), _capped(40000)))
    _arm(monkeypatch, "held-out")
    oc.handle(_post("make test", "y" * 40000))
    recs = [{**r, "component": "output_cap", "event": "output_cap:result"} for r in _records(home)]
    got = arm_contrast(recs)["output_cap"]
    assert (got["n_t"], got["n_c"]) == (1, 1) and got["saving"] > 0.8
