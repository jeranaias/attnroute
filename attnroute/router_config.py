"""Configuration, keyword loading, and state persistence for attnroute."""

import json
from datetime import datetime

import os
import re
import sys
from pathlib import Path

from attnroute.compat import try_import

_telemetry_imports, TELEMETRY_LIB_AVAILABLE = try_import(
    "attnroute.telemetry_lib", "telemetry_lib", ["rotate_jsonl"]
)
if TELEMETRY_LIB_AVAILABLE:
    rotate_jsonl = _telemetry_imports["rotate_jsonl"]

CORPUS_PRUNE_DIRS = frozenset({
    "projects", "file-history", "shell-snapshots", "paste-cache", "cache", "caches",
    "downloads", "todos", "statsig", "telemetry", "sessions", "session-env", "debug",
    "ide", "daemon", "jobs", "tasks", ".git", "node_modules", "__pycache__", "venv",
    ".venv", "site-packages",
})
CORPUS_WALK_DIR_LIMIT = 4000
_docs_root_cache: Path | None = None
_docs_root_checked: bool = False

def count_markdown(root: Path, cap: int = 200) -> tuple[int, bool]:
    """How many .md files are under `root`? -> (count, capped)

    WARNING: THE QUESTION IS "ARE THERE ANY", AND THE OLD CODE BUILT THE WHOLE LIST.
      `list(root.glob("**/*.md"))` walked every directory under `~/.claude`, including the
      transcript archive, to decide whether a corpus root had any markdown in it -- then
      used the list for a log line and threw it away. A check that does unbounded work to
      answer a bounded question is the same defect whether it is slow or wrong; here it was
      slow, on every prompt.

      This prunes the machine-generated directories, stops at `cap`, and reports whether it
      stopped, so the caller never mistakes "200+" for "exactly 200".
    """
    count = 0
    dirs_seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirs_seen += 1
        from attnroute import context_router as _cr
        if dirs_seen > _cr.CORPUS_WALK_DIR_LIMIT:
            return count, True
        dirnames[:] = [d for d in dirnames if d not in CORPUS_PRUNE_DIRS]
        for name in filenames:
            if name.endswith(".md"):
                count += 1
                if count >= cap:
                    return count, True
    return count, False


def resolve_docs_root() -> Path:
    """
    Resolve documentation root with correct priority order.

    Priority:
    1. CONTEXT_DOCS_ROOT environment variable (explicit override)
    2. Project-local .claude/ directory (if exists with .md files)
    3. Global ~/.claude/ directory (fallback)

    Returns: Path to docs root
    Raises: FileNotFoundError if no valid docs directory found

    Note: Results are cached at module level to avoid repeated glob operations.
    """
    global _docs_root_cache, _docs_root_checked

    # Return cached result if already resolved
    if _docs_root_checked:
        if _docs_root_cache is None:
            raise FileNotFoundError("No .claude/ directory with documentation found (cached)")
        return _docs_root_cache

    result = None

    # Priority 1: Explicit environment variable
    if env_root := os.getenv('CONTEXT_DOCS_ROOT'):
        env_path = Path(env_root).expanduser().resolve()
        if env_path.is_dir():
            print(f"[attnroute] Using CONTEXT_DOCS_ROOT: {env_path}", file=sys.stderr)
            result = env_path

    # Priority 2: Project-local .claude/ (more explicit check)
    if result is None:
        project_claude = Path.cwd() / ".claude"
        if project_claude.is_dir():
            # Check if it has any .md files (not just exists)
            found, capped = count_markdown(project_claude)
            if found:
                print(f"[attnroute] Using project-local .claude: {project_claude}", file=sys.stderr)
                print(f"  Found {found}{'+' if capped else ''} .md files", file=sys.stderr)
                result = project_claude
            else:
                print(f"[attnroute] WARN:Project .claude/ exists but has no .md files: {project_claude}", file=sys.stderr)

    # Priority 3: Global ~/.claude/ (last resort)
    if result is None:
        global_claude = Path.home() / ".claude"
        if global_claude.is_dir():
            found, capped = count_markdown(global_claude)
            if found:
                print(f"[attnroute] Using global ~/.claude: {global_claude}", file=sys.stderr)
                print(f"  Found {found}{'+' if capped else ''} .md files", file=sys.stderr)
                result = global_claude
            else:
                print("[attnroute] WARN:Global ~/.claude/ exists but has no .md files", file=sys.stderr)

    # Cache the result (even if None)
    _docs_root_checked = True
    _docs_root_cache = result

    # Priority 4: Fail with helpful error
    if result is None:
        raise FileNotFoundError(
            "\n"
            "─────────────────────────────────────────────────────────\n"
            "  No .claude/ directory with documentation found.\n"
            "\n"
            "  Create .claude/ in your project root and add .md files:\n"
            "    mkdir -p .claude/\n"
            "    echo '# My Project' > .claude/README.md\n"
            "\n"
            "  Or set explicit path:\n"
            "    export CONTEXT_DOCS_ROOT=/path/to/docs\n"
            "\n"
            "  Priority order:\n"
            "    1. CONTEXT_DOCS_ROOT environment variable\n"
            "    2. Project-local .claude/ (current directory)\n"
            "    3. Global ~/.claude/ (home directory)\n"
            "─────────────────────────────────────────────────────────\n"
        )

    return result

