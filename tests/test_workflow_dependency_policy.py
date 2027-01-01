"""Tests for the GitHub Actions and Dependabot dependency maintenance policy.

Covers:
  - every third-party ``uses:`` reference in both workflows is pinned to a
    40-character commit SHA with a readable ``# vX.Y.Z`` version comment
  - ``actions/setup-python`` is on v7.1.0 or newer in both workflows
  - every action used by the workflows is in the reviewed allowlist
  - Dependabot has weekly, independently grouped entries for GitHub Actions,
    npm, uv, and pip
  - CONTRIBUTING.md and .github/copilot-instructions.md state the pinning
    policy, the weekly grouped cadence, and the npm compatibility constraints
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
PR_GATE = REPO_ROOT / ".github" / "workflows" / "pr-gate.yml"
RELEASE = REPO_ROOT / ".github" / "workflows" / "release.yml"
DEPENDABOT = REPO_ROOT / ".github" / "dependabot.yml"
COPILOT_INSTRUCTIONS = REPO_ROOT / ".github" / "copilot-instructions.md"
CONTRIBUTING = REPO_ROOT / "CONTRIBUTING.md"

SETUP_PYTHON_MIN_VERSION = (7, 1, 0)

# Actions the maintainers have reviewed for pinning. Bumping an action's SHA or
# version comment requires no test change; adding a *new* action requires an
# entry here (see CONTRIBUTING.md section 13).
ALLOWED_ACTIONS = frozenset(
    {
        "actions/cache",
        "actions/checkout",
        "actions/setup-node",
        "actions/setup-python",
        "actions/upload-artifact",
        "DavidAnson/markdownlint-cli2-action",
    }
)
WORKFLOWS = (PR_GATE, RELEASE)
LOCAL_ACTION_PREFIXES = ("./", "docker://")

REQUIRED_ECOSYSTEMS = ("github-actions", "npm", "uv", "pip")
REQUIRED_SCHEDULE = {
    "interval": "weekly",
    "day": "monday",
    "time": "06:00",
    "timezone": "Etc/UTC",
}
REQUIRED_GROUPS = {
    "github-actions": "github-actions",
    "npm": "npm-dependencies",
    "uv": "uv-dependencies",
    "pip": "dev-dependencies",
}
REQUIRED_LABELS = {
    "github-actions": ("dependencies", "github_actions"),
    "npm": ("dependencies",),
    "uv": ("dependencies",),
    "pip": ("dependencies", "python"),
}
ASSIGNEE = "DewaldOosthuizen"


class UsesEntry(NamedTuple):
    """A ``uses:`` value and the 1-based line it appears on."""

    line: int
    value: str


def _uses_entries(text: str, source: str) -> list[UsesEntry]:
    """Return every ``uses:`` value in ``text`` with its line number.

    Parsing the document as YAML means both the mapping form
    (``uses: owner/repo@sha  # v1.2.3``) and the compact list form
    (``- uses: owner/repo@sha  # v1.2.3``) are found instead of skipped. A
    ``uses`` value that is not a scalar string is an error.
    """
    try:
        document = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        raise AssertionError(f"{source}: invalid YAML: {error}") from error
    if document is None:
        raise AssertionError(f"{source}: workflow is empty")

    entries: list[UsesEntry] = []

    def walk(node: yaml.Node) -> None:
        if isinstance(node, yaml.MappingNode):
            for key_node, value_node in node.value:
                key = key_node.value if isinstance(key_node, yaml.ScalarNode) else None
                if key == "uses":
                    if not isinstance(value_node, yaml.ScalarNode):
                        raise AssertionError(
                            f"{source}:{value_node.start_mark.line + 1}: "
                            "'uses' must be a scalar action reference"
                        )
                    entries.append(UsesEntry(value_node.start_mark.line + 1, value_node.value))
                    continue
                walk(value_node)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                walk(item)

    walk(document)
    return entries


def _comment_on_line(text: str, line: int) -> str | None:
    """Return the trailing ``# comment`` on ``line``, or None when absent."""
    lines = text.splitlines()
    if not 1 <= line <= len(lines):
        return None
    match = re.search(r"\s+#(?P<comment>.*?)\s*$", lines[line - 1])
    return match.group("comment").strip() if match else None


def _action_name(value: str) -> str:
    """Return the ``owner/repo`` portion of a ``uses`` value."""
    return value.split("@", 1)[0]


def _action_violations(text: str, source: str) -> list[str]:
    """Return every pinning-policy violation in ``text``; empty when compliant."""
    violations: list[str] = []
    for entry in _uses_entries(text, source):
        value = entry.value
        if value.startswith(LOCAL_ACTION_PREFIXES):
            continue
        action, separator, ref = value.partition("@")
        if not separator:
            violations.append(f"{source}:{entry.line} {action!r} is missing an @version/ref")
            continue
        comment = _comment_on_line(text, entry.line)
        if not re.fullmatch(r"[0-9a-f]{40}", ref):
            violations.append(
                f"{source}:{entry.line} {action} must use a 40-character commit SHA, got {ref!r}"
            )
        if not re.search(r"v\d+\.\d+\.\d+", comment or ""):
            violations.append(
                f"{source}:{entry.line} {action} needs a # vX.Y.Z comment, got {comment!r}"
            )
    return violations


def _used_actions(text: str, source: str) -> set[str]:
    """Return the third-party action names referenced in ``text``."""
    actions: set[str] = set()
    for entry in _uses_entries(text, source):
        value = entry.value
        if value.startswith(LOCAL_ACTION_PREFIXES):
            continue
        action, separator, _ = value.partition("@")
        if separator:
            actions.add(action)
    return actions


def _workflow_with_steps(*lines: str) -> str:
    """Return a minimal workflow containing the given raw step lines."""
    body = "\n".join(line.rstrip("\n") for line in lines)
    return (
        "name: negative\n"
        "on: push\n"
        "jobs:\n"
        "  test:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        f"{body}\n"
    )


def _dependabot_text() -> str:
    return DEPENDABOT.read_text(encoding="utf-8")


DEPENDABOT_TEXT = _dependabot_text()


def _dependabot_entries() -> dict[str, dict]:
    """Return the Dependabot update entries keyed by package ecosystem.

    Raises an AssertionError describing the problem instead of letting a
    missing entry surface as a bare KeyError.
    """
    try:
        config = yaml.safe_load(DEPENDABOT_TEXT)
    except yaml.YAMLError as error:
        raise AssertionError(f".github/dependabot.yml: invalid YAML: {error}") from error
    if not isinstance(config, dict):
        raise AssertionError(".github/dependabot.yml: expected a mapping at the top level")
    updates = config.get("updates")
    if not isinstance(updates, list):
        raise AssertionError(".github/dependabot.yml: 'updates' must be a list")
    entries: dict[str, dict] = {}
    for index, entry in enumerate(updates, start=1):
        if not isinstance(entry, dict) or "package-ecosystem" not in entry:
            raise AssertionError(
                f".github/dependabot.yml: update entry {index} must declare 'package-ecosystem'"
            )
        ecosystem = entry["package-ecosystem"]
        if ecosystem in entries:
            raise AssertionError(f".github/dependabot.yml: duplicate entry for {ecosystem!r}")
        entries[ecosystem] = entry
    return entries


def _dependabot_violations(text: str, source: str = ".github/dependabot.yml") -> list[str]:
    """Return every Dependabot configuration violation in ``text``; empty when compliant."""
    violations: list[str] = []
    try:
        config = yaml.safe_load(text)
    except yaml.YAMLError as error:
        return [f"{source}: invalid YAML: {error}"]
    if not isinstance(config, dict):
        return [f"{source}: expected a mapping at the top level"]
    if config.get("version") != 2:
        violations.append(f"{source}: dependabot.yml must keep the v2 schema")

    updates = config.get("updates")
    if not isinstance(updates, list) or not updates:
        violations.append(f"{source}: must declare update entries")
        return violations

    entries: dict[str, dict] = {}
    for index, entry in enumerate(updates, start=1):
        if not isinstance(entry, dict) or "package-ecosystem" not in entry:
            violations.append(f"{source}: update entry {index} must declare 'package-ecosystem'")
            continue
        ecosystem = entry["package-ecosystem"]
        if ecosystem in entries:
            violations.append(f"{source}: duplicate update entry for {ecosystem!r}")
        entries[ecosystem] = entry

    missing = sorted(set(REQUIRED_ECOSYSTEMS) - set(entries))
    if missing:
        violations.append(f"{source}: missing update entries for {missing}")

    for ecosystem in REQUIRED_ECOSYSTEMS:
        entry = entries.get(ecosystem)
        if entry is None:
            continue
        schedule = entry.get("schedule")
        if not isinstance(schedule, dict):
            violations.append(f"{source}: {ecosystem} must declare a 'schedule' mapping")
        else:
            for key, expected in REQUIRED_SCHEDULE.items():
                if schedule.get(key) != expected:
                    violations.append(
                        f"{source}: {ecosystem} schedule must set {key}: {expected!r}, "
                        f"found {schedule.get(key)!r}"
                    )
        groups = entry.get("groups", {})
        if not isinstance(groups, dict):
            violations.append(f"{source}: {ecosystem} 'groups' must be a mapping")
            groups = {}
        group_name = REQUIRED_GROUPS[ecosystem]
        group = groups.get(group_name)
        if not isinstance(group, dict):
            violations.append(f"{source}: {ecosystem} must define a group named {group_name!r}")
        else:
            if group.get("applies-to") != "version-updates":
                violations.append(
                    f"{source}: {ecosystem} group {group_name!r} must set "
                    "applies-to: version-updates"
                )
            if group.get("patterns") != ["*"]:
                violations.append(f"{source}: {ecosystem} group {group_name!r} must pattern '*'")
        labels = entry.get("labels", [])
        if not isinstance(labels, list):
            violations.append(f"{source}: {ecosystem} 'labels' must be a list")
            labels = []
        missing_labels = [label for label in REQUIRED_LABELS[ecosystem] if label not in labels]
        if missing_labels:
            violations.append(f"{source}: {ecosystem} must retain the labels {missing_labels}")
        assignees = entry.get("assignees")
        if assignees != [ASSIGNEE]:
            violations.append(
                f"{source}: {ecosystem} must retain the assignee {ASSIGNEE!r}, found {assignees!r}"
            )
    return violations


def _dependabot_text_with(ecosystem: str, **changes: object) -> str:
    """Return a copy of the real Dependabot config with one entry modified."""
    config = yaml.safe_load(DEPENDABOT_TEXT)
    entry = next(item for item in config["updates"] if item["package-ecosystem"] == ecosystem)
    for key, value in changes.items():
        entry[key] = value
    return yaml.safe_dump(config, sort_keys=False)


def _contributing_section_13() -> str:
    """Return CONTRIBUTING.md section 13 with normalized whitespace."""
    text = CONTRIBUTING.read_text(encoding="utf-8")
    section = text.split("## 13. Dependabot update strategy", 1)[1]
    return " ".join(section.split("## 14.", 1)[0].split())


class TestWorkflowActionPinning:
    """Both workflows pin every third-party action to a full SHA."""

    @pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda path: path.name)
    def test_every_action_is_pinned_to_a_full_sha_with_version_comment(self, workflow: Path):
        violations = _action_violations(workflow.read_text(encoding="utf-8"), workflow.name)
        assert violations == [], "\n".join(violations)

    @pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda path: path.name)
    def test_every_action_is_in_the_reviewed_allowlist(self, workflow: Path):
        used = _used_actions(workflow.read_text(encoding="utf-8"), workflow.name)
        unknown = sorted(used - ALLOWED_ACTIONS)
        assert not unknown, (
            f"{workflow.name} uses actions outside the reviewed allowlist: {unknown}. "
            "Add each new action to ALLOWED_ACTIONS in this test (CONTRIBUTING.md "
            "section 13); bumping an allowed action needs no test change."
        )

    def test_allowlist_matches_actions_used_by_the_workflows(self):
        used: set[str] = set()
        for workflow in WORKFLOWS:
            used |= _used_actions(workflow.read_text(encoding="utf-8"), workflow.name)
        stale = sorted(ALLOWED_ACTIONS - used)
        assert not stale, f"ALLOWED_ACTIONS contains actions no workflow uses: {stale}"

    @pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda path: path.name)
    def test_setup_python_is_pinned_to_v7_1_0_or_newer(self, workflow: Path):
        text = workflow.read_text(encoding="utf-8")
        refs = [
            (entry.line, entry.value.partition("@")[2], _comment_on_line(text, entry.line))
            for entry in _uses_entries(text, workflow.name)
            if _action_name(entry.value) == "actions/setup-python" and "@" in entry.value
        ]
        assert refs, f"{workflow.name} must reference actions/setup-python"
        shas = {ref for _, ref, _ in refs}
        versions = {comment for _, _, comment in refs}
        assert len(shas) == 1, (
            f"{workflow.name} must pin setup-python to one SHA, found {sorted(shas)}"
        )
        assert len(versions) == 1, (
            f"{workflow.name} must use one setup-python version comment, found {versions!r}"
        )
        version = next(iter(versions))
        assert version is not None and re.fullmatch(r"v\d+\.\d+\.\d+", version), (
            f"{workflow.name}: every setup-python reference needs a # vX.Y.Z comment, "
            f"found {versions!r}"
        )
        parsed = tuple(int(part) for part in version[1:].split("."))
        assert parsed >= SETUP_PYTHON_MIN_VERSION, (
            f"{workflow.name}: actions/setup-python must be v7.1.0 or newer, found {version}"
        )


