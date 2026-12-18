#!/usr/bin/env python3
"""Discovery and extraction of Mermaid diagram sources.

Snippet expansion
-----------------
Fenced blocks may contain a PyMdown Snippets directive instead of inline source::

    ```mermaid
    --8<-- "azure/diagrams/networking/load-balancer-sku-decision-flow.mmd"
    ```

When such a directive is found the content is read from the referenced file
(resolved relative to the ``pymdownx.snippets`` ``base_path`` configured in
mkdocs.yml — ``<repo>/docs/`` in this project) before validation.
Standalone ``.mmd`` files are validated directly without any expansion step.
"""

import re
from pathlib import Path

from path_utils import is_regular_file, regular_file_error

# Pattern for a PyMdown snippets directive inside a mermaid fence:
#   --8<-- "path/to/file.mmd"
# or
#   --8<-- 'path/to/file.mmd'
_FENCE_SNIPPET_RE = re.compile(r"""^--8<--\s+["']([^"']+)["']\s*$""")


def _repo_root() -> Path:
    """Return the repository root directory (parent of the scripts/ folder)."""
    return Path(__file__).parent.parent.resolve()


def _extract_from_text(text: str) -> list[str]:
    """Extract raw mermaid diagram sources from a Markdown string.

    This helper intentionally returns blocks unchanged: it performs no snippet
    expansion.  ``extract_mermaid_blocks`` expands every ``--8<--`` directive in
    the document up front (see :func:`expand_snippets`) and only then calls
    this function, so the blocks it returns are already fully expanded.

    ``_expand_snippet`` remains available as a single-block helper for callers
    that need to resolve one directive in isolation (it is re-exported from
    ``validate_mermaid`` for backward compatibility), but
    ``extract_mermaid_blocks`` deliberately no longer loops over blocks and
    applies it — doing so would duplicate the pre-pass and re-run the
    regular-file guard on already-expanded content.

    The regex tolerates trailing whitespace on the opening fence line
    (e.g. ```mermaid   ) and Windows-style CRLF line endings.
    """
    pattern = re.compile(r"```mermaid\s*\r?\n(.*?)```", re.DOTALL)
    return pattern.findall(text)


def _resolve_snippet_path(base_dir: Path, rel_path: str) -> Path:
    """Resolve *rel_path* against *base_dir* and enforce the containment guard.

    Raises ``RuntimeError`` when the path cannot be resolved — for example an
    embedded null byte, which ``Path.resolve`` rejects before any filesystem
    access — or when it escapes *base_dir*.
    """
    try:
        base_abs = base_dir.resolve()
        abs_path = (base_dir / rel_path).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise RuntimeError(
            f"Cannot resolve snippet path {rel_path!r} under {base_dir}: {exc}"
        ) from exc
    if not abs_path.is_relative_to(base_abs):
        raise RuntimeError(f"Snippet path escapes base directory: {abs_path}")
    return abs_path


def _read_snippet(base_dir: Path, rel_path: str) -> str:
    """Read and return the content of the snippet referenced by *rel_path*.

    Resolves the path against *base_dir*, enforces that it stays inside
    *base_dir*, and requires it to be a regular file before opening it, so a
    directory, FIFO, socket or device can never block or raise a raw OSError.
    Both snippet expansion paths (the substitution loop in
    :func:`expand_snippets` and :func:`_expand_snippet`) go through here, so
    the regular-file guard cannot drift between them.
    """
    abs_path = _resolve_snippet_path(base_dir, rel_path)
    error = regular_file_error(abs_path)
    if error is not None:
        raise RuntimeError(error)
    try:
        return abs_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"Cannot read snippet file {abs_path}: {exc}") from exc


def _expand_snippet(block_src: str, base_dir: Path) -> str | None:
    """If *block_src* is a snippet directive, return the referenced file's
    content.  Returns *None* if *block_src* is not a snippet directive.

    *base_dir* must match the PyMdown Snippets ``base_path`` configured in
    mkdocs.yml (default: ``docs/``), NOT the Markdown file's parent directory.

    Raises ``RuntimeError`` if the referenced file cannot be read, is missing,
    is not a regular file (a directory, FIFO, socket or device would
    otherwise block or raise a raw OSError on read), or cannot be resolved
    (e.g. an embedded null byte).
    """
    stripped = block_src.strip()
    m = _FENCE_SNIPPET_RE.match(stripped)
    if not m:
        return None
    return _read_snippet(base_dir, m.group(1))


_SNIPPET_RE = re.compile(r"""--8<--\s+["']([^"']+)["']""")
_MAX_EXPAND_DEPTH = 10


