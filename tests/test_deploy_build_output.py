"""Behavioural tests for the release deploy origin scripts.

`scripts/resolve-deploy-origin.sh` chooses and validates the origin before
`vercel build`; `scripts/assert-build-output.sh` checks the built Build Output
after the build. These tests run both scripts against fixtures and execute the
release workflow's build/assert/summary steps against a fake `vercel` binary, so
the logic that was previously only grepped in the workflow is exercised.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
RESOLVE = REPO_ROOT / "scripts" / "resolve-deploy-origin.sh"
ASSERT = REPO_ROOT / "scripts" / "assert-build-output.sh"

PROD_ORIGIN = "https://tech-cheat-sheets-and-notes.vercel.app/"
PREVIEW_ORIGIN = "https://preview.example.com/team/"
INVALID_PREFIX = "ftp://example.com"


def _run(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _write_build(root: Path, *, canonical: str, locs: list[str]) -> tuple[Path, Path]:
    index = root / "index.html"
    sitemap = root / "sitemap.xml"
    index.write_text(
        f'<!doctype html><html><head><link rel="canonical" href="{canonical}">'
        "</head><body></body></html>\n",
        encoding="utf-8",
    )
    entries = "\n".join(f"<url><loc>{loc}</loc></url>" for loc in locs)
    sitemap.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}\n</urlset>\n",
        encoding="utf-8",
    )
    return index, sitemap


def _write_env_file(path: Path, value: str) -> Path:
    path.write_text(f"SITE_URL={value}\n", encoding="utf-8")
    return path


def test_resolve_prefers_github_variable_over_vercel_env(tmp_path: Path):
    env_file = _write_env_file(tmp_path / "vercel.env", PROD_ORIGIN)

    result = _run(RESOLVE, PREVIEW_ORIGIN, str(env_file))

    assert result.returncode == 0, result.stderr
    assert result.stdout == PREVIEW_ORIGIN


def test_resolve_falls_back_to_vercel_env_when_github_variable_unset(tmp_path: Path):
    env_file = _write_env_file(tmp_path / "vercel.env", PREVIEW_ORIGIN)

    result = _run(RESOLVE, "", str(env_file))

    assert result.returncode == 0, result.stderr
    assert result.stdout == PREVIEW_ORIGIN


def test_resolve_falls_back_to_production_default_when_vercel_env_has_no_site_url(
    tmp_path: Path,
):
    env_file = tmp_path / "vercel.env"
    env_file.write_text("OTHER=value\n", encoding="utf-8")

    result = _run(RESOLVE, "", str(env_file))

    assert result.returncode == 0, result.stderr
    assert result.stdout == PROD_ORIGIN


def test_resolve_treats_empty_vercel_env_as_unset(tmp_path: Path):
    env_file = _write_env_file(tmp_path / "vercel.env", "")

    result = _run(RESOLVE, "", str(env_file))

    assert result.returncode == 0, result.stderr
    assert result.stdout == PROD_ORIGIN


def test_resolve_strips_quotes_and_export_prefix_from_vercel_env(tmp_path: Path):
    env_file = tmp_path / "vercel.env"
    env_file.write_text(f'export SITE_URL="{PREVIEW_ORIGIN}"\n', encoding="utf-8")

    result = _run(RESOLVE, "", str(env_file))

    assert result.returncode == 0, result.stderr
    assert result.stdout == PREVIEW_ORIGIN


def test_resolve_rejects_invalid_github_variable(tmp_path: Path):
    env_file = _write_env_file(tmp_path / "vercel.env", PREVIEW_ORIGIN)

    result = _run(RESOLVE, INVALID_PREFIX, str(env_file))

    assert result.returncode == 2
    assert "vars.SITE_URL is invalid" in result.stderr
    assert result.stdout == ""


def test_resolve_rejects_invalid_vercel_env_value_before_build(tmp_path: Path):
    env_file = _write_env_file(tmp_path / "vercel.env", INVALID_PREFIX)

    result = _run(RESOLVE, "", str(env_file))

    assert result.returncode == 2
    assert "is invalid" in result.stderr
    assert str(env_file) in result.stderr
    assert result.stdout == ""


def test_assert_build_output_accepts_default_production_origin(tmp_path: Path):
    index, sitemap = _write_build(
        tmp_path,
        canonical=PROD_ORIGIN,
        locs=[PROD_ORIGIN, f"{PROD_ORIGIN}docs/"],
    )

    result = _run(ASSERT, "--sitemap", str(sitemap), "--index", str(index))

    assert result.returncode == 0, result.stderr
    assert PROD_ORIGIN in result.stdout


def test_assert_build_output_accepts_preview_origin(tmp_path: Path):
    index, sitemap = _write_build(
        tmp_path,
        canonical=PREVIEW_ORIGIN,
        locs=[PREVIEW_ORIGIN, f"{PREVIEW_ORIGIN}team/"],
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 0, result.stderr


def test_assert_build_output_accepts_expected_origin_without_trailing_slash(
    tmp_path: Path,
):
    index, sitemap = _write_build(tmp_path, canonical=PREVIEW_ORIGIN, locs=[PREVIEW_ORIGIN])

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN.rstrip("/"),
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 0, result.stderr


def test_assert_build_output_accepts_uppercase_expected_scheme(tmp_path: Path):
    """The assertor compares against the validator's normalized origin.

    MkDocs lowercases the scheme of site_url, so an expected origin typed with
    an uppercase scheme must still match a build that used that same value.
    """
    index, sitemap = _write_build(
        tmp_path,
        canonical="https://Example.com/Team/",
        locs=["https://Example.com/Team/", "https://Example.com/Team/team/"],
    )

    result = _run(
        ASSERT,
        "--expected",
        "HTTPS://Example.com/Team/",
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 0, result.stderr
    assert "https://Example.com/Team/" in result.stdout


def test_assert_build_output_accepts_use_directory_urls_false(tmp_path: Path):
    """A build with use_directory_urls: false uses /index.html URLs, not a bare root."""
    index, sitemap = _write_build(
        tmp_path,
        canonical="https://preview.example.com/team/index.html",
        locs=[
            "https://preview.example.com/team/index.html",
            "https://preview.example.com/team/other.html",
        ],
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 0, result.stderr


def test_assert_build_output_rejects_canonical_outside_expected_path(tmp_path: Path):
    """A same-host canonical outside the expected path prefix is rejected."""
    index, sitemap = _write_build(
        tmp_path,
        canonical="https://preview.example.com/other/index.html",
        locs=["https://preview.example.com/other/index.html"],
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 1
    assert "is not under expected origin" in result.stderr
    assert "https://preview.example.com/other/index.html" in result.stderr


def test_assert_build_output_rejects_sitemap_loc_outside_expected_path(tmp_path: Path):
    """A sitemap entry on the same host but outside the expected path is rejected."""
    index, sitemap = _write_build(
        tmp_path,
        canonical=PREVIEW_ORIGIN,
        locs=[PREVIEW_ORIGIN, "https://preview.example.com/other/index.html"],
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 1
    assert "outside the expected origin" in result.stderr
    assert "https://preview.example.com/other/index.html" in result.stderr


def test_assert_build_output_rejects_wrong_origin(tmp_path: Path):
    index, sitemap = _write_build(tmp_path, canonical=PROD_ORIGIN, locs=[PROD_ORIGIN])

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 1
    assert "is not under expected origin" in result.stderr
    assert PREVIEW_ORIGIN in result.stderr


def test_assert_build_output_rejects_mixed_sitemap(tmp_path: Path):
    index, _ = _write_build(tmp_path, canonical=PREVIEW_ORIGIN, locs=[PREVIEW_ORIGIN])
    sitemap = tmp_path / "mixed.xml"
    sitemap.write_text(
        "<urlset>\n"
        f"<url><loc>{PREVIEW_ORIGIN}</loc></url>\n"
        f"<url><loc>{PROD_ORIGIN}</loc></url>\n"
        "</urlset>\n",
        encoding="utf-8",
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 1
    assert "outside the expected origin" in result.stderr
    assert PROD_ORIGIN in result.stderr


def test_assert_build_output_rejects_missing_canonical(tmp_path: Path):
    index = tmp_path / "index.html"
    index.write_text("<!doctype html><html><body>x</body></html>\n", encoding="utf-8")
    sitemap = tmp_path / "sitemap.xml"
    sitemap.write_text(
        f"<urlset><url><loc>{PREVIEW_ORIGIN}</loc></url></urlset>\n",
        encoding="utf-8",
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 1
    assert "does not contain a canonical link" in result.stderr


def test_assert_build_output_decodes_character_references_in_sitemap_locs(tmp_path: Path):
    """An escaped &amp; in a <loc> must be compared as the decoded URL.

    The locator is extracted from the XML document rather than the raw text, so
    a root loc carrying a query/fragment with an escaped ampersand is compared
    after decoding instead of being reported as a foreign origin.
    """
    index = tmp_path / "index.html"
    index.write_text(
        f'<!doctype html><html><head><link rel="canonical" href="{PREVIEW_ORIGIN}">'
        "</head><body></body></html>\n",
        encoding="utf-8",
    )
    sitemap = tmp_path / "sitemap.xml"
    sitemap.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"<url><loc>{PREVIEW_ORIGIN}?a=1&amp;b=2/</loc></url>\n"
        f"<url><loc>{PREVIEW_ORIGIN}docs/</loc></url>\n"
        "</urlset>\n",
        encoding="utf-8",
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 0, result.stderr


def test_assert_build_output_rejects_escaped_foreign_origin_in_sitemap(tmp_path: Path):
    """Decoding must not let a foreign origin hidden behind character refs pass."""
    index, _ = _write_build(tmp_path, canonical=PREVIEW_ORIGIN, locs=[PREVIEW_ORIGIN])
    sitemap = tmp_path / "mixed.xml"
    sitemap.write_text(
        "<urlset>\n"
        f"<url><loc>{PREVIEW_ORIGIN}</loc></url>\n"
        "<url><loc>https://other.example.com/?a=1&amp;b=2/</loc></url>\n"
        "</urlset>\n",
        encoding="utf-8",
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 1
    assert "outside the expected origin" in result.stderr
    assert "https://other.example.com/?a=1&b=2/" in result.stderr


def test_assert_build_output_rejects_malformed_sitemap(tmp_path: Path):
    """A sitemap that is not valid XML must fail instead of being grepped."""
    index = tmp_path / "index.html"
    index.write_text(
        f'<!doctype html><html><head><link rel="canonical" href="{PREVIEW_ORIGIN}">'
        "</head><body></body></html>\n",
        encoding="utf-8",
    )
    sitemap = tmp_path / "sitemap.xml"
    sitemap.write_text(
        "<urlset><url><loc>" + PREVIEW_ORIGIN + "</url></urlset>\n",
        encoding="utf-8",
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 1
    assert "not valid XML" in result.stderr


def test_assert_build_output_rejects_invalid_expected_origin(tmp_path: Path):
    index, sitemap = _write_build(tmp_path, canonical=PREVIEW_ORIGIN, locs=[PREVIEW_ORIGIN])

    result = _run(
        ASSERT,
        "--expected",
        INVALID_PREFIX,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 2
    assert "not a valid http(s) URL" in result.stderr


def test_assert_build_output_parses_canonical_with_reordered_attributes(tmp_path: Path):
    """The canonical link is parsed as HTML, not matched by a fixed attribute order."""
    index = tmp_path / "index.html"
    sitemap = tmp_path / "sitemap.xml"
    index.write_text(
        "<!doctype html><html><head>"
        '<meta charset="utf-8">'
        '<link href="https://preview.example.com/team/" rel="canonical">'
        "</head><body></body></html>\n",
        encoding="utf-8",
    )
    sitemap.write_text(
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>https://preview.example.com/team/</loc></url>"
        "</urlset>\n",
        encoding="utf-8",
    )

    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(sitemap),
        "--index",
        str(index),
    )

    assert result.returncode == 0, result.stderr


def test_assert_build_output_rejects_missing_files(tmp_path: Path):
    result = _run(
        ASSERT,
        "--expected",
        PREVIEW_ORIGIN,
        "--sitemap",
        str(tmp_path / "missing.xml"),
        "--index",
        str(tmp_path / "missing.html"),
    )

    assert result.returncode == 1
    assert "not found" in result.stderr


def test_release_workflow_resolves_before_build_and_asserts_before_deploy():
    """The workflow must resolve/validate before building and assert before deploy."""
    workflow = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    build_start = workflow.index("- name: Build Project Artifacts")
    assert_start = workflow.index("- name: Assert Vercel build uses configured site URL")
    deploy_start = workflow.index("- name: Deploy Project Artifacts to Vercel")
    summary_start = workflow.index("- name: Summary (deploy)")

    build_step = workflow[build_start:assert_start]
    assert_step = workflow[assert_start:deploy_start]
    summary = workflow[summary_start:]

    assert "scripts/resolve-deploy-origin.sh" in build_step
    assert "GITHUB_OUTPUT" in build_step
    assert 'SITE_URL="$EXPECTED_ORIGIN" vercel build --prod' in build_step
    assert "scripts/assert-build-output.sh" in assert_step
    assert "::warning::" not in assert_step
    assert "VERCEL_ORIGIN" not in assert_step
    assert "steps.assert_build_output.outputs.expected_origin" in summary
    assert 'FRONTEND_URL="${EXPECTED_ORIGIN' in summary


def _deploy_steps() -> tuple[dict, dict, dict]:
    workflow = yaml.safe_load(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    deploy = workflow["jobs"]["deploy"]
    steps = {step.get("id"): step for step in deploy["steps"]}
    summary = next(step for step in deploy["steps"] if step["name"] == "Summary (deploy)")
    return steps["deploy-build"], steps["assert_build_output"], summary


def _prepare_work(
    tmp_path: Path, vercel_env: str | None, *, ignore_site_url: bool = False
) -> tuple[Path, dict[str, str]]:
    """Create a workspace with the repo scripts and a fake `vercel` build."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "scripts").symlink_to(REPO_ROOT / "scripts", target_is_directory=True)
    (work / ".vercel").mkdir()
    if vercel_env is not None:
        (work / ".vercel" / ".env.production.local").write_text(vercel_env, encoding="utf-8")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_vercel = fake_bin / "vercel"
    fake_vercel.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'origin="${SITE_URL:-https://tech-cheat-sheets-and-notes.vercel.app/}"\n'
        'if [ "${FAKE_VERCEL_IGNORE_SITE_URL:-false}" = "true" ]; then\n'
        "  origin='https://tech-cheat-sheets-and-notes.vercel.app/'\n"
        "fi\n"
        "mkdir -p .vercel/output/static\n"
        'printf \'<!doctype html><link rel="canonical" href="%s">\\n\' "$origin" '
        "> .vercel/output/static/index.html\n"
        "printf '<urlset><url><loc>%s</loc></url><url><loc>%sdocs/</loc></url></urlset>\\n' "
        '"$origin" "$origin" > .vercel/output/static/sitemap.xml\n'
        'printf "%s\\n" "$origin" > "$FAKE_VERCEL_LOG"\n',
        encoding="utf-8",
    )
    fake_vercel.chmod(0o755)
    env = {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "FAKE_VERCEL_LOG": str(tmp_path / "vercel-origin.txt"),
        "FAKE_VERCEL_IGNORE_SITE_URL": "true" if ignore_site_url else "false",
    }
    return work, env


