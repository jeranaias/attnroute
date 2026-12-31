"""`attnroute spend`: where the money goes, from the usage Claude Code writes into transcripts.

Every dollar figure is tokens from a transcript times a list price. On a subscription it is a
measure of how much of the plan was used, not a bill.

Findings come in two kinds and the output always says which:

    measured   the tokens were spent, and spent for the stated reason (a cache that expired)
    what-if    the same tokens priced another way (a cheaper model), which says nothing about
               whether the work would have come out as well

Local only: this reads files and opens no connection.
"""

import json
import re
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

#: USD per million tokens: input, output, cache read. Anthropic list prices.
PRICES_AS_OF = "2026-12-10"
PRICES = {
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    "claude-mythos-5-2": (8.0, 40.0, 0.20),
    "claude-fable-5-1": (10.0, 50.0, 1.0),
    "claude-mythos-5-1": (10.0, 50.0, 1.0),
    "claude-fable-5": (10.0, 50.0, 1.0),
    "claude-opus-5-6": (4.0, 20.0, 0.20),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-opus-4-8": (5.0, 25.0, 0.50),
    "claude-opus-4-7": (5.0, 25.0, 0.50),
    "claude-opus-4-6": (5.0, 25.0, 0.50),
    "claude-opus-4-5": (5.0, 25.0, 0.50),
    "claude-sonnet-5-6": (2.0, 10.0, 0.10),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-sonnet-4-6": (3.0, 15.0, 0.30),
    "claude-sonnet-4-5": (3.0, 15.0, 0.30),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-haiku-4-5": (1.0, 5.0, 0.10),
}
WRITE_5M, WRITE_1H = 1.25, 2.0
CHEAPER = "claude-sonnet-5-6"

#: Context above this is what a lower auto-compact window would have trimmed.
LARGE_CONTEXT = 200_000
#: A rewrite smaller than this is ordinary growth, not a lost cache.
REWRITE_MIN = 20_000

_CAPPED = re.compile(r"\[attnroute\] output capped: (\d+) of (\d+) chars shown \(head")


def price(model: str, context: int = 0):
    """-> (input, output, cache_read) per token, or None for a model not in the table."""
    # The exact model, give or take a release date: a model this table does not know must come
    # out as unpriced and not as its nearest relative.
    name = re.sub(r"(-\d{8})?(\[1m\])?$", "", model or "")
    if name not in PRICES:
        return None
    i, o, r = PRICES[name]
    if name == "claude-haiku-5-5" and context > 100_000:
        i, o, r = i * 5, o * 5, r * 5
    return i / 1e6, o / 1e6, r / 1e6


def cost(call: dict, model: str | None = None) -> float | None:
    p = price(model or call["model"], call["context"])
    if p is None:
        return None
    i, o, r = p
    return (call["input"] * i + call["output"] * o + call["read"] * r
            + call["w5"] * i * WRITE_5M + call["w1h"] * i * WRITE_1H)


def projects_dir() -> Path:
    return Path.home() / ".claude" / "projects"


def _when(stamp) -> float | None:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _int(v) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def scan(path, seen: set) -> list:
    """One transcript -> its model calls in order. `seen` drops messages that a resumed or
    forked session copied from another file."""
    calls, here, removed, compacted = [], {}, 0.0, False
    capped_n = capped_tokens = 0
    is_agent = "subagents" in Path(path).parts
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return []
    with fh:
        for line in fh:
            if '"compact_boundary"' in line or '"isCompactSummary":true' in line:
                removed, compacted = 0.0, True
            has_cap = "output capped: " in line and '"tool_result"' in line
            if '"usage"' not in line and not has_cap:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            msg = e.get("message") if isinstance(e, dict) else None
            if not isinstance(msg, dict):
                continue
            if has_cap:
                for b in msg.get("content") if isinstance(msg.get("content"), list) else []:
                    if not isinstance(b, dict) or b.get("type") != "tool_result":
                        continue
                    key = ("result", b.get("tool_use_id"))
                    text = b.get("content")
                    if isinstance(text, list):
                        text = "".join(x.get("text") or "" for x in text if isinstance(x, dict))
                    # The marker sits right after the head. Anywhere else, it is being quoted.
                    m = _CAPPED.search(text or "", 1400, 1800)
                    if m and key not in seen:
                        seen.add(key)
                        cut = max(0, int(m[2]) - int(m[1])) / 4
                        removed += cut
                        capped_n += 1
                        capped_tokens += cut
                continue
            u, mid = msg.get("usage"), msg.get("id")
            if not isinstance(u, dict) or not mid or msg.get("model") == "<synthetic>":
                continue
            if mid in here:                      # the same message, streamed over several lines
                here[mid]["output"] = max(here[mid]["output"], _int(u.get("output_tokens")))
                continue
            if mid in seen:
                continue
            seen.add(mid)
            made = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
            write = _int(u.get("cache_creation_input_tokens"))
            w1h = min(write, _int(made.get("ephemeral_1h_input_tokens")))
            read, fresh = _int(u.get("cache_read_input_tokens")), _int(u.get("input_tokens"))
            here[mid] = call = {
                "model": str(msg.get("model") or "unknown"), "at": _when(e.get("timestamp")),
                "agent": bool(is_agent or e.get("isSidechain")),
                "project": re.split(r"[\\/]", str(e.get("cwd") or "").rstrip("\\/"))[-1] or "?",
                "session": str(e.get("sessionId") or Path(path).stem),
                "input": fresh, "output": _int(u.get("output_tokens")), "read": read,
                "w5": write - w1h, "w1h": w1h, "context": read + write + fresh,
                "after_compact": compacted, "cap_removed": removed,
                "capped_n": capped_n, "capped_tokens": capped_tokens}
            compacted, capped_n, capped_tokens = False, 0, 0
            calls.append(call)
    return calls