def expand_snippets(text: str, base: Path | None = None) -> str:
    """Recursively expand all --8<-- directives in *text*.

    Paths are resolved relative to *base*.  When *base* is ``None`` it
    defaults to ``<repo>/docs/`` so callers that omit *base* (e.g. test
    code importing via conftest) still work.

    Expansion is applied recursively until the text stabilises or
    _MAX_EXPAND_DEPTH passes are exhausted.  A directive that cannot be
    expanded — missing target, non-regular target (a directory, FIFO, socket
    or device), path traversal, or an unresolvable path such as one containing
    an embedded null byte — raises ``RuntimeError`` instead of being left
    unexpanded: silently skipping it would let validation pass without
    checking the referenced diagram.
    """
    if base is None:
        base = _repo_root() / "docs"

    def _replace(m: re.Match) -> str:
        return _read_snippet(base, m.group(1))

    for _ in range(_MAX_EXPAND_DEPTH):
        expanded = _SNIPPET_RE.sub(_replace, text)
        if expanded == text:
            break
        text = expanded

    # _replace always raises for an unexpandable directive, so a surviving
    # directive here means expansion never stabilised (e.g. a cyclic include).
    if _SNIPPET_RE.search(text):
        raise RuntimeError(
            "Snippet expansion did not stabilise; a directive could not be "
            f"expanded after {_MAX_EXPAND_DEPTH} passes"
        )
    return text


def extract_mermaid_blocks(
    md_path,
    *,
    do_expand_snippets: bool = True,
    snippet_base: Path | None = None,
) -> list[str]:
    """Extract (and optionally expand) mermaid blocks from a Markdown file.

    When *do_expand_snippets* is True (the default), the document is expanded in
    a pre-pass before extraction, so every ``--8<-- "..."`` directive anywhere
    in it — including top-level ones and those inside fences — is resolved
    against the referenced ``.mmd`` file and the actual diagram source is
    validated.  With ``do_expand_snippets`` False, directives are left intact
    and returned as raw blocks.

    That pre-pass also expands top-level snippet directives
    (e.g. ``--8<-- "azure/diagrams/networking/decision-flow.mmd"`` inside a section
    snippet file) before extracting mermaid blocks.  Expansion is strict: a
    directive that cannot be resolved (missing or non-regular target, path
    traversal, or an unresolvable path such as an embedded null byte) raises
    ``RuntimeError`` here, so the document is never validated with an include
    silently skipped.  Blocks are extracted from the fully expanded text, so a
    second per-block expansion would be redundant.

    *snippet_base* controls the root directory used to resolve snippet paths.
    It must match the ``base_path`` entry in the ``pymdownx.snippets``
    configuration in mkdocs.yml.  When ``None`` it defaults to ``repo_root/docs``
    (i.e. ``<repo>/docs/``), which is the value configured in this project.
    Using the Markdown file's parent directory would be wrong: snippet files
    live in ``docs/azure/files/<domain>/`` but diagram paths are authored relative to
    ``docs/`` so that ``azure/diagrams/…`` resolves to ``docs/azure/diagrams/…``.

    The input itself must be a regular file: a directory, FIFO, socket or
    device is rejected with a ``RuntimeError`` before it is opened, because
    reading a FIFO would block indefinitely.
    """
    error = regular_file_error(md_path)
    if error is not None:
        raise RuntimeError(error)
    try:
        with open(md_path, encoding="utf-8") as f:
            content = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"Cannot read {md_path}: {exc}") from exc

    if snippet_base is None:
        snippet_base = _repo_root() / "docs"

    if do_expand_snippets:
        # Pre-pass: expand file-level snippet includes (section snippets, etc.)
        # so that mermaid fences inside those included files are visible.
        # Expansion is strict: a directive that cannot be resolved (missing or
        # non-regular target, path traversal, or an unresolvable path such as an
        # embedded null byte) raises RuntimeError here, so the document is never
        # validated with an include silently skipped.
        content = expand_snippets(content, snippet_base)
    return _extract_from_text(content)


def discover_files() -> tuple[list[str], list[str]]:
    """Discover Markdown and standalone .mmd files under docs/ using the
    canonical exclusion rules shared by the Makefile and CI workflows.

    Returns (md_files, mmd_files) as two lists of relative paths from the
    repository root.
    """
    repo_root = _repo_root()
    docs_dir = repo_root / "docs"
    md_files: list[str] = []
    mmd_files: list[str] = []

    for path in docs_dir.rglob("*"):
        if not is_regular_file(path):
            continue
        rel = str(path.relative_to(repo_root))
        if path.suffix == ".mmd":
            mmd_files.append(rel)
        elif path.suffix == ".md":
            # Exclude standalone diagram directories and theme overrides.
            if path.is_relative_to(docs_dir / "azure" / "diagrams"):
                continue
            if path.is_relative_to(docs_dir / "overrides"):
                continue
            md_files.append(rel)

    return sorted(md_files), sorted(mmd_files)
