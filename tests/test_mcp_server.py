"""The MCP server, both as functions and as the real process a client would start."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from attnroute import mcp_server as mcp


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))
    return tmp_path


def use(name, **args):
    r = mcp.respond({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": name, "arguments": args}})["result"]
    return r["isError"], r["content"][0]["text"]


def test_a_note_is_there_for_the_same_project_only(home):
    a, b = str(home / "a"), str(home / "b")
    assert use("save_note", text="Ship on Friday", kind="decision", project=a)[0] is False
    assert "DECISION: Ship on Friday" in use("get_notes", project=a)[1]
    assert "No notes" in use("get_notes", project=b)[1]


def test_a_note_can_be_deleted(home):
    text = use("save_note", text="wrong", project=str(home))[1]
    nid = text.split()[2]
    assert use("delete_note", id=nid, project=str(home))[0] is False
    assert "No notes" in use("get_notes", project=str(home))[1]
    assert use("delete_note", id=nid, project=str(home))[0] is True


@pytest.mark.parametrize("name,args", [("save_note", {}), ("save_note", {"text": " "}),
                                       ("nope", {}), ("delete_note", {})])
def test_a_bad_call_is_an_error_the_model_can_read(home, name, args):
    bad, text = use(name, project=str(home), **args)
    assert bad is True and text


def test_the_project_is_never_guessed(home):
    for args in ({}, {"project": "relative/path"}):
        assert use("save_note", text="x", **args)[0] is True


def test_claude_code_starts_with_the_projects_notes(home):
    from attnroute import session_state as ss
    use("save_note", text="Ship on Friday", project=str(home))
    for source in ("startup", "compact"):
        out = ss.hook({"hook_event_name": "SessionStart", "source": source, "session_id": "s"},
                      repo=home)
        assert "Ship on Friday" in out["hookSpecificOutput"]["additionalContext"]


def test_the_protocol():
    init = mcp.respond({"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert mcp.respond({"id": 1, "method": "initialize", "params": {"protocolVersion": "1999"}})[
        "result"]["protocolVersion"] == mcp.PROTOCOLS[0]
    assert mcp.respond({"method": "notifications/initialized"}) is None
    assert mcp.respond({"id": 2, "method": "x"})["error"]["code"] == -32601
    assert mcp.respond([])["error"]["code"] == -32600


def test_the_real_process_speaks_clean_json_lines(tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    lines = [{"id": 1, "method": "initialize", "params": {}},
             {"method": "notifications/initialized"},
             {"id": 2, "method": "tools/call", "params": {"name": "save_note", "arguments": {
                 "text": "naïve ✓", "project": str(tmp_path)}}},
             {"id": 3, "method": "tools/call", "params": {"name": "get_notes", "arguments": {
                 "project": str(tmp_path)}}},
             {"id": 4, "method": "tools/call", "params": {"name": "spend_report"}}]
    raw = b"\n".join(json.dumps(x, ensure_ascii=False).encode() for x in lines) + b"\nnot json\n" + b"[" * 200_000 + b"\n"
    p = subprocess.run([sys.executable, "-m", "attnroute.cli", "mcp"], input=raw, env=env,
                       capture_output=True, timeout=60)
    out = [json.loads(x) for x in p.stdout.splitlines()]
    assert [o["id"] for o in out] == [1, 2, 3, 4, None, None], p.stderr
    assert "naïve ✓" in out[2]["result"]["content"][0]["text"]
    assert out[3]["result"]["isError"] is False


def test_the_dashboard_can_be_opened(home, monkeypatch):
    from attnroute import ui
    monkeypatch.setattr(ui, "background", lambda: "http://127.0.0.1:5/")
    assert use("open_dashboard") == (False, "Opened http://127.0.0.1:5/ in the browser.")
    monkeypatch.setattr(ui, "background", lambda: None)
    assert use("open_dashboard")[0] is True
