"""Filesystem predicates shared by the Mermaid tooling.

The validator has to answer one question in several places — "may this path be
read as a file?" — and every caller must get the same answer.  Keeping the rule
in one module means a future policy change (for example refusing to follow
symlinks, or resolving paths strictly) cannot drift between the discovery,
validation and CLI layers.
"""

import stat
from pathlib import Path


def is_regular_file(path: str | Path) -> bool:
    """Return True only when *path* is an existing regular file.

    Directories, missing paths, broken symlinks and special files (FIFOs,
    sockets, devices) return False.  Symlinks are followed, so a symlink to a
    regular file returns True.  A path that cannot be stat'ed — for example
    because it is inaccessible or is a symlink loop — also returns False rather
    than raising, because an unreadable input is a validation error, not a
    crash.
    """
    try:
        mode = Path(path).stat().st_mode
    except OSError:
        return False
    return stat.S_ISREG(mode)
