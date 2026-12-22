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


def _status_from_error(path: str | Path, exc: OSError | ValueError) -> RegularFileStatus:
    """Map a stat/open failure to a :class:`RegularFileStatus`.

    ``ValueError`` is an embedded null byte (a programming error, not a
    filesystem condition); ENOENT/ENOTDIR mean the path does not exist; ENXIO
    from ``os.open`` is how a socket path surfaces and EISDIR is how opening a
    directory can surface, and neither can be a regular file.  Everything else
    (EACCES, ELOOP, I/O errors) is ``UNSTATABLE`` rather than "missing".
    """
    if isinstance(exc, ValueError):
        detail = f"cannot stat path: {path}: {exc}"
        return RegularFileStatus(path, RegularFileReason.UNSTATABLE, detail)
    if exc.errno in (errno.ENOENT, errno.ENOTDIR):
        detail = f"file not found: {path}"
        return RegularFileStatus(path, RegularFileReason.NOT_FOUND, detail)
    if exc.errno in (errno.ENXIO, errno.EISDIR):
        return RegularFileStatus(path, RegularFileReason.NOT_REGULAR, f"not a regular file: {path}")
    detail = f"cannot stat path: {path}: {exc.strerror}"
    return RegularFileStatus(path, RegularFileReason.UNSTATABLE, detail)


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
        return _status_from_error(path, result)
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


def resolve_regular_file_inside_repo(
    path: str | Path, repo_root: Path
) -> tuple[Path | None, str | None]:
    """Resolve *path* and require it to be a regular file inside *repo_root*.

    Returns ``(resolved_path, None)`` when the input is usable, otherwise
    ``(None, reason)`` where *reason* is a ready-to-print error message.

    The regular-file check runs before the containment check, so a missing or
    non-regular input is reported accurately (never as "outside the repository
    root"). This path-based check is an early rejection only: callers must pass
    the same root to :func:`read_regular_file`, which verifies containment on
    the opened descriptor before reading. Both the CLI and the standalone-file
    entry point use these helpers so a replacement between resolution and open
    cannot escape the repository root.
    """
    input_path = Path(path)
    if not is_regular_file(input_path):
        status = check_regular_file(input_path)
        return None, status.detail
    try:
        resolved = input_path.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        return None, f"cannot resolve {path}: {exc}"
    if not (resolved == repo_root or resolved.is_relative_to(repo_root)):
        return None, f"path outside repository root: {path}"
    return resolved, None


def read_regular_file(
    path: str | Path,
    encoding: str = "utf-8",
    *,
    allowed_root: str | Path | None = None,
    root_name: str = "repository root",
) -> tuple[str | None, RegularFileStatus]:
    """Open *path* once and read it as text only if the descriptor is regular.

    The path is checked by :func:`os.open` plus :func:`os.fstat` on the
    resulting descriptor instead of ``stat``-then-``open``, so the answer
    describes the object that was actually read: replacing the path between a
    check and the open cannot swap in a FIFO, socket or device.  ``O_NONBLOCK``
    keeps ``os.open`` from blocking on a FIFO before the descriptor is known to
    be non-regular; the descriptor is only read when fstat reports a regular
    file, so the flag has no effect on that read. When *allowed_root* is set,
    the opened descriptor's resolved path is checked against that root before
    reading. Descriptor paths are obtained from the OS descriptor filesystem
    (``/proc/self/fd`` or ``/dev/fd``); if neither is available, the read fails
    closed rather than skipping containment verification.

    Returns ``(text, status)`` where ``status.reason`` is ``OK`` exactly when
    *text* is not None; otherwise *text* is None and *status* explains why the
    path could not be read as a regular file (missing, not regular, or
    unstat-able/unreadable).
    """
    fd: int | None = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, RegularFileStatus(
                path, RegularFileReason.NOT_REGULAR, f"not a regular file: {path}"
            )
        if allowed_root is not None:
            try:
                root = Path(allowed_root).resolve()
                opened_path = _opened_file_path(fd)
            except (OSError, RuntimeError, ValueError) as exc:
                return None, RegularFileStatus(
                    path,
                    RegularFileReason.UNSTATABLE,
                    f"cannot verify opened file is inside {root_name}: {exc}",
                )
            if opened_path is None:
                return None, RegularFileStatus(
                    path,
                    RegularFileReason.UNSTATABLE,
                    f"cannot verify opened file is inside {root_name}: {path}",
                )
            if not opened_path.is_relative_to(root):
                return None, RegularFileStatus(
                    path,
                    RegularFileReason.UNSTATABLE,
                    f"path outside {root_name}: {path}",
                )
        try:
            with os.fdopen(fd, "r", encoding=encoding, closefd=True) as handle:
                fd = None  # fdopen owns the descriptor now
                text = handle.read()
        except UnicodeDecodeError as exc:
            return None, RegularFileStatus(
                path, RegularFileReason.UNSTATABLE, f"cannot decode {path}: {exc}"
            )
        except OSError as exc:
            return None, RegularFileStatus(
                path, RegularFileReason.UNSTATABLE, f"cannot read {path}: {exc}"
            )
        return text, RegularFileStatus(path, RegularFileReason.OK, None)
    except (OSError, ValueError) as exc:
        return None, _status_from_error(path, exc)
    finally:
        if fd is not None:
            os.close(fd)


def _opened_file_path(fd: int) -> Path | None:
    """Return the path associated with an open descriptor, if supported."""
    for descriptor_dir in ("/proc/self/fd", "/dev/fd"):
        try:
            opened_path = Path(os.readlink(f"{descriptor_dir}/{fd}"))
        except OSError:
            continue
        if opened_path.is_absolute():
            return opened_path.resolve()
    return None
