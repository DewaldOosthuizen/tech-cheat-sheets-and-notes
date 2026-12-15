from pathlib import Path


def is_regular_file(path: str | Path) -> bool:
    """Return True only when *path* is an existing regular file.

    Directories, missing paths and broken symlinks return False.  Symlinks
    pointing at a regular file return True, matching Path.is_file().
    """
    return Path(path).is_file()
