"""Tests for the GitHub Actions and Dependabot dependency maintenance policy.

Covers:
  - every third-party ``uses:`` reference in both workflows is pinned to a
    40-character commit SHA with a readable version comment
  - ``actions/setup-python`` is on v7.1.0 in both workflows
  - Dependabot has weekly, independently grouped entries for GitHub Actions,
    npm, uv, and pip
  - CONTRIBUTING.md and .github/copilot-instructions.md state the pinning
    policy, the weekly grouped cadence, and the npm compatibility constraints
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
PR_GATE = REPO_ROOT / ".github" / "workflows" / "pr-gate.yml"
RELEASE = REPO_ROOT / ".github" / "workflows" / "release.yml"
DEPENDABOT = REPO_ROOT / ".github" / "dependabot.yml"
COPILOT_INSTRUCTIONS = REPO_ROOT / ".github" / "copilot-instructions.md"
CONTRIBUTING = REPO_ROOT / "CONTRIBUTING.md"

SETUP_PYTHON_SHA = "6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"
SETUP_PYTHON_VERSION = "v7.1.0"
WORKFLOWS = (PR_GATE, RELEASE)

EXPECTED_ACTIONS = {
    PR_GATE.name: {
        "actions/checkout": ("3d3c42e5aac5ba805825da76410c181273ba90b1", "v7.0.1"),
        "DavidAnson/markdownlint-cli2-action": (
            "3ce8f712b5d8f31acd8e201be6d97e3d2bb23eb7",
            "v25.1.0",
        ),
        "actions/setup-python": (SETUP_PYTHON_SHA, SETUP_PYTHON_VERSION),
        "actions/setup-node": ("8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce", "v7.2.0"),
        "actions/cache": ("55cc8345863c7cc4c66a329aec7e433d2d1c52a9", "v6.1.0"),
    },
    RELEASE.name: {
        "actions/checkout": ("3d3c42e5aac5ba805825da76410c181273ba90b1", "v7.0.1"),
        "actions/setup-node": ("8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce", "v7.2.0"),
        "actions/setup-python": (SETUP_PYTHON_SHA, SETUP_PYTHON_VERSION),
        "actions/upload-artifact": (
            "cf430e030ddbb5b0abf93d22962f4752f3646cd9",
            "v7.0.2",
        ),
    },
}


def _action_refs(
    workflow: Path,
) -> list[tuple[int, str, str, str | None]]:
    """Return ``(line number, action, ref, version comment)`` for every ``uses:`` entry."""
    refs: list[tuple[int, str, str, str | None]] = []
    for number, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), start=1):
        match = re.match(r"^\s*uses:\s*(?P<ref>\S+)(?:\s+#\s*(?P<comment>\S+))?\s*$", line)
        if not match:
            continue
        value = match.group("ref")
        if value.startswith(("./", "docker://")):
            continue
        assert "@" in value, f"{workflow.name}:{number} has an unpinned action: {value}"
        action, sha = value.split("@", 1)
        refs.append((number, action, sha, match.group("comment")))
    return refs


def _dependabot_updates() -> dict[str, dict]:
    """Return the Dependabot update entries keyed by package ecosystem."""
    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    assert config["version"] == 2, "dependabot.yml must keep the v2 schema"
    updates = config["updates"]
    assert updates, "dependabot.yml must declare update entries"
    return {entry["package-ecosystem"]: entry for entry in updates}


class TestWorkflowActionPinning:
    """Both workflows pin every third-party action to a full SHA."""

    @pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda path: path.name)
    def test_every_action_has_full_sha_and_version_comment(self, workflow: Path):
        refs = _action_refs(workflow)
        assert refs, f"{workflow.name} must declare action references"
        for number, action, sha, comment in refs:
            assert re.fullmatch(r"[0-9a-f]{40}", sha), (
                f"{workflow.name}:{number} {action} must use a 40-character SHA, got {sha!r}"
            )
            assert comment is not None and re.fullmatch(r"v\d+\.\d+\.\d+", comment), (
                f"{workflow.name}:{number} {action} needs a # vX.Y.Z comment, got {comment!r}"
            )

    @pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda path: path.name)
    def test_action_inventory_matches_reviewed_releases(self, workflow: Path):
        observed = {
            action: (sha, comment) for _, action, sha, comment in _action_refs(workflow)
        }
        expected = EXPECTED_ACTIONS[workflow.name]
        assert set(observed) == set(expected), (
            f"{workflow.name} actions changed: expected {sorted(expected)}, "
            f"found {sorted(observed)}"
        )
        for action, (sha, comment) in expected.items():
            assert observed[action] == (sha, comment), (
                f"{workflow.name}: {action} must stay at {comment} ({sha}), "
                f"found {observed[action][1]} ({observed[action][0]})"
            )

    @pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda path: path.name)
    def test_setup_python_is_pinned_to_v7_1_0(self, workflow: Path):
        setup = [ref for ref in _action_refs(workflow) if ref[1] == "actions/setup-python"]
        assert len(setup) == 4, f"{workflow.name} must reference setup-python four times"
        for number, _, sha, comment in setup:
            assert sha == SETUP_PYTHON_SHA, (
                f"{workflow.name}:{number} setup-python must use {SETUP_PYTHON_SHA}"
            )
            assert comment == SETUP_PYTHON_VERSION, (
                f"{workflow.name}:{number} setup-python must be commented {SETUP_PYTHON_VERSION}"
            )

    def test_setup_python_occurrences_total_eight(self):
        total = sum(
            len([ref for ref in _action_refs(workflow) if ref[1] == "actions/setup-python"])
            for workflow in WORKFLOWS
        )
        assert total == 8, f"expected eight setup-python references, found {total}"


class TestDependabotGrouping:
    """Dependabot keeps four ecosystems on one weekly cadence with independent groups."""

    def test_all_four_ecosystems_are_configured(self):
        updates = _dependabot_updates()
        assert set(updates) == {"github-actions", "npm", "uv", "pip"}, (
            f"expected github-actions, npm, uv, and pip entries, found {sorted(updates)}"
        )

    @pytest.mark.parametrize(
        "ecosystem", ["github-actions", "npm", "uv", "pip"], ids=lambda value: value
    )
    def test_each_ecosystem_is_scheduled_weekly(self, ecosystem: str):
        schedule = _dependabot_updates()[ecosystem]["schedule"]
        assert schedule["interval"] == "weekly", f"{ecosystem} must run weekly"
        assert schedule.get("day") == "monday", f"{ecosystem} must run on Mondays"
        assert schedule.get("time") == "06:00", f"{ecosystem} must run at 06:00"
        assert schedule.get("timezone") == "Etc/UTC", f"{ecosystem} must use UTC"

    def test_github_actions_updates_are_grouped(self):
        groups = _dependabot_updates()["github-actions"]["groups"]
        assert set(groups) == {"github-actions"}
        group = groups["github-actions"]
        assert group["applies-to"] == "version-updates"
        assert group["patterns"] == ["*"]

    def test_npm_uv_and_pip_groups_are_distinct(self):
        groups = {
            ecosystem: set(_dependabot_updates()[ecosystem].get("groups", {}))
            for ecosystem in ("npm", "uv", "pip")
        }
        assert groups["npm"] == {"npm-dependencies"}
        assert groups["uv"] == {"uv-dependencies"}
        assert groups["pip"] == {"dev-dependencies"}
        assert len({next(iter(names)) for names in groups.values()}) == 3, (
            "npm, uv, and pip must not share a group name"
        )

    @pytest.mark.parametrize(
        ("ecosystem", "group_name"),
        [
            ("npm", "npm-dependencies"),
            ("uv", "uv-dependencies"),
            ("pip", "dev-dependencies"),
        ],
    )
    def test_each_npm_style_group_covers_all_patterns(
        self, ecosystem: str, group_name: str
    ):
        group = _dependabot_updates()[ecosystem]["groups"][group_name]
        assert group["patterns"] == ["*"]

    def test_existing_assignees_and_labels_are_preserved(self):
        updates = _dependabot_updates()
        for ecosystem in ("github-actions", "npm", "pip"):
            entry = updates[ecosystem]
            assert entry["assignees"] == ["DewaldOosthuizen"], (
                f"{ecosystem} must retain its assignee"
            )
            assert "dependencies" in entry["labels"], (
                f"{ecosystem} must retain the dependencies label"
            )
        assert "github_actions" in updates["github-actions"]["labels"]
        assert "python" in updates["pip"]["labels"]
        assert updates["uv"]["assignees"] == ["DewaldOosthuizen"]
        assert "dependencies" in updates["uv"]["labels"]


class TestDependencyGuidance:
    """Long-lived guidance states the pinning policy, cadence, and constraints."""

    def test_contributing_policy_covers_both_workflows_without_stale_example(self):
        text = CONTRIBUTING.read_text(encoding="utf-8")
        section = text.split("## GitHub Actions Pinning Policy", 1)[1]
        assert ".github/workflows/pr-gate.yml" in section, (
            "CONTRIBUTING.md must cover pr-gate.yml"
        )
        assert ".github/workflows/release.yml" in section, (
            "CONTRIBUTING.md must cover release.yml"
        )
        assert "40-character hexadecimal" in section
        assert "version comment" in section
        assert "v4.2.2" not in section, "the stale v4.2.2 example must be removed"
        assert "Movable tags" in section and "prohibited" in section
        assert "pull request description" in section, (
            "the action inventory must live in the PR description, not the guide"
        )

    def test_copilot_instructions_document_policy_and_constraints(self):
        text = COPILOT_INSTRUCTIONS.read_text(encoding="utf-8")
        assert ".github/workflows/pr-gate.yml" in text
        assert ".github/workflows/release.yml" in text
        assert "40-character" in text
        assert "# vX.Y.Z" in text
        assert "mutable" in text.lower() and "prohibited" in text.lower()
        lowered = text.lower()
        assert "weekly" in lowered
        for group in ("github-actions", "npm-dependencies", "uv-dependencies", "dev-dependencies"):
            assert group in lowered, f"copilot instructions must document the {group} group"
        assert "puppeteer@26.3.0" in text
        assert "node >=22.12" in lowered
        assert "^25.0.0" in text
        assert "mermaid-cli@12.2.0" in text
        assert "do not force" in lowered or "must not force" in lowered