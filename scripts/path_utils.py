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
from pathlib import Path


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


def regular_file_error(path: str | Path) -> str | None:
    """Return None when *path* is an existing regular file, else a reason.

    The returned string is ready to print after "Error: " on stderr.  It
    distinguishes a missing path (including a dangling symlink) from a path
    that exists but is not a regular file (a directory, FIFO, socket or
    device), and reports other stat failures (EACCES, ELOOP, an embedded null
    byte) separately because those are neither "missing" nor "not regular".
    """
    result = _stat(path)
    if isinstance(result, (OSError, ValueError)):
        if isinstance(result, ValueError):
            return f"cannot stat path: {path}: {result}"
        if result.errno in (errno.ENOENT, errno.ENOTDIR):
            return f"file not found: {path}"
        return f"cannot stat path: {path}: {result.strerror}"
    if stat.S_ISREG(result.st_mode):
        return None
    return f"not a regular file: {path}"


def is_regular_file(path: str | Path) -> bool:
    """Return True only when *path* is an existing regular file.

    Directories, missing paths, broken symlinks and special files (FIFOs,
    sockets, devices) return False.  Symlinks are followed, so a symlink to a
    regular file returns True.  A path that cannot be stat'ed — for example
    because it is inaccessible, is a symlink loop, or contains an embedded
    null byte — also returns False rather than raising, because an unreadable
    input is a validation error, not a crash.
    """
    return regular_file_error(path) is None
