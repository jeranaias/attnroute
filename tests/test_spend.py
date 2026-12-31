"""`attnroute spend`: the arithmetic, on transcripts small enough to price by hand."""

import json

import pytest

from attnroute import spend

NOW = 1_800_000_000.0


def stamp(ago):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(NOW - ago, timezone.utc).isoformat().replace("+00:00", "Z")


def call(mid, ago=100, model="claude-opus-5-6", inp=0, out=0, read=0, w5=0, w1h=0, **extra):
    return {"type": "assistant", "timestamp": stamp(ago), "sessionId": "s", "cwd": "/work/demo",
            "message": {"id": mid, "model": model, "usage": {
                "input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": read,
                "cache_creation_input_tokens": w5 + w1h,
                "cache_creation": {"ephemeral_5m_input_tokens": w5,
                                   "ephemeral_1h_input_tokens": w1h}}}, **extra}


@pytest.fixture
def run(tmp_path):
    def go(files, days=7):
        import os
        for name, rows in files.items():
            p = tmp_path / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            os.utime(p, (NOW, NOW))
        return spend.analyse(days=days, now=NOW, root=tmp_path)
    return go


def found(result, key):
    return next((f for f in result["findings"] if f["id"] == key), None)


def test_each_kind_of_token_has_its_own_price(run):
    m = 1_000_000
    r = run({"p/a.jsonl": [call("1", inp=m, out=m, read=m, w5=m, w1h=m)]})
    assert r["parts"] == pytest.approx({"new input": 4, "output": 20, "cache reads": 0.2,
                                        "cache writes": 4 * 1.25 + 4 * 2})
    assert r["total"] == pytest.approx(37.2)


def test_a_streamed_message_is_counted_once_with_its_last_output(run):
    r = run({"p/a.jsonl": [call("1", out=10), call("1", out=1_000_000)]})
    assert (r["calls"], r["total"]) == (1, pytest.approx(20))


def test_a_message_copied_into_a_resumed_session_is_counted_once(run):
    assert run({"p/a.jsonl": [call("1", out=9)], "p/b.jsonl": [call("1", out=9)]})["calls"] == 1


def test_an_unknown_model_is_reported_and_never_priced(run):
    r = run({"p/a.jsonl": [call("1", model="other-model", out=1_000_000)]})
    assert r["total"] == 0 and r["unpriced"] == {"other-model": 1_000_000}
    assert "other-model" in spend.render(r)


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-opus-5", "claude-opus-4-8",
                                   "claude-haiku-4-5-20251001", "claude-fable-5-1"])
def test_the_most_specific_name_wins(model):
    want = {"claude-opus-5-6": 4, "claude-opus-5": 5, "claude-opus-4-8": 5,
            "claude-haiku-4-5-20251001": 1, "claude-fable-5-1": 10}[model]
    assert spend.price(model)[0] * 1e6 == pytest.approx(want)


@pytest.mark.parametrize("model", ["claude-opus-5-7", "claude-opus-4-1", "claude-sonnet-6", ""])
def test_a_model_not_in_the_table_never_gets_a_relatives_price(model):
    assert spend.price(model) is None


def test_haiku_costs_more_above_100k(run):
    assert spend.price("claude-haiku-5-5", 100_001)[0] == pytest.approx(
        5 * spend.price("claude-haiku-5-5", 100_000)[0])


def test_subagents_are_priced_again_on_sonnet(run):
    r = run({"p/s/subagents/agent-1.jsonl": [call("1", out=1_000_000)]})
    assert r["agent_usd"] == pytest.approx(20)
    f = found(r, "agents")
    assert f["usd"] == pytest.approx(10) and f["kind"] == "what-if"


def test_a_subagent_already_on_a_cheap_model_is_not_a_finding(run):
    r = run({"p/s/subagents/agent-1.jsonl": [call("1", model="claude-haiku-5-5", out=1_000_000)]})
    assert found(r, "agents") is None


def test_an_expired_cache_is_charged_the_difference(run):
    m = 100_000
    r = run({"p/a.jsonl": [call("1", ago=8000, w1h=m), call("2", ago=100, w1h=m)]})
    assert found(r, "idle-main")["usd"] == pytest.approx(m * (8 - 0.2) / 1e6)


@pytest.mark.parametrize("second", [
    call("2", ago=7900, w1h=100_000),                               # not idle for an hour
    call("2", ago=100, read=100_000, w1h=30_000),                   # the cache was still there
    call("2", ago=100, w1h=100_000, model="claude-sonnet-5-6"),     # another model, another cache
])
def test_other_large_writes_are_not_called_an_expired_cache(run, second):
    assert found(run({"p/a.jsonl": [call("1", ago=8000, w1h=100_000), second]}), "idle-main") is None


def test_a_write_after_a_compaction_is_not_an_expired_cache(run):
    r = run({"p/a.jsonl": [call("1", ago=8000, w1h=100_000),
                           {"type": "system", "subtype": "compact_boundary"},
                           call("2", ago=100, w1h=100_000)]})
    assert found(r, "idle-main") is None


def result(text, tid="t1"):
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": text}]}}


def test_the_cap_is_credited_only_for_results_it_shortened(run):
    marker = "[attnroute] output capped: 6000 of 46000 chars shown (head 1500 + tail 4500)"
    real = "h" * 1500 + "\n" + marker + "\n" + "t" * 4500
    r = run({"p/a.jsonl": [result(real), result("notes that quote: " + marker, "t2"), call("1", out=5)]})
    assert (r["cap"]["results"], r["cap"]["tokens"]) == (1, 10_000)


def test_what_is_older_than_the_window_is_left_out(run):
    assert run({"p/a.jsonl": [call("1", ago=3 * 86400, out=9), call("2", out=9)]}, days=1)["calls"] == 1


def test_the_period_before_is_compared_only_when_all_of_it_is_there(run):
    day = 86400
    rows = [call("1", ago=13.9 * day, out=1_000_000), call("2", ago=8 * day, out=1_000_000),
            call("3", out=1_000_000)]
    r = run({"p/a.jsonl": rows})
    assert (r["total"], r["previous"]) == (pytest.approx(20), pytest.approx(40))
    assert run({"p/a.jsonl": rows[1:]})["previous"] is None


def test_broken_lines_do_not_stop_the_report(tmp_path):
    (tmp_path / "a.jsonl").write_text('{"usage" broken\n[1,"usage"]\n{"message":{"usage":7,"id":"x"}}')
    assert "No Claude Code usage" in spend.render(spend.analyse(root=tmp_path))
