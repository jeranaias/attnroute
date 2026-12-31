#!/usr/bin/env python3
"""
attnroute CLI - Unified command-line interface

Usage:
    attnroute init [--global]     Initialize attnroute for current project
    attnroute status              Show current status and configuration
    attnroute report [--days N]   Show efficiency report
    attnroute diagnostic [path]   Generate diagnostic report for bug reports
    attnroute benchmark           Run performance benchmarks
    attnroute compress stats      Show compression statistics
    attnroute graph stats         Show dependency graph statistics
    attnroute history [--last N]  Show attention history
    attnroute version             Show version information
"""

import argparse
import os
import sys
from pathlib import Path


def cmd_init(args):
    """Initialize attnroute for Claude Code and/or Antigravity."""
    from attnroute.installer import SettingsUnreadable
    from attnroute.installer import main as installer_main
    try:
        return installer_main(target=args.target, project_local=args.project_local,
                              router=args.router)
    except SettingsUnreadable as exc:
        print(f"[attnroute] {exc}", file=sys.stderr)
        return 1


def cmd_uninstall(args):
    """Take the hooks out again."""
    from attnroute.installer import SettingsUnreadable, uninstall
    try:
        return uninstall()
    except SettingsUnreadable as exc:
        print(f"[attnroute] {exc}", file=sys.stderr)
        return 1


def cmd_spend(args):
    """Where the money goes."""
    from attnroute import spend
    result = spend.analyse(days=args.days)
    if args.json:
        import json
        print(json.dumps(result, indent=2))
    else:
        print(spend.render(result))


def cmd_ui(args):
    """The local dashboard."""
    from attnroute import ui
    if args.background:
        address = ui.background(open_browser=not args.no_open)
        print(f"attnroute dashboard: {address}" if address
              else f"The dashboard did not start. The reason may be in {ui.log_file()}")
        return 0 if address else 1
    return ui.serve(port=args.port, open_browser=not args.no_open, idle=args.idle)


def cmd_mcp(args):
    """MCP server on stdio."""
    from attnroute.mcp_server import main as mcp_main
    return mcp_main()


def cmd_status(args):
    """Show current status and configuration."""

    print("attnroute Status")
    print("=" * 50)

    # ── EVERY CAPABILITY WITH ITS STATE, INCLUDING THE ABSENT ONES ─────────────────────
    #
    # This block used to append only the features that WERE importable and print the list.
    # A degraded install therefore printed a SHORTER list and read as complete: nothing said
    # that outlining had fallen back to regex, or that semantic search was not installed.
    #
    # An absence that is not stated reads as "nothing to report", which is how a disabled
    # capability goes unnoticed. So each row is printed either way, and an absent row carries
    # the reason -- "off" without a reason is not actionable.
    capabilities = []

    def _probe(label, importer):
        """(label, ok, detail) -- never raises, so one missing extra cannot hide the rest."""
        try:
            ok, detail = importer()
        except Exception as exc:          # ImportError, and anything a broken extra raises
            ok, detail = False, f"could not be probed: {exc}"
        capabilities.append((label, ok, detail))

    def _bm25():
        from attnroute.indexer import BM25_AVAILABLE
        return BM25_AVAILABLE, "bm25s" if BM25_AVAILABLE else "bm25s is not installed (extra: search)"

    def _semantic():
        from attnroute.indexer import MODEL2VEC_AVAILABLE
        return (MODEL2VEC_AVAILABLE,
                "model2vec" if MODEL2VEC_AVAILABLE else "model2vec is not installed (extra: search)")

    def _graph():
        # ⚠ graph_retriever.TREE_SITTER_AVAILABLE IS MISNAMED: it is set by importing
        #   `get_parser` from tree_sitter_languages -- the LANGUAGE PACK, not tree_sitter
        #   itself. So a reader who sees it False concludes tree-sitter is missing when
        #   tree-sitter may be installed and working. The two causes are reported apart here
        #   rather than as one sentence, because they have different remedies: networkx
        #   installs anywhere, and the language pack publishes no wheel past cp312.
        from attnroute.graph_retriever import (
            GRAPH_AVAILABLE,
            NETWORKX_AVAILABLE,
            TREE_SITTER_AVAILABLE as LANGUAGE_PACK_AVAILABLE,
        )
        if GRAPH_AVAILABLE:
            return True, "networkx + tree_sitter_languages"
        why = []
        if not NETWORKX_AVAILABLE:
            why.append("networkx is not installed (extra: graph)")
        if not LANGUAGE_PACK_AVAILABLE:
            why.append("tree_sitter_languages is not importable -- it publishes no wheel for "
                       "this Python, and it is the same package the outliner needs")
        if not why:
            why.append("both dependencies import but the repo mapper did not load")
        return False, "; ".join(why)

    def _compression():
        from attnroute.compressor import ANTHROPIC_AVAILABLE
        return (ANTHROPIC_AVAILABLE,
                "anthropic" if ANTHROPIC_AVAILABLE else "anthropic is not installed (extra: compression)")

    def _learning():
        from attnroute.learner import Learner  # noqa: F401
        return True, "learner importable"

    def _outline():
        from attnroute.outliner import OUTLINE_BACKEND_TREE_SITTER, outline_backend
        backend, reason = outline_backend()
        return backend == OUTLINE_BACKEND_TREE_SITTER, f"{backend} -- {reason}"

    _probe("BM25 search", _bm25)
    _probe("Semantic search", _semantic)
    _probe("Graph retrieval", _graph)
    _probe("Memory compression", _compression)
    _probe("Learning engine", _learning)
    _probe("Source outlining", _outline)

    print("Capabilities:")
    for label, ok, detail in capabilities:
        print(f"  {'OK      ' if ok else 'DEGRADED'}  {label}: {detail}")

    missing = [label for label, ok, _ in capabilities if not ok]
    if missing:
        print(f"  {len(missing)} of {len(capabilities)} capabilities are not at full function: "
              f"{', '.join(missing)}")

    # ── WHICH attnroute WOULD A BARE COMMAND REACH? ────────────────────────────────────
    #
    # On the shared machine, `attnroute` on PATH was an older install with no `note`
    # subcommand, so a session that followed the Stop-hook nudge got an error and concluded
    # the feature did not exist. The nudge now names an absolute path, and this says out
    # loud when the two differ -- which is the thing nobody would otherwise think to check.
    print("Executables:")
    try:
        import shutil

        from attnroute.session_state import note_command

        mine = note_command()
        on_path = shutil.which("attnroute")
        print(f"  this install: {mine['command']}  ({mine['why']})")
        print(f"  on PATH:      {on_path or 'nothing called attnroute is on PATH'}")
        if on_path:
            same = Path(on_path).resolve() == Path(
                mine["command"].strip('"').split('" -m')[0].strip('"')).resolve()
            if not same:
                print("  MISMATCH: a bare `attnroute` runs a DIFFERENT install from the one "
                      "this session's hooks use. Use the absolute path above, or reinstall "
                      "so they agree.")
    except Exception as exc:          # noqa: BLE001 - a diagnostic must not fail the command
        print(f"  could not be determined: {exc!r}")

    # Check for keywords.json
    keywords_paths = [
        Path(".claude/keywords.json"),
        Path.home() / ".claude" / "keywords.json",
    ]

    keywords_found = None
    for kp in keywords_paths:
        if kp.exists():
            keywords_found = kp
            break

    if keywords_found:
        print(f"Keywords: {keywords_found}")
        import json
        try:
            data = json.loads(keywords_found.read_text(encoding='utf-8'))
            num_files = len(data.get("keywords", {}))
            num_pinned = len(data.get("pinned", []))
            print(f"  Files: {num_files}, Pinned: {num_pinned}")
        except Exception:
            pass
    else:
        print("Keywords: Not found (run 'attnroute init' to create)")

    # Check telemetry
    telemetry_dir = Path.home() / ".claude" / "telemetry"
    if telemetry_dir.exists():
        turns_file = telemetry_dir / "turns.jsonl"
        if turns_file.exists():
            content = turns_file.read_text(encoding="utf-8", errors="replace").strip()
            lines = [line for line in content.split("\n") if line] if content else []
            print(f"Telemetry: {len(lines)} turns recorded")
        else:
            print("Telemetry: No turns recorded yet")
    else:
        print("Telemetry: Not initialized")


