"""Tiered context compression, diversity selection, and prompt output rendering."""

import os
import sys
from pathlib import Path

from attnroute.router_config import (
    CONFIDENT_HOT_MIN_STREAK,
    CONFIDENT_HOT_THRESHOLD,
    HINT_MAX_FILES,
    HINT_THRESHOLD,
    HOT_THRESHOLD,
    MAX_HOT_FILES,
    MAX_TOTAL_CHARS,
    MAX_WARM_FILES,
    NOTIFICATION_MAX_CHARS,
    NOTIFICATION_MAX_HOT_FILES,
    NOTIFICATION_MAX_WARM_FILES,
    NOTIFICATION_SHORT_PROMPT_THRESHOLD,
    PINNED_FILES,
    REPO_MAP_TOKEN_BUDGET,
    SOURCE_MAX_CHARS,
    SOURCE_MAX_FILE_SIZE,
    SOURCE_MAX_HOT_FILES,
    SOURCE_MAX_WARM_FILES,
    WARM_COMPRESSION_MAX_CHARS,
    WARM_HEADER_LINES,
    WARM_THRESHOLD,
    _is_doc_file,
    _is_source_file,
)

def compress_warm(content: str, max_chars: int = WARM_COMPRESSION_MAX_CHARS) -> str:
    """
    Compress markdown content to TOC-style summary for WARM tier.

    Extracts:
    - All heading lines (# ## ### etc.)
    - First 2 non-empty lines after each heading (context lines)
    - Bullet points at top level (- or * prefixed)

    Target: ~50% size reduction compared to raw header extraction.
    """
    lines = content.split('\n')
    result = []
    chars = 0
    after_heading = 0  # Counter for lines after last heading

    for line in lines:
        stripped = line.strip()

        # Always include headings
        if stripped.startswith('#'):
            if chars + len(line) + 1 > max_chars:
                break
            result.append(line)
            chars += len(line) + 1
            after_heading = 0
            continue

        # Include first 2 non-empty lines after a heading
        if after_heading < 2 and stripped:
            if chars + len(line) + 1 > max_chars:
                break
            result.append(line)
            chars += len(line) + 1
            after_heading += 1
            continue

        # Include top-level bullet points
        if stripped.startswith(('-', '*')) and not stripped.startswith('---'):
            if chars + len(line) + 1 > max_chars:
                break
            result.append(line)
            chars += len(line) + 1
            continue

    compressed = '\n'.join(result)
    if len(compressed) < len(content):
        compressed += "\n\n... [WARM: Compressed TOC, mention to expand] ..."
    return compressed


def extract_warm_header(file_path: str, docs_root: Path, use_compression: bool = True) -> str | None:
    """
    Extract structured header for warm context.

    If use_compression=True (default), uses compress_warm() for TOC-style extraction.
    Otherwise falls back to first WARM_HEADER_LINES lines.
    Returns None if file missing.
    """
    full_path = docs_root / file_path
    if not full_path.exists():
        return None

    try:
        content = full_path.read_text(encoding='utf-8')

        if use_compression:
            return compress_warm(content)

        # Fallback: raw line-based extraction
        lines = content.split('\n')[:WARM_HEADER_LINES]
        header = '\n'.join(lines)

        # Add truncation marker if we cut content
        if len(content.split('\n')) > WARM_HEADER_LINES:
            header += "\n\n... [WARM: Content truncated, mention to expand] ..."

        return header
    except Exception as e:
        return f"[Error reading {file_path}: {e}]"


def get_full_content(file_path: str, docs_root: Path) -> str | None:
    """Get full file content for hot context."""
    full_path = docs_root / file_path
    if not full_path.exists():
        return None

    try:
        return full_path.read_text(encoding='utf-8')
    except Exception as e:
        return f"[Error reading {file_path}: {e}]"


# ============================================================================
# TIERED INJECTION
# ============================================================================

def get_tier(score: float) -> str:
    """Classify attention score into tier."""
    if score >= HOT_THRESHOLD:
        return "HOT"
    elif score >= WARM_THRESHOLD:
        return "WARM"
    elif score >= HINT_THRESHOLD:
        return "HINT"
    return "COLD"


def _cache_sort_key(item: tuple[str, float], state: dict) -> tuple[int, int, float]:
    """
    Sort key for prompt cache stability.

    Priority (descending):
    1. Pinned files first (always present → always cached by API)
    2. Longest consecutive streak (most stable in context → highest cache hit)
    3. Highest attention score (tiebreaker)

    Returns tuple for descending sort (negate values since sorted() is ascending).
    """
    path, score = item
    is_pinned = 1 if path in PINNED_FILES else 0
    streak = state.get("consecutive_turns", {}).get(path, 0)
    return (-is_pinned, -streak, -score)


