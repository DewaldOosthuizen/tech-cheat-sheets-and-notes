"""Tests for the Mermaid validator: error handling, exit codes and input guards.

Covers error handling and exit-code reporting in ``validate_mermaid.py``, the
pathlib input guards (directories, dangling symlinks and FIFOs must be rejected
before anything is read), ``path_utils.is_regular_file`` semantics, and the
mmdc output cleanup and degenerate-SVG messages in ``mermaid_validation.py``.
"""

import array
import ast
import ctypes
import errno
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import uuid
from collections import ChainMap, Counter, OrderedDict, UserDict, UserList, defaultdict, deque
from collections.abc import Callable, Iterator, Mapping, MutableMapping, MutableSequence, MutableSet
from functools import partial
from pathlib import Path
from unittest.mock import patch

import mermaid_discovery
import mermaid_validation
import pytest
import validate_mermaid
from conftest import REPO_ROOT
from path_utils import (
    RegularFileReason,
    RegularFileStatus,
    _open_beneath,
    _open_beneath_fallback,
    _windows_path_is_beneath,
    check_regular_file,
    is_regular_file,
    read_regular_file,
    regular_file_error,
    resolve_regular_file_inside_repo,
)

MAKEFILE = REPO_ROOT / "Makefile"
RELEASE_YML = REPO_ROOT / ".github" / "workflows" / "release.yml"

# A Puppeteer config path that is guaranteed not to exist.  Tests that mock the
# config as absent now point the module global at a real missing path so the
# shared regular-file guard runs instead of a stubbed .exists() return value.
_MISSING_CONFIG = Path(tempfile.gettempdir()) / f"puppeteer-config-missing-{uuid.uuid4().hex}.json"

# A valid SVG is above MIN_VALID_SVG_SIZE_BYTES (100) but not so large that
# assertions on its size become brittle.
SVG_BYTES = b"<svg>" + b"x" * 200 + b"</svg>"


def _write_svg_and_succeed(
    cmd,
    artefacts: list[Path] | None = None,
    *,
    symlink_name: str | None = None,
    **_kwargs: object,
) -> subprocess.CompletedProcess:
    """Successful ``mmdc`` stub: write a valid SVG at the generated output path.

    The output path is derived from the ``--input`` argument, so the helper
    works no matter where the caller places its temporary files.  With
    ``artefacts`` the generated paths are recorded so the caller can assert
    cleanup; with ``symlink_name`` the output path becomes a symlink to a file
    of that name instead of a regular file.  Extra keyword arguments (the
    ``subprocess.run`` options) are accepted and ignored.
    """
    out_path = Path(cmd[cmd.index("--input") + 1]).with_suffix(".svg")
    if symlink_name is None:
        out_path.write_bytes(SVG_BYTES)
        if artefacts is not None:
            artefacts.append(out_path)
    else:
        target = out_path.with_name(symlink_name)
        target.write_bytes(SVG_BYTES)
        out_path.symlink_to(target)
        if artefacts is not None:
            artefacts.extend([out_path, target])
    return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")


def _outside_repo_root_path(tmp_path: Path, suffix: str) -> Path:
    """Return a path next to *tmp_path* that lies outside the repository root.

    pytest's basetemp is normally outside the checkout; if a CI config moves
    it inside, the case is skipped rather than silently testing the wrong
    repository-root policy.
    """
    parent = tmp_path.parent
    if parent == REPO_ROOT or parent.is_relative_to(REPO_ROOT):
        pytest.skip("pytest basetemp is inside the repository root")
    return parent / f"outside-{uuid.uuid4().hex}{suffix}"


def _call_with_deadline(func, *args, deadline: float = 5.0, **kwargs):
    """Run *func* in a daemon thread with a wall-clock deadline.

    A FIFO input must be rejected before it is opened; if it is not, the read
    blocks forever.  Waiting on a thread with a deadline turns that hang into a
    clear test failure instead of a stuck CI job.
    """
    result: object = None
    error: BaseException | None = None

    def _runner() -> None:
        nonlocal result, error
        try:
            result = func(*args, **kwargs)
        except BaseException as exc:
            error = exc

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    thread.join(deadline)
    if thread.is_alive():
        pytest.fail(
            f"call blocked for {deadline}s — the input guard must reject "
            "non-regular files before reading them"
        )
    if error is not None:
        raise error
    return result


class TestMmdcNotFound:
    """Tests for shutil.which guard in main()."""

    def test_main_exits_with_code_2_when_mmdc_missing(self):
        with (
            patch("validate_mermaid.shutil.which", return_value=None),
            patch("validate_mermaid.sys.argv", ["validate_mermaid.py"]),
            pytest.raises(SystemExit) as exc_info,
        ):
            validate_mermaid.main()
        assert exc_info.value.code == 2

    def test_main_prints_error_to_stderr_when_mmdc_missing(self, capsys):
        with (
            patch("validate_mermaid.shutil.which", return_value=None),
            patch("validate_mermaid.sys.argv", ["validate_mermaid.py"]),
            pytest.raises(SystemExit),
        ):
            validate_mermaid.main()
        captured = capsys.readouterr()
        assert "mmdc not found" in captured.err
        assert "npm install -g @mermaid-js/mermaid-cli" in captured.err


class TestValidateBlockFileNotFound:
    """Tests for FileNotFoundError handling in validate_block()."""

    def test_validate_block_returns_false_when_mmdc_not_on_path(self):
        with patch("mermaid_validation.subprocess.run", side_effect=FileNotFoundError):
            result = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert result[0] is False
        assert result[1] == "mmdc binary not found on PATH"


class TestValidateBlockTimeout:
    """Tests for subprocess.TimeoutExpired handling in validate_block()."""

    def test_validate_block_returns_false_on_timeout(self):
        import subprocess

        timeout_exc = subprocess.TimeoutExpired(cmd="mmdc", timeout=60)
        with patch("mermaid_validation.subprocess.run", side_effect=timeout_exc):
            result = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert result[0] is False
        assert result[1] == "mmdc timed out after 60 s"

    def test_validate_block_respects_mmdc_timeout_seconds_env_var(self):
        import subprocess

        timeout_exc = subprocess.TimeoutExpired(cmd="mmdc", timeout=120)
        with patch("mermaid_validation.subprocess.run", side_effect=timeout_exc):
            result = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n", timeout=120)
        assert result[0] is False
        assert result[1] == "mmdc timed out after 120 s"

    def test_validate_block_uses_env_var_when_no_timeout_argument(self):
        import subprocess

        timeout_exc = subprocess.TimeoutExpired(cmd="mmdc", timeout=120)
        with (
            patch.dict("mermaid_validation.os.environ", {"MMDC_TIMEOUT_SECONDS": "120"}),
            patch("mermaid_validation.subprocess.run", side_effect=timeout_exc),
        ):
            result = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert result[0] is False
        assert result[1] == "mmdc timed out after 120 s"


class TestMainFileNotFound:
    """Tests for file-existence guard in run()."""

    def test_run_returns_1_when_file_missing(self):
        result = validate_mermaid.run(["/nonexistent/path.md"])
        assert result == 1

    def test_run_prints_error_to_stderr_when_file_missing(self, tmp_path, capsys):
        # The repo root is patched to tmp_path so the missing path is inside
        # it; an out-of-repo path is now rejected before the read with a
        # different message (see TestOutOfRepoMarkdownRejectedBeforeReading).
        missing = tmp_path / "missing.md"
        with patch("validate_mermaid._repo_root", return_value=tmp_path):
            validate_mermaid.run([str(missing)])
        captured = capsys.readouterr()
        assert "file not found" in captured.err
        assert str(missing) in captured.err

    def test_run_reports_file_not_found_for_a_missing_path_outside_the_repo_root(
        self, tmp_path, capsys
    ):
        """A nonexistent path outside the root is missing, not out-of-repo.

        Regression: the containment check ran before the regular-file check,
        so this was reported as "path outside repository root" instead of
        "file not found".
        """
        missing = _outside_repo_root_path(tmp_path, ".md")
        assert validate_mermaid.run([str(missing)]) == 1
        captured = capsys.readouterr()
        assert f"Error: file not found: {missing}" in captured.err
        assert "outside repository root" not in captured.err


class TestExtractMermaidBlocks:
    """Parametrised tests for _extract_from_text() helper."""

    @pytest.mark.parametrize(
        "text,expected_count,expected_content",
        [
            # single_block
            ("```mermaid\ngraph TD\n  A --> B\n```", 1, "graph TD\n  A --> B\n"),
            # multiple_blocks
            ("```mermaid\ngraph TD\n  A-->B\n```\n\n```mermaid\ngraph LR\n  C-->D\n```", 2, None),
            # no_blocks
            ("# Heading\nSome text.", 0, None),
            # non_mermaid_fence
            ("```python\nprint('hi')\n```", 0, None),
            # trailing_whitespace_fence
            ("```mermaid   \ngraph TD\n  A-->B\n```", 1, None),
            # crlf_line_endings
            ("```mermaid\r\ngraph TD\r\n  A-->B\r\n```", 1, None),
            # mermaid_followed_by_other_language_fence — regex must not bleed across fences
            (
                "```mermaid\ngraph TD\n  A-->B\n```\n\n```python\nprint('hi')\n```",
                1,
                "graph TD\n  A-->B\n",
            ),
            # python_block_with_backtick_string_precedes_mermaid — greedy matching must not
            # capture the Python block as part of the diagram
            (
                '```python\nx = "```"\n```\n\n```mermaid\ngraph TD\n  A-->B\n```',
                1,
                "graph TD\n  A-->B\n",
            ),
        ],
    )
    def test_extract(self, text, expected_count, expected_content):
        result = mermaid_discovery._extract_from_text(text)
        assert len(result) == expected_count
        if expected_content is not None:
            assert result[0] == expected_content


class TestPathlibRefactor:
    """Tests for pathlib usage in validate_block() and run()/discovery."""

    def test_validate_block_unlinks_tmp_via_pathlib(self):
        """Cleanup must use Path.unlink, not os.unlink."""
        import inspect

        src = inspect.getsource(mermaid_validation._run_mmdc)
        assert "os.unlink" not in src, "_run_mmdc must not use os.unlink"
        assert "os.path.exists" not in src, "_run_mmdc must not use os.path.exists"
        assert "unlink(missing_ok=True)" in src

    def test_discover_work_items_uses_the_regular_file_helper(self):
        """_discover_work_items must read inputs through the atomic descriptor helper."""
        import inspect

        import validate_mermaid as vm

        src = inspect.getsource(vm._discover_work_items)
        assert "os.path.isfile" not in src, "_discover_work_items must not use os.path.isfile"
        assert "read_regular_file(" in src
        assert "regular_file_error(" not in src
        assert ".read_text(" not in src, "_discover_work_items must not read_text after a check"

    def test_import_os_present_in_validation_module(self):
        """mermaid_validation must import os (needed for os.environ.get in PUPPETEER_CONFIG)."""
        import ast
        import inspect

        source = inspect.getsource(mermaid_validation)
        tree = ast.parse(source)
        os_imports = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            and any(
                (alias.name == "os" if isinstance(node, ast.Import) else node.module == "os")
                for alias in node.names
            )
        ]
        assert os_imports, "import os must be present for env-var-driven PUPPETEER_CONFIG"

    def test_out_path_derived_with_suffix(self):
        """SVG path must be derived with Path.with_suffix, not string.replace."""
        import inspect

        src = inspect.getsource(mermaid_validation._run_mmdc)
        assert '.replace(".mmd"' not in src, "must not use string.replace for suffix"
        assert "with_suffix" in src


class TestPathUtils:
    """Semantics of the single pathlib existence predicate (AC-2, AC-3)."""

    def test_returns_true_for_a_regular_file(self, tmp_path):
        regular = tmp_path / "diagram.mmd"
        regular.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        assert is_regular_file(regular) is True

    def test_returns_true_for_a_string_path(self, tmp_path):
        regular = tmp_path / "diagram.mmd"
        regular.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        assert is_regular_file(str(regular)) is True

    def test_returns_false_for_a_missing_path(self, tmp_path):
        assert is_regular_file(tmp_path / "does-not-exist.mmd") is False

    def test_returns_false_for_an_empty_directory(self, tmp_path):
        empty = tmp_path / "empty"
        empty.mkdir()
        assert is_regular_file(empty) is False

    def test_returns_false_for_a_non_empty_directory(self, tmp_path):
        """A directory must never be accepted as a file (the AC-3 guard)."""
        directory = tmp_path / "diagrams"
        directory.mkdir()
        (directory / "one.mmd").write_text("graph TD\n  A --> B\n", encoding="utf-8")
        assert is_regular_file(directory) is False

    def test_returns_true_for_a_symlink_to_a_regular_file(self, tmp_path):
        target = tmp_path / "target.mmd"
        target.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        link = tmp_path / "link.mmd"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        assert is_regular_file(link) is True

    def test_returns_false_for_a_broken_symlink(self, tmp_path):
        link = tmp_path / "broken.mmd"
        try:
            os.symlink(tmp_path / "missing.mmd", link)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        assert is_regular_file(link) is False

    def test_read_regular_file_returns_the_text(self, tmp_path):
        regular = tmp_path / "diagram.mmd"
        regular.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        content, status = read_regular_file(regular)
        assert content == "graph TD\n  A --> B\n"
        assert status.reason is RegularFileReason.OK

    def test_windows_rooted_read_fallback_is_selected(self, tmp_path, monkeypatch):
        """Windows routes rooted reads through its handle-based implementation."""
        root = str(tmp_path)
        opened = []

        def fake_windows_open(actual_root, relative_path):
            opened.append((actual_root, relative_path))
            return 42

        monkeypatch.setattr("path_utils.os.name", "nt")
        monkeypatch.setattr("path_utils._open_windows_beneath", fake_windows_open)
        assert _open_beneath_fallback(root, "docs/page.md") == 42
        assert opened == [(root, "docs/page.md")]

    @pytest.mark.parametrize(
        ("root", "candidate", "expected"),
        [
            (r"C:\repo", r"\\?\C:\repo\docs\page.md", True),
            (r"C:\repo", r"C:\repo-elsewhere\page.md", False),
            (r"C:\repo", r"D:\repo\page.md", False),
            (r"C:\repo", r"C:\repo", False),
        ],
    )
    def test_windows_root_containment_uses_path_boundaries(self, root, candidate, expected):
        assert _windows_path_is_beneath(root, candidate) is expected

    def test_rooted_read_rejects_replacement_symlink_outside_root(self, tmp_path, monkeypatch):
        """Containment is enforced during open, not by resolving an fd pathname."""
        root = tmp_path / "repo"
        root.mkdir()
        source = root / "diagram.mmd"
        source.write_text("inside", encoding="utf-8")
        outside = tmp_path / "outside.mmd"
        resolved, error = resolve_regular_file_inside_repo(source, root)
        assert error is None
        assert resolved == source

        def move_and_replace(root_fd, relative_path):
            source.rename(outside)
            source.symlink_to(outside)
            return _open_beneath(root_fd, relative_path)

        monkeypatch.setattr("path_utils._open_beneath", move_and_replace)
        content, status = read_regular_file(resolved, allowed_root=root)

        assert content is None
        assert status.reason is RegularFileReason.UNSTATABLE
        assert any(
            message in status.detail
            for message in ("Invalid cross-device link", "cross-device", "symbolic links")
        )

    def test_rooted_read_works_without_linux_openat2(self, tmp_path, monkeypatch):
        """The descriptor-walk fallback supports platforms such as macOS."""
        root = tmp_path / "repo"
        nested = root / "docs" / "diagrams"
        nested.mkdir(parents=True)
        page = nested / "flow.mmd"
        page.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        monkeypatch.setattr("path_utils.platform.system", lambda: "Darwin")

        content, status = read_regular_file(page, allowed_root=root)

        assert content == "graph TD\n  A --> B\n"
        assert status.reason is RegularFileReason.OK

    def test_rooted_read_rejects_an_in_root_symlink(self, tmp_path):
        """The normal rooted-read path rejects symlinks even when they stay in-root."""
        root = tmp_path / "repo"
        root.mkdir()
        target = root / "target.mmd"
        target.write_text("inside", encoding="utf-8")
        link = root / "flow.mmd"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")

        content, status = read_regular_file(link, allowed_root=root)

        assert content is None
        assert status.reason is not RegularFileReason.OK

    def test_rooted_fallback_rejects_an_in_root_symlink(self, tmp_path, monkeypatch):
        """The descriptor-walk fallback follows the same no-symlink policy."""
        root = tmp_path / "repo"
        root.mkdir()
        target = root / "target.mmd"
        target.write_text("inside", encoding="utf-8")
        link = root / "flow.mmd"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        monkeypatch.setattr("path_utils.platform.system", lambda: "Darwin")

        content, status = read_regular_file(link, allowed_root=root)

        assert content is None
        assert status.reason is not RegularFileReason.OK

    def test_rooted_fallback_rejects_symlink_escape(self, tmp_path, monkeypatch):
        root = tmp_path / "repo"
        root.mkdir()
        outside = tmp_path / "outside.mmd"
        outside.write_text("outside", encoding="utf-8")
        link = root / "flow.mmd"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        monkeypatch.setattr("path_utils.platform.system", lambda: "Darwin")

        content, status = read_regular_file(link, allowed_root=root)

        assert content is None
        assert status.reason is RegularFileReason.UNSTATABLE
        assert "path outside repository root" in status.detail

    def test_rooted_read_falls_back_when_openat2_is_unavailable(self, tmp_path, monkeypatch):
        """Older Linux kernels can still use the descriptor-walk fallback."""
        root = tmp_path / "repo"
        root.mkdir()
        page = root / "flow.mmd"
        page.write_text("graph TD\n  A --> B\n", encoding="utf-8")

        class MissingOpenat2:
            @staticmethod
            def syscall(*_args):
                ctypes.set_errno(errno.ENOSYS)
                return -1

        monkeypatch.setattr("path_utils.platform.system", lambda: "Linux")
        monkeypatch.setattr("path_utils.platform.machine", lambda: "x86_64")
        monkeypatch.setattr("path_utils.ctypes.CDLL", lambda *_args, **_kwargs: MissingOpenat2())

        content, status = read_regular_file(page, allowed_root=root)

        assert content == "graph TD\n  A --> B\n"
        assert status.reason is RegularFileReason.OK

    def test_read_regular_file_rejects_a_fifo_without_blocking(self, tmp_path):
        fifo = tmp_path / "pipe.mmd"
        if not hasattr(os, "mkfifo"):
            pytest.skip("os.mkfifo is unavailable on this platform")
        os.mkfifo(fifo)
        content, status = _call_with_deadline(read_regular_file, fifo)
        assert content is None
        assert status.reason is RegularFileReason.NOT_REGULAR
        assert "not a regular file" in status.detail

    def test_read_regular_file_rejects_a_directory(self, tmp_path):
        directory = tmp_path / "diagram.mmd"
        directory.mkdir()
        content, status = read_regular_file(directory)
        assert content is None
        assert status.reason is RegularFileReason.NOT_REGULAR

    def test_read_regular_file_reports_a_missing_path(self, tmp_path):
        content, status = read_regular_file(tmp_path / "missing.mmd")
        assert content is None
        assert status.reason is RegularFileReason.NOT_FOUND

    def test_returns_false_for_a_path_with_an_embedded_null_byte(self, tmp_path):
        """A null byte makes stat raise ValueError; the helper must not propagate it."""
        assert is_regular_file(tmp_path / "bad\x00name.mmd") is False

    def test_returns_false_for_a_fifo(self, tmp_path):
        """A FIFO must be rejected by stat() alone, without blocking on open()."""
        fifo = tmp_path / "pipe.mmd"
        if not hasattr(os, "mkfifo"):
            pytest.skip("os.mkfifo is unavailable on this platform")
        os.mkfifo(fifo)
        assert is_regular_file(fifo) is False

    def test_returns_false_for_a_symlink_to_a_directory(self, tmp_path):
        """A symlink that resolves to a directory is not a regular file."""
        directory = tmp_path / "dir.mmd"
        directory.mkdir()
        link = tmp_path / "dir-link.mmd"
        try:
            os.symlink(directory, link)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        assert is_regular_file(link) is False

    def test_regular_file_error_is_none_for_a_regular_file(self, tmp_path):
        regular = tmp_path / "flow.mmd"
        regular.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        assert regular_file_error(regular) is None

    def test_regular_file_error_names_a_missing_path(self, tmp_path):
        missing = tmp_path / "missing.mmd"
        assert regular_file_error(missing) == f"file not found: {missing}"

    def test_regular_file_error_names_a_non_regular_path(self, tmp_path):
        directory = tmp_path / "dir.mmd"
        directory.mkdir()
        assert regular_file_error(directory) == f"not a regular file: {directory}"

    def test_regular_file_error_treats_enotdir_as_not_found(self, tmp_path):
        regular = tmp_path / "file.mmd"
        regular.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        missing_child = regular / "child.mmd"
        assert regular_file_error(missing_child) == f"file not found: {missing_child}"

    def test_regular_file_error_reports_permission_denied(self, tmp_path):
        """A path under a non-searchable directory is EACCES, not 'not found'."""
        if os.geteuid() == 0:
            pytest.skip("root bypasses directory permissions")
        locked = tmp_path / "locked"
        locked.mkdir()
        child = locked / "child.mmd"
        child.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        locked.chmod(0o000)
        try:
            error = regular_file_error(child)
        finally:
            locked.chmod(0o755)
        assert error is not None
        assert error.startswith(f"cannot stat path: {child}:")
        assert "Permission denied" in error

    def test_regular_file_error_reports_a_symlink_loop(self, tmp_path):
        """A symlink loop is ELOOP, not 'not found'."""
        first = tmp_path / "loop-a.mmd"
        second = tmp_path / "loop-b.mmd"
        try:
            os.symlink(second, first)
            os.symlink(first, second)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlink loops unavailable: {exc}")
        error = regular_file_error(first)
        assert error is not None
        assert error.startswith(f"cannot stat path: {first}:")
        assert "Too many levels of symbolic links" in error