def cmd_report(args):
    """Show efficiency report."""
    from attnroute.telemetry_report import main as report_main
    # Pass days as sys.argv
    original_argv = sys.argv
    sys.argv = ["attnroute-report"]
    if args.days:
        sys.argv.extend(["--days", str(args.days)])
    try:
        report_main()
    finally:
        sys.argv = original_argv


def cmd_savings(args):
    """Measured saving from transcript usage, plus quality and the levers' own estimates."""
    from attnroute import savings
    res = savings.analyse(project_filter=args.project)
    if args.json:
        import json as _json
        print(_json.dumps(res, default=str, indent=2))
    else:
        print(savings.render(res))


def cmd_benchmark(args):
    """Run performance benchmarks."""
    try:
        from benchmarks.runner import main as benchmark_main
        benchmark_main(
            scenario=args.scenario,
            output_file=args.output
        )
    except ImportError as e:
        print(f"Benchmark module not available: {e}")
        sys.exit(1)


def cmd_compress(args):
    """Memory compression commands."""
    try:
        from attnroute.compressor import main as compressor_main
    except ImportError as e:
        print(f"Memory compression not available: {e}", file=sys.stderr)
        print("Install compression dependencies: pip install attnroute[compression]", file=sys.stderr)
        sys.exit(1)

    original_argv = sys.argv
    sys.argv = ["attnroute-compress", args.subcommand]
    if hasattr(args, 'query') and args.query:
        sys.argv.append(args.query)
    try:
        compressor_main()
    finally:
        sys.argv = original_argv


def cmd_graph(args):
    """Dependency graph commands."""
    try:
        from attnroute.graph_retriever import main as graph_main
    except ImportError as e:
        print(f"Graph retriever not available: {e}", file=sys.stderr)
        print("Install graph dependencies: pip install attnroute[graph]", file=sys.stderr)
        sys.exit(1)

    original_argv = sys.argv
    sys.argv = ["attnroute-graph", args.subcommand]
    if hasattr(args, 'query') and args.query:
        sys.argv.append(args.query)
    if hasattr(args, 'path') and args.path:
        sys.argv.extend(["--path", args.path])
    if hasattr(args, 'tokens') and args.tokens:
        sys.argv.extend(["--tokens", str(args.tokens)])
    try:
        graph_main()
    finally:
        sys.argv = original_argv


def cmd_history(args):
    """Show attention history."""
    from attnroute.history import main as history_main
    original_argv = sys.argv
    sys.argv = ["attnroute-history"]
    if args.last:
        sys.argv.extend(["--last", str(args.last)])
    try:
        history_main()
    finally:
        sys.argv = original_argv


def cmd_diagnostic(args):
    """Generate a diagnostic report for bug reports."""
    import json
    from pathlib import Path

    from attnroute.diagnostic import format_report_text, generate_report

    repo_path = Path(args.path).resolve() if args.path else Path.cwd()

    print(f"Generating diagnostic report for: {repo_path.name}")
    print("Collecting system info...")

    report = generate_report(repo_path, run_bench=not args.no_benchmark)

    if args.json:
        output = json.dumps(report, indent=2)
        default_filename = "attnroute_diagnostic.json"
    else:
        output = format_report_text(report)
        default_filename = "attnroute_diagnostic.txt"

    if args.print_only:
        print()
        print(output)
    else:
        output_path = Path(args.output) if args.output else Path(default_filename)
        output_path.write_text(output, encoding="utf-8")
        print(f"\nReport saved to: {output_path}")
        print("Include this file when reporting issues at:")
        print("https://github.com/jeranaias/attnroute/issues")


