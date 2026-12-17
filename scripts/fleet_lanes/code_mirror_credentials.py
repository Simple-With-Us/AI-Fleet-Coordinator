"""Bind only the existing read-only Code mirror settings credential during a fetch."""
import os
import stat
import sys
from contextlib import contextmanager
from pathlib import Path

NAME = "code-mirrors-settings-read"
ENV = "FLEET_KNOBS_INFISICAL_TOKEN"
TOKEN_STORE_DIR = ".config/infisical"


class SettingsCredentialUnavailable(ValueError):
    """The settings credential could not be bound.

    `reason` is a closed token such as `credential-file-not-private` or `credential-file-unavailable` (AFC-957), so the loop can say why a
    read fell back.  It never holds the material, the store's output or a path.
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
        # The Mac's approved store for this consumer is its own 0600 token file in
        # the consumer's token directory (parent 0700).  The login keychain is an
        # interactive store:  a launchd job cannot read it, so this consumer never
        # depends on it and never asks the owner to unlock anything.
        return _load_token_from_store()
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


def _load_token_from_store():
    """This consumer's own token file:  a 0600 file inside a 0700 directory.

    The file store is the only store this consumer uses on the Mac, so a
    headless sweep never reaches for an interactive store.  The custody checks
    are the same ones the shared reader applies:  the directory and the file
    belong to the consumer's own account, and nothing else may read them.
    """
    directory = Path.home() / TOKEN_STORE_DIR / "tokens"
    for parent in (directory.parent, directory.parent.parent):
        try:
            info = parent.lstat()
        except OSError:
            raise SettingsCredentialUnavailable("credential-directory-unavailable") from None
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o022
        ):
            raise SettingsCredentialUnavailable("credential-directory-not-private")
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise SettingsCredentialUnavailable("credential-directory-unavailable") from None
    try:
        info = os.fstat(directory_fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise SettingsCredentialUnavailable("credential-directory-not-private")
        try:
            token_fd = os.open(
                NAME + ".token",
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory_fd,
            )
        except OSError:
            raise SettingsCredentialUnavailable("credential-file-unavailable") from None
        try:
            info = os.fstat(token_fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or not 1 <= info.st_size <= 8192
            ):
                raise SettingsCredentialUnavailable("credential-file-not-private")
            raw = os.read(token_fd, 8193)
        finally:
            os.close(token_fd)
    except OSError:
        raise SettingsCredentialUnavailable("credential-file-unavailable") from None
    finally:
        os.close(directory_fd)
    try:
        return _Credential(raw.decode("utf-8").strip())
    except (ValueError, UnicodeError):
        raise SettingsCredentialUnavailable("credential-malformed") from None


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