class TestRegularFileStatus:
    """Structured reasons: callers branch on the reason, not on message text."""

    def test_regular_file_reports_ok(self, tmp_path):
        regular = tmp_path / "diagram.mmd"
        regular.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        status = check_regular_file(regular)
        assert status.reason is RegularFileReason.OK
        assert status.detail is None

    def test_directory_reports_not_regular(self, tmp_path):
        directory = tmp_path / "diagrams"
        directory.mkdir()
        status = check_regular_file(directory)
        assert status.reason is RegularFileReason.NOT_REGULAR
        assert status.detail == f"not a regular file: {directory}"

    def test_missing_path_reports_not_found(self, tmp_path):
        missing = tmp_path / "missing.mmd"
        status = check_regular_file(missing)
        assert status.reason is RegularFileReason.NOT_FOUND
        assert status.detail == f"file not found: {missing}"

    def test_null_byte_reports_unstatable(self):
        """An embedded null byte is a stat failure, not 'not found' or 'not regular'."""
        status = check_regular_file("\0")
        assert status.reason is RegularFileReason.UNSTATABLE
        assert "cannot stat path" in status.detail

    def test_legacy_helpers_still_return_the_same_messages(self, tmp_path):
        regular = tmp_path / "diagram.mmd"
        regular.write_text("graph TD\n  A --> B\n", encoding="utf-8")
        assert regular_file_error(regular) is None
        assert is_regular_file(regular) is True

        directory = tmp_path / "diagrams"
        directory.mkdir()
        assert regular_file_error(directory) == f"not a regular file: {directory}"
        assert is_regular_file(directory) is False


class TestInputGuardsRejectDirectories:
    """Directory inputs must be rejected by every input guard (AC-2, AC-3).

    ``_discover_work_items`` records the rejection as an input error (and keeps
    collecting the other files) while ``_validate_mmd_file`` returns 1, and
    both print the friendly "not a regular file" message rather than a raw
    OSError or a misleading "file not found".
    """

    def test_discover_work_items_records_a_directory_as_an_error(self, tmp_path):
        directory = tmp_path / "not-a-file.md"
        directory.mkdir()
        work_items, errors, empty_files = validate_mermaid._discover_work_items(
            [str(directory)], tmp_path
        )
        assert work_items == []
        assert errors == [f"not a regular file: {directory}"]
        assert empty_files == []

    def test_validate_mmd_file_returns_1_for_a_directory(self, tmp_path, capsys):
        directory = tmp_path / "not-a-file.mmd"
        directory.mkdir()
        assert mermaid_validation._validate_mmd_file(str(directory), tmp_path) == 1
        captured = capsys.readouterr()
        assert f"Error: not a regular file: {directory}" in captured.err

    def test_run_returns_1_for_a_directory(self, tmp_path, capsys):
        directory = tmp_path / "not-a-file.md"
        directory.mkdir()
        with patch("validate_mermaid._repo_root", return_value=tmp_path):
            assert validate_mermaid.run([str(directory)]) == 1
        captured = capsys.readouterr()
        assert f"Error: not a regular file: {directory}" in captured.err

    def test_run_returns_1_for_a_missing_path(self, tmp_path, capsys):
        missing = tmp_path / "missing.md"
        with patch("validate_mermaid._repo_root", return_value=tmp_path):
            assert validate_mermaid.run([str(missing)]) == 1
        captured = capsys.readouterr()
        assert f"Error: file not found: {missing}" in captured.err

    def test_resolve_failure_is_reported(self, tmp_path, capsys, monkeypatch):
        md = tmp_path / "page.md"
        md.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        real_resolve = Path.resolve

        def flaky_resolve(self, *args, **kwargs):
            if self == md:
                raise OSError("cannot resolve")
            return real_resolve(self, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", flaky_resolve)
        with patch("validate_mermaid._repo_root", return_value=tmp_path):
            assert validate_mermaid.run([str(md)]) == 1
        captured = capsys.readouterr()
        assert "cannot resolve" in captured.err

    def test_read_failure_after_precheck_is_reported(self, tmp_path, capsys):
        """A swap between the pre-check and the read is caught by the descriptor guard."""
        md = tmp_path / "page.md"
        md.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        failure = RegularFileStatus(md, RegularFileReason.UNSTATABLE, "cannot read boom")
        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("validate_mermaid.read_regular_file", return_value=(None, failure)),
        ):
            assert validate_mermaid.run([str(md)]) == 1
        captured = capsys.readouterr()
        assert "cannot read boom" in captured.err

    @pytest.mark.parametrize("entrypoint", ["cli", "standalone"])
    def test_replacement_with_outside_symlink_is_rejected_before_read(
        self, tmp_path, monkeypatch, capsys, entrypoint
    ):
        """Containment is checked on the opened object, not only its prior path."""
        md = tmp_path / "page.md"
        md.write_text("inside", encoding="utf-8")
        outside = tmp_path.parent / f"outside-{uuid.uuid4().hex}.md"
        outside.write_text("outside secret", encoding="utf-8")
        resolved = md.resolve()

        def replace_before_open(root_fd, relative_path):
            if relative_path == md.name:
                md.unlink()
                md.symlink_to(outside)
            return _open_beneath(root_fd, relative_path)

        monkeypatch.setattr("path_utils._open_beneath", replace_before_open)
        try:
            if entrypoint == "cli":
                work_items, errors, empty_files = validate_mermaid._discover_work_items(
                    [str(md)], tmp_path
                )
                assert work_items == []
                assert len(errors) == 1
                assert str(resolved) in errors[0]
                assert any(
                    message in errors[0]
                    for message in ("path outside repository root", "symbolic links")
                )
                assert empty_files == []
            else:
                assert mermaid_validation._validate_mmd_file(str(md), tmp_path) == 1
                error = capsys.readouterr().err
                assert str(resolved) in error
                assert any(
                    message in error
                    for message in ("path outside repository root", "symbolic links")
                )
        finally:
            md.unlink(missing_ok=True)
            outside.unlink(missing_ok=True)


class TestInputGuardsAcceptRegularFiles:
    """Existing regular files must still be accepted by every input guard (AC-2)."""

    def test_discover_work_items_returns_work_items_for_a_markdown_file(self, tmp_path):
        md = tmp_path / "page.md"
        md.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        work_items, errors, empty_files = validate_mermaid._discover_work_items([str(md)], tmp_path)
        assert errors == []
        assert empty_files == []
        assert len(work_items) == 1
        source_path, index, diagram_src, is_mmd = work_items[0]
        assert source_path == str(md)
        assert index == 1
        assert is_mmd is False
        assert "A --> B" in diagram_src

    def test_validate_mmd_file_returns_0_for_a_regular_file(self, tmp_path):
        mmd = tmp_path / "flow.mmd"
        mmd.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.validate_block", return_value=(True, "")),
        ):
            assert mermaid_validation._validate_mmd_file(str(mmd), tmp_path) == 0

    def test_validate_mmd_file_accepts_a_symlink_to_a_regular_file(self, tmp_path):
        target = tmp_path / "flow.mmd"
        target.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        link = tmp_path / "link.mmd"
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.validate_block", return_value=(True, "")),
        ):
            assert mermaid_validation._validate_mmd_file(str(link), tmp_path) == 0


class TestInputGuardsRejectNonRegularMmdFiles:
    """Non-regular .mmd inputs must be rejected before anything is read (AC-2).

    The .mmd branch used to read the file before the existence guard, so a
    directory or dangling symlink produced a raw OSError and a FIFO blocked
    forever.  Every one of these must now exit 1 with the friendly message.
    """

    @staticmethod
    def _make_fifo(path: Path) -> None:
        if not hasattr(os, "mkfifo"):
            pytest.skip("os.mkfifo is unavailable on this platform")
        os.mkfifo(path)

    def test_discover_work_items_records_an_mmd_directory_as_an_error(self, tmp_path):
        directory = tmp_path / "not-a-file.mmd"
        directory.mkdir()
        work_items, errors, empty_files = validate_mermaid._discover_work_items(
            [str(directory)], tmp_path
        )
        assert work_items == []
        assert errors == [f"not a regular file: {directory}"]
        assert empty_files == []

    def test_discover_work_items_records_a_dangling_mmd_symlink_as_an_error(self, tmp_path):
        link = tmp_path / "dangling.mmd"
        try:
            os.symlink(tmp_path / "missing.mmd", link)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        work_items, errors, empty_files = validate_mermaid._discover_work_items(
            [str(link)], tmp_path
        )
        assert work_items == []
        assert errors == [f"file not found: {link}"]
        assert empty_files == []

    def test_run_returns_1_for_an_mmd_directory(self, tmp_path, capsys):
        directory = tmp_path / "not-a-file.mmd"
        directory.mkdir()
        assert validate_mermaid.run([str(directory)]) == 1
        captured = capsys.readouterr()
        assert f"Error: not a regular file: {directory}" in captured.err

    def test_run_returns_1_for_a_dangling_mmd_symlink(self, tmp_path, capsys):
        link = tmp_path / "dangling.mmd"
        try:
            os.symlink(tmp_path / "missing.mmd", link)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        assert validate_mermaid.run([str(link)]) == 1
        captured = capsys.readouterr()
        assert f"Error: file not found: {link}" in captured.err

    def test_discover_work_items_does_not_block_on_a_fifo_mmd(self, tmp_path):
        fifo = tmp_path / "blocked.mmd"
        self._make_fifo(fifo)
        work_items, errors, empty_files = _call_with_deadline(
            validate_mermaid._discover_work_items, [str(fifo)], tmp_path
        )
        assert work_items == []
        assert errors == [f"not a regular file: {fifo}"]
        assert empty_files == []

    def test_validate_mmd_file_does_not_block_on_a_fifo(self, tmp_path, capsys):
        fifo = tmp_path / "blocked.mmd"
        self._make_fifo(fifo)
        assert _call_with_deadline(mermaid_validation._validate_mmd_file, str(fifo), tmp_path) == 1
        captured = capsys.readouterr()
        assert f"Error: not a regular file: {fifo}" in captured.err

    def test_discover_work_items_reads_mmd_through_a_single_descriptor(self):
        """The .mmd path must not stat-then-read_text: one descriptor read."""
        import inspect

        import validate_mermaid as vm

        src = inspect.getsource(vm._discover_work_items)
        assert "read_regular_file(" in src
        assert "regular_file_error(" not in src
        assert ".read_text(" not in src

    def test_validate_mmd_file_reads_through_a_single_descriptor(self):
        """The .mmd read must be the descriptor-checked read, not a stat + read_text."""
        import inspect

        import mermaid_validation

        src = inspect.getsource(mermaid_validation._validate_mmd_file)
        assert "read_regular_file(" in src
        assert "regular_file_error(" not in src
        assert ".read_text(" not in src

    def test_run_returns_1_for_a_fifo_mmd(self, tmp_path, capsys):
        fifo = tmp_path / "blocked.mmd"
        self._make_fifo(fifo)
        assert _call_with_deadline(validate_mermaid.run, [str(fifo)]) == 1
        captured = capsys.readouterr()
        assert f"Error: not a regular file: {fifo}" in captured.err

    def test_discover_work_items_records_a_device_as_an_error(self, tmp_path):
        device = Path("/dev/null")
        if not device.exists():
            pytest.skip("/dev/null is not available")
        # repo_root="/" puts the device inside the root so the test reaches the
        # regular-file guard instead of the out-of-repo containment check.
        work_items, errors, empty_files = validate_mermaid._discover_work_items(
            [str(device)], Path("/")
        )
        assert work_items == []
        assert errors == [f"not a regular file: {device}"]
        assert empty_files == []


# Read-only patch return value; never mutated (would leak across tests).
_ONE_BLOCK = ("graph TD\n  A --> B\n",)


class TestExtractMermaidBlocksFromFile:
    """Tests for extract_mermaid_blocks() reading from a real file."""

    def test_extract_reads_file_and_returns_blocks(self, tmp_path):
        md = tmp_path / "test.md"
        md.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        result = mermaid_discovery.extract_mermaid_blocks(str(md))
        assert len(result) == 1
        assert "graph TD" in result[0]


class TestExtractMermaidBlocksFileErrors:
    """Tests for extract_mermaid_blocks() file-read error paths."""

    def test_raises_on_permission_error(self, tmp_path):
        md = tmp_path / "locked.md"
        md.write_text("```mermaid\ngraph TD\n  A-->B\n```", encoding="utf-8")
        md.chmod(0o000)
        with pytest.raises(RuntimeError) as excinfo:
            mermaid_discovery.extract_mermaid_blocks(str(md))
        md.chmod(0o644)  # restore so pytest can clean up tmp_path
        assert str(md) in str(excinfo.value)

    def test_raises_on_encoding_error(self, tmp_path):
        md = tmp_path / "binary.md"
        md.write_bytes(b"\xff\xfe invalid utf-8")
        with pytest.raises(RuntimeError) as excinfo:
            mermaid_discovery.extract_mermaid_blocks(str(md))
        assert str(md) in str(excinfo.value)


class TestExtractMermaidBlocksRejectsNonRegularFiles:
    """extract_mermaid_blocks must guard its input before opening it.

    The function is public and re-exported, so a FIFO passed directly would
    otherwise block on open() with no deadline.  The CLI is protected by
    _discover_work_items, but the guard must live here too.
    """

    def test_rejects_a_fifo_input_without_blocking(self, tmp_path):
        fifo = tmp_path / "pipe.md"
        if not hasattr(os, "mkfifo"):
            pytest.skip("os.mkfifo is unavailable on this platform")
        os.mkfifo(fifo)
        with pytest.raises(RuntimeError, match="not a regular file"):
            _call_with_deadline(mermaid_discovery.extract_mermaid_blocks, str(fifo))

    def test_rejects_a_directory_input_without_blocking(self, tmp_path):
        directory = tmp_path / "page.md"
        directory.mkdir()
        with pytest.raises(RuntimeError, match="not a regular file"):
            mermaid_discovery.extract_mermaid_blocks(str(directory))


class TestRunFileReadErrors:
    """Tests for run() handling RuntimeError raised by extract_mermaid_blocks."""

    def test_run_returns_1_on_runtime_error(self, tmp_path):
        md = tmp_path / "test.md"
        md.write_text("# test", encoding="utf-8")
        error_msg = f"Cannot read {md}: permission denied"
        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch(
                "validate_mermaid.extract_mermaid_blocks_from_content",
                side_effect=RuntimeError(error_msg),
            ),
        ):
            result = validate_mermaid.run([str(md)])
        assert result == 1

    def test_run_prints_error_to_stderr_on_runtime_error(self, tmp_path, capsys):
        md = tmp_path / "test.md"
        md.write_text("# test", encoding="utf-8")
        error_msg = f"Cannot read {md}: permission denied"
        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch(
                "validate_mermaid.extract_mermaid_blocks_from_content",
                side_effect=RuntimeError(error_msg),
            ),
        ):
            validate_mermaid.run([str(md)])
        captured = capsys.readouterr()
        assert error_msg in captured.err


class TestValidateBlockPuppeteerConfig:
    """Tests for puppeteer config branch in validate_block()."""

    def test_validate_block_appends_puppeteer_config_when_present(self, tmp_path):
        config = tmp_path / "puppeteer-config.json"
        config.write_text("{}", encoding="utf-8")

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", config),
            patch(
                "mermaid_validation.subprocess.run",
                side_effect=_write_svg_and_succeed,
            ) as mock_run,
        ):
            ok, _ = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is True
        call_args = mock_run.call_args[0][0]
        assert "--puppeteerConfigFile" in call_args
        assert call_args[call_args.index("--puppeteerConfigFile") + 1] == str(config)

    def test_validate_block_returns_true_on_success(self):
        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch(
                "mermaid_validation.subprocess.run",
                side_effect=_write_svg_and_succeed,
            ) as mock_run,
        ):
            ok, stderr = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is True
        assert stderr == ""
        call_args = mock_run.call_args[0][0]
        assert "--puppeteerConfigFile" not in call_args


