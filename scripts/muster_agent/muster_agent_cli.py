"""muster_agent_cli: trust-anchor install, repin (with --resume), and trust-status.

Implements design section 2 (The Trust List: Anchors, Rotation and recovery) and
Milestone 1 item 4.  Never touches `/etc/muster` unless explicitly invoked; tests run
in isolated temporary directories with custom `root_uid`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import stat
import sys
from collections.abc import Sequence
from typing import Any

from . import muster_pub, muster_trust_files


class TrustCliError(Exception):
    """Raised when install, repin, resume, or status refuses an unsafe or invalid state."""


def _fsync_dir(directory: str) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write_text(directory: str, name: str, text: str, mode: int = 0o644) -> None:
    tmp_name = f".{name}.{secrets.token_hex(8)}.tmp"
    tmp_path = os.path.join(directory, tmp_name)
    target_path = os.path.join(directory, name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(tmp_path, flags, mode)
    try:
        os.fchmod(fd, mode)
        data = text.encode("ascii")
        written = 0
        while written < len(data):
            written += os.write(fd, data[written:])
        os.fsync(fd)
    except Exception:
        os.close(fd)
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    os.close(fd)
    os.replace(tmp_path, target_path)
    _fsync_dir(directory)


def verify_identical_trust_module(source_path: str, destinations: Sequence[str]) -> None:
    """Fail closed if any installed copy of `muster_trust_files.py` differs from source."""
    with open(source_path, "rb") as handle:
        expected = handle.read()
    for dest in destinations:
        try:
            fd = os.open(dest, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            raise TrustCliError(f"missing or unsafe trust module copy: {dest}") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise TrustCliError(f"missing or unsafe trust module copy: {dest}")
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                actual = handle.read()
        finally:
            if fd >= 0:
                os.close(fd)
        if actual != expected:
            raise TrustCliError(f"trust module copy differs from canonical source: {dest}")


def install_pin(
    etc_dir: str,
    owner_pub_b64url: str,
    *,
    root_uid: int = 0,
    trust_module_source: str | None = None,
    trust_module_copies: Sequence[str] = (),
) -> dict[str, Any]:
    """Initialize `etc_dir/owner.pub` and `etc_dir/owner-history.jsonl` for version 1."""
    if trust_module_source and trust_module_copies:
        verify_identical_trust_module(trust_module_source, trust_module_copies)
    try:
        owner_key = muster_trust_files.load_p256(owner_pub_b64url)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"invalid owner public key: {exc}") from None

    if os.path.islink(etc_dir):
        raise TrustCliError("etc_dir must not be a symbolic link")
    os.makedirs(etc_dir, mode=0o755, exist_ok=True)
    dir_fd = os.open(etc_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fchmod(dir_fd, 0o755)
    finally:
        os.close(dir_fd)
    pin_path = os.path.join(etc_dir, muster_trust_files.PIN_NAME)
    history_path = os.path.join(etc_dir, muster_trust_files.HISTORY_NAME)
    if os.path.exists(pin_path) or os.path.exists(history_path):
        raise TrustCliError("owner pin or history already exists; use repin for rotation")

    first_entry = muster_pub.canonical_encode(
        {
            "fromVersion": 1,
            "ownerKey": owner_pub_b64url,
            "toSHA256": None,
            "toVersion": None,
        }
    ).decode("ascii")
    _atomic_write_text(etc_dir, muster_trust_files.HISTORY_NAME, first_entry + "\n", mode=0o644)
    _atomic_write_text(etc_dir, muster_trust_files.PIN_NAME, owner_pub_b64url + "\n", mode=0o644)

    try:
        muster_trust_files.read_trust_files(etc_dir, root_uid=root_uid)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"post-install trust file check failed: {exc}") from None

    return {
        "etcDir": etc_dir,
        "ownerFingerprint": muster_pub.key_fingerprint(owner_key),
        "ownerKeyId": muster_pub.key_id(owner_key),
        "fromVersion": 1,
    }


def _load_stored_lists_for_repin(
    stored_list_paths: Sequence[str],
    trust: muster_trust_files.TrustFiles,
) -> tuple[int, str, str]:
    if not stored_list_paths:
        raise TrustCliError("at least one stored trust list path is required for repin")
    agreed: tuple[int, str, str] | None = None
    for path in stored_list_paths:
        try:
            stored = muster_pub.read_stored_list(path)
        except (muster_pub.StateUnsafe, muster_pub.CanonicalError) as exc:
            raise TrustCliError(f"stored list unsafe ({path}): {exc}") from None
        if stored is None:
            raise TrustCliError(f"stored list missing ({path}); deliver the current chain first")
        version = stored["body"].get("version")
        if type(version) is not int or version < 1:
            raise TrustCliError(f"stored list version invalid ({path})")
        assigned_key = muster_trust_files.history_key(trust.history, version)
        if assigned_key is None or stored["body"].get("ownerKey") != assigned_key:
            raise TrustCliError(f"stored list owner key does not match pinned history ({path})")
        try:
            owner_key = muster_trust_files.load_p256(assigned_key)
            signed_msg = muster_pub.OWNER_PREFIX + muster_pub.canonical_encode(stored["body"])
            if not muster_pub.verify_signed(owner_key, stored["ownerSignature"], signed_msg):
                raise TrustCliError(f"stored list owner signature invalid ({path})")
        except (
            KeyError,
            ValueError,
            TypeError,
            muster_trust_files.TrustFilesUnsafe,
            muster_pub.CanonicalError,
        ):
            raise TrustCliError(f"stored list owner signature invalid ({path})") from None
        entry_hash = hashlib.sha256(muster_pub.canonical_encode(stored)).hexdigest()
        body_hash = hashlib.sha256(muster_pub.canonical_encode(stored["body"])).hexdigest()
        current = (version, entry_hash, body_hash)
        if agreed is None:
            agreed = current
        elif agreed != current:
            raise TrustCliError(
                f"stored lists disagree: {agreed[0]} ({agreed[1][:12]}) vs {version} ({entry_hash[:12]})"
            )
    assert agreed is not None
    return agreed


def repin_owner_key(
    etc_dir: str,
    new_owner_pub_b64url: str,
    *,
    from_version: int,
    stored_list_paths: Sequence[str],
    root_uid: int = 0,
    simulate_crash_after_history: bool = False,
) -> dict[str, Any]:
    """Rotate `owner-history.jsonl` then `owner.pub` atomically once all stored lists agree."""
    try:
        new_key = muster_trust_files.load_p256(new_owner_pub_b64url)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"invalid new owner public key: {exc}") from None

    try:
        trust = muster_trust_files.read_trust_files(etc_dir, root_uid=root_uid)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"cannot read current trust files: {exc}") from None

    held_version, held_entry_hash, held_body_hash = _load_stored_lists_for_repin(
        stored_list_paths, trust
    )
    if from_version != held_version + 1:
        raise TrustCliError(
            f"from-version must equal held version + 1 ({held_version + 1}), got {from_version}"
        )

    history_lines = [
        json.loads(line)
        for line in trust.history_bytes.decode("ascii").splitlines()
        if line.strip()
    ]
    open_entry = history_lines[-1]
    if open_entry["ownerKey"] == new_owner_pub_b64url:
        raise TrustCliError("new owner key matches the current pinned key")
    if held_version < int(open_entry["fromVersion"]):
        raise TrustCliError("held version precedes the current history entry")

    closed_entry = {
        "fromVersion": int(open_entry["fromVersion"]),
        "ownerKey": open_entry["ownerKey"],
        "toSHA256": held_body_hash,
        "toVersion": held_version,
    }
    next_open = {
        "fromVersion": from_version,
        "ownerKey": new_owner_pub_b64url,
        "toSHA256": None,
        "toVersion": None,
    }
    updated_lines = history_lines[:-1] + [closed_entry, next_open]
    encoded_history = "".join(
        muster_pub.canonical_encode(item).decode("ascii") + "\n" for item in updated_lines
    )

    # Durable write order (design section 2): history first, then owner.pub.
    _atomic_write_text(etc_dir, muster_trust_files.HISTORY_NAME, encoded_history, mode=0o644)
    if simulate_crash_after_history:
        raise TrustCliError("interrupted after writing owner-history.jsonl; run repin --resume")
    _atomic_write_text(
        etc_dir, muster_trust_files.PIN_NAME, new_owner_pub_b64url + "\n", mode=0o644
    )

    try:
        muster_trust_files.read_trust_files(etc_dir, root_uid=root_uid)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"post-repin trust file check failed: {exc}") from None

    return {
        "etcDir": etc_dir,
        "closedVersion": held_version,
        "closedEntrySHA256": held_entry_hash,
        "closedBodySHA256": held_body_hash,
        "fromVersion": from_version,
        "newOwnerFingerprint": muster_pub.key_fingerprint(new_key),
    }


def repin_resume(etc_dir: str, *, root_uid: int = 0) -> dict[str, Any]:
    """Finish an interrupted repin by rewriting `owner.pub` from `owner-history.jsonl`'s open entry."""
    try:
        dir_fd = muster_trust_files._open_directory(etc_dir, root_uid)
        try:
            pin_bytes = muster_trust_files._read_file(
                dir_fd, muster_trust_files.PIN_NAME, root_uid, muster_trust_files.PIN_MAX_BYTES
            )
            history_raw = muster_trust_files._read_file(
                dir_fd,
                muster_trust_files.HISTORY_NAME,
                root_uid,
                muster_trust_files.HISTORY_MAX_BYTES,
            )
        finally:
            os.close(dir_fd)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"cannot read trust files safely to resume: {exc}") from None

    if not pin_bytes.endswith(b"\n") or pin_bytes.count(b"\n") != 1:
        raise TrustCliError("owner.pub is malformed")
    try:
        pin_raw = pin_bytes[:-1].decode("ascii")
    except UnicodeDecodeError as exc:
        raise TrustCliError(f"owner.pub is not ASCII: {exc}") from None

    if not history_raw.endswith(b"\n"):
        raise TrustCliError("owner-history.jsonl does not end with a line feed")
    try:
        lines = [muster_trust_files._history_line(line) for line in history_raw.split(b"\n")[:-1]]
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"malformed owner-history.jsonl: {exc}") from None

    if len(lines) < 2:
        raise TrustCliError("no interrupted rotation found in owner-history.jsonl")
    previous_end = 0
    for index, entry in enumerate(lines):
        if entry["fromVersion"] != previous_end + 1:
            raise TrustCliError("owner-history.jsonl is not contiguous from version 1")
        if entry["toVersion"] is None:
            if index != len(lines) - 1:
                raise TrustCliError("owner-history.jsonl has a non-final open entry")
        else:
            previous_end = entry["toVersion"]
    prev_entry = lines[-2]
    open_entry = lines[-1]
    if open_entry.get("toVersion") is not None or open_entry.get("toSHA256") is not None:
        raise TrustCliError("last history entry is not open")
    if prev_entry.get("toVersion") is None or prev_entry.get("toSHA256") is None:
        raise TrustCliError("previous history entry is not closed")
    if pin_raw != prev_entry.get("ownerKey") and pin_raw != open_entry.get("ownerKey"):
        raise TrustCliError("owner.pub does not match either the previous or open history entry")

    new_key_b64 = open_entry["ownerKey"]
    try:
        new_key = muster_trust_files.load_p256(new_key_b64)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"invalid open history key: {exc}") from None
    _atomic_write_text(etc_dir, muster_trust_files.PIN_NAME, new_key_b64 + "\n", mode=0o644)

    try:
        muster_trust_files.read_trust_files(etc_dir, root_uid=root_uid)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"post-resume trust file check failed: {exc}") from None

    return {
        "etcDir": etc_dir,
        "resumed": True,
        "fromVersion": int(open_entry["fromVersion"]),
        "newOwnerFingerprint": muster_pub.key_fingerprint(new_key),
    }


