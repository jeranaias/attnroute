#!/usr/bin/env python3
"""
attnroute — Attentional Context Router
=======================================
Working-memory-inspired context injection for Claude Code.

Tiers:
  HOT  (>0.8)   Full file injection — active development focus
  WARM (0.25-0.8) Compressed TOC — background awareness
  COLD (<0.25)   Evicted from context window

Features:
  - Decay: Unmentioned files fade at configurable rates
  - Co-activation: Related files boost each other via keywords.json graph
  - Pinned files: Always at least WARM (config-driven)
  - Cache stability: HOT files sorted by streak length for API prompt cache hits
  - Self-tuning: Telemetry-driven parameter optimization
  - Domain-agnostic: All keywords loaded from keywords.json, zero hardcoded domains

Hook: UserPromptSubmit
Input: JSON from stdin {"prompt": "..."}
Output: Tiered context to stdout
"""

from attnroute.used_signal import observe_only

import copy
import io
import json
import os
import sys
from pathlib import Path

# Fix Windows encoding (cp1252 can't handle Unicode box-drawing/emoji chars)
# Guard against double-wrapping if module is imported multiple times
if sys.stdout.encoding != 'utf-8' and not isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
if sys.stderr.encoding != 'utf-8' and not isinstance(sys.stderr, io.TextIOWrapper):
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')
import re
from datetime import datetime

# Import utilities for cleaner import handling
from attnroute.compat import LazyLoader, safe_read_stdin, try_import

# Import telemetry lib
_telemetry_imports, TELEMETRY_LIB_AVAILABLE = try_import(
    "attnroute.telemetry_lib", "telemetry_lib",
    ["estimate_tokens_from_chars", "get_session_id", "get_project", "load_project_overrides", "rotate_jsonl"]
)
if TELEMETRY_LIB_AVAILABLE:
    estimate_tokens_from_chars = _telemetry_imports["estimate_tokens_from_chars"]
    get_session_id = _telemetry_imports["get_session_id"]
    get_project = _telemetry_imports["get_project"]
    load_project_overrides = _telemetry_imports["load_project_overrides"]
    rotate_jsonl = _telemetry_imports["rotate_jsonl"]

# Import plugin system
_plugin_imports, PLUGINS_AVAILABLE = try_import(
    "attnroute.plugins", "plugins", ["get_plugins"]
)
if PLUGINS_AVAILABLE:
    get_plugins = _plugin_imports["get_plugins"]

# Import learner with lazy initialization (avoids side effects at import time)
_learner_imports, _LEARNER_IMPORTABLE = try_import(
    "attnroute.learner", "learner", ["Learner", "auto_extract_keywords", "repo_namespace_id"]
)
if _LEARNER_IMPORTABLE:
    Learner = _learner_imports["Learner"]
    auto_extract_keywords = _learner_imports["auto_extract_keywords"]
    repo_namespace_id = _learner_imports["repo_namespace_id"]
    _learner_loader = LazyLoader(lambda: Learner())
    LEARNER_AVAILABLE = True
else:
    _learner_loader = None
    repo_namespace_id = None
    LEARNER_AVAILABLE = False

def get_learner():
    """Get the lazily-initialized Learner instance."""
    if _learner_loader is None:
        return None
    return _learner_loader.get()

def _current_repo_id() -> str | None:
    """Return deterministic namespace ID for the current repository (no subprocess)."""
    if repo_namespace_id is None:
        return None
    try:
        return repo_namespace_id(Path.cwd())
    except Exception:
        return None

# Import search index with lazy initialization
# ═══ THE SEARCH INDEX IS IMPORTED ONLY IF A PROMPT ACTUALLY SEARCHES ═══════════════════
#
# WARNING: `attnroute.indexer` costs 540 ms to import, 194 ms of it model2vec, and the old
#   `try_import` here ran on EVERY PROMPT whether or not anything searched. `LazyLoader`
#   deferred constructing the SearchIndex but not importing the module that defines it,
#   which is where the time was.
#
#   Availability is now decided by `find_spec` on the two names the old flags stood for:
#   the indexer module itself, and bm25s, which is what `indexer.BM25_AVAILABLE` tested.
#   That answers the same question without executing either. A broken-but-installed
#   dependency is caught at the use site, which is still inside a try.
def _spec(name: str) -> bool:
    """Is `name` importable? Answered WITHOUT executing it.

    `find_spec` only locates the module, so this costs microseconds where the import costs
    hundreds of milliseconds -- which is the whole reason the flags below are computed this
    way. The import itself happens at the use site, still inside a try.
    """
    import importlib.util          # local: cheap after the first call, and keeps E402 out
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, AttributeError):
        return False


BM25_AVAILABLE = _spec("bm25s")
SEARCH_AVAILABLE = BM25_AVAILABLE and (_spec("attnroute.indexer") or _spec("indexer"))
_search_index = None
_search_index_tried = False


def get_search_index():
    """The SearchIndex, imported and constructed on first use. None when unavailable."""
    global _search_index, _search_index_tried
    if _search_index_tried:
        return _search_index
    _search_index_tried = True
    if not SEARCH_AVAILABLE:
        return None
    try:
        try:
            from attnroute.indexer import SearchIndex
        except ImportError:
            from indexer import SearchIndex
        _search_index = SearchIndex()
    except Exception:
        _search_index = None
    return _search_index

def ensure_search_index_built():
    """Lazily build or update the search index if needed."""
    if not SEARCH_AVAILABLE:
        return

    idx = get_search_index()
    if idx is None:
        return

    try:
        status = idx.status()
        if status.get("indexed_documents", 0) == 0:
            # Index is empty - build it
            docs_root = resolve_docs_root()
            # Include source code if enabled
            code_roots = [Path.cwd()] if SOURCE_INDEXING_ENABLED else []
            idx.build(docs_root, code_roots=code_roots)
            doc_types = status.get("document_types", {})
            print(f"[attnroute] Built search index with {idx.status()['indexed_documents']} docs", file=sys.stderr)
            if SOURCE_INDEXING_ENABLED:
                code_count = doc_types.get("code", 0)
                print(f"[attnroute] Source code indexing: {code_count} files indexed", file=sys.stderr)
    except Exception as e:
        print(f"[attnroute] Search index build failed: {e}", file=sys.stderr)