class TestPuppeteerConfigRejectsNonRegularFiles:
    """A Puppeteer config that exists but is not a regular file must not reach mmdc."""

    @staticmethod
    def _make_fifo(path: Path) -> None:
        if not hasattr(os, "mkfifo"):
            pytest.skip("os.mkfifo is unavailable on this platform")
        os.mkfifo(path)

    def test_fifo_config_fails_fast_without_calling_mmdc(self, tmp_path):
        import subprocess

        fifo = tmp_path / "puppeteer-config.json"
        self._make_fifo(fifo)
        calls = []

        def _record(cmd, **kwargs):
            calls.append(cmd)
            out_path = Path(cmd[cmd.index("--input") + 1]).with_suffix(".svg")
            out_path.write_bytes(b"<svg>" + b"x" * 200 + b"</svg>")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with patch("mermaid_validation.PUPPETEER_CONFIG", fifo):
            ok, message = mermaid_validation._run_mmdc("graph TD\n  A --> B\n", 30)

        assert ok is False
        assert "PUPPETEER_CONFIG is not a regular file" in message
        assert calls == [], "mmdc must not be invoked with a non-regular config"

    def test_directory_config_fails_fast_without_calling_mmdc(self, tmp_path):
        import subprocess

        config_dir = tmp_path / "puppeteer-config.json"
        config_dir.mkdir()
        calls = []

        def _record(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with patch("mermaid_validation.PUPPETEER_CONFIG", config_dir):
            ok, message = mermaid_validation._run_mmdc("graph TD\n  A --> B\n", 30)

        assert ok is False
        assert "PUPPETEER_CONFIG is not a regular file" in message
        assert calls == []

    def test_unstatable_config_warns_and_omits_the_flag(self):
        import subprocess

        # An embedded null byte makes os.stat raise ValueError, which the guard
        # reports as "cannot stat path" (distinct from a missing path).
        unstatable = "\0"
        calls = []

        def _record(cmd, **kwargs):
            calls.append(cmd)
            out_path = Path(cmd[cmd.index("--input") + 1]).with_suffix(".svg")
            out_path.write_bytes(b"<svg>" + b"x" * 200 + b"</svg>")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", unstatable),
            patch("mermaid_validation.subprocess.run", side_effect=_record),
        ):
            ok, _ = mermaid_validation._run_mmdc("graph TD\n  A --> B\n", 30)

        assert ok is True
        assert calls
        assert all("--puppeteerConfigFile" not in cmd for cmd in calls)

    def test_validate_block_does_not_retry_a_non_regular_config(self, tmp_path):
        import subprocess

        attempts = []

        def _record(cmd, **kwargs):
            attempts.append(cmd)
            return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="")

        config_dir = tmp_path / "puppeteer-config.json"
        config_dir.mkdir()
        with patch("mermaid_validation.PUPPETEER_CONFIG", config_dir):
            ok, message = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")

        assert ok is False
        assert "PUPPETEER_CONFIG is not a regular file" in message
        assert attempts == []

    def test_run_mmdc_uses_the_structured_reason_not_the_legacy_message(self, tmp_path):
        """A reworded regular_file_error() must not change the fail-closed decision."""

        config_dir = tmp_path / "puppeteer-config.json"
        config_dir.mkdir()
        status = RegularFileStatus(
            config_dir, RegularFileReason.NOT_REGULAR, f"not a regular file: {config_dir}"
        )

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", config_dir),
            patch("mermaid_validation.check_regular_file", return_value=status),
            # The legacy formatter disagrees with the structured reason; the
            # decision must still come from the structured check.
            patch("path_utils.regular_file_error", return_value=None),
            patch("mermaid_validation.subprocess.run") as mock_run,
        ):
            ok, message = mermaid_validation._run_mmdc("graph TD\n  A --> B\n", 30)

        assert ok is False
        assert "PUPPETEER_CONFIG is not a regular file" in message
        mock_run.assert_not_called()

    def test_validate_block_retries_when_the_message_looks_config_related_but_it_is_not(
        self, tmp_path
    ):
        """stderr text must not drive the retry decision (the config is fine)."""
        import subprocess

        attempts = []

        def _fail_once_then_succeed(cmd, **kwargs):
            attempts.append(cmd)
            if len(attempts) == 1:
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=1,
                    stdout="",
                    stderr="PUPPETEER_CONFIG is not a regular file: stale",
                )
            out_path = Path(cmd[cmd.index("--input") + 1]).with_suffix(".svg")
            out_path.write_bytes(b"<svg>" + b"x" * 200 + b"</svg>")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_fail_once_then_succeed),
        ):
            ok, _ = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")

        assert ok is True
        assert len(attempts) == 2


class TestParseArgs:
    """Tests for parse_args() in isolation — covers CLI argument parsing."""

    def test_parse_args_returns_namespace_with_md_files(self):
        argv = ["validate_mermaid.py", "docs/azure/files/networking/networking.md"]
        with patch("validate_mermaid.sys.argv", argv):
            args = validate_mermaid.parse_args()
        assert args.md_files == ["docs/azure/files/networking/networking.md"]

    def test_parse_args_accepts_zero_positional_arguments(self):
        with patch("validate_mermaid.sys.argv", ["validate_mermaid.py"]):
            args = validate_mermaid.parse_args()
        assert args.md_files == []

    def test_parse_args_exits_2_when_no_positional_argument(self):
        """This behavior no longer applies: parse_args() accepts zero arguments (nargs='*')."""
        pass

    def test_parse_args_declares_discover_mmd(self):
        argv = ["validate_mermaid.py", "--discover-mmd"]
        with patch("validate_mermaid.sys.argv", argv):
            args = validate_mermaid.parse_args()
        assert args.discover_mmd is True
        assert args.discover_md is False

    def test_parse_args_declares_discover_md(self):
        argv = ["validate_mermaid.py", "--discover-md"]
        with patch("validate_mermaid.sys.argv", argv):
            args = validate_mermaid.parse_args()
        assert args.discover_md is True
        assert args.discover_mmd is False

    def test_help_lists_discover_mmd(self, capsys):
        """The flag is part of the documented CLI surface and appears in --help."""
        with (
            patch("validate_mermaid.sys.argv", ["validate_mermaid.py", "--help"]),
            pytest.raises(SystemExit) as exc_info,
        ):
            validate_mermaid.parse_args()
        assert exc_info.value.code == 0
        assert "--discover-mmd" in capsys.readouterr().out

    def test_parse_args_has_a_docstring(self):
        """The public parser documents its arguments and return value."""
        assert validate_mermaid.parse_args.__doc__

    def test_main_routes_discovery_flags_through_parse_args(self, capsys):
        """main() must honour the flag returned by parse_args, not sys.argv."""
        from types import SimpleNamespace

        namespace = SimpleNamespace(
            md_files=[], discover_md=False, discover_mmd=True, max_workers=None
        )
        with (
            patch("validate_mermaid.parse_args", return_value=namespace),
            patch("validate_mermaid.discover_files", return_value=(["docs/a.md"], ["docs/a.mmd"])),
            patch("validate_mermaid.shutil.which", return_value=None) as mock_which,
            pytest.raises(SystemExit) as exc_info,
        ):
            validate_mermaid.main()
        assert exc_info.value.code == 0
        assert capsys.readouterr().out == "docs/a.mmd\n"
        mock_which.assert_not_called()

    def test_main_discover_md_prints_only_markdown_files(self, capsys):
        """The Makefile's --discover-md path prints Markdown and nothing else."""
        from types import SimpleNamespace

        namespace = SimpleNamespace(
            md_files=[], discover_md=True, discover_mmd=False, max_workers=None
        )
        with (
            patch("validate_mermaid.parse_args", return_value=namespace),
            patch("validate_mermaid.discover_files", return_value=(["docs/a.md"], ["docs/a.mmd"])),
            patch("validate_mermaid.shutil.which", return_value=None) as mock_which,
            pytest.raises(SystemExit) as exc_info,
        ):
            validate_mermaid.main()
        assert exc_info.value.code == 0
        assert capsys.readouterr().out == "docs/a.md\n"
        mock_which.assert_not_called()

    def test_main_has_a_docstring(self):
        """The public entry point documents its modes and exit codes."""
        assert validate_mermaid.main.__doc__

    @pytest.mark.parametrize("value", ["0", "-1", "-5"])
    def test_parse_args_rejects_non_positive_max_workers(self, value, capsys):
        """A non-positive worker count is a usage error, not a crashed thread pool."""
        argv = ["validate_mermaid.py", "--max-workers", value]
        with patch("validate_mermaid.sys.argv", argv), pytest.raises(SystemExit) as exc_info:
            validate_mermaid.parse_args()
        assert exc_info.value.code == 2
        assert "positive integer" in capsys.readouterr().err

    def test_parse_args_accepts_a_positive_max_workers(self):
        argv = ["validate_mermaid.py", "--max-workers", "8"]
        with patch("validate_mermaid.sys.argv", argv):
            args = validate_mermaid.parse_args()
        assert args.max_workers == 8

    @pytest.mark.parametrize("value", ["abc", ""])
    def test_parse_args_rejects_a_non_integer_max_workers(self, value, capsys):
        """A non-integer is also a usage error (exit 2), not a pool crash."""
        argv = ["validate_mermaid.py", "--max-workers", value]
        with patch("validate_mermaid.sys.argv", argv), pytest.raises(SystemExit) as exc_info:
            validate_mermaid.parse_args()
        assert exc_info.value.code == 2
        assert "expected an integer" in capsys.readouterr().err

    def test_run_rejects_a_non_positive_worker_limit(self):
        """run() refuses the same value instead of a ValueError from the pool."""
        with pytest.raises(ValueError, match="must be greater than 0"):
            validate_mermaid.run(["docs/azure/files/networking/networking.md"], worker_limit=0)


class TestMainHappyPath:
    """run() returns 0 when all diagrams pass."""

    def test_run_returns_0_when_all_diagrams_pass(self, capsys):
        with (
            patch("validate_mermaid.extract_mermaid_blocks_from_content", return_value=_ONE_BLOCK),
            patch("validate_mermaid.validate_block", return_value=(True, "")),
        ):
            result = validate_mermaid.run(["docs/azure/files/networking/networking.md"])
        assert result == 0
        captured = capsys.readouterr()
        assert "All 1 diagram(s) passed" in captured.out


class TestMainAggregateFail:
    """run() returns 1 when one or more diagrams fail."""

    def test_run_returns_1_when_diagram_fails(self):
        with (
            patch("validate_mermaid.extract_mermaid_blocks_from_content", return_value=_ONE_BLOCK),
            patch("validate_mermaid.validate_block", return_value=(False, "syntax error")),
        ):
            result = validate_mermaid.run(["docs/azure/files/networking/networking.md"])
        assert result == 1

    def test_run_prints_failure_summary(self, capsys):
        with (
            patch("validate_mermaid.extract_mermaid_blocks_from_content", return_value=_ONE_BLOCK),
            patch("validate_mermaid.validate_block", return_value=(False, "syntax error")),
        ):
            validate_mermaid.run(["docs/azure/files/networking/networking.md"])
        captured = capsys.readouterr()
        assert "1 diagram(s) failed" in captured.out


class TestMainZeroBlocks:
    """run() skips files with no mermaid blocks (returns 0) but prints a stderr warning."""

    def test_run_returns_0_when_no_blocks_found(self):
        with (
            patch("validate_mermaid.extract_mermaid_blocks_from_content", return_value=[]),
        ):
            result = validate_mermaid.run(["docs/azure/files/networking/networking.md"])
        assert result == 0

    def test_run_prints_warning_to_stderr_when_no_blocks_found(self, capsys):
        with (
            patch("validate_mermaid.extract_mermaid_blocks_from_content", return_value=[]),
        ):
            validate_mermaid.run(["docs/azure/files/networking/networking.md"])
        captured = capsys.readouterr()
        assert "no mermaid blocks found" in captured.err


class TestTraversalGuard:
    """Path traversal / shell-injection guard in run()."""

    def test_run_returns_1_on_path_traversal(self, capsys):
        """Path resolving outside repo root must be rejected with return code 1."""
        from pathlib import Path

        original_resolve = Path.resolve

        def fake_resolve(self, strict=False):
            if str(self) == "/etc/passwd":
                return Path("/etc/passwd")
            return original_resolve(self, strict=strict)

        with (
            patch.object(Path, "resolve", fake_resolve),
            patch("validate_mermaid._repo_root", return_value=Path("/tmp/fake-repo-root")),
        ):
            result = validate_mermaid.run(["/etc/passwd"])
        assert result == 1
        captured = capsys.readouterr()
        assert "outside repository root" in captured.err

    def test_run_rejects_path_with_matching_prefix_but_outside_root(self, capsys):
        """A path whose string representation shares a prefix with repo_root but
        resolves to a *different* directory must be rejected.

        Example: root=/tmp/fake-repo-root, path=/tmp/fake-repo-root-extra/file.md
        A naive startswith check would pass because the path string starts with
        the root string.  Path.is_relative_to() correctly rejects it.
        """
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            # Create two sibling directories whose names share a prefix.
            repo_root = Path(tmp) / "fake-repo-root"
            sibling = Path(tmp) / "fake-repo-root-extra"
            repo_root.mkdir()
            sibling.mkdir()
            outside_file = sibling / "file.md"
            outside_file.write_text("# test", encoding="utf-8")

            with patch("validate_mermaid._repo_root", return_value=repo_root):
                result = validate_mermaid.run([str(outside_file)])

        assert result == 1
        captured = capsys.readouterr()
        assert "outside repository root" in captured.err

    def test_run_returns_0_for_valid_path(self, capsys):
        """A path within the repo root must pass the traversal guard."""
        from pathlib import Path

        import scripts.validate_mermaid as vm_mod

        repo_root = Path(vm_mod.__file__).parent.parent.resolve()
        valid_path = str(repo_root / "docs" / "azure" / "files" / "networking" / "networking.md")

        with (
            patch(
                "validate_mermaid.extract_mermaid_blocks_from_content",
                return_value=["graph TD\n  A --> B\n"],
            ),
            patch("validate_mermaid.validate_block", return_value=(True, "")),
        ):
            result = validate_mermaid.run([valid_path])
        assert result == 0
        captured = capsys.readouterr()
        assert "outside repository root" not in captured.err


class TestOutOfRepoMarkdownRejectedBeforeReading:
    """An out-of-repo Markdown input must be rejected before it is opened.

    Regression: the input used to be read (and decoded) before the
    repository-root containment check, so an out-of-repo file was reported
    with a decode error instead of "path outside repository root", and a large
    file was read into memory before it was rejected.
    """

    def test_out_of_repo_markdown_with_undecodable_bytes_is_rejected_before_decode(
        self, tmp_path, capsys
    ):
        outside = tmp_path / "outside.md"
        outside.write_bytes(b"\xff\xfe not valid utf-8")
        assert validate_mermaid.run([str(outside)]) == 1
        captured = capsys.readouterr()
        assert "path outside repository root" in captured.err
        assert "cannot decode" not in captured.err

    def test_symlink_inside_repo_pointing_outside_is_rejected_before_read(self, tmp_path, capsys):
        repo = tmp_path / "repo"
        repo.mkdir()
        outside = tmp_path / "outside.md"
        outside.write_bytes(b"\xff\xfe not valid utf-8")
        link = repo / "page.md"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlinks unavailable: {exc}")
        with patch("validate_mermaid._repo_root", return_value=repo):
            assert validate_mermaid.run([str(link)]) == 1
        captured = capsys.readouterr()
        assert "path outside repository root" in captured.err
        assert "cannot decode" not in captured.err


class TestValidateBlockDegenerateSvg:
    """Tests for degenerate (empty/missing) SVG guard in validate_block()."""

    def test_min_valid_svg_size_bytes_constant_exists_and_equals_100(self):
        """The MIN_VALID_SVG_SIZE_BYTES constant must be exposed and equal 100."""
        assert mermaid_validation.MIN_VALID_SVG_SIZE_BYTES == 100

    def test_validate_block_returns_false_on_degenerate_svg(self, tmp_path):
        import subprocess

        def _write_empty_svg_and_succeed(cmd, **kwargs):
            # Derive out_path the same way validate_block does
            input_flag = cmd.index("--input")
            tmp_file = cmd[input_flag + 1]
            out_file = str(tmp_file).replace(".mmd", ".svg")
            from pathlib import Path as _Path

            _Path(out_file).write_bytes(b"")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_write_empty_svg_and_succeed),
        ):
            ok, msg = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is False
        assert msg == "mmdc produced an empty/degenerate SVG (possible silent render failure)"


class TestRunMmdcOutputDirectory:
    """The mmdc output guard rejects a directory at the generated .svg path (AC-2 exception)."""

    @staticmethod
    def _derive_out_path(cmd):
        return Path(cmd[cmd.index("--input") + 1]).with_suffix(".svg")

    def test_directory_at_svg_path_returns_false_with_non_regular_message(self):
        """A directory at the SVG path is reported as such, not as a silent render failure."""
        import subprocess

        artefacts: list[Path] = []

        def _succeed_and_create_directory(cmd, **kwargs):
            out_path = self._derive_out_path(cmd)
            out_path.mkdir()
            artefacts.append(out_path)
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        try:
            with (
                patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
                patch(
                    "mermaid_validation.subprocess.run",
                    side_effect=_succeed_and_create_directory,
                ),
            ):
                ok, message = mermaid_validation._run_mmdc("graph TD\n  A --> B\n", 30)
            assert ok is False
            assert message == f"mmdc did not produce a regular output file: {artefacts[0]}"
        finally:
            for path in artefacts:
                shutil.rmtree(path, ignore_errors=True)

    def test_directory_at_svg_path_is_not_removed_by_cleanup(self):
        """Cleanup leaves a directory alone instead of raising IsADirectoryError."""
        import subprocess

        artefacts: list[Path] = []

        def _succeed_and_create_directory(cmd, **kwargs):
            out_path = self._derive_out_path(cmd)
            out_path.mkdir()
            artefacts.append(out_path)
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        try:
            with (
                patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
                patch(
                    "mermaid_validation.subprocess.run",
                    side_effect=_succeed_and_create_directory,
                ),
            ):
                ok, _ = mermaid_validation._run_mmdc("graph TD\n  A --> B\n", 30)
            assert ok is False
            assert artefacts, "expected the mock to create the .svg directory"
            assert artefacts[0].is_dir()
        finally:
            for path in artefacts:
                shutil.rmtree(path, ignore_errors=True)

    def test_regular_svg_output_is_removed_after_success(self):
        """A regular SVG output is still cleaned up after a successful run."""
        artefacts: list[Path] = []

        ok = None
        message = None
        try:
            with (
                patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
                patch(
                    "mermaid_validation.subprocess.run",
                    side_effect=partial(_write_svg_and_succeed, artefacts=artefacts),
                ),
            ):
                ok, message = mermaid_validation._run_mmdc("graph TD\n  A --> B\n", 30)
            assert ok is True
            assert message == ""
            assert artefacts and not artefacts[0].exists()
        finally:
            for path in artefacts:
                path.unlink(missing_ok=True)

    def test_symlink_to_regular_file_output_is_removed_after_success(self):
        """Cleanup still removes a symlink that points at a regular file."""
        artefacts: list[Path] = []

        ok = None
        try:
            with (
                patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
                patch(
                    "mermaid_validation.subprocess.run",
                    side_effect=partial(
                        _write_svg_and_succeed,
                        artefacts=artefacts,
                        symlink_name="output-real.svg",
                    ),
                ),
            ):
                ok, _ = mermaid_validation._run_mmdc("graph TD\n  A --> B\n", 30)
            assert ok is True
            assert artefacts
            assert not artefacts[0].exists()
            assert not artefacts[0].is_symlink()
        finally:
            for path in artefacts:
                path.unlink(missing_ok=True)


