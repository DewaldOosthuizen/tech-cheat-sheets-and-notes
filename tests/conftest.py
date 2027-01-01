"""Shared pytest fixtures and helpers for the tech-cheat-sheets-and-notes  test suite."""

from __future__ import annotations

import html
import os
import sys
from pathlib import Path

import yaml

# The PyMdown Snippets base_path as configured in mkdocs.yml.
# Snippet paths inside cheat-sheet files are relative to docs/, e.g.
#   --8<-- "azure/diagrams/networking/decision-flow.mmd"
# resolves to  <repo>/docs/azure/diagrams/networking/decision-flow.mmd
REPO_ROOT = Path(__file__).parent.parent
SCRIPTS_DIR = str(REPO_ROOT / "scripts")

if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)


def _env_tag_constructor(loader: yaml.SafeLoader, tag_suffix: str, node: yaml.Node) -> str:
    """Resolve MkDocs' `!ENV [NAME, default]` tag for test fixtures.

    `mkdocs.yml` uses `!ENV` so builds can override `site_url`. Fixtures load
    the file with a plain `SafeLoader`, which does not know the tag; resolve it
    the same way MkDocs does so the effective configuration is visible to tests.

    MkDocs uses the empty string when the variable is set to empty (it does not
    fall back to the default), so this resolver intentionally does not treat an
    empty value as unset. That is also why `make docs-build` unsets SITE_URL
    before invoking MkDocs instead of passing an empty value through.
    """
    key, default = loader.construct_sequence(node, deep=True)
    return os.environ.get(str(key), default)


yaml.SafeLoader.add_multi_constructor("!ENV", _env_tag_constructor)

# Re-export the canonical snippet expansion implementation from scripts/
# so test files can use `from conftest import expand_snippets` without
# importing validate_mermaid directly.
from validate_mermaid import _MAX_EXPAND_DEPTH, _SNIPPET_RE, expand_snippets  # noqa: E402,F401


def assert_text_contains(text: str, expected: str) -> None:
    """Assert that text contains the expected substring.

    Args:
        text: The complete text to inspect.
        expected: The substring that must be present.

    Raises:
        AssertionError: If the expected substring is absent.
    """
    assert expected in text, f"Expected text to contain {expected!r}"


def assert_text_not_contains(text: str, unexpected: str) -> None:
    """Assert that text does not contain the unexpected substring.

    Args:
        text: The complete text to inspect.
        unexpected: The substring that must be absent.

    Raises:
        AssertionError: If the unexpected substring is present.
    """
    assert unexpected not in text, f"Expected text not to contain {unexpected!r}"


def unescape_abbrev_text(text: str) -> str:
    """Unescape HTML entities in abbreviation text without rewriting hyphens.

    Entities are converted to their characters before comparison. Hyphens are
    deliberately never replaced with spaces, so hyphenated terms such as
    ``EC2-Classic`` survive unescaping intact. This helper performs no Unicode
    normalisation (``unicodedata.normalize``) or whitespace collapsing; call
    that explicitly if a caller needs it.

    Args:
        text: The raw abbreviation text, possibly containing HTML entities.

    Returns:
        The text with all HTML entities converted to their characters.

    Raises:
        None: html.unescape is total over ``str`` input.
    """
    return html.unescape(text)