# Try to import file predictor with lazy initialization (optional prefetching)
_predictor_imports, _PREDICTOR_IMPORTABLE = try_import(
    "attnroute.predictor", "predictor", ["FilePredictor"]
)
if _PREDICTOR_IMPORTABLE:
    FilePredictor = _predictor_imports["FilePredictor"]
    _predictor_loader = LazyLoader(lambda: FilePredictor())
    PREDICTOR_AVAILABLE = True
else:
    _predictor_loader = None
    PREDICTOR_AVAILABLE = False

def get_predictor():
    """Get the lazily-initialized FilePredictor instance."""
    if _predictor_loader is None:
        return None
    return _predictor_loader.get()

# Try to import repo mapper for symbol-level context (Aider-style)
try:
    from attnroute.repo_map import RepoMapper
    REPO_MAP_AVAILABLE = True
except ImportError:
    try:
        from repo_map import RepoMapper
        REPO_MAP_AVAILABLE = True
    except ImportError:
        RepoMapper = None
        REPO_MAP_AVAILABLE = False

# Try to import outliner for source code outline extraction
try:
    from attnroute.outliner import extract_outline
    OUTLINER_AVAILABLE = True
except ImportError:
    try:
        from outliner import extract_outline
        OUTLINER_AVAILABLE = True
    except ImportError:
        extract_outline = None
        OUTLINER_AVAILABLE = False

# Global repo mapper (lazily initialized)
_repo_mapper = None
_repo_mapper_project = None

def get_repo_mapper(project_root: str = None):
    """Get or create repo mapper for current project."""
    global _repo_mapper, _repo_mapper_project
    if not REPO_MAP_AVAILABLE:
        return None

    # Detect project root from CWD if not specified
    if project_root is None:
        project_root = str(Path.cwd())

    # Reuse if same project
    if _repo_mapper and _repo_mapper_project == project_root:
        return _repo_mapper

    try:
        _repo_mapper = RepoMapper(project_root, max_files=REPO_MAP_MAX_FILES)
        _repo_mapper.index(verbose=False)
        _repo_mapper_project = project_root
        return _repo_mapper
    except Exception as e:
        print(f"[attnroute] Repo map init failed: {e}", file=sys.stderr)
        return None

# ═══ networkx AND THE CO-ACTIVATION GRAPH ARE BUILT ON FIRST USE ═══════════════════════
#
# WARNING: THIS MODULE IS THE UserPromptSubmit HOOK. Importing networkx costs 840 ms and
#   building the co-activation graph was done AT IMPORT TIME (see the end of this section's
#   old line: `_coactivation_graph = build_coactivation_graph(...)`), so every prompt paid
#   for a graph that only transitive co-activation reads.
#
#   `find_spec` answers "is networkx installed?" without executing it, so NETWORKX_AVAILABLE
#   means what it always meant.
NETWORKX_AVAILABLE = _spec("networkx")

nx = None


def _nx():
    """networkx, imported on first use. None when unavailable."""
    global nx
    if nx is None and NETWORKX_AVAILABLE:
        try:
            import networkx as _module
            nx = _module
        except ImportError:
            return None
    return nx


# Co-activation graph (built from CO_ACTIVATION dict using networkx), on first use.
_coactivation_graph = None
_coactivation_built = False


def _coact_graph():
    """The co-activation graph, built once, on demand."""
    global _coactivation_graph, _coactivation_built
    if not _coactivation_built:
        _coactivation_built = True
        if NETWORKX_AVAILABLE:
            try:
                _coactivation_graph = build_coactivation_graph(CO_ACTIVATION)
            except Exception:
                _coactivation_graph = None
    return _coactivation_graph

# ============================================================================
# DOCS ROOT RESOLUTION
# ============================================================================

# Cache for resolve_docs_root() to avoid repeated glob operations
_docs_root_cache: Path | None = None
_docs_root_checked: bool = False

#: Directories under a `.claude` root that are machine-generated and cannot hold corpus
#: docs. `projects/` alone holds the transcripts -- three of them were 322, 299 and 269 MB
#: when this was written -- and walking it to answer "are there any .md files here?" cost
#: 10,736 `scandir` calls and 5.7 s of the UserPromptSubmit hook.
#:
#: Deliberately NOT pruned: skills, memory, memory-archive, plugins, backups. Those can
#: legitimately hold markdown a user wrote, and pruning them could change which root is
#: chosen -- a speed-up that quietly alters the answer is not a speed-up.
CORPUS_PRUNE_DIRS = frozenset({
    "projects", "file-history", "shell-snapshots", "paste-cache", "cache", "caches",
    "downloads", "todos", "statsig", "telemetry", "sessions", "session-env", "debug",
    "ide", "daemon", "jobs", "tasks", ".git", "node_modules", "__pycache__", "venv",
    ".venv", "site-packages",
})

#: Stop after this many directories even so. A bound that is never reached still has to
#: exist, because the cost of being wrong here is paid in front of the user's prompt.
CORPUS_WALK_DIR_LIMIT = 4000