def cmd_version(args):
    """Show version information."""
    try:
        from attnroute import __version__
        print(f"attnroute version {__version__}")
    except ImportError:
        print("attnroute version (unknown - import failed)")

    # Show feature availability
    print("\nFeature availability:")

    checks = [
        ("bm25s", "BM25 Search", "pip install attnroute[search]"),
        ("model2vec", "Semantic Search", "pip install attnroute[search]"),
        ("networkx", "Graph Retrieval", "pip install attnroute[graph]"),
        ("tree_sitter_languages", "AST Parsing", "pip install attnroute[graph]"),
        ("anthropic", "Memory Compression", "pip install attnroute[compression]"),
    ]

    for module, name, install_hint in checks:
        try:
            __import__(module)
            print(f"  {name}: Available")
        except ImportError:
            print(f"  {name}: Not installed ({install_hint})")


def cmd_plugins(args):
    """Manage plugins."""
    try:
        from attnroute.plugins import (
            disable_plugin,
            discover_plugins,
            enable_plugin,
            get_plugin,
            get_plugins,
        )
    except ImportError:
        print("Error: Plugin system not available. Ensure attnroute is installed correctly.")
        return

    discover_plugins()

    if args.subcommand == "list":
        plugins = get_plugins()
        print("Installed plugins:")
        for p in plugins:
            status = "enabled" if p.is_enabled() else "disabled"
            print(f"  {p.name} v{p.version} - {p.description} [{status}]")
        if not plugins:
            print("  (none)")
    elif args.subcommand == "enable":
        if not hasattr(args, 'name') or not args.name:
            print("Error: Plugin name required. Usage: attnroute plugins enable <name>")
            return
        enable_plugin(args.name)
        print(f"Enabled: {args.name}")
    elif args.subcommand == "disable":
        if not hasattr(args, 'name') or not args.name:
            print("Error: Plugin name required. Usage: attnroute plugins disable <name>")
            return
        disable_plugin(args.name)
        print(f"Disabled: {args.name}")
    elif args.subcommand == "status":
        if not hasattr(args, 'name') or not args.name:
            print("Error: Plugin name required. Usage: attnroute plugins status <name>")
            return
        plugin = get_plugin(args.name)
        if plugin and hasattr(plugin, 'get_session_summary'):
            summary = plugin.get_session_summary()
            print(f"{plugin.name} status:")
            for k, v in summary.items():
                print(f"  {k}: {v}")
        else:
            print(f"Plugin not found or no status available: {args.name}")
    else:
        print("Usage: attnroute plugins [list|enable|disable|status] [name]")


def cmd_ingest(args):
    """Bootstrap learner from Claude Code conversation history."""
    from attnroute.ingest import ingest_transcripts
    from attnroute.learner import Learner

    print("Ingesting Claude Code transcripts...")
    state = ingest_transcripts(project_filter=getattr(args, 'project', None))

    if state["meta"]["turns_learned"] == 0:
        print("No transcript data found in ~/.claude/projects/")
        return

    learner = Learner()
    learner.merge_ingested_state(state)

    turns = state["meta"]["turns_learned"]
    files = len(state.get("coactivation_learned", {}))
    affinities = len(state.get("prompt_file_affinity", {}))
    print(f"Ingested {turns} turns across {files} files")
    print(f"  Co-activation patterns: {files}")
    print(f"  Prompt-file associations: {affinities} keywords")
    print(f"  Learner maturity: {learner.maturity}")


def cmd_validate(args):
    """Validate attnroute installation and configuration."""
    import json
    from pathlib import Path

    errors = []
    warnings = []

    print("Validating attnroute installation...")
    print()

    # Check settings.json exists and has hooks
    settings_file = Path.home() / ".claude" / "settings.json"
    if not settings_file.exists():
        errors.append(f"settings.json not found: {settings_file}")
    else:
        try:
            data = json.loads(settings_file.read_text(encoding='utf-8'))
            hooks = data.get("hooks", {})
            if not hooks:
                warnings.append("No hooks registered in settings.json")
            else:
                # Check for attnroute hooks
                attnroute_hooks = 0
                for event, groups in hooks.items():
                    for g in groups:
                        for h in g.get("hooks", []):
                            cmd = h.get("command", "") if isinstance(h, dict) else h
                            if "attnroute" in cmd:
                                attnroute_hooks += 1
                if attnroute_hooks == 0:
                    errors.append("No attnroute hooks found in settings.json")
                else:
                    print(f"  Found {attnroute_hooks} attnroute hook(s)")
        except json.JSONDecodeError:
            errors.append("settings.json is invalid JSON")

    # Check telemetry directory
    telemetry_dir = Path.home() / ".claude" / "telemetry"
    if not telemetry_dir.exists():
        warnings.append(f"Telemetry directory missing: {telemetry_dir}")
    else:
        print(f"  Telemetry directory exists: {telemetry_dir}")

    # Report results
    print()
    if errors:
        print("ERRORS:")
        for e in errors:
            print(f"  x {e}")
    if warnings:
        print("WARNINGS:")
        for w in warnings:
            print(f"  ! {w}")
    if not errors and not warnings:
        print("Installation valid")

    return 1 if errors else 0


