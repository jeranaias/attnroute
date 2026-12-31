#!/usr/bin/env python3
"""
attnroute.installer — Cross-platform Setup for Claude Code Hooks

Writes the hook commands into Claude Code's settings.json and Antigravity's hooks.json, and takes
them out again. Everything in those files that is not attnroute's is left as it was.

Usage: attnroute init
"""

import json
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

try:
    from attnroute import __version__ as VERSION
    from attnroute.telemetry_lib import windows_utf8_io
    windows_utf8_io()
except ImportError:
    VERSION = "1.4.0"
    # Fallback UTF-8 setup for Windows
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                try:
                    stream.reconfigure(encoding="utf-8")
                except Exception:
                    pass


# ============================================================================
# DEPENDENCY VERIFICATION
# ============================================================================

REQUIRED_DEPS = {
    "bm25s": {"import": "bm25s", "purpose": "BM25 sparse retrieval", "fallback": "TF-IDF fallback"},
    "model2vec": {"import": "model2vec", "purpose": "Semantic reranking", "fallback": "BM25 only"},
    "numpy": {"import": "numpy", "purpose": "Vector operations", "fallback": "Basic math"},
    "tree_sitter": {"import": "tree_sitter", "purpose": "Code outlines", "fallback": "Regex extraction"},
    "tree_sitter_languages": {"import": "tree_sitter_languages", "purpose": "Multi-language parsing", "fallback": "Python only"},
}


def check_dependencies() -> dict:
    """
    Check which optional dependencies are installed.

    Returns:
        {"dep_name": {"installed": bool, "version": str|None, "purpose": str, "fallback": str}}
    """
    results = {}
    for name, info in REQUIRED_DEPS.items():
        try:
            mod = __import__(info["import"])
            version = getattr(mod, "__version__", "?")
            results[name] = {
                "installed": True,
                "version": version,
                "purpose": info["purpose"],
                "fallback": info["fallback"],
            }
        except ImportError:
            results[name] = {
                "installed": False,
                "version": None,
                "purpose": info["purpose"],
                "fallback": info["fallback"],
            }
    return results


def maybe_build_search_index():
    """
    Build search index if BM25 is available and index doesn't exist.

    Returns True if index was built or already exists.
    """
    try:
        from attnroute.indexer import SEARCH_AVAILABLE, SearchIndex
        if not SEARCH_AVAILABLE:
            return False

        idx = SearchIndex()
        # Check if index has any documents
        stats = idx.get_stats()
        if stats["total_documents"] == 0:
            print("  Building search index (first time)...")
            claude_dir = Path.home() / ".claude"
            if claude_dir.exists():
                idx.build(docs_root=claude_dir)
                stats = idx.get_stats()
                print(f"  Index built: {stats['total_documents']} documents")
            return True
        else:
            print(f"  Search index: {stats['total_documents']} documents")
            return True
    except ImportError:
        return False
    except Exception as e:
        print(f"  Search index: error ({e})")
        return False


SETTINGS_FILE = Path.home() / ".claude" / "settings.json"
AGY_HOOKS_FILE = Path.home() / ".gemini" / "config" / "hooks.json"
TELEMETRY_DIR = Path.home() / ".claude" / "telemetry"
SCRIPTS_DIR = Path(__file__).parent.parent  # scripts/ dir (parent of attnroute/)


def detect_runtimes() -> dict:
    """Detect which supported AI coding runtimes are present on this machine."""
    home = Path.home()
    has_claude = (home / ".claude").exists() or shutil.which("claude") is not None
    has_agy = (
        (home / ".gemini" / "config").exists()
        or (home / ".gemini" / "antigravity").exists()
        or shutil.which("agy") is not None
    )
    return {"claude": has_claude, "agy": has_agy}


def build_agy_hooks(python_cmd: str, router: bool = True) -> dict:
    """Build the Antigravity (`hooks.json`) entry for attnroute.

    Follows Antigravity's `hooks.json` contract:
      - Flat handler arrays for SessionStart, PreInvocation, Stop
      - Matcher-grouped handler arrays for PreToolUse, PostToolUse
    """
    cmd = f"{python_cmd} -m attnroute.agy_hook"
    handler = {"type": "command", "command": cmd, "timeout": 10}
    entry = {
        "enabled": True,
        "SessionStart": [dict(handler)],
        "PreInvocation": [dict(handler)],
        "PreToolUse": [
            {
                "matcher": "read_file|view_file|run_command",
                "hooks": [dict(handler)],
            }
        ],
        "PostToolUse": [
            {
                "matcher": (
                    "read_file|view_file|edit_file|write_file|write_to_file|"
                    "replace_file_content|multi_replace_file_content"
                ),
                "hooks": [dict(handler)],
            }
        ],
        "Stop": [dict(handler)],
    }
    if not router:
        del entry["PreInvocation"]          # the only event that runs the router
    return entry