from attnroute.router_config import (  # noqa: E402, F401
    COACTIVATION_BOOST,
    CONFIDENT_HOT_MIN_STREAK,
    CONFIDENT_HOT_THRESHOLD,
    DECAY_RATES,
    DEMOTED_FILE_PENALTY,
    GLOBAL_STATE,
    HINT_MAX_FILES,
    HINT_THRESHOLD,
    HISTORY_FILE,
    HOT_THRESHOLD,
    KEYWORD_BOOST,
    LEGACY_PROJECT_STATE,
    LOG_KEEP_SIZE_BYTES,
    LOG_MAX_SIZE_BYTES,
    MAX_HISTORY_DAYS,
    MAX_HOT_FILES,
    MAX_TOTAL_CHARS,
    MAX_TRACKED_SOURCE_FILES,
    MAX_WARM_FILES,
    MIN_KEYWORD_MATCHES,
    MIN_SEMANTIC_SCORE,
    NOTIFICATION_MAX_CHARS,
    NOTIFICATION_MAX_HOT_FILES,
    NOTIFICATION_MAX_WARM_FILES,
    NOTIFICATION_SHORT_PROMPT_THRESHOLD,
    PINNED_FILE_FLOOR_BOOST,
    PINNED_FILES,
    PREDICTIVE_PREWARM_CONFIDENCE_SCALE,
    PREDICTIVE_PREWARM_MARGIN,
    PREDICTIVE_PREWARM_MAX_BOOST,
    PREDICTIVE_PREWARM_TOP_K,
    REPO_MAP_MAX_FILES,
    REPO_MAP_TOKEN_BUDGET,
    SELECTION_CONFIDENCE,
    SEMANTIC_BOOST_WEIGHT,
    SEMANTIC_SEARCH_TOP_K,
    SHORT_KEYWORD_LENGTH,
    SOURCE_EXCLUDED_DIRS,
    SOURCE_EXTENSIONS,
    SOURCE_INDEXING_ENABLED,
    SOURCE_MAX_CHARS,
    SOURCE_MAX_FILE_SIZE,
    SOURCE_MAX_HOT_FILES,
    SOURCE_MAX_WARM_FILES,
    STATE_DIR,
    TRANSITIVE_COACT_BOOST,
    WARM_COMPRESSION_MAX_CHARS,
    WARM_HEADER_LINES,
    WARM_THRESHOLD,
    _DEFAULT_CO_ACTIVATION,
    _DEFAULT_KEYWORDS,
    _build_compiled_keywords,
    _drop_absent_docs,
    _evict_lowest_source,
    _is_doc_file,
    _is_source_file,
    _json_safe,
    _within_root,
    build_bidirectional_coactivation,
    count_markdown,
    get_decay_rate,
    get_state_file,
    load_keyword_config,
    load_state,
    project_slug,
    resolve_docs_root,
    save_state,
)
from attnroute.router_render import (  # noqa: E402, F401
    _cache_sort_key,
    _directory_of,
    _get_source_outline,
    _get_source_summary,
    build_context_output,
    compress_warm,
    extract_warm_header,
    get_full_content,
    get_tier,
    select_diverse_files,
)
from attnroute.router_telemetry import (  # noqa: E402, F401
    append_history,
    compute_transitions,
    load_telemetry_overrides,
    measure_claude_md,
    measure_pool_size,
    record_turn_telemetry,
    strip_notifications,
)

# Load actual configuration (from keywords.json or fallback to defaults)
KEYWORDS, CO_ACTIVATION, _LOADED_PINNED, CORPUS_ROOT = load_keyword_config()




KEYWORDS, _LOADED_PINNED, _ABSENT_DOCS = _drop_absent_docs(KEYWORDS, _LOADED_PINNED, CORPUS_ROOT)
if _ABSENT_DOCS:
    print(f"[attnroute] {len(_ABSENT_DOCS)} of "
          f"{len(KEYWORDS) + len(_ABSENT_DOCS)} corpus documents do not exist under "
          f"{CORPUS_ROOT} and were dropped: {', '.join(sorted(_ABSENT_DOCS)[:5])}"
          f"{' ...' if len(_ABSENT_DOCS) > 5 else ''}", file=sys.stderr)
    if not KEYWORDS:
        print("[attnroute] the corpus is EMPTY after dropping absent documents -- nothing will "
              "be routed. This is reported rather than silent: a phantom corpus looks exactly "
              "like a quiet one.", file=sys.stderr)

# Override hardcoded PINNED_FILES with config-loaded ones if available
if _LOADED_PINNED:
    PINNED_FILES = _LOADED_PINNED




CO_ACTIVATION = build_bidirectional_coactivation(CO_ACTIVATION)

# Merge learned co-activation from the intelligence engine (scoped to current repo)
if LEARNER_AVAILABLE:
    _learner_instance = get_learner()
    if _learner_instance is not None:  # C2: Guard against None if Learner init fails
        _repo_id = _current_repo_id()
        _learned_coact = _learner_instance.get_learned_coactivation(repo_id=_repo_id)
        for source, targets in _learned_coact.items():
            if source not in CO_ACTIVATION:
                CO_ACTIVATION[source] = []
            for t in targets:
                if t not in CO_ACTIVATION[source]:
                    CO_ACTIVATION[source].append(t)

# Build networkx graph for transitive co-activation (2-hop relationships)
def build_coactivation_graph(co_act: dict):
    """Build networkx graph for transitive co-activation queries."""
    global _coactivation_graph
    if not NETWORKX_AVAILABLE:
        return None

    G = _nx().Graph()
    for source, targets in co_act.items():
        G.add_node(source)
        for target in targets:
            G.add_edge(source, target, weight=1.0)

    _coactivation_graph = G
    return G

def get_transitive_coactivation(activated_files: set[str], max_hops: int = 2) -> dict[str, float]:
    """
    Get transitively co-activated files up to max_hops away.

    Returns: dict of {file_path: boost_score} where boost decays with distance
    """
    if not NETWORKX_AVAILABLE or _coact_graph() is None:
        return {}

    transitive = {}
    for source in activated_files:
        if source not in _coactivation_graph:
            continue

        # BFS to find files within max_hops
        try:
            lengths = _nx().single_source_shortest_path_length(
                _coact_graph(), source, cutoff=max_hops)
            for target, distance in lengths.items():
                if target == source or target in activated_files:
                    continue
                # Decay boost by distance: hop 1 = COACTIVATION_BOOST, hop 2 = TRANSITIVE_COACT_BOOST
                if distance == 1:
                    boost = COACTIVATION_BOOST
                else:
                    boost = TRANSITIVE_COACT_BOOST / distance
                # Take max if file reachable from multiple sources
                transitive[target] = max(transitive.get(target, 0), boost)
        except _nx().NetworkXError:
            continue

    return transitive