def _get_source_outline(file_path: str) -> str | None:
    """
    Get tree-sitter outline for a source file.

    Returns outline string or None if unavailable.
    Falls back to first 50 lines if outliner unavailable.
    """
    if not _is_source_file(file_path):
        return None

    full_path = Path.cwd() / file_path
    if not full_path.exists():
        # Try as absolute path
        full_path = Path(file_path)
        if not full_path.exists():
            return None

    # Check file size limit
    try:
        if full_path.stat().st_size > SOURCE_MAX_FILE_SIZE:
            return None
    except Exception:
        return None

    # Try tree-sitter outline first
    from attnroute.context_router import OUTLINER_AVAILABLE, extract_outline
    if OUTLINER_AVAILABLE and extract_outline:
        try:
            outline = extract_outline(full_path)
            if outline:
                return outline
        except Exception:
            pass

    # Fallback: first 50 lines
    try:
        content = full_path.read_text(encoding='utf-8', errors='replace')
        lines = content.split('\n')[:50]
        if len(content.split('\n')) > 50:
            lines.append("\n... [Source file truncated - use Read for full content] ...")
        return '\n'.join(lines)
    except Exception:
        return None


def _get_source_summary(file_path: str) -> str | None:
    """
    Get a one-line summary for WARM source files.

    Extracts first docstring or comment from the file.
    """
    full_path = Path.cwd() / file_path
    if not full_path.exists():
        full_path = Path(file_path)
        if not full_path.exists():
            return None

    try:
        content = full_path.read_text(encoding='utf-8', errors='replace')
        lines = content.split('\n')

        # Look for docstring or comment in first 10 lines
        for line in lines[:10]:
            stripped = line.strip()
            # Python docstring
            if stripped.startswith('"""') or stripped.startswith("'''"):
                doc = stripped.strip('"\'').strip()
                if doc:
                    return doc[:100]
            # Multi-line comment start
            if stripped.startswith('/*'):
                doc = stripped.lstrip('/*').strip()
                if doc:
                    return doc[:100]
            # Single-line comment
            if stripped.startswith('//') or stripped.startswith('#'):
                doc = stripped.lstrip('/#').strip()
                if doc and not doc.startswith('!'):  # Skip shebang
                    return doc[:100]

        return f"Source file: {Path(file_path).suffix} ({len(lines)} lines)"
    except Exception:
        return None


# Diversity-aware file selection constants
DIVERSITY_LAMBDA = 0.7          # Balance: 0.7 relevance, 0.3 diversity
MAX_PER_DIRECTORY = 3           # Hard cap: max files from same parent dir
DIVERSITY_PENALTY = 0.15        # Score penalty per already-selected sibling


def _directory_of(path: str) -> str:
    """Get the parent directory of a path."""
    parts = path.replace("\\", "/").rsplit("/", 1)
    return parts[0] if len(parts) > 1 else ""


def select_diverse_files(
    candidates: list[tuple[str, float]],
    max_files: int,
    state: dict,
) -> list[tuple[str, float]]:
    """Select files using MMR-style diversity-aware selection.

    Ensures spread across directories while respecting score ordering.
    Files from over-represented directories get penalized so coverage
    across the project is maximized.
    """
    if len(candidates) <= max_files:
        return candidates

    selected = []
    remaining = list(candidates)
    dir_counts: dict[str, int] = {}

    while len(selected) < max_files and remaining:
        best_idx = -1
        best_mmr = -float("inf")

        for i, (path, score) in enumerate(remaining):
            directory = _directory_of(path)

            # Hard cap: skip if directory already at max
            if dir_counts.get(directory, 0) >= MAX_PER_DIRECTORY:
                continue

            # MMR score: relevance minus diversity penalty
            siblings = dir_counts.get(directory, 0)
            penalty = siblings * DIVERSITY_PENALTY
            mmr_score = DIVERSITY_LAMBDA * score - (1 - DIVERSITY_LAMBDA) * penalty

            if mmr_score > best_mmr:
                best_mmr = mmr_score
                best_idx = i

        if best_idx < 0:
            # All remaining from maxed-out directories — take best by score
            best_idx = 0

        path, score = remaining.pop(best_idx)
        selected.append((path, score))
        directory = _directory_of(path)
        dir_counts[directory] = dir_counts.get(directory, 0) + 1

    # Re-sort for cache stability
    selected.sort(key=lambda item: _cache_sort_key(item, state))
    return selected