def merge_agy_hooks(existing: dict, attnroute_entry: dict) -> dict:
    """Merge the attnroute hook group into an existing Antigravity hooks.json."""
    merged = dict(existing) if isinstance(existing, dict) else {}
    merged["attnroute"] = attnroute_entry
    return merged


def install_agy_hooks(python_cmd: str, hooks_file: Path | None = None,
                      router: bool = True) -> Path:
    """Install or update attnroute hooks in Antigravity's hooks.json."""
    target = hooks_file if hooks_file is not None else AGY_HOOKS_FILE
    existing = read_settings(target)
    write_settings(target, merge_agy_hooks(existing, build_agy_hooks(python_cmd, router)))
    return target


# Pool scripts that live alongside attnroute but aren't part of the package
POOL_SCRIPTS = ["pool-auto-update.py", "pool-loader.py", "pool-extractor.py"]


def detect_python_command() -> str:
    """Find the correct Python 3 command for this OS."""
    candidates = ["py -3", "python3", "python"]
    for cmd in candidates:
        try:
            parts = cmd.split()
            result = subprocess.run(
                parts + ["--version"],
                capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0 and "Python 3" in result.stdout:
                return cmd
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            continue
    print("  WARN: Could not detect Python, using 'python3' fallback", file=sys.stderr)
    return "python3"  # Best guess fallback


def build_hook_command(module_name: str, python_cmd: str) -> str:
    """Build the correct hook command using module invocation."""
    return f'{python_cmd} -m attnroute.{module_name}'


def merge_hooks(existing_hooks: dict, new_hooks: dict) -> dict:
    """
    Merge new hooks into existing hooks with per-event deduplication.

    For each event (UserPromptSubmit, SessionStart, Stop, etc.):
    - Keeps all existing hooks that don't conflict with new hooks
    - Adds new hooks, deduplicating by command string
    - Preserves existing matchers and other hook properties

    Returns merged hooks dict.
    """
    merged = {}

    # Get all event types from both
    all_events = set(existing_hooks.keys()) | set(new_hooks.keys())

    for event in all_events:
        existing_groups = existing_hooks.get(event, [])
        new_groups = new_hooks.get(event, [])

        # Extract all existing commands for deduplication
        existing_commands = set()
        for group in existing_groups:
            for hook in group.get("hooks", []):
                cmd = hook.get("command", "") if isinstance(hook, dict) else hook
                if cmd:
                    existing_commands.add(cmd)

        # Start with existing groups
        merged_groups = []
        for group in existing_groups:
            merged_groups.append(group.copy())

        # Add new hooks that don't already exist
        for new_group in new_groups:
            new_hooks_to_add = []
            for hook in new_group.get("hooks", []):
                cmd = hook.get("command", "") if isinstance(hook, dict) else hook
                if cmd and cmd not in existing_commands:
                    new_hooks_to_add.append(hook)
                    existing_commands.add(cmd)

            if new_hooks_to_add:
                # Check if we can add to an existing group with same matcher
                new_matcher = new_group.get("matcher")
                added_to_existing = False

                for merged_group in merged_groups:
                    if merged_group.get("matcher") == new_matcher:
                        merged_group["hooks"] = merged_group.get("hooks", []) + new_hooks_to_add
                        added_to_existing = True
                        break

                if not added_to_existing:
                    # Create a new group
                    new_group_copy = new_group.copy()
                    new_group_copy["hooks"] = new_hooks_to_add
                    merged_groups.append(new_group_copy)

        if merged_groups:
            merged[event] = merged_groups

    return merged


def _short_path(path: str) -> str:
    """The Windows 8.3 form of a path, which has no spaces, or the path itself."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024)
        return buf.value if 0 < n < 1024 else path
    except (AttributeError, OSError):
        return path


def hook_python(fallback: str = "python3") -> str:
    """The interpreter attnroute is installed in, written so that every shell can start it.

    A bare `py -3` or `python3` is whatever that name means on this machine, which is not where
    attnroute lives when it was installed with pipx or in a virtual environment.

    Quoted only when it has to be: Claude Code on Windows runs hooks in PowerShell when there is
    no Git Bash, and PowerShell reads a line that starts with a quote as a string, not a command.
    """
    exe = sys.executable
    if not exe:
        return fallback
    plain = re.compile(r"[\w:/.+~-]+")
    if sys.platform == "win32":
        path = Path(exe).as_posix()
        if not plain.fullmatch(path):
            path = Path(_short_path(exe)).as_posix()
        return path if plain.fullmatch(path) else f'"{path}"'
    return shlex.quote(exe)


_OWN_HOOK = re.compile(r"-m\s+attnroute\.(\w+)")


def own_module(hook) -> str | None:
    """Which attnroute module a hook entry runs, or None when it is somebody else's."""
    command = hook.get("command", "") if isinstance(hook, dict) else hook
    m = _OWN_HOOK.search(command if isinstance(command, str) else "")
    return m.group(1) if m else None


def strip_own_hooks(hooks: dict, modules=None) -> dict:
    """The same hooks without attnroute's (or without those of `modules`). Everything else is
    kept as it was, a group with nothing left in it goes, and so does an empty event."""
    out = {}
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            out[event] = groups
            continue
        kept = []
        for group in groups:
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                kept.append(group)
                continue
            rest = [h for h in entries
                    if own_module(h) is None or (modules is not None and own_module(h) not in modules)]
            if len(rest) == len(entries):
                kept.append(group)
            elif rest:
                kept.append({**group, "hooks": rest})
        if kept:
            out[event] = kept
    return out


class SettingsUnreadable(RuntimeError):
    """The settings file is there and cannot be understood, so it must not be rewritten."""


def read_settings(path: Path) -> dict:
    """-> the settings, {} when there is no file. Raises rather than returning {} for a file with
    a typo in it: writing over that would throw away everything the user had configured."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise SettingsUnreadable(f"{path} could not be read ({exc}). Nothing was changed. "
                                 "Fix the file, then run this again.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
        raise SettingsUnreadable(f"{path} does not have the expected shape. Nothing was changed.")
    return data


def write_settings(path: Path, data: dict) -> None:
    """Replace the file, keeping a copy of the old one beside it. The new text is made and
    checked before anything on disk changes."""
    from attnroute.compat import safe_atomic_write
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    try:
        payload.encode("utf-8")
    except UnicodeEncodeError:                    # half of a surrogate pair, legal as an escape
        payload = json.dumps(data, indent=2) + "\n"
    path = path.resolve()                         # a dotfiles symlink stays a symlink
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copyfile(path, path.with_suffix(".json.bak"))
    if not safe_atomic_write(path, payload):
        raise SettingsUnreadable(f"{path} could not be written. The previous version is in "
                                 f"{path.with_suffix('.json.bak')}.")


SKILL_MARK = "<!-- installed by attnroute init; `attnroute uninstall` removes it -->"


def skill_file() -> Path:
    return SETTINGS_FILE.parent / "skills" / "attnroute" / "SKILL.md"


def install_skill() -> bool:
    """Teach Claude Code to open the dashboard when it is asked to. -> whether it was written.
    A skill of that name that is not ours is left alone."""
    from attnroute.compat import safe_atomic_write
    path = skill_file()
    try:
        if path.exists() and SKILL_MARK not in path.read_text(encoding="utf-8"):
            return False
    except (OSError, ValueError):
        return False
    command = f"{hook_python()} -m attnroute.cli"
    return safe_atomic_write(path, f"""---
name: attnroute
description: Show the user where their Claude Code usage goes and what would lower it. Use when they ask to see their usage, spending, cost, tokens or limits, say "open attnroute" or "show me my usage", or ask why they are running out of usage.
---
{SKILL_MARK}

Do this for the user. Never tell them to run a command themselves.

1. Open the dashboard: `{command} ui --background`
2. Get the numbers: `{command} spend --days 7` (use the period they asked for)
3. Answer in a few plain lines: the total, the share that went to subagents, and the largest
   finding with its amount. The amounts are API list prices. For someone on a subscription they
   show usage, not a bill.
4. Offer to make the change a finding suggests. Edit their settings only after they say yes, and
   say what it could cost in quality.

Findings marked what-if compare prices only. The findings overlap, so never add them up.

If that Python path does not exist on this machine, use `attnroute` in its place.
""")


def remove_skill() -> bool:
    path = skill_file()
    if not path.exists():
        return False
    try:
        if SKILL_MARK not in path.read_text(encoding="utf-8"):
            return False
        path.unlink()
        path.parent.rmdir()                       # refuses when the user keeps files there
    except (OSError, ValueError):
        pass
    return not path.exists()


def uninstall() -> int:
    """Take attnroute's hooks out of Claude Code and Antigravity. Nothing else is touched."""
    # Everything is read before anything is written, so a broken file stops all of it.
    settings = read_settings(SETTINGS_FILE)
    agy = {p: read_settings(p) for p in (AGY_HOOKS_FILE, Path.cwd() / ".agents" / "hooks.json")}
    done = 0
    if settings.get("hooks"):
        left = strip_own_hooks(settings["hooks"])
        if left != settings["hooks"]:
            settings["hooks"] = left
            if not left:
                del settings["hooks"]
            write_settings(SETTINGS_FILE, settings)
            print(f"  Removed from {SETTINGS_FILE}")
            done += 1
    if remove_skill():
        print(f"  Removed {skill_file()}")
        done += 1
    for path, entries in agy.items():
        if "attnroute" in entries:
            del entries["attnroute"]
            write_settings(path, entries)
            print(f"  Removed from {path}")
            done += 1
    print("  Hooks removed. Your notes and logs were kept in ~/.claude/attn_state and "
          "~/.claude/telemetry." if done else "  No attnroute hooks were installed. For hooks "
          "installed with --project-local, run this in that project's folder.")
    return 0


def build_settings(python_cmd: str, use_entry_points: bool = False, include_pool: bool = True,
                   router: bool = True) -> dict:
    """Build the Claude Code settings.json hook configuration.

    The output cap and the compaction handback are always there. The router and what feeds it
    are there when `router` is true.
    """
    def run(module, **extra):
        return {"type": "command", "command": build_hook_command(module, python_cmd), **extra}

    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [run("output_cap")]}],
        # Only writes a log line, so nobody has to wait for it.
        "PostToolUse": [{"matcher": "Bash", "hooks": [run("output_cap", **{"async": True})]}],
        "SessionStart": [{"hooks": [run("session_state")]}],
        "PreCompact": [{"hooks": [run("session_state")]}],
        "Stop": [{"hooks": [run("session_state")]}],
    }
    if not router:
        return {"hooks": hooks}
    hooks["UserPromptSubmit"] = [{"hooks": [run("context_router")]}]
    hooks["SessionStart"][0]["hooks"].append(run("session_init"))
    hooks["Stop"][0]["hooks"].append(run("telemetry_record"))

    # Add pool scripts if they exist (they're not part of attnroute package)
    if include_pool:
        pool_auto = SCRIPTS_DIR / "pool-auto-update.py"
        pool_loader = SCRIPTS_DIR / "pool-loader.py"
        pool_extractor = SCRIPTS_DIR / "pool-extractor.py"

        if pool_auto.exists():
            hooks["UserPromptSubmit"][0]["hooks"].append({
                "type": "command",
                "command": f'{python_cmd} "{str(pool_auto).replace(chr(92), "/")}"'
            })
        if pool_loader.exists():
            hooks["SessionStart"][0]["hooks"].append({
                "type": "command",
                "command": f'{python_cmd} "{str(pool_loader).replace(chr(92), "/")}"'
            })
        if pool_extractor.exists():
            hooks["Stop"][0]["hooks"].insert(0, {
                "type": "command",
                "command": f'{python_cmd} "{str(pool_extractor).replace(chr(92), "/")}"'
            })

    return {"hooks": hooks}