def cmd_note(args):
    """Record, correct or delete something this session decided."""
    from attnroute.session_state import (
        KINDS,
        add_note,
        amend_note,
        check_promotion,
        load,
        project_key,
        remove_note,
        save,
        session_from_env,
    )

    session = args.session
    if not session:
        found = session_from_env()
        session = found["session"]
    folder = None
    if not session:                    # an ordinary terminal: the note belongs to this folder
        session, folder = project_key(args.repo or ".")
    state = load(session)
    if args.kind not in KINDS:
        print(f"[attnroute] kind must be one of: {', '.join(KINDS)}", file=sys.stderr)
        return 1
    text = args.text
    if not text or not text.strip():
        # The positional carries a note for `add` and an id for rm/amend, so the complaint
        # has to name the right thing.
        print("[attnroute] " + ("rm and amend need a note id (an unambiguous prefix will "
                                "do); `attnroute state show` lists them"
                                if args.subcommand in ("rm", "amend")
                                else "refusing to record an empty note"), file=sys.stderr)
        return 1

    if args.subcommand == "rm":
        # `text` carries the id for rm and amend: one positional, three subcommands.
        done = remove_note(state, text)
        if not done["removed"]:
            print(f"[attnroute] {done['why']}", file=sys.stderr)
            return 1
        save(session, state)
        gone = done["removed"]
        print(f"[attnroute] deleted {gone['kind']} {gone['id']}: {gone['text'][:60]}",
              file=sys.stderr)
        return 0

    if args.subcommand == "amend":
        if not args.text_new or not args.text_new.strip():
            print("[attnroute] amend needs the corrected text as a second argument",
                  file=sys.stderr)
            return 1
        done = amend_note(state, text, args.text_new,
                          kind=args.kind if args.kind != "note" else None,
                          promoted_to=args.promoted_to)
        if not done["note"]:
            print(f"[attnroute] {done['why']}", file=sys.stderr)
            return 1
        save(session, state)
        note, old = done["note"], done["superseded"]
        promotion = check_promotion(note, args.repo or ".")
        print(f"[attnroute] {note['id']} supersedes {old['id']}; the original is kept and "
              f"is no longer handed back. {promotion['state']} ({promotion['why']})",
              file=sys.stderr)
        return 1 if promotion["state"] == "CLAIMED" else 0

    note = add_note(state, text, kind=args.kind, promoted_to=args.promoted_to,
                    source=args.source)
    save(session, state)
    if folder is not None and not args.promoted_to:
        print(f"[attnroute] saved {note['kind']} {note['id']} for {folder}. New sessions there "
              "will see it.", file=sys.stderr)
        return 0

    promotion = check_promotion(note, args.repo or ".")
    print(f"[attnroute] recorded {note['kind']} {note['id']}: {promotion['state']} "
          f"({promotion['why']})", file=sys.stderr)
    if promotion["state"] == "UNPROMOTED":
        # Said once, where the operator is looking, rather than left to be discovered when a
        # ruling goes missing after a restart.
        print("[attnroute] to make it outlive this session, re-run with "
              "--promoted-to <repo path>, or `attnroute board set --team <T> --file -`",
              file=sys.stderr)
    # ⚠ An unsupported claim is reported as a FAILURE of the command, not a detail in
    #   passing. "promoted_to: docs/x.md" when docs/x.md says nothing about this note is
    #   worse than no claim at all, because every listing afterwards reads it as filed.
    return 1 if promotion["state"] == "CLAIMED" else 0


def cmd_state(args):
    """Show what would be handed to the next context window."""
    import json as _json

    from attnroute.session_state import (
        TOKEN_BUDGET,
        check_promotion,
        handback,
        ledger_summary,
        load,
        session_from_env,
    )

    session = args.session
    if not session:
        found = session_from_env()
        if not found["session"]:
            print(f"[attnroute] {found['why']}", file=sys.stderr)
            return 1
        session = found["session"]
    state = load(session)
    repo = args.repo or "."

    if args.subcommand == "handback":
        built = handback(state, {}, repo=repo)
        if args.json:
            print(_json.dumps(built, indent=2))
            return 0
        print(built["text"])
        print(f"[attnroute] {built['tokens']} of {TOKEN_BUDGET} tokens, "
              f"{built['dropped']} item(s) dropped", file=sys.stderr)
        return 0

    # ⚠⚠ THE LEDGER PRINTS BEFORE THE NOTES CHECK BELOW, WHICH EXITS 1 ON AN EMPTY
    #    LIST. A session that compacted eight times and wrote no notes is precisely the one worth
    #    asking about, and putting the measurement after that early return would have hidden it
    #    from every session that most needed to see it.
    #
    # ⚠ AND IT PRINTS THE DENOMINATOR, NOT JUST A PERCENTAGE. A row covering five calls
    #   and a row covering forty are not the same evidence, and a bare "40%" does not say which it
    #   is -- a quantity without the condition it was measured under.
    measured = ledger_summary(state)
    if measured["rows"]:
        windows = "  ".join(f"w{r.get('window', '?')} {r['repeats']}/{r['of']}"
                            for r in (state.get("ledger") or [])[-6:])
        rising = "RISING: " if measured["rising"] else ""
        fleet = 100 * measured["fleet_baseline"]
        print(f"[attnroute] re-derivation after a compaction, "
              f"{measured['rows']} window(s): {windows}", file=sys.stderr)
        print(f"[attnroute] {rising}{measured['why']} (fleet at a 1,000,000 window: "
              f"{fleet:.0f}% -- the weaker comparison)", file=sys.stderr)
        print("[attnroute] a repeat is a call this session had already made before the "
              "boundary; re-reading a file you are editing counts, so this is a TREND and "
              "not a waste count", file=sys.stderr)

    # `show` lists EVERYTHING, which is what the handback's drop notice points people to.
    notes = state.get("notes") or []
    if not notes:
        print(f"[attnroute] no notes recorded for session {session}", file=sys.stderr)
        return 1
    counts = {}
    for note in notes:
        promotion = check_promotion(note, repo)
        key = "SUPERSEDED" if note.get("superseded_by") else promotion["state"]
        counts[key] = counts.get(key, 0) + 1
        # WARNING: THE ID HAS TO BE HERE. `note rm` and `note amend` take an id, and this
        #   listing was the only place to find one -- and it printed everything about a note
        #   except its id, so both commands were unusable by anyone who had not kept the
        #   output of `note add`. Same mistake as a notice that names an escape hatch it
        #   does not provide.
        marker = "  SUPERSEDED by " + note["superseded_by"] if note.get("superseded_by") else ""
        print(f"{note['id']:<16} {promotion['state']:<11} {note['kind']:<12} "
              f"{note['at']}  {note['text']}{marker}")
        if promotion["state"] == "CLAIMED":
            print(f"{'':<16} ^ {promotion['why']}")
    print("[attnroute] " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())),
          file=sys.stderr)
    return 0