# Initialize the graph
# (built on first use by _coact_graph(); see the networkx section above)

# Keyword weights placeholder (learner.boost_scores() handles learned associations instead)
_KEYWORD_WEIGHTS: dict[str, float] = {}

# ============================================================================
# COMPILED KEYWORD REGEX (performance optimization)
# Pre-compile one regex per file path. Replaces ~200 regex ops/turn with ~24.
# ============================================================================


_COMPILED_KEYWORDS: dict[str, re.Pattern] = _build_compiled_keywords(KEYWORDS)

# ============================================================================
# STATE MANAGEMENT
# ============================================================================



def keyword_matches(keyword: str, text: str) -> bool:
    """Match keyword with word boundaries for short words to prevent false positives."""
    if len(keyword) <= SHORT_KEYWORD_LENGTH:
        return bool(re.search(r'\b' + re.escape(keyword) + r'\b', text))
    return keyword in text


def _keyword_activate(state: dict, prompt_lower: str, directly_activated: set[str]):
    """Keyword-based activation using compiled regex (fallback path)."""
    for path in KEYWORDS:
        if path in _COMPILED_KEYWORDS:
            # Fast path: single compiled regex search
            if _COMPILED_KEYWORDS[path].search(prompt_lower):
                state["scores"][path] = KEYWORD_BOOST
                directly_activated.add(path)
        else:
            # Fallback: individual keyword matching (rarely used)
            keywords = KEYWORDS[path]
            if any(keyword_matches(kw, prompt_lower) for kw in keywords):
                state["scores"][path] = KEYWORD_BOOST
                directly_activated.add(path)


def _extract_file_refs(prompt: str) -> list[str]:
    """Extract potential file references from a prompt.

    Finds explicit filenames (e.g., 'context_router.py', 'src/models.py')
    and snake_case identifiers that might match filenames.
    """
    refs = []
    # Explicit filenames with extensions
    refs += re.findall(
        r'[\w./\\-]+\.(?:py|js|ts|tsx|jsx|go|rs|java|c|cpp|h|rb|php|swift|kt|md|json|yaml|yml|toml)',
        prompt
    )
    # snake_case identifiers (e.g., "context_router", "session_replay")
    refs += re.findall(r'\b[a-z][a-z0-9]*(?:_[a-z0-9]+){1,}\b', prompt)
    # CamelCase identifiers → convert to snake_case for matching
    # (e.g., "FilePredictor" → "file_predictor" matches predictor.py)
    camel_matches = re.findall(r'\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b', prompt)
    for cm in camel_matches:
        snake = re.sub(r'([A-Z])', r'_\1', cm).lower().lstrip('_')
        refs.append(snake)
    return refs


# Continuation prompt detection
_CONTINUATION_WORDS = {
    "yes", "yep", "yeah", "ok", "okay", "sure", "go", "do", "continue",
    "proceed", "agreed", "correct", "right", "exactly", "perfect",
    "awesome", "great", "good", "nice", "cool", "fine", "thanks",
    "dude", "love", "both", "all", "apply", "ship", "send", "run",
    "sorry", "please", "ahead", "hell", "fuck", "damn", "shit",
    "make", "it", "them", "that", "this", "the", "lgtm", "sweet",
    "keep", "going", "beautiful", "thorough", "just", "now",
}
_MAX_CONTINUATION_LENGTH = 60  # Prompts shorter than this may be continuations


def _is_continuation_prompt(prompt: str) -> bool:
    """Detect if a prompt is a short continuation/approval of prior context."""
    stripped = prompt.strip().rstrip(".!?,")
    if len(stripped) > _MAX_CONTINUATION_LENGTH:
        return False
    words = set(re.findall(r'[a-z]+', stripped.lower()))
    # If most words are continuation words, it's a follow-up
    if not words:
        return True
    continuation_ratio = len(words & _CONTINUATION_WORDS) / len(words)
    return continuation_ratio >= 0.5


def _build_effective_prompt(prompt: str, history: list[str]) -> str:
    """Build an enriched prompt by prepending context from prior turns.

    For continuation prompts ("yes go ahead", "fix them"), BM25 needs
    the context from what was previously discussed.
    """
    if not history:
        return prompt
    if not _is_continuation_prompt(prompt):
        return prompt
    # Prepend last 1-2 substantial prompts (skip other continuations)
    context_parts = []
    for prev in reversed(history):
        if not _is_continuation_prompt(prev) and len(prev) > 20:
            context_parts.append(prev)
            if len(context_parts) >= 2:
                break
    if not context_parts:
        return prompt
    context = " ".join(reversed(context_parts))
    return f"{context} {prompt}"


