#!/usr/bin/env python3
"""Validation of Mermaid diagram sources using mmdc.

Exit codes
----------
0 — All diagrams passed validation.  Also returned when a file contains no
    Mermaid blocks (a WARNING is emitted to stderr, but the absence of
    diagrams is not treated as an error).
1 — One or more diagrams failed validation, or a specified file was not found,
    is not a regular file (a directory, FIFO, socket or device), lies outside
    the repository root, or cannot be stat'ed (EACCES, ELOOP, an embedded null
    byte).
2 — ``mmdc`` is not installed or not on PATH.  Install it with:
        npm install -g @mermaid-js/mermaid-cli

Environment variables
---------------------
``PUPPETEER_CONFIG_FILE``
    Path to a Puppeteer configuration JSON file.  When it is a regular file,
    ``validate_block()`` passes ``--puppeteerConfigFile`` to ``mmdc``.  If it
    exists but is not a regular file (directory, FIFO, socket or device)
    validation fails instead of handing an unusable path to mmdc; a stat
    failure (EACCES, ELOOP, embedded null byte) or a missing path means the
    flag is omitted, with a warning for stat failures.  Defaults to
    ``<tmpdir>/puppeteer-config.json`` when unset.

``MMDC_TIMEOUT_SECONDS``
    Maximum wall-clock time (seconds) that ``validate_block()`` will wait for
    an ``mmdc`` invocation before raising ``subprocess.TimeoutExpired``.
    Defaults to ``60`` when unset.  CI environments that need more time can
    export a higher value, e.g. ``export MMDC_TIMEOUT_SECONDS=300``.

``MMDC_RETRY_COUNT``
    Maximum number of retries (in addition to the initial attempt) that
    ``validate_block()`` performs when ``mmdc`` fails transiently — e.g.
    non-zero exit code, timeout, or a degenerate (empty) SVG.  Defaults to
    ``1`` (one retry = two total attempts).  Set to ``0`` to disable
    retries entirely.  Permanent errors such as ``FileNotFoundError``
    (mmdc missing from PATH) are never retried.

``MMDC_RETRY_DELAY_SECONDS``
    Wall-clock delay (seconds) that ``validate_block()`` sleeps between
    retry attempts.  Defaults to ``2`` when unset.
"""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from path_utils import (
    RegularFileReason,
    RegularFileStatus,
    check_regular_file,
    is_regular_file,
    read_regular_file,
    resolve_regular_file_inside_repo,
)

_default_puppeteer_config = Path(tempfile.gettempdir()) / "puppeteer-config.json"
PUPPETEER_CONFIG = Path(os.environ.get("PUPPETEER_CONFIG_FILE", str(_default_puppeteer_config)))

# Minimum file size (bytes) for an SVG produced by mmdc to be considered valid.
# mmdc can return exit code 0 yet produce an empty or near-empty SVG when the
# browser render fails silently (e.g. headless Chrome crash, missing font, or
# JS error in the Mermaid render pipeline).  A valid minimal SVG — at minimum an
# XML declaration plus a root <svg> element with width/height/viewBox attributes —
# exceeds this threshold, so anything smaller is treated as degenerate.
MIN_VALID_SVG_SIZE_BYTES = 100


def validate_block(index, diagram_src, timeout: int | None = None):
    """Validate one Mermaid source by rendering it with mmdc.

    Parameters
    ----------
    index:
        1-based index of the diagram within its source file, used by callers
        for logging; this function does not log it.
    diagram_src:
        The Mermaid source to render.
    timeout:
        Per-attempt wall-clock limit in seconds.  Defaults to
        ``MMDC_TIMEOUT_SECONDS`` (60 when unset).

    Returns
    -------
    (ok, message):
        ``(True, "")`` when mmdc produced a valid SVG.  On failure
        ``(False, message)`` where *message* is mmdc's stderr/stdout, a timeout
        description, or a deterministic misconfiguration message.

    Retries
    -------
    Transient failures (non-zero exit, timeout, degenerate/empty SVG) are
    retried up to ``MMDC_RETRY_COUNT`` extra times (default 1) after
    ``MMDC_RETRY_DELAY_SECONDS`` (default 2).  A missing ``mmdc`` binary
    (``FileNotFoundError``) is permanent and is not retried.

    Fail fast
    ---------
    If ``PUPPETEER_CONFIG`` exists but is not a regular file (directory, FIFO,
    socket or device), this returns ``(False, ...)`` immediately without
    spawning mmdc.  A missing config, or one that cannot be stat'ed, is not a
    failure: mmdc runs without the config (a warning is emitted for stat
    failures).
    """
    if timeout is None:
        timeout = int(os.environ.get("MMDC_TIMEOUT_SECONDS", "60"))
    retry_count = int(os.environ.get("MMDC_RETRY_COUNT", "1"))
    retry_delay = int(os.environ.get("MMDC_RETRY_DELAY_SECONDS", "2"))
    # A non-regular Puppeteer config is a deterministic misconfiguration, so
    # fail before spawning mmdc.  The decision comes from the structured reason,
    # not from stderr text.
    config_failure = _puppeteer_config_failure(check_regular_file(PUPPETEER_CONFIG))
    if config_failure is not None:
        return False, config_failure
    last_error: str = ""
    for attempt in range(retry_count + 1):
        if attempt > 0:
            time.sleep(retry_delay)
        ok, stderr = _run_mmdc(diagram_src, timeout)
        if ok:
            return True, stderr
        last_error = stderr
        # FileNotFoundError is permanent — do not retry.
        if "mmdc binary not found on PATH" in stderr:
            return False, stderr
        # A non-regular Puppeteer config is rejected before the loop by the
        # structured check above, so no other message here is permanent.
    return False, last_error


