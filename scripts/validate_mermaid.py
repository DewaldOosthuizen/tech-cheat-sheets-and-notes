#!/usr/bin/env python3
"""CLI entry point for Mermaid diagram validation.

Discovery lives in mermaid_discovery; validation in mermaid_validation.
See those modules for the exit-code contract, environment variables, and
snippet-expansion semantics.  Public names are re-exported for backward
compatibility.
"""

import argparse
import concurrent.futures
import os
import shutil
import sys
from pathlib import Path

from mermaid_discovery import (
    _FENCE_SNIPPET_RE,
    _MAX_EXPAND_DEPTH,
    _SNIPPET_RE,
    _expand_snippet,
    _extract_from_text,
    _repo_root,
    discover_files,
    expand_snippets,
    extract_mermaid_blocks,
    extract_mermaid_blocks_from_content,
)
from mermaid_validation import (
    MIN_VALID_SVG_SIZE_BYTES,
    PUPPETEER_CONFIG,
    _render_mmd_result,
    _run_mmdc,
    _validate_mmd_file,
    validate_block,
)
from path_utils import read_regular_file, resolve_regular_file_inside_repo

# Names re-exported for backward compatibility with callers that imported them
# from this module before the discovery/validation split.  This list is a ruff
# usage site, which is what keeps the re-exports in place under `ruff check`
# (F401) while `ruff check --fix` leaves them intact.
__all__ = [
    "MIN_VALID_SVG_SIZE_BYTES",
    "PUPPETEER_CONFIG",
    "_FENCE_SNIPPET_RE",
    "_MAX_EXPAND_DEPTH",
    "_SNIPPET_RE",
    "_expand_snippet",
    "_extract_from_text",
    "_repo_root",
    "_run_mmdc",
    "_validate_mmd_file",
    "discover_files",
    "expand_snippets",
    "extract_mermaid_blocks",
    "validate_block",
]


def _positive_int(value: str) -> int:
    """Parse an integer argument that must be greater than zero.

    Used by ``--max-workers``: a non-positive value is a caller error and is
    rejected by argparse with exit code 2, instead of reaching
    ``ThreadPoolExecutor`` and failing with an unhandled ``ValueError``.
    """
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer, got {parsed}")
    return parsed


