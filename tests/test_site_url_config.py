"""Static and build-level contract tests for issue #439.

`SITE_URL` must be the single overridable input for MkDocs' `site_url`: the
repository default stays the production origin, `make docs-build` forwards a
non-empty value as a command-prefix assignment only (there is deliberately no
`export SITE_URL` statement), an empty value is unset, and an invalid scheme
exits 2 before MkDocs starts.

The build-level tests build the real site with `SITE_URL` unset and with the
production origin set explicitly, then compare URL-bearing output. The unset
build exercises the `!ENV` default; the explicit build proves that default
resolves byte-identically to the documented production origin. The preview
build proves overrides replace the production origin instead of leaking it.

AC-2 parity is additionally demonstrated by the task's `/tmp/site-before` vs
`/tmp/site-after` diff; these tests pin the two halves of that parity (default
resolution and override replacement) inside the suite.

The release deploy Build Output assertion runs only in the release workflow with
Vercel credentials. It is not exercised locally; the PR Gate preview build and
these tests cover the same MkDocs-level mechanism, and the negative leak test
proves the leak guard fails when the production origin is present.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

PROD_ORIGIN = "https://tech-cheat-sheets-and-notes.vercel.app/"
PROD_ORIGIN_NO_SLASH = "https://tech-cheat-sheets-and-notes.vercel.app"
PREVIEW_ORIGIN = "https://preview.example.com/team/"
INVALID_PREFIX = "ftp://example.com"

MK_CONFIG = REPO_ROOT / "mkdocs.yml"
MAKEFILE = REPO_ROOT / "Makefile"
PR_GATE = REPO_ROOT / ".github" / "workflows" / "pr-gate.yml"
RELEASE = REPO_ROOT / ".github" / "workflows" / "release.yml"
VERCEL_JSON = REPO_ROOT / "vercel.json"

SITE_URL_COMMENT_LINES = [
    "# SITE_URL overrides the production origin for previews and custom domains.",
    "# Unset SITE_URL falls back to the production origin below; the Makefile also",
    "# treats an empty value as unset before invoking MkDocs.",
]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _docs_build_recipe() -> str:
    """Return the tab-indented recipe lines of the `docs-build` target."""
    recipe = _read(MAKEFILE)
    match = re.search(r"^docs-build: venv[^\n]*\n((?:\t[^\n]*\n?)+)", recipe, re.MULTILINE)
    assert match, "Could not locate the docs-build target recipe in the Makefile"
    return match.group(1)


def _build_site(tmp_path: Path, site_url: str | None) -> Path:
    """Build the documentation site into tmp_path with the optional SITE_URL.

    `None` removes SITE_URL from the child environment entirely; passing an
    empty string would exercise the unguarded empty-value path, which is what
    the Makefile is supposed to prevent.
    """
    site_dir = tmp_path / "site"
    env = os.environ.copy()
    if site_url is None:
        env.pop("SITE_URL", None)
    else:
        env["SITE_URL"] = site_url

    result = subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "--site-dir", str(site_dir)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"mkdocs build failed with SITE_URL={site_url!r}:\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return site_dir


def _site_files(root: Path) -> dict[str, bytes]:
    """Collect site files by relative path, ignoring gzip members (mtime-bearing)."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and not path.name.endswith(".gz")
    }


def _assert_origin_without_leak(
    text: str, expected_origin: str, *, forbidden_origin: str = PROD_ORIGIN_NO_SLASH
) -> None:
    """Assert `expected_origin` appears and no forbidden origin leaks into `text`.

    Raises AssertionError when the configured origin is missing or when the
    production origin is also present, so a preview build that accidentally
    inherits the default fails instead of passing silently.
    """
    assert expected_origin in text, (
        f"Expected origin {expected_origin!r} is missing from the generated output"
    )
    assert forbidden_origin not in text, (
        f"Production origin {forbidden_origin!r} leaked into a build for {expected_origin!r}"
    )


def _read_url_bearing_outputs(site_dir: Path) -> dict[str, str]:
    """Read the sitemap and index HTML from a build directory."""
    return {
        "sitemap.xml": (site_dir / "sitemap.xml").read_text(encoding="utf-8"),
        "index.html": (site_dir / "index.html").read_text(encoding="utf-8"),
    }


