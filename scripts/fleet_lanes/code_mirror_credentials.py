"""Bind only the existing read-only Code mirror settings credential during a fetch."""
import os
import stat
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

NAME = "code-mirrors-settings-read"
ENV = "FLEET_KNOBS_INFISICAL_TOKEN"


class SettingsCredentialUnavailable(ValueError):
    """The settings credential could not be bound.

    `reason` is a closed token such as `keychain-timeout` or `keychain-exit-44` (AFC-957), so the loop can say why a
    read fell back.  It never holds the material, the keychain's output or a path.
    """

    def __init__(self, reason="credential-unavailable"):
        super().__init__("settings-credential-unavailable")
        self.reason = reason


class _Credential:
    """Loaded material is opaque in diagnostics and exposed only for temporary binding."""
    __slots__ = ("__material",)

    def __init__(self, material):
        if not material.startswith("st.") or not 20 <= len(material) <= 8192 or any(c.isspace() for c in material):
            raise ValueError("settings-credential-unavailable")
        self.__material = material

    def __repr__(self):
        return "<CodeMirrorSettingsCredential redacted>"

    __str__ = __repr__

    def _environment_value(self):
        return self.__material


def _credential_mode_allowed(directory, info):
    if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= 8192:
        return False
    if not info.st_mode & 0o077 and info.st_uid in (0, os.geteuid()):
        return True
    # systemd can expose root-owned encrypted credentials to User= through an ACL.
    # Accept that one protected layout without permitting arbitrary group-readable files.
    if info.st_uid != 0 or info.st_gid != 0 or stat.S_IMODE(info.st_mode) != 0o440:
        return False
    if len(directory.parts) != 4 or directory.parts[:3] != ("/", "run", "credentials") or directory.name in (".", ".."):
        return False
    try:
        for parent in (directory, *directory.parents):
            metadata = parent.lstat()
            if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != 0 or metadata.st_mode & 0o022:
                return False
        metadata = directory.lstat()
        return metadata.st_uid == 0 and metadata.st_gid == 0 and stat.S_IMODE(metadata.st_mode) == 0o550
    except OSError:
        return False


def _load_token():
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-s", "infisical-service-token", "-a", NAME, "-w"],
                capture_output=True, text=True, timeout=15, check=False,
            )
        except subprocess.TimeoutExpired:
            # The partial output the exception carries is dropped with it.
            raise SettingsCredentialUnavailable("keychain-timeout") from None
        except OSError:
            raise SettingsCredentialUnavailable("keychain-unavailable") from None
        if result.returncode:
            code = int(result.returncode)
            raise SettingsCredentialUnavailable(f"keychain-exit-{code}" if code > 0 else f"keychain-signal-{-code}")
        try:
            return _Credential(result.stdout.strip())
        except ValueError:
            raise SettingsCredentialUnavailable("keychain-value-malformed") from None
    elif sys.platform.startswith("linux"):
        raw_directory = os.environ.get("CREDENTIALS_DIRECTORY", "")
        directory = Path(raw_directory)
        if not directory.is_absolute() or directory.is_symlink() or not directory.is_dir():
            raise SettingsCredentialUnavailable("credentials-directory-unavailable")
        fd = os.open(directory / NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (info.st_mode & 0o077 and str(directory) != raw_directory) or not _credential_mode_allowed(directory, info):
                raise SettingsCredentialUnavailable("credential-file-not-private")
            try:
                return _Credential(stream.read(8193).decode().strip())
            except ValueError:
                raise SettingsCredentialUnavailable("credential-malformed") from None
    else:
        raise SettingsCredentialUnavailable("platform-unsupported")


@contextmanager
def settings_read_binding():
    previous = os.environ.get(ENV)
    try:
        credential = _load_token()
    except SettingsCredentialUnavailable as exc:
        raise SettingsCredentialUnavailable(exc.reason) from None
    except OSError:
        raise SettingsCredentialUnavailable("credential-file-unavailable") from None
    except Exception:
        raise SettingsCredentialUnavailable() from None
    os.environ[ENV] = credential._environment_value()
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = previous