# ============================================================================
# CONFIGURATION
# ============================================================================

# ═══ STATE NEVER LANDS IN A WORKING TREE ═══════════════════════════════════════════════
#
# WARNING: IT USED TO, IN EVERY REPOSITORY THE HOOK RAN IN. `get_state_file` did
#   `PROJECT_STATE.parent.mkdir(...)` and returned the project path, so "project-local
#   preferred" meant "always project-local": attnroute created `.claude/` in the working
#   tree and wrote attention scores into it on every turn.
#
#   This was invisible until the `save_state` crash was fixed, because the write never
#   succeeded. The moment it did, `.claude/attn_state.json` turned up in `git status` --
#   and was committed by accident in the very PR that fixed it. Across eight team
#   worktrees, a runtime file in `git status` is a file somebody commits.
#
#   State is still per project. It just lives under the user's home directory, keyed by
#   the project path, the same way Claude Code keys its own transcripts.
#: Legacy location, still READ if a previous version left one, never created.
LEGACY_PROJECT_STATE = Path(".claude/attn_state.json")

#: Per-project state, outside any repository.
STATE_DIR = Path.home() / ".claude" / "attn_state"
GLOBAL_STATE = Path.home() / ".claude" / "attn_state.json"
HISTORY_FILE = Path.home() / ".claude" / "attention_history.jsonl"

# History retention
MAX_HISTORY_DAYS = 30  # Archive entries older than 30 days

# Decay rates per category (how fast files fade when not mentioned)
# Higher = slower decay (more persistent)
DECAY_RATES = {
    "systems/": 0.85,       # Hardware is stable, decay slow
    "modules/": 0.70,       # Code changes more frequently
    "integrations/": 0.80,  # APIs semi-stable
    "docs/": 0.75,          # Documentation medium decay
    "default": 0.70
}

# Attention thresholds
HOT_THRESHOLD = 0.8         # Full file injection
WARM_THRESHOLD = 0.25       # Header-only injection
# Below WARM = COLD (evicted)

# Boost amounts
KEYWORD_BOOST = 1.0         # Direct mention → score = 1.0
COACTIVATION_BOOST = 0.35   # Related file boost
TRANSITIVE_COACT_BOOST = 0.15  # 2-hop co-activation boost (A→B→C)
SEMANTIC_BOOST_WEIGHT = 0.8    # Weight for semantic search results

# Limits (prevent context explosion) - TIGHTENED for lower waste
MAX_HOT_FILES = 3           # Max full-file injection slots
MAX_WARM_FILES = 8          # WARM headers are cheap (~50 tokens each), allow more
# Adaptive injection: only HOT when truly confident, otherwise downgrade to WARM
# This saves ~450 tokens per demoted file (500 full → 50 TOC)
CONFIDENT_HOT_THRESHOLD = 0.90   # Score must be this high for HOT injection
CONFIDENT_HOT_MIN_STREAK = 2     # OR: file must be warm for this many consecutive turns
WARM_HEADER_LINES = 25      # Lines to extract for warm context
MAX_TOTAL_CHARS = 22000     # Balance between coverage and cost

# Confidence thresholds for smarter selection
MIN_SEMANTIC_SCORE = 0.15   # Minimum semantic relevance to consider
MIN_KEYWORD_MATCHES = 1     # Minimum keyword matches to activate
SELECTION_CONFIDENCE = 0.6  # Files below this confidence are demoted