def cmd_lever(args):
    """Turn a lever on or off for every session on this machine, running ones included.

    The whole point is that it needs NO RESTART. `acting()` always read its switch per decision,
    but an environment variable reaches only sessions started after it was set -- so turning a
    lever on for a fleet meant restarting the fleet. This writes a file the hook child reads
    itself, which lands on the next hook event of every live session.
    """
    from attnroute.levers import LEVERS, levers_path, resolve, set_lever

    if args.subcommand == "show":
        print(f"file: {levers_path()}")
        for name in sorted(LEVERS):
            r = resolve(name)
            state = "ON" if r["on"] else "off"
            tail = "  -- " + r["why"] if r["why"] else ""
            print(f"  {name:<12} {state:<3}  ({r['source']}){tail}")
        return 0

    if not args.name or args.name not in LEVERS:
        print("name a lever: " + ", ".join(sorted(LEVERS)))
        return 1
    if args.value is None:
        print("say on or off")
        return 1
    on = str(args.value).strip().lower() in ("1", "true", "yes", "on")
    out = set_lever(args.name, on)
    print(f"[attnroute] {args.name} = {'ON' if on else 'off'} in {out['path']}")
    if out["lost"]:
        # Reported rather than hidden: the rollback is allowed to proceed over a corrupt file,
        # and what it cost has to be said out loud.
        print("[attnroute] WARNING: the previous file was unreadable; "
              + ", ".join(out["lost"]) + " returned to default")

    # ⚠ THE EFFECTIVE VALUE, NOT THE ONE JUST WRITTEN. An inherited environment variable
    #   overrules the file, so a session could read the opposite of what this command reports
    #   having done -- which is precisely the silent disagreement this print exists to catch.
    eff = resolve(args.name)
    if eff["on"] != on:
        print(f"[attnroute] BUT IT IS {'ON' if eff['on'] else 'off'} HERE: {eff['why']}")
    print(f"[attnroute] effective: {'ON' if eff['on'] else 'off'} ({eff['source']}). "
          "Live sessions pick this up on their next hook event.")
    return 0


def cmd_team(args):
    """Say which team this session is, or show what attnroute currently thinks.

    ⚠⚠ WHY A COMMAND AND NOT A CONFIG FILE. On the shared machine every team session starts in
      the same home directory and `cd`s into its worktree per command, so the cwd mapping --
      128 prefixes, every one of them a real directory -- matched NONE of the twenty live
      sessions. An environment variable is still the better vehicle at launch time, but it
      needs a restart, and these sessions were already running with two gigabytes of
      transcript between them.
    """
    from attnroute.session_state import load, save, session_from_env, set_team
    from attnroute.team import current as team_current

    session = args.session
    if not session:
        found = session_from_env()
        if not found["session"]:
            print(f"[attnroute] {found['why']}", file=sys.stderr)
            return 1
        session = found["session"]

    if args.subcommand == "show":
        found = team_current(session_id=session)
        print(found["team"] if found["team"] else "(no team)")
        print(f"[attnroute] source: {found['source']}"
              + (f" -- {found['why']}" if found["why"] else ""), file=sys.stderr)
        return 0 if found["team"] else 1

    if not args.name:
        print("[attnroute] `team set` needs a team name, e.g. T4", file=sys.stderr)
        return 1
    state = load(session)
    out = set_team(state, args.name)
    if out["team"] != " ".join(str(args.name).split()):
        print(f"[attnroute] {out['why']}", file=sys.stderr)
        return 1
    save(session, state)
    # ⚠ ECHOED BACK THROUGH THE RESOLVER, not from the write, so what is printed is what
    #   telemetry will actually record -- including the case where ATTNROUTE_TEAM overrules it
    #   and the operator would otherwise believe this command had taken effect.
    found = team_current(session_id=session)
    # The SESSION ID is printed, not just the team. `session_from_env` takes the first of
    # CLAUDE_CODE_SESSION_ID and CLAUDE_SESSION_ID that is set, so setting the second one by
    # hand while the first is exported writes the label to a DIFFERENT session -- which is
    # how the author labelled the architect seat T4 while testing this command. A write that
    # names its target makes that visible in the moment instead of in a report.
    print(f"[attnroute] session {session}: this session is {out['team']}"
          + (f" ({out['why']})" if out["why"] else ""), file=sys.stderr)
    if found["team"] != out["team"]:
        print(f"[attnroute] NOTE telemetry will record {found['team']!r} instead, from "
              f"{found['source']}", file=sys.stderr)
    return 0