class TestDependabotGrouping:
    """Dependabot keeps four ecosystems on one weekly cadence with independent groups."""

    def test_all_four_ecosystems_are_configured(self):
        entries = _dependabot_entries()
        assert set(entries) == set(REQUIRED_ECOSYSTEMS), (
            f"expected {sorted(REQUIRED_ECOSYSTEMS)}, found {sorted(entries)}"
        )

    @pytest.mark.parametrize("ecosystem", REQUIRED_ECOSYSTEMS, ids=lambda value: value)
    def test_each_ecosystem_is_scheduled_weekly(self, ecosystem: str):
        schedule = _dependabot_entries()[ecosystem]["schedule"]
        for key, expected in REQUIRED_SCHEDULE.items():
            assert schedule.get(key) == expected, (
                f"{ecosystem} schedule must set {key}: {expected!r}, found {schedule.get(key)!r}"
            )

    def test_github_actions_updates_are_grouped(self):
        groups = _dependabot_entries()["github-actions"]["groups"]
        assert list(groups) == ["github-actions"], (
            f"expected one github-actions group, found {list(groups)}"
        )
        group = groups["github-actions"]
        assert group["applies-to"] == "version-updates"
        assert group["patterns"] == ["*"]

    def test_npm_uv_and_pip_groups_are_distinct(self):
        groups = {
            ecosystem: set(_dependabot_entries()[ecosystem].get("groups", {}))
            for ecosystem in ("npm", "uv", "pip")
        }
        assert groups == {
            "npm": {"npm-dependencies"},
            "uv": {"uv-dependencies"},
            "pip": {"dev-dependencies"},
        }
        assert len({next(iter(names)) for names in groups.values()}) == 3

    @pytest.mark.parametrize(
        ("ecosystem", "group_name"),
        [
            ("github-actions", "github-actions"),
            ("npm", "npm-dependencies"),
            ("uv", "uv-dependencies"),
            ("pip", "dev-dependencies"),
        ],
    )
    def test_each_group_covers_all_patterns(self, ecosystem: str, group_name: str):
        group = _dependabot_entries()[ecosystem]["groups"][group_name]
        assert group["patterns"] == ["*"]

    def test_existing_assignees_and_labels_are_preserved(self):
        entries = _dependabot_entries()
        for ecosystem in REQUIRED_ECOSYSTEMS:
            entry = entries[ecosystem]
            assert entry["assignees"] == [ASSIGNEE], (
                f"{ecosystem} must retain its assignee {ASSIGNEE!r}"
            )
            missing = [
                label for label in REQUIRED_LABELS[ecosystem] if label not in entry["labels"]
            ]
            assert not missing, f"{ecosystem} must retain the labels {missing}"