def generate_keywords_template(project_path: Path) -> dict:
    """
    Generate a starter keywords.json from project structure.

    Scans .md files in .claude/ and extracts keywords from:
    - Filename (split on - and _)
    - Parent directory name
    - Markdown headings (## and ###) from file content
    - Project README.md top-level headings
    """
    claude_dir = project_path / ".claude"
    template = {"keywords": {}, "co_activation": {}, "pinned": []}

    # Find all .md files in .claude/
    md_files = list(claude_dir.rglob("*.md"))
    all_file_keys = []

    for md_file in md_files:
        rel = str(md_file.relative_to(claude_dir)).replace("\\", "/")
        if rel == "CLAUDE.md":
            continue
        all_file_keys.append(rel)

        # Extract keywords from filename and directory
        stem = md_file.stem.lower().replace("-", " ").replace("_", " ")
        parts = [p for p in stem.split() if len(p) > 2]

        # Add directory name as keyword too
        if md_file.parent != claude_dir:
            dir_name = md_file.parent.name.lower()
            parts.append(dir_name)

        # Extract keywords from markdown headings inside the file
        try:
            content = md_file.read_text(encoding="utf-8", errors="replace")
            for line in content.split("\n"):
                line = line.strip()
                if line.startswith("#"):
                    # Strip leading # symbols and whitespace
                    heading_text = line.lstrip("#").strip().lower()
                    # Split heading into keyword candidates
                    words = heading_text.replace("-", " ").replace("_", " ").split()
                    for w in words:
                        if len(w) > 3 and w not in parts:
                            parts.append(w)
        except Exception:
            pass

        # Deduplicate while preserving order
        seen = set()
        unique_parts = []
        for p in parts:
            if p not in seen:
                seen.add(p)
                unique_parts.append(p)

        template["keywords"][rel] = unique_parts

    # Auto-generate co-activation: files in the same directory are related
    dirs = {}
    for rel in all_file_keys:
        parent = str(Path(rel).parent)
        if parent != ".":
            dirs.setdefault(parent, []).append(rel)
    for dir_name, files in dirs.items():
        if len(files) > 1:
            for f in files:
                others = [o for o in files if o != f]
                if others:
                    template["co_activation"][f] = others

    # Find pinned candidates (architecture/overview files)
    for md_file in md_files:
        rel = str(md_file.relative_to(claude_dir)).replace("\\", "/")
        name_lower = md_file.stem.lower()
        if any(k in name_lower for k in ["architecture", "overview", "network", "readme"]):
            template["pinned"].append(rel)

    return template