def test_mkdocs_uses_env_override_with_production_default():
    """mkdocs.yml must resolve SITE_URL and fall back to the production origin."""
    lines = _read(MK_CONFIG).splitlines()

    site_url_index = next(
        (index for index, line in enumerate(lines) if line.startswith("site_url:")),
        None,
    )
    assert site_url_index is not None, "mkdocs.yml has no site_url entry"

    expected = f'site_url: !ENV [SITE_URL, "{PROD_ORIGIN}"]'
    assert lines[site_url_index] == expected, (
        f"mkdocs.yml site_url must be !ENV [SITE_URL, production default]; got "
        f"{lines[site_url_index]!r}"
    )
    assert lines[site_url_index - 3 : site_url_index] == SITE_URL_COMMENT_LINES, (
        "The three-line SITE_URL comment block must precede the site_url entry"
    )
    assert not re.search(r"^site_url:\s*https://", _read(MK_CONFIG), re.MULTILINE), (
        "The production origin must not remain a hardcoded site_url literal"
    )


def test_makefile_docs_build_uses_command_prefix_and_unset():
    """The recipe must use the prefix form and unset the variable in the else branch.

    The contract is the actual command-prefix form
    `SITE_URL="$(SITE_URL)" $(VENV_BIN)/mkdocs build --strict`; a literal
    `export SITE_URL` assertion would be wrong because the recipe deliberately
    contains no export statement and uses the prefix assignment instead.
    """
    recipe = _docs_build_recipe()

    assert 'SITE_URL="$(SITE_URL)" $(VENV_BIN)/mkdocs build --strict' in recipe, (
        "The valid branch must pass SITE_URL as a command-prefix assignment, "
        "not as an exported variable"
    )
    assert "unset SITE_URL;" in recipe, (
        "The else branch must unset SITE_URL so an empty value cannot reach MkDocs"
    )
    assert "mkdocs build --strict" in recipe
    assert "case" in recipe and "https://*|http://*" in recipe
    assert "SITE_URL must start with http:// or https://" in recipe
    assert "exit 2" in recipe

    # The comment above the target explains the prefix form; assert it exists so
    # the rationale is not lost during future edits.
    makefile = _read(MAKEFILE)
    assert "not `export SITE_URL`" in makefile or "not export SITE_URL" in makefile
    assert not re.search(r"^\s*export\s+SITE_URL\b", recipe, re.MULTILINE), (
        "The recipe must not contain an export SITE_URL statement"
    )


def test_makefile_docs_build_rejects_invalid_prefix_before_build():
    """An invalid scheme must exit 2 and never start a MkDocs build."""
    recipe = _docs_build_recipe()

    assert "SITE_URL must start with http:// or https://" in recipe
    assert "exit 2" in recipe
    assert "Building documentation" not in recipe


def test_pr_gate_docs_build_has_default_preview_empty_and_invalid_steps():
    """The PR Gate must assert default, preview, empty, and invalid SITE_URL paths."""
    workflow = _read(PR_GATE)

    for step_name in (
        "Assert default production site URL",
        "Assert preview site URL override",
        "Reject invalid SITE_URL before build",
        "Assert empty SITE_URL falls back to production",
    ):
        assert f"- name: {step_name}" in workflow, f"Missing PR Gate step: {step_name}"

    assert "sitemap.xml" in workflow
    assert "canonical" in workflow
    assert "SITE_URL" in workflow

    # The summary job must still depend on docs-build and must not be renamed.
    summary_section = workflow.split("pr-gate-summary:", 1)[1]
    needs_line = next(
        (line for line in summary_section.splitlines() if line.strip().startswith("needs:")),
        None,
    )
    assert needs_line is not None, "pr-gate-summary is missing a needs list"
    assert "docs-build" in needs_line
    assert (
        "needs: [markdownlint, python-lint, mermaid-check, python-test, npm-audit, "
        "check-docs-deps, link-check, docs-build]" in workflow
    )


