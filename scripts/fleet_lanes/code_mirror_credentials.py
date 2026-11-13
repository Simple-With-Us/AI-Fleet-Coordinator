"""Bind only the existing read-only Code mirror settings credential during a fetch."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import subprocess
import sys

NAME = "code-mirrors-settings-read"
ENV = "FLEET_KNOBS_INFISICAL_TOKEN"


def _load_token():
    if sys.platform == "darwin":
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", "infisical-service-token", "-a", NAME, "-w"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if result.returncode:
            raise ValueError("settings-credential-unavailable")
        token = result.stdout.strip()
    elif sys.platform.startswith("linux"):
        directory = Path(os.environ.get("CREDENTIALS_DIRECTORY", ""))
        if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
            raise ValueError("settings-credential-unavailable")
        fd = os.open(directory / NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid not in (0, os.geteuid()) or not 1 <= info.st_size <= 8192:
                raise ValueError("settings-credential-unavailable")
            token = stream.read(8193).decode().strip()
    else:
        raise ValueError("settings-credential-unavailable")
    if not token.startswith("st.") or not 20 <= len(token) <= 8192 or any(c.isspace() for c in token):
        raise ValueError("settings-credential-unavailable")
    return token


@contextmanager
def settings_read_binding():
    previous = os.environ.get(ENV)
    if previous:
        yield
        return
    try:
        token = _load_token()
    except Exception:
        raise ValueError("settings-credential-unavailable") from None
    os.environ[ENV] = token
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = previous
