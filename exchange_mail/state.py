"""Select private storage once per process, independently of installed code."""
import os
from pathlib import Path


def state_directory():
    override = os.environ.get("EXCHANGE_MAIL_STATE_DIR")
    if override is not None:
        path = Path(override).expanduser()
        if not path.is_absolute() or path in (Path.home(), Path("/")) or "\n" in override:
            raise ValueError("EXCHANGE_MAIL_STATE_DIR must name a dedicated absolute directory")
    else:
        path = Path.home() / ".local" / "share" / "exchange-mail"
    if path.is_symlink():
        raise ValueError("Mail state must be a private directory, not a symbolic link")
    return path


STATE = state_directory()