# Keyword matching thresholds
SHORT_KEYWORD_LENGTH = 4    # Keywords <= this length require word boundaries to avoid false positives
SEMANTIC_SEARCH_TOP_K = 6   # Number of semantic search results to retrieve

# Score adjustment factors
PINNED_FILE_FLOOR_BOOST = 0.1      # Extra boost above WARM_THRESHOLD for pinned files
DEMOTED_FILE_PENALTY = 0.5         # Multiplier for demoted files (0.5 = 50% reduction)
PREDICTIVE_PREWARM_TOP_K = 3       # Number of predicted files to pre-warm
PREDICTIVE_PREWARM_MAX_BOOST = 0.2 # Maximum boost from prediction
PREDICTIVE_PREWARM_CONFIDENCE_SCALE = 0.3  # Scale prediction probability by this
PREDICTIVE_PREWARM_MARGIN = 0.05   # Stay this far below WARM_THRESHOLD to avoid false activation

# Content compression
WARM_COMPRESSION_MAX_CHARS = 2000  # Maximum characters for warm TOC compression

# Repo map integration
REPO_MAP_MAX_FILES = 200           # Maximum files to index in repo mapper
REPO_MAP_TOKEN_BUDGET = 500        # Token budget for symbol-level context

# Notification handling
NOTIFICATION_SHORT_PROMPT_THRESHOLD = 200  # Prompts shorter than this after notification strip get clamped
NOTIFICATION_MAX_HOT_FILES = 1     # Limit hot files for notification-mixed prompts
NOTIFICATION_MAX_WARM_FILES = 2    # Limit warm files for notification-mixed prompts
NOTIFICATION_MAX_CHARS = 5000      # Limit total chars for notification-mixed prompts

# Log file rotation
LOG_MAX_SIZE_BYTES = 50_000        # Rotate log when it exceeds this size
LOG_KEEP_SIZE_BYTES = 25_000       # Keep this many bytes after rotation

# Pinned files (always at least WARM) — loaded from keywords.json "pinned" field
# Empty by default; config-driven only.
PINNED_FILES = []

# ============================================================================
# SOURCE CODE ROUTING CONFIGURATION
# ============================================================================

# Feature flag - enables source code indexing and routing
SOURCE_INDEXING_ENABLED = True

# Source file limits (separate from doc limits to prevent crowding out docs)
SOURCE_MAX_HOT_FILES = 2           # Max source files to inject as HOT
SOURCE_MAX_WARM_FILES = 3          # Max source files to inject as WARM
SOURCE_MAX_CHARS = 8000            # Max total chars for source context

# HINT tier: path-only file suggestions (~5 tokens each, very cheap)
# Includes overflow WARM files that didn't fit in core selection
HINT_MAX_FILES = 20                # Max HINT files to inject
HINT_THRESHOLD = 0.15              # Score threshold for HINT tier (below WARM)

# Source file size limit (skip large generated/minified files)
SOURCE_MAX_FILE_SIZE = 100_000     # 100KB - skip files larger than this

# Maximum tracked source files in state (prevent unbounded growth)
MAX_TRACKED_SOURCE_FILES = 50

# Supported source file extensions
SOURCE_EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".go", ".rs",
    ".java", ".c", ".cpp", ".h", ".rb", ".php", ".swift", ".kt"
}

# Directories to exclude from source indexing
SOURCE_EXCLUDED_DIRS = {
    "node_modules", ".git", "__pycache__", "venv", ".venv",
    "dist", "build", "target", ".next", ".nuxt", "coverage",
    ".pytest_cache", ".mypy_cache", ".tox", "eggs", "*.egg-info"
}


def _is_source_file(path: str) -> bool:
    """Check if a path is a source code file based on extension."""
    return Path(path).suffix.lower() in SOURCE_EXTENSIONS


def _is_doc_file(path: str, docs_root: Path = None) -> bool:
    """Check if a path is a documentation file (under .claude/)."""
    if path.endswith(".md"):
        return True
    # Check if .claude is actually a directory component, not just a substring
    # Handles both Unix (/) and Windows (\) path separators
    normalized = path.replace("\\", "/")
    return "/.claude/" in normalized or normalized.startswith(".claude/")


