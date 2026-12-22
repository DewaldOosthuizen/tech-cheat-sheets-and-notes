"""Filesystem predicates shared by the Mermaid tooling.

The validator has to answer one question in several places — "may this path be
read as a file?" — and every caller must get the same answer.  Keeping the rule
in one module means a future policy change (for example refusing to follow
symlinks, or resolving paths strictly) cannot drift between the discovery,
validation and CLI layers.
"""

import ctypes
import errno
import ntpath
import os
import platform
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


def _open_beneath(root_fd: int, relative_path: str) -> int:
    """Open a relative path beneath *root_fd* without following path symlinks.

    Linux ``openat2`` provides the strongest containment check.  On platforms
    without that syscall (including macOS and older Linux kernels), walk the
    path using directory descriptors and ``O_NOFOLLOW`` instead.  The fallback
    keeps every lookup relative to a descriptor already opened beneath the
    root, and rejects symlinks rather than risking a path escape.
    """
    syscall_numbers = {"x86_64": 437, "aarch64": 437, "armv7l": 437, "riscv64": 437}
    syscall_number = syscall_numbers.get(platform.machine())
    if os.name != "posix" or platform.system() != "Linux" or syscall_number is None:
        return _open_beneath_fallback(root_fd, relative_path)

    class OpenHow(ctypes.Structure):
        _fields_ = [
            ("flags", ctypes.c_uint64),
            ("mode", ctypes.c_uint64),
            ("resolve", ctypes.c_uint64),
        ]

    how = OpenHow(
        os.O_RDONLY | getattr(os, "O_NONBLOCK", 0),
        0,
        0x08 | 0x02 | 0x04,  # RESOLVE_BENEATH | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_SYMLINKS
    )
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.syscall(
        ctypes.c_long(syscall_number),
        ctypes.c_int(root_fd),
        ctypes.c_char_p(os.fsencode(relative_path)),
        ctypes.byref(how),
        ctypes.sizeof(how),
    )
    if result >= 0:
        return result
    error = ctypes.get_errno()
    if error in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
        return _open_beneath_fallback(root_fd, relative_path)
    raise OSError(error, os.strerror(error), relative_path)


def _normalise_windows_path(path: str) -> str:
    """Normalize a Windows DOS/device path for case-insensitive comparison."""
    if path.startswith("\\\\?\\UNC\\"):
        path = "\\\\" + path[8:]
    elif path.startswith("\\\\?\\"):
        path = path[4:]
    return ntpath.normcase(ntpath.normpath(path))


def _windows_path_is_beneath(root: str | Path, candidate: str) -> bool:
    """Return whether a normalized Windows path is strictly beneath *root*."""
    normalized_root = _normalise_windows_path(os.fspath(root))
    normalized_candidate = _normalise_windows_path(candidate)
    try:
        return (
            normalized_candidate != normalized_root
            and ntpath.commonpath((normalized_root, normalized_candidate)) == normalized_root
        )
    except ValueError:
        # Different drive letters or incompatible UNC roots cannot be beneath.
        return False


