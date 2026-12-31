"""The dashboard's server: who may talk to it, and what it will do for them."""

import http.client
import json
import re
import threading
from pathlib import Path

import pytest

from attnroute import levers, ui


@pytest.fixture
def ask(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(ui, "_cache", {})
    server = ui.make_server()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    def go(method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        r = c.getresponse()
        text = r.read().decode("utf-8")
        c.close()
        return r.status, text, r.headers
    go.server = server
    yield go
    server.shutdown()
    server.server_close()


def token(ask):
    return {"X-Attnroute-Token": re.search(r'TOKEN="([^"]+)"', ask("GET", "/")[1])[1]}


def test_only_this_computer_can_reach_it(ask):
    assert ask.server.server_address[0] == "127.0.0.1"


def test_the_page_loads_nothing_from_elsewhere(ask):
    status, page, headers = ask("GET", "/")
    assert status == 200 and "http://" not in page and "https://" not in page
    assert "default-src 'none'" in headers["Content-Security-Policy"]


@pytest.mark.parametrize("path", ["/", "/api/state"])
def test_another_host_name_is_refused(ask, path):
    assert ask("GET", path, Host="evil.example", **token(ask))[0] == 403


@pytest.mark.parametrize("given", [{}, {"X-Attnroute-Token": "wrong"}, {"X-Attnroute-Token": "é"}])
def test_no_data_and_no_change_without_the_token(ask, given):
    assert ask("GET", "/api/state", **given)[0] == 403
    assert ask("GET", "/api/spend", **given)[0] == 403
    assert ask("POST", "/api/switch", {"name": "cap_act", "on": True}, **given)[0] == 403
    assert levers.resolve("cap_act")["on"] is False


def test_a_switch_is_saved(ask):
    status, text, _ = ask("POST", "/api/switch", {"name": "cap_act", "on": True}, **token(ask))
    assert status == 200 and levers.resolve("cap_act")["on"] is True
    assert next(s for s in json.loads(text)["switches"] if s["name"] == "cap_act")["on"] is True


@pytest.mark.parametrize("body", [{"name": "other", "on": True}, {"name": "cap_act", "on": "yes"},
                                  [], None])
def test_a_bad_switch_is_refused(ask, body):
    assert ask("POST", "/api/switch", body, **token(ask))[0] == 400


def test_the_reports_answer_on_an_empty_machine(ask):
    t = token(ask)
    assert json.loads(ask("GET", "/api/spend?days=7", **t)[1])["calls"] == 0
    assert json.loads(ask("GET", "/api/state", **t)[1])["notes"] == []
    assert ask("GET", "/api/other", **t)[0] == 404


def test_a_port_in_use_is_refused(ask):
    from http.server import HTTPServer
    with pytest.raises(OSError):
        ui.make_server(ask.server.server_address[1])
    theirs = HTTPServer(("127.0.0.1", 0), None)          # shares its port on Windows
    try:
        with pytest.raises(OSError):
            ui.make_server(theirs.server_address[1])
        assert ui.serve(port=theirs.server_address[1], open_browser=False) == 1
    finally:
        theirs.server_close()


def test_the_background_dashboard_is_reused_and_stops_by_itself(tmp_path, monkeypatch):
    import time
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    real = ui.subprocess.Popen
    started = []

    def quick(command, **kw):
        started.append(real([*command[:-1], "0.05"], **kw))       # 3 seconds instead of 15 minutes
        return started[-1]
    monkeypatch.setattr(ui.subprocess, "Popen", quick)
    opened = []
    monkeypatch.setattr(ui.webbrowser, "open", opened.append)
    try:
        address = ui.background()
        assert address, (started[0].poll(), ui.log_file().read_text(encoding="utf-8"),
                         [p.name for p in ui.state_file().parent.iterdir()])
        assert ui.background() == address
        assert opened == [address, address] and len(started) == 1
        assert started[0].wait(timeout=20) == 0
        time.sleep(0.1)
        assert ui.running() is None
    finally:
        for p in started:
            if p.poll() is None:
                p.kill()


def test_starting_never_looks_up_the_network_name(monkeypatch):
    def slow(*a):
        raise AssertionError("can be slow")
    monkeypatch.setattr("socket.getfqdn", slow)
    ui.make_server().server_close()