def _evict_lowest_source(state: dict, new_path: str, new_score: float) -> None:
    """
    Evict the lowest-scoring source file to make room for a new one.

    Only evicts if the new file's score is higher than the lowest.
    """
    source_files = [(p, s) for p, s in state["scores"].items() if _is_source_file(p)]
    if not source_files:
        return

    # Find lowest scoring source file
    lowest_path, lowest_score = min(source_files, key=lambda x: x[1])

    # Only evict if new score is higher
    if new_score > lowest_score:
        del state["scores"][lowest_path]
        if lowest_path in state.get("consecutive_turns", {}):
            del state["consecutive_turns"][lowest_path]
        # Add the new file
        state["scores"][new_path] = new_score
        state["consecutive_turns"][new_path] = 0

# ============================================================================
# CONFIG LOADING
# Load keywords and co-activation from external config if available
# ============================================================================

def load_keyword_config() -> tuple[dict[str, list[str]], dict[str, list[str]], list[str], Path | None]:
    """
    Load keywords, co-activation graph, and pinned files from keywords.json.
    Falls back to hardcoded defaults if config doesn't exist or fails to parse.

    Returns: (keywords_dict, co_activation_dict, pinned_list, corpus_root)

    `corpus_root` is the directory the config came from. The doc paths in
    `keywords` are relative to IT and to nothing else.
    """
    # ⚠⚠ THE CORPUS IS DEFINED IN ONE PLACE AND THE DOCS LIVE IN ANOTHER, AND THEY USED TO BE
    #   RESOLVED INDEPENDENTLY. `load_keyword_config` walked [project, global] at IMPORT time
    #   while `resolve_docs_root` walked [env, project, global] inside main() -- two chains,
    #   two fallbacks, no guarantee of agreeing.
    #
    #   MEASURED CONSEQUENCE (issue #10, a real session): the global config named
    #   `systems/network.md` and 0 of its 23 files existed under the resolved docs root. That
    #   reads as "the user deleted them" and is more likely a DISAGREEMENT between the two
    #   resolutions -- a corpus named from one root and looked for under another.
    #
    #   So the config now returns the ROOT IT CAME FROM, main() uses that root, and the two
    #   cannot diverge. One fact, one owner.
    # ⚠ WALK UP FROM THE CWD. The previous list was `Path(".claude/keywords.json")`, which is
    #   relative to the CWD -- so a repo-local corpus was found ONLY when the session happened
    #   to start at the repository root. Every team session here runs in its own worktree and a
    #   hook's CWD can be any directory inside it, so the config has to be found the way git
    #   finds `.git`: by walking up. Bounded by the filesystem root, and the first one wins.
    config_paths = []
    probe = Path.cwd().resolve()
    try:
        home_claude = (Path.home() / ".claude").resolve()
    except (OSError, RuntimeError):
        home_claude = None
    for parent in [probe, *probe.parents]:
        candidate = parent / ".claude" / "keywords.json"
        # ⚠ THE HOME CONFIG IS NOT A REPO-LOCAL FIND, EVEN THOUGH ~ IS AN ANCESTOR OF MOST
        #   CHECKOUTS. Without this, a repository under the home directory picks the GLOBAL
        #   corpus up as though it were its own, with the root set to ~/.claude -- which is
        #   exactly the cross-project leak the absent-document filter exists to prevent. Two
        #   tests caught it when the walk was unbounded.
        if home_claude is not None and candidate.parent.resolve() == home_claude:
            break
        if candidate.is_file():
            config_paths.append(candidate)
            break
        # ⚠ BOUNDED BY THE REPOSITORY, NOT BY THE FILESYSTEM ROOT. "Repo-local" means inside
        #   this checkout, and a `.git` entry is what marks the boundary -- the same thing git
        #   itself stops at. Walking past it would reach into a parent directory that has
        #   nothing to do with this project.
        if (parent / ".git").exists():
            break
    config_paths.append(Path.home() / ".claude" / "keywords.json")

    for config_path in config_paths:
        if config_path.exists():
            try:
                config = json.loads(config_path.read_text(encoding='utf-8'))
                keywords = config.get("keywords", {})
                co_activation = config.get("co_activation", {})
                pinned = config.get("pinned", [])
                declared = config.get("projects")

                # ⚠ A GLOBAL CORPUS APPLIES ONLY WHERE IT SAYS IT APPLIES, WHEN IT SAYS SO.
                #   `projects` is an opt-in TIGHTENING: a config that declares it is refused
                #   outside those projects, which is how a home-lab corpus is prevented from
                #   reaching an unrelated repository. A config that declares nothing behaves as
                #   before, so this does not break an existing single-project setup.
                if declared is not None:
                    here = str(Path.cwd()).lower().replace("\\", "/").rstrip("/")
                    here_parts = [part for part in here.split("/") if part]

                    def _matches_declared(entry: object) -> bool:
                        d_norm = str(entry).lower().replace("\\", "/").rstrip("/")
                        if not d_norm:
                            return False
                        if "/" in d_norm:
                            return here == d_norm or here.startswith(d_norm + "/")
                        return d_norm in here_parts

                    if not any(_matches_declared(d) for d in declared if d):
                        print(f"[attnroute] {config_path} declares projects {declared} and this "
                              f"is not one of them -- NOT applying it here",
                              file=sys.stderr)
                        continue

                # Validate structure
                if keywords and isinstance(keywords, dict):
                    print(f"[attnroute] Loaded keywords from {config_path}", file=sys.stderr)
                    # ⚠ ABSOLUTE. A relative root is re-resolved against the CWD at USE
                    #   time, and the config is loaded at import while main() uses the
                    #   root later -- so a relative root is a second resolution wearing
                    #   a different hat. Caught by a test that compared the two.
                    # ⚠ THE ROOT MAY BE DECLARED, AND IT DEFAULTS TO THE CONFIG'S DIRECTORY.
                    #   A repo-local corpus wants the ROOT to be the repository, so its paths
                    #   read `docs/decisions/0001-....md` rather than `../docs/...` -- and an
                    #   entry with `..` in it is refused outright by `_within_root`, so the
                    #   root has to be declared rather than reached around.
                    #   Resolved relative to the config file; `".."` from `<repo>/.claude` is
                    #   `<repo>`. Default keeps every existing config working unchanged.
                    declared_root = config.get("corpus_root")
                    root = config_path.parent.resolve()
                    if declared_root:
                        root = (config_path.parent / str(declared_root)).resolve()
                    return keywords, co_activation, pinned, root
            except (json.JSONDecodeError, Exception) as e:
                print(f"[attnroute] WARN:Failed to load {config_path}: {e}", file=sys.stderr)
                continue

    # Fallback: auto-extract keywords from .md file content (zero-config mode)
    from attnroute import context_router as _cr
    if _cr.LEARNER_AVAILABLE:
        auto_extract_keywords = _cr.auto_extract_keywords
        try:
            docs_root = Path(".claude") if Path(".claude").is_dir() else Path.home() / ".claude"
            auto_kw = auto_extract_keywords(docs_root)
            if auto_kw:
                pass  # Auto-extracted keywords silently
                return auto_kw, {}, [], docs_root
        except Exception:
            pass

    print("[attnroute] WARN: No keywords.json found — attnroute has no routing rules.", file=sys.stderr)
    print("  Run 'attnroute init' to generate a keywords.json template.", file=sys.stderr)
    # ⚠ NO CONFIG AND NO AUTO-EXTRACTION: the hardcoded defaults, and NO ROOT. A None root
    #   means "nothing is anchored anywhere", which main() must treat as nothing to route
    #   rather than as a licence to look wherever it likes.
    return _DEFAULT_KEYWORDS, _DEFAULT_CO_ACTIVATION, [], None