class TestPolicyRejectsInvalidInput:
    """The policy helpers report violations instead of silently skipping input."""

    @pytest.mark.parametrize(
        ("step", "needle"),
        [
            ("      - uses: actions/checkout@v4", "40-character commit SHA"),
            (
                "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                "needs a # vX.Y.Z comment",
            ),
            (
                "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
                "  # patched",
                "needs a # vX.Y.Z comment",
            ),
            ("      - uses: actions/checkout", "missing an @version/ref"),
            ("      - uses: actions/checkout@main  # v7.0.1", "40-character commit SHA"),
        ],
    )
    def test_list_style_violations_are_reported(self, step: str, needle: str):
        violations = _action_violations(_workflow_with_steps(step), "negative.yml")
        assert any(needle in violation for violation in violations), (
            f"expected a violation mentioning {needle!r}, got {violations!r}"
        )

    def test_mapping_style_violations_are_reported(self):
        text = _workflow_with_steps(
            "      - name: Checkout",
            "        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
        )
        violations = _action_violations(text, "negative.yml")
        assert len(violations) == 1, violations
        assert "needs a # vX.Y.Z comment" in violations[0]

    def test_every_uses_line_is_reported_not_silently_skipped(self):
        text = _workflow_with_steps(
            "      - uses: actions/checkout@v4",
            "      - uses: actions/checkout@main  # v7.0.1",
            "      - uses: actions/checkout",
        )
        violations = _action_violations(text, "negative.yml")
        reported_lines = {int(violation.split(":")[1].split()[0]) for violation in violations}
        assert reported_lines == {7, 8, 9}, violations

    def test_local_and_docker_actions_are_exempt(self):
        text = _workflow_with_steps(
            "      - name: Checkout\n",
            "        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1\n",
            "      - uses: ./.github/actions/local\n",
            "      - uses: docker://alpine:3.19\n",
        )
        assert _action_violations(text, "negative.yml") == []

    @pytest.mark.parametrize(
        ("ecosystem", "changes", "needle"),
        [
            (
                "uv",
                {"groups": {"uv-lock": {"applies-to": "version-updates", "patterns": ["*"]}}},
                "must define a group named 'uv-dependencies'",
            ),
            ("uv", {"groups": {}}, "must define a group named 'uv-dependencies'"),
            (
                "uv",
                {
                    "schedule": {
                        "interval": "daily",
                        "day": "monday",
                        "time": "06:00",
                        "timezone": "Etc/UTC",
                    }
                },
                "schedule must set interval",
            ),
            (
                "uv",
                {
                    "schedule": {
                        "interval": "weekly",
                        "day": "friday",
                        "time": "06:00",
                        "timezone": "Etc/UTC",
                    }
                },
                "schedule must set day",
            ),
            (
                "uv",
                {
                    "schedule": {
                        "interval": "weekly",
                        "day": "monday",
                        "time": "07:00",
                        "timezone": "Etc/UTC",
                    }
                },
                "schedule must set time",
            ),
            (
                "uv",
                {
                    "schedule": {
                        "interval": "weekly",
                        "day": "monday",
                        "time": "06:00",
                        "timezone": "America/New_York",
                    }
                },
                "schedule must set timezone",
            ),
            ("npm", {"package-ecosystem": "python"}, "missing update entries"),
        ],
    )
    def test_dependabot_rejects_invalid_configuration(
        self, ecosystem: str, changes: dict[str, object], needle: str
    ):
        violations = _dependabot_violations(_dependabot_text_with(ecosystem, **changes))
        assert any(needle in violation for violation in violations), (
            f"expected a violation mentioning {needle!r}, got {violations!r}"
        )