def build_context_output(state: dict, docs_root: Path) -> tuple[str, dict]:
    """
    Build tiered context output respecting limits.

    HOT files sorted for prompt cache stability:
    - Pinned files first (always present → always in cache prefix)
    - Then by consecutive_turns streak (longest streak = most stable = best cache hit)
    - Then by score (tiebreaker)

    Source files get tree-sitter outlines, not full content injection.
    Doc files get full content (HOT) or compressed TOC (WARM).

    Returns (output_string, stats_dict).
    """
    # Sort files by attention score (highest first) for tier assignment
    sorted_files = sorted(
        (state.get("scores") or {}).items(),
        key=lambda x: x[1],
        reverse=True
    )

    # Separate files into tiers AND by type (doc vs source)
    hot_docs = []
    hot_sources = []
    warm_docs = []
    warm_sources = []
    stats = {"hot": 0, "warm": 0, "cold": 0, "hot_src": 0, "warm_src": 0}
    total_chars = 0
    source_chars = 0

    for file_path, score in sorted_files:
        tier = get_tier(score)
        is_source = _is_source_file(file_path)

        # Adaptive injection: demote HOT → WARM unless truly confident
        # A file is "confident HOT" if:
        #   - Score >= CONFIDENT_HOT_THRESHOLD (very high), OR
        #   - Has been warm for CONFIDENT_HOT_MIN_STREAK consecutive turns
        # This saves ~450 tokens per demoted file (full content → TOC header)
        if tier == "HOT":
            streak = state.get("consecutive_turns", {}).get(file_path, 0)
            is_confident = (
                score >= CONFIDENT_HOT_THRESHOLD
                or streak >= CONFIDENT_HOT_MIN_STREAK
            )
            if is_confident:
                if is_source:
                    hot_sources.append((file_path, score))
                else:
                    hot_docs.append((file_path, score))
            else:
                # Demote to WARM — still useful (TOC), much cheaper
                if is_source:
                    warm_sources.append((file_path, score))
                else:
                    warm_docs.append((file_path, score))
        elif tier == "WARM":
            if is_source:
                warm_sources.append((file_path, score))
            else:
                warm_docs.append((file_path, score))
        else:
            stats["cold"] += 1

    # Diversity-aware selection: spread across directories
    all_doc_candidates = hot_docs + warm_docs
    all_doc_candidates.sort(key=lambda x: x[1], reverse=True)
    diverse_docs = select_diverse_files(
        all_doc_candidates, MAX_HOT_FILES + MAX_WARM_FILES, state
    )
    hot_docs = [(p, s) for p, s in diverse_docs if get_tier(s) == "HOT"][:MAX_HOT_FILES]
    warm_docs = [(p, s) for p, s in diverse_docs if get_tier(s) != "HOT"][:MAX_WARM_FILES]

    # Same for source files
    all_src_candidates = hot_sources + warm_sources
    all_src_candidates.sort(key=lambda x: x[1], reverse=True)
    diverse_sources = select_diverse_files(
        all_src_candidates, SOURCE_MAX_HOT_FILES + SOURCE_MAX_WARM_FILES, state
    )
    hot_sources = [(p, s) for p, s in diverse_sources if get_tier(s) == "HOT"][:SOURCE_MAX_HOT_FILES]
    warm_sources = [(p, s) for p, s in diverse_sources if get_tier(s) != "HOT"][:SOURCE_MAX_WARM_FILES]

    hot_blocks = []
    warm_blocks = []
    source_blocks = []
    repo_map_block = None

    # Try to get repo map for symbol-level context (Aider-style efficiency)
    from attnroute.context_router import REPO_MAP_AVAILABLE, get_repo_mapper
    mapper = get_repo_mapper() if REPO_MAP_AVAILABLE else None

    # === DOC FILES ===
    # SMART INJECTION STRATEGY for docs:
    # 1. First HOT doc: full content
    # 2. Additional HOT docs: repo map only (symbol-level)
    # 3. WARM docs: headers only

    first_hot = True
    hot_files_for_repomap = []

    for file_path, score in hot_docs:
        streak = state.get("consecutive_turns", {}).get(file_path, 0)

        if first_hot:
            content = get_full_content(file_path, docs_root)
            if content and total_chars + len(content) < MAX_TOTAL_CHARS:
                hot_blocks.append(f"─── [HOT] {file_path} (score: {score:.2f}, streak: {streak}) ───\n{content}")
                total_chars += len(content)
                stats["hot"] += 1
                first_hot = False
            elif content:
                # File pushed to repomap, not injected as hot - don't increment stats["hot"]
                hot_files_for_repomap.append(file_path)
        else:
            # File pushed to repomap, not injected as hot - don't increment stats["hot"]
            hot_files_for_repomap.append(file_path)

    # Generate repo map for additional hot doc files
    if mapper and hot_files_for_repomap:
        try:
            repo_map_content = mapper.get_context_for_files(
                hot_files_for_repomap,
                include_related=True,
                token_budget=REPO_MAP_TOKEN_BUDGET
            )
            if repo_map_content:
                repo_map_block = f"─── [REPO MAP] Symbol-level context ───\n{repo_map_content}"
                total_chars += len(repo_map_content)
        except Exception as e:
            print(f"[attnroute] Repo map generation failed: {e}", file=sys.stderr)

    for file_path, score in warm_docs:
        if stats["warm"] >= MAX_WARM_FILES:
            break
        header = extract_warm_header(file_path, docs_root)
        if header and total_chars + len(header) < MAX_TOTAL_CHARS:
            warm_blocks.append(f"─── [WARM] {file_path} (score: {score:.2f}) ───\n{header}")
            total_chars += len(header)
            stats["warm"] += 1

    # === SOURCE FILES ===
    # HOT sources: inject tree-sitter outline (not full content!)
    # WARM sources: inject file path + one-line summary

    for file_path, score in hot_sources:
        if source_chars >= SOURCE_MAX_CHARS:
            break
        outline = _get_source_outline(file_path)
        if outline and source_chars + len(outline) < SOURCE_MAX_CHARS:
            source_blocks.append(f"─── [HOT:SRC] {file_path} (score: {score:.2f}) ───\n{outline}")
            source_chars += len(outline)
            stats["hot_src"] += 1

    for file_path, score in warm_sources:
        if source_chars >= SOURCE_MAX_CHARS:
            break
        summary = _get_source_summary(file_path)
        if summary:
            line = f"─── [WARM:SRC] {file_path} (score: {score:.2f}) ───\n{summary}"
            if source_chars + len(line) < SOURCE_MAX_CHARS:
                source_blocks.append(line)
                source_chars += len(line)
                stats["warm_src"] += 1

    # Add source chars to total
    total_chars += source_chars

    # === HINT FILES ===
    # Path-only suggestions: overflow WARM files + borderline HINT files
    # Very cheap (~5 tokens each) but tells Claude "these files exist"
    # Overflow WARM files are high-scoring but didn't fit in core selection
    hint_blocks = []
    hint_files = []
    already = {p for p, _ in hot_docs + warm_docs + hot_sources + warm_sources}
    # First: overflow WARM files (highest value — scored WARM but not selected)
    for file_path, score in sorted_files:
        if len(hint_files) >= HINT_MAX_FILES:
            break
        if file_path in already:
            continue
        tier = get_tier(score)
        if tier in ("WARM", "HOT"):
            hint_files.append((file_path, score))
            already.add(file_path)
    # Then: traditional HINT tier files
    for file_path, score in sorted_files:
        if len(hint_files) >= HINT_MAX_FILES:
            break
        if file_path in already:
            continue
        tier = get_tier(score)
        if tier == "HINT":
            hint_files.append((file_path, score))

    if hint_files:
        hints_text = "─── [HINT] Related files (mention to load) ───\n"
        for file_path, score in hint_files:
            hints_text += f"  {file_path}\n"
        hint_blocks.append(hints_text)
        total_chars += len(hints_text)
    stats["hint"] = len(hint_files)

    # Combine output
    output_parts = []

    # Status header
    turn_label = f"Turn {state.get('turn_count', 0)}"
    tier_line = f"Hot: {stats['hot']}  Warm: {stats['warm']}  Cold: {stats['cold']}"
    hint_info = f"  Hint: {stats['hint']}" if stats.get('hint') else ""
    src_line = f"Src: {stats['hot_src']}H/{stats['warm_src']}W{hint_info}" if (stats['hot_src'] + stats['warm_src'] + stats.get('hint', 0)) > 0 else ""
    chars_line = f"Chars: {total_chars:,} / {MAX_TOTAL_CHARS:,}"
    header_w = max(len(turn_label), len(tier_line), len(chars_line), len(src_line)) + 4
    header_lines = [
        f"┌─ {turn_label} {'─' * (header_w - len(turn_label) - 3)}┐",
        f"│ {tier_line:<{header_w - 2}} │",
    ]
    if src_line:
        header_lines.append(f"│ {src_line:<{header_w - 2}} │")
    header_lines.extend([
        f"│ {chars_line:<{header_w - 2}} │",
        f"└{'─' * header_w}┘",
    ])
    header = "\n".join(header_lines)
    output_parts.append(header)

    # Hot doc files first (stable order for cache)
    output_parts.extend(hot_blocks)

    # Repo map for additional hot doc files
    if repo_map_block:
        output_parts.append(repo_map_block)

    # Warm doc files
    output_parts.extend(warm_blocks)

    # Source files (with [HOT:SRC] / [WARM:SRC] labels)
    output_parts.extend(source_blocks)

    # Hint files (path-only, very cheap)
    output_parts.extend(hint_blocks)

    return "\n\n".join(output_parts), stats

