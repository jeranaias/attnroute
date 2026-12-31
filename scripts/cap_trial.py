"""Recompute the output cap's randomized trial from Claude Code transcripts.

    python scripts/cap_trial.py --since 2026-11-20 --holdout 50

Every eligible Bash command is put in an arm by a hash of (session, command) before it runs, so
the held-out commands can be found again afterwards. This compares the characters that went back
to the model in the two arms. The interval resamples whole sessions.

What it measures is Bash output, which is only a part of a bill.
"""

import argparse
import json
import os
import random
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))    # works from a clone
CAPPED = re.compile(r"output capped: \d+ of \d+ chars shown \(head")


def rows(since: str, oc):
    start, seen = datetime.fromisoformat(since).timestamp() - 86400, set()
    for path in (Path.home() / ".claude" / "projects").rglob("*.jsonl"):
        if path.stat().st_mtime < start:
            continue
        commands = {}
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"tool_use"' not in line and '"tool_result"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                content = (entry.get("message") or {}).get("content")
                if entry.get("timestamp", "") < since or not isinstance(content, list):
                    continue
                for b in content:
                    tid = b.get("tool_use_id")
                    if b.get("type") == "tool_use" and b.get("name") == "Bash":
                        commands[b["id"]] = b["input"].get("command", "")
                    elif b.get("type") == "tool_result" and tid in commands and tid not in seen:
                        seen.add(tid)
                        command = commands[tid]
                        if not command or not oc.eligible("Bash", {"command": command})[0]:
                            continue
                        text = b.get("content")
                        if not isinstance(text, str):
                            text = "".join(x.get("text", "") for x in text or []
                                           if isinstance(x, dict))
                        session = entry.get("sessionId")
                        yield (session, oc.arm_for(session, command)["arm"] == "cap", len(text),
                               bool(CAPPED.search(text, 1400, 1800)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="First day, YYYY-MM-DD (UTC)")
    ap.add_argument("--holdout", type=int, default=10, help="Holdout percentage in use then")
    args = ap.parse_args()
    os.environ["ATTNROUTE_CAP_HOLDOUT_PCT"] = str(args.holdout)
    from attnroute import output_cap as oc

    per = defaultdict(lambda: [0, 0, 0, 0])
    crossed = 0
    for session, treated, size, capped in rows(args.since, oc):
        i = 0 if treated else 2
        per[session][i] += size
        per[session][i + 1] += 1
        crossed += capped and not treated

    def saving(groups):
        a, b, c, d = map(sum, zip(*groups))
        return 1 - (a / b) / (c / d) if b and c and d else None

    groups = list(per.values())
    a, b, c, d = map(sum, zip(*groups)) if groups else (0, 0, 0, 0)
    if not b or not d:
        print("Not enough commands in both arms.")
        return
    rng = random.Random(7)
    draws = sorted(x for x in (saving([rng.choice(groups) for _ in groups])
                               for _ in range(2000)) if x is not None)
    lo, hi = draws[int(len(draws) * .025)], draws[int(len(draws) * .975)]
    print(f"{len(groups)} sessions; {b:,} commands with the cap, {d:,} held out")
    print(f"mean characters returned: {a / b:,.0f} with, {c / d:,.0f} without")
    print(f"Bash output: {saving(groups):.1%} less, 95% interval {lo:.1%} to {hi:.1%}")
    print(f"capped results found in the held-out arm (ideally 0): {crossed}")


if __name__ == "__main__":
    main()