def _activate_by_filename(state: dict, prompt: str, directly_activated: set[str]):
    """Activate files that are directly referenced by name in the prompt."""
    file_refs = _extract_file_refs(prompt)
    if not file_refs:
        return

    idx = get_search_index()
    if idx is None:
        return

    try:
        all_paths = idx.get_all_paths()
    except Exception:
        return

    for ref in file_refs:
        ref_lower = ref.lower().replace("\\", "/")
        ref_basename = Path(ref_lower).name

        for path in all_paths:
            path_lower = path.lower()
            path_basename = Path(path_lower).name

            # Exact basename match (e.g., "context_router.py" → "context_router.py")
            if ref_basename and path_basename == ref_basename:
                state.setdefault("scores", {})[path] = max(state["scores"].get(path, 0), KEYWORD_BOOST)
                state.setdefault("consecutive_turns", {})[path] = state.get("consecutive_turns", {}).get(path, 0)
                directly_activated.add(path)
                continue

            # Name without extension match (e.g., "context_router" → "context_router.py")
            ref_stem = ref_lower.rsplit(".", 1)[0] if "." in ref_lower else ref_lower
            path_stem = path_lower.rsplit(".", 1)[0] if "." in path_lower else path_lower
            if ref_stem and (path_stem.endswith("/" + ref_stem) or path_stem == ref_stem):
                state.setdefault("scores", {})[path] = max(state["scores"].get(path, 0), KEYWORD_BOOST)
                state.setdefault("consecutive_turns", {})[path] = state.get("consecutive_turns", {}).get(path, 0)
                directly_activated.add(path)


def observe_tool_calls(state: dict, tool_calls: list[dict],
                       project_dir: str = None) -> dict:
    """Update attention state based on files Claude actually accessed.

    Called after Claude finishes responding. Boosts accessed files
    and learns co-access patterns for future predictions.

    Args:
        state: Current attention state
        tool_calls: List of tool call dicts with 'name' and 'input' keys
        project_dir: Project root for path normalization (optional)

    Returns:
        Updated state dict
    """
    accessed_files = set()
    cwd = project_dir or str(Path.cwd())
    cwd_normalized = cwd.replace("\\", "/").rstrip("/")

    for tc in tool_calls:
        tool_name = tc.get("name", "")
        tool_input = tc.get("input", {})

        # Extract file path and determine signal strength
        file_path = None
        boost = 0.7  # Default: strong signal (Read/Edit/Write)
        if tool_name in ("Read", "Edit", "Write", "MultiEdit"):
            file_path = tool_input.get("file_path")
            boost = 0.75  # Direct file access — strongest signal
        elif tool_name in ("Grep", "grep"):
            file_path = tool_input.get("path")
            boost = 0.4  # Directory search — moderate signal (searching, not reading)
        elif tool_name in ("Glob", "glob"):
            file_path = tool_input.get("path")
            boost = 0.3  # File pattern search — weaker signal

        if file_path:
            # Normalize to forward slashes and make relative to project
            rel = file_path.replace("\\", "/")
            if rel.lower().startswith(cwd_normalized.lower()):
                rel = rel[len(cwd_normalized):].lstrip("/")
            # Remove drive letter on Windows
            if len(rel) > 2 and rel[1] == ":":
                rel = rel[2:].lstrip("/")

            accessed_files.add(rel)
            state.setdefault("scores", {})[rel] = max(state["scores"].get(rel, 0), boost)
            if boost >= 0.7:  # Only count direct access for streak tracking
                state.setdefault("consecutive_turns", {})[rel] = (
                    state.get("consecutive_turns", {}).get(rel, 0) + 1
                )

    # Learn co-access: files used together get co-activation edges
    accessed_list = list(accessed_files)
    for i, a in enumerate(accessed_list):
        for b in accessed_list[i + 1:]:
            if a in CO_ACTIVATION:
                if b not in CO_ACTIVATION[a]:
                    CO_ACTIVATION[a].append(b)
            else:
                CO_ACTIVATION[a] = [b]
            if b in CO_ACTIVATION:
                if a not in CO_ACTIVATION[b]:
                    CO_ACTIVATION[b].append(a)
            else:
                CO_ACTIVATION[b] = [a]

    # Persist co-access edges through the learner (scoped per repository)
    if len(accessed_list) >= 2 and LEARNER_AVAILABLE:
        try:
            learner = get_learner()
            if learner is not None:
                learner.record_coactivation(accessed_list, repo_id=_current_repo_id())
        except Exception:
            pass  # Never crash the Stop hook

    return state