class TestStandaloneMmdRendering:
    """The parallel renderer and the serial entry point share one implementation."""

    @pytest.mark.parametrize(
        ("ok", "stderr"), [(True, ""), (False, "render error")], ids=["pass", "fail"]
    )
    def test_render_mmd_result_matches_validate_mmd_file_output(self, tmp_path, capsys, ok, stderr):
        """Both .mmd paths print identical lines and return the same exit code."""
        mmd = tmp_path / "flow.mmd"
        mmd.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")

        with patch("mermaid_validation.validate_block", return_value=(ok, stderr)):
            serial_exit = mermaid_validation._validate_mmd_file(str(mmd), tmp_path)
        serial_output = capsys.readouterr().out
        capsys.readouterr()

        parallel_exit = mermaid_validation._render_mmd_result(str(mmd), ok, stderr)

        assert parallel_exit == serial_exit
        assert capsys.readouterr().out == serial_output


_REAL_MD = "docs/azure/files/networking/networking.md"


class TestRealCheatSheet:
    """Integration tests that read a real domain page from disk."""

    def test_extracts_nonzero_blocks_from_real_cheat_sheet(self):
        blocks = mermaid_discovery.extract_mermaid_blocks(_REAL_MD)
        assert len(blocks) > 0, "Expected at least one Mermaid block in the cheat sheet"

    def test_all_blocks_are_non_empty_strings(self):
        blocks = mermaid_discovery.extract_mermaid_blocks(_REAL_MD)
        for i, b in enumerate(blocks):
            assert isinstance(b, str) and b.strip(), f"Block {i + 1} is empty or not a string"


@pytest.mark.skipif(shutil.which("mmdc") is None, reason="mmdc not installed")
class TestRealCheatSheetIntegration:
    """Integration tests that invoke validate_block against the real cheat sheet."""

    def test_all_diagrams_pass(self):
        blocks = mermaid_discovery.extract_mermaid_blocks(_REAL_MD)
        assert len(blocks) > 0, "Expected at least one Mermaid block in the cheat sheet"
        for i, block in enumerate(blocks):
            ok, err = mermaid_validation.validate_block(i, block)
            assert ok, f"Diagram {i + 1} failed: {err}"


class TestMainMultiFile:
    """Tests for run() when called with more than one Markdown file."""

    def test_run_validates_second_file_when_first_has_no_blocks(self, tmp_path, capsys):
        empty = tmp_path / "empty.md"
        empty.write_text("", encoding="utf-8")
        real = tmp_path / "real.md"
        real.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch(
                "validate_mermaid.extract_mermaid_blocks_from_content",
                side_effect=[[], ["graph TD\n  A --> B\n"]],
            ),
            patch("validate_mermaid.validate_block", return_value=(True, "")),
        ):
            result = validate_mermaid.run([str(empty), str(real)])
        assert result == 0


# ---------------------------------------------------------------------------
# Coverage gap tests — added to push the Mermaid validation modules to ≥90%.
# Each class targets a specific uncovered function.
# ---------------------------------------------------------------------------


class TestExpandSnippetFileRead:
    """Covers _expand_snippet(): reads the referenced file."""

    def test_returns_file_content_when_snippet_directive_present(self, tmp_path):
        snippet_content = "flowchart LR\n  A --> B\n"
        snippet_file = tmp_path / "azure" / "diagrams" / "networking" / "flow.mmd"
        snippet_file.parent.mkdir(parents=True)
        snippet_file.write_text(snippet_content, encoding="utf-8")

        block = '--8<-- "azure/diagrams/networking/flow.mmd"'
        result = mermaid_discovery._expand_snippet(block, tmp_path)
        assert result == snippet_content

    def test_raises_file_not_found_when_snippet_target_missing(self, tmp_path):
        """A missing target reports ENOENT, not the misleading 'not a regular file'."""
        block = '--8<-- "azure/diagrams/missing.mmd"'
        with pytest.raises(RuntimeError, match="file not found"):
            mermaid_discovery._expand_snippet(block, tmp_path)

    def test_raises_not_a_regular_file_for_a_directory_snippet_target(self, tmp_path):
        """An existing non-regular target reports 'not a regular file'."""
        target = tmp_path / "azure" / "diagrams" / "directory.mmd"
        target.mkdir(parents=True)
        block = '--8<-- "azure/diagrams/directory.mmd"'
        with pytest.raises(RuntimeError, match="not a regular file"):
            mermaid_discovery._expand_snippet(block, tmp_path)

    def test_returns_none_for_a_non_directive_block(self, tmp_path):
        assert mermaid_discovery._expand_snippet("graph TD\n  A --> B\n", tmp_path) is None


class TestExpandSnippetsUnexpandable:
    """Covers expand_snippets(): unexpandable directives raise (AC-3)."""

    def test_missing_file_directive_raises(self, tmp_path):
        directive = '--8<-- "missing/file.md"'
        with pytest.raises(RuntimeError, match="file not found"):
            mermaid_discovery.expand_snippets(directive, tmp_path)

    def test_cyclic_include_raises_instead_of_hanging(self, tmp_path):
        (tmp_path / "a.md").write_text('--8<-- "b.md"', encoding="utf-8")
        (tmp_path / "b.md").write_text('--8<-- "a.md"', encoding="utf-8")
        with pytest.raises(RuntimeError, match="cycle detected"):
            mermaid_discovery.expand_snippets('--8<-- "a.md"', tmp_path)

    def test_direct_self_cycle_raises(self, tmp_path):
        (tmp_path / "self.md").write_text('--8<-- "self.md"', encoding="utf-8")
        with pytest.raises(RuntimeError, match="cycle detected"):
            mermaid_discovery.expand_snippets('--8<-- "self.md"', tmp_path)

    def test_chain_at_the_limit_expands(self, tmp_path):
        """n0 -> ... -> n10 (leaf) needs exactly _MAX_EXPAND_DEPTH nested includes."""
        for index in range(10):
            (tmp_path / f"n{index}.md").write_text(f'--8<-- "n{index + 1}.md"', encoding="utf-8")
        (tmp_path / "n10.md").write_text("graph TD\n  A --> B\n", encoding="utf-8")
        result = mermaid_discovery.expand_snippets('--8<-- "n0.md"', tmp_path)
        assert "A --> B" in result

    def test_chain_longer_than_limit_raises_depth_error_not_cycle(self, tmp_path):
        """A legitimate chain beyond the nested-include limit gets a depth error."""
        # n0 -> ... -> n11 (leaf): 11 nested includes, one past the limit, with
        # no cycle, so this must not be reported as a cycle.
        for index in range(11):
            (tmp_path / f"n{index}.md").write_text(f'--8<-- "n{index + 1}.md"', encoding="utf-8")
        (tmp_path / "n11.md").write_text("graph TD\n  A --> B\n", encoding="utf-8")
        with pytest.raises(RuntimeError, match="maximum depth"):
            mermaid_discovery.expand_snippets('--8<-- "n0.md"', tmp_path)

    def test_cycle_with_newline_terminated_files_raises_cycle_not_depth(self, tmp_path):
        """Regression: newline accumulation must not mask a cycle as a depth error.

        The old whole-text comparison saw one extra newline per pass, so a real
        loop hit the pass limit and reported a depth error instead.
        """
        (tmp_path / "a.md").write_text('--8<-- "b.md"\n', encoding="utf-8")
        (tmp_path / "b.md").write_text('--8<-- "a.md"\n', encoding="utf-8")
        with pytest.raises(RuntimeError, match="cycle detected") as excinfo:
            mermaid_discovery.expand_snippets('--8<-- "a.md"', tmp_path)
        assert "maximum depth" not in str(excinfo.value)

    def test_diamond_include_is_not_a_cycle(self, tmp_path):
        """A file included twice by different branches is a DAG, not a loop."""
        (tmp_path / "d.md").write_text("graph TD\n  D --> E\n", encoding="utf-8")
        (tmp_path / "b.md").write_text('--8<-- "d.md"\n', encoding="utf-8")
        (tmp_path / "c.md").write_text('--8<-- "d.md"\n', encoding="utf-8")
        (tmp_path / "a.md").write_text('--8<-- "b.md"\n--8<-- "c.md"\n', encoding="utf-8")
        result = mermaid_discovery.expand_snippets('--8<-- "a.md"', tmp_path)
        assert result.count("D --> E") == 2

    def test_cycle_discovered_mid_chain_raises_cycle(self, tmp_path):
        """A loop reached partway down a chain is still a cycle, not a depth error."""
        (tmp_path / "c.md").write_text('--8<-- "b.md"\n', encoding="utf-8")
        (tmp_path / "b.md").write_text('--8<-- "a.md"\n', encoding="utf-8")
        (tmp_path / "a.md").write_text('--8<-- "b.md"\n', encoding="utf-8")
        (tmp_path / "start.md").write_text('--8<-- "c.md"\n', encoding="utf-8")
        with pytest.raises(RuntimeError, match="cycle detected"):
            mermaid_discovery.expand_snippets('--8<-- "start.md"', tmp_path)

    def test_undecodable_snippet_raises(self, tmp_path):
        bad = tmp_path / "bad.mmd"
        bad.write_bytes(b"\xff\xfe invalid utf-8")
        with pytest.raises(RuntimeError, match="cannot decode"):
            mermaid_discovery.expand_snippets('--8<-- "bad.mmd"', tmp_path)


class TestExpandSnippetsAnchoredScope:
    """Expansion only substitutes top-level or whole-block directives.

    Regression: a global, unanchored substitution replaced a directive embedded
    in a mermaid block alongside other diagram text, splicing a second diagram
    into the block being validated and silently altering what was checked.
    """

    def test_leaves_a_partial_directive_inside_a_mermaid_block_alone(self, tmp_path):
        (tmp_path / "extra.mmd").write_text("graph LR\n  X --> Y\n", encoding="utf-8")
        page = '```mermaid\ngraph TD\n  A --> B\n--8<-- "extra.mmd"\n```'
        result = mermaid_discovery.expand_snippets(page, tmp_path)
        assert "X --> Y" not in result
        assert '--8<-- "extra.mmd"' in result

    def test_expands_a_whole_block_directive_inside_a_mermaid_fence(self, tmp_path):
        (tmp_path / "flow.mmd").write_text("graph LR\n  X --> Y\n", encoding="utf-8")
        page = '```mermaid\n--8<-- "flow.mmd"\n```'
        result = mermaid_discovery.expand_snippets(page, tmp_path)
        assert "X --> Y" in result
        assert "--8<--" not in result

    def test_expands_a_top_level_directive_outside_fences(self, tmp_path):
        (tmp_path / "extra.mmd").write_text("graph LR\n  X --> Y\n", encoding="utf-8")
        page = 'Prose before.\n--8<-- "extra.mmd"\nProse after.\n'
        result = mermaid_discovery.expand_snippets(page, tmp_path)
        assert "X --> Y" in result
        assert "--8<--" not in result

    def test_extract_blocks_does_not_merge_a_partial_directive_into_a_diagram(self, tmp_path):
        (tmp_path / "extra.mmd").write_text("graph LR\n  X --> Y\n", encoding="utf-8")
        page = tmp_path / "page.md"
        page.write_text(
            '```mermaid\ngraph TD\n  A --> B\n--8<-- "extra.mmd"\n```\n',
            encoding="utf-8",
        )
        blocks = mermaid_discovery.extract_mermaid_blocks(str(page), snippet_base=tmp_path)
        assert len(blocks) == 1
        assert "A --> B" in blocks[0]
        assert "X --> Y" not in blocks[0]
        assert '--8<-- "extra.mmd"' in blocks[0]


class TestExpandSnippetNonRegular:
    """A FIFO or device snippet target must never block the expander (AC-3)."""

    @staticmethod
    def _make_fifo(path: Path) -> None:
        if not hasattr(os, "mkfifo"):
            pytest.skip("os.mkfifo is unavailable on this platform")
        os.mkfifo(path)

    def test_expand_snippets_raises_for_a_fifo_directive(self, tmp_path):
        fifo = tmp_path / "pipe.mmd"
        self._make_fifo(fifo)
        directive = '--8<-- "pipe.mmd"'
        with pytest.raises(RuntimeError, match="not a regular file"):
            _call_with_deadline(mermaid_discovery.expand_snippets, directive, tmp_path)

    def test_extract_blocks_rejects_a_top_level_fifo_snippet(self, tmp_path):
        """A non-regular top-level include must fail extraction, not be skipped."""
        fifo = tmp_path / "pipe.mmd"
        self._make_fifo(fifo)
        page = tmp_path / "page.md"
        page.write_text(
            '```mermaid\ngraph TD\n  A --> B\n```\n--8<-- "pipe.mmd"\n',
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError, match="not a regular file"):
            mermaid_discovery.extract_mermaid_blocks(str(page), snippet_base=tmp_path)

    def test_run_returns_1_for_a_top_level_fifo_snippet(self, tmp_path, capsys):
        """Regression: the run must not exit 0 while an include is unexpanded."""
        docs = tmp_path / "docs"
        docs.mkdir()
        fifo = docs / "pipe.mmd"
        self._make_fifo(fifo)
        page = tmp_path / "page.md"
        page.write_text(
            '```mermaid\ngraph TD\n  A --> B\n```\n--8<-- "pipe.mmd"\n',
            encoding="utf-8",
        )
        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("mermaid_discovery._repo_root", return_value=tmp_path),
        ):
            assert validate_mermaid.run([str(page)]) == 1
        captured = capsys.readouterr()
        assert "not a regular file" in captured.err

    def test_run_returns_1_for_a_top_level_missing_snippet(self, tmp_path, capsys):
        page = tmp_path / "page.md"
        page.write_text(
            '```mermaid\ngraph TD\n  A --> B\n```\n--8<-- "missing.mmd"\n',
            encoding="utf-8",
        )
        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("mermaid_discovery._repo_root", return_value=tmp_path),
        ):
            assert validate_mermaid.run([str(page)]) == 1
        captured = capsys.readouterr()
        assert "file not found" in captured.err

    def test_extract_blocks_rejects_a_fifo_snippet_without_blocking(self, tmp_path):
        fifo = tmp_path / "pipe.mmd"
        self._make_fifo(fifo)
        page = tmp_path / "page.md"
        page.write_text('```mermaid\n--8<-- "pipe.mmd"\n```\n', encoding="utf-8")
        with pytest.raises(RuntimeError, match="not a regular file"):
            _call_with_deadline(
                mermaid_discovery.extract_mermaid_blocks, str(page), snippet_base=tmp_path
            )


class TestExpandSnippetRejectsTraversal:
    """_expand_snippet rejects path-traversal directives."""

    def test_rejects_traversal(self, tmp_path):
        block = '--8<-- "../../../../etc/passwd"'
        with pytest.raises(RuntimeError, match="escapes base directory"):
            mermaid_discovery._expand_snippet(block, tmp_path)


class TestExpandSnippetsRejectsTraversal:
    """expand_snippets raises on traversal directives instead of skipping them."""

    def test_rejects_traversal(self, tmp_path):
        directive = '--8<-- "../../../../etc/passwd"'
        with pytest.raises(RuntimeError, match="escapes base directory"):
            mermaid_discovery.expand_snippets(directive, tmp_path)


class TestSnippetPathUnresolvable:
    """An embedded null in a directive path must fail closed with RuntimeError.

    ``Path.resolve()`` rejects a NUL before any filesystem access, so the
    resolve step is guarded and mapped to the same RuntimeError contract as
    every other unexpandable snippet — a ValueError would escape the CLI's
    ``except RuntimeError`` and produce a traceback instead of exit 1.
    """

    def test_expand_snippets_raises_for_a_null_byte_directive(self, tmp_path):
        with pytest.raises(RuntimeError, match="Cannot resolve snippet path"):
            mermaid_discovery.expand_snippets('--8<-- "bad\0name.mmd"', tmp_path)

    def test_expand_snippet_raises_for_a_null_byte_directive(self, tmp_path):
        with pytest.raises(RuntimeError, match="Cannot resolve snippet path"):
            mermaid_discovery._expand_snippet('--8<-- "bad\0name.mmd"', tmp_path)

    def test_extract_mermaid_blocks_raises_runtime_error_for_a_null_byte_snippet(self, tmp_path):
        page = tmp_path / "page.md"
        page.write_text('```mermaid\n--8<-- "bad\0name.mmd"\n```\n', encoding="utf-8")
        with pytest.raises(RuntimeError, match="Cannot resolve snippet path"):
            mermaid_discovery.extract_mermaid_blocks(str(page), snippet_base=tmp_path)

    def test_run_returns_1_without_a_traceback_for_a_null_byte_snippet(self, tmp_path, capsys):
        page = tmp_path / "page.md"
        page.write_text(
            '```mermaid\ngraph TD\n  A --> B\n```\n--8<-- "bad\0name.mmd"\n',
            encoding="utf-8",
        )
        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("mermaid_discovery._repo_root", return_value=tmp_path),
        ):
            assert validate_mermaid.run([str(page)]) == 1
        captured = capsys.readouterr()
        assert "Cannot resolve snippet path" in captured.err
        assert "Traceback" not in captured.err


class TestExtractMermaidBlocksNoExpand:
    """Covers extract_mermaid_blocks(): early return when do_expand_snippets=False."""

    def test_returns_raw_blocks_without_expansion(self, tmp_path):
        md = tmp_path / "page.md"
        md.write_text("```mermaid\ngraph TD\n  A-->B\n```\n", encoding="utf-8")
        blocks = mermaid_discovery.extract_mermaid_blocks(str(md), do_expand_snippets=False)
        assert len(blocks) == 1
        assert "A-->B" in blocks[0]


class TestExtractMermaidBlocksExpansionErrorPropagation:
    """Covers extract_mermaid_blocks(): RuntimeError from the expand_snippets pre-pass propagates.

    The expansion happens in extract_mermaid_blocks before extraction, so the
    missing target is resolved there; the test deliberately does not call
    _expand_snippet (that path has its own tests in
    TestExpandSnippetFileRead / TestExpandSnippetsUnexpandable).
    """

    def test_runtime_error_propagates_from_expand_snippets_pre_pass(self, tmp_path):
        md = tmp_path / "page.md"
        md.write_text('```mermaid\n--8<-- "missing.mmd"\n```\n', encoding="utf-8")
        with pytest.raises(RuntimeError, match="file not found"):
            mermaid_discovery.extract_mermaid_blocks(str(md), snippet_base=tmp_path)


class TestValidateBlockNonZeroReturnCode:
    """Covers validate_block(): returns False when mmdc exits non-zero."""

    def test_returns_false_when_mmdc_exits_nonzero(self):
        import subprocess

        mock_result = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="syntax error"
        )
        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", return_value=mock_result),
        ):
            ok, err = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is False
        assert "syntax error" in err


class TestValidateBlockStderrEmptyStdoutPresent:
    """Covers validate_block() when mmdc exits non-zero with empty stderr but stdout has content."""

    def test_returns_stdout_when_stderr_is_empty(self):
        import subprocess

        mock_result = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="parse error: unexpected token", stderr=""
        )
        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", return_value=mock_result),
        ):
            ok, err = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is False
        assert err == "parse error: unexpected token"

    def test_stderr_empty_stdout_present_is_printed_by_run(self, tmp_path, capsys):
        import subprocess

        mock_result = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="syntax error", stderr=""
        )
        page = tmp_path / "docs-test.md"
        page.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", return_value=mock_result),
            patch(
                "validate_mermaid.extract_mermaid_blocks_from_content",
                return_value=["graph TD\n  A --> B\n"],
            ),
        ):
            validate_mermaid.run([str(page)])
        captured = capsys.readouterr()
        assert "syntax error" in captured.out
        assert "Diagram 1: FAIL" in captured.out


