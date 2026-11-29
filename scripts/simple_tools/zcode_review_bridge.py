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


def read_config():
    from pathlib import Path

    p = Path.home() / ".local/state/fleet-review-alerts/target.json"
    info = p.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
    ):
        raise ValueError("review-target-custody")
    d = json.loads(p.read_text())
    if (
        not isinstance(d, dict)
        or set(d) != {"sessionId", "workspacePath", "letter", "generation"}
        or not isinstance(d["sessionId"], str)
        or not d["sessionId"].startswith("sess_")
        or not isinstance(d["workspacePath"], str)
        or not os.path.isabs(d["workspacePath"])
        or not isinstance(d["letter"], str)
        or type(d["generation"]) is not int
        or d["generation"] < 1
    ):
        raise ValueError("review-target-config")
    return d


def event_for(target, wake, expected=None):
    expected = read_config() if expected is None else expected
    if (
        target is None
        or target.host != "mac"
        or target.session_id != expected["sessionId"]
        or target.letter != expected["letter"]
        or target.generation != expected["generation"]
        or wake.credential_scope != "review-alerts"
        or wake.required_session != expected["sessionId"]
        or wake.require_letter != expected["letter"]
        or wake.require_generation != expected["generation"]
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
        sessionId=expected["sessionId"],
        host="mac",
        letter=expected["letter"],
        generation=expected["generation"],
    )


def deliver(socket_path, target, wake, source_server_id, *, connect=socket.socket):
    try:
        expected_config = read_config()
    except (ValueError, OSError, KeyError, TypeError):
        return WR.Delivery(
            "failed",
            "official-extension",
            code="review-target-config-target.json-unavailable",
        )
    try:
        event = event_for(target, wake, expected_config)
    except (ValueError, OSError, KeyError, TypeError):
        return WR.Delivery(
            "refused", "official-extension", code="native-exact-origin-required"
        )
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
        if not receipt_shape(result):
            return WR.Delivery(
                "unknown", "official-extension", code="native-receipt-malformed"
            )
        state = result.get("state")
        if state == "retry" and result.get("code") == "owner-source-unavailable":
            return WR.Delivery(
                "failed", "official-extension", code=WR.REGISTRY_UNAVAILABLE
            )
        if (
            state == "retry"
            and result.get("code") == "native-preflight-failed"
            and result.get("stage") in {"target-discovery", "target-readability"}
            and result.get("commandId") in (None, "")
        ):
            return WR.Delivery(
                "failed",
                "official-extension",
                code="native-preflight-" + result["stage"],
                note="proven-pre-reservation-read-failure",
            )
        identity_ok = (
            result.get("pluginId") == PLUGIN_ID
            and result.get("wakeId") == wake.wake_id
            and result.get("sessionId") == target.session_id
            and isinstance(result.get("sourceServerId"), str)
            and bool(result.get("sourceServerId"))
            and result.get("sourceServerId") == source_server_id
        )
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
        if state == "persisted" and identity_ok and result.get("commandId") == expected:
            return WR.Delivery(
                "sent",
                "official-extension",
                ack="confirmed",
                note="exact-command-row-persisted",
            )
        if state == "rejected":
            return WR.Delivery(
                "refused", "official-extension", code="extension-rejected"
            )
        return WR.Delivery(
            "unknown", "official-extension", code="native-receipt-unknown"
        )
    except Exception:
        return WR.Delivery(
            "unknown" if sent else "failed", "official-extension", code="bridge-io"
        )


def endpoint(env):
    """CLI data root is shared with the official installed plugin loader."""
    from pathlib import Path

    root = Path(env.get("HOME") or Path.home()) / ".local/state/fleet-review-alerts"
    return str(root / "bridge/delivery.sock")


def receipt_shape(value):
    return (
        isinstance(value, dict)
        and isinstance(value.get("state"), (str, type(None)))
        and isinstance(value.get("commandId"), (str, type(None)))
    )