def update_attention(state: dict, prompt: str) -> tuple[dict, set[str]]:
    """
    Update attention scores based on prompt content.
    Returns updated state and set of directly activated files.

    Pipeline:
      1. Decay all scores
      1.5. Direct filename activation from prompt
      2. Semantic search (if available) OR keyword activation (fallback)
      3. Learned association boost
      4. Co-activation boost (direct + transitive via graph)
      5. Pinned file floor
      6. Demoted file penalty
      7. Update streak counters
    """
    # Ensure search index is built (lazy initialization)
    if state.get("turn_count", 0) == 0:
        ensure_search_index_built()

    # Rolling prompt context: enrich short/continuation prompts
    # with context from previous turns so BM25 has something to match
    prompt_history = state.get("prompt_history", [])
    effective_prompt = _build_effective_prompt(prompt, prompt_history)
    prompt_history.append(prompt[:200])  # Cap stored length
    state["prompt_history"] = prompt_history[-3:]  # Keep last 3

    prompt_lower = effective_prompt.lower()
    directly_activated: set[str] = set()

    # Ensure consecutive_turns dict exists (backwards compat with old state files)
    if "consecutive_turns" not in state:
        state["consecutive_turns"] = {path: 0 for path in state.get("scores", {})}

    # Phase 1: Decay all scores
    for path in state["scores"]:
        decay = get_decay_rate(path)
        state["scores"][path] *= decay

    # Phase 1.5: Direct filename activation from prompt
    _activate_by_filename(state, prompt, directly_activated)

    # Phase 2: Semantic search (if available) OR keyword activation
    # Use effective_prompt (enriched with history for continuations)
    # For continuation prompts, reduce BM25 influence so recency dominates
    is_continuation = _is_continuation_prompt(prompt)
    search_weight = SEMANTIC_BOOST_WEIGHT * (0.5 if is_continuation else 1.0)
    if SEARCH_AVAILABLE and get_search_index():
        try:
            results = get_search_index().query(effective_prompt, top_k=SEMANTIC_SEARCH_TOP_K)
            for path, relevance in results:
                # Only activate if above minimum semantic score
                if relevance >= MIN_SEMANTIC_SCORE:
                    boost = min(1.0, relevance * search_weight)
                    # If path is already in state, update if higher
                    if path in state["scores"]:
                        if boost > state["scores"][path]:
                            state["scores"][path] = boost
                            directly_activated.add(path)
                    else:
                        # Dynamically add source files found by search
                        # This allows state to grow organically as user works
                        if _is_source_file(path) and SOURCE_INDEXING_ENABLED:
                            # Check if we're at capacity for tracked source files
                            source_count = sum(1 for p in state["scores"] if _is_source_file(p))
                            if source_count < MAX_TRACKED_SOURCE_FILES:
                                state["scores"][path] = boost
                                state["consecutive_turns"][path] = 0
                                directly_activated.add(path)
                            else:
                                # Evict lowest-score source file to make room
                                _evict_lowest_source(state, path, boost)
                                if path in state["scores"]:
                                    directly_activated.add(path)
        except Exception as e:
            # Fallback to keyword activation if search fails
            print(f"[attnroute] Search query failed, using keyword fallback: {e}", file=sys.stderr)
            _keyword_activate(state, prompt_lower, directly_activated)
    else:
        # No search available - use keyword activation
        _keyword_activate(state, prompt_lower, directly_activated)

    # Phase 2.5: Learned association boost (from intelligence engine)
    if LEARNER_AVAILABLE:
        learner = get_learner()
        if learner is not None:
            state["scores"] = learner.boost_scores(effective_prompt, state["scores"])

    # Phase 2.7: Intent-based boost (semantic intent shortcuts)
    try:
        from attnroute.intent_map import boost_by_intent, detect_intent
        intents = detect_intent(effective_prompt)
        if intents:
            state["scores"] = boost_by_intent(intents, state["scores"], state)
    except ImportError:
        pass

    # Phase 3: Co-activation boost (direct neighbors)
    for activated_path in directly_activated:
        if activated_path in CO_ACTIVATION:
            for related_path in CO_ACTIVATION[activated_path]:
                if related_path in state["scores"]:
                    current = state["scores"][related_path]
                    state["scores"][related_path] = min(1.0, current + COACTIVATION_BOOST)

    # Phase 3.5: Transitive co-activation (2-hop neighbors via graph)
    if NETWORKX_AVAILABLE and _coact_graph() is not None:
        transitive_boosts = get_transitive_coactivation(directly_activated, max_hops=2)
        for path, boost in transitive_boosts.items():
            if path in state["scores"]:
                current = state["scores"][path]
                # Only apply if file isn't already activated
                if current < WARM_THRESHOLD:
                    state["scores"][path] = min(1.0, current + boost)

    # Phase 3.6: Import graph boost
    # Files that import/are imported by activated files get a boost.
    # Built once on turn 0 and cached in state.
    import_graph = state.get("import_graph")
    if import_graph is None and state.get("turn_count", 0) == 0:
        try:
            from attnroute.warmup import _build_import_graph
            import_graph = _build_import_graph(Path.cwd())
            # Build reverse graph (importers of each file)
            reverse_graph: dict[str, set[str]] = {}
            for src, imports in import_graph.items():
                for imp in imports:
                    reverse_graph.setdefault(imp, set()).add(src)
            # WARNING: THE SETS MUST BECOME LISTS, AND THIS LINE IS WHY NOTHING WORKED.
            #   `_build_import_graph` returns dict[str, set[str]]. The reverse graph below
            #   was converted; this one was stored raw, so `json.dumps` in `save_state`
            #   raised `TypeError: Object of type set is not JSON serializable` -- on EVERY
            #   TURN, at the very end of the hook, after all the work was done.
            #
            #   Two consequences, both invisible:
            #     * state was NEVER saved, so every score and every decay was discarded;
            #     * `turn_count` stayed 0, which is the condition guarding this block, so
            #       the import graph was rebuilt from a full filesystem walk every turn.
            #
            #   The crash and the repeated expensive walk were the same bug. Sorted rather
            #   than list() so the saved state is stable and diffable.
            state["import_graph"] = {k: sorted(v) for k, v in import_graph.items()}
            state["import_graph_reverse"] = {k: sorted(v) for k, v in reverse_graph.items()}
        except Exception as exc:
            # Not swallowed: an exception here used to leave an empty graph and no trace,
            # which is indistinguishable from a project that has no imports.
            print(f"[attnroute] import graph unavailable: {exc!r}", file=sys.stderr)
            state["import_graph"] = {}
            state["import_graph_reverse"] = {}
            import_graph = {}
    if import_graph:
        reverse = state.get("import_graph_reverse", {})
        for activated_path in directly_activated:
            # Boost files that the activated file imports
            for imported in import_graph.get(activated_path, set()):
                if imported in state["scores"]:
                    current = state["scores"][imported]
                    state["scores"][imported] = min(1.0, current + 0.15)
            # Boost files that import the activated file
            for importer in reverse.get(activated_path, []):
                if importer in state["scores"]:
                    current = state["scores"][importer]
                    state["scores"][importer] = min(1.0, current + 0.10)

    # Phase 3.7: Git co-change boost
    # Files that are historically changed together get mutual boost
    # Only boost partners that already have non-zero scores (evidence of relevance)
    cochange = state.get("cochange_graph")
    if cochange is None and state.get("turn_count", 0) == 0:
        try:
            from attnroute.warmup import build_cochange_graph
            cochange = build_cochange_graph(Path.cwd(), max_commits=150)
            state["cochange_graph"] = cochange
        except Exception:
            state["cochange_graph"] = {}
            cochange = {}
    if cochange:
        for activated_path in directly_activated:
            partners = cochange.get(activated_path, [])
            for partner, strength in partners:
                current = state["scores"].get(partner, 0)
                # Only boost files that already have some signal (non-zero score)
                if current > 0.01:
                    boost = min(0.2, strength * 0.25)
                    state["scores"][partner] = min(
                        1.0, current + boost
                    )

    # Phase 3.8: Test-source pairing
    # When a source file is activated, boost its test file and vice versa
    # Pre-build name→path lookup for O(1) matching instead of O(n) per file
    _name_to_path: dict[str, str] = {}
    for _p in state["scores"]:
        _n = Path(_p).name
        if _n not in _name_to_path:
            _name_to_path[_n] = _p

    for activated_path in directly_activated:
        basename = Path(activated_path).stem
        ext = Path(activated_path).suffix
        if not ext:
            continue
        if basename.startswith("test_"):
            target_name = basename[5:] + ext
        else:
            target_name = f"test_{basename}{ext}"

        target_path = _name_to_path.get(target_name)
        if target_path:
            current = state["scores"][target_path]
            state["scores"][target_path] = min(1.0, current + 0.20)

    # Phase 4: Pinned file floor
    for pinned in PINNED_FILES:
        if pinned in state["scores"]:
            state["scores"][pinned] = max(state["scores"][pinned], WARM_THRESHOLD + PINNED_FILE_FLOOR_BOOST)

    # Phase 5: Apply demoted file penalty from telemetry overrides
    if TELEMETRY_LIB_AVAILABLE:
        try:
            proj_overrides = load_project_overrides()
            demoted = proj_overrides.get("demoted_files", [])
            for path in demoted:
                if path in state["scores"] and path not in directly_activated:
                    state["scores"][path] *= DEMOTED_FILE_PENALTY
        except Exception:
            pass

    # Phase 5.5: Predictive pre-warming (boost predicted files if currently COLD)
    predictor = get_predictor() if PREDICTOR_AVAILABLE else None
    if predictor:
        try:
            active_files = [p for p, s in state["scores"].items() if s >= WARM_THRESHOLD]
            predictions = predictor.predict_with_prompt(
                prompt, active_files, top_k=PREDICTIVE_PREWARM_TOP_K
            )
            for path, prob in predictions:
                if path in state["scores"]:
                    current = state["scores"][path]
                    if current < WARM_THRESHOLD:  # Only pre-warm COLD files
                        boost = min(PREDICTIVE_PREWARM_MAX_BOOST, prob * PREDICTIVE_PREWARM_CONFIDENCE_SCALE)
                        state["scores"][path] = min(WARM_THRESHOLD - PREDICTIVE_PREWARM_MARGIN, current + boost)
        except Exception:
            pass

    # Phase 6: Update consecutive_turns counters for prompt cache stability
    # Files that are HOT or WARM this turn increment their streak.
    # Files that drop to COLD are removed to prevent unbounded growth.
    for path, score in state["scores"].items():
        tier = get_tier(score)
        if tier in ("HOT", "WARM"):
            state["consecutive_turns"][path] = state["consecutive_turns"].get(path, 0) + 1
        else:
            state["consecutive_turns"].pop(path, None)

    # Prune stale entries for files no longer in scores
    stale_keys = [k for k in state["consecutive_turns"] if k not in state["scores"]]
    for k in stale_keys:
        del state["consecutive_turns"][k]

    state["turn_count"] = state.get("turn_count", 0) + 1
    return state, directly_activated