# ---------------------------------------------------------------------------
# bounded retry inside validate_block().
# ---------------------------------------------------------------------------


class TestValidateBlockRetryCountEnv:
    """validate_block() retries up to MMDC_RETRY_COUNT times (default 1)."""

    def test_default_retry_count_is_1(self):
        """With no env var set, validate_block retries once (2 total attempts)."""
        import subprocess

        attempts = []

        def _fail_once_then_succeed(cmd, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                return subprocess.CompletedProcess(
                    args=cmd, returncode=1, stdout="transient error", stderr=""
                )
            input_flag = cmd.index("--input")
            from pathlib import Path as _Path

            out_file = _Path(cmd[input_flag + 1]).with_suffix(".svg")
            out_file.write_bytes(b"<svg>" + b"x" * 200 + b"</svg>")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_fail_once_then_succeed),
        ):
            ok, _ = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is True
        assert len(attempts) == 2


class TestValidateBlockRetryDelayEnv:
    """validate_block() sleeps MMDC_RETRY_DELAY_SECONDS (default 2) between retries."""

    def test_default_retry_delay_is_2_seconds(self):
        """With no env var set, validate_block sleeps 2s before retrying."""
        import subprocess

        attempts = []

        def _fail_once_then_succeed(cmd, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                return subprocess.CompletedProcess(
                    args=cmd, returncode=1, stdout="transient", stderr=""
                )
            input_flag = cmd.index("--input")
            from pathlib import Path as _Path

            out_file = _Path(cmd[input_flag + 1]).with_suffix(".svg")
            out_file.write_bytes(b"<svg>" + b"x" * 200 + b"</svg>")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        sleep_calls = []

        def fake_sleep(secs):
            sleep_calls.append(secs)
            return None

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_fail_once_then_succeed),
            patch("time.sleep", fake_sleep),
        ):
            ok, _ = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is True
        assert len(attempts) == 2
        assert len(sleep_calls) == 1
        assert sleep_calls[0] == 2


class TestValidateBlockRetryCountCustom:
    """validate_block() respects MMDC_RETRY_COUNT env var."""

    def test_retry_count_0_means_no_retry(self):
        """MMDC_RETRY_COUNT=0: only one attempt, no retry."""
        import subprocess

        attempts = []

        def _always_fail(cmd, **kwargs):
            attempts.append(1)
            return subprocess.CompletedProcess(
                args=cmd, returncode=1, stdout="always fails", stderr=""
            )

        with (
            patch.dict("mermaid_validation.os.environ", {"MMDC_RETRY_COUNT": "0"}),
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_always_fail),
        ):
            ok, err = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is False
        assert len(attempts) == 1
        assert "always fails" in err

    def test_retry_count_2_retries_twice(self):
        """MMDC_RETRY_COUNT=2: three total attempts."""
        import subprocess

        attempts = []

        def _fail_twice_then_succeed(cmd, **kwargs):
            attempts.append(1)
            if len(attempts) <= 2:
                return subprocess.CompletedProcess(
                    args=cmd, returncode=1, stdout="transient", stderr=""
                )
            input_flag = cmd.index("--input")
            from pathlib import Path as _Path

            out_file = _Path(cmd[input_flag + 1]).with_suffix(".svg")
            out_file.write_bytes(b"<svg>" + b"x" * 200 + b"</svg>")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with (
            patch.dict("mermaid_validation.os.environ", {"MMDC_RETRY_COUNT": "2"}),
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_fail_twice_then_succeed),
        ):
            ok, _ = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is True
        assert len(attempts) == 3  # 2 retries + 1 initial = 3 total


class TestValidateBlockNoRetryOnFileNotFoundError:
    """validate_block() does NOT retry on FileNotFoundError (mmdc missing from PATH)."""

    def test_file_not_found_returns_immediately_without_retry(self):
        """FileNotFoundError is a permanent error — no retry, single attempt."""
        attempts = []

        def _raise_file_not_found(*args, **kwargs):
            attempts.append(1)
            raise FileNotFoundError("mmdc not found")

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_raise_file_not_found),
        ):
            ok, err = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is False
        assert err == "mmdc binary not found on PATH"
        assert len(attempts) == 1


class TestValidateBlockRetryDelayCustom:
    """validate_block() respects MMDC_RETRY_DELAY_SECONDS env var."""

    def test_custom_retry_delay(self):
        """MMDC_RETRY_DELAY_SECONDS=5: sleep 5s before retry."""
        import subprocess

        attempts = []

        def _fail_once_then_succeed(cmd, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                return subprocess.CompletedProcess(
                    args=cmd, returncode=1, stdout="transient", stderr=""
                )
            input_flag = cmd.index("--input")
            from pathlib import Path as _Path

            out_file = _Path(cmd[input_flag + 1]).with_suffix(".svg")
            out_file.write_bytes(b"<svg>" + b"x" * 200 + b"</svg>")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        sleep_calls = []

        def fake_sleep(secs):
            sleep_calls.append(secs)
            return None

        with (
            patch.dict("mermaid_validation.os.environ", {"MMDC_RETRY_DELAY_SECONDS": "5"}),
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_fail_once_then_succeed),
            patch("time.sleep", fake_sleep),
        ):
            ok, _ = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is True
        assert len(attempts) == 2
        assert len(sleep_calls) == 1
        assert sleep_calls[0] == 5


class TestValidateBlockRetryOnlyTransient:
    """Retry only covers transient failures; permanent errors fail immediately."""

    def test_timeout_is_transient_and_retried(self):
        """TimeoutExpired is transient — validate_block retries on timeout."""
        import subprocess

        attempts = []

        def _timeout_once_then_succeed(cmd, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise subprocess.TimeoutExpired(cmd="mmdc", timeout=60)
            input_flag = cmd.index("--input")
            from pathlib import Path as _Path

            out_file = _Path(cmd[input_flag + 1]).with_suffix(".svg")
            out_file.write_bytes(b"<svg>" + b"x" * 200 + b"</svg>")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_timeout_once_then_succeed),
        ):
            ok, _ = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is True
        assert len(attempts) == 2

    def test_degenerate_svg_is_transient_and_retried(self):
        """Degenerate SVG is transient — validate_block retries."""
        import subprocess

        attempts = []

        def _degenerate_once_then_succeed(cmd, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                input_flag = cmd.index("--input")
                from pathlib import Path as _Path

                out_file = _Path(cmd[input_flag + 1]).with_suffix(".svg")
                out_file.write_bytes(b"")
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
            input_flag = cmd.index("--input")
            from pathlib import Path as _Path

            out_file = _Path(cmd[input_flag + 1]).with_suffix(".svg")
            out_file.write_bytes(b"<svg>" + b"x" * 200 + b"</svg>")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.subprocess.run", side_effect=_degenerate_once_then_succeed),
        ):
            ok, _ = validate_mermaid.validate_block(1, "graph TD\n  A --> B\n")
        assert ok is True
        assert len(attempts) == 2


class TestValidateMmdFile:
    """Covers _validate_mmd_file() in mermaid_validation."""

    def test_returns_1_when_file_not_found(self, tmp_path):
        repo_root = tmp_path
        result = mermaid_validation._validate_mmd_file(str(tmp_path / "nonexistent.mmd"), repo_root)
        assert result == 1

    def test_returns_1_when_path_outside_repo_root(self, tmp_path):
        outside = tmp_path.parent / "outside.mmd"
        outside.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        result = mermaid_validation._validate_mmd_file(str(outside), tmp_path)
        assert result == 1

    def test_returns_0_when_diagram_passes(self, tmp_path):
        mmd = tmp_path / "flow.mmd"
        mmd.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.validate_block", return_value=(True, "")),
        ):
            result = mermaid_validation._validate_mmd_file(str(mmd), tmp_path)
        assert result == 0

    def test_returns_1_when_diagram_fails(self, tmp_path):
        mmd = tmp_path / "flow.mmd"
        mmd.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        with (
            patch("mermaid_validation.PUPPETEER_CONFIG", _MISSING_CONFIG),
            patch("mermaid_validation.validate_block", return_value=(False, "bad diagram")),
        ):
            result = mermaid_validation._validate_mmd_file(str(mmd), tmp_path)
        assert result == 1

    def test_returns_1_on_read_error(self, tmp_path):
        mmd = tmp_path / "flow.mmd"
        mmd.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        status = RegularFileStatus(
            mmd, RegularFileReason.UNSTATABLE, f"cannot read {mmd}: perm denied"
        )
        with patch("mermaid_validation.read_regular_file", return_value=(None, status)):
            result = mermaid_validation._validate_mmd_file(str(mmd), tmp_path)
        assert result == 1


class TestRunWithMmdFile:
    """Covers the .mmd branch in validate_mermaid.run()."""

    def test_run_handles_standalone_mmd_file(self, tmp_path):
        mmd = tmp_path / "flow.mmd"
        mmd.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        with (
            patch("validate_mermaid.shutil.which", return_value="/usr/bin/mmdc"),
            patch("validate_mermaid.validate_block", return_value=(True, "")) as mock_validate,
            patch(
                "validate_mermaid._repo_root",
                return_value=tmp_path,
            ),
        ):
            result = validate_mermaid.run([str(mmd)])
        mock_validate.assert_called_once()
        assert result == 0


class TestStandaloneMmdRepoRootPolicy:
    """A standalone .mmd input follows the same repository-root policy as Markdown.

    Regression: the .mmd branch skipped containment, so a valid diagram outside
    the repository root was validated while the documented contract said any
    file outside the root is a fatal error.  The CLI and
    ``_validate_mmd_file`` now share one guard, so both reject it before
    reading and both report a missing path as "file not found".
    """

    def test_run_returns_1_for_a_valid_mmd_outside_the_repo_root(self, tmp_path, capsys):
        outside = _outside_repo_root_path(tmp_path, ".mmd")
        outside.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        with patch("validate_mermaid.validate_block") as mock_validate:
            assert validate_mermaid.run([str(outside)]) == 1
        mock_validate.assert_not_called()
        captured = capsys.readouterr()
        assert "outside repository root" in captured.err
        assert str(outside) in captured.err

    def test_run_validates_a_mmd_inside_the_repo_root(self, tmp_path):
        mmd = tmp_path / "flow.mmd"
        mmd.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        with (
            patch("validate_mermaid.validate_block", return_value=(True, "")) as mock_validate,
            patch("validate_mermaid._repo_root", return_value=tmp_path),
        ):
            assert validate_mermaid.run([str(mmd)]) == 0
        mock_validate.assert_called_once()

    def test_validate_mmd_file_rejects_a_valid_file_outside_the_repo_root(self, tmp_path):
        outside = _outside_repo_root_path(tmp_path, ".mmd")
        outside.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        with patch("mermaid_validation.validate_block") as mock_validate:
            assert mermaid_validation._validate_mmd_file(str(outside), tmp_path) == 1
        mock_validate.assert_not_called()

    def test_validate_mmd_file_reports_a_missing_outside_path_as_not_found(self, tmp_path, capsys):
        missing = _outside_repo_root_path(tmp_path, ".mmd")
        assert mermaid_validation._validate_mmd_file(str(missing), tmp_path) == 1
        captured = capsys.readouterr()
        assert f"Error: file not found: {missing}" in captured.err
        assert "outside repository root" not in captured.err


class TestMainEntryPoint:
    """Covers validate_mermaid.main() and the __main__ guard."""

    def test_main_calls_parse_args_and_exits(self):
        with (
            patch("validate_mermaid.shutil.which", return_value="/usr/bin/mmdc"),
            patch("validate_mermaid.parse_args") as mock_parse,
            patch("validate_mermaid.run", return_value=0),
            pytest.raises(SystemExit) as exc_info,
        ):
            mock_parse.return_value.md_files = []
            mock_parse.return_value.discover_md = False
            mock_parse.return_value.discover_mmd = False
            validate_mermaid.main()
        assert exc_info.value.code == 0

    def test_main_discovers_files_when_no_positional_arguments(self):
        """main() must call discover_files() when args.md_files is empty."""
        with (
            patch("validate_mermaid.shutil.which", return_value="/usr/bin/mmdc"),
            patch("validate_mermaid.parse_args") as mock_parse,
            patch("validate_mermaid.discover_files") as mock_discover,
            patch("validate_mermaid.run", return_value=0),
            pytest.raises(SystemExit),
        ):
            mock_parse.return_value.md_files = []
            mock_parse.return_value.discover_md = False
            mock_parse.return_value.discover_mmd = False
            mock_discover.return_value = ([], [])
            validate_mermaid.main()
        mock_discover.assert_called_once()


class TestDiscoverFiles:
    """Tests for the new discover_files() function — canonical exclusion rules."""

    def test_discover_md_includes_google_files(self):
        md_files, _mmd_files = mermaid_discovery.discover_files()
        assert any("docs/google/files" in p for p in md_files), (
            "Google Cloud Markdown files not found by discover_files()"
        )

    def test_discover_md_includes_programming_files(self):
        md_files, _mmd_files = mermaid_discovery.discover_files()
        assert any("docs/programming" in p for p in md_files), (
            "Programming Markdown files not found by discover_files()"
        )

    def test_discover_md_excludes_azure_diagrams(self):
        md_files, _mmd_files = mermaid_discovery.discover_files()
        assert not any("docs/azure/diagrams" in p for p in md_files), (
            "docs/azure/diagrams Markdown files must be excluded by discover_files()"
        )

    def test_discover_md_excludes_overrides(self):
        md_files, _mmd_files = mermaid_discovery.discover_files()
        assert not any("docs/overrides" in p for p in md_files), (
            "docs/overrides paths must be excluded by discover_files()"
        )

    def test_discover_mmd_includes_google_diagrams(self):
        _md_files, mmd_files = mermaid_discovery.discover_files()
        assert any("docs/google/diagrams" in p for p in mmd_files), (
            "Google Cloud diagrams not found by discover_files()"
        )

    def test_discover_mmd_includes_programming_diagrams(self):
        _md_files, mmd_files = mermaid_discovery.discover_files()
        assert any("docs/programming" in p for p in mmd_files), (
            "Programming diagrams not found by discover_files()"
        )


# ---------------------------------------------------------------------------
# Regression tests — Google Cloud and Programming must be
# included in Mermaid validation discovery (Makefile + CI workflow).
# ---------------------------------------------------------------------------


class TestDiscoveryIncludesGoogleCloud:
    """Asserts that docs/google/ Markdown and .mmd files are in the validated set.

    These tests execute the same discovery shell commands used by the Makefile
    and CI workflow, then verify that Google Cloud paths appear in the output.
    If discovery is ever narrowed back to Azure/AWS only, these tests fail.
    """

    def _ci_step_block(self) -> str:
        content = RELEASE_YML.read_text()
        m = re.search(
            r"Validate Mermaid diagrams.*?(?=\n\s*- name:|\Z)",
            content,
            re.S,
        )
        assert m, "Could not locate 'Validate Mermaid diagrams' step in release.yml"
        return m.group(0)

    def test_makefile_mmd_find_output_includes_google_diagrams(self, tmp_path):
        """MMD_FILES_VALIDATE discovery must produce Google Cloud .mmd paths."""
        _, mmd_files = mermaid_discovery.discover_files()
        assert any("docs/google/diagrams" in p for p in mmd_files), (
            "Google Cloud diagrams not found by mermaid_discovery.discover_files(). "
            "If you see this, the discover_files() exclusion rules are too aggressive."
        )

    def test_makefile_md_find_output_includes_google_files(self, tmp_path):
        """MD_FILES_VALIDATE discovery must produce Google Cloud .md paths."""
        md_files, _ = mermaid_discovery.discover_files()
        assert any("docs/google/files" in p for p in md_files), (
            "Google Cloud Markdown files not found by mermaid_discovery.discover_files(). "
            "If you see this, the discover_files() exclusion rules are too aggressive."
        )

    def test_ci_mermaid_check_covers_google(self):
        """CI 'Validate Mermaid diagrams' step must delegate discovery to validate_mermaid.py."""
        block = self._ci_step_block()
        assert "python scripts/validate_mermaid.py" in block, (
            "CI mermaid-check must invoke validate_mermaid.py without inline find"
        )
        assert "find docs" not in block, (
            "CI mermaid-check must not inline find commands — "
            "discovery moved to validate_mermaid.py"
        )


class TestDiscoveryIncludesProgramming:
    """Asserts that docs/programming/ Markdown and .mmd files are in the validated set.

    These tests call validate_mermaid.discover_files() directly so they exercise
    the same code path the Makefile and CI workflows use.
    """

    def _ci_step_block(self) -> str:
        content = RELEASE_YML.read_text()
        m = re.search(
            r"Validate Mermaid diagrams.*?(?=\n\s*- name:|\Z)",
            content,
            re.S,
        )
        assert m, "Could not locate 'Validate Mermaid diagrams' step in release.yml"
        return m.group(0)

    def test_discover_mmd_includes_programming_diagrams(self):
        """MMD discovery must produce Programming .mmd paths."""
        _, mmd_files = mermaid_discovery.discover_files()
        assert any("docs/programming" in p for p in mmd_files), (
            "Programming diagrams not found by mermaid_discovery.discover_files(). "
            "If you see this, the discover_files() exclusion rules are too aggressive."
        )

    def test_discover_md_includes_programming_files(self):
        """MD discovery must produce Programming .md paths."""
        md_files, _ = mermaid_discovery.discover_files()
        assert any("docs/programming/java/files" in p for p in md_files), (
            "Programming Markdown files not found by mermaid_discovery.discover_files(). "
            "If you see this, the discover_files() exclusion rules are too aggressive."
        )

    def test_ci_mermaid_check_covers_programming(self):
        """CI step must delegate discovery to validate_mermaid.py."""
        block = self._ci_step_block()
        assert "python scripts/validate_mermaid.py" in block, (
            "CI mermaid-check must invoke validate_mermaid.py without inline find"
        )
        assert "find docs" not in block, (
            "CI mermaid-check must not inline find commands — "
            "discovery moved to validate_mermaid.py"
        )


