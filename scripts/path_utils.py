"""Filesystem predicates shared by the Mermaid tooling.

The validator has to answer one question in several places — "may this path be
read as a file?" — and every caller must get the same answer.  Keeping the rule
in one module means a future policy change (for example refusing to follow
symlinks, or resolving paths strictly) cannot drift between the discovery,
validation and CLI layers.
"""

import os
import stat
from pathlib import Path


def _stat(path: str | Path) -> os.stat_result | None:
    """Stat *path*, returning None when it cannot be stat'ed at all.

    Missing paths, broken symlinks, permission errors and paths containing an
    embedded null byte all return None: an input that cannot be stat'ed cannot
    be a regular file.  Note that a null byte raises ValueError, not OSError.
    """
    try:
        return os.stat(path)
    except (OSError, ValueError):
        return None


def regular_file_error(path: str | Path) -> str | None:
    """Return None when *path* is an existing regular file, else a reason.

    The returned string is ready to print after "Error: " on stderr.  It
    distinguishes a missing path (including a dangling symlink) from a path
    that exists but is not a regular file (a directory, FIFO, socket or
    device), which callers cannot tell apart with a plain boolean.
    """
    st = _stat(path)
    if st is None:
        return f"file not found: {path}"
    if stat.S_ISREG(st.st_mode):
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
