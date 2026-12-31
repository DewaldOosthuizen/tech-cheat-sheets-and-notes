"""Regression test for the local Markdown lint gate.

`make ci` must lint Markdown with the same pinned markdownlint-cli2 release
that the PR Gate action bundles (0.25.0). The Makefile target must install
Node dependencies first and invoke the local binary; a bare
`npx markdownlint-cli2` can prompt to fetch a different version from the
registry and fail in non-interactive environments.

The pin is checked against package.json, the root and resolved entries of
package-lock.json, the PR Gate workflow action that bundles the CLI, and the
pre-commit hook, so a bump that forgets the lockfile, the resolved install,
the workflow pin, or the pre-commit hook fails the suite instead of shipping
two different CLIs.
"""

from __future__ import annotations

import json
import re

import yaml
from conftest import REPO_ROOT

PACKAGE_JSON = REPO_ROOT / "package.json"
LOCK_FILE = REPO_ROOT / "package-lock.json"
PR_GATE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "pr-gate.yml"
PRE_COMMIT_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"
MAKEFILE = REPO_ROOT / "Makefile"
PINNED_VERSION = "0.25.0"
# The PR Gate pins the action by full commit SHA because tags can move. Each
# known action commit maps to the markdownlint-cli2 version its bundle
# contains; a bump must land on a commit listed here with the new version, so
# editing only the workflow comment cannot hide a stale bundle.
MARKDOWNLINT_ACTION_SHA = "411df41c97c6d7f8936bbdd3dd4704d0bb61105c"
MARKDOWNLINT_ACTION_BUNDLED_VERSIONS = {
    MARKDOWNLINT_ACTION_SHA: PINNED_VERSION,
    # The v25.1.0 tag commit bundles markdownlint-cli2 0.24.2, so it must not
    # be reintroduced as the CI pin.
    "3ce8f712b5d8f31acd8e201be6d97e3d2bb23eb7": "0.24.2",
}

ACTION_REF_PATTERN = re.compile(
    r"^\s*uses:\s*DavidAnson/markdownlint-cli2-action@(?P<ref>[^\s#]+)\s*"
    r"#\s*(?P<comment>.+?)\s*$",
    re.MULTILINE,
)


def _locked_markdownlint_version() -> str:
    """Return the markdownlint-cli2 version recorded in the lockfile root."""
    lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
    return lock["packages"][""]["devDependencies"]["markdownlint-cli2"]


def _resolved_markdownlint_version() -> str:
    """Return the markdownlint-cli2 version installed under node_modules in the lockfile."""
    lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
    return lock["packages"]["node_modules/markdownlint-cli2"]["version"]


def _pr_gate_action_ref_and_comment() -> tuple[str, str]:
    """Return the markdownlint-cli2-action ref and its trailing version comment."""
    content = PR_GATE_WORKFLOW.read_text(encoding="utf-8")
    matches = ACTION_REF_PATTERN.findall(content)
    assert len(matches) == 1, "pr-gate.yml must pin exactly one markdownlint-cli2-action"
    ref, comment = matches[0]
    return ref, comment


def _pre_commit_markdownlint_revision() -> str:
    """Return the rev DavidAnson/markdownlint-cli2 is pinned to in pre-commit."""
    config = yaml.safe_load(PRE_COMMIT_CONFIG.read_text(encoding="utf-8"))
    for repo in config.get("repos", []):
        if str(repo.get("repo", "")).endswith("DavidAnson/markdownlint-cli2"):
            return repo["rev"]
    raise AssertionError(".pre-commit-config.yaml must pin DavidAnson/markdownlint-cli2")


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
        assert _resolved_markdownlint_version() == PINNED_VERSION, (
            "package-lock.json must install the pinned version, not just declare it"
        )

    def test_pr_gate_action_matches_pinned_cli_version(self) -> None:
        ref, comment = _pr_gate_action_ref_and_comment()
        assert re.fullmatch(r"[0-9a-f]{40}", ref), (
            "pr-gate.yml must pin the markdownlint action to a full commit SHA, "
            f"not a tag or branch: {ref!r}"
        )
        assert ref == MARKDOWNLINT_ACTION_SHA, (
            "pr-gate.yml must pin the markdownlint-cli2 action to "
            f"{MARKDOWNLINT_ACTION_SHA}, the commit verified to bundle "
            f"markdownlint-cli2 {PINNED_VERSION}; got {ref!r}"
        )
        bundled = MARKDOWNLINT_ACTION_BUNDLED_VERSIONS.get(ref)
        assert bundled == PINNED_VERSION, (
            "the markdownlint-cli2 action commit must be mapped to the pinned "
            f"CLI version (got {bundled!r} for {ref!r})"
        )
        assert f"markdownlint-cli2 {PINNED_VERSION}" in comment, (
            "pr-gate.yml action comment must record the CLI version bundled by the action "
            f"(got: {comment!r})"
        )

    def test_pr_gate_verifies_action_bundle_not_comment(self) -> None:
        content = PR_GATE_WORKFLOW.read_text(encoding="utf-8")
        match = re.search(
            r"(?ms)^      - name: Verify action bundles pinned markdownlint-cli2\n"
            r"(?P<body>.*?)(?=^      - name:|\Z)",
            content,
        )
        assert match, (
            "pr-gate.yml must verify the action's bundled CLI version instead of "
            "trusting its trailing comment"
        )
        body = match.group("body")
        assert "fetch -q --depth 1 origin" in body, (
            "the bundle verification must fetch the action at the pinned SHA"
        )
        assert "dist/index.mjs" in body, (
            "the bundle verification must inspect the action's bundled CLI"
        )
        assert "package.json" in body, (
            "the bundle verification must compare against the version pinned in package.json"
        )

    def test_pre_commit_hook_uses_pinned_cli_version(self) -> None:
        revision = _pre_commit_markdownlint_revision()
        assert revision.removeprefix("v") == PINNED_VERSION, (
            ".pre-commit-config.yaml must pin the markdownlint-cli2 hook to the "
            f"same version as package.json (got {revision!r})"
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
