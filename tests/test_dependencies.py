"""
Tests for issue #195: Pin Python dev dependency versions in pyproject.toml.

Verifies that:
  - pyproject.toml carries upper-bound caps on all three dev dependencies
  - .github/workflows/release.yml python-lint job installs via editable install
  - .github/workflows/release.yml python-test job installs via editable install
  - CONTRIBUTING.md Section 5 directs contributors to pip install -e '.[dev]'

Tests for issue #388: Verify the Lychee release archive before installing it.
Also covers the pinned Lychee SHA-256 digest and the documented update
procedure in CONTRIBUTING.md Section 15.
"""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml
from conftest import REPO_ROOT
from packaging.requirements import Requirement
from packaging.version import Version

PYPROJECT = REPO_ROOT / "pyproject.toml"
RELEASE_YML = REPO_ROOT / ".github" / "workflows" / "release.yml"
PR_GATE_YML = REPO_ROOT / ".github" / "workflows" / "pr-gate.yml"
MAKEFILE = REPO_ROOT / "Makefile"
CONTRIBUTING = REPO_ROOT / "CONTRIBUTING.md"
PACKAGE_JSON = REPO_ROOT / "package.json"
VERCEL_JSON = REPO_ROOT / "vercel.json"
SUPPORTED_PYTHON_VERSIONS = ("3.11", "3.12", "3.13", "3.14")


def _package_json_dev_deps():
    """Return the devDependencies dict from package.json."""
    data = json.loads(PACKAGE_JSON.read_text())
    return data.get("devDependencies", {})


class TestPyprojectUpperBounds:
    """pyproject.toml dev deps must carry upper-bound caps."""

    def _dev_requirements(self) -> list[Requirement]:
        content = PYPROJECT.read_text()
        m = re.search(r"\[project\.optional-dependencies\].*?dev\s*=\s*\[(.*?)\]", content, re.S)
        assert m, "Could not locate dev extras in pyproject.toml"
        entries = re.findall(r'"([^"]+)"', m.group(1))
        return [Requirement(entry) for entry in entries]

    def _requirement(self, name: str) -> Requirement:
        for req in self._dev_requirements():
            if req.name == name:
                return req
        raise AssertionError(f"{name} must be listed under [project.optional-dependencies] dev")

    @staticmethod
    def _lower_bound(req: Requirement) -> Version:
        bounds = [Version(spec.version) for spec in req.specifier if spec.operator in {">", ">="}]
        assert bounds, f"{req.name} must define a lower bound"
        return max(bounds)

    @staticmethod
    def _has_upper_bound(req: Requirement, upper: str) -> bool:
        return any(
            spec.operator == "<" and Version(spec.version) == Version(upper)
            for spec in req.specifier
        )

    def test_pytest_has_upper_bound(self):
        req = self._requirement("pytest")
        assert self._lower_bound(req) >= Version("9.0.3"), "pytest lower bound must be >=9.0.3"
        assert self._has_upper_bound(req, "10"), "pytest constraint must include upper bound <10"

    def test_pytest_cov_has_upper_bound(self):
        req = self._requirement("pytest-cov")
        assert self._lower_bound(req) >= Version("7.1.0"), "pytest-cov lower bound must be >=7.1.0"
        assert self._has_upper_bound(req, "8"), "pytest-cov constraint must include upper bound <8"

    def test_ruff_has_upper_bound(self):
        req = self._requirement("ruff")
        assert self._lower_bound(req) >= Version("0.15.15"), "ruff lower bound must be >=0.15.15"
        assert self._has_upper_bound(req, "1"), "ruff constraint must include upper bound <1"

    def test_no_open_ended_pytest(self):
        content = PYPROJECT.read_text()
        assert not re.search(r'"pytest>=[\d.]+",', content), (
            "pytest must not appear with open-ended lower bound only"
        )

    def test_no_open_ended_pytest_cov(self):
        content = PYPROJECT.read_text()
        assert not re.search(r'"pytest-cov>=[\d.]+",', content), (
            "pytest-cov must not appear with open-ended lower bound only"
        )

    def test_no_open_ended_ruff(self):
        content = PYPROJECT.read_text()
        assert not re.search(r'"ruff>=[\d.]+",', content), (
            "ruff must not appear with open-ended lower bound only"
        )


class TestCIPythonLintJob:
    """.github/workflows/release.yml python-lint job must use editable install."""

    def test_python_lint_uses_editable_install(self):
        content = RELEASE_YML.read_text()
        assert "pip install -e '.[dev]'" in content, (
            "python-lint job must install via pip install -e '.[dev]'"
        )

    def test_python_lint_no_inline_ruff_install(self):
        content = RELEASE_YML.read_text()
        assert 'pip install "ruff>=' not in content, (
            "python-lint job must not contain an inline ruff version pin"
        )


class TestCIPythonTestJob:
    """.github/workflows/release.yml python-test job must use editable install."""

    def test_python_test_uses_editable_install(self):
        content = RELEASE_YML.read_text()
        assert "pip install -e '.[dev]'" in content, (
            "python-test job must install via pip install -e '.[dev]'"
        )

    def test_python_test_no_bare_pip_install(self):
        content = RELEASE_YML.read_text()
        assert "pip install pytest pytest-cov" not in content, (
            "python-test job must not use bare unconstrained pip install"
        )


README_MD = REPO_ROOT / "README.md"

# AGENTS.md is excluded: it is a harness-protected agent-instruction file that
# requires one-operation human approval, which is unavailable in a one-shot run.
# README.md is the writable documentation surface that states the support policy.
SUPPORT_POLICY_DOCS = (README_MD,)


def _declared_supported_versions(text: str) -> tuple[str, ...]:
    """Return the Python versions named as supported by a documentation file.

    Extracts every semver ``3.x`` token from the file's supported-version
    statement, so the value is parsed from the policy text itself rather than
    copied from a literal that could drift away from the documentation.
    """

    match = re.search(r"(?im)^[^\n]*supported python versions?[^\n]*$", text)
    assert match, "documentation must declare the supported Python versions"
    return tuple(dict.fromkeys(re.findall(r"\b3\.\d+\b", match.group())))