def _puppeteer_config_failure(status: RegularFileStatus) -> str | None:
    """Return a message when *status* reports a non-regular Puppeteer config."""
    if status.reason is RegularFileReason.NOT_REGULAR:
        return f"PUPPETEER_CONFIG is not a regular file: {status.path}"
    return None


def _run_mmdc(diagram_src: str, timeout: int) -> tuple[bool, str]:
    """Run mmdc once against *diagram_src*.  Returns (ok, message)."""
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".mmd", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(diagram_src)
    tmp_path = Path(tmp.name)
    out_path = tmp_path.with_suffix(".svg")
    try:
        cmd = ["mmdc", "--input", str(tmp_path), "--output", str(out_path)]
        # Resolve the optional Puppeteer config through the shared guard: a
        # directory, FIFO, socket or device must never reach mmdc (a FIFO would
        # block, a directory would fail with a confusing error).  A missing or
        # unstat-able path simply means "no config"; a stat failure is warned
        # about rather than hidden.  The branch is selected by the structured
        # reason, not by the text of regular_file_error().
        config = check_regular_file(PUPPETEER_CONFIG)
        if config.reason is RegularFileReason.OK:
            cmd += ["--puppeteerConfigFile", str(PUPPETEER_CONFIG)]
        else:
            failure = _puppeteer_config_failure(config)
            if failure is not None:
                return False, failure
            if config.reason is RegularFileReason.UNSTATABLE:
                print(
                    f"Warning: ignoring PUPPETEER_CONFIG ({config.detail}); rendering without it",
                    file=sys.stderr,
                )
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if result.returncode == 0:
            if not is_regular_file(out_path):
                # mmdc exited 0 but did not leave a regular file at the output
                # path (a directory, FIFO or device).  That is not a silent
                # render failure, so report what actually happened instead.
                return False, f"mmdc did not produce a regular output file: {out_path}"
            if out_path.stat().st_size < MIN_VALID_SVG_SIZE_BYTES:
                return (
                    False,
                    "mmdc produced an empty/degenerate SVG (possible silent render failure)",
                )
            return True, result.stderr
        return False, result.stderr or result.stdout
    except subprocess.TimeoutExpired:
        return (False, f"mmdc timed out after {timeout} s")
    except FileNotFoundError:
        # Guard against race-condition where mmdc is removed mid-run after the which() check
        return (False, "mmdc binary not found on PATH")
    finally:
        tmp_path.unlink(missing_ok=True)
        # Leave a directory at the generated SVG name alone: unlink() would
        # raise IsADirectoryError and it is not the tool's to remove.
        if is_regular_file(out_path):
            out_path.unlink(missing_ok=True)


def _render_mmd_result(source_path: str, ok: bool, stderr: str) -> int:
    """Print a standalone .mmd result block and return its exit contribution.

    The rendering lives next to :func:`_validate_mmd_file` so the serial entry
    point and the parallel CLI renderer cannot drift apart: both call this
    helper and produce exactly the same lines.
    """
    print(f"Validating standalone diagram: {source_path}")
    if ok:
        print("  Diagram: PASS")
        return 0
    print("  Diagram: FAIL")
    if stderr:
        print(stderr)
    return 1


def _validate_mmd_file(mmd_path: str, repo_root: Path) -> int:
    """Validate a standalone .mmd file.  Returns 0 (pass) or 1 (fail).

    The file must be a regular file inside *repo_root*.  This uses the same
    guard as the CLI path for .mmd arguments, so both entry points apply one
    policy: a missing or non-regular path is reported accurately and a path
    outside the repository root is rejected before it is read.
    """
    resolved, error = resolve_regular_file_inside_repo(mmd_path, repo_root)
    if resolved is None:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    content, status = read_regular_file(resolved, allowed_root=repo_root)
    if content is None:
        print(f"Error: {status.detail}", file=sys.stderr)
        return 1
    ok, stderr = validate_block(1, content)
    return _render_mmd_result(mmd_path, ok, stderr)