def _run_step(
    script: str, cwd: Path, env: dict[str, str], outputs: Path
) -> subprocess.CompletedProcess[str]:
    outputs.mkdir(parents=True, exist_ok=True)
    merged = os.environ.copy()
    merged.update({key: str(value) for key, value in env.items()})
    merged["GITHUB_OUTPUT"] = str(outputs / "output")
    merged["GITHUB_ENV"] = str(outputs / "env")
    merged["GITHUB_STEP_SUMMARY"] = str(outputs / "summary")
    return subprocess.run(
        ["bash", "-c", script],
        cwd=cwd,
        env=merged,
        capture_output=True,
        text=True,
        check=False,
    )


def _output_origin(outputs: Path) -> str:
    for line in (outputs / "output").read_text(encoding="utf-8").splitlines():
        if line.startswith("expected_origin="):
            return line.split("=", 1)[1]
    raise AssertionError("expected_origin was not written to GITHUB_OUTPUT")


def _build_script(step: dict) -> str:
    return step["run"].replace("${{ secrets.VERCEL_TOKEN }}", "fake-token")


def test_script_default_origin_matches_mkdocs_yml():
    """The fallback defaults in the helpers must track mkdocs.yml's default."""
    mkdocs = (REPO_ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    match = re.search(r'^site_url: !ENV \[SITE_URL, "([^"]*)"\]$', mkdocs, re.MULTILINE)
    assert match, "mkdocs.yml has no parseable site_url default"
    default = match.group(1)

    resolve_script = RESOLVE.read_text(encoding="utf-8")
    assert_script = ASSERT.read_text(encoding="utf-8")
    assert f'DEFAULT_ORIGIN="{default}"' in resolve_script
    assert f'DEFAULT_ORIGIN="{default}"' in assert_script


def test_deploy_workflow_uses_vercel_env_fallback_and_asserts_it(tmp_path: Path):
    build_step, assert_step, summary_step = _deploy_steps()
    work, env = _prepare_work(tmp_path, f"SITE_URL={PREVIEW_ORIGIN}\n")
    build_outputs = tmp_path / "build-output"

    built = _run_step(_build_script(build_step), work, {**env, "SITE_URL": ""}, build_outputs)
    assert built.returncode == 0, built.stdout + built.stderr
    expected = _output_origin(build_outputs)
    assert expected == PREVIEW_ORIGIN
    assert (tmp_path / "vercel-origin.txt").read_text(encoding="utf-8").strip() == PREVIEW_ORIGIN

    asserted = _run_step(
        assert_step["run"], work, {**env, "EXPECTED_ORIGIN": expected}, tmp_path / "assert-output"
    )
    assert asserted.returncode == 0, asserted.stdout + asserted.stderr

    summary_outputs = tmp_path / "summary-output"
    summarized = _run_step(
        summary_step["run"].replace("${{ needs.version-tag-release.outputs.tag }}", "v1.0.0"),
        work,
        {**env, "EXPECTED_ORIGIN": expected},
        summary_outputs,
    )
    assert summarized.returncode == 0, summarized.stdout + summarized.stderr
    summary = (summary_outputs / "summary").read_text(encoding="utf-8")
    assert PREVIEW_ORIGIN in summary
    assert PROD_ORIGIN not in summary


def test_deploy_workflow_fails_when_build_ignores_resolved_origin(tmp_path: Path):
    build_step, assert_step, _ = _deploy_steps()
    work, env = _prepare_work(tmp_path, f"SITE_URL={PREVIEW_ORIGIN}\n", ignore_site_url=True)
    build_outputs = tmp_path / "build-output"

    built = _run_step(_build_script(build_step), work, {**env, "SITE_URL": ""}, build_outputs)
    assert built.returncode == 0, built.stdout + built.stderr
    expected = _output_origin(build_outputs)
    assert expected == PREVIEW_ORIGIN

    asserted = _run_step(
        assert_step["run"], work, {**env, "EXPECTED_ORIGIN": expected}, tmp_path / "assert-output"
    )
    assert asserted.returncode == 1
    assert "Built canonical URL https://tech-cheat-sheets-and-notes.vercel.app/" in asserted.stderr
    assert f"expected origin {PREVIEW_ORIGIN}" in asserted.stderr


def test_deploy_workflow_fails_before_build_on_invalid_vercel_env(tmp_path: Path):
    build_step, _, _ = _deploy_steps()
    work, env = _prepare_work(tmp_path, f"SITE_URL={INVALID_PREFIX}\n")

    built = _run_step(
        _build_script(build_step), work, {**env, "SITE_URL": ""}, tmp_path / "build-output"
    )

    assert built.returncode == 2
    assert "is invalid" in built.stderr
    assert not (tmp_path / "vercel-origin.txt").exists(), "vercel build must not run"


def test_deploy_workflow_prefers_github_variable_over_vercel_env(tmp_path: Path):
    build_step, assert_step, _ = _deploy_steps()
    work, env = _prepare_work(tmp_path, f"SITE_URL={PREVIEW_ORIGIN}\n")
    build_outputs = tmp_path / "build-output"

    built = _run_step(
        _build_script(build_step), work, {**env, "SITE_URL": PROD_ORIGIN}, build_outputs
    )
    assert built.returncode == 0, built.stdout + built.stderr
    expected = _output_origin(build_outputs)
    assert expected == PROD_ORIGIN
    assert (tmp_path / "vercel-origin.txt").read_text(encoding="utf-8").strip() == PROD_ORIGIN

    asserted = _run_step(
        assert_step["run"], work, {**env, "EXPECTED_ORIGIN": expected}, tmp_path / "assert-output"
    )
    assert asserted.returncode == 0, asserted.stdout + asserted.stderr
