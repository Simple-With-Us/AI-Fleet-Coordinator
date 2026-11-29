"""Official extension endpoint for existing gated Mac wake path, no CLI fallback or queue.

Call only inside existing same-session lock after registry/store checks. The
original authenticated wake envelope is required, never reconstructed from text.
"""

import hashlib
import json
import os
import socket
import stat

from simple_tools import wake_router as WR

PLUGIN_ID = "fleet-review-alerts@fleet-local-alerts"
EXPECTED = "sess_0c411062-620e-4acf-8b5d-e55d5e246af1"


def event_for(target, wake):
    if (
        target is None
        or target.host != "mac"
        or target.session_id != EXPECTED
        or target.letter != "MM"
        or target.generation != 2
        or wake.credential_scope != "review-alerts"
        or wake.required_session != EXPECTED
        or wake.require_letter != "MM"
        or wake.require_generation != 2
    ):
        raise ValueError("native-exact-origin-required")
    proof = WR.source_event(wake.source_event, wake)
    if proof is None:
        raise ValueError("native-source-evidence-required")
    return dict(
        wakeId=wake.wake_id,
        repo=proof["repo"],
        number=proof["number"],
        kind=proof["kind"],
        sessionId=EXPECTED,
        host="mac",
        letter="MM",
        generation=2,
    )


def deliver(socket_path, target, wake, source_server_id, *, connect=socket.socket):
    try:
        event = event_for(target, wake)
    except ValueError as e:
        return WR.Delivery("refused", "official-extension", code=str(e))
    # Directory custody prevents another OS user from reaching the local endpoint.
    try:
        parent = os.lstat(os.path.dirname(socket_path))
        node = os.lstat(socket_path)
        if (
            not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != os.getuid()
            or stat.S_IMODE(parent.st_mode) != 0o700
            or not stat.S_ISSOCK(node.st_mode)
            or node.st_uid != os.getuid()
            or stat.S_IMODE(node.st_mode) != 0o600
        ):
            return WR.Delivery("refused", "official-extension", code="bridge-custody")
    except OSError:
        return WR.Delivery("failed", "official-extension", code="bridge-unavailable")
    sent = False
    try:
        with connect(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(35)
            c.connect(socket_path)
            sent = True
            c.sendall((json.dumps(dict(version=1, event=event)) + "\n").encode())
            body = b""
            while b"\n" not in body:
                b = c.recv(1024)
                if not b:
                    raise ValueError("missing-receipt")
                body += b
                if len(body) > 2048:
                    raise ValueError("receipt-size")
            result = json.loads(body)
        state = result.get("state")
        expected = (
            "app-control-"
            + hashlib.sha256(
                json.dumps(
                    [
                        source_server_id
                        + ":client:extension:fleet-review-alerts@fleet-local-alerts",
                        wake.wake_id,
                    ],
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
        )
        if state == "persisted" and result.get("commandId") == expected:
            return WR.Delivery(
                "sent", "official-extension", ack="confirmed", note="exact-command-row-persisted"
            )
        if state == "rejected":
            return WR.Delivery("refused", "official-extension", code="extension-rejected")
        return WR.Delivery("unknown", "official-extension", code="native-receipt-unknown")
    except Exception:
        return WR.Delivery("unknown" if sent else "failed", "official-extension", code="bridge-io")


def endpoint(env):
    """CLI data root is shared with the official installed plugin loader."""
    from pathlib import Path

    root = Path(env.get("HOME") or Path.home()) / ".local/state/fleet-review-alerts"
    return str(root / "bridge/delivery.sock")
