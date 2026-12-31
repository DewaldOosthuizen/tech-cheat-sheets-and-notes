"""Regression test for the local Markdown lint gate.

`make ci` must lint Markdown with the same pinned markdownlint-cli2 release
that the PR Gate action bundles (0.25.0). The Makefile target must install
Node dependencies first and invoke the local binary; a bare
`npx markdownlint-cli2` can prompt to fetch a different version from the
registry and fail in non-interactive environments.

The pin is checked against package.json and the root entry of
package-lock.json so a bump that forgets either the lockfile or the pinned
expectation fails the suite instead of shipping two different CLIs.
"""

from __future__ import annotations

import json
import re

from conftest import REPO_ROOT

PACKAGE_JSON = REPO_ROOT / "package.json"
LOCK_FILE = REPO_ROOT / "package-lock.json"
MAKEFILE = REPO_ROOT / "Makefile"
PINNED_VERSION = "0.25.0"


def _locked_markdownlint_version() -> str:
    """Return the markdownlint-cli2 version recorded in the lockfile root."""
    lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
    return lock["packages"][""]["devDependencies"]["markdownlint-cli2"]


def _markdownlint_section() -> str:
    """Return the Makefile target definition for `markdownlint`."""
    content = MAKEFILE.read_text(encoding="utf-8")
    match = re.search(
        r"^markdownlint:.*?(?=^[A-Za-z0-9_-]+:|\Z)",
        content,
        re.MULTILINE | re.DOTALL,
    )
    assert match, "Makefile must define a markdownlint target"
    return match.group(0)


class TestMarkdownlintLocalGate:
    """The local Markdown lint must use the pinned, already-installed CLI."""

    def test_markdownlint_cli_is_pinned_to_ci_version(self) -> None:
        dependencies = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
        assert dependencies["devDependencies"]["markdownlint-cli2"] == PINNED_VERSION
        assert _locked_markdownlint_version() == PINNED_VERSION, (
            "package-lock.json must record the same markdownlint-cli2 pin as package.json"
        )

    def test_markdownlint_target_installs_node_dependencies(self) -> None:
        section = _markdownlint_section()
        assert re.search(r"^markdownlint:\s*npm-deps\b", section, re.MULTILINE), (
            "make markdownlint must depend on npm-deps so the pinned CLI is present"
        )

    def test_markdownlint_target_uses_local_binary(self) -> None:
        section = _markdownlint_section()
        assert "npx markdownlint-cli2" not in section, (
            "make markdownlint must not rely on npx to fetch the CLI"
        )
        assert "node_modules/.bin/markdownlint-cli2" in section

    def test_markdownlint_target_passes_repository_config(self) -> None:
        section = _markdownlint_section()
        assert "--config .markdownlint-cli2.yaml" in section