def trust_status(
    etc_dir: str,
    stored_list_paths: Sequence[str] = (),
    *,
    root_uid: int = 0,
) -> dict[str, Any]:
    """Report the pinned owner key fingerprint and each stored list's version and hash."""
    try:
        trust = muster_trust_files.read_trust_files(etc_dir, root_uid=root_uid)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"trust files unsafe: {exc}") from None

    pin_b64 = trust.pin_bytes.decode("ascii").strip()
    try:
        owner_key = muster_trust_files.load_p256(pin_b64)
    except muster_trust_files.TrustFilesUnsafe as exc:
        raise TrustCliError(f"invalid pinned owner key: {exc}") from None
    lists_out: list[dict[str, Any]] = []
    for path in stored_list_paths:
        stored = muster_pub.read_stored_list(path)
        if stored is None:
            lists_out.append({"path": path, "held": False, "version": None, "entrySHA256": None})
        else:
            lists_out.append(
                {
                    "path": path,
                    "held": True,
                    "version": int(stored["body"]["version"]),
                    "entrySHA256": hashlib.sha256(muster_pub.canonical_encode(stored)).hexdigest(),
                    "bodySHA256": hashlib.sha256(
                        muster_pub.canonical_encode(stored["body"])
                    ).hexdigest(),
                    "closed": bool(stored["body"]["closed"]),
                    "signedByCurrentKey": stored["body"]["ownerKey"] == pin_b64,
                }
            )
    return {
        "etcDir": etc_dir,
        "ownerFingerprint": muster_pub.key_fingerprint(owner_key),
        "ownerKeyId": muster_pub.key_id(owner_key),
        "historyDigest": hashlib.sha256(trust.history_bytes).hexdigest(),
        "lists": lists_out,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="muster-agent")
    parser.add_argument("--etc-dir", default=muster_trust_files.ETC_DIR)
    parser.add_argument("--root-uid", type=int, default=0)
    sub = parser.add_subparsers(dest="command", required=True)

    p_install = sub.add_parser("install")
    p_install.add_argument("--owner-pub", required=True)

    p_repin = sub.add_parser("repin")
    p_repin.add_argument("--owner-pub")
    p_repin.add_argument("--from-version", type=int)
    p_repin.add_argument("--stored-list", action="append", default=[])
    p_repin.add_argument("--resume", action="store_true")

    p_status = sub.add_parser("trust-status")
    p_status.add_argument("--stored-list", action="append", default=[])

    args = parser.parse_args(argv)
    try:
        if args.command == "install":
            result = install_pin(args.etc_dir, args.owner_pub, root_uid=args.root_uid)
        elif args.command == "repin":
            if args.resume:
                result = repin_resume(args.etc_dir, root_uid=args.root_uid)
            else:
                if not args.owner_pub or args.from_version is None:
                    raise TrustCliError(
                        "repin requires --owner-pub and --from-version (or --resume)"
                    )
                result = repin_owner_key(
                    args.etc_dir,
                    args.owner_pub,
                    from_version=args.from_version,
                    stored_list_paths=args.stored_list,
                    root_uid=args.root_uid,
                )
        else:
            result = trust_status(args.etc_dir, args.stored_list, root_uid=args.root_uid)
    except TrustCliError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps({"ok": True, **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
