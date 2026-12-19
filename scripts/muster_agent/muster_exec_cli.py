"""Runnable default-off CLI entry point for `muster-exec` (design section 2 component 5).

Wires `HubTransport`, `DeliveryLedger`, `MusterExecutor`, and `SubprocessHelperRunner`
(invoking `fleet-ops-control.py --from-muster` with `shell=False`, sanitized environment,
bounded stdin/stdout, and explicit timeout).  Never starts automatically and installs no
systemd units or `/etc/muster` files.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from . import hub_transport, muster_delivery, muster_exec

MAX_COMMAND_BYTES = 512
MAX_STDIN_BYTES = 65_536
MAX_STDOUT_BYTES = 1_048_576
DEFAULT_TIMEOUT_SECONDS = 30.0
_TOKEN_RE = re.compile(r"^[A-Za-z0-9._@-]{1,128}$")
_ALLOWED_SCOPES = frozenset(("server", "muster"))
_ALLOWED_MODES = frozenset(("--plan", "--yes"))


class HelperRunnerError(RuntimeError):
    """Raised when a command fails validation or the helper subprocess fails cleanly."""


def load_p256_private_key_file(path: str) -> ec.EllipticCurvePrivateKey:
    """Load a P-256 private key PEM from a non-symlink file with owner-only permissions."""
    if not path or not os.path.isabs(path):
        raise ValueError("private key path must be absolute")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("private key path must be a regular file")
        if st.st_mode & 0o077:
            raise ValueError("private key file must not be group- or world-accessible (mode 0600)")
        if st.st_size <= 0 or st.st_size > 16_384:
            raise ValueError("private key file size out of bounds")
        raw = os.read(fd, 16_385)
    finally:
        os.close(fd)
    key = serialization.load_pem_private_key(raw, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("private key must be EC P-256 (SECP256R1)")
    return key


def validate_helper_command(command: str) -> str:
    """Validate the four-word forced command (`SCOPE VERB TARGET MODE`) before execution."""
    if not isinstance(command, str):
        raise HelperRunnerError("command must be a string")
    raw = command.encode("utf-8", errors="strict")
    if not (1 <= len(raw) <= MAX_COMMAND_BYTES):
        raise HelperRunnerError("command length out of bounds")
    if any(b < 0x20 or b > 0x7E for b in raw):
        raise HelperRunnerError("command must be printable ASCII")
    tokens = command.split()
    if len(tokens) != 4:
        raise HelperRunnerError("command must contain exactly four tokens")
    scope, verb, target, mode = tokens
    if scope not in _ALLOWED_SCOPES:
        raise HelperRunnerError("unsupported command scope")
    if mode not in _ALLOWED_MODES:
        raise HelperRunnerError("unsupported command mode")
    if not _TOKEN_RE.fullmatch(verb) or not _TOKEN_RE.fullmatch(target):
        raise HelperRunnerError("invalid verb or target token")
    return " ".join(tokens)


class SubprocessHelperRunner:
    """Executes `fleet-ops-control.py --from-muster` with strict argv and clean environment."""

    def __init__(
        self,
        argv: Sequence[str],
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        extra_env: Mapping[str, str] | None = None,
    ) -> None:
        self.argv = tuple(argv)
        if not self.argv or not all(isinstance(part, str) and part for part in self.argv):
            raise ValueError("helper argv must be a non-empty sequence of non-empty strings")
        if timeout_seconds <= 0 or timeout_seconds > 300:
            raise ValueError("timeout_seconds must be in (0, 300]")
        self.timeout_seconds = float(timeout_seconds)
        self._extra_env = dict(extra_env or {})

    @classmethod
    def for_local_helper(
        cls,
        helper_script: str,
        *,
        python_executable: str = sys.executable,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        extra_env: Mapping[str, str] | None = None,
    ) -> SubprocessHelperRunner:
        if not os.path.isabs(helper_script):
            raise ValueError("helper_script must be an absolute path")
        return cls(
            [python_executable, "-I", helper_script, "--from-muster"],
            timeout_seconds=timeout_seconds,
            extra_env=extra_env,
        )

    def __call__(self, command: str, stdin_bytes: bytes) -> bytes:
        normalized = validate_helper_command(command)
        if not isinstance(stdin_bytes, (bytes, bytearray)) or len(stdin_bytes) > MAX_STDIN_BYTES:
            raise HelperRunnerError("stdin payload exceeds maximum size")
        child_env = {
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            **self._extra_env,
            "SSH_ORIGINAL_COMMAND": normalized,
        }
        proc = subprocess.run(
            list(self.argv),
            input=bytes(stdin_bytes),
            capture_output=True,
            env=child_env,
            timeout=self.timeout_seconds,
            check=False,
        )
        stdout = proc.stdout or b""
        if len(stdout) > MAX_STDOUT_BYTES:
            raise HelperRunnerError("helper output exceeds maximum size")
        return stdout.strip()


@dataclass(frozen=True)
class ExecCLIConfig:
    hub_url: str
    hub_bearer_token: str
    executor_id: str
    etc_dir: str
    stored_list_path: str
    ledger_db_path: str
    agreement_key_path: str
    helper_script: str
    allow_loopback_http: bool = False
    trust_root_uid: int = 0
    wait_seconds: float = 20.0
    helper_timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


def load_config_from_env(env: Mapping[str, str] | None = None) -> ExecCLIConfig:
    src = os.environ if env is None else env

    def req(name: str) -> str:
        val = (src.get(name) or "").strip()
        if not val:
            raise ValueError(f"{name} is required")
        return val

    wait_raw = (src.get("MUSTER_EXEC_WAIT_SECONDS") or "20").strip()
    wait_seconds = float(wait_raw)
    if not (0.0 <= wait_seconds <= 25.0):
        raise ValueError("MUSTER_EXEC_WAIT_SECONDS must be in [0, 25]")
    return ExecCLIConfig(
        hub_url=req("MUSTER_HUB_URL"),
        hub_bearer_token=req("MUSTER_HUB_BEARER_TOKEN"),
        executor_id=req("MUSTER_EXECUTOR_ID"),
        etc_dir=req("MUSTER_ETC_DIR"),
        stored_list_path=req("MUSTER_STORED_LIST"),
        ledger_db_path=req("MUSTER_LEDGER_DB"),
        agreement_key_path=req("MUSTER_EXEC_AGREEMENT_KEY_PEM"),
        helper_script=req("MUSTER_HELPER_SCRIPT"),
        allow_loopback_http=(src.get("MUSTER_ALLOW_LOOPBACK_HTTP") or "").strip() == "1",
        trust_root_uid=int((src.get("MUSTER_TRUST_ROOT_UID") or "0").strip(), 10),
        wait_seconds=wait_seconds,
    )


def build_executor(
    config: ExecCLIConfig,
    *,
    helper_runner: muster_exec.HelperRunner | None = None,
) -> tuple[muster_exec.MusterExecutor, muster_delivery.DeliveryLedger]:
    agreement_key = load_p256_private_key_file(config.agreement_key_path)
    transport = hub_transport.HubTransport(
        config.hub_url,
        lambda: config.hub_bearer_token,
        allow_loopback_http=config.allow_loopback_http,
    )
    ledger = muster_delivery.DeliveryLedger(config.ledger_db_path)
    runner = (
        helper_runner
        if helper_runner is not None
        else SubprocessHelperRunner.for_local_helper(
            config.helper_script,
            timeout_seconds=config.helper_timeout_seconds,
        )
    )
    executor = muster_exec.MusterExecutor(
        executor_id=config.executor_id,
        transport=transport,
        ledger=ledger,
        etc_dir=config.etc_dir,
        stored_list_path=config.stored_list_path,
        agreement_private_key=agreement_key,
        helper_runner=runner,
        trust_root_uid=config.trust_root_uid,
    )
    return executor, ledger


def run_once(
    config: ExecCLIConfig,
    *,
    wait_seconds: float = 0.0,
    helper_runner: muster_exec.HelperRunner | None = None,
) -> muster_exec.ExecStepResult | None:
    executor, _ledger = build_executor(config, helper_runner=helper_runner)
    return executor.process_one(wait_seconds=wait_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="muster-exec", description="Muster server executor CLI.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Claim and process at most one job.")
    mode.add_argument("--poll", action="store_true", help="Continuously long-poll until stopped.")
    args = parser.parse_args(argv)

    try:
        config = load_config_from_env()
    except ValueError as exc:
        print(f"muster-exec: configuration error: {exc}", file=sys.stderr)
        return 2

    if args.once:
        run_once(config, wait_seconds=0.0)
        return 0

    stop = False

    def _handle(_signum: int, _frame: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    executor, _ledger = build_executor(config)
    while not stop:
        try:
            result = executor.process_one(wait_seconds=config.wait_seconds)
            if result is None and not stop:
                time.sleep(0.5)
        except hub_transport.HubTransportError:
            if not stop:
                time.sleep(2.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