# ============================================================================
# CONTENT EXTRACTION
# ============================================================================



def emit_injection(output: str, stats: dict, observe_only_mode: bool) -> bool:
    """Write the injection to stdout, or suppress it. -> whether it was emitted.

    ⚠ OBSERVE-ONLY SUPPRESSES THE EMISSION AND NOTHING ELSE. Everything that produces
      `output` -- scoring, selection, tiering -- has already run by the time this is called, so
      the turn record remains a true statement of what WOULD have been sent. A session in this
      mode is an honest 100% held-out baseline arm, not a session with the router switched off.

    ⚠ AND THE NOTICE GOES TO stderr. stdout IS THE INJECTION CHANNEL: a notice printed there
      would itself become context, which is the one thing this mode exists to prevent.

    This is a named function rather than a branch inside `main()` because the branch could only
    be exercised by running the whole hook in a subprocess -- measured at about 50 s per
    invocation, and still dependent on a corpus fixture that scores HOT. The decision is worth
    a seam.
    """
    if not (stats.get("hot", 0) > 0 or stats.get("warm", 0) > 0):
        return False
    if observe_only_mode:
        print(f"[attnroute] OBSERVE-ONLY: {stats.get('hot', 0)} hot + "
              f"{stats.get('warm', 0)} warm ({len(output)} chars) computed and logged, "
              f"NOT injected", file=sys.stderr)
        return False
    print(output)
    return True