def cmd_board(args):
    """Read or publish a row on the shared team board.

    WRITING IS A COMMAND AND NOT A HOOK, on purpose. A write pushes, and a hook may not
    touch the network: see attnroute/no_egress.py for what happened the last time one did.
    Reading is the opposite -- the SessionStart hook reads the local `origin/board` ref and
    never fetches, so a row carries its own age instead of pretending to be current.
    """
    import json as _json

    from attnroute.board import BoardError, read, write, writers

    repo = args.repo or "."
    try:
        if args.subcommand == "get":
            row = read(args.team, repo=repo)
            if args.json:
                print(_json.dumps(row, indent=2))
                return 0
            if not row["text"]:
                print(f"[attnroute] no row: {row['why']}", file=sys.stderr)
                return 1
            age = "" if row["age_hours"] is None else f" ({row['age_hours']:.1f}h old)"
            flag = "  STALE: " + row["why"] if row["stale"] else ""
            print(f"# {args.team}{age}{flag}", file=sys.stderr)
            print(row["text"], end="")
            return 0

        if args.subcommand == "list":
            names = writers(repo=repo)
            if not names:
                print("[attnroute] no board rows in this clone", file=sys.stderr)
                return 1
            for name in names:
                row = read(name.replace(".md", ""), repo=repo)
                mark = "STALE" if row["stale"] else "ok   "
                age = "?" if row["age_hours"] is None else f"{row['age_hours']:.1f}h"
                print(f"{mark}  {name:<12} {age:>8}  {len(row['text']):>6} chars")
            return 0

        if args.subcommand == "set":
            if args.file in (None, "-"):
                text = sys.stdin.read()
            else:
                text = Path(args.file).read_text(encoding="utf-8")
            if not text.strip():
                print("[attnroute] refusing to write an empty row", file=sys.stderr)
                return 1
            result = write(args.team, text, repo=repo, message=args.message)
            where = "created the board branch" if result["created_branch"] else "updated"
            print(f"[attnroute] {where}: {result['path']} at {result['commit'][:12]} "
                  f"(attempt {result['attempts']})", file=sys.stderr)
            return 0
    except BoardError as exc:
        print(f"[attnroute] board: {exc}", file=sys.stderr)
        return 1
    return 1


def cmd_warmup(args):
    """Hard warmup: analyze project for instant context routing."""
    from attnroute.warmup import analyze_warmup, apply_warmup_to_state, build_warmup_state

    project = args.project or os.getcwd()

    if args.analyze:
        analysis = analyze_warmup(project)
        print()
        print("=" * 60)
        print("HARD WARMUP ANALYSIS")
        print("=" * 60)
        print()
        for signal_name, info in analysis.get("signals", {}).items():
            print(f"  {signal_name}:")
            if "top_5" in info:
                for path, score in info["top_5"]:
                    print(f"    {score:.3f}  {path}")
            elif "paths" in info:
                for p in info["paths"][:5]:
                    print(f"    {p}")
            elif "most_imported" in info:
                for path, count in info["most_imported"]:
                    print(f"    {count:>3}x  {path}")
            print(f"    ({info.get('files', info.get('files_with_imports', 0))} files)")
            print()

        result = analysis.get("result", {})
        print(f"  Combined: {result.get('hot_count', 0)} HOT, "
              f"{result.get('warm_count', 0)} WARM, "
              f"{result.get('total_files', 0)} total "
              f"({result.get('warmup_ms', 0):.0f}ms)")
        print()
        print("  Top HOT files:")
        for path, score in result.get("hot_files", [])[:5]:
            print(f"    {score:.3f}  {path}")
        print()
        print("  Top WARM files:")
        for path, score in result.get("warm_files", [])[:5]:
            print(f"    {score:.3f}  {path}")
    elif args.apply:
        apply_warmup_to_state(project)
    else:
        # Default: show warmup state
        build_warmup_state(project, verbose=True)


def cmd_train(args):
    """Train neural file predictor from session history."""
    if args.v2:
        print("FileGRUv2 (feature-based) training is experimental.")
        print("Use --data-dir to provide external training data (GH Archive / local git repos).")
        if args.data_dir:
            from attnroute.data.gh_archive_etl import extract_from_repos_dir
            samples = extract_from_repos_dir(args.data_dir, max_commits_per_repo=500)
            print(f"Extracted {len(samples)} samples from {args.data_dir}")
        else:
            print("No --data-dir provided. Use `attnroute data extract` to gather training data first.")
        return 0

    from attnroute.neural_predictor import (
        benchmark_neural,
        save_neural_model,
        train_model,
    )

    model, vocab, metrics = train_model(
        max_sessions=args.sessions,
        epochs=args.epochs,
    )
    if model is not None:
        save_neural_model(model, vocab)
        benchmark_neural(model, vocab)
    else:
        print("Training failed — not enough data.")
        return 1