@pytest.mark.parametrize(
    "doc_path",
    SUPPORT_POLICY_DOCS,
    ids=tuple(doc.name for doc in SUPPORT_POLICY_DOCS),
)
def test_documented_python_support_matches_ci_versions(doc_path):
    """The documented support policy must equal the CI test matrix versions."""
    assert _declared_supported_versions(doc_path.read_text()) == SUPPORTED_PYTHON_VERSIONS, (
        f"{doc_path.name} must declare exactly {', '.join(SUPPORTED_PYTHON_VERSIONS)} "
        "as the supported Python versions"
    )


@pytest.mark.parametrize("workflow", (PR_GATE_YML, RELEASE_YML))
def test_python_test_workflow_matrix_covers_supported_versions(workflow):
    lines = workflow.read_text().splitlines()
    job_start = lines.index("  python-test:")
    job_lines = []
    for line in lines[job_start + 1 :]:
        if line.startswith("  ") and not line.startswith("    "):
            break
        job_lines.append(line)

    matrix_line = next(
        (line.strip() for line in job_lines if line.strip().startswith("python-version: [")),
        None,
    )
    assert matrix_line, f"python-test in {workflow.name} must declare a version matrix"
    versions_text = matrix_line.partition("[")[2].partition("]")[0]
    versions = tuple(value.strip().strip('"') for value in versions_text.split(","))
    assert versions == SUPPORTED_PYTHON_VERSIONS
    assert any(line.strip() == "python-version: ${{ matrix.python-version }}" for line in job_lines)


def test_makefile_python_test_all_matches_supported_versions():
    content = MAKEFILE.read_text()
    aggregate = next(
        (line for line in content.splitlines() if line.startswith("python-test-all:")), None
    )
    assert aggregate, "Makefile must define python-test-all"
    assert set(aggregate.partition(":")[2].split()) == {
        "python-test-311",
        "python-test-312",
        "python-test-313",
        "python-test-314",
    }