def main(target: str = "auto", project_local: bool = False, router: bool | None = None) -> int:
    """Install the hooks. -> exit code

    Args:
        target: "auto" (whatever is installed), "claude", "agy", or "all".
        project_local: Write Antigravity hooks to `.agents/hooks.json` in the current directory.
        router: Also install the context router. None keeps whatever is there now, so upgrading
            does not add it and does not take it away.
    """
    from attnroute import levers
    runtimes = detect_runtimes()
    install_claude = target in ("claude", "all") or (
        target == "auto" and (runtimes["claude"] or not runtimes["agy"]))
    install_agy = target in ("agy", "all") or (target == "auto" and runtimes["agy"])
    python_cmd = hook_python(detect_python_command() if not sys.executable else "python3")

    agy_target = (Path.cwd() / ".agents" / "hooks.json") if project_local else AGY_HOOKS_FILE
    # Both files are read before either is written, so a broken one stops all of it.
    settings = read_settings(SETTINGS_FILE) if install_claude else {}
    agy_now = read_settings(agy_target) if install_agy else {}
    agy_entry = agy_now.get("attnroute")
    agy_router = router if router is not None else (isinstance(agy_entry, dict)
                                                    and "PreInvocation" in agy_entry)

    print(f"\nattnroute {VERSION}\n")
    if install_claude:
        existing = settings.get("hooks", {})
        installed = {own_module(h) for groups in existing.values() if isinstance(groups, list)
                     for g in groups if isinstance(g, dict) for h in g.get("hooks") or []}
        if router is None:
            router = "context_router" in installed
        new = build_settings(python_cmd, include_pool=False, router=router)["hooks"]
        replaced = {own_module(h) for groups in new.values() for g in groups for h in g["hooks"]}
        if not router:
            replaced |= {"context_router", "session_init", "telemetry_record"}
        settings["hooks"] = merge_hooks(strip_own_hooks(existing, replaced), new)
        write_settings(SETTINGS_FILE, settings)
        TELEMETRY_DIR.mkdir(parents=True, exist_ok=True)
        print(f"  Claude Code   {SETTINGS_FILE}")
        print("    + output cap       long command output is shortened, the full text is kept")
        print("    + handback         decisions you note survive a compaction")
        if install_skill():
            print('    + skill            ask Claude: "show me my usage"')
        if router:
            print("    + context router   suggests files on every prompt")

    if install_agy:
        print(f"  Antigravity   {install_agy_hooks(python_cmd, agy_target, agy_router)}")

    # A lever somebody set, on or off, is a decision. Only an absent one is ours to fill in.
    if levers.resolve("cap_act")["source"] == "default":
        levers.set_lever("cap_act", True)
    if router:
        maybe_build_search_index()

    print("""
  Starts with your next session.

    Ask Claude            "show me my usage"
    attnroute ui          the same dashboard, by hand
    attnroute spend       the numbers in the terminal
    attnroute uninstall   take the hooks out again
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
