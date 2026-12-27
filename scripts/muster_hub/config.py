"""Environment-only configuration for the Muster Hub.

Every knob comes from the process environment.  There are no defaults
that bind publicly and no default database path: `from_env` refuses
(fail closed) when a required variable is missing or out of range, so
a misconfigured deployment stops instead of serving on a guessed
address.

Variables:

  MUSTER_HUB_BIND             Required for serve.  Address to bind.
  MUSTER_HUB_PORT             Required for serve.  TCP port, 1 to 65535.
  MUSTER_HUB_DB               Required.  Absolute path to the SQLite file
                              on a volume.  Relative paths and ``:memory:``
                              are refused.
  MUSTER_HUB_READ_TOKEN       Required.  Operator bearer from Infisical.
  MUSTER_HUB_PAIRING_TOKEN    Optional.  Scoped owner-side enrollment and Mac publication bearer.
  MUSTER_HUB_PUBLISHER_TOKEN  Optional.  Scoped unattended publication bearer.
  MUSTER_HUB_MAX_BODY_BYTES   Optional.  Request body cap in bytes,
                              default 4 MiB, hard ceiling 64 MiB.
  MUSTER_HUB_WAIT_CAP_SECONDS Optional.  Long-poll ceiling in seconds,
                              default 25.  A configured value may lower
                              the ceiling but never raise it above 25.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_MAX_BODY_BYTES = 4 * 1024 * 1024
MAX_BODY_BYTES_HARD_LIMIT = 64 * 1024 * 1024
DEFAULT_WAIT_CAP_SECONDS = 25.0
MAX_WAIT_CAP_SECONDS = 25.0


class ConfigError(Exception):
    """The environment does not describe a startable hub."""


@dataclass(frozen=True)
class Config:
    """Validated hub configuration."""

    db_path: str
    read_token: str = ""
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    wait_cap_seconds: float = DEFAULT_WAIT_CAP_SECONDS
    bind_host: str | None = None
    bind_port: int | None = None
    pairing_token: str | None = None
    publisher_token: str | None = None


def _required(env: dict[str, str], name: str) -> str:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        raise ConfigError(f"{name} is required.\u00a0The hub refuses to start without it.")
    return raw.strip()


def _int_value(env: dict[str, str], name: str, *, default: int | None, lo: int, hi: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        if default is None:
            raise ConfigError(f"{name} is required.\u00a0The hub refuses to start without it.")
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        raise ConfigError(f"{name} must be an integer.") from None
    if value < lo or value > hi:
        raise ConfigError(f"{name} must be between {lo} and {hi}.")
    return value


def _float_value(
    env: dict[str, str], name: str, *, default: float, low_ok: float, hi: float
) -> float:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        raise ConfigError(f"{name} must be a number.") from None
    if not (low_ok < value <= hi):
        raise ConfigError(
            f"{name} must be greater than {low_ok} and at most {hi}.\u00a0"
            "The long-poll ceiling may be lowered, never raised."
        )
    return value


def _db_path(env: dict[str, str]) -> str:
    raw = _required(env, "MUSTER_HUB_DB")
    if raw == ":memory:":
        raise ConfigError(
            "MUSTER_HUB_DB must name a real file on a volume.\u00a0"
            "The in-memory database is refused."
        )
    if not os.path.isabs(raw):
        raise ConfigError(
            "MUSTER_HUB_DB must be an absolute path.\u00a0"
            "The hub never guesses a default database location."
        )
    parent = os.path.dirname(raw) or os.sep
    if not os.path.isdir(parent):
        raise ConfigError(
            "MUSTER_HUB_DB names a parent directory that does not exist.\u00a0"
            "Mount the volume before starting the hub."
        )
    if os.path.isdir(raw):
        raise ConfigError("MUSTER_HUB_DB points at a directory.\u00a0Name the SQLite file instead.")
    return raw


def from_env(env: dict[str, str] | None = None, *, need_bind: bool = True) -> Config:
    """Build a Config from a mapping, defaulting to the process environment.

    `need_bind=False` exists for `init-db`, which touches no socket;
    `serve` always requires the bind variables.
    """
    source = os.environ if env is None else env
    db_path = _db_path(source)
    read_token = _required(source, "MUSTER_HUB_READ_TOKEN")
    if any(ch.isspace() for ch in read_token):
        raise ConfigError(
            "MUSTER_HUB_READ_TOKEN must be one token with no whitespace.\u00a0"
            "It travels in a Bearer header."
        )
    pairing_token = _scoped_token(source, "MUSTER_HUB_PAIRING_TOKEN", (read_token,))
    publisher_token = _scoped_token(
        source, "MUSTER_HUB_PUBLISHER_TOKEN", (read_token, pairing_token)
    )
    max_body_bytes = _int_value(
        source,
        "MUSTER_HUB_MAX_BODY_BYTES",
        default=DEFAULT_MAX_BODY_BYTES,
        lo=1,
        hi=MAX_BODY_BYTES_HARD_LIMIT,
    )
    wait_cap_seconds = _float_value(
        source,
        "MUSTER_HUB_WAIT_CAP_SECONDS",
        default=DEFAULT_WAIT_CAP_SECONDS,
        low_ok=0.0,
        hi=MAX_WAIT_CAP_SECONDS,
    )
    bind_host: str | None = None
    bind_port: int | None = None
    if need_bind:
        bind_host = _required(source, "MUSTER_HUB_BIND")
        bind_port = _int_value(source, "MUSTER_HUB_PORT", default=None, lo=1, hi=65535)
    return Config(
        db_path=db_path,
        read_token=read_token,
        max_body_bytes=max_body_bytes,
        wait_cap_seconds=wait_cap_seconds,
        bind_host=bind_host,
        bind_port=bind_port,
        pairing_token=pairing_token,
        publisher_token=publisher_token,
    )


def _scoped_token(
    env: dict[str, str], name: str, other_tokens: tuple[str | None, ...]
) -> str | None:
    if name not in env:
        return None
    value = env[name]
    if not value or any(char.isspace() for char in value):
        raise ConfigError(f"{name} must be one token with no whitespace.")
    if value in other_tokens:
        raise ConfigError(f"{name} must be distinct from the other Hub bearers.")
    return value
