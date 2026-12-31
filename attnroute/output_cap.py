"""Output cap: a long Bash result enters the conversation as its head and tail, not in full.

WHY THIS EXISTS. A tool result stays in context for every remaining turn of its window, so a
4,000-line test log is paid for hundreds of times. Measured across three long sessions, capping
results at ~1k tokens is worth about 1% of the cost-weighted bill -- small, because most result
tokens sit in many SMALL results, but it is automatic and has no wrong-answer risk as long as
the parts that carry answers survive. Errors, failing tests and exit summaries live at the END
of an output, so the tail is kept larger than the head.

THE MECHANISM, verified against the installed CLI rather than assumed. A PreToolUse hook that
returns `hookSpecificOutput.updatedInput` WITHOUT a `permissionDecision` replaces the tool's
arguments and leaves the permission flow exactly as it was: the CLI only applies updatedInput
on its own path when `permissionBehavior === undefined`. Returning "allow" alongside it would
auto-approve the command, which a cap has no business doing -- so this module never sets one.

THE REWRITE, and the four properties it must keep:

  1. EXIT STATUS. The command's own status is what the caller sees. The output goes to a file
     and the trap re-raises the status, so a failing test run still fails.
  2. WORKING DIRECTORY. The command runs in a `{ ...; }` group in the CURRENT shell, not a
     pipeline or a subshell, so a `cd` inside it persists the way it would have.
  3. NOTHING LOST. The full output is kept on disk under ~/.claude/telemetry/outputs/ and the
     marker names the file, so the rest is one Read away. An `exit` inside the command still
     reaches the EXIT trap, which prints the capped output before the shell ends.
  4. NO NEW PROCESS ON THE HOT PATH. The capping is plain shell (wc, head, tail), so a Bash call
     pays no interpreter start for it.

NEVER REWRITTEN: background commands, commands carrying the escape marker `attnroute:full`, and
anything that is not the Bash tool. Read is never capped -- an explicit range is the caller
saying what it wants, and an unranged Read is already bounded by the tool itself.

ALSO DECLINED: a command that sets its own trap, because a trap is not a stack and it would
replace the one that prints the output -- the output would vanish, not shrink.

STATED CHOICES, so nobody mistakes them for accidents: output no longer streams while a capped
command runs (it arrives when the command ends); head/tail cut on bytes and can split a UTF-8
character at the seam; captured files are swept after 24 h, keeping at most 200; a command
killed by the tool's timeout leaves its output on disk without a marker.

DEFAULT IS OBSERVE, like the ledger: the PostToolUse half measures each Bash result and logs what
the cap WOULD have saved, and the command is not touched unless ATTNROUTE_CAP_ACT is set.
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path

#: Results at or under this many characters are never touched. ~1.5k tokens of mixed output:
#: a cap that trims a result barely over its size saves nothing worth the marker.
CAP_CHARS = 6000

#: What survives a cap. The tail is larger because that is where the answer usually is.
HEAD_CHARS = 1500
TAIL_CHARS = 2500

#: What the marker itself costs, measured by writing one.
MARKER_TOKENS_EST = 60

ESCAPE = "attnroute:full"
ACT_ENV = "ATTNROUTE_CAP_ACT"
LOG_NAME = "output_cap.jsonl"

#: Per-command holdout: this share of commands is never capped, so the arms compare.
#:
#: The steady-state default. For a TRIAL it is the wrong number: the measured decision rate is
#: 2.9 Bash results over the cap per window, so a 10% control arm needs about 171 windows to
#: reach 50 control decisions. The environment override lets a trial run at 50% and drop back.
HOLDOUT_PCT = 10

#: Override, read per decision so a change takes effect without a restart.
HOLDOUT_ENV = "ATTNROUTE_CAP_HOLDOUT_PCT"


def acting() -> bool:
    """May the cap change a command, or only log what it would have done?

    Resolved through `levers`, so a flip in the state file reaches a session that is ALREADY
    RUNNING on its next hook event. The environment still overrules the file, including when it
    overrules it to OFF -- see the warning at the top of that module.
    """
    from attnroute.levers import resolve
    return resolve("cap_act")["on"]


def acting_source() -> dict:
    """Which of env/file/default decided, for the telemetry record."""
    from attnroute.levers import resolve
    return resolve("cap_act")


def outputs_dir() -> Path:
    return Path.home() / ".claude" / "telemetry" / "outputs"


def holdout_pct(env_name: str, default: int) -> tuple:
    """A holdout percentage from the environment. -> (pct, why)

    WARNING: A BAD VALUE DOES NOT SILENTLY BECOME THE DEFAULT. `why` is non-empty whenever
    the environment said something that could not be used, and the caller puts it in the
    telemetry record. A trial that ran at 10% because of a typo, while everyone believed it
    ran at 50%, would produce a control arm five times smaller than the analysis assumes --
    and nothing would look wrong.

    0 and 100 are both allowed: 0 turns the holdout off (no control arm, so no contrast),
    and 100 holds everything out (the lever observes but never acts, which is a useful way
    to measure the decision rate without changing anything).
    """
    raw = os.environ.get(env_name)
    if raw is None or not str(raw).strip():
        return default, ""
    text = str(raw).strip().rstrip("%")
    try:
        value = int(text)
    except ValueError:
        return default, f"{env_name}={raw!r} is not a whole number; using {default}"
    if not 0 <= value <= 100:
        return default, f"{env_name}={raw!r} is not a percentage; using {default}"
    return value, ""


#: ⚠⚠ `surrogatepass`, AND NOT BECAUSE OF TIDINESS. This raised `UnicodeEncodeError` 85
#:   times in nine days of live telemetry on the shared machine: a Bash command arriving through
#:   the hook payload can carry a lone surrogate (Windows paths and terminal input reach JSON
#:   that way), and a bare `.encode("utf-8")` refuses it. Every one of those turns got NO arm and
#:   NO decision -- the saving tables simply had fewer rows, and the failures were logged under a
#:   separate event that nothing reads. A measurement that drops the inputs it cannot encode
#:   reports a clean number over a quietly smaller population.
#:
#: ⚠⚠ AND `surrogatepass` RATHER THAN `replace` BECAUSE THE ARMS MUST NOT MOVE. For any
#:   string without surrogates the two produce IDENTICAL bytes, so every bucket already assigned
#:   stays assigned; `replace` maps every unencodable character to one codepoint, which both
#:   collides distinct commands and would re-bucket nothing today while inviting it tomorrow. A
#:   change that silently re-randomised the treated/held-out split would invalidate the
#:   comparison this whole trial exists to make.
def _bucket(*parts) -> int:
    """A stable 0-99 bucket; `hash()` is randomised per process and would not replay."""
    h = hashlib.sha256(
        "\x1f".join(str(p) for p in parts).encode("utf-8", "surrogatepass")).hexdigest()
    return int(h[:8], 16) % 100


def arm_for(session_id: str, command: str, seed: str = "attnroute-v1") -> dict:
    """Which arm is this command in? Deterministic and logged, so the split can be re-derived."""
    pct, why = holdout_pct(HOLDOUT_ENV, HOLDOUT_PCT)
    b = _bucket(seed, session_id, "cap", command)
    # The allocation travels with the decision; see the ledger for why.
    out = {"arm": "held-out" if b < pct else "cap", "bucket": b, "seed": seed,
           "holdout_pct": pct}
    if why:
        out["holdout_env_ignored"] = why
    return out


def eligible(tool_name: str, tool_input) -> tuple:
    """(ok, reason). Is this a call the cap may rewrite at all?"""
    if tool_name != "Bash":
        return False, "not the Bash tool"
    if not isinstance(tool_input, dict):
        return False, "no tool input"
    cmd = tool_input.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        return False, "no command"
    if tool_input.get("run_in_background"):
        return False, "background command: its output is read later, not returned now"
    if ESCAPE in cmd:
        return False, "the caller asked for the full output"
    if _TRAP.search(cmd):
        # A trap is not a stack: the command's own `trap ... EXIT` would REPLACE the one that
        # prints the captured output, and every line of it would vanish with no marker.
        return False, "the command sets its own trap"
    return True, ""


#: LIMITATION, stated: this sees a trap written in the command itself, not one set by a file the
#: command sources (`. ./env.sh`). Such a command is still eligible and would lose its output.
_TRAP = re.compile(r"\btrap\b")

#: Captured outputs older than this are swept, and at most this many are kept.
OUTPUT_TTL_S = 24 * 3600
OUTPUT_KEEP = 200


def sweep(d: Path, now: float | None = None) -> int:
    """Delete captured outputs past their TTL, and the oldest beyond OUTPUT_KEEP. -> removed."""
    now = time.time() if now is None else now
    try:
        files = sorted((e for e in os.scandir(d) if e.is_file() and e.name.endswith(".log")),
                       key=lambda e: e.stat().st_mtime, reverse=True)
    except OSError:
        return 0
    removed = 0
    for i, e in enumerate(files):
        try:
            if i >= OUTPUT_KEEP or now - e.stat().st_mtime > OUTPUT_TTL_S:
                os.unlink(e.path)
                removed += 1
        except OSError:
            pass
    return removed


def _sq(s: str) -> str:
    """Single-quote for POSIX sh."""
    return "'" + s.replace("'", "'\"'\"'") + "'"


def wrap(command: str, out_path: str) -> str:
    """The rewritten command. See the module docstring for the four properties it keeps.

    The group is opened and closed on their own lines so a heredoc or a trailing comment in
    the original cannot swallow the closing brace.
    """
    f = _sq(out_path)
    note = (
        f"[attnroute] output capped: %s of %s chars shown (head {HEAD_CHARS} + tail "
        f"{TAIL_CHARS}). Full output: {out_path} -- Read it, or re-run with '# {ESCAPE}' "
        f"to see everything."
    ).replace("'", "'\"'\"'")
    show = (
        "__ar_show() { __ar_rc=$?; { "
        f"if [ -f {f} ]; then "
        f"__ar_n=$(wc -c < {f} | tr -d ' '); "
        f"if [ \"$__ar_n\" -gt {CAP_CHARS} ]; then "
        f"head -c {HEAD_CHARS} {f}; "
        f"printf '\\n...\\n{note}\\n...\\n' \"{HEAD_CHARS + TAIL_CHARS}\" \"$__ar_n\"; "
        f"tail -c {TAIL_CHARS} {f}; "
        f"else cat {f}; rm -f {f}; fi; fi; "
        "} >&9; return $__ar_rc; }; "
        "trap '__ar_show' EXIT"
    )
    # fd 9 is the ORIGINAL stdout, saved before the group redirects. An `exit N` inside the
    # command runs the EXIT trap with the group's redirection still in effect, so without fd 9
    # the capped output would be written back into the capture file, where nobody reads it.
    return f"exec 9>&1\n{show}\n{{\n{command}\n}} > {f} 2>&1\n"


#: `wrap()` read backwards. The path is matched loosely because a home directory can hold a quote.
_WRAPPED = re.compile(
    r"\Aexec 9>&1\n__ar_show\(\) [^\n]*\n\{\n(?P<cmd>.*)\n\} > '[^\n]*' 2>&1\n?\Z", re.S)
_MARKER = re.compile(
    r"\[attnroute\] output capped: \d+ of (?P<full>\d+) chars shown \(head \d+ \+ tail \d+\)")


def unwrap(command: str) -> str | None:
    """The command `wrap()` was given, or None if this text is not its output.

    WHY THIS EXISTS. PostToolUse is handed the REWRITTEN command, and the rewrite contains a
    `trap`, so `eligible` declined every command the cap had acted on. The treated arm was never
    logged: one live log held 19,353 held-out records and 0 treated ones, and `savings` said
    NOT CHECKED for as long as the cap was on.
    """
    m = _WRAPPED.match(command)
    return m.group("cmd") if m else None


def full_chars(text: str) -> int | None:
    """The size a capped result had before the cap, read from its own marker."""
    m = _MARKER.search(text, 0, HEAD_CHARS + 200)
    return int(m.group("full")) if m else None


def capped_chars(n: int) -> int:
    """How many characters of an n-character result would reach the conversation."""
    return n if n <= CAP_CHARS else HEAD_CHARS + TAIL_CHARS + MARKER_TOKENS_EST * 4


def _result_text(payload: dict) -> str:
    r = payload.get("tool_response") if isinstance(payload, dict) else None
    if isinstance(r, str):
        return r
    if isinstance(r, dict):
        return "".join(str(r.get(k) or "") for k in ("stdout", "stderr", "output"))
    return ""


def _tokens(chars: int) -> int:
    return max(0, int(chars / 3.3))


_T0 = None   # set by main(); lets every record carry the hook's own latency


def _log(record: dict) -> None:
    if _T0 is not None:
        import time
        record["latency_ms"] = round((time.perf_counter() - _T0) * 1000.0, 2)
    try:
        from attnroute.telemetry_stream import emit
        r = dict(record)
        emit("output_cap", r.pop("event", "?") + ":" + str(r.pop("phase", "")),
             session_id=r.pop("session_id", None), agent_id=r.pop("agent_id", None),
             arm=r.pop("arm", None), acting=r.pop("acting", None), **r)
    except Exception:
        pass
    try:
        d = Path.home() / ".claude" / "telemetry"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / LOG_NAME, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError:
        pass          # a measurement must never cost the user their turn


def handle(payload: dict) -> dict | None:
    """One hook event -> the payload to print, or None."""
    event = str(payload.get("hook_event_name") or "")
    tool = str(payload.get("tool_name") or "")
    ti = payload.get("tool_input") or {}
    sid = str(payload.get("session_id") or "x")
    aid = payload.get("agent_id")

    original = None
    if event == "PostToolUse" and tool == "Bash" and isinstance(ti, dict):
        raw = ti.get("command")
        original = unwrap(raw) if isinstance(raw, str) else None
        if original is not None:
            ti = {**ti, "command": original}

    ok, why = eligible(tool, ti)
    if not ok:
        return None
    cmd = ti["command"]
    arm = arm_for(sid, cmd)

    # Resolved ONCE per event: `acting()` now reads a file, and the three separate calls this
    # replaced would have been three reads of it. It also guarantees the logged value and the
    # value acted on are the same one, which two calls either side of a write would not.
    lever = acting_source()
    act = lever["on"]

    if event == "PostToolUse":
        # The measurement half, and the only half that runs while observing.
        # `chars` is what reached the conversation; `full_chars` is what the command printed.
        text = _result_text(payload)
        n = len(text)
        full = full_chars(text) if original is not None else None
        capped = full is not None
        # A rewritten command WAS treated, whatever the lever says by the time it finishes.
        treated = original is not None
        if treated:
            arm = {**arm, "arm": "cap"}
        would = max(0, _tokens(n) - _tokens(capped_chars(n)))
        _log({"event": "output_cap", "phase": "result", "session_id": sid, "agent_id": aid,
              "chars": n, "full_chars": full if capped else n,
              "would_save_tokens_est": would if n > CAP_CHARS else 0,
              "saved_tokens_est": max(0, _tokens(full) - _tokens(n)) if capped else 0,
              "capped": capped, "acting": act or treated, "acting_source": lever["source"],
              "acting_why": lever["why"] or None, **arm})
        return None

    if event != "PreToolUse" or not act or arm["arm"] != "cap":
        return None

    try:
        d = outputs_dir()
        d.mkdir(parents=True, exist_ok=True)
        sweep(d)
        digest = hashlib.sha256(
            f"{sid}\x1f{cmd}\x1f{os.getpid()}".encode("utf-8", "surrogatepass")).hexdigest()
        name = f"{digest[:16]}.log"
        out_path = (d / name).as_posix()
    except OSError:
        return None   # nowhere to keep the full output, so the cap does not apply
    new_input = dict(ti)
    new_input["command"] = wrap(cmd, out_path)
    # updatedInput WITHOUT permissionDecision: the input changes, the permission flow does not.
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": new_input}}


def main(argv=None) -> int:
    """Hook entry point. Never fails the caller's turn: every path exits 0."""
    import sys
    import time

    global _T0
    _T0 = time.perf_counter()
    from attnroute.no_egress import lock_down
    lock_down()                 # a hook makes no network call, ever
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        return 0
    if not isinstance(payload, dict):
        return 0
    try:
        out = handle(payload)
    except Exception as exc:                       # noqa: BLE001 - see the docstring
        _log({"event": "output_cap_error", "error": repr(exc)[:300]})
        return 0
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":        # pragma: no cover - exercised through main()
    raise SystemExit(main())
