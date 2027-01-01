"""Tests for the GitHub Actions and Dependabot dependency maintenance policy.

Covers:
  - every third-party ``uses:`` reference in every workflow is pinned to a
    40-character commit SHA with a readable ``# vX.Y.Z`` version comment;
    reusable workflow calls (``owner/repo/.github/workflows/*.yml@<sha>``)
    are pinned to the SHA and do not require a version comment
  - every allowlisted action is bound to one reviewed commit SHA and version
    in ``REVIEWED_ACTION_RELEASES``, so a stale commit wearing a refreshed
    comment is rejected for every action, not only ``actions/setup-python``
  - ``actions/setup-python`` is additionally pinned to a v7.1.0-or-newer
    reviewed commit; the floor is tied to the SHA, never the comment alone
  - every action used by the workflows is in the reviewed allowlist
  - Dependabot has weekly, independently grouped entries for GitHub Actions,
    npm, and uv. There is deliberately no pip entry: its ecosystem would also
    scan `pyproject.toml`, which the uv entry already monitors, opening
    duplicate PRs; `requirements-docs.txt` is generated from `uv.lock` and
    enforced by the `check-docs-deps` gate.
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
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
DEPENDABOT = REPO_ROOT / ".github" / "dependabot.yml"
COPILOT_INSTRUCTIONS = REPO_ROOT / ".github" / "copilot-instructions.md"
CONTRIBUTING = REPO_ROOT / "CONTRIBUTING.md"

SETUP_PYTHON_MIN_VERSION = (7, 1, 0)

# Every allowlisted action keyed by owner/repo, with the exact commit SHA and
# the version comment that commit must carry. A `uses:` pin matches only when
# both the SHA and the `# vX.Y.Z` token equal the reviewed pair, so a stale
# commit wearing a refreshed comment is rejected for every action, not just
# actions/setup-python. Adding or bumping an action is a test change: update
# this map and CONTRIBUTING.md section 13 in the same change.
REVIEWED_ACTION_RELEASES: dict[str, tuple[str, str]] = {
    "actions/cache": ("55cc8345863c7cc4c66a329aec7e433d2d1c52a9", "v6.1.0"),
    "actions/checkout": ("3d3c42e5aac5ba805825da76410c181273ba90b1", "v7.0.1"),
    "actions/setup-node": ("8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce", "v7.2.0"),
    "actions/setup-python": ("6d4fd22b20465ccc0f7354476588e8df7c9ca0e0", "v7.1.0"),
    "actions/upload-artifact": ("cf430e030ddbb5b0abf93d22962f4752f3646cd9", "v7.0.2"),
    "DavidAnson/markdownlint-cli2-action": (
        "3ce8f712b5d8f31acd8e201be6d97e3d2bb23eb7",
        "v25.1.0",
    ),
}

# The allowlist is derived from the reviewed map, so an action can never be
# accepted without a reviewed SHA and version.
ALLOWED_ACTIONS = frozenset(REVIEWED_ACTION_RELEASES)
# Derived from the workflow directory so a newly added workflow is covered by
# the pinning and allowlist tests instead of escaping them. The coverage test
# in TestWorkflowActionPinning asserts this list still matches the directory.
WORKFLOWS = tuple(sorted(path for path in WORKFLOW_DIR.glob("*.y*ml") if path.is_file()))

# Local actions (``./...``) and Docker images (``docker://...``) are not GitHub
# action repositories. ``./`` actions are internal and unpinned by policy; a
# Docker image must be digest-pinned, because a tag is mutable.
LOCAL_ACTION_PREFIXES = ("./",)
DOCKER_IMAGE_PREFIX = "docker://"
DOCKER_IMAGE_DIGEST_PATTERN = re.compile(r"docker://[^@\s]+@sha256:[0-9a-f]{64}")

REQUIRED_ECOSYSTEMS = ("github-actions", "npm", "uv")
REQUIRED_DIRECTORY = "/"
_SAME_PR_MARKERS = ("same PR", "same pull request", "same commit")
_POST_MERGE_MARKERS = (
    "follow-up",
    "follow up",
    "merged without",
    "after merge",
    "after the merge",
)
_MERGE_CONDITION_MARKERS = ("merged", "after merge", "after the merge", "post-merge")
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
}
REQUIRED_LABELS = {
    "github-actions": ("dependencies", "github_actions"),
    "npm": ("dependencies",),
    "uv": ("dependencies", "python"),
}
ASSIGNEE = "DewaldOosthuizen"

# One case per required label so each one is removed individually; removing a
# whole label list at once would let a missing label slip through when the
# remaining labels still satisfy the validator.
REQUIRED_LABEL_CASES = [
    (ecosystem, label) for ecosystem in REQUIRED_ECOSYSTEMS for label in REQUIRED_LABELS[ecosystem]
]


class UsesEntry(NamedTuple):
    """A ``uses:`` value and the 1-based line it appears on."""

    line: int
    value: str


def _uses_entries(text: str, source: str) -> list[UsesEntry]:
    """Return every step- or job-level ``uses:`` value with its line number.

    Parsing the document as YAML means both the mapping form
    (``uses: owner/repo@sha  # v1.2.3``) and the compact list form
    (``- uses: owner/repo@sha  # v1.2.3``) are found instead of skipped. Only
    ``uses`` keys on a step or job mapping are action references; a ``with``
    input named ``uses`` (for example ``with: {uses: something}``) is data, not
    an action. A ``uses`` value that is not a scalar string is an error.
    """
    try:
        document = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        raise AssertionError(f"{source}: invalid YAML: {error}") from error
    if document is None:
        raise AssertionError(f"{source}: workflow is empty")

    entries: list[UsesEntry] = []

    def walk(node: yaml.Node, context: str | None) -> None:
        if isinstance(node, yaml.MappingNode):
            if context in {"job", "step"}:
                # The mapping itself is a job or a step; inspect only its
                # top-level keys so inputs nested under ``with`` are ignored.
                for key_node, value_node in node.value:
                    key = key_node.value if isinstance(key_node, yaml.ScalarNode) else None
                    if key == "uses":
                        if not isinstance(value_node, yaml.ScalarNode):
                            raise AssertionError(
                                f"{source}:{value_node.start_mark.line + 1}: "
                                "'uses' must be a scalar action reference"
                            )
                        entries.append(UsesEntry(value_node.start_mark.line + 1, value_node.value))
                    elif key == "steps":
                        if isinstance(value_node, yaml.SequenceNode):
                            for item in value_node.value:
                                walk(item, "step")
                    else:
                        walk(value_node, None)
                return
            for key_node, value_node in node.value:
                key = key_node.value if isinstance(key_node, yaml.ScalarNode) else None
                if key == "jobs":
                    # Each value under ``jobs`` is one job definition.
                    for _, job_node in value_node.value:
                        walk(job_node, "job")
                elif key == "steps":
                    # Each item in a steps sequence is one step.
                    if isinstance(value_node, yaml.SequenceNode):
                        for item in value_node.value:
                            walk(item, "step")
                else:
                    walk(value_node, None)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                walk(item, None)

    walk(document, None)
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


# Only workflows that actually use actions/setup-python are subject to the
# version floor; a workflow without it should not fail a setup-python check.
SETUP_PYTHON_WORKFLOWS = tuple(
    path
    for path in WORKFLOWS
    if any(
        _action_name(entry.value) == "actions/setup-python"
        for entry in _uses_entries(path.read_text(encoding="utf-8"), path.name)
    )
)


_WORKFLOW_FILE_SUFFIXES = (".yml", ".yaml")


def _is_reusable_workflow(action: str) -> bool:
    """Return True for ``owner/repo/.github/workflows/<name>.yml[.yaml]`` calls."""
    if "/.github/workflows/" not in action:
        return False
    return action.rsplit("/", 1)[-1].endswith(_WORKFLOW_FILE_SUFFIXES)


def _action_violations(text: str, source: str) -> list[str]:
    """Return every pinning-policy violation in ``text``; empty when compliant.

    Every non-reusable action must be an allowlisted action pinned to the
    exact commit SHA and version comment in ``REVIEWED_ACTION_RELEASES``.
    """
    violations: list[str] = []
    for entry in _uses_entries(text, source):
        value = entry.value
        if value.startswith(LOCAL_ACTION_PREFIXES):
            continue
        if value.startswith(DOCKER_IMAGE_PREFIX):
            if DOCKER_IMAGE_DIGEST_PATTERN.fullmatch(value) is None:
                image = value[len(DOCKER_IMAGE_PREFIX) :]
                violations.append(
                    f"{source}:{entry.line} docker://{image} must be pinned by digest "
                    f"(@sha256:...), got a mutable tag"
                )
            continue
        action, separator, ref = value.partition("@")
        if not separator:
            violations.append(f"{source}:{entry.line} {action!r} is missing an @version/ref")
            continue

        if _is_reusable_workflow(action):
            # A reusable workflow call is pinned by the workflow file's commit
            # SHA. GitHub's documented reusable-workflow examples use a bare
            # 40-character SHA with no version comment, so a comment is not
            # required here; a tag or branch ref is still rejected.
            if not re.fullmatch(r"[0-9a-f]{40}", ref):
                violations.append(
                    f"{source}:{entry.line} {action} needs a 40-character commit SHA, got {ref!r}"
                )
            continue

        comment = _comment_on_line(text, entry.line)
        comment_match = re.search(r"v\d+\.\d+\.\d+", comment or "")
        comment_version = comment_match.group(0) if comment_match else None

        if not re.fullmatch(r"[0-9a-f]{40}", ref):
            violations.append(
                f"{source}:{entry.line} {action} must use a 40-character commit SHA, got {ref!r}"
            )

        reviewed = REVIEWED_ACTION_RELEASES.get(action)
        if reviewed is None:
            violations.append(
                f"{source}:{entry.line} {action} is not a reviewed action; add its SHA "
                "and version to REVIEWED_ACTION_RELEASES (CONTRIBUTING.md section 13)"
            )
            continue

        reviewed_sha, reviewed_version = reviewed
        if ref != reviewed_sha:
            violations.append(
                f"{source}:{entry.line} {action} must use the reviewed commit "
                f"{reviewed_sha} for {reviewed_version}, got {ref!r}"
            )
        if comment_version is None:
            violations.append(
                f"{source}:{entry.line} {action} needs a # vX.Y.Z comment, got {comment!r}"
            )
        elif comment_version != reviewed_version:
            violations.append(
                f"{source}:{entry.line} {action} the # {comment_version} comment does not "
                f"match the reviewed release {reviewed_version} ({reviewed_sha})"
            )
    return violations


def _used_actions(text: str, source: str) -> set[str]:
    """Return the third-party action names referenced in ``text``."""
    actions: set[str] = set()
    for entry in _uses_entries(text, source):
        value = entry.value
        if value.startswith(LOCAL_ACTION_PREFIXES) or value.startswith(DOCKER_IMAGE_PREFIX):
            # Docker images are covered by _action_violations (digest pinning)
            # and are not GitHub actions, so they stay out of the allowlist.
            continue
        action, separator, _ = value.partition("@")
        if separator:
            if _is_reusable_workflow(action):
                # The allowlist keys reusable workflow calls on owner/repo,
                # matching the "add owner/repo" instruction in CONTRIBUTING.md
                # section 13, rather than the full workflow file path.
                parts = action.split("/")
                actions.add(f"{parts[0]}/{parts[1]}")
            else:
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
    unexpected = sorted(set(entries) - set(REQUIRED_ECOSYSTEMS))
    if unexpected:
        violations.append(
            f"{source}: unexpected update entries for {unexpected}; the monitored "
            f"ecosystem list is closed (see CONTRIBUTING.md section 13). Adding "
            f"one requires extending REQUIRED_ECOSYSTEMS, REQUIRED_GROUPS, and "
            f"REQUIRED_LABELS in the policy test and this docs section in the "
            f"same change"
        )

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
        if entry.get("directory") != REQUIRED_DIRECTORY:
            violations.append(
                f"{source}: {ecosystem} must declare 'directory: {REQUIRED_DIRECTORY}', "
                f"found {entry.get('directory')!r}"
            )
        target_branch = entry.get("target-branch")
        if target_branch is not None:
            violations.append(
                f"{source}: 'target-branch' is forbidden; every entry must target "
                f"the default branch (main), found {target_branch!r}"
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
        unexpected_groups = sorted(set(groups) - {group_name})
        if unexpected_groups:
            violations.append(f"{source}: {ecosystem} has unexpected groups {unexpected_groups}")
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


def _group_change(ecosystem: str, mutation: str) -> dict[str, object]:
    """Return a ``groups`` value that applies ``mutation`` to one ecosystem."""
    group_name = REQUIRED_GROUPS[ecosystem]
    group: dict[str, object] = {"applies-to": "version-updates", "patterns": ["*"]}
    if mutation == "missing":
        return {"groups": {}}
    if mutation == "renamed":
        return {"groups": {f"{group_name}-lock": group}}
    if mutation == "wrong-applies-to":
        return {"groups": {group_name: {**group, "applies-to": "security-updates"}}}
    if mutation == "wrong-pattern":
        return {"groups": {group_name: {**group, "patterns": ["*", "other"]}}}
    if mutation == "extra":
        return {"groups": {group_name: group, "extra-group": group}}
    raise ValueError(f"unknown group mutation: {mutation!r}")


def _dependabot_text_with_duplicate_ecosystem(ecosystem: str) -> str:
    """Return a copy of the config with one update entry duplicated."""
    config = yaml.safe_load(DEPENDABOT_TEXT)
    entry = next(item for item in config["updates"] if item["package-ecosystem"] == ecosystem)
    config["updates"].append(dict(entry))
    return yaml.safe_dump(config, sort_keys=False)


def _dependabot_text_with_extra_ecosystem(ecosystem: str = "cargo") -> str:
    """Return a copy of the config with one non-required ecosystem entry."""
    config = yaml.safe_load(DEPENDABOT_TEXT)
    config["updates"].append(
        {"package-ecosystem": ecosystem, "directory": "/", "schedule": {"interval": "weekly"}}
    )
    return yaml.safe_dump(config, sort_keys=False)


def _dependabot_text_without_key(ecosystem: str, key: str) -> str:
    """Return a copy of the real Dependabot config with one entry key removed."""
    config = yaml.safe_load(DEPENDABOT_TEXT)
    entry = next(item for item in config["updates"] if item["package-ecosystem"] == ecosystem)
    entry.pop(key, None)
    return yaml.safe_dump(config, sort_keys=False)


def _contributing_section_13() -> str:
    """Return CONTRIBUTING.md section 13 with normalized whitespace."""
    text = CONTRIBUTING.read_text(encoding="utf-8")
    section = text.split("## 13. Dependabot update strategy", 1)[1]
    return " ".join(section.split("## 14.", 1)[0].split())


def _setup_python_violations(text: str, source: str) -> list[str]:
    """Return setup-python floor violations in ``text``.

    The floor is checked against the reviewed commit SHA, and the version
    named in each comment must be the version that SHA carries. Checking only
    the comment would let a downgraded SHA pass with a refreshed comment, so
    both are read from the same references. Only the ``vX.Y.Z`` token is
    compared, not the whole comment: a trailing suffix such as
    ``# v7.1.0 (matrix)`` must not fail the policy.
    """
    refs = [
        (entry.line, entry.value.partition("@")[2], _comment_on_line(text, entry.line))
        for entry in _uses_entries(text, source)
        if _action_name(entry.value) == "actions/setup-python" and "@" in entry.value
    ]
    if not refs:
        return [f"{source}: must reference actions/setup-python"]

    shas = {sha for _, sha, _ in refs}
    versions: set[str] = set()
    unversioned: list[str] = []
    for _, _, comment in refs:
        match = re.search(r"v\d+\.\d+\.\d+", comment or "")
        if match is None:
            unversioned.append(comment or "")
        else:
            versions.add(match.group(0))
    if len(shas) != 1:
        return [f"{source}: must pin setup-python to one SHA, found {sorted(shas)}"]
    if unversioned:
        return [
            f"{source}: every setup-python reference needs a # vX.Y.Z comment, "
            f"found {unversioned!r}"
        ]
    if len(versions) != 1:
        return [f"{source}: must use one setup-python version comment, found {sorted(versions)}"]

    sha = next(iter(shas))
    version = next(iter(versions))

    reviewed = REVIEWED_ACTION_RELEASES.get("actions/setup-python")
    if reviewed is None:
        return [
            f"{source}: actions/setup-python has no reviewed release in REVIEWED_ACTION_RELEASES"
        ]
    reviewed_sha, reviewed_version = reviewed
    if sha != reviewed_sha:
        return [
            f"{source}: setup-python commit {sha} is not a reviewed commit; "
            "if a newer version is intentional, add its SHA and version to "
            "REVIEWED_ACTION_RELEASES in the same change"
        ]
    if reviewed_version != version:
        return [
            f"{source}: the # {version} comment does not match the reviewed "
            f"setup-python commit {sha} ({reviewed_version}); the floor must be tied "
            "to the commit, not the comment"
        ]

    parsed = tuple(int(part) for part in version[1:].split("."))
    if parsed < SETUP_PYTHON_MIN_VERSION:
        return [f"{source}: actions/setup-python must be v7.1.0 or newer, found {version}"]
    return []


class TestWorkflowActionPinning:
    """Every workflow pins every third-party action to a full SHA."""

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
            "Add each new action to REVIEWED_ACTION_RELEASES with its reviewed SHA "
            "and version in this test (CONTRIBUTING.md section 13); an action cannot "
            "be allowlisted without a reviewed release."
        )

    def test_allowlist_matches_actions_used_by_the_workflows(self):
        used: set[str] = set()
        for workflow in WORKFLOWS:
            used |= _used_actions(workflow.read_text(encoding="utf-8"), workflow.name)
        stale = sorted(ALLOWED_ACTIONS - used)
        assert not stale, f"ALLOWED_ACTIONS contains actions no workflow uses: {stale}"

    def test_pinning_gate_covers_every_workflow_file(self):
        """Adding a workflow must not silently bypass the pinning policy."""
        discovered = {
            path.name
            for path in WORKFLOW_DIR.iterdir()
            if path.is_file() and path.suffix in {".yml", ".yaml"}
        }
        gated = {path.name for path in WORKFLOWS}
        assert gated == discovered, (
            f"WORKFLOWS must cover every file in {WORKFLOW_DIR}: "
            f"missing {sorted(discovered - gated)}, extra {sorted(gated - discovered)}"
        )
        assert gated, f"no workflow files discovered in {WORKFLOW_DIR}"

    @pytest.mark.parametrize("workflow", SETUP_PYTHON_WORKFLOWS, ids=lambda path: path.name)
    def test_setup_python_is_pinned_to_v7_1_0_or_newer(self, workflow: Path):
        violations = _setup_python_violations(workflow.read_text(encoding="utf-8"), workflow.name)
        assert violations == [], "\n".join(violations)

    def test_setup_python_floor_is_tied_to_the_commit_not_the_comment(self):
        """A v7.0.0 SHA wearing a v7.1.0 comment must not pass the floor."""
        text = _workflow_with_steps(
            "      - uses: actions/setup-python@5fda3b95a4ea91299a34e894583c3862153e4b97  # v7.1.0"
        )
        violations = _setup_python_violations(text, "negative.yml")
        assert any("is not a reviewed commit" in v for v in violations), violations

    def test_setup_python_comment_must_match_the_reviewed_commit(self):
        text = _workflow_with_steps(
            "      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0  # v7.0.0"
        )
        violations = _setup_python_violations(text, "negative.yml")
        assert any("does not match the reviewed" in v for v in violations), violations

    def test_setup_python_version_comment_with_suffix_is_accepted(self):
        """A trailing suffix on the comment is not a second version."""
        text = _workflow_with_steps(
            "      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0  # v7.1.0",
            "      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"
            "  # v7.1.0 (matrix)",
        )
        assert _setup_python_violations(text, "negative.yml") == []

    def test_setup_python_two_different_version_tokens_are_rejected(self):
        text = _workflow_with_steps(
            "      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0  # v7.1.0",
            "      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0  # v7.1.1",
        )
        violations = _setup_python_violations(text, "negative.yml")
        assert any("must use one setup-python version comment" in v for v in violations), violations

    @pytest.mark.parametrize(
        "action",
        sorted(REVIEWED_ACTION_RELEASES),
        ids=lambda value: value.split("/")[-1],
    )
    def test_every_allowlisted_action_sha_is_bound_to_the_reviewed_commit(self, action: str):
        """A stale commit with a refreshed comment fails for every action."""
        _, reviewed_version = REVIEWED_ACTION_RELEASES[action]
        text = _workflow_with_steps(f"      - uses: {action}@{'0' * 40}  # {reviewed_version}")
        violations = _action_violations(text, "negative.yml")
        assert any("must use the reviewed commit" in v for v in violations), violations

    @pytest.mark.parametrize(
        "action",
        sorted(REVIEWED_ACTION_RELEASES),
        ids=lambda value: value.split("/")[-1],
    )
    def test_every_allowlisted_action_comment_is_bound_to_the_reviewed_release(self, action: str):
        """A refreshed comment on the reviewed commit fails when the version is stale."""
        reviewed_sha, _ = REVIEWED_ACTION_RELEASES[action]
        text = _workflow_with_steps(f"      - uses: {action}@{reviewed_sha}  # v0.0.0")
        violations = _action_violations(text, "negative.yml")
        assert any("does not match the reviewed release" in v for v in violations), violations

    def test_stale_checkout_sha_with_refreshed_comment_is_rejected(self):
        """Regression: a stale checkout SHA used to pass with a refreshed comment."""
        text = _workflow_with_steps(
            "      - uses: actions/checkout@5fda3b95a4ea91299a34e894583c3862153e4b97  # v7.1.0"
        )
        violations = _action_violations(text, "negative.yml")
        assert any("must use the reviewed commit" in v for v in violations), violations


class TestDependabotGrouping:
    """Dependabot keeps three ecosystems on one weekly cadence with independent groups."""

    def test_compliant_configuration_has_no_violations(self):
        """The single validator accepts the reviewed configuration."""
        violations = _dependabot_violations(DEPENDABOT_TEXT, DEPENDABOT.name)
        assert violations == [], "\n".join(violations)

    def test_no_pip_entry_monitors_pyproject_toml(self):
        """The uv entry is the only entry allowed to scan pyproject.toml."""
        entries = _dependabot_entries()
        assert "pip" not in entries, (
            "a pip entry would also scan pyproject.toml, opening duplicate PRs with "
            "the uv entry; see CONTRIBUTING.md section 13"
        )
        assert entries["uv"]["directory"] == REQUIRED_DIRECTORY, (
            "the uv entry must monitor the repository root holding pyproject.toml and uv.lock"
        )

    @pytest.mark.parametrize("ecosystem", REQUIRED_ECOSYSTEMS, ids=lambda value: value)
    def test_each_ecosystem_entry_has_the_reviewed_group(self, ecosystem: str):
        """Structural lookup: each entry defines exactly its reviewed group."""
        groups = _dependabot_entries()[ecosystem]["groups"]
        assert list(groups) == [REQUIRED_GROUPS[ecosystem]]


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
            "      - uses: docker://alpine:3.19",
        )
        violations = _action_violations(text, "negative.yml")
        reported_lines = {int(violation.split(":")[1].split()[0]) for violation in violations}
        assert reported_lines == {7, 8, 9, 10}, violations

    def test_local_action_is_exempt(self):
        text = _workflow_with_steps(
            "      - name: Checkout\n",
            "        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1\n",
            "      - uses: ./.github/actions/local\n",
        )
        assert _action_violations(text, "negative.yml") == []

    def test_docker_action_with_a_mutable_tag_is_reported(self):
        text = _workflow_with_steps("      - uses: docker://alpine:3.19\n")
        violations = _action_violations(text, "negative.yml")
        assert len(violations) == 1, violations
        assert "docker://alpine:3.19" in violations[0]
        assert "sha256" in violations[0]

    def test_digest_pinned_docker_action_is_compliant(self):
        text = _workflow_with_steps(f"      - uses: docker://alpine@sha256:{'a' * 64}\n")
        assert _action_violations(text, "negative.yml") == []

    def test_docker_action_with_a_partial_digest_is_reported(self):
        text = _workflow_with_steps(f"      - uses: docker://alpine@sha256:{'a' * 63}\n")
        violations = _action_violations(text, "negative.yml")
        assert len(violations) == 1, violations
        assert "sha256" in violations[0]

    def test_with_input_named_uses_is_not_an_action_reference(self):
        text = _workflow_with_steps(
            "      - name: Configure",
            "        uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1",
            "        with:",
            "          uses: some-input",
        )
        assert _action_violations(text, "negative.yml") == []
        assert _used_actions(text, "negative.yml") == {"actions/checkout"}

    def test_job_level_uses_is_reported_while_with_input_named_uses_is_ignored(self):
        text = (
            "name: negative\n"
            "on: push\n"
            "jobs:\n"
            "  call:\n"
            "    uses: octo/repo/.github/workflows/release.yml@main  # v1.0.0\n"
            "    with:\n"
            "      uses: not-an-action\n"
        )
        violations = _action_violations(text, "negative.yml")
        assert len(violations) == 1, violations
        assert "octo/repo/.github/workflows/release.yml" in violations[0]
        assert "not-an-action" not in violations[0]

    def test_job_level_reusable_workflow_sha_needs_no_version_comment(self):
        """A SHA-pinned reusable workflow call is compliant without a comment."""
        text = (
            "name: negative\n"
            "on: push\n"
            "jobs:\n"
            "  call:\n"
            "    uses: octo/repo/.github/workflows/release.yml"
            "@3d3c42e5aac5ba805825da76410c181273ba90b1\n"
            "    with:\n"
            "      uses: not-an-action\n"
        )
        assert _action_violations(text, "negative.yml") == []
        # The allowlist keys the call on owner/repo, not the workflow path.
        assert _used_actions(text, "negative.yml") == {"octo/repo"}

    def test_job_level_reusable_workflow_tag_is_still_rejected(self):
        text = (
            "name: negative\n"
            "on: push\n"
            "jobs:\n"
            "  call:\n"
            "    uses: octo/repo/.github/workflows/release.yml@main\n"
        )
        violations = _action_violations(text, "negative.yml")
        assert len(violations) == 1, violations
        assert "40-character commit SHA" in violations[0]

    @pytest.mark.parametrize("ecosystem", REQUIRED_ECOSYSTEMS, ids=lambda value: value)
    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("interval", "daily"),
            ("day", "friday"),
            ("time", "07:00"),
            ("timezone", "America/New_York"),
        ],
        ids=lambda value: value,
    )
    def test_dependabot_rejects_wrong_schedule(self, ecosystem: str, key: str, value: str):
        schedule = dict(REQUIRED_SCHEDULE, **{key: value})
        violations = _dependabot_violations(_dependabot_text_with(ecosystem, schedule=schedule))
        assert any(f"schedule must set {key}" in v for v in violations), violations

    @pytest.mark.parametrize("ecosystem", REQUIRED_ECOSYSTEMS, ids=lambda value: value)
    @pytest.mark.parametrize(
        "mutation",
        ["missing", "renamed", "wrong-applies-to", "wrong-pattern", "extra"],
        ids=lambda value: value,
    )
    def test_dependabot_rejects_wrong_groups(self, ecosystem: str, mutation: str):
        violations = _dependabot_violations(
            _dependabot_text_with(ecosystem, **_group_change(ecosystem, mutation))
        )
        needles = {
            "missing": "must define a group named",
            "renamed": "must define a group named",
            "wrong-applies-to": "must set applies-to",
            "wrong-pattern": "must pattern",
            "extra": "has unexpected groups",
        }
        assert any(needles[mutation] in v for v in violations), violations

    def test_dependabot_rejects_duplicate_ecosystem(self):
        violations = _dependabot_violations(_dependabot_text_with_duplicate_ecosystem("uv"))
        assert any("duplicate update entry for 'uv'" in v for v in violations), violations

    def test_dependabot_rejects_unexpected_ecosystem(self):
        violations = _dependabot_violations(_dependabot_text_with_extra_ecosystem("cargo"))
        assert any("unexpected update entries for" in v for v in violations), violations

    @pytest.mark.parametrize("ecosystem", REQUIRED_ECOSYSTEMS, ids=lambda value: value)
    def test_dependabot_rejects_wrong_assignee(self, ecosystem: str):
        violations = _dependabot_violations(_dependabot_text_with(ecosystem, assignees=[]))
        assert any("must retain the assignee" in v for v in violations), violations

    @pytest.mark.parametrize(
        ("ecosystem", "label"),
        REQUIRED_LABEL_CASES,
        ids=[f"{ecosystem}-{label}" for ecosystem, label in REQUIRED_LABEL_CASES],
    )
    def test_dependabot_rejects_missing_required_label(self, ecosystem: str, label: str):
        labels = [existing for existing in REQUIRED_LABELS[ecosystem] if existing != label]
        violations = _dependabot_violations(_dependabot_text_with(ecosystem, labels=labels))
        assert any("must retain the labels" in v for v in violations), (
            f"removing the {label!r} label from {ecosystem} must be reported, got {violations!r}"
        )

    @pytest.mark.parametrize("ecosystem", REQUIRED_ECOSYSTEMS, ids=lambda value: value)
    def test_dependabot_rejects_wrong_directory(self, ecosystem: str):
        violations = _dependabot_violations(_dependabot_text_with(ecosystem, directory="/docs"))
        assert any(f"{ecosystem} must declare 'directory: /'" in v for v in violations), violations

    @pytest.mark.parametrize("ecosystem", REQUIRED_ECOSYSTEMS, ids=lambda value: value)
    def test_dependabot_rejects_missing_directory(self, ecosystem: str):
        violations = _dependabot_violations(_dependabot_text_without_key(ecosystem, "directory"))
        assert any(f"{ecosystem} must declare 'directory: /'" in v for v in violations), violations

    @pytest.mark.parametrize("ecosystem", REQUIRED_ECOSYSTEMS, ids=lambda value: value)
    def test_dependabot_rejects_target_branch_on_any_entry(self, ecosystem: str):
        violations = _dependabot_violations(
            _dependabot_text_with(ecosystem, **{"target-branch": "main"})
        )
        assert any("'target-branch' is forbidden" in v for v in violations), violations


def _sentences_containing(section: str, needles: tuple[str, ...]) -> list[str]:
    """Return the sentences of ``section`` that contain any ``needle``."""
    normalized = " ".join(section.split())
    sentences = re.split(r"(?<=[.;:])\s+", normalized)
    return [sentence for sentence in sentences if any(needle in sentence for needle in needles)]


def _requires_same_pr_regeneration(section: str) -> bool:
    """Return whether one sentence requires regeneration in the same PR.

    The regeneration instruction and the same-PR requirement must share a
    sentence; a separate "same commit as the bump" sentence is not enough.
    """
    related = _sentences_containing(section, ("make update-docs-reqs", "requirements-docs.txt"))
    return any(
        "must be regenerated" in sentence.lower()
        and any(marker.lower() in sentence.lower() for marker in _SAME_PR_MARKERS)
        for sentence in related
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
        for group in ("github-actions", "npm-dependencies", "uv-dependencies"):
            assert group in lowered, f"copilot instructions must document the {group} group"
        assert "REVIEWED_ACTION_RELEASES" in text, (
            "copilot instructions must document the per-action reviewed release map"
        )
        assert "advisory" not in lowered, (
            "copilot instructions must not describe non-setup-python comments as advisory"
        )
        assert "no pip ecosystem entry" in lowered, (
            "copilot instructions must explain why pip is deliberately not monitored"
        )
        assert "puppeteer@26.3.0" in text
        assert "node >=22.12" in lowered
        assert "^25.0.0" in text
        assert "mermaid-cli@12.2.0" in text
        assert "do not force" in lowered or "must not force" in lowered
        assert "applies-to: version-updates" in text, (
            "copilot instructions must document applies-to: version-updates"
        )

    def test_contributing_section_13_requires_uv_docs_regeneration_in_the_same_pr(self):
        section = _contributing_section_13()
        related = _sentences_containing(section, ("make update-docs-reqs", "requirements-docs.txt"))
        assert related, (
            "section 13 must describe regenerating requirements-docs.txt after a uv bump"
        )

        # The regeneration instruction and the same-PR requirement must share one
        # sentence. Accepting a separate "same commit as the bump" sentence would
        # let the requirement drift into a different PR.
        assert _requires_same_pr_regeneration(section), (
            "section 13 must require the regenerated requirements-docs.txt to be committed "
            "in the same PR as the uv update in the same sentence; found: " + " ".join(related)
        )

        followups = [
            sentence
            for sentence in related
            if any(m in sentence.lower() for m in _POST_MERGE_MARKERS)
        ]
        assert followups, (
            "section 13 must say what to do when the regenerated file is missing after merge; "
            "found: " + " ".join(related)
        )
        assert all(
            any(m in sentence.lower() for m in _MERGE_CONDITION_MARKERS) for sentence in followups
        ), (
            "every post-merge mention of the regeneration must be explicitly conditional on a "
            "merged PR and described as a follow-up; found: " + " ".join(followups)
        )

    def test_same_pr_regeneration_check_rejects_separate_same_commit_sentence(self):
        section = (
            "If the bump touches the `docs` extra, `requirements-docs.txt` must be "
            "regenerated and committed. Run `make update-docs-reqs` and "
            "`make check-docs-deps` before merging so the file is part of the same "
            "commit as the bump."
        )
        assert not _requires_same_pr_regeneration(section), (
            "a separate same-commit sentence must not satisfy the same-PR requirement"
        )

    def test_contributing_section_13_documents_the_action_allowlist_gate(self):
        section = _contributing_section_13()
        assert "REVIEWED_ACTION_RELEASES" in section, (
            "section 13 must document the per-action reviewed release map"
        )
        # The map is the allowlist, so every SHA/version bump needs a test
        # change; the old blanket "no test change" claim must not survive.
        assert "does not require a test change" not in section, (
            "section 13 must not claim a SHA/version bump needs no test change"
        )
        assert "SETUP_PYTHON_MIN_VERSION" in section, (
            "section 13 must name the setup-python floor the map is tied to"
        )

    def test_contributing_section_13_documents_applies_to_version_updates(self):
        section = _contributing_section_13()
        assert "applies-to: version-updates" in section, (
            "section 13 must document that every group sets applies-to: version-updates"
        )

    def test_contributing_section_13_documents_three_ecosystems_and_no_pip_entry(self):
        section = _contributing_section_13()
        assert "three ecosystems" in section, (
            "section 13 must describe the three monitored ecosystems"
        )
        assert "no `pip` entry" in section, (
            "section 13 must explain why pip is deliberately not monitored"
        )
        assert "dev-dependencies" not in section, (
            "section 13 must not describe a pip dev-dependencies group that no longer exists"
        )

    def test_dependabot_closed_ecosystem_policy_is_documented(self):
        """The gate rejects extras only because the monitored list is documented as closed."""
        section = _contributing_section_13()
        assert "closed" in section.lower(), (
            "section 13 must state that the monitored ecosystem list is closed"
        )
        assert "REQUIRED_ECOSYSTEMS" in section, (
            "section 13 must point at the policy table that governs additions"
        )
        copilot = " ".join(COPILOT_INSTRUCTIONS.read_text(encoding="utf-8").split())
        assert "closed" in copilot.lower(), (
            "copilot instructions must state that the monitored ecosystem list is closed"
        )
        assert "REQUIRED_ECOSYSTEMS" in copilot, (
            "copilot instructions must point at the policy table that governs additions"
        )

    def test_guidance_documents_target_branch_is_forbidden(self):
        contributing = _contributing_section_13()
        assert "target-branch" in contributing, (
            "section 13 must state that target-branch is not used"
        )
        assert "default branch" in contributing
        copilot = " ".join(COPILOT_INSTRUCTIONS.read_text(encoding="utf-8").split())
        assert "target-branch" in copilot, (
            "copilot instructions must state that target-branch is not used"
        )
        assert "default branch" in copilot

    def test_copilot_instructions_require_same_pr_docs_regeneration(self):
        text = " ".join(COPILOT_INSTRUCTIONS.read_text(encoding="utf-8").split())
        related = _sentences_containing(text, ("make update-docs-reqs", "requirements-docs.txt"))
        assert any(
            "same pr" in sentence.lower() and "requirements-docs.txt" in sentence.lower()
            for sentence in related
        ), (
            "copilot instructions must require the regenerated requirements-docs.txt "
            "in the same PR as a uv update; found: " + " ".join(related)
        )