def test_release_build_and_deploy_receive_vars_site_url():
    """Release builds must pass vars.SITE_URL and assert the deployed Build Output."""
    workflow = _read(RELEASE)

    assert workflow.count("SITE_URL: ${{ vars.SITE_URL }}") >= 2, (
        "Both the build job and the deploy job must receive vars.SITE_URL"
    )
    assert "mkdocs build --strict" in workflow
    assert "vercel build --prod" in workflow

    deploy_build_index = workflow.index("- name: Build Project Artifacts")
    assert_index = workflow.index("- name: Assert Vercel build uses configured site URL")
    deploy_step_index = workflow.index("- name: Deploy Project Artifacts to Vercel")
    assert deploy_build_index < assert_index < deploy_step_index, (
        "The Build Output assertion must run between the deploy build and vercel deploy"
    )
    assert ".vercel/output/static/sitemap.xml" in workflow
    assert "index.html" in workflow
    assert 'FRONTEND_URL="${SITE_URL:-' in workflow
    assert not re.search(
        r"^\s*-\s*\*\*Frontend URL:\*\*\s*https://tech-cheat-sheets-and-notes\.vercel\.app\s*$",
        workflow,
        re.MULTILINE,
    ), "The deploy summary must not hardcode the production origin"


def test_release_upload_step_is_audit_only():
    """The build job's site artifact must be labelled audit-only and not deployed."""
    workflow = _read(RELEASE)

    assert "- name: Upload site artifact (audit only — not the deployment payload)" in workflow
    upload_index = workflow.index("- name: Upload site artifact (audit only")
    deploy_build_index = workflow.index("- name: Build Project Artifacts")
    assert upload_index < deploy_build_index, (
        "The audit-only upload belongs in the build job before the deploy job"
    )
    assert "no job downloads" in workflow.lower() or "not downloaded" in workflow.lower()


def test_vercel_build_command_unchanged_without_duplicate_default():
    """vercel.json must keep the docs build command and hardcode no origin."""
    vercel = _read(VERCEL_JSON)
    build_command = json_build_command(vercel)

    assert "mkdocs build --strict" in build_command
    assert "requirements-docs.txt" in build_command
    assert PROD_ORIGIN not in build_command
    assert "vercel@" not in build_command, "The build command must not pin a Vercel CLI version"


def json_build_command(vercel_json: str) -> str:
    """Extract the buildCommand string from vercel.json without external deps."""
    match = re.search(r'"buildCommand"\s*:\s*"([^"]*)"', vercel_json)
    assert match, "vercel.json has no buildCommand"
    return match.group(1)


def test_default_build_matches_explicit_production_build(tmp_path: Path):
    """AC-2: the unset default must produce the same URL-bearing output as the
    explicit production origin. The pre/post /tmp diff is recorded in the PR;
    this test pins the config-resolution half of that parity."""
    assert _build_site(tmp_path / "default", None) is not None
    default_files = _site_files(tmp_path / "default" / "site")
    explicit_files = _site_files(_build_site(tmp_path / "explicit", PROD_ORIGIN))

    assert default_files == explicit_files, (
        "Building with SITE_URL unset must produce identical output to building "
        "with the production origin set explicitly"
    )
    for name in ("sitemap.xml", "index.html"):
        assert PROD_ORIGIN in default_files[name].decode("utf-8"), (
            f"Default build output for {name} must use the production origin"
        )


def test_preview_build_replaces_production_origin(tmp_path: Path):
    """AC-3: an explicit override must appear in sitemap and canonical, not leak."""
    preview_files = _read_url_bearing_outputs(_build_site(tmp_path / "preview", PREVIEW_ORIGIN))

    _assert_origin_without_leak(preview_files["sitemap.xml"], PREVIEW_ORIGIN)
    _assert_origin_without_leak(preview_files["index.html"], PREVIEW_ORIGIN)
    assert PREVIEW_ORIGIN in preview_files["sitemap.xml"]


def test_negative_leak_guard_fails_when_production_origin_present():
    """AC-4: the preview leak check must fail, not pass, when the origin leaks."""
    leaking = (
        "<url><loc>https://preview.example.com/team/page/</loc></url>\n"
        f"<loc>{PROD_ORIGIN}page/</loc>\n"
        f'<link rel="canonical" href="{PROD_ORIGIN}/">'
    )

    with pytest.raises(AssertionError, match="leaked"):
        _assert_origin_without_leak(leaking, PREVIEW_ORIGIN)

    clean = f"<loc>{PREVIEW_ORIGIN}page/</loc>\n"
    _assert_origin_without_leak(clean, PREVIEW_ORIGIN)
