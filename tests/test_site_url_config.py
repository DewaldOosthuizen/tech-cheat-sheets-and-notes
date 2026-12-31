"""Static and build-level contract tests for issue #439.

`SITE_URL` must be the single overridable input for MkDocs' `site_url`: the
repository default stays the production origin, `make docs-build` and the
release jobs validate it through `scripts/validate-site-url.sh` (a non-empty
value must be an absolute http(s) URL with a host and, if present, a port in
the range 0-65535, with no whitespace, control characters, backslash, query
string or fragment; an empty value is unset, and an invalid scheme exits 2
before MkDocs starts), and the recipe captures the command-line value in
`SITE_URL_RAW` with `$(value)` so make does not expand it as make syntax, then
passes the validated value as a command-prefix assignment only (there is
deliberately no `export SITE_URL` statement).

The build-level tests build the real site with `SITE_URL` unset and with the
production origin set explicitly, then compare URL-bearing output. The unset
build exercises the `!ENV` default; the explicit build proves that default
resolves byte-identically to the documented production origin. The preview
build proves overrides replace the production origin instead of leaking it.

These tests pin the two halves of that parity (default resolution and override
replacement) inside the suite.

The release deploy Build Output assertion and its origin resolution live in
`scripts/assert-build-output.sh` and `scripts/resolve-deploy-origin.sh`.
`tests/test_deploy_build_output.py` runs both against built-output and env-file
fixtures (default and preview origins, a missing trailing slash, a wrong origin,
a mixed sitemap, and an invalid Vercel-env value), while this module pins the
workflow wiring that resolves the origin before `vercel build` and asserts the
Build Output before `vercel deploy`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import _env_tag_constructor  # noqa: F401  (registers the !ENV tag)

REPO_ROOT = Path(__file__).resolve().parents[1]

PROD_ORIGIN = "https://tech-cheat-sheets-and-notes.vercel.app/"
PROD_ORIGIN_NO_SLASH = "https://tech-cheat-sheets-and-notes.vercel.app"
PREVIEW_ORIGIN = "https://preview.example.com/team/"
INVALID_PREFIX = "ftp://example.com"
UPLOAD_ARTIFACT_STEP_NAME = "Upload site artifact (audit only — not the deployment payload)"

MK_CONFIG = REPO_ROOT / "mkdocs.yml"
MAKEFILE = REPO_ROOT / "Makefile"
PR_GATE = REPO_ROOT / ".github" / "workflows" / "pr-gate.yml"
RELEASE = REPO_ROOT / ".github" / "workflows" / "release.yml"
VERCEL_JSON = REPO_ROOT / "vercel.json"
SITE_URL_SCRIPT = REPO_ROOT / "scripts" / "validate-site-url.sh"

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
    match = re.search(r"^docs-build:[^\n]*\n((?:\t[^\n]*\n?)+)", recipe, re.MULTILINE)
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


def _resolve_site_url_from_config() -> str:
    """Resolve the `site_url` entry in mkdocs.yml through the `!ENV` tag.

    Only the site_url line is parsed so the unrelated `!!python/name` tag in
    the Markdown extensions does not affect the fixture loader.
    """
    line = next(
        (line for line in _read(MK_CONFIG).splitlines() if line.startswith("site_url:")),
        None,
    )
    assert line is not None, "mkdocs.yml has no site_url entry"
    return yaml.safe_load(line + "\n")["site_url"]


def _fake_docs_venv(tmp_path: Path) -> Path:
    """Create a minimal docs venv whose mkdocs wraps the test interpreter.

    The Makefile normally creates `.venv-docs` and installs
    `requirements-docs.txt` when its sentinel is missing. These tests exercise
    the recipe and validator, not the install, so a pre-seeded venv with a
    wrapper around the already-installed MkDocs avoids a network install in the
    unit suite. The `.installed` sentinel keeps the Makefile from re-running
    the install; the build therefore uses the test interpreter's MkDocs rather
    than the locked toolchain, which is fine for exercising the recipe's
    SITE_URL handling but not for dependency-version coverage.
    """
    venv = tmp_path / "docs-venv"
    bin_dir = venv / "bin"
    bin_dir.mkdir(parents=True)
    mkdocs = bin_dir / "mkdocs"
    mkdocs.write_text(f'#!/usr/bin/env bash\nexec {sys.executable} -m mkdocs "$@"\n')
    mkdocs.chmod(0o755)
    (bin_dir / "activate").touch()

    # Seed the install-complete sentinel and make it newer than the requirements
    # file so make treats the install as done and skips the pip install. Without
    # this every build-running test would pay a network-dependent install.
    installed = venv / ".installed"
    installed.touch()
    requirements = REPO_ROOT / "requirements-docs.txt"
    newest = max(installed.stat().st_mtime, requirements.stat().st_mtime)
    os.utime(installed, (newest + 1, newest + 1))
    return venv


def _run_docs_build(
    tmp_path: Path, *, site_url: str | None, site_dir: Path
) -> subprocess.CompletedProcess[str]:
    """Run the real `make docs-build` recipe against a pre-seeded docs venv."""
    # Seed the venv and its install-complete sentinel so the recipe does not
    # pay for a network pip install per test; the wrapper runs the test
    # interpreter's MkDocs, which is enough to exercise the SITE_URL handling.
    _fake_docs_venv(tmp_path)
    env = os.environ.copy()
    env.pop("SITE_URL", None)
    command = [
        "make",
        "-C",
        str(REPO_ROOT),
        "docs-build",
        f"DOCS_VENV={tmp_path / 'docs-venv'}",
        f"SITE_DIR={site_dir}",
    ]
    if site_url is not None:
        command.append(f"SITE_URL={site_url}")
    return subprocess.run(
        command,
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _make_n_docs_build(tmp_path: Path, venv: Path) -> subprocess.CompletedProcess[str]:
    """Dry-run `make docs-build` against a pre-seeded docs venv."""
    return subprocess.run(
        [
            "make",
            "-n",
            "-C",
            str(REPO_ROOT),
            "docs-build",
            f"DOCS_VENV={venv}",
            f"SITE_DIR={tmp_path / 'site'}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_fake_docs_venv_sentinel_skips_dependency_install(tmp_path: Path):
    """Seeding .installed must skip the locked pip install in the Makefile."""
    venv = _fake_docs_venv(tmp_path)
    result = _make_n_docs_build(tmp_path, venv)

    assert result.returncode == 0, result.stderr
    assert "locked docs dependencies" not in result.stdout
    assert "pip install" not in result.stdout


def test_env_tag_constructor_matches_mkdocs_for_empty_string(monkeypatch):
    """SITE_URL='' resolves to '' like MkDocs, not to the production default."""
    monkeypatch.setenv("SITE_URL", "")
    assert _resolve_site_url_from_config() == ""


def test_env_tag_constructor_uses_default_when_unset(monkeypatch):
    """An unset SITE_URL resolves to the documented production origin."""
    monkeypatch.delenv("SITE_URL", raising=False)
    assert _resolve_site_url_from_config() == PROD_ORIGIN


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


def test_makefile_docs_build_delegates_validation_to_shared_script():
    """The recipe must call the shared validator and unset SITE_URL in the fallback."""
    recipe = _docs_build_recipe()
    makefile = _read(MAKEFILE)

    assert "SITE_URL_RAW" in makefile
    assert "export SITE_URL_RAW" in makefile
    assert "undefine SITE_URL" in makefile
    assert "unexport SITE_URL" in makefile
    assert 'scripts/validate-site-url.sh "$$SITE_URL_RAW"' in recipe, (
        "The recipe must resolve the raw SITE_URL through the shared validator"
    )
    assert not re.search(r"\$\(SITE_URL[^)]*\)", recipe), (
        "The recipe must not interpolate SITE_URL as make syntax; use SITE_URL_RAW"
    )
    assert "unset SITE_URL;" in recipe, (
        "The else branch must unset SITE_URL so an empty value cannot reach MkDocs"
    )
    assert "$(DOCS_VENV_BIN)/mkdocs build --strict" in recipe
    assert "--site-dir" in recipe
    assert not re.search(r"^\s*export\s+SITE_URL\b", recipe, re.MULTILINE), (
        "The recipe must not contain an export SITE_URL statement"
    )

    # The rule itself lives in the script; assert it parses with urllib.parse
    # rather than stripping schemes, so the allowed schemes, host requirement,
    # unset behaviour and exit code are not duplicated in the Makefile or the
    # workflows.
    script = _read(SITE_URL_SCRIPT)
    assert "must start with http:// or https://" in script
    assert "urllib.parse" in script
    assert "urlsplit" in script
    assert "sys.exit(2)" in script
    assert "#${value#http://}" not in script, (
        "The validator must not strip schemes with sequential # substitutions"
    )


def test_makefile_start_uses_locked_docs_venv():
    """`make start` must serve with the same locked MkDocs as `make docs-build`."""
    makefile = _read(MAKEFILE)

    assert re.search(r"^start: docs-venv\b", makefile, re.MULTILINE), (
        "The start target must depend on the locked docs venv, not the dev venv"
    )
    match = re.search(r"^start:[^\n]*\n((?:\t[^\n]*\n?)+)", makefile, re.MULTILINE)
    assert match, "Could not locate the start target recipe in the Makefile"
    recipe = match.group(1)

    assert "$(DOCS_VENV_BIN)/mkdocs serve" in recipe
    assert "$(VENV_BIN)/mkdocs serve" not in recipe, (
        "The start target must not serve with the unpinned dev venv"
    )
    assert "scripts/validate-site-url.sh" in recipe


def test_site_url_validator_accepts_valid_values():
    """Valid URLs include one without a port; a present port is range-checked."""
    for value in (
        "https://example.com",  # no port is valid
        "http://localhost:8000/",
        "https://example.com:65535/a/b/",
        "https://example.com/a/b/",
    ):
        result = subprocess.run(
            ["bash", str(SITE_URL_SCRIPT), value],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == value


def test_site_url_validator_treats_empty_as_unset():
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), ""],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == ""


def test_site_url_validator_rejects_invalid_prefix():
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), INVALID_PREFIX],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert result.stdout == ""
    assert "SITE_URL must start with http:// or https://" in result.stderr


def test_site_url_validator_accepts_uppercase_scheme_and_normalizes_it():
    """The scheme is matched case-insensitively and normalized to lowercase."""
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), "HTTPS://Example.com/Team/"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "https://Example.com/Team/"


@pytest.mark.parametrize(
    "value",
    [
        "http://https://example.com",
        "https://http://example.com",
    ],
)
def test_site_url_validator_rejects_second_scheme_in_authority(value):
    """A second scheme smuggled into the authority is malformed, not a host."""
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), value],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "valid host after http:// or https://" in result.stderr


@pytest.mark.parametrize(
    "value",
    [
        "https://example.com/ ",
        "https://example.com/team/ ",
        " https://example.com",
        "https://example.com\t",
        "https://example.com\n",
    ],
)
def test_site_url_validator_rejects_whitespace_and_control_characters(value):
    """Whitespace/control characters are rejected before the scheme is accepted."""
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), value],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "whitespace or control characters" in result.stderr


@pytest.mark.parametrize(
    "value",
    [
        'https://example.com/a"b/',
        "https://example.com/a&b/",
        "https://example.com/a<b/",
        "https://example.com/a>b/",
    ],
)
def test_site_url_validator_rejects_html_significant_characters(value: str):
    """HTML-significant characters are rejected, not emitted unescaped.

    MkDocs writes the canonical href into a double-quoted attribute and the
    sitemap as XML text without escaping a double quote or the angle brackets,
    so accepting them would publish malformed HTML that the deploy assertion
    would mis-parse (or truncate on the quote). A raw "&" can also start a
    character reference in the canonical, which MkDocs does not escape.
    """
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), value],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "HTML-significant" in result.stderr, result.stderr


@pytest.mark.parametrize(
    "value",
    [
        "https://example.com/a\u00a0b/",  # NO-BREAK SPACE
        "https://example.com/a\u2003b/",  # EM SPACE
        "https://example.com/a\u2028b/",  # LINE SEPARATOR
        "https://example.com/a\u0085b/",  # NEXT LINE (NEL)
    ],
)
@pytest.mark.parametrize("locale", ["C", "C.UTF-8"])
def test_site_url_validator_rejects_unicode_whitespace_regardless_of_locale(
    value: str, locale: str
):
    """The whitespace rule must not depend on the shell's [[:space:]] class.

    That class is locale-dependent and accepts NBSP under LC_ALL=C, which let
    the same SITE_URL validate in one environment and be rejected in another.
    """
    env = os.environ.copy()
    env["LC_ALL"] = locale
    env["LANG"] = locale
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), value],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "whitespace or control characters" in result.stderr


@pytest.mark.parametrize(
    ("value", "expected_reason"),
    [
        ("https://example.com/page?a=1&b=2", "query string or fragment"),
        ("https://example.com/page#frag", "query string or fragment"),
        ("https://example.com/page?a=1&b=2/#frag", "query string or fragment"),
        ("https://example.com:99999999/", "0 and 65535"),
        ("https://example.com:65536/", "0 and 65535"),
        ("https://example.com/path\\with\\backslash", "backslash"),
        ("https://example.com\\foo", "backslash"),
    ],
)
def test_site_url_validator_rejects_query_fragment_port_and_backslash(
    value: str, expected_reason: str
):
    """Query/fragment, out-of-range ports and backslashes are rejected.

    A query or fragment makes MkDocs emit a root <loc> that carries them while
    child URLs do not; browsers normalize a backslash to "/" so accepting it
    would hand MkDocs an origin different from the one emitted. Ports outside
    0-65535 are not usable either.
    """
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), value],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert expected_reason in result.stderr, result.stderr
    assert "SITE_URL" in result.stderr


@pytest.mark.parametrize(
    "value",
    [
        "https://example.com:65535/",
        "https://[::1]:65535/",
        "https://[::1]/",
    ],
)
def test_site_url_validator_accepts_boundary_ports(value: str):
    """A port of exactly 65535 and an IPv6 host without a port are valid."""
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), value],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == value


@pytest.mark.parametrize(
    "value",
    [
        "https://",
        "http://",
        "https:///path",
        "https://?q=1",
        "https://#fragment",
    ],
)
def test_site_url_validator_rejects_missing_host(value):
    """A scheme with an empty authority is not a valid URL."""
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), value],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout == ""
    assert "must include a host" in result.stderr


@pytest.mark.parametrize(
    "value",
    [
        "https://user:pass@example.com/",
        "https://***@evil.com/",
        "https://user@example.com/",
    ],
)
def test_site_url_validator_rejects_userinfo_in_authority(value: str):
    """Credentials in the authority are ambiguous and must not reach MkDocs.

    Without this rejection the validator strips userinfo only to parse the port
    and would still emit a URL containing it, so MkDocs would publish the
    credentials in sitemap.xml and the canonical link.
    """
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), value],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout == "", "A rejected SITE_URL must not be printed"
    assert "userinfo" in result.stderr, result.stderr
    assert "SITE_URL" in result.stderr


def test_site_url_validator_accepts_at_sign_in_path():
    """An '@' in the path is data, not authority userinfo, so it stays valid."""
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT), "https://example.com/@user/"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "https://example.com/@user/"


def test_site_url_validator_reads_environment_without_argument():
    env = os.environ.copy()
    env["SITE_URL"] = INVALID_PREFIX
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 2
    assert "SITE_URL must start with http:// or https://" in result.stderr

    env.pop("SITE_URL")
    result = subprocess.run(
        ["bash", str(SITE_URL_SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == ""


def test_makefile_docs_build_rejects_invalid_prefix_before_build(tmp_path: Path):
    """An invalid scheme exits 2 and never starts a MkDocs build."""
    site_dir = tmp_path / "site"
    result = _run_docs_build(tmp_path, site_url=INVALID_PREFIX, site_dir=site_dir)
    combined = result.stdout + result.stderr

    assert result.returncode == 2, combined
    assert "SITE_URL must start with http:// or https://" in combined
    assert "Building documentation" not in combined
    assert not (site_dir / "sitemap.xml").exists(), (
        "An invalid SITE_URL must not produce build artifacts"
    )


def test_makefile_docs_build_rejects_whitespace_before_build(tmp_path: Path):
    """A trailing space exits 2 before MkDocs starts, matching the validator."""
    site_dir = tmp_path / "site"
    result = _run_docs_build(tmp_path, site_url="https://example.com/ ", site_dir=site_dir)
    combined = result.stdout + result.stderr

    assert result.returncode == 2, combined
    assert "whitespace or control characters" in combined
    assert "Building documentation" not in combined
    assert not (site_dir / "sitemap.xml").exists(), (
        "An invalid SITE_URL must not produce build artifacts"
    )


@pytest.mark.parametrize(
    "site_url",
    [
        'https://example.com/a"b/',
        "https://example.com/a&b/",
        "https://example.com/a\u00a0b/",
    ],
)
def test_makefile_docs_build_rejects_html_significant_characters_before_build(
    tmp_path: Path, site_url: str
):
    """A quote, ampersand or NBSP must exit 2 through the Makefile before MkDocs starts."""
    site_dir = tmp_path / "site"
    result = _run_docs_build(tmp_path, site_url=site_url, site_dir=site_dir)
    combined = result.stdout + result.stderr

    assert result.returncode == 2, combined
    assert "HTML-significant" in combined or "whitespace or control characters" in combined
    assert "Building documentation" not in combined
    assert not (site_dir / "sitemap.xml").exists(), (
        "An invalid SITE_URL must not produce build artifacts"
    )


def test_makefile_docs_build_rejects_userinfo_before_build(tmp_path: Path):
    """A userinfo SITE_URL exits 2 through the Makefile before MkDocs starts."""
    site_dir = tmp_path / "site"
    result = _run_docs_build(
        tmp_path,
        site_url="https://user:pass@example.com/",
        site_dir=site_dir,
    )
    combined = result.stdout + result.stderr

    assert result.returncode == 2, combined
    assert "userinfo" in combined
    assert "Building documentation" not in combined
    assert not (site_dir / "sitemap.xml").exists(), (
        "A userinfo SITE_URL must not produce build artifacts"
    )


def test_makefile_docs_build_preserves_dollar_in_site_url(tmp_path: Path):
    """A $ in SITE_URL must survive make expansion and reach the build."""
    site_dir = tmp_path / "site"
    result = _run_docs_build(
        tmp_path,
        site_url="https://example.com/pricing$year",
        site_dir=site_dir,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    sitemap = (site_dir / "sitemap.xml").read_text(encoding="utf-8")
    assert "pricing$year" in sitemap, "make expanded $year in SITE_URL"
    assert "pricingear" not in sitemap, "make consumed $y as a single-character variable"


def test_makefile_docs_build_does_not_execute_shell_functions_in_site_url(
    tmp_path: Path,
):
    """A $(shell ...) in SITE_URL must be data, not make code executed by the build."""
    sentinel = tmp_path / "sentinel"
    site_dir = tmp_path / "site"
    # Space-free so the value is a valid URL and the validator accepts it; the
    # old recipe's $(SITE_URL) expansion would run the shell function and
    # create the sentinel.
    result = _run_docs_build(
        tmp_path,
        site_url=f"https://example.com/$(shell${{IFS}}touch${{IFS}}{sentinel})",
        site_dir=site_dir,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not sentinel.exists(), "make expanded $(shell ...) inside SITE_URL"


@pytest.mark.parametrize("site_url", [None, ""])
def test_makefile_docs_build_empty_site_url_falls_back_to_production(
    tmp_path: Path, site_url: str | None
):
    """An empty/unset SITE_URL builds the default production site, not an empty sitemap."""
    site_dir = tmp_path / "site"
    result = _run_docs_build(tmp_path, site_url=site_url, site_dir=site_dir)
    assert result.returncode == 0, result.stdout + result.stderr

    sitemap = (site_dir / "sitemap.xml").read_text(encoding="utf-8")
    index = (site_dir / "index.html").read_text(encoding="utf-8")
    assert f"<loc>{PROD_ORIGIN}</loc>" in sitemap
    assert f'<link rel="canonical" href="{PROD_ORIGIN}">' in index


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

    # The job must use one locked toolchain: `make docs-venv` installs the
    # locked requirements-docs.txt and every build goes through the Makefile,
    # so the PR Gate never mixes the system/dev MkDocs with the release build.
    assert "make docs-venv" in workflow
    assert "make docs-build" in workflow
    docs_job = workflow.split("  docs-build:", 1)[1].split("  # 9. Summary job", 1)[0]
    assert "mkdocs build --strict" not in docs_job, (
        "The PR Gate docs job must build through the Makefile, not a standalone mkdocs"
    )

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
    assert "scripts/assert-build-output.sh" in workflow
    assert "scripts/resolve-deploy-origin.sh" in workflow
    assert "::warning::" not in workflow[assert_index:deploy_step_index], (
        "The deploy assertion must fail, not warn, when the origin is wrong"
    )
    assert 'FRONTEND_URL="${EXPECTED_ORIGIN' in workflow
    assert "steps.assert_build_output.outputs.expected_origin" in workflow
    assert not re.search(
        r"^\s*-\s*\*\*Frontend URL:\*\*\s*https://tech-cheat-sheets-and-notes\.vercel\.app\s*$",
        workflow,
        re.MULTILINE,
    ), "The deploy summary must not hardcode the production origin"


def _workflow_steps(workflow: dict) -> list[dict]:
    """Return every step of every job in a parsed workflow."""
    steps: list[dict] = []
    for job in workflow["jobs"].values():
        steps.extend(job.get("steps", []))
    return steps


def _release_build_job_step() -> dict:
    """Return the release build job's MkDocs build step."""
    workflow = yaml.safe_load(_read(RELEASE))
    job = workflow["jobs"]["build"]
    return next(step for step in job["steps"] if step.get("name") == "Build MkDocs site (strict)")