# ============================================================================
# KEYWORD MAPPINGS
# What words/phrases activate which files
# ============================================================================

# Domain-agnostic defaults — zero hardcoded domain keywords.
# attnroute is a generic keyword→file routing engine.
# All domain-specific keywords belong in keywords.json config files.
# These structural defaults only match common doc organization patterns.
_DEFAULT_KEYWORDS: dict[str, list[str]] = {}

# ============================================================================
# CO-ACTIVATION GRAPH
# When one file activates, these related files get a boost
# ============================================================================

# Domain-agnostic: empty by default. All co-activation belongs in keywords.json.
_DEFAULT_CO_ACTIVATION: dict[str, list[str]] = {}


def _within_root(root: Path, rel: str) -> bool:
    """Does `rel` stay inside `root` once resolved? -> bool

    ⚠⚠ THIS IS A FILE-DISCLOSURE CHECK, NOT PATH HYGIENE. `keywords.json` is a plain JSON
      file that gets committed to shared repositories, and a HOT document's CONTENT is read
      with `read_text()` and written to stdout -- which IS the model's prompt. So a corpus
      entry of `../../../.ssh/id_rsa` would inject that file.

      MEASURED, because `is_file()` alone does not stop it: with root `~/.claude`, the path
      `../../../Windows/win.ini` returns is_file() True and resolves to C:\\Windows\\win.ini.
      The absent-document filter would have KEPT it.

      `resolve()` also collapses symlinks, so a link inside the corpus pointing outside it is
      caught by the same comparison.
    """
    try:
        return (Path(root) / rel).resolve().is_relative_to(Path(root).resolve())
    except (OSError, ValueError):
        return False


