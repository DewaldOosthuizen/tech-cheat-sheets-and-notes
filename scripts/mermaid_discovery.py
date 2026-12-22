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

from path_utils import is_regular_file, read_regular_file

# Pattern for a PyMdown snippets directive inside a mermaid fence:
#   --8<-- "path/to/file.mmd"
# or
#   --8<-- 'path/to/file.mmd'
_FENCE_SNIPPET_RE = re.compile(r"""^--8<--\s+["']([^"']+)["']\s*$""")

# A fenced code block opener with up to three leading spaces: at least three
# backticks or tildes, optional trailing blanks, then the info string.
# Four-space indented lines are indented code, not fenced blocks.
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^\r\n]*)$")

# A closing fence: up to three leading spaces, the same character at least as
# long as the opener, and nothing but blanks after it.
_FENCE_CLOSE_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})[ \t]*$")

# A PyMdown Snippets directive occupying a whole line at column 0.  Anchoring
# the match to the line and to column 0 is what keeps documentation examples
# (indented fences, or a directive nested inside another fenced block) from
# being resolved as real includes; every real include in this repository is a
# top-level line or the unindented body of a mermaid fence.
_SNIPPET_RE = re.compile(
    r"^--8<--[ \t]+[\"'](?P<path>[^\"']+)[\"'][ \t\r]*$",
    re.MULTILINE,
)


def _repo_root() -> Path:
    """Return the repository root directory (parent of the scripts/ folder)."""
    return Path(__file__).parent.parent.resolve()