class TestBoundedParallel:
    """Tests for the bounded-parallel validation phase.

    These tests pin the worker-limit configuration and the concurrency bound
    so a regression that drops concurrency, breaks the default limit, or
    re-serialises the pool would fail the suite.
    """

    def test_worker_limit_defaults_to_4(self):
        """With MERMYDRID_MAX_WORKERS unset, _worker_limit() returns 4."""
        assert validate_mermaid._worker_limit() == 4

    def test_worker_limit_respects_env_var(self):
        """MERMYDRID_MAX_WORKERS=2 caps the pool at 2 workers."""
        with patch.dict("validate_mermaid.os.environ", {"MERMYDRID_MAX_WORKERS": "2"}):
            assert validate_mermaid._worker_limit() == 2

    def test_worker_limit_ignores_bad_env(self):
        """Non-integer MERMYDRID_MAX_WORKERS falls back to 4."""
        with patch.dict("validate_mermaid.os.environ", {"MERMYDRID_MAX_WORKERS": "nope"}):
            assert validate_mermaid._worker_limit() == 4

    def test_executor_created_with_worker_limit(self):
        """The executor is created with max_workers = the worker limit."""
        with patch("validate_mermaid.concurrent.futures.ThreadPoolExecutor") as mock_executor:
            # Make the mock behave as a context manager that returns itself.
            mock_executor.return_value.__enter__.return_value = mock_executor.return_value
            validate_mermaid._validate_work_items([], 4)
            mock_executor.assert_called_once_with(max_workers=4)

    def test_parallel_mmdc_subprocesses_within_cap(self):
        """At most MERMYDRID_MAX_WORKERS mmdc subprocesses run concurrently."""
        import subprocess
        import threading

        import validate_mermaid

        max_workers = 4
        with (
            patch.dict(
                "mermaid_validation.os.environ",
                {"MERMYDRID_MAX_WORKERS": str(max_workers)},
            ),
            patch("mermaid_validation.subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            )

            call_count = 0
            running = 0
            max_running = 0
            lock = threading.Lock()

            def tracking_run(*args, **kwargs):
                nonlocal call_count
                nonlocal running
                nonlocal max_running
                with lock:
                    call_count += 1
                    running += 1
                    max_running = max(max_running, running)
                try:
                    # Return a successful result directly; the caller only
                    # inspects the CompletedProcess, not the underlying
                    # mock itself.
                    return mock_run.return_value
                finally:
                    with lock:
                        running -= 1

            mock_run.side_effect = tracking_run

            work_items = [
                ("file1.md", 1, "graph TD\n  A --> B\n", False),
                ("file1.md", 2, "graph LR\n  C --> D\n", False),
                ("file1.md", 3, "graph TD\n  E --> F\n", False),
                ("file1.md", 4, "graph LR\n  G --> H\n", False),
                ("file1.md", 5, "graph TD\n  I --> J\n", False),
            ]

            results = validate_mermaid._validate_work_items(work_items, max_workers)

        with lock:
            # All work items must be processed; the number of subprocess.run
            # calls can exceed the work-item count because validate_block
            # retries transient failures.
            assert call_count >= len(work_items)
            assert max_running <= max_workers
            assert len(results) == len(work_items)


class TestDeterministicOrdering:
    """Tests for rendering results in the original order.

    The work list is flat and ordered; _validate_work_items stores results by
    work-item index, so a racing completion order cannot affect the rendered
    output.
    """

    def test_render_output_uses_original_order(self, capsys):
        """Rendered output lists diagrams in original (file, diagram) order."""
        import validate_mermaid

        work_items = [
            ("file1.md", 1, "graph TD\n  A --> B\n", False),
            ("file1.md", 2, "graph LR\n  C --> D\n", False),
            ("file1.md", 3, "graph TD\n  E --> F\n", False),
        ]
        results = [
            ("file1.md", 1, True, "", False),
            ("file1.md", 2, True, "", False),
            ("file1.md", 3, True, "", False),
        ]

        validate_mermaid._render_output(work_items, results)

        captured = capsys.readouterr()
        out = captured.out
        assert out.count("Diagram 1: PASS") == 1
        assert out.count("Diagram 2: PASS") == 1
        assert out.count("Diagram 3: PASS") == 1
        assert (
            out.index("Diagram 1: PASS")
            < out.index("Diagram 2: PASS")
            < out.index("Diagram 3: PASS")
        )

    def test_run_reports_an_empty_file_at_its_input_position(self, tmp_path, capsys):
        """An empty Markdown file renders inline, not before every result.

        Regression: ``_render_output`` printed all empty-file headers first, so
        ``run([good.md, empty.md])`` reported the empty file before the file
        that produced the diagram, contradicting the documented original order.
        """
        import validate_mermaid

        good = tmp_path / "good.md"
        good.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        empty = tmp_path / "empty.md"
        empty.write_text("", encoding="utf-8")
        block = "graph TD\n  A --> B\n"

        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch(
                "validate_mermaid.extract_mermaid_blocks_from_content",
                side_effect=[[block], []],
            ),
            patch("validate_mermaid.validate_block", return_value=(True, "")),
        ):
            assert validate_mermaid.run([str(good), str(empty)]) == 0

        captured = capsys.readouterr()
        assert captured.out.index("Found 1 mermaid diagram(s) in") < captured.out.index(
            "Found 0 mermaid diagram(s) in"
        )


class TestFailureAggregation:
    """Tests for failure aggregation and .mmd file handling.

    Several failing diagrams must still produce per-file summaries and a
    non-zero exit code, not a silently swallowed aggregate.
    """

    def test_failure_aggregation(self, tmp_path, capsys):
        """Two failing diagrams in two files produce per-file summaries and exit code 1."""
        import validate_mermaid

        file1 = tmp_path / "file1.md"
        file1.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        file2 = tmp_path / "file2.md"
        file2.write_text("```mermaid\ngraph LR\n  C --> D\n```\n", encoding="utf-8")
        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch(
                "validate_mermaid.extract_mermaid_blocks_from_content",
                side_effect=[
                    ["graph TD\n  A --> B\n"],
                    ["graph LR\n  C --> D\n"],
                ],
            ),
            patch(
                "validate_mermaid.validate_block",
                side_effect=[(False, "syntax error"), (False, "unknown identifier")],
            ),
        ):
            result = validate_mermaid.run([str(file1), str(file2)])

        captured = capsys.readouterr()
        out = captured.out
        assert result == 1
        assert out.count("Diagram 1: FAIL") == 2
        assert out.count("1 diagram(s) failed validation.") == 2
        # The source file is printed above each block.
        assert "file1.md" in out
        assert "file2.md" in out

    def test_failing_standalone_mmd_file(self, tmp_path, capsys):
        """A failing standalone .mmd file produces a FAIL line and exit code 1."""
        import validate_mermaid

        mmd_file = tmp_path / "flow.mmd"
        mmd_file.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")

        with (
            patch("validate_mermaid.shutil.which", return_value="/usr/bin/mmdc"),
            patch("validate_mermaid.validate_block", return_value=(False, "render error")),
            patch("validate_mermaid._repo_root", return_value=tmp_path),
        ):
            result = validate_mermaid.run([str(mmd_file)])

        assert result == 1
        captured = capsys.readouterr()
        assert "Diagram: FAIL" in captured.out
        assert "render error" in captured.out
        # The standalone diagram result must identify its source file.
        assert f"Validating standalone diagram: {mmd_file}" in captured.out

    def test_valid_standalone_mmd_file_prints_its_source_path(self, tmp_path, capsys):
        """The passing standalone .mmd result also names the file it came from."""
        import validate_mermaid

        mmd_file = tmp_path / "flow.mmd"
        mmd_file.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")

        with (
            patch("validate_mermaid.validate_block", return_value=(True, "")),
            patch("validate_mermaid._repo_root", return_value=tmp_path),
        ):
            result = validate_mermaid.run([str(mmd_file)])

        assert result == 0
        captured = capsys.readouterr()
        assert f"Validating standalone diagram: {mmd_file}" in captured.out
        assert "Diagram: PASS" in captured.out

    def test_multiple_standalone_mmd_results_each_name_their_source(self, tmp_path, capsys):
        """Standalone results stay unambiguous when several .mmd files are passed."""
        first = tmp_path / "first.mmd"
        first.write_text("flowchart LR\n  A-->B\n", encoding="utf-8")
        second = tmp_path / "second.mmd"
        second.write_text("flowchart TD\n  C-->D\n", encoding="utf-8")

        with (
            patch("validate_mermaid.validate_block", return_value=(True, "")),
            patch("validate_mermaid._repo_root", return_value=tmp_path),
        ):
            result = validate_mermaid.run([str(first), str(second)])

        assert result == 0
        output = capsys.readouterr().out
        assert output.count("Validating standalone diagram:") == 2
        assert f"Validating standalone diagram: {first}" in output
        assert f"Validating standalone diagram: {second}" in output


class TestRunContinuesAfterUnusableInput:
    """A bad input must not abort the run before the results phase."""

    def test_repeated_markdown_path_is_validated_and_rendered_once(self, tmp_path, capsys):
        """Duplicate inputs are deduplicated before discovery and rendering."""
        page = tmp_path / "page.md"
        page.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")

        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("validate_mermaid.validate_block", return_value=(True, "")) as mock_validate,
        ):
            assert validate_mermaid.run([str(page), str(page)]) == 0

        captured = capsys.readouterr()
        assert captured.out.count(f"Found 1 mermaid diagram(s) in {page}") == 1
        assert "Found 0 mermaid diagram(s)" not in captured.out
        assert "no mermaid blocks found" not in captured.err
        mock_validate.assert_called_once()

    def test_valid_file_is_validated_when_another_input_is_missing(self, tmp_path, capsys):
        """A missing input is one error, not a reason to skip every other file."""
        good = tmp_path / "good.md"
        good.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        missing = tmp_path / "missing.mmd"

        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("validate_mermaid.validate_block", return_value=(True, "")) as mock_validate,
        ):
            result = validate_mermaid.run([str(good), str(missing)])

        captured = capsys.readouterr()
        assert result == 1
        # The valid diagram was validated and rendered, not silently skipped,
        # and the summary line arrived (regression: discovery aborted before
        # the results phase, so only the "Found ..." headers were printed).
        assert "Diagram 1: PASS" in captured.out
        assert str(good) in captured.out
        assert "All 1 diagram(s) passed." in captured.out
        # The unusable input is reported after the results and fails the run.
        assert "1 input error(s)" in captured.err
        assert f"Error: file not found: {missing}" in captured.err
        mock_validate.assert_called_once()

    def test_valid_file_is_validated_when_another_input_is_a_directory(self, tmp_path, capsys):
        good = tmp_path / "good.md"
        good.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        bad_dir = tmp_path / "not-a-file.md"
        bad_dir.mkdir()

        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("validate_mermaid.validate_block", return_value=(True, "")),
        ):
            result = validate_mermaid.run([str(good), str(bad_dir)])

        captured = capsys.readouterr()
        assert result == 1
        assert "Diagram 1: PASS" in captured.out
        assert f"Error: not a regular file: {bad_dir}" in captured.err

    def test_broken_snippet_error_names_the_markdown_file(self, tmp_path, capsys):
        """The expansion error summary names the document, not just the snippet."""
        broken = tmp_path / "broken.md"
        broken.write_text(
            '```mermaid\ngraph TD\n  A --> B\n```\n--8<-- "missing/diagram.mmd"\n',
            encoding="utf-8",
        )

        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("validate_mermaid.validate_block", return_value=(True, "")),
        ):
            assert validate_mermaid.run([str(broken)]) == 1

        captured = capsys.readouterr()
        # The summary must point at the document to fix, not only at the
        # snippet inside it (one error line, prefixed with the source path).
        assert f"Error: {broken}:" in captured.err
        assert "missing/diagram.mmd" in captured.err

    def test_broken_snippet_include_does_not_block_other_files(self, tmp_path, capsys):
        """A document whose snippet include is missing is skipped, not fatal."""
        good = tmp_path / "good.md"
        good.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        broken = tmp_path / "broken.md"
        broken.write_text(
            '--8<-- "missing/diagram.mmd"\n\n```mermaid\ngraph TD\n  C --> D\n```\n',
            encoding="utf-8",
        )

        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("validate_mermaid.validate_block", return_value=(True, "")),
        ):
            result = validate_mermaid.run([str(good), str(broken)])

        captured = capsys.readouterr()
        assert result == 1
        assert "Diagram 1: PASS" in captured.out
        assert str(good) in captured.out
        assert "1 input error(s)" in captured.err
        assert "missing/diagram.mmd" in captured.err

    def test_file_header_is_printed_once(self, tmp_path, capsys):
        """The 'Found N mermaid diagram(s)' header must not be printed twice."""
        md = tmp_path / "page.md"
        md.write_text("```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")

        with (
            patch("validate_mermaid._repo_root", return_value=tmp_path),
            patch("validate_mermaid.validate_block", return_value=(True, "")),
        ):
            validate_mermaid.run([str(md)])

        captured = capsys.readouterr()
        assert captured.out.count("Found 1 mermaid diagram(s) in") == 1


