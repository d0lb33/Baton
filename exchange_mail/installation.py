"""Local launcher replacement detection shared by long-lived processes."""
import os
from pathlib import Path


def executable_target(launcher):
    """Follow the installed launcher only. Never execute paths from update notices."""
    try:
        path = Path(launcher).resolve(strict=True)
        info = path.stat()
        if path.is_file() and os.access(path, os.X_OK):
            return path, info.st_ino, info.st_mtime_ns
    except (OSError, RuntimeError):
        pass  # Homebrew can temporarily unlink opt during an upgrade.


class LauncherWatch:
    """Require two consecutive samples of the same new executable."""

    def __init__(self, launcher, *, original=None):
        self.launcher = launcher
        self.initial = executable_target(original or launcher)
        self.candidate = None

    def changed(self):
        current = executable_target(self.launcher)
        stable = current is not None and current != self.initial and current == self.candidate
        self.candidate = current
        return stable


def desktop_bin():
    """Only the self-contained desktop build carries this marker."""
    import sys
    root = Path(sys.prefix)
    if (root / "desktop-install").is_file():
        return root.parent / "bin"
    return None
