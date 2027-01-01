"""Regression tests for the docs venv install sentinel.

`make docs-venv` must not treat a partially installed venv as complete. The
sentinel is created only after both pip installs succeed, so a failed install
is retried on the next invocation instead of being skipped via bin/activate.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MAKEFILE = REPO_ROOT / "Makefile"
REQUIREMENTS = REPO_ROOT / "requirements-docs.txt"

FAKE_PYTHON = """#!/usr/bin/env bash
set -euo pipefail
dir="${@: -1}"
mkdir -p "$dir/bin"
if [ ! -f "$dir/bin/activate" ]; then
  touch "$dir/bin/activate"
fi
if [ ! -f "$dir/bin/pip" ]; then
  cat > "$dir/bin/pip" <<'PIP'
#!/usr/bin/env bash
count_file="$(dirname "$0")/.pip-count"
calls_file="$(dirname "$0")/.pip-calls"
printf '%s\n' "$*" >> "$calls_file"
count=0
if [ -f "$count_file" ]; then
  count="$(cat "$count_file")"
fi
# `pip install --upgrade pip` is a prerequisite of every make invocation and
# must not be the simulated failure, so it exits without being counted.
if [ "$1" = "install" ] && [ "$2" = "--upgrade" ] && [ "$3" = "pip" ]; then
  exit 0
fi
# The requirements install is the step under test: fail only on the first one
# so the retry exercises the real recovery path.
if [ "$1" = "install" ] && [ "$2" = "-r" ] && [ "$3" = "requirements-docs.txt" ]; then
  count=$((count + 1))
  printf '%s' "$count" > "$count_file"
  if [ "$count" -eq 1 ]; then
    echo "simulated pip install failure" >&2
    exit 1
  fi
fi
exit 0
PIP
  chmod +x "$dir/bin/pip"
fi
"""


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _docs_venv_target() -> str:
    match = re.search(r"^docs-venv:[^\n]*\n", _read(MAKEFILE), re.MULTILINE)
    assert match, "Could not locate the docs-venv target"
    return match.group(0)


def _sentinel_recipe() -> str:
    match = re.search(
        r"^\$\(DOCS_VENV\)/\.installed:[^\n]*\n((?:\t[^\n]*\n?)+)",
        _read(MAKEFILE),
        re.MULTILINE,
    )
    assert match, "Could not locate the $(DOCS_VENV)/.installed recipe"
    return match.group(1)


def test_docs_venv_depends_on_install_sentinel_not_activate():
    target = _docs_venv_target()

    assert "$(DOCS_VENV)/.installed" in target
    assert "$(DOCS_VENV_BIN)/activate" not in target


def test_docs_venv_sentinel_is_touched_after_the_pip_install():
    recipe = _sentinel_recipe()
    install_line = '"$(DOCS_VENV_BIN)/pip" install -r requirements-docs.txt --quiet'

    assert install_line in recipe
    assert recipe.rstrip().endswith("@touch $@")
    assert recipe.index(install_line) < recipe.index("@touch $@")


def test_docs_venv_retries_after_failed_pip_install(tmp_path: Path):
    fake_python = tmp_path / "fake-python"
    fake_python.write_text(FAKE_PYTHON, encoding="utf-8")
    fake_python.chmod(0o755)

    docs_venv = tmp_path / "docs-venv"
    bin_dir = docs_venv / "bin"
    bin_dir.mkdir(parents=True)
    activate = bin_dir / "activate"
    activate.touch()

    # Reproduce the old partial-venv state: bin/activate exists and is newer
    # than requirements-docs.txt, so the old activate-based target would be
    # considered up to date and the failed install would be skipped.
    later = time.time() + 3600
    os.utime(activate, (later, later))
    assert activate.stat().st_mtime > REQUIREMENTS.stat().st_mtime

    env = os.environ.copy()
    env["PYTHON"] = str(fake_python)

    first = subprocess.run(
        ["make", "-C", str(REPO_ROOT), "docs-venv", f"DOCS_VENV={docs_venv}"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    combined = first.stdout + first.stderr
    assert first.returncode != 0, combined
    assert "simulated pip install failure" in combined
    assert (docs_venv / "bin" / ".pip-calls").read_text(encoding="utf-8").splitlines()[:2] == [
        "install --upgrade pip --quiet",
        "install -r requirements-docs.txt --quiet",
    ], (
        "The simulated failure must be the requirements install, after the "
        "upgrade-pip prerequisite, not the prerequisite itself"
    )
    assert not (docs_venv / ".installed").exists(), (
        "A failed pip install must not create the install-complete sentinel"
    )

    second = subprocess.run(
        ["make", "-C", str(REPO_ROOT), "docs-venv", f"DOCS_VENV={docs_venv}"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert (docs_venv / ".installed").exists()

    third = subprocess.run(
        ["make", "-C", str(REPO_ROOT), "docs-venv", f"DOCS_VENV={docs_venv}"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert third.returncode == 0, third.stdout + third.stderr
    assert "locked docs dependencies" not in third.stdout, (
        "A completed install must not be reinstalled on the next docs-venv run"
    )
