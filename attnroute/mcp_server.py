"""`attnroute mcp`: notes and spend for any assistant that speaks MCP over stdio.

The hooks need a client that has hooks. MCP works in many more places, but a server only answers
when it is called: it can keep decisions and report spend, and it cannot shorten another tool's
output. So this offers the first two and does not pretend to the third.

Notes belong to a folder, so a decision saved from one assistant is there for the next one that
opens the same project, and Claude Code gets them when a session starts there. Stdio only: no port is opened.
"""

import json
import sys
from pathlib import Path

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

_PROJECT = {"type": "string", "description": "Absolute path of the project's top folder."}
TOOLS = [
    {"name": "save_note",
     "description": "Save a decision, blocker or next step for this project so that it survives "
                    "a full context window and is there in other assistants. One fact per note. "
                    "Do not save secrets.",
     "inputSchema": {"type": "object", "required": ["text", "project"], "properties": {
         "text": {"type": "string", "description": "The note, in one or two sentences."},
         "kind": {"type": "string",
                  "enum": ["ruling", "decision", "blocker", "measurement", "next", "note"]},
         "project": _PROJECT}}},
    {"name": "get_notes",
     "description": "Read the notes saved for this project. Call it at the start of a session and "
                    "after the context was compacted.",
     "inputSchema": {"type": "object", "required": ["project"], "properties": {"project": _PROJECT}},
     "annotations": {"readOnlyHint": True}},
    {"name": "delete_note",
     "description": "Delete a note that is wrong or finished, by the id that get_notes shows.",
     "inputSchema": {"type": "object", "required": ["id", "project"], "properties": {
         "id": {"type": "string"}, "project": _PROJECT}}},
    {"name": "open_dashboard",
     "description": "Open the usage dashboard in the user's browser. Use it when they ask to see "
                    "their Claude Code usage, cost or spending.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "spend_report",
     "description": "Where this machine's Claude Code usage went, and what would lower it. Reads "
                    "local transcripts and sends nothing anywhere.",
     "inputSchema": {"type": "object", "properties": {
         "days": {"type": "number", "minimum": 1, "maximum": 90, "default": 7}}},
     "annotations": {"readOnlyHint": True}},
]


def call_tool(name: str, args: dict) -> str:
    from attnroute import session_state as ss
    if name == "spend_report":
        from attnroute import spend
        return spend.render(spend.analyse(days=min(90.0, max(1.0, float(args.get("days") or 7)))))
    if name == "open_dashboard":
        from attnroute import ui
        address = ui.background()
        if not address:
            raise ValueError("the dashboard did not start; `attnroute ui` shows why")
        return f"Opened {address} in the browser."
    if name not in {t["name"] for t in TOOLS}:
        raise ValueError(f"unknown tool: {name}")
    # Never guessed: apps start servers in their own folder or in the home folder.
    if not isinstance(args.get("project"), str) or not Path(args["project"]).expanduser().is_absolute():
        raise ValueError("project is required: the absolute path of the project's top folder")
    key, path = ss.project_key(args["project"])
    state = ss.load(key)
    if name == "save_note":
        text = args.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text is required")
        note = ss.add_note(state, text[:4000], str(args.get("kind") or "note"), source="mcp")
        ss.save(key, state)
        if not any(n.get("id") == note["id"] for n in ss.load(key)["notes"]):
            raise ValueError(f"the note could not be written to {ss.state_path(key)}")
        return f"Saved {note['kind']} {note['id']} for {path}"
    if name == "delete_note":
        got = ss.remove_note(state, str(args.get("id") or ""))
        if not got.get("removed"):
            raise ValueError(got.get("why") or "no such note")
        ss.save(key, state)
        return f"Deleted {args['id']}"
    notes = state.get("notes") or []
    if not notes:
        return f"No notes saved for {path}"
    order = sorted(notes, key=lambda n: ss.KIND_PRIORITY.get(n.get("kind"), 9))
    return f"Notes for {path}\n" + "\n".join(
        f"- {n['kind'].upper()}: {n['text']}  ({n['id']}, {str(n.get('at'))[:10]})" for n in order)


def respond(msg) -> dict | None:
    """One JSON-RPC message -> the reply, or None for a notification."""
    if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in msg:
        return None
    method = msg["method"]
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    out = {"jsonrpc": "2.0", "id": msg["id"]}
    if method == "initialize":
        from attnroute import __version__
        asked = params.get("protocolVersion")
        out["result"] = {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                         "capabilities": {"tools": {}},
                         "serverInfo": {"name": "attnroute", "version": __version__}}
    elif method == "ping":
        out["result"] = {}
    elif method == "tools/list":
        out["result"] = {"tools": TOOLS}
    elif method == "tools/call":
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            text, bad = call_tool(str(params.get("name")), args), False
        except Exception as exc:                  # noqa: BLE001 - the model gets the reason
            text, bad = f"{type(exc).__name__}: {exc}", True
        out["result"] = {"content": [{"type": "text", "text": text}], "isError": bad}
    else:
        out["error"] = {"code": -32601, "message": f"Method not found: {method}"}
    return out


def main() -> int:
    from attnroute.no_egress import lock_down
    lock_down()
    wire = sys.stdout.buffer
    sys.stdout = sys.stderr                       # a stray print must not corrupt the protocol
    for raw in sys.stdin.buffer:
        if not raw.strip():
            continue
        try:
            reply = respond(json.loads(raw.decode("utf-8")))
        except (ValueError, RecursionError):
            reply = {"jsonrpc": "2.0", "id": None,
                     "error": {"code": -32700, "message": "Parse error"}}
        if reply is not None:
            wire.write(json.dumps(reply).encode("utf-8") + b"\n")
            wire.flush()
    return 0