def _lost_cache(prev: dict, call: dict) -> float:
    """What re-writing an expired cache cost over reading it, or 0.0."""
    write = call["w5"] + call["w1h"]
    if (call["after_compact"] or call["model"] != prev["model"] or write < REWRITE_MIN
            or prev["context"] < REWRITE_MIN or call["read"] > prev["context"] / 2
            or not call["at"] or not prev["at"]):
        return 0.0
    ttl = 3600 if prev["w1h"] or call["w1h"] else 300
    p = price(call["model"], call["context"])
    if p is None or call["at"] - prev["at"] < ttl:
        return 0.0
    rate = p[0] * (WRITE_1H if call["w1h"] else WRITE_5M) - p[2]
    return min(write, prev["context"]) * rate


def analyse(days: float = 7, now: float | None = None, root: Path | None = None) -> dict:
    now = now or time.time()
    since = now - days * 86400
    # The period before, to compare with. Not past 30 days: it would double a long scan.
    before_since = since - days * 86400 if days <= 30 else since
    files = []
    for p in (root or projects_dir()).rglob("*.jsonl"):
        try:
            if p.stat().st_mtime >= before_since:
                files.append((p.stat().st_mtime, p))
        except OSError:
            continue
    files.sort()
    seen: set = set()
    total = agent_usd = agent_dear = agent_cheap = large = saved = 0.0
    lost = {"main": [0, 0.0], "agent": [0, 0.0]}
    capped_n = capped_tokens = n_calls = n_agent = 0
    previous, earliest = 0.0, now
    parts = defaultdict(float)
    by_day = defaultdict(lambda: {"main": 0.0, "agents": 0.0})
    by_model, by_project = defaultdict(float), defaultdict(float)
    sessions: dict = {}
    unpriced = defaultdict(int)
    for _, path in files:
        prev = None
        for c in scan(path, seen):
            before, prev = prev, c
            if c["at"]:
                earliest = min(earliest, c["at"])
                if before_since <= c["at"] < since:
                    previous += cost(c) or 0.0
            if not c["at"] or c["at"] < since or c["at"] > now + 60:
                continue
            usd = cost(c)
            if usd is None:
                unpriced[c["model"]] += c["context"] + c["output"]
                continue
            i, o, r = price(c["model"], c["context"])
            n_calls += 1
            total += usd
            parts["cache reads"] += c["read"] * r
            parts["cache writes"] += c["w5"] * i * WRITE_5M + c["w1h"] * i * WRITE_1H
            parts["output"] += c["output"] * o
            parts["new input"] += c["input"] * i
            day = datetime.fromtimestamp(c["at"]).strftime("%Y-%m-%d")
            by_day[day]["agents" if c["agent"] else "main"] += usd
            by_model[c["model"]] += usd
            by_project[c["project"]] += usd
            s = sessions.setdefault(c["session"], {"session": c["session"], "usd": 0.0, "calls": 0,
                                                   "project": c["project"], "peak": 0, "last": 0})
            s["usd"] += usd
            s["calls"] += 1
            s["peak"] = max(s["peak"], c["context"])
            s["last"] = max(s["last"], c["at"])
            if c["agent"]:
                n_agent += 1
                agent_usd += usd
                cheaper = cost(c, CHEAPER)
                if cheaper is not None and cheaper < usd:
                    agent_dear += usd
                    agent_cheap += cheaper
            large += max(0, min(c["read"], c["context"] - LARGE_CONTEXT)) * r
            if before:
                w = _lost_cache(before, c)
                if w:
                    k = lost["agent" if c["agent"] else "main"]
                    k[0] += 1
                    k[1] += w
            capped_n += c["capped_n"]
            capped_tokens += c["capped_tokens"]
            write_rate = i * (WRITE_1H if c["w1h"] else WRITE_5M)
            saved += c["capped_tokens"] * write_rate
            saved += max(0, c["cap_removed"] - c["capped_tokens"]) * r
    findings = []

    def add(key, usd, kind, title, detail, fix):
        if total and usd >= max(0.01, 0.005 * total):
            findings.append({"id": key, "usd": usd, "share": usd / total, "kind": kind,
                             "title": title, "detail": detail, "fix": fix})

    add("agents", agent_dear - agent_cheap, "what-if", "Subagents on an expensive model",
        f"${agent_dear:,.2f} went to subagents on models that cost more than Sonnet. The same "
        f"tokens on Sonnet 5.6 would be ${agent_cheap:,.2f}. Keep the stronger model for hard "
        "jobs: this compares prices, not quality.",
        '~/.claude/settings.json: "env": {"CLAUDE_CODE_SUBAGENT_MODEL": "claude-sonnet-5-6"}')
    add("idle-main", lost["main"][1], "measured", "Coming back to a cold session",
        f"Happened {lost['main'][0]:,}x: a session sat idle until its cache expired, and the whole "
        "context was written again at the higher rate.",
        "Before a long break, finish the task and start the next one in a new session.")
    add("idle-agents", lost["agent"][1], "measured", "Resuming subagents after their cache expired",
        f"Happened {lost['agent'][0]:,}x: a subagent was woken after its cache had expired.",
        "Start a fresh subagent with a short brief instead of waking an old one.")
    add("large-context", large, "what-if", f"Context above {LARGE_CONTEXT // 1000}k tokens",
        "What it cost to re-read the part of the context above that size on every call. "
        "Compacting earlier avoids this, but has a cost of its own.",
        '~/.claude/settings.json: "autoCompactWindow": 200000')
    findings.sort(key=lambda f: f["usd"], reverse=True)

    def top(d, n=8):
        return [{"name": k, "usd": v} for k, v in sorted(d.items(), key=lambda x: -x[1])[:n]]

    return {"days": days, "generated": now, "prices_as_of": PRICES_AS_OF, "files": len(files),
            # None unless the transcripts reach back over that whole period: Claude Code deletes
            # old ones, and half a period would read as a rise.
            "previous": previous if previous and earliest <= before_since + 0.1 * (
                since - before_since) else None,
            "total": total, "calls": n_calls, "agent_calls": n_agent, "agent_usd": agent_usd,
            "parts": dict(parts), "by_day": [{"day": d, **v} for d, v in sorted(by_day.items())],
            "by_model": top(by_model), "by_project": top(by_project),
            "sessions": sorted(sessions.values(), key=lambda s: -s["usd"])[:10],
            "findings": findings, "unpriced": dict(unpriced),
            "cap": {"results": capped_n, "tokens": round(capped_tokens), "usd": saved}}