def parse_args() -> argparse.Namespace:
    """Parse the command line.

    Returns an ``argparse.Namespace`` with:

    ``md_files``
        Positional Markdown/.mmd paths.  Empty when omitted, which makes
        ``main()`` discover files under docs/ using the canonical rules.
    ``discover_md`` / ``discover_mmd``
        Print the discovered file list (Markdown or standalone .mmd) and exit
        without validating.  These are the flags the Makefile uses to populate
        its file variables.
    ``max_workers``
        Optional worker-count override; ``None`` means use
        ``MERMYDRID_MAX_WORKERS`` (default 4).  The value must be a positive
        integer — argparse exits 2 otherwise.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Validate fenced Mermaid blocks in Markdown files, or standalone .mmd "
            "diagram files, using mmdc."
        )
    )
    parser.add_argument(
        "md_files",
        nargs="*",
        help=(
            "Markdown (.md) or standalone Mermaid (.mmd) file(s) to validate. "
            "When omitted, the script discovers files under docs/ using the "
            "canonical exclusion rules."
        ),
    )
    parser.add_argument(
        "--discover-md",
        action="store_true",
        help="Print the discovered Markdown files (one per line) and exit. "
        "Used by the Makefile to populate MD_FILES_VALIDATE.",
    )
    parser.add_argument(
        "--discover-mmd",
        action="store_true",
        help="Print the discovered standalone .mmd files (one per line) and exit. "
        "Used by the Makefile to populate MMD_FILES_VALIDATE.",
    )
    parser.add_argument(
        "--max-workers",
        type=_positive_int,
        default=None,
        help=(
            "Maximum number of concurrent mmdc workers (overrides "
            "MERMYDRID_MAX_WORKERS). Must be a positive integer; defaults to 4."
        ),
    )
    return parser.parse_args()


def _discover_work_items(md_paths, repo_root):
    """Phase 1: discover and normalise into a flat, ordered work list.

    *md_paths* may be a flat list of file paths, or the 2-tuple returned by
    ``discover_files()`` — ``(md_files, mmd_files)``.  When a tuple is
    supplied the two lists are concatenated before discovery.

    Returns a ``(work_items, errors, empty_files)`` tuple, where *work_items*
    is a list of tuples::

        (source_path, diagram_index, diagram_src, is_mmd)

    *source_path* is the original file path (as supplied or discovered).
    *diagram_index* is the 1-based position of the diagram within its file.
    *diagram_src* is the diagram source (for .mmd files the whole file content).
    *is_mmd* is True for standalone .mmd files.

    *errors* holds one message per input that could not be used and
    *empty_files* lists Markdown inputs that contain no Mermaid block (not an
    error).  Inputs that cannot be used are recorded and skipped instead of
    aborting the run: a missing file, a non-regular input (a directory, FIFO,
    socket or device), a path outside the repository root, or a document whose
    snippet expansion fails.  Valid files are still collected and validated;
    ``run()`` reports the errors and exits non-zero.
    """
    # Normalise the discover_files() 2-tuple back to a flat list.
    if isinstance(md_paths, tuple):
        md_files, mmd_files = md_paths
        all_paths = list(md_files) + list(mmd_files)
    else:
        all_paths = md_paths

    work_items: list[tuple[str, int, str, bool]] = []
    errors: list[str] = []
    empty_files: list[str] = []

    for md_path in all_paths:
        path = Path(md_path)
        # Every input — Markdown and standalone .mmd — follows the same guard:
        # a missing or non-regular path gets an accurate reason, and a regular
        # file outside the repository root is rejected before it is opened.
        # The guard stats and resolves the path without reading it, so an
        # out-of-repo file is never loaded into memory, however large it is.
        resolved, error = resolve_regular_file_inside_repo(path, repo_root)
        if resolved is None:
            # A rejected input always carries a human-readable reason.
            errors.append(error or f"cannot use {path}")
            continue
        content, status = read_regular_file(resolved, allowed_root=repo_root)
        if content is None:
            # Replaced between the check and the read; the descriptor guard
            # caught it.
            errors.append(status.detail or f"cannot read {resolved}")
            continue

        if path.suffix == ".mmd":
            # Standalone .mmd file — validated directly, no extraction.  It
            # is subject to the same repository-root policy as Markdown; a
            # standalone diagram may not escape the repository.
            work_items.append((md_path, 1, content, True))
            continue

        # Markdown file — extract (and expand snippets) from the content read
        # above, so there is no second open and no stat-then-read window.
        try:
            blocks = extract_mermaid_blocks_from_content(content)
        except RuntimeError as exc:
            # The document (or one of its snippet includes) cannot be expanded
            # or read, so no block of it is validated.  Record the input error
            # and keep going with the remaining files.  The source path is
            # prefixed so the summary names the document to fix, not just the
            # missing snippet inside it.
            errors.append(f"{md_path}: {exc}")
            continue
        if not blocks:
            empty_files.append(md_path)
            continue
        for i, block in enumerate(blocks, start=1):
            work_items.append((md_path, i, block, False))
    return work_items, errors, empty_files


def _worker_limit() -> int:
    """Return the maximum number of concurrent mmdc workers.

    Defaults to 4.  Overridable via the ``MERMYDRID_MAX_WORKERS`` environment
    variable, which must be a positive integer.  Values below 1 fall back to
    the default.
    """
    try:
        configured = int(os.environ.get("MERMYDRID_MAX_WORKERS", "4"))
    except ValueError:
        return 4
    return configured if configured >= 1 else 4


def _validate_work_item(work_item):
    """Validate a single work item and return its result.

    *work_item* is a tuple ``(source_path, diagram_index, diagram_src, is_mmd)``.
    Returns ``(source_path, diagram_index, ok, stderr, is_mmd)``.
    """
    source_path, diagram_index, diagram_src, is_mmd = work_item
    ok, stderr = validate_block(diagram_index, diagram_src)
    return source_path, diagram_index, ok, stderr, is_mmd


def _validate_work_items(work_items, worker_limit: int) -> list:
    """Validate every work item concurrently using a bounded thread pool.

    *work_items* is a list of ``(source_path, diagram_index, diagram_src, is_mmd)``
    tuples.  Returns a list of ``(source_path, diagram_index, ok, stderr, is_mmd)``
    tuples in the original (file, diagram) order — deterministic even though the
    underlying mmdc subprocesses complete in arbitrary order.
    """
    results = [None] * len(work_items)
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=worker_limit,
    ) as executor:
        future_to_index = {
            executor.submit(_validate_work_item, item): idx for idx, item in enumerate(work_items)
        }
        for future in concurrent.futures.as_completed(future_to_index):
            idx = future_to_index[future]
            results[idx] = future.result()
    return results


def _render_output(
    work_items,
    results,
    empty_files: list[str] | None = None,
    file_order: list[str] | None = None,
) -> int:
    """Render the validation results back in original (file, diagram) order.

    *work_items* is a list of ``(source_path, diagram_index, diagram_src, is_mmd)``
    tuples.  *results* is the parallel list of ``(source_path, diagram_index, ok,
    stderr, is_mmd)`` tuples.  *empty_files* lists Markdown inputs with no
    Mermaid block; they render a header without any diagram lines.  *file_order*
    is the ordered list of input paths; when supplied, every file is reported at
    its position in that order, so an empty file is printed inline with the files
    around it instead of being hoisted to the top of the output.  Prints
    per-file headers, diagram PASS/FAIL lines, and per-file summaries to stdout
    / WARNING to stderr.  Each file header is printed here and nowhere else.

    When *file_order* is omitted (direct callers) empty files are reported
    first and the work items follow in order.

    Returns the overall failure count (0 = all pass).
    """
    overall_failed = 0

    # Group work items by source path; a file's diagrams are consecutive.
    groups: list[tuple[str, list[int]]] = []
    index = 0
    while index < len(work_items):
        start = index
        source_path = work_items[index][0]
        while index < len(work_items) and work_items[index][0] == source_path:
            index += 1
        groups.append((source_path, list(range(start, index))))

    # Build the render units in input order.  When the input order is known a
    # file with no blocks contributes a unit with no work items, so its header
    # appears where it belongs; otherwise empty files are reported first (the
    # historical behaviour of direct callers).
    if file_order is None:
        units: list[tuple[str, list[int] | None]] = [(path, None) for path in (empty_files or [])]
        units.extend(groups)
    else:
        by_path: dict[str, list[tuple[str, list[int]]]] = {}
        for group in groups:
            by_path.setdefault(group[0], []).append(group)
        units = []
        for path in file_order:
            candidates = by_path.get(path)
            units.append((path, candidates.pop(0)[1] if candidates else None))

    for source_path, indices in units:
        if indices is None:
            print(f"Found 0 mermaid diagram(s) in {source_path}")
            print("WARNING: no mermaid blocks found — check fence syntax.", file=sys.stderr)
            continue

        group_work_items = [work_items[k] for k in indices]
        group_results = [results[k] for k in indices]
        num_blocks = len(group_work_items)

        if group_work_items[0][3]:
            # Standalone .mmd file — validated directly, no extraction.  The
            # file content was read during discovery.  Rendering goes through
            # the shared helper, so the parallel path prints exactly the same
            # lines as the serial ``_validate_mmd_file``.
            overall_failed += _render_mmd_result(
                source_path, group_results[0][2], group_results[0][3]
            )
            continue

        # Markdown file — multiple blocks.
        print(f"Found {num_blocks} mermaid diagram(s) in {source_path}")
        failed = 0
        for k in range(num_blocks):
            ok = group_results[k][2]
            stderr = group_results[k][3]
            idx = group_work_items[k][1]
            print(f"  Diagram {idx}: {'PASS' if ok else 'FAIL'}")
            if not ok:
                failed += 1
                if stderr:
                    print(stderr)
        if failed:
            print(f"\n{failed} diagram(s) failed validation.")
            overall_failed += failed
        else:
            print(f"\nAll {num_blocks} diagram(s) passed.")

    return overall_failed


def run(md_paths: list[str] | tuple[list[str], list[str]], worker_limit: int | None = None) -> int:
    """Orchestrate extraction and validation. Returns the exit code (0 or 1).

    *md_paths* may be a flat list of file paths, or the 2-tuple returned by
    ``discover_files()`` — ``(md_files, mmd_files)``.  When a tuple is
    supplied the two lists are concatenated before validation.  Repeated path
    strings are validated once, at their first input position.

    Every input that can be used is validated even when another input is
    missing, non-regular, or outside the repository root: such inputs are
    reported as errors, which force a non-zero exit code alongside any
    diagram failures.

    Validation is performed concurrently with a bounded thread pool, and the
    results are rendered back in the original (file, diagram) order.

    *worker_limit* must be a positive integer; passing a non-positive value
    raises ``ValueError`` instead of letting ``ThreadPoolExecutor`` fail with an
    unhandled error.  ``None`` falls back to ``_worker_limit()``.
    """
    if worker_limit is None:
        worker_limit = _worker_limit()
    elif worker_limit < 1:
        raise ValueError(f"worker_limit must be greater than 0, got {worker_limit}")

    repo_root = _repo_root()

    # Normalise the input list (the tuple form is md files followed by .mmd
    # files) so rendering can report every input at its original position,
    # including Markdown files that contain no Mermaid block.
    if isinstance(md_paths, tuple):
        ordered_inputs = list(md_paths[0]) + list(md_paths[1])
    else:
        ordered_inputs = list(md_paths)
    ordered_inputs = list(dict.fromkeys(ordered_inputs))

    # Phase 1: discover / normalise into a flat, ordered work list.  Inputs
    # that cannot be used are recorded in *errors* and skipped, so valid files
    # are still validated and reported; the summary below turns the errors
    # into a non-zero exit code.
    work_items, errors, empty_files = _discover_work_items(ordered_inputs, repo_root)

    # Phase 2: validate every work item concurrently.
    results = _validate_work_items(work_items, worker_limit)

    # Phase 3: render results back in original order.  Only inputs that could
    # be used appear; rejected inputs are reported in the error summary below.
    rendered_paths = {item[0] for item in work_items} | set(empty_files)
    file_order = [path for path in ordered_inputs if path in rendered_paths]
    overall_failed = _render_output(work_items, results, empty_files, file_order)

    if errors:
        # Flush results first so the error summary follows them even when
        # stdout is block-buffered (piped to a log or CI collector).
        sys.stdout.flush()
        print(f"\n{len(errors)} input error(s):", file=sys.stderr)
        for error in errors:
            print(f"  Error: {error}", file=sys.stderr)
        overall_failed += len(errors)

    return 1 if overall_failed else 0


def main() -> None:
    """Run the validator CLI.

    Discovery-only flags (``--discover-md`` / ``--discover-mmd``) print the
    discovered file lists and exit 0 without requiring ``mmdc``.  Otherwise the
    ``mmdc`` preflight runs first and exits 2 when the binary is missing; the
    remaining inputs go to :func:`run`, whose exit code (0/1) is re-raised.
    """
    # Discovery-only mode: print discovered file lists and exit.
    # These flags are used by the Makefile ($(shell ...)) so the script is
    # the single source of truth for file discovery.  mmdc is not needed here.
    args = parse_args()
    if args.discover_md or args.discover_mmd:
        md_files, mmd_files = discover_files()
        if args.discover_md:
            for f in md_files:
                print(f)
        if args.discover_mmd:
            for f in mmd_files:
                print(f)
        sys.exit(0)

    # Guard: verify mmdc is available before proceeding; exit early with clear message
    if shutil.which("mmdc") is None:
        print(
            "ERROR: mmdc not found. Install with: npm install -g @mermaid-js/mermaid-cli",
            file=sys.stderr,
        )
        sys.exit(2)

    if not args.md_files:
        md_list, mmd_list = discover_files()
        args.md_files = md_list + mmd_list

    worker_limit = args.max_workers if args.max_workers is not None else _worker_limit()
    sys.exit(run(args.md_files, worker_limit))


if __name__ == "__main__":
    main()