class TestDependencyGuidance:
    """Long-lived guidance states the pinning policy, cadence, and constraints."""

    def test_contributing_policy_covers_both_workflows_without_stale_example(self):
        text = CONTRIBUTING.read_text(encoding="utf-8")
        section = " ".join(text.split("## GitHub Actions Pinning Policy", 1)[1].split())
        assert ".github/workflows/pr-gate.yml" in section, "CONTRIBUTING.md must cover pr-gate.yml"
        assert ".github/workflows/release.yml" in section, "CONTRIBUTING.md must cover release.yml"
        assert "40-character hexadecimal" in section
        assert "version comment" in section
        assert "v4.2.2" not in section, "the stale v4.2.2 example must be removed"
        assert "Movable tags" in section and "prohibited" in section
        assert "pull request description" in section, (
            "the action inventory must live in the PR description, not the guide"
        )

    def test_copilot_instructions_document_policy_and_constraints(self):
        text = " ".join(COPILOT_INSTRUCTIONS.read_text(encoding="utf-8").split())
        lowered = text.lower()
        assert ".github/workflows/pr-gate.yml" in text
        assert ".github/workflows/release.yml" in text
        assert "40-character" in text
        assert "# vX.Y.Z" in text
        assert "mutable" in lowered and "prohibited" in lowered
        assert "weekly" in lowered
        for group in ("github-actions", "npm-dependencies", "uv-dependencies", "dev-dependencies"):
            assert group in lowered, f"copilot instructions must document the {group} group"
        assert "puppeteer@26.3.0" in text
        assert "node >=22.12" in lowered
        assert "^25.0.0" in text
        assert "mermaid-cli@12.2.0" in text
        assert "do not force" in lowered or "must not force" in lowered

    def test_contributing_section_13_documents_uv_docs_regeneration_follow_up(self):
        section = _contributing_section_13()
        assert "make update-docs-reqs" in section, (
            "section 13 must tell Dependabot uv PR authors to regenerate requirements-docs.txt"
        )
        assert "requirements-docs.txt" in section

    def test_contributing_section_13_documents_the_action_allowlist_gate(self):
        section = _contributing_section_13()
        assert "ALLOWED_ACTIONS" in section, (
            "section 13 must document the allowlist review gate for new actions"
        )
        assert "does not require a test change" in section