def main():
    """
    Main entry point for Claude Code hook.
    Reads JSON from stdin, outputs tiered context to stdout.
    """
    # WARNING: A HOOK MAKES NO NETWORK CALL, EVER. Profiling this path found 2.32 s in
    #   `load_verify_locations` and `huggingface_hub`/`model2vec`/`httpcore`/`ssl` all
    #   loaded: the search index builds a model2vec model, which reaches out to Hugging
    #   Face. That is egress from the user's machine on every prompt, it is most of the
    #   remaining latency, and it is a hang waiting for a bad network in front of the
    #   user's prompt. `lock_down` sets the offline variables and refuses non-local
    #   connects. It is called HERE rather than at module import because this module is
    #   also importable as a library, and a library has no business patching sockets.
    from attnroute.no_egress import lock_down
    lock_down()
    global MAX_HOT_FILES, MAX_WARM_FILES, MAX_TOTAL_CHARS  # C1: Allow modification in notification clamping

    # Parse input - use safe_read_stdin to prevent memory exhaustion DoS
    raw_input = safe_read_stdin()
    try:
        input_data = json.loads(raw_input)
        if not isinstance(input_data, dict):
            # Valid JSON but not a dict - treat as prompt
            prompt = raw_input
        else:
            prompt = input_data.get("prompt", "")
    except (json.JSONDecodeError, ValueError):
        # Fallback: treat entire stdin as prompt
        prompt = raw_input

    if not prompt.strip():
        return

    # === TELEMETRY: Strip notifications before keyword matching ===
    prompt, was_notification = strip_notifications(prompt)
    if not prompt.strip():
        # Pure notification with no user text — skip routing entirely
        record_turn_telemetry("", True, {"hot": 0, "warm": 0, "cold": 0}, set(), {"scores": {}, "turn_count": 0}, 0)
        return

    # === TELEMETRY: Load auto-tuned parameter overrides ===
    load_telemetry_overrides()

    # === FIX: Clamp injection for notification-mixed prompts ===
    # Short residual text after notification strip = likely system text, not a real query
    if was_notification and len(prompt) < NOTIFICATION_SHORT_PROMPT_THRESHOLD:
        MAX_HOT_FILES = min(MAX_HOT_FILES, NOTIFICATION_MAX_HOT_FILES)
        MAX_WARM_FILES = min(MAX_WARM_FILES, NOTIFICATION_MAX_WARM_FILES)
        MAX_TOTAL_CHARS = min(MAX_TOTAL_CHARS, NOTIFICATION_MAX_CHARS)

    # Determine docs root with proper priority order
    # Priority 1: Explicit CONTEXT_DOCS_ROOT environment variable
    # Priority 2: Project-local .claude/ (if exists with .md files)
    # Priority 3: Global ~/.claude/
    #
    # ⚠ ONE RESOLUTION. `CORPUS_ROOT` is the directory the keyword config came from, so the
    #   documents named in it are looked for where they were named. `resolve_docs_root()` is
    #   the fallback for the NO-CONFIG case only -- two independent chains is what let a
    #   corpus be named from one root and searched under another (#10: "0 of 23 files exist").
    docs_root = CORPUS_ROOT if CORPUS_ROOT is not None else resolve_docs_root()

    # Load state
    state_file = get_state_file()
    prev_state = load_state(state_file)  # Keep copy before mutation
    state = copy.deepcopy(prev_state)  # Deep copy for modification

    # Auto-warmup on first turn of session
    if state.get("turn_count", 0) == 0 and not state.get("warmup_applied"):
        try:
            from attnroute.warmup import build_warmup_state
            warmup = build_warmup_state(str(Path.cwd()), quick=True)
            warmup_scores = warmup.get("scores", {})
            for path, warmup_score in warmup_scores.items():
                current = state.get("scores", {}).get(path, 0)
                if warmup_score > current:
                    state.setdefault("scores", {})[path] = warmup_score
                    state.setdefault("consecutive_turns", {})[path] = 0
            state["warmup_applied"] = True
            print(f"[attnroute] Auto-warmup: {len(warmup_scores)} files pre-warmed", file=sys.stderr)
        except Exception as e:
            print(f"[attnroute] Auto-warmup failed: {e}", file=sys.stderr)

    # Update attention based on prompt
    state, activated = update_attention(state, prompt)

    # === PLUGIN: on_prompt_pre ===
    if PLUGINS_AVAILABLE:
        for plugin in get_plugins():
            try:
                prompt, should_continue = plugin.on_prompt_pre(prompt, state)
                if not should_continue:
                    return
            except Exception as e:
                print(f"[attnroute] Plugin {getattr(plugin, 'name', 'unknown')}.on_prompt_pre failed: {e}", file=sys.stderr)

    # Build output
    output, stats = build_context_output(state, docs_root)
    stats["total_chars"] = len(output)  # Add total chars to stats

    # === PLUGIN: on_prompt_post ===
    if PLUGINS_AVAILABLE:
        for plugin in get_plugins():
            try:
                additional = plugin.on_prompt_post(prompt, output, state)
                if additional:
                    output = output + additional
            except Exception as e:
                print(f"[attnroute] Plugin {getattr(plugin, 'name', 'unknown')}.on_prompt_post failed: {e}", file=sys.stderr)

    # Append to history log (before save, so turn_count is correct)
    append_history(state, prev_state, activated, prompt, stats)

    # Save state for next turn
    save_state(state_file, state)

    # Compact debug log (one-liner per turn, with size rotation)
    log_file = Path.home() / ".claude" / "context_injection.log"
    try:
        # Rotate log when it exceeds max size (using seek for efficiency)
        if log_file.exists() and log_file.stat().st_size > LOG_MAX_SIZE_BYTES:
            with open(log_file, 'rb') as f:
                f.seek(-LOG_KEEP_SIZE_BYTES, 2)  # Seek from end
                content = f.read()
            log_file.write_bytes(content)

        with open(log_file, "a", encoding='utf-8') as f:
            f.write(f"[{datetime.now().isoformat()[:19]}] T{state['turn_count']} "
                    f"H={stats['hot']} W={stats['warm']} C={stats['cold']} "
                    f"chars={len(output)} notif={was_notification} "
                    f"activated={','.join(activated) or 'none'}\n")
    except Exception:
        pass

    # Rotate attention_history.jsonl every 100 turns
    if TELEMETRY_LIB_AVAILABLE and state.get("turn_count", 0) % 100 == 0:
        try:
            rotate_jsonl(HISTORY_FILE, 1000)
        except Exception:
            pass

    # Output to Claude Code
    _observe_only = observe_only()
    _emitted = emit_injection(output, stats, _observe_only)

    # === TELEMETRY: Record turn data ===
    record_turn_telemetry(prompt, was_notification, stats, activated, state, len(output),
                          injection_emitted=_emitted, observe_only_mode=_observe_only)
    # Note: Usage tracking (log_injection, track_turn_usage) moved to telemetry_record.py Stop hook


if __name__ == "__main__":
    main()
