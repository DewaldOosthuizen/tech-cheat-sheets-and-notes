"""Filesystem predicates shared by the Mermaid tooling.

The validator has to answer one question in several places — "may this path be
read as a file?" — and every caller must get the same answer.  Keeping the rule
in one module means a future policy change (for example refusing to follow
symlinks, or resolving paths strictly) cannot drift between the discovery,
validation and CLI layers.
"""

import errno
import os
import stat
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class RegularFileReason(Enum):
    """Why a path is or is not a regular file.

    ``NOT_FOUND`` is deliberately separate from ``UNSTATABLE``: callers treat
    a missing optional input differently from a stat failure (a missing
    Puppeteer config is skipped silently, while an EACCES/ELOOP/null-byte
    failure is warned about), so branching on the reason is more accurate than
    lumping both into "cannot stat".
    """

    OK = "ok"
    NOT_FOUND = "not_found"
    NOT_REGULAR = "not_regular"
    UNSTATABLE = "unstatable"


@dataclass(frozen=True)
class RegularFileStatus:
    """Structured outcome of :func:`check_regular_file`.

    *reason* is the machine-readable decision; *detail* is the same text
    :func:`regular_file_error` would return (None when the path is a regular
    file).  Callers branch on *reason* and format *detail* only for output.
    """

    path: str | Path
    reason: RegularFileReason
    detail: str | None


def _stat(path: str | Path) -> os.stat_result | OSError | ValueError:
    """Stat *path*, returning the result or the exception that prevented it.

    The exception is one of ``OSError`` (missing ENOENT/ENOTDIR, inaccessible
    EACCES, symlink loop ELOOP) or ``ValueError`` (an embedded null byte).
    Callers map it to a user-facing reason rather than lumping every failure
    into "file not found", which is only accurate for ENOENT/ENOTDIR.
    """
    try:
        return os.stat(path)
    except (OSError, ValueError) as exc:
        return exc


def check_regular_file(path: str | Path) -> RegularFileStatus:
    """Stat *path* and report why it is or is not a regular file.

    This is the single source of truth for the decision: callers that must
    branch (rather than only print) compare :attr:`RegularFileStatus.reason`,
    while callers that only need a message can use :func:`regular_file_error`.
    The exception is never allowed to escape, matching the old behaviour of
    both helpers.
    """
    result = _stat(path)
    if isinstance(result, (OSError, ValueError)):
        if isinstance(result, ValueError):
            detail = f"cannot stat path: {path}: {result}"
            return RegularFileStatus(path, RegularFileReason.UNSTATABLE, detail)
        if result.errno in (errno.ENOENT, errno.ENOTDIR):
            detail = f"file not found: {path}"
            return RegularFileStatus(path, RegularFileReason.NOT_FOUND, detail)
        detail = f"cannot stat path: {path}: {result.strerror}"
        return RegularFileStatus(path, RegularFileReason.UNSTATABLE, detail)
    if stat.S_ISREG(result.st_mode):
        return RegularFileStatus(path, RegularFileReason.OK, None)
    return RegularFileStatus(path, RegularFileReason.NOT_REGULAR, f"not a regular file: {path}")


def regular_file_error(path: str | Path) -> str | None:
    """Return None when *path* is an existing regular file, else a reason.

    This is a thin formatter over :func:`check_regular_file`: the returned
    string is ready to print after "Error: " on stderr.  It distinguishes a
    missing path (including a dangling symlink) from a path that exists but is
    not a regular file (a directory, FIFO, socket or device), and reports other
    stat failures (EACCES, ELOOP, an embedded null byte) separately because
    those are neither "missing" nor "not regular".
    """
    status = check_regular_file(path)
    if status.reason is RegularFileReason.OK:
        return None
    return status.detail


def is_regular_file(path: str | Path) -> bool:
    """Return True only when *path* is an existing regular file.

    Directories, missing paths, broken symlinks and special files (FIFOs,
    sockets, devices) return False.  Symlinks are followed, so a symlink to a
    regular file returns True.  A path that cannot be stat'ed — for example
    because it is inaccessible, is a symlink loop, or contains an embedded
    null byte — also returns False rather than raising, because an unreadable
    input is a validation error, not a crash.
    """
    return check_regular_file(path).reason is RegularFileReason.OK