def _drop_absent_docs(keywords: dict, pinned: list, root) -> tuple[dict, list, list]:
    """Keep only documents that EXIST under `root`, and that stay inside it.
    -> (keywords, pinned, dropped)

    ⚠⚠ A DOCUMENT THAT IS NOT THERE CANNOT BE ROUTED, AND SCORING ONE IS NOT HARMLESS.
      Issue #10 reported `systems/network.md` injected 1,699 times -- 99.6% of all injection
      volume -- while 0 of that corpus's 23 files existed under the resolved root. It was the
      PINNED file, and pinning sets an unconditional score floor (Phase 4), so it won a HOT or
      WARM slot on every single prompt whether or not there was anything to read.

      Dropping absent documents is therefore the structural guarantee that one project's
      corpus cannot inject into another's session: the paths simply are not under this root.
      It is also what stops a pin firing on a phantom.

      DROPS ARE REPORTED, NEVER SILENT. A corpus that has quietly become phantom is exactly
      the state #10 spent months in, and the count is the one line that would have shown it.
    """
    if root is None:
        return keywords, pinned, []
    kept, dropped, escaped = {}, [], []
    for doc, kws in (keywords or {}).items():
        try:
            if not _within_root(Path(root), doc):
                # ⚠ REPORTED APART FROM "absent". The remedies differ: an escaping entry is a
                #   config to fix, an absent one is a document to write -- and only one of the
                #   two is a disclosure risk.
                escaped.append(doc)
            elif (Path(root) / doc).is_file():
                kept[doc] = kws
            else:
                dropped.append(doc)
        except OSError:
            dropped.append(doc)
    if escaped:
        print(f"[attnroute] REFUSED {len(escaped)} corpus entries that resolve OUTSIDE "
              f"{root}: {', '.join(sorted(escaped)[:5])}"
              f"{' ...' if len(escaped) > 5 else ''}. A corpus entry names a document to be "
              f"READ INTO A PROMPT, so it may not leave the corpus root.", file=sys.stderr)
        dropped.extend(escaped)
    kept_pinned = [d for d in (pinned or []) if d in kept]
    return kept, kept_pinned, dropped


def build_bidirectional_coactivation(co_act: dict) -> dict:
    """Ensure A->B implies B->A (symmetric co-activation)."""
    bidirectional = {}
    for source, targets in co_act.items():
        if source not in bidirectional:
            bidirectional[source] = set()
        for t in targets:
            bidirectional[source].add(t)
            if t not in bidirectional:
                bidirectional[t] = set()
            bidirectional[t].add(source)
    return {k: list(v) for k, v in bidirectional.items()}


def _build_compiled_keywords(keywords: dict[str, list[str]]) -> dict[str, re.Pattern]:
    """Build compiled regex for each file's keywords."""
    compiled = {}
    for path, kw_list in keywords.items():
        if not kw_list:
            continue
        # Escape keywords and join with | for alternation
        # Add word boundaries for short keywords (<=4 chars)
        patterns = []
        for kw in kw_list:
            escaped = re.escape(kw)
            if len(kw) <= SHORT_KEYWORD_LENGTH:
                patterns.append(r'\b' + escaped + r'\b')
            else:
                patterns.append(escaped)
        try:
            compiled[path] = re.compile('|'.join(patterns), re.IGNORECASE)
        except re.error:
            # Fallback: skip this file's regex if pattern is invalid
            pass
    return compiled


def project_slug(cwd: Path | None = None) -> str:
    """A filesystem-safe, stable name for this project.

    The readable part is the path with its separators flattened, so a human can tell whose
    state file this is; the hash is what actually guarantees two projects never collide
    after the readable part is truncated.
    """
    import hashlib

    root = Path(cwd) if cwd else Path.cwd()
    try:
        root = root.resolve()
    except OSError:
        pass
    text = str(root)
    # The useful end of a path is its TAIL. Keeping the first 60 characters of
    # "C:/Users/jesse/AppData/Local/Temp/pytest-of-jesse/pytest-276/meridian" yields all
    # prefix and no project name, which defeats the point of having a readable part.
    flat = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()
    readable = flat[-60:].strip("-") or "project"
    digest = hashlib.sha256(text.lower().encode("utf-8")).hexdigest()[:8]
    return f"{readable}-{digest}"