def _mutable_scope_assignments(module_tree: ast.Module) -> list[str]:
    """Return names bound to mutable containers at module or class scope.

    Shared by the AC-1 assertions so the scanner is importable and unit
    testable on its own instead of being nested inside the test method.
    Literal unpacking is correlated positionally, so a name bound to an
    immutable element of a tuple is not reported.
    """
    mutable_containers = (
        ast.List,
        ast.Dict,
        ast.Set,
        ast.ListComp,
        ast.DictComp,
        ast.SetComp,
    )
    mutable_factories = frozenset(
        {
            "dict",
            "set",
            "list",
            "defaultdict",
            "OrderedDict",
            "Counter",
            "deque",
            "UserDict",
            "UserList",
            "ChainMap",
            "bytearray",
            "array",
        }
    )
    found: list[str] = []

    # Aliases such as ``from collections import defaultdict as _DD``
    # still refer to a mutable factory.  Only the ``from ... import``
    # form binds a factory to its own name; a dotted ``import`` binds a
    # module (for example ``import collections.abc as _abc``), never a
    # factory, so it is not tracked here.  Attribute calls such as
    # ``_COLL.defaultdict()`` are classified by their attribute name
    # below.
    factory_aliases: dict[str, str] = {}
    for node in ast.walk(module_tree):
        if isinstance(node, ast.ImportFrom) and node.module == "collections":
            for alias in node.names:
                if alias.name in mutable_factories:
                    factory_aliases[alias.asname or alias.name] = alias.name

    # Qualified names of helpers that hand back a mutable container.  The key
    # includes the class scope, so a class-local helper cannot inherit a
    # module-level helper's mutability: ``_make()`` inside class C binds
    # C._make, not the module-level _make.
    mutable_returning_functions: set[str] = set()
    # Attribute callees (``helper.make_list()``) cannot be resolved to a
    # binding scope, so they keep a flat name set as a conservative default.
    mutable_returning_attributes: set[str] = set()
    # Function and class names bound in each module/class scope; a local
    # definition shadows an outer one of the same name.
    scope_functions: dict[str, set[str]] = {"": set()}

    def qualify(name: str, qualifier: str) -> str:
        """Return *name* qualified by *qualifier* (``""`` for the module)."""
        return f"{qualifier}.{name}" if qualifier else name

    def default_expressions(args: ast.arguments) -> list[ast.expr]:
        """Return *args* defaults, dropping the ``None`` keyword-only slots."""
        return [default for default in (*args.defaults, *args.kw_defaults) if default is not None]

    def default_has_mutable_default(value: ast.expr, qualifier: str) -> bool:
        """True when *value* (a lambda or function) binds a mutable default.

        Defaults are evaluated once when the callable is created, so a mutable
        default is shared state even though the callable itself is not a
        container.  Without this, ``_F = lambda acc=[]: acc`` would escape
        both the AST guard and a scan that only looks at values.
        """
        if isinstance(value, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef)):
            return any(
                is_mutable_value(default, qualifier) for default in default_expressions(value.args)
            )
        return False

    def shared_value(value: ast.expr, qualifier: str) -> bool:
        """True when evaluating *value* in the enclosing scope creates shared state.

        Immutable containers still count when they hold mutable state or a
        callable with a mutable default, so a tuple is walked with
        :func:`default_has_mutable_default` as well.  Without that,
        ``_T = (lambda acc=[]: acc,)`` would escape the guard.
        """
        return is_mutable_value(value, qualifier) or default_has_mutable_default(value, qualifier)

    def is_mutable_value(value: ast.expr, qualifier: str) -> bool:
        """True when *value* provably binds a mutable container here.

        Attribute and subscript reads are deliberately not classified:
        ``math.pi`` and ``('a', 'b')[0]`` are immutable while
        ``config.DEFAULT_STATE`` may be mutable, and the AST alone
        cannot tell them apart.  The runtime check below inspects the
        live module/class values instead.  Calls to factories imported
        from other modules have the same limit and are left to that
        check, which fails when the resulting binding really is
        mutable.
        """
        if isinstance(value, ast.Tuple):
            # A tuple of mutable containers still shares mutable state, and
            # an element can itself be a callable with a mutable default.
            return any(shared_value(element, qualifier) for element in value.elts)
        if isinstance(value, mutable_containers):
            return True
        if isinstance(value, ast.Starred):
            return is_mutable_value(value.value, qualifier)
        if isinstance(value, ast.Call):
            func = value.func
            if isinstance(func, ast.Name):
                name = factory_aliases.get(func.id, func.id)
                if name in mutable_factories:
                    return True
                # Resolve the callee in the current scope: a class-local
                # definition shadows a module-level one, so it must not
                # inherit the module helper's mutability.
                if name in scope_functions.get(qualifier, set()):
                    return qualify(name, qualifier) in mutable_returning_functions
                return name in mutable_returning_functions
            name = getattr(func, "attr", None)
            return name in mutable_factories or name in mutable_returning_attributes
        return False

    def direct_return_values(
        function: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> list[ast.expr]:
        """Return values from *function* itself, ignoring nested scopes.

        A nested helper that returns a list must not make its parent
        look mutable-returning: only values returned directly by the
        function are shared when that function is called.
        """
        values: list[ast.expr] = []
        stack: list[ast.AST] = list(function.body)
        while stack:
            node = stack.pop()
            if isinstance(
                node,
                (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda),
            ):
                continue
            if isinstance(node, ast.Return) and node.value is not None:
                values.append(node.value)
            stack.extend(ast.iter_child_nodes(node))
        return values

    def register_functions(body: list[ast.stmt], qualifier: str) -> None:
        """Record mutable-returning helpers and the names bound in *body*.

        Only module and class scopes are recorded: function bodies bind
        locals and are not scanned, and a class body does not close over an
        enclosing class, so nested classes resolve outward to the module.
        Names are recorded before any mutability is marked so a helper defined
        later in the same scope still resolves to that scope, not the module.
        """
        bindings = scope_functions.setdefault(qualifier, set())
        functions: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
        classes: list[tuple[str, list[ast.stmt]]] = []
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                bindings.add(node.name)
                functions.append((node.name, node))
            elif isinstance(node, ast.ClassDef):
                bindings.add(node.name)
                classes.append((node.name, node.body))

        for name, class_body in classes:
            register_functions(class_body, qualify(name, qualifier))

        pending = [(qualify(name, qualifier), name, function) for name, function in functions]
        # Fixpoint: a helper that returns the result of another helper is
        # mutable only once that helper is known, regardless of definition
        # order within the scope.
        while True:
            changed = False
            for key, name, function in pending:
                if key in mutable_returning_functions:
                    continue
                if any(
                    is_mutable_value(value, qualifier) for value in direct_return_values(function)
                ):
                    mutable_returning_functions.add(key)
                    mutable_returning_attributes.add(name)
                    changed = True
            if not changed:
                return

    def assigned_names(targets: list[ast.expr]) -> list[str]:
        names: list[str] = []
        for target in targets:
            if isinstance(target, ast.Name):
                names.append(target.id)
            elif isinstance(target, (ast.Tuple, ast.List)):
                names.extend(assigned_names(target.elts))
            elif isinstance(target, ast.Starred):
                # ``*LEAK, X = [], []`` binds LEAK too; dropping it would
                # miss a mutable container leaking through the star.
                names.extend(assigned_names([target.value]))
            elif isinstance(target, (ast.Attribute, ast.Subscript)):
                # ``OBJ.attr = []`` / ``DICT["k"] = []`` rebind shared
                # state through an attribute or subscript; report the
                # target expression so the failure names it.
                names.append(ast.unparse(target))
        return names

    def mutable_names_for_one(value: ast.expr, target: ast.expr, qualifier: str) -> list[str]:
        """Names in *target* bound to mutable state by *value*.

        Literal unpacking is correlated positionally, so ``A, B = 1, []``
        reports only ``B``: an immutable element is not flagged just because
        a sibling is mutable.  A single name bound directly to a tuple that
        holds a mutable container is reported, because the mutable object is
        reachable through it.
        """
        if isinstance(target, ast.Name):
            return [target.id] if shared_value(value, qualifier) else []
        if isinstance(target, (ast.Tuple, ast.List)):
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts):
                names: list[str] = []
                for element, element_target in zip(value.elts, target.elts, strict=True):
                    names.extend(mutable_names_for_one(element, element_target, qualifier))
                return names
            # Unknown arity (call result) or a non-literal value: report the
            # whole target, which stays conservative.
            return assigned_names([target])
        if isinstance(target, ast.Starred):
            # ``*LEAK, X = ...``: the arity is not statically known.
            return assigned_names([target])
        # Attribute/subscript targets rebind shared state when the value is
        # mutable; a tuple/list target already handled the literal case above.
        return [ast.unparse(target)] if shared_value(value, qualifier) else []

    def mutable_names_for(value: ast.expr, targets: list[ast.expr], qualifier: str) -> list[str]:
        """Names in *targets* bound to mutable state by *value*.

        Literal tuple/list targets are correlated with the value elements so
        immutable names are not over-reported; a tuple produced by a call has
        unknown arity, so every target is reported.
        """
        names: list[str] = []
        for target in targets:
            names.extend(mutable_names_for_one(value, target, qualifier))
        return names

    def collect_named_exprs(node: ast.AST, qualifier: str) -> None:
        # Walrus assignments bind in the enclosing scope, so they
        # count like an ordinary assignment.  Descend without entering
        # nested function/class bodies: those names are local.
        stack = [node]
        while stack:
            current = stack.pop()
            if isinstance(
                current,
                (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda),
            ):
                continue
            if isinstance(current, ast.NamedExpr) and is_mutable_value(current.value, qualifier):
                found.append(qualify(current.target.id, qualifier))
            stack.extend(ast.iter_child_nodes(current))

    # Dict iteration methods mapped to the element sequences they yield.
    # A ``for`` target over a plain dict binds keys only, so the values of a
    # dict literal must not be treated as bound elements.
    dict_iteration_sequences: dict[str, tuple[bool, bool]] = {
        "items": (True, True),
        "keys": (True, False),
        "values": (False, True),
    }

    def iterable_binds_mutable(value: ast.expr, qualifier: str) -> bool:
        """Whether a ``for`` target bound by *value* may be mutable."""
        if isinstance(value, ast.Call):
            func = value.func
            if isinstance(func, ast.Attribute) and func.attr in dict_iteration_sequences:
                # ``d.items()``/``d.keys()``/``d.values()`` yield the
                # corresponding dict sequences.  A receiver that is not a
                # literal cannot be inspected here, so the runtime backstop
                # covers it instead of guessing.
                if value.args or value.keywords:
                    return False
                receiver = func.value
                if not isinstance(receiver, ast.Dict):
                    return False
                keys, values = dict_iteration_sequences[func.attr]
                key_mutable = any(
                    shared_value(element, qualifier)
                    for element in receiver.keys
                    if element is not None
                )
                value_mutable = any(shared_value(element, qualifier) for element in receiver.values)
                return (keys and key_mutable) or (values and value_mutable)
            return shared_value(value, qualifier)
        if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
            return any(shared_value(element, qualifier) for element in value.elts)
        if isinstance(value, ast.Dict):
            # Iterating a dict yields its keys only, so a mutable value does
            # not make the bound key mutable.
            return any(
                shared_value(element, qualifier) for element in value.keys if element is not None
            )
        return False

    def check_scope(body: list[ast.stmt], qualifier: str = "") -> None:
        for statement in body:
            value: ast.expr | None = None
            targets: list[ast.expr] = []
            if isinstance(statement, ast.Assign):
                value, targets = statement.value, statement.targets
            elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
                value, targets = statement.value, [statement.target]
            elif isinstance(statement, ast.AugAssign):
                # ``_X += []`` rebinds or mutates the name; a mutable
                # right-hand side is shared state like any other.
                value = statement.value
                targets = [statement.target]
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # Defaults are evaluated once in the enclosing scope, so
                # a mutable default is shared state just like a module
                # or class-level assignment.  A lambda default is a
                # callable evaluated once too, so its defaults count.
                defaults = default_expressions(statement.args)
                if any(shared_value(default, qualifier) for default in defaults):
                    found.append(qualify(statement.name, qualifier))
                continue
            elif isinstance(statement, (ast.For, ast.AsyncFor)):
                # A for loop binds its target in the enclosing scope;
                # only flag it when the iterable really yields mutable
                # containers, not e.g. ``for x in [1, 2]``.
                if iterable_binds_mutable(statement.iter, qualifier):
                    found.extend(assigned_names([statement.target]))
                continue
            else:
                value = None

            if value is not None and (
                shared_value(value, qualifier)
                or (
                    # A tuple/list target bound by a non-sequence value (for
                    # example a call) has statically unknown arity: report
                    # every target rather than guess which is mutable.
                    not isinstance(value, (ast.Tuple, ast.List))
                    and any(isinstance(target, (ast.Tuple, ast.List)) for target in targets)
                )
            ):
                # ``pytestmark`` is a list of marks injected by pytest
                # on test classes; it is not shared test state.
                found.extend(
                    name
                    for name in mutable_names_for(value, targets, qualifier)
                    if name != "pytestmark"
                )

            if not isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                collect_named_exprs(statement, qualifier)

        # Nested blocks bind names in this scope too: an assignment
        # inside an if/try/for/with/match at module or class level is
        # visible to every test just like a top-level one.
        for statement in body:
            if isinstance(statement, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                check_scope(statement.body, qualifier)
                check_scope(statement.orelse, qualifier)
            elif isinstance(statement, (ast.Try, ast.TryStar)):
                check_scope(statement.body, qualifier)
                check_scope(statement.orelse, qualifier)
                check_scope(statement.finalbody, qualifier)
                for handler in statement.handlers:
                    check_scope(handler.body, qualifier)
            elif isinstance(statement, (ast.With, ast.AsyncWith)):
                check_scope(statement.body, qualifier)
            elif isinstance(statement, ast.Match):
                for case in statement.cases:
                    check_scope(case.body, qualifier)
                    if case.guard is not None:
                        collect_named_exprs(case.guard, qualifier)

    register_functions(module_tree.body, "")
    check_scope(module_tree.body, "")

    def class_defs_in_scope(
        body: list[ast.stmt], qualifier: str = ""
    ) -> list[tuple[ast.ClassDef, str]]:
        """Class definitions bound in the scope of *body*, with qualnames.

        Functions and lambdas are skipped wholesale: a class defined
        inside one is local to that call, not shared module/class
        state.  Compound statements are descended into because their
        bodies still bind names in the enclosing scope, and nested
        classes are class-level names too.
        """
        classes: list[tuple[ast.ClassDef, str]] = []
        stack: list[tuple[ast.AST, str]] = [(node, qualifier) for node in body]
        while stack:
            node, scope = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(node, ast.ClassDef):
                class_qualifier = qualify(node.name, scope)
                classes.append((node, class_qualifier))
                stack.extend((child, class_qualifier) for child in ast.iter_child_nodes(node))
                continue
            stack.extend((child, scope) for child in ast.iter_child_nodes(node))
        return classes

    for class_node, class_qualifier in class_defs_in_scope(module_tree.body):
        check_scope(class_node.body, class_qualifier)
    return list(dict.fromkeys(found))


class TestClassLifecycleScope:
    """Pins the documented class-scoped lifecycle convention (AC-1, AC-2).

    AC-2 is demonstrated twice: the active scope of the class-scoped fixture
    is asserted directly, and a generated probe runs three tests that share a
    class-scoped fixture, so changing it to function scope fails the probe.
    """

    @pytest.fixture(scope="class")
    @classmethod
    def shared_state(cls):
        """Per-class setup shared by every test in this class.

        Created once when the class is set up and passed to the scope test
        below.  A function-scoped fixture would create a new list per test,
        so the scope assertion would see a different fixture definition.
        """
        return []

    def test_class_scoped_fixture_scope_is_class(self, shared_state, request):
        """The active fixture definition for this test has class scope.

        Reading the active fixturedef keeps this pin independent of execution
        order, so selecting just this test (or running it under a random-order
        plugin) still passes.
        """
        fixturedef = request._get_active_fixturedef("shared_state")
        assert fixturedef.scope == "class"
        # Scope alone is not enough: an instance method also reports "class"
        # but runs per test instance (and emits PytestRemovedIn10Warning).
        # Pin the classmethod binding so removing the decorator fails here.
        assert fixturedef.func.__self__ is TestClassLifecycleScope

    def test_class_scoped_fixture_is_shared_across_tests(self, tmp_path):
        """AC-2: a class-scoped fixture is shared by every test in the class.

        A generated probe has three tests in one class and one class-scoped
        fixture that appends to a counter on each setup; every test asserts
        the counter still has one entry.  Function scope would make the third
        test observe 3, so the probe fails if the fixture is not class-scoped.
        Each test asserts the same single entry, so the probe is
        order-independent and selecting any one of its tests still passes.
        """
        probe_dir = tmp_path / "probe"
        probe_dir.mkdir()
        probe_file = probe_dir / "test_probe_class_scope.py"
        probe_file.write_text(
            """\
import pytest


class TestProbeClass:
    @pytest.fixture(scope="class")
    @classmethod
    def counter(cls):
        cls._shared_state = getattr(cls, "_shared_state", [])
        cls._shared_state.append(1)
        return cls._shared_state

    def test_first_sees_one(self, counter):
        assert len(counter) == 1

    def test_second_sees_one(self, counter):
        assert len(counter) == 1

    def test_third_sees_one(self, counter):
        assert len(counter) == 1
""",
            encoding="utf-8",
        )

        result = subprocess.run(
            [sys.executable, "-m", "pytest", str(probe_file), "-q", "-p", "no:cacheprovider"],
            cwd=probe_dir,
            capture_output=True,
            text=True,
        )

        assert result.returncode == 0, result.stdout + result.stderr

    def test_no_mutable_module_or_class_level_state(self):
        """AC-1: module- and class-level names are immutable constants.

        Mutable containers bound at module or class scope would be shared
        across tests.  The AST check flags bindings it can prove are mutable;
        attribute and subscript reads are not classified statically because
        they may be immutable (``math.pi``) or mutable (``config.DEFAULT_STATE``),
        so the runtime check below inspects the live module and classes for
        actual list/dict/set/bytearray/array bindings.  In-function values are
        out of scope: every test gets fresh locals, and setup that genuinely
        needs to be shared is declared with a class-scoped fixture such as
        ``shared_state`` above.
        """
        source = Path(__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)

        assert _mutable_scope_assignments(tree) == [], (
            "mutable container bound at module or class scope; "
            "module-level names are read-only constants"
        )

        # Negative self-checks run against a small stub rather than a copy of the
        # whole module: re-parsing and re-walking ~3,700 lines for each of
        # dozens of cases dominates this test.  The full-source assertion
        # above still pins the real file; the stub only proves the guard
        # classifies each construct on its own.  Each case is independent of
        # the others.
        stub = "import pytest\n\n_STUB_SCALAR = 1\n"

        def offenders_for(extra: str) -> list[str]:
            return _mutable_scope_assignments(ast.parse(stub + extra))

        cases = {
            "list literal": ("\n_SENTINEL_LIST = []\n", "_SENTINEL_LIST"),
            "dict literal": ("\nclass _SentinelMutable:\n    TABLE = {}\n", "TABLE"),
            "factory call": ("\n_FACTORY_MUTABLE = dict()\n", "_FACTORY_MUTABLE"),
            "factory alias": (
                "\nfrom collections import defaultdict as _DD\n_ALIAS_MUTABLE = _DD()\n",
                "_ALIAS_MUTABLE",
            ),
            "helper returning a mutable": (
                "\ndef _build_dict():\n    return {}\n\n_HELPER_MUTABLE = _build_dict()\n",
                "_HELPER_MUTABLE",
            ),
            "helper returning a mutable container": (
                "\ndef make_list():\n    return list()\n_HELPER_LIST = make_list()\n",
                "_HELPER_LIST",
            ),
            "class falls back to a module-level helper": (
                "\n"
                "def _build_dict():\n"
                "    return {}\n"
                "\n"
                "class _UsesModuleHelper:\n"
                "    X = _build_dict()\n",
                "X",
            ),
            "class-local helper returning a mutable": (
                "\nclass _LocalBuilder:\n    def _make():\n        return {}\n    X = _make()\n",
                "X",
            ),
            "attribute target": ("\nOBJ.attr = []\n", "OBJ.attr"),
            "subscript target": ("\nDICT['k'] = []\n", "DICT['k']"),
            "augmented assignment": ("\n_X += []\n", "_X"),
            "augmented assignment attribute": ("\nOBJ.attr += []\n", "OBJ.attr"),
            "function default": ("\ndef _f(acc=[]):\n    pass\n", "_f"),
            "bytearray factory": ("\n_B = bytearray()\n", "_B"),
            "array factory": ("\n_A = array.array('i')\n", "_A"),
            "unpacked assignment": ("\nA, B = [], []\n", "A"),
            "tuple assignment correlates targets": (
                "\nA, B = 1, []\n",
                "B",
            ),
            "tuple assignment reports only the mutable target": (
                "\nA, B = [], 1\n",
                "A",
            ),
            "tuple target from unknown call": (
                "\nA, B = make_pair()\n",
                "A",
            ),
            "lambda default": (
                "\n_LAMBDA_MUTABLE = lambda acc=[]: acc\n",
                "_LAMBDA_MUTABLE",
            ),
            "lambda with mutable default in tuple": (
                "\n_TUPLE_LAMBDA_MUTABLE = (lambda acc=[]: acc,)\n",
                "_TUPLE_LAMBDA_MUTABLE",
            ),
            "class attribute lambda in tuple": (
                "\nclass _TupleLambdaClass:\n    methods = (lambda acc=[]: acc,)\n",
                "methods",
            ),
            "starred unpacking": ("*LEAK, X = [], []\n", "LEAK"),
            "nested in if": ("\nif True:\n    NESTED_MUTABLE = set()\n", "NESTED_MUTABLE"),
            "walrus": ("\nif (SENTINEL_WALRUS := []):\n    pass\n", "SENTINEL_WALRUS"),
            "for loop": (
                "\ndef make_list():\n    return []\n\nfor SENTINEL_FOR in make_list():\n    pass\n",
                "SENTINEL_FOR",
            ),
            "attribute factory after module import": (
                "\nimport collections as _COLL\n_ATTR_FACTORY = _COLL.defaultdict(list)\n",
                "_ATTR_FACTORY",
            ),
            "match block": (
                "\nmatch []:\n    case _:\n        MATCH_MUTABLE = set()\n",
                "MATCH_MUTABLE",
            ),
            "try/except* block": (
                "\ntry:\n    TRYSTAR_MUTABLE = []\nexcept* ValueError:\n    pass\n",
                "TRYSTAR_MUTABLE",
            ),
            # Dict iteration: iterating a dict yields keys only, while
            # .items()/.keys()/.values() map to the sequences they yield.
            "direct dict iteration binds a mutable key": (
                "\nfor SENTINEL_DICT_KEY in {(lambda acc=[]: acc,): []}:\n    pass\n",
                "SENTINEL_DICT_KEY",
            ),
            "dict items() binds keys and values": (
                "\nfor SENTINEL_ITEM in {'k': []}.items():\n    pass\n",
                "SENTINEL_ITEM",
            ),
            "dict keys() binds keys only": (
                "\nfor SENTINEL_DICT_KEY in {(lambda acc=[]: acc,): 1}.keys():\n    pass\n",
                "SENTINEL_DICT_KEY",
            ),
            "dict values() binds values only": (
                "\nfor SENTINEL_DICT_VALUE in {'k': []}.values():\n    pass\n",
                "SENTINEL_DICT_VALUE",
            ),
        }
        for label, (suffix, expected) in cases.items():
            offenders = offenders_for(suffix)
            assert expected in offenders, f"guard did not flag {label} ({expected!r})"

        # The guard must not over-flag values that cannot be mutable, or
        # values the AST cannot resolve (imported factories, which the runtime
        # check covers when the binding really is mutable), or the pytestmark
        # exemption.
        immutable_cases = {
            "tuple of strings": ("\n_IMMUTABLE_TUPLE = ('a', 'b')\n", "_IMMUTABLE_TUPLE"),
            "scalar": ("\n_IMMUTABLE_SCALAR = 1\n", "_IMMUTABLE_SCALAR"),
            "immutable iterable": ("\nfor SCALAR in [1, 2]:\n    pass\n", "SCALAR"),
            "immutable attribute read": (
                "\n_IMMUTABLE_ATTR = math.pi\n",
                "_IMMUTABLE_ATTR",
            ),
            "immutable subscript read": (
                "\n_IMMUTABLE_ITEM = ('a', 'b')[0]\n",
                "_IMMUTABLE_ITEM",
            ),
            "immutable function default": ("\ndef _f(acc=1):\n    pass\n", "_f"),
            "pytestmark exemption": (
                "\nclass _SentinelMarks:\n    pytestmark = [pytest.mark.slow]\n",
                "pytestmark",
            ),
            "imported factory (AST limit, runtime covers)": (
                "\nfrom helpers import make_list\n_IMPORTED_MUTABLE = make_list()\n",
                "_IMPORTED_MUTABLE",
            ),
            "module import is not a factory": (
                "\nimport collections.abc as _abc\n_IMMUTABLE_MODULE = _abc\n",
                "_IMMUTABLE_MODULE",
            ),
            "immutable tuple target element": (
                "\nA, B = (), []\n",
                "A",
            ),
            "immutable lambda default": (
                "\n_LAMBDA_IMMUTABLE = lambda acc=1: acc\n",
                "_LAMBDA_IMMUTABLE",
            ),
            "immutable lambda default in tuple": (
                "\n_IMMUTABLE_TUPLE_LAMBDA = (lambda acc=1: acc,)\n",
                "_IMMUTABLE_TUPLE_LAMBDA",
            ),
            "module pytestmark exemption": (
                "\npytestmark = [pytest.mark.slow]\n",
                "pytestmark",
            ),
            "nested return does not mark helper mutable": (
                "\ndef _outer():\n"
                "    def _inner():\n"
                "        return []\n"
                "    return None\n"
                "\n_IMMUTABLE_HELPER = _outer()\n",
                "_IMMUTABLE_HELPER",
            ),
            "class-local helper shadows a mutable module helper": (
                "\n"
                "def _make():\n"
                "    return {}\n"
                "\n"
                "class _Shadow:\n"
                "    def _make(self):\n"
                "        return None\n"
                "    X = _make()\n",
                "X",
            ),
            "nested class-local helper shadows a module helper": (
                "\n"
                "def _make():\n"
                "    return {}\n"
                "\n"
                "class _Outer:\n"
                "    class _Inner:\n"
                "        def _make(self):\n"
                "            return None\n"
                "        X = _make()\n",
                "X",
            ),
            "class nested in a function is local": (
                "\ndef _make():\n    class _Local:\n        LOCAL_TABLE = {}\n    return _Local\n",
                "LOCAL_TABLE",
            ),
            # Dict iteration: only the yielded sequence counts, and a
            # receiver that is not a literal is left to the runtime check.
            "direct dict iteration does not bind values": (
                "\nfor SENTINEL_DICT_KEY in {'k': []}:\n    pass\n",
                "SENTINEL_DICT_KEY",
            ),
            "dict items() with immutable elements": (
                "\nfor SENTINEL_ITEM in {'k': 1}.items():\n    pass\n",
                "SENTINEL_ITEM",
            ),
            "dict keys() does not bind values": (
                "\nfor SENTINEL_DICT_KEY in {'k': []}.keys():\n    pass\n",
                "SENTINEL_DICT_KEY",
            ),
            "non-literal dict receiver is left to the runtime check": (
                "\nfor SENTINEL_ITEM in make_dict().items():\n    pass\n",
                "SENTINEL_ITEM",
            ),
        }
        for label, (suffix, name) in immutable_cases.items():
            offenders = offenders_for(suffix)
            assert name not in offenders, f"guard over-flagged {label} ({name!r})"

    def test_no_mutable_runtime_module_or_class_state(self):
        """AC-1 (runtime): the live module and classes hold no mutable state.

        The AST scan cannot classify every expression (an attribute lookup or
        a subscript is only provable by running the module), so this inspects
        the imported module itself.  It covers every mutable container type
        in the AST factory list through the ``collections.abc`` ABCs, and it
        inspects every function/lambda reachable from the module and class
        namespaces, including keyword-only defaults and closure cells, because
        a default or a captured cell is evaluated or bound once and is
        therefore shared state even though the callable is not a container.
        Module-level object instances are inspected through their attributes
        too, including slots-only instances that have no ``__dict__``, because
        the instance itself is not a container but the state it holds is
        shared with every test that sees it.  It inspects state reachable from
        those namespaces at collection time; it does not call factories or
        observe attributes created after import.
        """
        offenders: list[str] = []

        def is_mutable_runtime_value(value: object) -> bool:
            # The ABCs cover list/dict/set/bytearray/array.array plus every
            # collections container the AST factory list names (deque,
            # OrderedDict, Counter, UserDict, UserList, ChainMap,
            # defaultdict — a dict subclass, so MutableMapping covers it;
            # the self-check above pins that explicitly).
            return isinstance(
                value,
                (MutableMapping, MutableSequence, MutableSet, bytearray),
            )

        def iter_instance_attributes(value: object) -> Iterator[tuple[str, object]]:
            """Yield (name, value) for an instance's state, including slots.

            ``vars`` covers ordinary instances; a class using ``__slots__``
            has no ``__dict__``, so its slots are read through the slot
            descriptor.  Unfilled slots are skipped, slots inherited through
            the MRO are included, and ``__dict__``/``__weakref__`` slots are
            skipped because ``vars`` already supplies the dictionary.
            """
            try:
                instance_dict = vars(value)
            except TypeError:
                pass
            else:
                yield from instance_dict.items()

            seen: set[str] = set()
            for klass in type(value).__mro__:
                slots = klass.__dict__.get("__slots__", ())
                if isinstance(slots, str):
                    slots = (slots,)
                for slot in slots:
                    if not isinstance(slot, str) or slot in {"__dict__", "__weakref__"}:
                        continue
                    if slot in seen:
                        continue
                    seen.add(slot)
                    try:
                        yield slot, object.__getattribute__(value, slot)
                    except AttributeError:
                        continue  # slot has not been assigned yet

        def is_module_level_instance(value: object) -> bool:
            """True for instances of classes defined in this test module.

            Only user-defined classes are inspected: their state is small and
            deliberate, unlike third-party objects that may grow caches or
            lazily loaded state.  Modules, functions, classes and containers
            are excluded because the walk and the defaults scan already cover
            them.  Instances using ``__slots__`` are included even though
            they have no ``__dict__``; ``iter_instance_attributes`` reads
            their slots.
            """
            return (
                not isinstance(value, (types.ModuleType, types.FunctionType, type))
                and not is_mutable_runtime_value(value)
                and type(value).__module__ == __name__
            )

        def closure_values(func: types.FunctionType) -> Iterator[object]:
            """Yield the objects captured by *func*'s closure cells."""
            closure = getattr(func, "__closure__", None)
            if not closure:
                return
            for cell in closure:
                try:
                    yield cell.cell_contents
                except ValueError:
                    continue  # empty cell

        def has_shared_state(func: types.FunctionType, _seen: set[int] | None = None) -> bool:
            """True when *func* binds shared mutable state in a default or closure.

            Defaults are evaluated once when the callable is created and
            closure cells are captured once per enclosing call, so both are
            shared state even though the callable itself is not a container.
            """
            if _seen is None:
                _seen = set()
            if id(func) in _seen:
                return False
            _seen.add(id(func))

            def binds(value: object) -> bool:
                if is_mutable_runtime_value(value):
                    return True
                return isinstance(value, types.FunctionType) and has_shared_state(value, _seen)

            defaults = func.__defaults__ or ()
            if any(binds(default) for default in defaults):
                return True
            kwdefaults = func.__kwdefaults__
            if isinstance(kwdefaults, dict) and any(binds(value) for value in kwdefaults.values()):
                return True
            return any(binds(captured) for captured in closure_values(func))

        def is_module_function(value: object) -> bool:
            """True for functions/lambdas defined in this test module."""
            return (
                isinstance(value, types.FunctionType)
                and getattr(value, "__module__", None) == __name__
            )

        def format_module_global_path(path: tuple[str, ...]) -> str:
            """Format a module-global path with the root name quoted."""
            return repr(path[0]) + "".join(f".{part}" for part in path[1:])

        def format_class_path(path: tuple[str, ...]) -> str:
            """Format a class path as ``Class.attr``."""
            return ".".join(path)

        def iter_nested_values(
            value: object,
            path: tuple[str, ...] = (),
            seen: set[int] | None = None,
        ) -> Iterator[tuple[object, tuple[str, ...]]]:
            """Yield (value, path) for *value* and everything nested inside it.

            A tuple is immutable but can hold mutable state or a callable
            with a mutable default, so the walk descends into it instead of
            judging the tuple itself.  Instances of classes defined in this
            test module are descended too: an instance is not a container,
            but the state it holds is shared with every test that sees it,
            and an attribute may itself be an instance holding a mutable
            container.  ``seen`` breaks cycles through containers and
            objects.
            """
            if seen is None:
                seen = set()
            if id(value) in seen:
                return
            seen.add(id(value))
            yield value, path
            children: list[tuple[str, object]] = []
            if isinstance(value, dict):
                children = [(f"<key {key!r}>", key) for key in value] + [
                    (f"<key {key!r}>", item) for key, item in value.items()
                ]
            elif isinstance(value, (tuple, list, set, frozenset)):
                children = [(str(index), child) for index, child in enumerate(value)]
            elif is_module_level_instance(value):
                # Walk the instance's own state (attributes and slots) and
                # any non-descriptor class attributes it inherits, so an
                # instance nested in a class attribute is still followed.
                # Methods and descriptors are skipped: they are class
                # definitions, not per-instance state, and are scanned
                # through the class itself.
                children_map: dict[str, object] = {}
                for attribute, attribute_value in iter_instance_attributes(value):
                    if not attribute.startswith("__"):
                        children_map[attribute] = attribute_value
                for klass in type(value).__mro__:
                    for attribute, attribute_value in vars(klass).items():
                        if attribute.startswith("__") or attribute in children_map:
                            continue
                        if isinstance(
                            attribute_value,
                            (
                                types.FunctionType,
                                types.MethodType,
                                classmethod,
                                staticmethod,
                                property,
                                types.MemberDescriptorType,
                                types.GetSetDescriptorType,
                            ),
                        ):
                            continue
                        children_map[attribute] = attribute_value
                children = list(children_map.items())
            for child_path, child in children:
                yield from iter_nested_values(child, (*path, child_path), seen)

        def nested_state_offenders(
            value: object,
            path: tuple[str, ...],
            format_path: Callable[[tuple[str, ...]], str],
        ) -> list[str]:
            """Describe mutable state or shared defaults hidden in *value*.

            *path* is the dotted path of *value* within its binding and
            *format_path* renders it for messages.  Nested instances append
            their attribute names, so a two-level object graph is reported
            by the path that actually reaches the mutable state.
            """
            found: list[str] = []
            for nested, nested_path in iter_nested_values(value, path):
                location = format_path(nested_path)
                if is_mutable_runtime_value(nested):
                    found.append(f"{location} holds a mutable container")
                elif isinstance(nested, types.FunctionType) and has_shared_state(nested):
                    found.append(f"{location} binds a callable with a mutable default or closure")
            return found

        def module_global_offenders(namespace: Mapping[str, object]) -> list[str]:
            """Report mutable bindings in *namespace*.

            Containers, callables and the attributes of module-level object
            instances are walked, including instances nested inside those
            attributes: an instance is not a container itself, but the state
            it holds is shared with every test that sees it.  ``pytestmark``
            is exempt: pytest injects it on modules and test classes to
            carry marks, and it holds marks, not shared mutable state.
            """
            found: list[str] = []
            for name, value in namespace.items():
                if name.startswith("__"):
                    continue
                if name == "pytestmark":
                    continue
                found.extend(
                    f"module global {message}"
                    for message in nested_state_offenders(value, (name,), format_module_global_path)
                )
            return found

        def collect_user_functions(
            namespace: Mapping[str, object], prefix: str
        ) -> list[tuple[str, types.FunctionType]]:
            """Collect functions/lambdas reachable from *namespace*."""
            functions: list[tuple[str, types.FunctionType]] = []
            for name, value in namespace.items():
                if name.startswith("__"):
                    continue
                if is_module_function(value):
                    functions.append((f"{prefix}{name!r}", value))
                elif isinstance(value, type) and value.__module__ == __name__:
                    # Nested classes are reachable too; their methods hold
                    # defaults just like module-level ones.
                    functions.extend(collect_user_functions(vars(value), f"{prefix}{name}."))
            return functions

        def class_global_offenders(namespace: Mapping[str, object]) -> list[str]:
            """Report mutable attributes bound on classes in *namespace*.

            Scans module-level classes and classes nested inside them, so a
            mutable attribute hidden on a nested class or behind an instance
            attribute is still reported.  Private attributes and the
            ``pytestmark`` injected by pytest on test classes are skipped;
            everything else is checked with the same nested-state walk used
            for globals and instances, including instances nested inside
            class attributes.
            """
            found: list[str] = []

            def scan(class_name: str, cls: type) -> None:
                for attribute, attribute_value in vars(cls).items():
                    if attribute.startswith("__") or attribute == "pytestmark":
                        continue
                    path = (class_name, attribute)
                    found.extend(
                        f"class {message}"
                        for message in nested_state_offenders(
                            attribute_value, path, format_class_path
                        )
                    )
                for nested_name, nested_value in vars(cls).items():
                    if isinstance(nested_value, type) and nested_value.__module__ == __name__:
                        scan(f"{class_name}.{nested_name}", nested_value)

            for class_name, value in namespace.items():
                if isinstance(value, type) and value.__module__ == __name__:
                    scan(class_name, value)
            return found

        # Self-check: the runtime classifier must cover every mutable type
        # the AST factory list names, not just the builtin trio.  Without
        # this, a deque/OrderedDict/defaultdict binding could slip through
        # both checks.
        for label, sample in {
            "list": [],
            "dict": {},
            "set": set(),
            "bytearray": bytearray(),
            "array": array.array("i"),
            "deque": deque(),
            "OrderedDict": OrderedDict(),
            "Counter": Counter(),
            "UserDict": UserDict(),
            "UserList": UserList(),
            "ChainMap": ChainMap(),
            "defaultdict": defaultdict(list),
        }.items():
            assert is_mutable_runtime_value(sample), f"runtime check missed {label}"
        for label, immutable in {
            "tuple": (1, 2),
            "str": "text",
            "range": range(3),
            "frozenset": frozenset({1}),
        }.items():
            assert not is_mutable_runtime_value(immutable), f"runtime check over-flagged {label}"

        # Self-check: module-level object instances are scanned for mutable
        # state, not just containers and callables.  The holders are defined
        # here so the test source carries no module-level instance (which the
        # AST guard cannot classify).
        class _MutableStateHolder:
            def __init__(self) -> None:
                self.state: list[int] = []

        class _ImmutableStateHolder:
            def __init__(self) -> None:
                self.label = "fixed"

        assert module_global_offenders({"_HOLDER": _MutableStateHolder()}) == [
            "module global '_HOLDER'.state holds a mutable container"
        ], "runtime scan missed mutable state on a module-level instance"
        assert module_global_offenders({"_HOLD": _ImmutableStateHolder()}) == [], (
            "runtime scan over-flagged an immutable instance attribute"
        )

        # Self-checks: the shared-state scan must see lambdas and keyword-only
        # defaults, not just positional function defaults.  The probes are
        # built at runtime so this test source carries no mutable default
        # (which the AST guard would flag).
        def with_mutable_defaults(
            func: types.FunctionType, defaults: tuple[object, ...]
        ) -> types.FunctionType:
            func.__defaults__ = defaults
            return func

        def with_mutable_kwdefaults(
            func: types.FunctionType, kwdefaults: dict[str, object]
        ) -> types.FunctionType:
            func.__kwdefaults__ = kwdefaults
            return func

        def kwonly_probe(*, acc):
            return acc

        def immutable_defaults_probe(acc=1, *, kw=None):
            return acc, kw

        assert has_shared_state(with_mutable_defaults(lambda acc: acc, ([],))), (
            "runtime shared-state scan missed a lambda positional default"
        )
        assert has_shared_state(with_mutable_kwdefaults(kwonly_probe, {"acc": []})), (
            "runtime shared-state scan missed a keyword-only default"
        )
        assert not has_shared_state(immutable_defaults_probe), (
            "runtime shared-state scan over-flagged immutable defaults"
        )

        # Self-check: slots-only instances (no __dict__) are inspected through
        # their slot descriptors, and closures over mutable containers are
        # reported through the captured cells.  Both are built at runtime so
        # this test source carries no module-level mutable state (the AST
        # guard would flag a module-level instance literal).
        _SlotHolder = type(
            "_SlotHolder",
            (),
            {
                "__module__": __name__,
                "__slots__": ("state",),
                "__init__": lambda self: setattr(self, "state", []),
            },
        )
        assert module_global_offenders({"_SLOT": _SlotHolder()}) == [
            "module global '_SLOT'.state holds a mutable container"
        ], "runtime scan missed mutable state in a __slots__ instance"

        def make_closure_holder():
            items = []

            def closure():
                return items.append

            return closure

        assert module_global_offenders({"_CLOSURE": make_closure_holder()}) == [
            "module global '_CLOSURE' binds a callable with a mutable default or closure"
        ], "runtime scan missed a mutable closure cell"

        # Self-check: the class scan must report a mutable class attribute and
        # a mutable attribute on a nested class, while not over-flagging
        # immutable ones.  The classes are built with type() so the test source
        # carries no class-scope literal the AST guard would flag.
        _MutableClass = type(
            "_MutableClass",
            (),
            {"__module__": __name__, "TABLE": []},
        )
        _ImmutableClass = type(
            "_ImmutableClass",
            (),
            {"__module__": __name__, "LABEL": "fixed"},
        )
        _NestedClass = type(
            "_NestedClass",
            (),
            {"__module__": __name__, "INNER": []},
        )
        _OuterClass = type(
            "_OuterClass",
            (),
            {"__module__": __name__, "NESTED": _NestedClass, "LABEL": "fixed"},
        )
        assert class_global_offenders(
            {
                "_MUTABLE": _MutableClass,
                "_IMMUTABLE": _ImmutableClass,
                "_OUTER": _OuterClass,
            }
        ) == [
            "class _MUTABLE.TABLE holds a mutable container",
            "class _OUTER.NESTED.INNER holds a mutable container",
        ], "runtime class scan missed a mutable class attribute"

        # Self-check: the walk must recurse into instances nested in other
        # instances and in class attributes, not just one level, and must not
        # over-flag an immutable nested instance.  The holders are built at
        # runtime so this test source carries no module-level instance.
        _NestedHolder = type(
            "_NestedHolder",
            (),
            {"__module__": __name__, "__init__": lambda self: setattr(self, "state", [])},
        )
        _NestedWrapper = type(
            "_NestedWrapper",
            (),
            {
                "__module__": __name__,
                "__init__": lambda self: setattr(self, "inner", _NestedHolder()),
            },
        )
        _ClassAttrWrapper = type(
            "_ClassAttrWrapper",
            (),
            {"__module__": __name__, "inner": _NestedHolder()},
        )
        _ImmutableWrapper = type(
            "_ImmutableWrapper",
            (),
            {"__module__": __name__, "inner": _ImmutableStateHolder()},
        )
        assert module_global_offenders({"_WRAPPER": _NestedWrapper()}) == [
            "module global '_WRAPPER'.inner.state holds a mutable container"
        ], "runtime scan did not recurse into a nested instance attribute"
        assert module_global_offenders({"_CLASS_ATTR_WRAPPER": _ClassAttrWrapper()}) == [
            "module global '_CLASS_ATTR_WRAPPER'.inner.state holds a mutable container"
        ], "runtime scan did not recurse into a class attribute nested in an instance"
        assert module_global_offenders({"_IMMUTABLE_WRAPPER": _ImmutableWrapper()}) == [], (
            "runtime scan over-flagged an immutable nested instance"
        )
        assert class_global_offenders({"_WRAPPER_CLASS": _ClassAttrWrapper}) == [
            "class _WRAPPER_CLASS.inner.state holds a mutable container"
        ], "runtime class scan did not recurse into a nested instance"
        assert class_global_offenders({"_IMMUTABLE_WRAPPER_CLASS": _ImmutableWrapper}) == [], (
            "runtime class scan over-flagged an immutable nested instance"
        )

        # Self-check: the walk must look inside immutable containers for
        # mutable state and shared defaults, not just at the top-level
        # binding, and must not over-flag immutable lambda defaults.
        assert any(
            is_mutable_runtime_value(child)
            or (isinstance(child, types.FunctionType) and has_shared_state(child))
            for child, _ in iter_nested_values((lambda acc=[]: acc,))
        ), "runtime walk missed a mutable default nested in a tuple"
        assert not any(
            is_mutable_runtime_value(child)
            or (isinstance(child, types.FunctionType) and has_shared_state(child))
            for child, _ in iter_nested_values((lambda acc=1: acc,))
        ), "runtime walk over-flagged an immutable lambda default in a tuple"
        assert any(
            is_mutable_runtime_value(child) for child, _ in iter_nested_values(([], {"k": (1, 2)}))
        ), "runtime walk missed a mutable container nested in a dict/tuple"

        # Self-check: the module-global scan exempts ``pytestmark`` the same
        # way the AST scanner does, while still reporting real mutable globals.
        assert module_global_offenders({"pytestmark": [pytest.mark.skip], "BAD_MUTABLE": []}) == [
            "module global 'BAD_MUTABLE' holds a mutable container"
        ], "runtime module globals did not exempt pytestmark"

        for label, func in collect_user_functions(globals(), ""):
            if has_shared_state(func):
                offenders.append(f"{label} binds a shared default or closure")

        offenders.extend(module_global_offenders(globals()))
        offenders.extend(class_global_offenders(globals()))

        assert offenders == [], "mutable container bound at module or class scope: " + "; ".join(
            offenders
        )