def _run_release_build_step(
    tmp_path: Path, site_url: str | None
) -> subprocess.CompletedProcess[str]:
    """Run the release build-job step with a stubbed mkdocs.

    The stub records whether SITE_URL reached it and writes a sitemap and a
    canonical link using that origin, so the step's resolved value can be
    checked with scripts/assert-build-output.sh.
    """
    work = tmp_path / "work"
    work.mkdir()
    (work / "scripts").symlink_to(REPO_ROOT / "scripts", target_is_directory=True)

    origin_file = tmp_path / "mkdocs-origin.txt"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    mkdocs_stub = bin_dir / "mkdocs"
    mkdocs_stub.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'if [ "${SITE_URL+x}" = x ]; then\n'
        '  origin="$SITE_URL"\n'
        "else\n"
        '  origin="https://tech-cheat-sheets-and-notes.vercel.app/"\n'
        "fi\n"
        'printf "%s" "$origin" > "$MKDOCS_ORIGIN_FILE"\n'
        "mkdir -p site\n"
        "printf '<urlset><url><loc>%s</loc></url></urlset>\\n' \"$origin\" > site/sitemap.xml\n"
        'printf \'<link rel="canonical" href="%s">\\n\' "$origin" > site/index.html\n',
        encoding="utf-8",
    )
    mkdocs_stub.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env["MKDOCS_ORIGIN_FILE"] = str(origin_file)
    if site_url is None:
        env.pop("SITE_URL", None)
    else:
        env["SITE_URL"] = site_url
    return subprocess.run(
        ["bash", "-c", _release_build_job_step()["run"]],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_build_origin(tmp_path: Path, expected: str) -> subprocess.CompletedProcess[str]:
    """Run the Build Output assertion against the stubbed release build."""
    return subprocess.run(
        [
            "bash",
            str(REPO_ROOT / "scripts" / "assert-build-output.sh"),
            "--expected",
            expected,
            "--sitemap",
            str(tmp_path / "work" / "site" / "sitemap.xml"),
            "--index",
            str(tmp_path / "work" / "site" / "index.html"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("site_url", [None, ""])
def test_release_build_job_step_builds_with_default_when_site_url_is_empty(
    tmp_path: Path, site_url: str | None
):
    """The release build job must build the production origin when SITE_URL is empty/unset."""
    result = _run_release_build_step(tmp_path, site_url)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "mkdocs-origin.txt").read_text(encoding="utf-8") == PROD_ORIGIN
    asserted = _assert_build_origin(tmp_path, PROD_ORIGIN)
    assert asserted.returncode == 0, asserted.stderr


def test_release_build_job_step_builds_with_preview_override(tmp_path: Path):
    """The release build job must forward a valid SITE_URL and build that origin."""
    result = _run_release_build_step(tmp_path, PREVIEW_ORIGIN)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "mkdocs-origin.txt").read_text(encoding="utf-8") == PREVIEW_ORIGIN
    asserted = _assert_build_origin(tmp_path, PREVIEW_ORIGIN)
    assert asserted.returncode == 0, asserted.stderr
    leaked = _assert_build_origin(tmp_path, PROD_ORIGIN)
    assert leaked.returncode == 1, "The preview build must not use the production origin"


def test_release_build_job_step_rejects_invalid_site_url_before_build(tmp_path: Path):
    """The release build job must reject an invalid SITE_URL without building."""
    result = _run_release_build_step(tmp_path, INVALID_PREFIX)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "must start with http:// or https://" in result.stderr
    assert not (tmp_path / "mkdocs-origin.txt").exists(), "mkdocs must not be invoked"
    assert not (tmp_path / "work" / "site" / "sitemap.xml").exists(), (
        "An invalid SITE_URL must not produce build artifacts"
    )


def test_release_upload_step_is_audit_only():
    """The build job's site artifact must be labelled audit-only and not downloaded."""
    workflow = yaml.safe_load(_read(RELEASE))
    steps = _workflow_steps(workflow)

    upload_step = next(
        (step for step in steps if step.get("name") == UPLOAD_ARTIFACT_STEP_NAME),
        None,
    )
    assert upload_step is not None, (
        "Missing release step: Upload site artifact (audit only — not the deployment payload)"
    )
    assert upload_step["uses"].startswith("actions/upload-artifact@")
    assert upload_step["with"]["name"] == "site"

    # The audit-only property must be structural: no job may download the site
    # artifact or pass it to actions/download-artifact. A comment is not enough,
    # so a future download step fails this test instead of slipping through.
    download_steps = [
        step for step in steps if "actions/download-artifact" in str(step.get("uses", ""))
    ]
    assert download_steps == [], (
        f"The site artifact is audit-only: no job may download it, found {download_steps}"
    )

    referenced_artifacts = [
        step for step in steps if step.get("with", {}).get("artifact") == "site"
    ]
    assert referenced_artifacts == [], (
        f"No step may download the site artifact by name, found {referenced_artifacts}"
    )

    upload_index = _read(RELEASE).index(f"- name: {UPLOAD_ARTIFACT_STEP_NAME}")
    deploy_build_index = _read(RELEASE).index("- name: Build Project Artifacts")
    assert upload_index < deploy_build_index, (
        "The audit-only upload belongs in the build job before the deploy job"
    )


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
    return json.loads(vercel_json)["buildCommand"]


def _vercel_build_command() -> str:
    """Return the vercel.json buildCommand string."""
    return json_build_command(_read(VERCEL_JSON))


def _run_vercel_build_command(
    tmp_path: Path, *, site_url: str | None
) -> subprocess.CompletedProcess[str]:
    """Run the shipped Vercel build command with stubbed python/mkdocs.

    The stubs record what SITE_URL MkDocs actually received and let the test
    exercise the exact buildCommand without installing dependencies or
    building the full site.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    env_file = tmp_path / "mkdocs-env.txt"

    python_stub = bin_dir / "python"
    python_stub.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then exit 0; fi\n'
        'exec "$REAL_PYTHON" "$@"\n',
        encoding="utf-8",
    )
    python_stub.chmod(0o755)

    mkdocs_stub = bin_dir / "mkdocs"
    mkdocs_stub.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "${SITE_URL+x}" = x ] && [ -z "$SITE_URL" ]; then\n'
        '  echo "empty SITE_URL reached mkdocs" >&2\n'
        "  exit 1\n"
        "fi\n"
        'if [ "${SITE_URL+x}" = x ]; then\n'
        '  printf "SET:%s" "$SITE_URL" > "$MKDOCS_ENV_FILE"\n'
        "else\n"
        '  printf "UNSET" > "$MKDOCS_ENV_FILE"\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    mkdocs_stub.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    env["REAL_PYTHON"] = sys.executable
    env["MKDOCS_ENV_FILE"] = str(env_file)
    if site_url is None:
        env.pop("SITE_URL", None)
    else:
        env["SITE_URL"] = site_url
    return subprocess.run(
        ["bash", "-c", _vercel_build_command()],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_vercel_build_command_empty_site_url_is_unset_before_mkdocs(tmp_path: Path):
    """The shipped build command must not hand an empty SITE_URL to MkDocs."""
    result = _run_vercel_build_command(tmp_path, site_url="")

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "mkdocs-env.txt").read_text(encoding="utf-8") == "UNSET"
    assert "empty SITE_URL reached mkdocs" not in result.stderr


def test_vercel_build_command_valid_override_passes_through(tmp_path: Path):
    """The shipped build command forwards a valid override unchanged."""
    result = _run_vercel_build_command(tmp_path, site_url=PREVIEW_ORIGIN)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "mkdocs-env.txt").read_text(encoding="utf-8") == (f"SET:{PREVIEW_ORIGIN}")


def test_vercel_build_command_rejects_invalid_prefix(tmp_path: Path):
    """The shipped build command exits 2 before MkDocs for an invalid scheme."""
    result = _run_vercel_build_command(tmp_path, site_url=INVALID_PREFIX)

    assert result.returncode == 2, result.stdout + result.stderr
    assert "SITE_URL must start with http:// or https://" in result.stderr
    assert not (tmp_path / "mkdocs-env.txt").exists(), "An invalid SITE_URL must not reach mkdocs"


def test_vercel_build_command_rejects_userinfo(tmp_path: Path):
    """The shipped build command rejects credentials before MkDocs sees them."""
    result = _run_vercel_build_command(tmp_path, site_url="https://user:pass@example.com/")

    assert result.returncode == 2, result.stdout + result.stderr
    assert "userinfo" in result.stdout + result.stderr
    assert not (tmp_path / "mkdocs-env.txt").exists(), "An invalid SITE_URL must not reach mkdocs"


def test_default_build_matches_explicit_production_build(tmp_path: Path):
    """AC-2: the unset default must produce the same URL-bearing output as the
    explicit production origin. This test pins the config-resolution half of
    that parity inside the suite."""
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