def _line_spans(text: str) -> list[tuple[int, int]]:
    """Return ``(start, end)`` offsets for every line in *text* (end exclusive)."""
    spans: list[tuple[int, int]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        spans.append((offset, offset + len(line)))
        offset += len(line)
    return spans


def _line_text(text: str, start: int, end: int) -> str:
    """Return the line *text*``[start:end]`` without its line terminator."""
    return text[start:end].rstrip("\r\n")


def _fenced_blocks(text: str) -> list[tuple[int, int, str, int, int]]:
    """Locate fenced code blocks with up to three leading spaces.

    Returns ``(start, end, info, body_start, body_end)`` tuples where *start*
    and *end* cover the whole block (opening fence through closing fence),
    *info* is the fence info string and *body_start*/*body_end* delimit the
    block body.  A fence nested inside another fenced block is content, not a
    block, so a ``mermaid`` sample shown inside a documentation fence is not
    mistaken for a real diagram.
    """
    blocks: list[tuple[int, int, str, int, int]] = []
    lines = _line_spans(text)
    index = 0
    while index < len(lines):
        start, end = lines[index]
        opening = _FENCE_OPEN_RE.match(_line_text(text, start, end))
        if opening is None:
            index += 1
            continue
        fence = opening.group("fence")
        info = opening.group("info").strip()
        index += 1
        body_start = end
        while index < len(lines):
            close_start, close_end = lines[index]
            closing = _FENCE_CLOSE_RE.match(_line_text(text, close_start, close_end))
            if (
                closing is not None
                and closing.group("fence")[0] == fence[0]
                and len(closing.group("fence")) >= len(fence)
            ):
                blocks.append((start, close_end, info, body_start, close_start))
                index += 1
                break
            index += 1
        else:
            # An unterminated fence runs to the end of the document.
            blocks.append((start, len(text), info, body_start, len(text)))
            break
    return blocks


def _fence_body_snippet(body: str) -> re.Match[str] | None:
    """Return the directive match when *body* is exactly one directive line.

    The directive must start at column 0: an indented body is a diagram with
    leading whitespace rather than an include.  Blank lines around the
    directive are tolerated; any other content is not.
    """
    lines = [line for line in body.splitlines() if line.strip()]
    if len(lines) != 1:
        return None
    return _SNIPPET_RE.fullmatch(lines[0])


def _extract_from_text(text: str) -> list[str]:
    """Extract raw mermaid diagram sources from a Markdown string.

    This helper intentionally returns blocks unchanged: it performs no snippet
    expansion.  ``extract_mermaid_blocks`` expands snippets up front (see
    :func:`expand_snippets`) and only then calls this function, so the blocks
    it returns are already fully expanded.  Expansion is scoped: a directive
    is substituted only when it is a whole column-0 line outside a fenced
    block or the entire unindented body of a mermaid fence, never when it is
    embedded in a diagram alongside other diagram text.

    Fences indented by up to three spaces count as code fences; four-space
    indented code does not.  A fence nested inside another fenced block is
    content rather than a block.  A documentation example therefore cannot
    contribute a diagram: the indented sample in
    AGENTS.md is not extracted, and the ```mermaid line inside the
    ``text`` example in CONTRIBUTING.md is not extracted either.

    ``_expand_snippet`` remains available as a single-block helper for callers
    that need to resolve one directive in isolation (it is re-exported from
    ``validate_mermaid`` for backward compatibility), but
    ``extract_mermaid_blocks`` deliberately no longer loops over blocks and
    applies it — doing so would duplicate the pre-pass and re-run the
    regular-file guard on already-expanded content.

    The scanner tolerates trailing whitespace on the opening fence line
    (e.g. ```mermaid   ) and Windows-style CRLF line endings.
    """
    return [
        text[body_start:body_end]
        for _start, _end, info, body_start, body_end in _fenced_blocks(text)
        if info == "mermaid"
    ]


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


def _read_resolved_snippet(abs_path: Path, base_dir: Path) -> str:
    """Read *abs_path* (already resolved and containment-checked) as text.

    The descriptor guard in :func:`read_regular_file` opens the path once and
    validates the descriptor with ``fstat``, so a directory, FIFO, socket or
    device is rejected without blocking; the detail string is surfaced as
    ``RuntimeError`` so callers fail closed.
    """
    content, status = read_regular_file(
        abs_path, allowed_root=base_dir, root_name="snippet base directory"
    )
    if content is None:
        raise RuntimeError(status.detail)
    return content


def _read_snippet(base_dir: Path, rel_path: str) -> str:
    """Read and return the content of the snippet referenced by *rel_path*.

    Resolves the path against *base_dir*, enforces that it stays inside
    *base_dir*, then reads it through :func:`_read_resolved_snippet`.  Both
    snippet expansion paths — the substitution loop in
    :func:`expand_snippets` and :func:`_expand_snippet` — resolve with
    :func:`_resolve_snippet_path` and then read through
    :func:`_read_resolved_snippet`, so the regular-file guard and the decode
    error cannot drift between them.
    """
    return _read_resolved_snippet(_resolve_snippet_path(base_dir, rel_path), base_dir)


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


_MAX_EXPAND_DEPTH = 10


def expand_snippets(text: str, base: Path | None = None) -> str:
    """Recursively expand all --8<-- directives in *text*.

    Paths are resolved relative to *base*.  When *base* is ``None`` it
    defaults to ``<repo>/docs/`` so callers that omit *base* (e.g. test
    code importing via conftest) still work.

    Expansion is applied depth-first: each directive is replaced by the expanded
    content of the file it names, and that content's directives are expanded
    before the enclosing text continues.  The resolved paths of the includes
    currently being expanded are tracked on a stack, so a path that repeats
    while it is still an ancestor is reported as a cycle rather than being
    confused with a chain that merely exceeds _MAX_EXPAND_DEPTH.  A chain of
    more than _MAX_EXPAND_DEPTH nested includes raises a distinct depth error,
    while a diamond (the same file included twice by different branches) expands
    normally because each path is popped before its sibling branch is read.

    Substitution is anchored to the places a directive can legally appear: a
    directive is replaced only when it is a whole line at column 0 outside any
    fenced code block, or when it is the entire unindented body of a mermaid
    fence.  A directive embedded in a mermaid fence alongside other diagram
    text is left untouched — splicing another diagram into a diagram would
    silently alter the block being validated, so such a block is validated as
    written and fails if it is not valid Mermaid.  Every non-mermaid fenced
    block is opaque: a directive inside one is example content, not an
    include, so a literal ``--8<-- "<section>/<slug>.mmd"`` sample nested in
    a ``text`` fence (as in CONTRIBUTING.md) or inside a four-space-indented
    code block (as in AGENTS.md) is left as documentation instead of being
    resolved as a missing file.

    A directive that cannot be expanded — missing target, non-regular target
    (a directory, FIFO, socket or device), path traversal, or an unresolvable
    path such as one containing an embedded null byte — raises ``RuntimeError``
    instead of being left unexpanded: silently skipping it would let validation
    pass without checking the referenced diagram.
    """
    if base is None:
        base = _repo_root() / "docs"
    stack: list[Path] = []

    def _replace(match: re.Match[str]) -> str:
        abs_path = _resolve_snippet_path(base, match.group(1))
        if abs_path in stack:
            chain = " -> ".join(str(path) for path in [*stack, abs_path])
            raise RuntimeError(
                f"Snippet expansion cycle detected: the includes form a loop ({chain})"
            )
        if len(stack) > _MAX_EXPAND_DEPTH:
            raise RuntimeError(
                "Snippet expansion reached the maximum depth of "
                f"{_MAX_EXPAND_DEPTH} nested includes; the include chain is "
                "longer than the expansion limit "
                "(increase _MAX_EXPAND_DEPTH if it is legitimate)"
            )
        stack.append(abs_path)
        try:
            return _expand(_read_resolved_snippet(abs_path, base))
        finally:
            stack.pop()

    def _expand(content: str) -> str:
        pieces: list[str] = []
        cursor = 0
        for start, end, info, body_start, body_end in _fenced_blocks(content):
            # Text outside any fenced block: only whole column-0 directive
            # lines are substituted, so indented examples pass through.
            pieces.append(_SNIPPET_RE.sub(_replace, content[cursor:start]))
            if info != "mermaid":
                # A fenced block is opaque: a directive inside it is example
                # content, not an include.  This is what keeps a literal
                # --8<-- sample nested in a ```text fence from being expanded.
                pieces.append(content[start:end])
            else:
                snippet = _fence_body_snippet(content[body_start:body_end])
                if snippet is None:
                    # The fence holds a diagram, not a snippet include: pass
                    # it through untouched so a directive inside the diagram
                    # cannot splice a second diagram into it.
                    pieces.append(content[start:end])
                else:
                    # Replace only the body, keeping the fence itself intact.
                    pieces.append(
                        content[start:body_start] + _replace(snippet) + content[body_end:end]
                    )
            cursor = end
        pieces.append(_SNIPPET_RE.sub(_replace, content[cursor:]))
        return "".join(pieces)

    return _expand(text)


def extract_mermaid_blocks_from_content(
    content: str,
    *,
    do_expand_snippets: bool = True,
    snippet_base: Path | None = None,
) -> list[str]:
    """Extract mermaid blocks from already-read, decoded *content*.

    This is the extraction half of :func:`extract_mermaid_blocks` without the
    input read, so a caller that has already opened and validated the document
    (the CLI work-list builder) does not read it twice.  The caller is
    responsible for the regular-file and decoding checks; *content* must be
    text, not bytes.

    *snippet_base* controls the root directory used to resolve snippet paths.
    It must match the ``base_path`` entry in the ``pymdownx.snippets``
    configuration in mkdocs.yml.  When ``None`` it defaults to
    ``<repo>/docs/``, which is the value configured in this project.  Using
    the Markdown file's parent directory would be wrong: snippet files live in
    ``docs/azure/files/<domain>/`` but diagram paths are authored relative to
    ``docs/`` so that ``azure/diagrams/…`` resolves to
    ``docs/azure/diagrams/…``.
    """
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


def extract_mermaid_blocks(
    md_path,
    *,
    do_expand_snippets: bool = True,
    snippet_base: Path | None = None,
) -> list[str]:
    """Extract (and optionally expand) mermaid blocks from *md_path*.

    When *do_expand_snippets* is True (the default), the document is expanded in
    a pre-pass before extraction, so every directive that is either top-level
    (outside a fenced code block) or the entire body of a mermaid fence is
    resolved against the referenced ``.mmd`` file and the actual diagram source
    is validated.  A directive embedded in a mermaid fence alongside other
    diagram text is left intact: expanding it would splice another diagram into
    the block being validated, silently altering what gets checked.  With
    ``do_expand_snippets`` False, directives are left intact
    and returned as raw blocks.

    The file is opened once and the resulting descriptor is checked with
    ``fstat`` before any bytes are read, so a directory, FIFO, socket or device
    is rejected with a ``RuntimeError`` without being read and without blocking
    on a FIFO.  Use :func:`extract_mermaid_blocks_from_content` when the
    caller already has the decoded text.

    *snippet_base* controls the root directory used to resolve snippet paths.
    It must match the ``base_path`` entry in the ``pymdownx.snippets``
    configuration in mkdocs.yml.  When ``None`` it defaults to
    ``<repo>/docs/``, which is the value configured in this project.  Using
    the Markdown file's parent directory would be wrong: snippet files live in
    ``docs/azure/files/<domain>/`` but diagram paths are authored relative to
    ``docs/`` so that ``azure/diagrams/…`` resolves to
    ``docs/azure/diagrams/…``.
    """
    content, status = read_regular_file(md_path)
    if content is None:
        raise RuntimeError(status.detail)
    return extract_mermaid_blocks_from_content(
        content,
        do_expand_snippets=do_expand_snippets,
        snippet_base=snippet_base,
    )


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