def render(r: dict) -> str:
    L = [f"attnroute spend: last {r['days']:g} days",
         "At API list prices. On a subscription, read this as usage, not as a bill.", ""]
    if not r["calls"]:
        L.append("No Claude Code usage found in this period." if not r["unpriced"]
                 else "Usage was found, but only on models without a known price.")
    else:
        share = r["agent_usd"] / r["total"] if r["total"] else 0
        L.append(f"  Total       ${r['total']:>9,.2f}   {r['calls']:,} model calls")
        L.append(f"  Subagents   ${r['agent_usd']:>9,.2f}   {share:.0%} of the total")
        L += [f"  {k.capitalize():<11} ${v:>9,.2f}"
              for k, v in sorted(r["parts"].items(), key=lambda x: -x[1])]
        L += ["", "By model"] + [f"  ${m['usd']:>9,.2f}  {m['name']}" for m in r["by_model"][:5]]
        L += ["", "Where you could spend less (these overlap, so do not add them up)"]
        for f in r["findings"]:
            L += [f"  ${f['usd']:>9,.2f}  {f['title']}  [{f['kind']}]",
                  f"             {f['detail']}", f"             Fix: {f['fix']}"]
        if not r["findings"]:
            L.append("  Nothing worth changing was found.")
        cap = r["cap"]
        if cap["results"]:
            L += ["", f"Output cap: {cap['results']:,} long results shortened, about "
                      f"{cap['tokens']:,} tokens kept out of context, worth about "
                      f"${cap['usd']:,.2f} (estimate)."]
    if r["unpriced"]:
        L += ["", "Not counted, no known price: " + ", ".join(sorted(r["unpriced"]))]
    L += ["", f"Prices as of {r['prices_as_of']}. See it as a page: attnroute ui"]
    return "\n".join(L)