def _utf8_console() -> None:
    """WARNING: A PRINTED CHARACTER MUST NOT BE ABLE TO KILL A COMMAND.

    `attnroute state handback` died with "'charmap' codec can't encode character '\\u26a0'"
    on a Windows console, whose default code page is cp1252. The generated text no longer
    contains that character, but a NOTE's words come from the operator -- the next one could
    carry an em dash or an accent and take the command down the same way.

    errors="replace" rather than "strict": a mark the console cannot draw is a cosmetic
    problem, and losing the whole output is not.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass            # an older stream object, or one that is not a real console


def main():
    """Main CLI entry point."""
    parser = argparse.ArgumentParser(
        prog="attnroute",
        description="Context routing and cost measurement for Claude Code",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Commands:
  attnroute init              Install the hooks
  attnroute ui                Open the local dashboard
  attnroute spend             Where your usage goes, and what would lower it
  attnroute mcp               MCP server for other assistants
  attnroute uninstall         Take the hooks out again
  attnroute status            Check configuration and features
  attnroute report            Show efficiency metrics
  attnroute diagnostic        Generate report for bug reports
  attnroute benchmark         Run performance tests
  attnroute compress stats    Show compression statistics
  attnroute graph stats       Show dependency graph info
  attnroute history           Show attention history
  attnroute plugins           Manage plugins
  attnroute ingest            Bootstrap learner from Claude Code history
  attnroute version           Show version information
  attnroute validate          Validate installation and configuration
  attnroute savings           Measured effect on the bill, with a confidence interval
  attnroute lever             Turn a lever on/off for running sessions, no restart

WHAT IT SAVES, AS MEASURED RATHER THAN AS CLAIMED:
  Run `attnroute savings`. As of 2026-10-14, on 14 treated against 12 baseline sessions,
  it reads 8.2% per turn with a 95% interval of [-40.5%, +13.4%] -- which INCLUDES ZERO,
  so the effect on the bill is NOT ESTABLISHED and must not be quoted as a saving.
  The output cap has its own randomized trial, on Bash output only: docs/PRODUCTION_TELEMETRY.md

  The component ratios in this codebase (an outline ~90% smaller than its file, a repo map
  95%+ smaller than the concatenated source) are real and are NOT savings: their denominator
  is content nobody ever sends. Only `savings` has the bill as its denominator.

For more information, visit: https://github.com/jeranaias/attnroute
        """
    )

    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # init command
    init_parser = subparsers.add_parser(
        "init", help="Initialize attnroute hooks (auto-detects Claude Code and Antigravity)"
    )
    init_parser.add_argument("--global", dest="global_install", action="store_true",
                             help="Install globally instead of project-local")
    init_parser.add_argument(
        "--target",
        choices=["auto", "claude", "agy", "all"],
        default="auto",
        help="Runtime to configure: auto (default), claude, agy, or all",
    )
    init_parser.add_argument(
        "--project-local",
        dest="project_local",
        action="store_true",
        help="Write Antigravity hooks to ./.agents/hooks.json instead of ~/.gemini/config/hooks.json",
    )

    init_parser.add_argument("--router", action=argparse.BooleanOptionalAction, default=None,
                             help="Also install the context router, or take it out (default: "
                                  "keep what is there)")

    subparsers.add_parser("uninstall", help="Take attnroute's hooks out again")

    spend_parser = subparsers.add_parser(
        "spend", help="Where your Claude Code usage goes, and what would lower it")
    spend_parser.add_argument("--days", type=float, default=7, help="Days to look back (default 7)")
    spend_parser.add_argument("--json", action="store_true")

    ui_parser = subparsers.add_parser("ui", help="Open the local dashboard in your browser")
    ui_parser.add_argument("--port", type=int, default=0, help="Port (default: any free one)")
    ui_parser.add_argument("--background", action="store_true",
                           help="Return at once; the server stops by itself after the page is closed")
    ui_parser.add_argument("--idle", type=float, default=0, metavar="MINUTES",
                           help="Stop after this long without a request (default: never)")
    ui_parser.add_argument("--no-open", action="store_true", help="Print the address only")

    subparsers.add_parser("mcp", help="Run as an MCP server (notes and spend) for other assistants")

    # status command
    subparsers.add_parser("status", help="Show current status and configuration")

    # report command
    report_parser = subparsers.add_parser("report", help="Show efficiency report")
    report_parser.add_argument("--days", type=int, default=7, help="Number of days to analyze")

    # savings command
    sav_parser = subparsers.add_parser(
        "savings", help="Measured saving from transcript usage (treated vs baseline), with CI")
    sav_parser.add_argument("--project", default=None,
                            help="Only transcripts whose project folder contains this text")
    sav_parser.add_argument("--json", action="store_true", help="Machine-readable output")

    # benchmark command
    bench_parser = subparsers.add_parser("benchmark", help="Run performance benchmarks")
    bench_parser.add_argument("--scenario", choices=["all", "quick", "single_file", "multi_file"],
                              default="quick", help="Benchmark scenario to run")
    bench_parser.add_argument("--output", type=str, help="Output file for results")

    # compress command
    compress_parser = subparsers.add_parser("compress", help="Memory compression utilities")
    compress_parser.add_argument("subcommand", choices=["stats", "search", "recent", "test"],
                                 help="Compression subcommand")
    compress_parser.add_argument("query", nargs="?", help="Search query (for search command) or text (for test command)")

    # graph command
    graph_parser = subparsers.add_parser("graph", help="Dependency graph utilities")
    graph_parser.add_argument("subcommand", choices=["stats", "build", "rank", "map"],
                              help="Graph subcommand")
    graph_parser.add_argument("query", nargs="?", help="Query for rank/map commands")
    graph_parser.add_argument("--path", type=str, help="Repository path (default: current directory)")
    graph_parser.add_argument("--tokens", type=int, help="Token budget for map command (default: 2000)")

    # history command
    history_parser = subparsers.add_parser("history", help="Show attention history")
    history_parser.add_argument("--last", type=int, default=20, help="Number of entries to show")

    # version command
    subparsers.add_parser("version", help="Show version information")

    # diagnostic command
    diag_parser = subparsers.add_parser("diagnostic", help="Generate diagnostic report for bug reports")
    diag_parser.add_argument("path", nargs="?", default=None,
                             help="Repository path to analyze (default: current directory)")
    diag_parser.add_argument("--output", "-o", type=str,
                             help="Output file path")
    diag_parser.add_argument("--json", action="store_true",
                             help="Output as JSON instead of text")
    diag_parser.add_argument("--print", "-p", dest="print_only", action="store_true",
                             help="Print to stdout instead of file")
    diag_parser.add_argument("--no-benchmark", action="store_true",
                             help="Skip running the benchmark")

    # plugins command
    plugins_parser = subparsers.add_parser("plugins", help="Manage plugins")
    plugins_parser.add_argument("subcommand", nargs="?", default="list",
                                choices=["list", "enable", "disable", "status"],
                                help="Plugin subcommand (default: list)")
    plugins_parser.add_argument("name", nargs="?", help="Plugin name (for enable/disable/status)")

    # note command
    note_parser = subparsers.add_parser(
        "note", help="Record a ruling or decision so compaction cannot lose it")
    note_parser.add_argument("subcommand", nargs="?", default="add",
                             choices=["add", "rm", "amend"],
                             help="add a note, delete one, or supersede one")
    note_parser.add_argument("text", nargs="?", default=None,
                             help="The note itself for `add`; the note id for rm/amend "
                                  "(an unambiguous prefix will do)")
    note_parser.add_argument("text_new", nargs="?", default=None,
                             help="The corrected text, for `amend`")
    note_parser.add_argument("--kind", type=str, default="note",
                             help="ruling, decision, blocker, measurement, next or note")
    note_parser.add_argument("--promoted-to", dest="promoted_to", type=str, default=None,
                             help="Path where this now lives permanently (checked)")
    note_parser.add_argument("--source", type=str, default=None,
                             help="Where it came from, e.g. a PR or a message")
    note_parser.add_argument("--session", type=str, default=None,
                             help="Session id (default: $CLAUDE_SESSION_ID, else 'local')")
    note_parser.add_argument("--repo", type=str, default=None,
                             help="Repository the promotion path is relative to")

    # state command
    state_parser = subparsers.add_parser(
        "state", help="Show the session state, or the handback it would produce")
    state_parser.add_argument("subcommand", nargs="?", default="show",
                              choices=["show", "handback"])
    state_parser.add_argument("--session", type=str, default=None)
    state_parser.add_argument("--repo", type=str, default=None)
    state_parser.add_argument("--json", action="store_true")

    # team command
    team_parser = subparsers.add_parser(
        "team", help="Say which team this session is, or show what attnroute thinks")
    team_parser.add_argument("subcommand", nargs="?", default="show",
                             choices=["set", "show"])
    team_parser.add_argument("name", nargs="?", default=None,
                             help="The team name, e.g. T4 (set only)")
    team_parser.add_argument("--session", type=str, default=None,
                             help="Session id (default: $CLAUDE_SESSION_ID)")

    # lever command
    lever_parser = subparsers.add_parser(
        "lever", help="Turn output_cap or the read ledger on/off without restarting sessions")
    lever_parser.add_argument("subcommand", nargs="?", default="show",
                              choices=["set", "show"])
    lever_parser.add_argument("name", nargs="?", default=None,
                              help="cap_act, ledger_act or nudge_act (set only)")
    lever_parser.add_argument("value", nargs="?", default=None,
                              help="on or off (set only)")

    # board command
    board_parser = subparsers.add_parser(
        "board", help="Read or publish a row on the shared team board")
    board_parser.add_argument("subcommand", nargs="?", default="list",
                              choices=["get", "set", "list"],
                              help="Board subcommand (default: list)")
    board_parser.add_argument("--team", type=str, default=None,
                              help="Writer name, e.g. T4, or _lead")
    board_parser.add_argument("--file", type=str, default=None,
                              help="File to publish, or - for stdin (set only)")
    board_parser.add_argument("--message", type=str, default=None,
                              help="Commit message for the write")
    board_parser.add_argument("--repo", type=str, default=None,
                              help="Repository holding the board (default: cwd)")
    board_parser.add_argument("--json", action="store_true",
                              help="Print the row with its age and staleness as JSON")

    # ingest command
    ingest_parser = subparsers.add_parser("ingest", help="Bootstrap learner from Claude Code history")
    ingest_parser.add_argument("--project", type=str, default=None,
                               help="Filter to specific project (substring match)")

    # validate command
    subparsers.add_parser("validate", help="Validate installation and configuration")

    # warmup command
    warmup_parser = subparsers.add_parser("warmup", help="Hard warmup: analyze project for instant context routing")
    warmup_parser.add_argument("--project", type=str, default=None,
                               help="Project path (default: current directory)")
    warmup_parser.add_argument("--analyze", action="store_true",
                               help="Show analysis without applying")
    warmup_parser.add_argument("--apply", action="store_true",
                               help="Apply warmup to attention state")

    # train command
    train_parser = subparsers.add_parser("train", help="Train neural file predictor from session history")
    train_parser.add_argument("--sessions", type=int, default=200,
                              help="Max sessions to train on")
    train_parser.add_argument("--epochs", type=int, default=15,
                              help="Training epochs")
    train_parser.add_argument("--v2", action="store_true",
                              help="Train feature-based v2 model (experimental)")
    train_parser.add_argument("--data-dir", type=str, default=None,
                              help="Directory with external training data (for v2)")

    _utf8_console()
    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        sys.exit(0)

    # Dispatch to command handlers
    commands = {
        "init": cmd_init,
        "uninstall": cmd_uninstall,
        "spend": cmd_spend,
        "ui": cmd_ui,
        "mcp": cmd_mcp,
        "status": cmd_status,
        "report": cmd_report,
        "savings": cmd_savings,
        "benchmark": cmd_benchmark,
        "compress": cmd_compress,
        "graph": cmd_graph,
        "history": cmd_history,
        "version": cmd_version,
        "diagnostic": cmd_diagnostic,
        "plugins": cmd_plugins,
        "board": cmd_board,
        "team": cmd_team,
        "lever": cmd_lever,
        "note": cmd_note,
        "state": cmd_state,
        "ingest": cmd_ingest,
        "validate": cmd_validate,
        "warmup": cmd_warmup,
        "train": cmd_train,
    }

    handler = commands.get(args.command)
    if handler:
        try:
            result = handler(args)
            if result is not None and isinstance(result, int):
                sys.exit(result)
        except KeyboardInterrupt:
            print("\nAborted.")
            sys.exit(1)
        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