def get_state_file() -> Path:
    """Where attention state lives for this project. NEVER inside the working tree.

    A legacy file in the working tree is MIGRATED rather than adopted. Adopting it would
    be worse than either alternative: the file would keep being written inside the repo
    forever, and in a worktree somebody would eventually commit it. Reading it but writing
    elsewhere would be worse still -- the stale copy would be read back on every later run
    and the new one never consulted.
    """
    from attnroute import context_router as _cr
    try:
        _cr.STATE_DIR.mkdir(parents=True, exist_ok=True)
        destination = _cr.STATE_DIR / f"{project_slug()}.json"
    except OSError:
        _cr.GLOBAL_STATE.parent.mkdir(parents=True, exist_ok=True)
        return _cr.GLOBAL_STATE

    try:
        if LEGACY_PROJECT_STATE.is_file():
            if not destination.exists():
                destination.write_text(
                    LEGACY_PROJECT_STATE.read_text(encoding="utf-8"), encoding="utf-8")
            LEGACY_PROJECT_STATE.unlink()
            print(f"[attnroute] moved attention state out of the working tree: "
                  f"{LEGACY_PROJECT_STATE} -> {destination}", file=sys.stderr)
    except OSError as exc:
        # Migration is best-effort: a state file is a cache, and failing to move it must
        # not cost the user their turn. It is reported rather than retried silently.
        print(f"[attnroute] could not migrate {LEGACY_PROJECT_STATE}: {exc!r}",
              file=sys.stderr)
    return destination


def load_state(state_file: Path) -> dict:
    """Load attention state from file (TOCTOU-safe)."""
    # Use try/except instead of exists() to avoid race conditions
    try:
        return json.loads(state_file.read_text(encoding='utf-8'))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass

    # Initialize fresh state
    from attnroute import context_router as _cr
    return {
        "scores": {path: 0.0 for path in _cr.KEYWORDS},
        "consecutive_turns": {path: 0 for path in _cr.KEYWORDS},  # Streak tracking for cache stability
        "turn_count": 0,
        "last_update": datetime.now().isoformat(),
    }


def _json_safe(value) -> bool:
    """Can this value be written to the state file?"""
    try:
        json.dumps(value)
        return True
    except (TypeError, ValueError):
        return False


def save_state(state_file: Path, state: dict) -> None:
    """Save attention state to file using atomic write with fallback."""
    from attnroute.compat import safe_atomic_write
    state["last_update"] = datetime.now().isoformat()
    state_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        content = json.dumps(state, indent=2)
    except (TypeError, ValueError) as exc:
        # WARNING: THIS USED TO BE AN UNCAUGHT RAISE AT THE END OF EVERY HOOK EVENT, and
        #   because the hook's output had already been printed, nothing downstream noticed.
        #   A `set` in the state (see the import graph above) crashed every turn, and the
        #   only symptom was that attention state never changed. It now says which key is
        #   at fault and saves what it can.
        bad = sorted(k for k, v in state.items() if not _json_safe(v))
        print(f"[attnroute] state NOT saved: {exc!r}; offending keys: {bad or 'unknown'}",
              file=sys.stderr)
        state = {k: v for k, v in state.items() if _json_safe(v)}
        try:
            content = json.dumps(state, indent=2)
        except (TypeError, ValueError):
            return
    if not safe_atomic_write(state_file, content):
        print(f"[attnroute] Warning: Failed to save state to {state_file}", file=sys.stderr)


# ============================================================================
# ATTENTION DYNAMICS
# ============================================================================

def get_decay_rate(file_path: str) -> float:
    """Get decay rate for a file. Prefers learned rhythm, then category, then default."""
    # Priority 1: Learned per-file rhythm from the intelligence engine
    from attnroute import context_router as _cr
    if _cr.LEARNER_AVAILABLE:
        learner = _cr.get_learner()
        if learner is not None:
            learned = learner.get_file_decay(file_path)
            if learned is not None:
                return learned

    # Priority 2: Category-based decay from config
    for prefix, rate in DECAY_RATES.items():
        if file_path.startswith(prefix):
            return rate
    return DECAY_RATES["default"]