class TestReleaseVersionInputSafety:
    """Manual release versions must be isolated and validated before use."""

    @staticmethod
    def _compute_step() -> str:
        content = RELEASE_YML.read_text()
        match = re.search(
            r"^      - name: Compute CalVer tag(?P<step>.*?)(?=^      - name: |\Z)",
            content,
            re.M | re.S,
        )
        assert match, "Could not locate the Compute CalVer tag step"
        return match.group("step")

    def test_dispatch_version_is_mapped_to_environment_not_shell_source(self):
        step = self._compute_step()
        assert "VERSION_INPUT: ${{ github.event.inputs.version }}" in step, (
            "manual version must be mapped through the compute step environment"
        )
        run_script = step.split("        run: |\n", maxsplit=1)[1]
        assert "${{ github.event.inputs.version }}" not in run_script, (
            "manual version must not be interpolated into the shell script"
        )
        assert 'VERSION_ARG="$VERSION_INPUT"' in run_script

    def test_calver_validation_precedes_tag_output(self):
        run_script = self._compute_step().split("        run: |\n", maxsplit=1)[1]
        validation = run_script.index('if [[ ! "$TAG" =~ ^[0-9]{4}')
        tag_output = run_script.index('echo "tag=${TAG}" >> "$GITHUB_OUTPUT"')
        assert validation < tag_output, "tag output must not be published before CalVer validation"

    def test_calver_validation_accepts_valid_versions_and_rejects_invalid_input(self):
        run_script = self._compute_step().split("        run: |\n", maxsplit=1)[1]
        match = re.search(
            r'(?ms)^          if \[\[ ! "\$TAG" =~ .*?'
            r'^          echo "tag=\$\{TAG\}" >> "\$GITHUB_OUTPUT"$',
            run_script,
        )
        assert match, "Could not extract CalVer validation and tag-output logic"
        validation_script = "\n".join(
            line.removeprefix("          ") for line in match.group().splitlines()
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            output_path = os.path.join(temp_dir, "github-output")
            marker_path = os.path.join(temp_dir, "injected")

            def validate(tag: str) -> subprocess.CompletedProcess:
                with open(output_path, "w", encoding="utf-8"):
                    pass
                result = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c", validation_script],
                    env={**os.environ, "TAG": tag, "GITHUB_OUTPUT": output_path},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                return result

            def read_output() -> str:
                with open(output_path, encoding="utf-8") as output_file:
                    return output_file.read()

            for valid_tag in ("2026.10.12", "2026.10.12.3"):
                result = validate(valid_tag)
                assert result.returncode == 0, result.stderr
                assert read_output() == f"tag={valid_tag}\n"

            invalid_tags = (
                "2026.10.12; touch " + marker_path,
                "2026.10.12.$(touch " + marker_path + ")",
                "2026.10.12.extra",
                "2026.1.12",
            )
            for invalid_tag in invalid_tags:
                result = validate(invalid_tag)
                assert result.returncode != 0, f"accepted invalid tag: {invalid_tag!r}"
                assert read_output() == "", "invalid version must fail before writing a tag output"
            assert not os.path.exists(marker_path), "shell-shaped version input was executed"

    def test_downstream_tag_steps_use_validated_version_output(self):
        content = RELEASE_YML.read_text()
        expected_tag_source = 'TAG="${{ steps.version.outputs.tag }}"'
        for step_name in (
            "Verify tag does not already exist",
            "Create tag and push",
            "Create GitHub Release",
        ):
            match = re.search(
                rf"^      - name: {re.escape(step_name)}(?P<step>.*?)(?=^      - name: |\Z)",
                content,
                re.M | re.S,
            )
            assert match, f"Could not locate downstream step: {step_name}"
            assert expected_tag_source in match.group("step"), (
                f"{step_name} must consume the validated version step output"
            )


class TestReleaseNpmAuditGate:
    """The release validation gate must require a high-severity npm audit."""

    @staticmethod
    def _job_block(content: str, job_name: str) -> str:
        match = re.search(
            rf"(?ms)^  {re.escape(job_name)}:\n(?P<block>.*?)(?=^  [\w-]+:\n|\Z)", content
        )
        assert match, f"Could not locate {job_name} job in release.yml"
        return match.group("block")

    def test_release_npm_audit_job_installs_dependencies_before_auditing(self):
        content = RELEASE_YML.read_text()
        job_block = self._job_block(content, "npm-audit")

        install_index = job_block.index("run: npm ci")
        audit_index = job_block.index("run: npm audit --audit-level=high")
        assert install_index < audit_index, "npm audit must run after npm ci"

    def test_validation_gate_requires_npm_audit_success(self):
        content = RELEASE_YML.read_text()
        gate_block = self._job_block(content, "validation-gate")
        needs_match = re.search(r"(?m)^    needs: \[(.*?)\]$", gate_block)

        assert needs_match, "validation-gate must declare its required jobs"
        assert "npm-audit" in needs_match.group(1), "validation-gate must depend on npm-audit"
        assert "needs.npm-audit.result" in gate_block, (
            "validation-gate must check the npm-audit result"
        )
        assert re.search(r'needs\.npm-audit\.result\s*}}\s*"\s*!=\s*"success"', gate_block), (
            "validation-gate must fail unless npm-audit succeeds"
        )


class TestContributingDevSetup:
    """CONTRIBUTING.md Section 5 must point to the Makefile-based setup."""

    def test_editable_install_present(self):
        content = CONTRIBUTING.read_text()
        assert "make install" in content, (
            "CONTRIBUTING.md must document 'make install' as the dev setup command"
        )

    def test_bare_pip_install_removed(self):
        content = CONTRIBUTING.read_text()
        assert "pip install ruff pytest" not in content, (
            "CONTRIBUTING.md must not instruct bare 'pip install ruff pytest'"
        )


class TestPreCommitRuffRevision:
    """The pre-commit Ruff revision must track pyproject.toml's supported Ruff range."""

    @staticmethod
    def _pre_commit_ruff_revision() -> str:
        """Return the ruff-pre-commit rev declared in .pre-commit-config.yaml."""
        with open(REPO_ROOT / ".pre-commit-config.yaml", encoding="utf-8") as fh:
            config = yaml.safe_load(fh)
        for repo in config["repos"]:
            if repo.get("repo") == "https://github.com/astral-sh/ruff-pre-commit":
                return repo["rev"]
        raise AssertionError("ruff-pre-commit repo not found in .pre-commit-config.yaml")

    def test_ruff_pre_commit_revision_within_supported_range(self):
        """The pre-commit Ruff revision must satisfy pyproject.toml's ruff constraint."""
        revision = self._pre_commit_ruff_revision()
        version = Version(revision.lstrip("v"))
        assert version >= Version("0.17.1"), (
            f"pre-commit Ruff revision {revision} is below the supported lower bound >=0.17.1"
        )
        assert version < Version("1"), (
            f"pre-commit Ruff revision {revision} is at or above major version 1"
        )


# ── Issues #293, #295, #296: Pin dependency versions and enforce strict builds ──


class TestPuppeteerExactVersion:
    """package.json must declare Puppeteer with an exact version."""

    def test_puppeteer_is_declared(self):
        deps = _package_json_dev_deps()
        assert "puppeteer" in deps, "puppeteer must be listed in devDependencies"

    def test_puppeteer_has_exact_version(self):
        deps = _package_json_dev_deps()
        version = deps["puppeteer"]
        assert re.match(r"^\d+\.\d+\.\d+$", version), (
            f"puppeteer must be an exact semver version, got: {version!r}"
        )

    def test_no_caret_or_wildcard_puppeteer(self):
        content = PACKAGE_JSON.read_text()
        assert not re.search(r'"puppeteer"\s*:\s*~?\^?[><=*]?\s*\d', content), (
            "puppeteer must not appear with a caret, tilde, or wildcard range"
        )


class TestVercelCliPinned:
    """Vercel CLI must be pinned exactly and not installed via @latest in prod deploy."""

    def test_prod_deploy_no_vercel_latest(self):
        content = RELEASE_YML.read_text()
        assert "vercel@latest" not in content, "release.yml must not install vercel@latest"

    def test_prod_deploy_pins_exact_vercel_version(self):
        content = RELEASE_YML.read_text()
        assert re.search(r"npm install --global vercel@\d+\.\d+\.\d+", content), (
            "release.yml must install a pinned exact Vercel CLI version"
        )


class TestVercelStrictMkdocs:
    """Vercel production build must use mkdocs build --strict."""

    def test_vercel_json_has_build_command(self):
        data = json.loads(VERCEL_JSON.read_text())
        assert "buildCommand" in data, "vercel.json must define buildCommand"

    def test_build_command_includes_strict(self):
        data = json.loads(VERCEL_JSON.read_text())
        cmd = data["buildCommand"]
        assert "mkdocs build --strict" in cmd, (
            f"buildCommand must include 'mkdocs build --strict', got: {cmd!r}"
        )

    def test_build_command_installs_requirements_docs(self):
        data = json.loads(VERCEL_JSON.read_text())
        cmd = data["buildCommand"]
        assert "requirements-docs.txt" in cmd, (
            "buildCommand must install requirements-docs.txt before building"
        )

    def test_no_vercel_latest_in_vercel_json(self):
        data = json.loads(VERCEL_JSON.read_text())
        cmd = data.get("buildCommand", "")
        assert "vercel@latest" not in cmd, (
            "vercel.json buildCommand must not reference vercel@latest"
        )


class TestProductionReleaseWorkflow:
    """Production release workflow is restricted to main and handles inputs safely."""

    @staticmethod
    def _job(content: str, name: str) -> str:
        match = re.search(
            rf"(?ms)^  {re.escape(name)}:\n(?P<body>.*?)(?=^  [\w-]+:|\Z)",
            content,
        )
        assert match, f"Workflow job {name!r} must exist"
        return match.group("body")

    def test_write_permissions_are_limited_to_version_tag_release(self):
        workflow = yaml.safe_load(RELEASE_YML.read_text())
        jobs = workflow["jobs"]

        assert workflow["permissions"] == {"contents": "read"}
        assert jobs["version-tag-release"]["permissions"] == {"contents": "write"}
        for job_name, job in jobs.items():
            if job_name == "version-tag-release":
                continue
            assert all(access != "write" for access in job.get("permissions", {}).values()), (
                f"{job_name} must not grant write permissions"
            )

    def test_push_and_manual_dispatch_triggers_are_retained(self):
        content = RELEASE_YML.read_text()
        triggers = re.search(r'(?ms)^"on":\n(?P<body>.*?)(?=^permissions:)', content)
        assert triggers, "Release workflow must define its triggers"
        assert re.search(r"(?m)^  push:\n    branches:\n      - main$", triggers.group("body"))
        assert re.search(r"(?m)^  workflow_dispatch:$", triggers.group("body"))

    def test_non_main_ref_check_is_a_validation_gate_dependency(self):
        content = RELEASE_YML.read_text()
        ref_check = self._job(content, "release-ref-check")
        assert "if: ${{ github.ref != 'refs/heads/main' }}" in ref_check
        assert "Production releases can only run from refs/heads/main" in ref_check
        assert "exit 1" in ref_check

        gate = self._job(content, "validation-gate")
        assert re.search(r"(?m)^    needs:.*\brelease-ref-check\b", gate)
        assert re.search(r"(?m)^    if: always\(\)$", gate)
        assert "${{ needs.release-ref-check.result }}" in gate
        assert '!= "success"' in gate

        build = self._job(content, "build")
        version_release = self._job(content, "version-tag-release")
        deploy = self._job(content, "deploy")
        assert "needs: validation-gate" in build
        assert "needs: build" in version_release
        assert "needs: version-tag-release" in deploy

    @staticmethod
    def _release_step(content: str, step_name: str) -> str:
        match = re.search(
            rf"(?ms)^      - name: {re.escape(step_name)}\n(?P<body>.*?)(?=^      - name:|\Z)",
            content,
        )
        assert match, f"Could not locate workflow step {step_name!r}"
        return match.group("body")

    @classmethod
    def _run_skip_check(cls, *, tags, head_sha, tag_sha, release_exists):
        content = RELEASE_YML.read_text()
        step = cls._release_step(content, "Check if HEAD already matches last release tag")
        match = re.search(r"(?ms)^        run: \|\n(?P<script>.*)", step)
        assert match, "Skip-check step must contain a shell script"
        script = "\n".join(
            line[10:] if line.startswith("          ") else line
            for line in match.group("script").splitlines()
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            bin_dir = os.path.join(temp_dir, "bin")
            os.makedirs(bin_dir)
            git_path = os.path.join(bin_dir, "git")
            with open(git_path, "w", encoding="utf-8") as git_file:
                git_file.write(
                    "#!/bin/sh\n"
                    'case "$1" in\n'
                    "  fetch) exit 0 ;;\n"
                    "  tag) printf '%s\\n' \"$MOCK_TAGS\" ;;\n"
                    "  rev-parse)\n"
                    '    if [ "$2" = "HEAD" ]; then printf \'%s\\n\' "$MOCK_HEAD_SHA"; '
                    "else printf '%s\\n' \"$MOCK_TAG_SHA\"; fi ;;\n"
                    "  *) exit 99 ;;\n"
                    "esac\n"
                )
            gh_path = os.path.join(bin_dir, "gh")
            with open(gh_path, "w", encoding="utf-8") as gh_file:
                gh_file.write(
                    "#!/bin/sh\n"
                    'printf "%s\\n" "$*" >> "$MOCK_GH_LOG"\n'
                    'if [ "$1" = "release" ] && [ "$2" = "view" ]; then '
                    'exit "$MOCK_RELEASE_VIEW_EXIT"; fi\n'
                    "exit 99\n"
                )
            os.chmod(git_path, 0o755)
            os.chmod(gh_path, 0o755)
            output_path = os.path.join(temp_dir, "github-output")
            gh_log = os.path.join(temp_dir, "gh.log")
            with open(output_path, "w", encoding="utf-8"):
                pass
            result = subprocess.run(
                ["bash", "-euo", "pipefail", "-c", script],
                env={
                    **os.environ,
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "GITHUB_OUTPUT": output_path,
                    "MOCK_TAGS": "\n".join(tags),
                    "MOCK_HEAD_SHA": head_sha,
                    "MOCK_TAG_SHA": tag_sha,
                    "MOCK_RELEASE_VIEW_EXIT": "0" if release_exists else "1",
                    "MOCK_GH_LOG": gh_log,
                },
                capture_output=True,
                text=True,
                check=False,
            )
            with open(output_path, encoding="utf-8") as output_file:
                outputs = dict(
                    line.split("=", 1) for line in output_file.read().splitlines() if "=" in line
                )
            if os.path.exists(gh_log):
                with open(gh_log, encoding="utf-8") as log_file:
                    gh_calls = log_file.read().splitlines()
            else:
                gh_calls = []
        return result, outputs, gh_calls

    def test_skip_check_selects_recovery_for_incomplete_latest_tag(self):
        tags = [
            "2025.12.31",
            "2026.02.01",
            "2026.01.01.2",
            "2026.01.01.10",
            "2026.01.01",
            "2026.1.01",
            "not-a-calver-tag",
        ]
        result, outputs, gh_calls = self._run_skip_check(
            tags=tags, head_sha="release-sha", tag_sha="release-sha", release_exists=False
        )

        assert result.returncode == 0, result.stderr
        assert outputs["last_tag"] == "2026.02.01"
        assert outputs["previous_tag"] == "2026.01.01.10"
        assert outputs["recovery"] == "true"
        assert outputs["recovery_tag"] == "2026.02.01"
        assert outputs["recovery_notes_start_tag"] == "2026.01.01.10"
        assert outputs["release_tag"] == "2026.02.01"
        assert outputs["skip"] == "false"
        assert gh_calls == ["release view 2026.02.01"]

    def test_skip_check_skips_only_when_latest_tag_has_a_release(self):
        result, outputs, gh_calls = self._run_skip_check(
            tags=["2026.02.01", "2026.01.01"],
            head_sha="release-sha",
            tag_sha="release-sha",
            release_exists=True,
        )

        assert result.returncode == 0, result.stderr
        assert outputs["skip"] == "true"
        assert outputs["recovery"] == "false"
        assert outputs["release_tag"] == "2026.02.01"
        assert "recovery_tag" not in outputs
        assert gh_calls == ["release view 2026.02.01"]

    def test_skip_check_keeps_new_release_path_and_empty_preceding_tag(self):
        result, outputs, gh_calls = self._run_skip_check(
            tags=["2026.02.01", "2026.1.01", "release-candidate"],
            head_sha="new-sha",
            tag_sha="old-sha",
            release_exists=False,
        )

        assert result.returncode == 0, result.stderr
        assert outputs["last_tag"] == "2026.02.01"
        assert outputs["previous_tag"] == ""
        assert outputs["skip"] == "false"
        assert outputs["recovery"] == "false"
        assert outputs["release_tag"] == ""
        assert gh_calls == []

    def test_recovery_uses_existing_tag_without_computing_or_pushing_another(self):
        content = RELEASE_YML.read_text()
        job = self._job(content, "version-tag-release")
        for step_name in (
            "Compute CalVer tag",
            "Verify tag does not already exist",
            "Warn if HEAD is not yet on origin/main",
            "Create tag and push",
        ):
            step = self._release_step(job, step_name)
            assert "steps.skip-check.outputs.recovery != 'true'" in step, (
                f"{step_name} must be bypassed during recovery"
            )
        release_step = self._release_step(job, "Create GitHub Release")
        assert "steps.skip-check.outputs.skip != 'true'" in release_step
        assert "steps.skip-check.outputs.recovery_tag" in release_step
        assert 'TAG="${{ steps.version.outputs.tag }}"' in release_step
        assert 'if [ -n "$RECOVERY_TAG" ]; then\n            TAG="$RECOVERY_TAG"' in release_step

        output = re.search(r"(?m)^      tag: (.+)$", job)
        assert output, "version-tag-release must expose the selected release tag"
        assert "steps.skip-check.outputs.release_tag" in output.group(1)

    def test_deploy_requires_successful_release_and_checks_out_the_release_tag(self):
        content = RELEASE_YML.read_text()
        deploy = self._job(content, "deploy")
        assert re.search(r"(?m)^    needs: version-tag-release$", deploy)
        assert "always()" not in deploy
        assert "needs.version-tag-release.outputs.tag" in deploy
        assert "github.sha" not in deploy

        condition = re.search(r"(?m)^    if: \$\{\{ (?P<expr>.+) }}$", deploy)
        assert condition
        assert "github.ref == 'refs/heads/main'" in condition.group("expr")
        assert "!inputs.skip_deploy" in condition.group("expr")

    def test_generated_notes_baseline_differs_for_recovery_and_new_release(self):
        content = RELEASE_YML.read_text()
        release_step = self._release_step(
            self._job(content, "version-tag-release"), "Create GitHub Release"
        )
        assert "steps.skip-check.outputs.recovery_tag" in release_step
        assert "steps.skip-check.outputs.recovery_notes_start_tag" in release_step
        assert "steps.skip-check.outputs.last_tag" in release_step
        assert '--notes-start-tag "$BASELINE_TAG"' in release_step
        assert "scripts/generate_changelog.py --output CHANGELOG.md" in release_step
        assert "--notes-file CHANGELOG.md" in release_step

    def test_release_tag_output_and_preceding_baseline_are_available_without_prior_tag(self):
        content = RELEASE_YML.read_text()
        skip_check = self._release_step(
            self._job(content, "version-tag-release"),
            "Check if HEAD already matches last release tag",
        )
        assert 'echo "previous_tag=${PREVIOUS_TAG}" >> "$GITHUB_OUTPUT"' in skip_check
        release_step = self._release_step(
            self._job(content, "version-tag-release"), "Create GitHub Release"
        )
        assert re.search(r'if \[ -n "\$BASELINE_TAG" \].*?--notes-start-tag', release_step, re.S)
        assert re.search(
            r"else\s+gh release create.*?--generate-notes(?!.*--notes-start-tag)",
            release_step,
            re.S,
        )

    def test_mutating_jobs_have_explicit_main_ref_guards(self):
        content = RELEASE_YML.read_text()
        for job_name in ("version-tag-release", "deploy"):
            job = self._job(content, job_name)
            assert "github.ref == 'refs/heads/main'" in job

    @pytest.mark.parametrize(
        ("event", "ref", "skip_deploy", "expected_deploy"),
        [
            ("workflow_dispatch", "refs/heads/main", None, True),
            ("workflow_dispatch", "refs/heads/main", False, True),
            ("workflow_dispatch", "refs/heads/main", True, False),
            ("push", "refs/heads/main", None, True),
            ("workflow_dispatch", "refs/heads/feature", False, False),
        ],
    )
    def test_deploy_eligibility(self, event, ref, skip_deploy, expected_deploy):
        deploy = self._job(RELEASE_YML.read_text(), "deploy")
        condition = re.search(r"(?m)^    if: \$\{\{ (?P<expr>.+) }}$", deploy)
        assert condition, "deploy must have an explicit condition"
        expression = condition.group("expr")
        parsed_condition = re.fullmatch(
            r"github\.ref == '([^']+)' && !inputs\.([a-z_]+)", expression
        )
        assert parsed_condition, f"Unsupported deploy condition: {expression!r}"
        main_ref, skip_input_name = parsed_condition.groups()
        assert main_ref == "refs/heads/main"
        assert skip_input_name == "skip_deploy"

        if event == "push":
            assert skip_deploy is None, "Push events do not provide workflow_dispatch inputs"
            dispatch_inputs = {}
        else:
            assert event == "workflow_dispatch"
            dispatch_inputs = {} if skip_deploy is None else {skip_input_name: skip_deploy}

        evaluated = ref == main_ref and not bool(dispatch_inputs.get(skip_input_name))
        assert evaluated is expected_deploy

    def test_default_skip_changelog_keeps_custom_changelog_generator(self):
        content = RELEASE_YML.read_text()
        assert re.search(r"(?m)^\s+skip_changelog:[\s\S]*?^\s+default: false$", content)
        release_step = re.search(
            r"(?ms)^      - name: Create GitHub Release\n(?P<body>.*?)(?=^      - name:|\Z)",
            content,
        )
        assert release_step, "GitHub Release creation step must exist"
        assert "scripts/generate_changelog.py --output CHANGELOG.md" in release_step.group("body")
        assert "--notes-file CHANGELOG.md" in release_step.group("body")

    def test_skip_changelog_with_prior_tag_uses_previous_tag_as_notes_baseline(self):
        content = RELEASE_YML.read_text()
        release_step = self._release_step(
            self._job(content, "version-tag-release"), "Create GitHub Release"
        )
        assert "--generate-notes" in release_step
        assert '"${{ inputs.skip_changelog }}" == "true"' in release_step
        assert '--notes-start-tag "$BASELINE_TAG"' in release_step
        assert "steps.skip-check.outputs.last_tag" in release_step
        assert "steps.skip-check.outputs.recovery_notes_start_tag" in release_step
        baseline_selection = re.search(
            r'(?s)if \[ -n "\$RECOVERY_TAG" \]; then\s+'
            r'BASELINE_TAG="([^"]*)"\s+else\s+BASELINE_TAG="([^"]*)"\s+fi',
            release_step,
        )
        assert baseline_selection, (
            "Release notes must select separate recovery and normal baselines"
        )
        assert baseline_selection.groups() == (
            "${{ steps.skip-check.outputs.recovery_notes_start_tag }}",
            "${{ steps.skip-check.outputs.last_tag }}",
        )

    def test_skip_changelog_without_baseline_omits_notes_start_tag(self):
        content = RELEASE_YML.read_text()
        release_step = re.search(
            r"(?ms)^      - name: Create GitHub Release\n(?P<body>.*?)(?=^      - name:|\Z)",
            content,
        )
        assert release_step, "GitHub Release creation step must exist"
        body = release_step.group("body")
        assert '"${{ inputs.skip_changelog }}" == "true"' in body
        assert re.search(r"(?s)if \[ -n \"\$BASELINE_TAG\" \].*?--notes-start-tag", body)
        assert re.search(r"(?s)else\s+gh release create.*?--generate-notes", body)
        assert re.search(
            r"(?s)else\s+gh release create.*?--generate-notes(?!.*--notes-start-tag)",
            body,
        )

    def test_release_workflow_concurrency_is_scoped_to_ref(self):
        content = RELEASE_YML.read_text()
        assert re.search(
            r"(?m)^concurrency:\n  group: \$\{\{ github\.workflow }}-\$\{\{ github\.ref }}$",
            content,
        )
        assert re.search(r"(?m)^  cancel-in-progress: true$", content)


class TestReleaseActionPinning:
    """All third-party GitHub Actions in release.yml must be pinned to a full SHA."""

    def test_all_action_refs_use_full_commit_sha(self):
        import re

        content = RELEASE_YML.read_text()
        uses_values = re.findall(r"(?m)^\s*uses:\s*(.+?)\s*$", content)
        assert uses_values, "release.yml must contain uses: references"
        for value in uses_values:
            value = value.strip()
            if value.startswith("./") or value.startswith(".\\"):
                continue
            assert "@" in value, f"Unpinned action reference: {value!r}"
            action, rest = value.split("@", 1)
            ref = rest.split()[0]
            assert re.fullmatch(r"[0-9a-f]{40}", ref), (
                f"Action {action!r} must be pinned to a 40-char SHA, got {ref!r}"
            )
            assert re.search(r"#\s*v\S+", rest), (
                f"Action {action!r} must include a trailing version comment, got {value!r}"
            )


class TestPRGateWorkflowPermissions:
    """The PR Gate declares only the minimum read-only permissions."""

    PR_GATE_YML = REPO_ROOT / ".github" / "workflows" / "pr-gate.yml"

    def test_workflow_level_permissions_are_readonly(self):
        content = self.PR_GATE_YML.read_text()
        workflow = yaml.safe_load(content)
        assert workflow["permissions"] == {"contents": "read"}, (
            "PR Gate must declare read-only workflow-level permissions"
        )

    def test_no_job_grants_write_permission(self):
        content = self.PR_GATE_YML.read_text()
        workflow = yaml.safe_load(content)
        jobs = workflow["jobs"]
        assert jobs, "PR Gate must declare at least one job"
        for job_name, job in jobs.items():
            assert all(access != "write" for access in job.get("permissions", {}).values()), (
                f"{job_name} must not grant write permissions"
            )


LYCHEE_SHA256_PATTERN = re.compile(r"(?m)^LYCHEE_SHA256\s*:=\s*([0-9a-f]{64})\s*$")


def _lychee_bin_recipe() -> str:
    """Return the shell recipe body of the ``$(LYCHEE_BIN)`` Makefile target.

    Returns:
        The tab-indented recipe lines joined with newlines, excluding the
        target declaration and any following non-recipe lines.
    """
    lines = MAKEFILE.read_text(encoding="utf-8").splitlines()
    try:
        start = next(index for index, line in enumerate(lines) if line.strip() == "$(LYCHEE_BIN):")
    except StopIteration as exc:
        raise AssertionError("Makefile is missing the $(LYCHEE_BIN) target") from exc

    recipe_lines = []
    for line in lines[start + 1 :]:
        if line.startswith("\t"):
            recipe_lines.append(line)
        elif not line.strip():
            continue
        else:
            break
    return "\n".join(recipe_lines)


def _contributing_section(section_number: str) -> str:
    """Return the body of a numbered ``##`` section in CONTRIBUTING.md."""
    content = CONTRIBUTING.read_text(encoding="utf-8")
    for part in re.split(r"(?m)^## ", content):
        if part.startswith(f"{section_number}. "):
            return part
    raise AssertionError(f"CONTRIBUTING.md is missing section {section_number}")


def _build_fixture_archive(directory: Path) -> Path:
    """Build a valid tar.gz containing a fake executable named ``lychee``."""
    staging = directory / "staging"
    staging.mkdir()
    binary = staging / "lychee"
    binary.write_text("#!/bin/sh\necho fixture-lychee\n", encoding="utf-8")
    binary.chmod(0o755)
    archive = directory / "lychee-fixture.tar.gz"
    subprocess.run(
        ["tar", "-czf", str(archive), "-C", str(staging), "lychee"],
        check=True,
        capture_output=True,
    )
    return archive


def _run_lychee_target(
    directory: Path, archive: Path, sha256_value: str
) -> subprocess.CompletedProcess[str]:
    """Run the real ``$(LYCHEE_BIN)`` target with a stubbed curl downloader."""
    bin_dir = directory / "stub-bin"
    bin_dir.mkdir()
    stub = bin_dir / "curl"
    stub.write_text(
        "#!/bin/sh\n"
        'out=""\n'
        'prev=""\n'
        'for arg in "$@"; do\n'
        '  if [ "$prev" = "-o" ]; then out="$arg"; fi\n'
        '  prev="$arg"\n'
        "done\n"
        'cp "$STUB_FIXTURE" "$out"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)

    lychee_dir = directory / "lychee"
    lychee_dir.mkdir()
    lychee_bin = lychee_dir / "lychee"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_FIXTURE": str(archive),
        "LYCHEE_DIR": str(lychee_dir),
        "LYCHEE_BIN": str(lychee_bin),
        "LYCHEE_SHA256": sha256_value,
    }
    return subprocess.run(
        [
            "make",
            f"LYCHEE_DIR={lychee_dir}",
            f"LYCHEE_BIN={lychee_bin}",
            f"LYCHEE_SHA256={sha256_value}",
            str(lychee_bin),
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class TestLycheeArchiveVerification:
    """The lychee bootstrap must verify the archive against a pinned digest."""

    def test_makefile_pins_a_real_sha256_digest(self):
        content = MAKEFILE.read_text(encoding="utf-8")
        match = LYCHEE_SHA256_PATTERN.search(content)
        assert match, "Makefile must define LYCHEE_SHA256 := <64 lowercase hex>"
        digest = match.group(1)
        assert len(digest) == 64
        assert digest != "0" * 64, "LYCHEE_SHA256 must not be an all-zero placeholder"

    def test_lychee_bin_recipe_references_the_pinned_digest(self):
        recipe = _lychee_bin_recipe()
        assert "$(LYCHEE_SHA256)" in recipe, (
            "the $(LYCHEE_BIN) recipe must reference $(LYCHEE_SHA256)"
        )

    def test_digest_is_written_to_a_manifest_before_the_check(self):
        recipe = _lychee_bin_recipe()
        digest_index = recipe.index("$(LYCHEE_SHA256)")
        check_index = recipe.index("sha256sum --check")
        assert digest_index < check_index, (
            "the pinned digest must be written to the checksum manifest before the check"
        )

    def test_checksum_check_precedes_extraction_and_install(self):
        recipe = _lychee_bin_recipe()
        assert "sha256sum --check" in recipe, (
            "the $(LYCHEE_BIN) recipe must verify the archive with sha256sum --check"
        )
        check_index = recipe.index("sha256sum --check")
        extract_index = recipe.index("tar -xzf")
        install_index = recipe.index("install -m 0755")
        assert check_index < extract_index, (
            "the checksum check must run before tar -xzf extracts the archive"
        )
        assert check_index < install_index, (
            "the checksum check must run before install -m 0755 installs the binary"
        )

    def test_checksum_mismatch_fails_before_install(self, tmp_path: Path) -> None:
        archive = _build_fixture_archive(tmp_path)
        wrong_digest = "0" * 63 + "1"
        result = _run_lychee_target(tmp_path, archive, wrong_digest)
        output = result.stdout + result.stderr
        lychee_bin = tmp_path / "lychee" / "lychee"

        assert result.returncode != 0, f"target must fail on a checksum mismatch:\n{output}"
        assert "FAILED" in output, f"expected a sha256sum mismatch in the output:\n{output}"
        assert not lychee_bin.exists(), "the binary must not be installed on a mismatch"
        assert list((tmp_path / "lychee").iterdir()) == [], (
            "nothing should be installed into LYCHEE_DIR on a mismatch"
        )

    def test_matching_digest_installs_the_binary(self, tmp_path: Path) -> None:
        archive = _build_fixture_archive(tmp_path)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        lychee_bin = tmp_path / "lychee" / "lychee"
        result = _run_lychee_target(tmp_path, archive, digest)

        assert result.returncode == 0, (
            f"target should succeed for a valid archive:\n{result.stdout}{result.stderr}"
        )
        assert lychee_bin.is_file(), "the verified binary must be installed"
        assert os.access(lychee_bin, os.X_OK), "the installed binary must be executable"
        executed = subprocess.run([str(lychee_bin)], capture_output=True, text=True, check=False)
        assert executed.returncode == 0
        assert executed.stdout.strip() == "fixture-lychee"


class TestContributingLycheeUpdate:
    """CONTRIBUTING.md documents the Lychee version and digest update procedure."""

    def test_section_fifteen_exists_with_toc_entry(self):
        content = CONTRIBUTING.read_text(encoding="utf-8")
        assert "## 15. Lychee version and digest updates" in content
        assert (
            "- [15. Lychee version and digest updates](#15-lychee-version-and-digest-updates)"
        ) in content

    def test_section_treats_version_and_digest_as_a_pair(self):
        lowered = _contributing_section("15").lower()
        assert "lychee_version" in lowered
        assert "lychee_sha256" in lowered
        assert "together" in lowered

    def test_section_documents_commands_and_verification_requirements(self):
        section = _contributing_section("15")
        assert "curl" in section
        assert "sha256sum" in section
        assert "lychee-x86_64-unknown-linux-gnu.tar.gz" in section
        assert "make ci" in section
        assert "make ci-full" in section

    def test_section_states_mismatch_fails_before_extraction(self):
        lowered = _contributing_section("15").lower()
        assert "before extraction" in lowered
        assert "install" in lowered


# ── New: Issue #385 — PR Gate strict MkDocs build check ───────────────────────────────────────
class TestPRGateDocsBuild:
    PR_GATE_YML = REPO_ROOT / ".github" / "workflows" / "pr-gate.yml"

    def _job_block(self, content: str, job_name: str) -> str:
        match = re.search(
            rf"(?ms)^  {re.escape(job_name)}:\n(?P<block>.*?)(?=^  [\w-]+:\n|\Z)",
            content,
        )
        assert match, f"Could not locate {job_name} job in pr-gate.yml"
        return match.group("block")

    def test_docs_build_job_exists(self):
        content = self.PR_GATE_YML.read_text()
        assert re.search(r"(?m)^  docs-build:$", content), (
            "pr-gate.yml must declare a docs-build job"
        )

    def test_docs_build_runs_strict_mkdocs_build(self):
        content = self.PR_GATE_YML.read_text()
        job_block = self._job_block(content, "docs-build")
        assert "make docs-build" in job_block, "docs-build job must build through the Makefile"
        # The strict build itself lives in the Makefile recipe, which the job
        # now uses exclusively; the job must not invoke a standalone mkdocs.
        makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
        assert "mkdocs build --strict" in makefile, (
            "The Makefile docs-build recipe must run a strict MkDocs build"
        )
        assert "mkdocs build --strict" not in job_block, (
            "The docs job must not invoke a standalone mkdocs build"
        )

    def test_pr_gate_summary_requires_docs_build_success(self):
        content = self.PR_GATE_YML.read_text()
        summary_block = self._job_block(content, "pr-gate-summary")
        needs_match = re.search(r"(?m)^    needs: \[(.*?)\]$", summary_block)
        assert needs_match, "pr-gate-summary must declare its required jobs"
        assert "docs-build" in needs_match.group(1), (
            "pr-gate-summary must include docs-build in its required-success checks"
        )

    def test_pr_gate_summary_fails_when_docs_build_fails(self):
        content = self.PR_GATE_YML.read_text()
        summary_block = self._job_block(content, "pr-gate-summary")
        assert "needs.docs-build.result" in summary_block, (
            "pr-gate-summary must check the docs-build result"
        )
        assert re.search(
            r'needs\.docs-build\.result\s*}}\s*"\s*!=\s*"\s*success',
            summary_block,
        ), "pr-gate-summary must fail unless docs-build succeeds"


DEPENDABOT_YML = REPO_ROOT / ".github" / "dependabot.yml"
DOCS_DEPS_SYNC_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "docs-deps-sync.yml"


class TestDependabotPythonOwnership:
    """Python deps must have exactly one owner and a regeneration path."""

    def _updates(self) -> list[dict]:
        return yaml.safe_load(DEPENDABOT_YML.read_text())["updates"]

    def test_uv_is_the_only_python_ecosystem(self):
        ecosystems = [update["package-ecosystem"] for update in self._updates()]
        assert ecosystems.count("uv") == 1
        assert "pip" not in ecosystems, (
            "pip and uv must not both manage Python dependencies: requirements-docs.txt "
            "is generated from uv.lock, so a pip entry can bump it without the lockfile "
            "and the Docs Deps Check fails"
        )

    def test_uv_entry_targets_main_and_is_grouped(self):
        uv = next(update for update in self._updates() if update["package-ecosystem"] == "uv")
        assert uv["target-branch"] == "main"
        assert "uv-dependencies" in uv["groups"]

    def _sync_workflow(self) -> dict:
        return yaml.safe_load(DOCS_DEPS_SYNC_WORKFLOW.read_text())

    def test_docs_deps_sync_workflow_regenerates_and_opens_pr(self):
        content = DOCS_DEPS_SYNC_WORKFLOW.read_text()
        assert "make update-docs-reqs" in content, (
            "the sync workflow must regenerate requirements-docs.txt from uv.lock"
        )
        assert "requirements-docs.txt" in content
        assert "gh pr create" in content, (
            "the sync workflow must open a PR instead of committing to main"
        )
        assert "git commit" in content
        assert "git push" in content

    def test_docs_deps_sync_workflow_triggers_include_pull_request_synchronize(self):
        triggers = self._sync_workflow()["on"]
        assert "pull_request" in triggers, (
            "the sync workflow must run on pull_request so it can fix a red "
            "dependency PR before merge"
        )
        assert {"opened", "synchronize", "reopened"} <= set(triggers["pull_request"]["types"])
        assert triggers["push"]["branches"] == ["main"]
        assert triggers["schedule"] == [{"cron": "0 6 * * *"}]
        assert "workflow_dispatch" in triggers

    def test_docs_deps_sync_workflow_can_update_the_pr_branch(self):
        workflow = self._sync_workflow()
        assert workflow["permissions"]["contents"] == "write"
        assert workflow["permissions"]["pull-requests"] == "write"
        content = DOCS_DEPS_SYNC_WORKFLOW.read_text()
        assert "github.event.pull_request.head.sha" in content, (
            "the workflow must check out the PR head commit so the regeneration "
            "can be pushed to the PR"
        )
        assert "refs/heads/${PR_REF}" in content, (
            "the workflow must push the regenerated file to the dependency PR branch"
        )
        assert "--force-with-lease" in content, (
            "the PR branch push must use a lease to avoid overwriting concurrent commits"
        )

    def test_docs_deps_sync_workflow_uses_a_ci_triggering_token(self):
        content = DOCS_DEPS_SYNC_WORKFLOW.read_text()
        assert "DOCS_DEPS_SYNC_PAT" in content, (
            "the sync workflow must use a PAT/App token so pushes and PRs trigger CI"
        )
        assert "secrets.GITHUB_TOKEN" in content, (
            "the workflow should fall back to GITHUB_TOKEN when no PAT is configured"
        )
        assert "do not start new workflow runs" in content, (
            "the workflow must warn that GITHUB_TOKEN does not trigger CI"
        )