def _open_windows_beneath(root: str | Path, relative_path: str) -> int:
    """Open a Windows path and verify containment on its pinned file handle.

    The handle is opened without FILE_SHARE_DELETE, preventing the opened file
    from being renamed outside the root before it is read. The final path is
    queried from that handle before returning it, so junctions and symlinks
    escaping the root are rejected without reading their contents.
    """
    import msvcrt
    from ctypes import wintypes

    create_file = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        os.path.join(os.fspath(root), relative_path),
        0x80000000,  # GENERIC_READ
        0x00000001 | 0x00000002,  # FILE_SHARE_READ | FILE_SHARE_WRITE
        None,
        3,  # OPEN_EXISTING
        0x00000080 | 0x02000000,  # FILE_ATTRIBUTE_NORMAL | FILE_FLAG_BACKUP_SEMANTICS
        None,
    )
    invalid_handle = ctypes.c_void_p(-1).value
    if handle == invalid_handle:
        raise ctypes.WinError(ctypes.get_last_error())

    fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        get_final_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
        get_final_path.argtypes = (
            wintypes.HANDLE,
            wintypes.LPWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
        )
        get_final_path.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32768)
        length = get_final_path(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
        if length == 0 or length >= len(buffer):
            raise ctypes.WinError(ctypes.get_last_error())
        if not _windows_path_is_beneath(root, buffer.value):
            raise OSError(errno.EXDEV, "path is not beneath allowed root", relative_path)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_beneath_fallback(root_fd: int | str | Path, relative_path: str) -> int:
    """Open beneath a root using Windows handles or a POSIX descriptor walk."""
    if os.name == "nt":
        return _open_windows_beneath(root_fd, relative_path)
    if not isinstance(root_fd, int):
        raise OSError(
            errno.ENOTSUP,
            "secure root-contained reads require Linux openat2 or POSIX descriptors",
            relative_path,
        )

    # ``O_NOFOLLOW`` on every component prevents an intermediate or final
    # symlink from redirecting the walk. The caller passes a normalized relative
    # path, but validate it here as well because this helper is also useful
    # independently in tests and future callers.
    parts = relative_path.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise OSError(errno.EXDEV, "path is not beneath allowed root", relative_path)
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise OSError(errno.ENOTSUP, "secure rooted reads are unavailable", relative_path)

    current_fd = os.dup(root_fd)
    try:
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        for component in parts[:-1]:
            try:
                next_fd = os.open(component, directory_flags, dir_fd=current_fd)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise OSError(
                        errno.EXDEV, "path escapes allowed root through a symlink", relative_path
                    ) from exc
                raise
            os.close(current_fd)
            current_fd = next_fd

        try:
            return os.open(
                parts[-1],
                os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | os.O_NOFOLLOW,
                dir_fd=current_fd,
            )
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise OSError(
                    errno.EXDEV, "path escapes allowed root through a symlink", relative_path
                ) from exc
            raise
    finally:
        os.close(current_fd)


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
    file, so the flag has no effect on that read. When *allowed_root* is
    supplied, Linux uses ``openat2`` relative to an open root directory, while
    POSIX platforms without that syscall walk descriptor-relative and reject
    symlinks. Windows verifies the final path on a pinned file handle. These
    approaches enforce containment before reading.
    *root_name* is used in containment error messages.

    Returns ``(text, status)`` where ``status.reason`` is ``OK`` exactly when
    *text* is not None; otherwise *text* is None and *status* explains why the
    path could not be read as a regular file (missing, not regular, or
    unstat-able/unreadable).
    """
    fd: int | None = None
    root_fd: int | None = None
    try:
        if allowed_root is None:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        else:
            root = Path(allowed_root).resolve()
            absolute_path = Path(os.path.abspath(path))
            try:
                relative_path = absolute_path.relative_to(root)
            except ValueError:
                return None, RegularFileStatus(
                    path, RegularFileReason.UNSTATABLE, f"path outside {root_name}: {path}"
                )
            if not relative_path.parts or any(
                part in ("", ".", "..") for part in relative_path.parts
            ):
                raise OSError(errno.EXDEV, "path is not beneath allowed root", str(path))
            if os.name == "nt":
                fd = _open_beneath_fallback(root, relative_path.as_posix())
            else:
                root_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                fd = _open_beneath(root_fd, relative_path.as_posix())
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None, RegularFileStatus(
                path, RegularFileReason.NOT_REGULAR, f"not a regular file: {path}"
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
        if allowed_root is not None and isinstance(exc, OSError) and exc.errno == errno.EXDEV:
            return None, RegularFileStatus(
                path,
                RegularFileReason.UNSTATABLE,
                f"path outside {root_name}: {path} ({exc.strerror})",
            )
        return None, _status_from_error(path, exc)
    finally:
        if fd is not None:
            os.close(fd)
        if root_fd is not None:
            os.close(root_fd)
