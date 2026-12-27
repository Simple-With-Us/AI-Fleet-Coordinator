"""muster_pub: the server publisher for the Muster iPhone and iPad companion.

`docs/muster-ios/design.md` section 2 (Components 4, The Spool, Readings And Projections)
and `docs/muster-ios/server-route-spec.md` version 5 sections 2, 8, 10, 13 and 16.  The
publisher runs as the unprivileged `muster-pub` account.  Each run reads every spool
source (`muster_spool.py`), projects it through a field allowlist per source and schema
version (a source or schema version without a projection is refused; any other field is
dropped and counted), scrubs, seals to the reading keys of the devices on its held trust
list (HPKE, CryptoKit's P256_SHA256_AES_GCM_256 suite: DHKEM(P-256, HKDF-SHA256),
HKDF-SHA256, AES-256-GCM), signs the reading envelope with its own P-256 key, and hands
the result to an injected upload adapter.  It verifies trust-list chains under the rules
First, A and B of spec section 8, refusing a reopen with `reopen_unavailable` while spec
section 17A is open, stores the newest accepted list in its own home, and sends a signed
heartbeat every run that doubles as its acknowledgement.

The signing key material never comes from the environment or a file here: the caller
injects a callable that returns the `cryptography` private key.  The upload adapter is a
callable interface only; this build carries no network code, no URLs and no credentials.
Installation, systemd units and the real upload transport are a later, owner-approved
step.

Dependencies: the standard library and `cryptography`, as for `muster_trust_files.py`.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import hmac
import json
import math
import os
import re
import stat
import time

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if __package__:
    from . import muster_spool, muster_trust_files
else:
    import muster_spool
    import muster_trust_files

MAX_INT = 2**53 - 1
MAX_ENTRY_BYTES = 65536
MAX_DEVICES = 64
MAX_COUNTERSIGNATURES = 64
MAX_STORED_BYTES = 65536
MAX_BRIDGE_CHAIN_ENTRIES = 32

READING_CONTRACT = "muster-reading/1"
LIST_CONTRACT = "muster-trust-list/1"
ACK_CONTRACT = "muster-signed-ack/1"
PUB_PROTOCOL = "muster-pub/1"

OWNER_PREFIX = b"muster-trust-list/1\n"
COUNTERSIGN_PREFIX = b"muster-trust-countersign/1\n"
READING_PREFIX = b"muster-reading/1\n"
ACK_PREFIX = b"muster-signed-ack/1\n"
SEAL_INFO = b"muster-reading/1"

SERVICE_KEYS = (
    "macAgreement",
    "macExecutor",
    "macPublisher",
    "serverExecutor",
    "serverExecutorAgreement",
    "serverHelper",
    "serverPublisher",
)
SERVER_KEYS = ("serverHelper", "serverPublisher")

DEVICE_ID_RE = re.compile(r"d-[0-9a-f]{24}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
# Producer reports can carry microseconds and numeric offsets.  Trust-list
# times and heartbeats keep their separate whole-second wire format.
REPORT_TIME_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])"
)
SIGNATURE_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")

STORED_LIST_NAME = "muster-trust.json"
STORED_TEMP_PREFIX = ".muster-trust.json."
STORED_TEMP_SUFFIX = ".tmp"

# HPKE, RFC 9180: the suite the design names (CryptoKit P256_SHA256_AES_GCM_256).
HPKE_KEM_ID = 0x0010  # DHKEM(P-256, HKDF-SHA256)
HPKE_KDF_ID = 0x0001  # HKDF-SHA256
HPKE_AEAD_AES_128_GCM = 0x0001
HPKE_AEAD_AES_256_GCM = 0x0002
HPKE_AEAD_ID_DEFAULT = HPKE_AEAD_AES_256_GCM
_HPKE_MODE_BASE = 0x00
_HPKE_VERSION = b"HPKE-v1"
_NH = 32  # HKDF-SHA256 output
_NONCE_LENGTH = 12

# The scrub of the design's Readings And Projections section, fail closed.
_START_OK_BYTES = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-")
_RUN_BYTES = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~/@%+-")
_EXCEPTION_HOSTS = (b"github.com", b"linear.app")
_REASON_CAP = 600

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_HEX_RUN_RE = re.compile(r"[0-9a-fA-F]+")


class CanonicalError(Exception):
    """A value cannot be written as, or read from, the canonical bytes of spec section 2."""


class ProjectionRefused(Exception):
    """A spool source or schema version has no projection; it is refused, not passed."""


class ChainRefused(Exception):
    """A chain entry failed one of spec section 8's numbered checks."""

    def __init__(self, version, reason):
        super().__init__(f"version {version}: {reason}")
        self.version = version
        self.reason = reason


class StateUnsafe(Exception):
    """A stored file of the publisher is missing in a way it never is, or unsafe."""


# ---------------------------------------------------------------------------
# Canonical bytes (spec section 2): a hand-written encoder and a strict parser.


def _encode(value, out):
    if value is None:
        out.append("null")
    elif value is True:
        out.append("true")
    elif value is False:
        out.append("false")
    elif type(value) is int:
        if not -MAX_INT <= value <= MAX_INT:
            raise CanonicalError("an integer is out of range")
        out.append(str(value))
    elif type(value) is str:
        out.append('"')
        for char in value:
            if char == '"':
                out.append('\\"')
            elif char == "\\":
                out.append("\\\\")
            elif " " <= char <= "~":
                out.append(char)
            else:
                raise CanonicalError("a string is not printable ASCII")
        out.append('"')
    elif type(value) is list:
        out.append("[")
        for index, item in enumerate(value):
            if index:
                out.append(",")
            _encode(item, out)
        out.append("]")
    elif type(value) is dict:
        keys = list(value)
        for key in keys:
            if type(key) is not str:
                raise CanonicalError("a key is not a string")
            try:
                key_bytes = key.encode("ascii", "strict")
            except UnicodeEncodeError:
                raise CanonicalError("a key is not printable ASCII") from None
            for byte in key_bytes:
                if not 0x20 <= byte <= 0x7E:
                    raise CanonicalError("a key is not printable ASCII")
        ordered = sorted(zip(keys, keys), key=lambda pair: pair[0].encode("ascii"))
        out.append("{")
        for index, (_sort_key, key) in enumerate(ordered):
            if index:
                out.append(",")
            out.append('"')
            out.append(key.replace("\\", "\\\\").replace('"', '\\"'))
            out.append('":')
            _encode(value[key], out)
        out.append("}")
    else:
        raise CanonicalError(f"a value of type {type(value).__name__} has no canonical form")


def canonical_encode(value):
    """The canonical bytes of a value: keys sorted by bytes, every null member written."""
    out = []
    _encode(value, out)
    return "".join(out).encode("ascii")


def _strict_pairs(pairs):
    found = {}
    for key, value in pairs:
        if key in found:
            raise ValueError("duplicate key")
        found[key] = value
    return found


def _refuse(_text):
    raise ValueError("not allowed in canonical JSON")


def _parse_int(text):
    value = int(text)
    if not -MAX_INT <= value <= MAX_INT:
        raise ValueError("an integer is out of range")
    return value


def _check_printable(value):
    if type(value) is str:
        if not all(" " <= char <= "~" for char in value):
            raise ValueError("a string is not printable ASCII")
    elif type(value) is list:
        for item in value:
            _check_printable(item)
    elif type(value) is dict:
        for key, item in value.items():
            _check_printable(key)
            _check_printable(item)


def canonical_parse(data):
    """The strict parser: refuses duplicates, floats, NaN and any non-printable ASCII."""
    if type(data) is bytes:
        try:
            text = data.decode("ascii")
        except UnicodeDecodeError:
            raise CanonicalError("the bytes are not ASCII") from None
    else:
        text = data
    try:
        value = json.loads(
            text,
            object_pairs_hook=_strict_pairs,
            parse_constant=_refuse,
            parse_float=_refuse,
            parse_int=_parse_int,
        )
        _check_printable(value)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise CanonicalError("the bytes are not one strict JSON document") from None
    return value


def _is_fleet_view_envelope(payload):
    return type(payload) is dict and ("sections" in payload or payload.get("tool") == "fleet-view")


def _finite_float(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("a nonfinite number")
    return number


def _parse_fleet_view_spool(data):
    try:
        return canonical_parse(data)
    except CanonicalError as strict_error:
        # fleet-view status emits durationSeconds as a float, outside the signed
        # format. Only its collector envelope may use ordinary JSON here.
        try:
            payload = json.loads(
                data.decode("utf-8"),
                object_pairs_hook=_strict_pairs,
                parse_constant=_refuse,
                parse_int=_parse_int,
                parse_float=_finite_float,
            )
        except (ValueError, RecursionError):
            raise strict_error from None
        if not _is_fleet_view_envelope(payload):
            raise
        return payload


def _parse_bridge_status(data, source):
    """Raw collector JSON can include finite decimals; signed output stays canonical."""
    try:
        value = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_strict_pairs,
            parse_constant=_refuse,
            parse_int=_parse_int,
            parse_float=_finite_float,
        )
    except (ValueError, RecursionError):
        raise CanonicalError("the status is not one JSON document") from None
    if type(value) is not dict:
        raise CanonicalError("the status is not an object")
    if source == muster_spool.SERVER_STATUS:
        if value.get("tool") != "fleet-server-status" or value.get("schemaVersion") != 1:
            raise ProjectionRefused("not a supported server-status report")
        metrics = value.get("hostMetrics")
        if type(metrics) is dict:
            load = metrics.get("loadAverage")
            if type(load) is list and load:
                metrics["loadAverage"] = load[0]
            _bridge_decimal(metrics, "loadAverage")
        for field, numeric_fields in (
            ("processes", ("cpuPercent",)),
            ("coolify", ("cpu", "memory")),
        ):
            rows = value.get(field)
            for row in rows if type(rows) is list else []:
                if type(row) is dict:
                    for numeric_field in numeric_fields:
                        _bridge_decimal(row, numeric_field)
        # Skip private configuration-file observations in the read-only bridge.
        return {key: item for key, item in value.items() if key != "files"}
    if value.get("schema") != 1:
        raise ProjectionRefused("not a supported reduced eavesdropper report")
    return value


def _bridge_decimal(row, field):
    value = row.get(field)
    if type(value) is float and 0 <= value <= MAX_INT:
        row[field] = format(0 if value == 0 else value, ".12g")
    elif type(value) is int and 0 <= value <= MAX_INT:
        return
    elif (
        type(value) is str
        and len(value) <= 24
        and re.fullmatch(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", value)
    ):
        if value.isascii() and 0 <= float(value) <= MAX_INT:
            return
        row.pop(field, None)
    else:
        row.pop(field, None)


def _report_time(value):
    if (
        type(value) is str
        and REPORT_TIME_RE.fullmatch(value)
        and not value.endswith(("-00:00", "-0000"))
    ):
        try:
            instant = datetime.datetime.fromisoformat(value)
            return instant.astimezone(datetime.UTC).isoformat().replace("+00:00", "Z")
        except (ValueError, OverflowError):
            pass
    return None


# ---------------------------------------------------------------------------
# base64url, keys and signatures.


def b64url_encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode_strict(text):
    """Canonical base64url (spec section 5): fixed alphabet, no padding, no stray bits."""
    if type(text) is not str:
        raise ValueError("not text")
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
    if any(char not in alphabet for char in text):
        raise ValueError("a character outside the base64url alphabet")
    if len(text) % 4 == 1:
        raise ValueError("a length no byte count can have")
    try:
        der = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except binascii.Error:
        raise ValueError("not decodable") from None
    if b64url_encode(der) != text:
        raise ValueError("not canonical: stray trailing bits")
    return der


def _as_public(key):
    """The public half of a key: private keys are accepted for convenience."""
    return key.public_key() if hasattr(key, "sign") else key


def key_spki_der(key):
    """The DER SubjectPublicKeyInfo of a public key."""
    return _as_public(key).public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def key_fingerprint(key):
    """SHA-256 of the DER SubjectPublicKeyInfo, 64 lowercase hex."""
    return hashlib.sha256(key_spki_der(key)).hexdigest()


def key_id(key):
    """The first 16 hex of SHA-256 of the DER public key (spec section 13).

    The ack vector of spec section 16 prints `keyId` `38fbd10025f412d0` for the helper
    whose fingerprint begins `38fb d100 25f4 12d0`, so the DER here is the same
    SubjectPublicKeyInfo the fingerprint hashes."""
    return key_fingerprint(key)[:16]


def sign_bytes(signing_key, data):
    """ECDSA over P-256 with SHA-256, DER form, base64url text (spec section 2)."""
    return b64url_encode(signing_key.sign(data, ec.ECDSA(hashes.SHA256())))


def verify_signed(public_key, signature_text, data):
    """True when the text is canonical base64url of a valid DER ECDSA signature."""
    try:
        signature = b64url_decode_strict(signature_text)
    except ValueError:
        return False
    try:
        _as_public(public_key).verify(signature, data, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        return False
    return True


# ---------------------------------------------------------------------------
# HPKE, RFC 9180 base mode: DHKEM(P-256, HKDF-SHA256) + HKDF-SHA256 + AES-GCM.


def _i2osp(value, length):
    return value.to_bytes(length, "big")


def _hkdf_extract(salt, ikm):
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def _hkdf_expand(prk, info, length):
    out = b""
    block = b""
    counter = 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def _labeled_extract(suite_id, salt, label, ikm):
    return _hkdf_extract(salt, _HPKE_VERSION + suite_id + label + ikm)


def _labeled_expand(suite_id, prk, label, info, length):
    return _hkdf_expand(prk, _i2osp(length, 2) + _HPKE_VERSION + suite_id + label + info, length)


def _kem_suite_id():
    return b"KEM" + _i2osp(HPKE_KEM_ID, 2)


def _hpke_suite_id(aead_id):
    return b"HPKE" + _i2osp(HPKE_KEM_ID, 2) + _i2osp(HPKE_KDF_ID, 2) + _i2osp(aead_id, 2)


def _aead_key_length(aead_id):
    return 16 if aead_id == HPKE_AEAD_AES_128_GCM else 32


def _public_point(key):
    """The 65-byte uncompressed point of a P-256 public key (SerializePublicKey)."""
    numbers = key.public_numbers()
    return b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")


def _point_public_key(point):
    """The P-256 public key of a 65-byte uncompressed point (DeserializePublicKey)."""
    if type(point) is not bytes or len(point) != 65 or point[0] != 0x04:
        raise ValueError("not an uncompressed P-256 point")
    x = int.from_bytes(point[1:33], "big")
    y = int.from_bytes(point[33:65], "big")
    return ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()


def _kem_encap(recipient_key, ephemeral_key):
    """One RFC 9180 Encap: the shared secret and the encapsulated key."""
    enc = _public_point(ephemeral_key.public_key())
    dh = ephemeral_key.exchange(ec.ECDH(), recipient_key)
    suite = _kem_suite_id()
    eae_prk = _labeled_extract(suite, b"", b"eae_prk", dh)
    kem_context = enc + _public_point(recipient_key)
    shared_secret = _labeled_expand(suite, eae_prk, b"shared_secret", kem_context, _NH)
    return shared_secret, enc


def _kem_decap(enc, recipient_key):
    suite = _kem_suite_id()
    peer = _point_public_key(enc)
    dh = recipient_key.exchange(ec.ECDH(), peer)
    eae_prk = _labeled_extract(suite, b"", b"eae_prk", dh)
    kem_context = enc + _public_point(recipient_key.public_key())
    return _labeled_expand(suite, eae_prk, b"shared_secret", kem_context, _NH)


def _key_schedule(shared_secret, info, aead_id):
    suite = _hpke_suite_id(aead_id)
    psk_id_hash = _labeled_extract(suite, b"", b"psk_id_hash", b"")
    info_hash = _labeled_extract(suite, b"", b"info_hash", info)
    context = bytes([_HPKE_MODE_BASE]) + psk_id_hash + info_hash
    secret = _labeled_extract(suite, shared_secret, b"secret", b"")
    key = _labeled_expand(suite, secret, b"key", context, _aead_key_length(aead_id))
    base_nonce = _labeled_expand(suite, secret, b"base_nonce", context, _NONCE_LENGTH)
    exporter_secret = _labeled_expand(suite, secret, b"exp", context, _NH)
    return key, base_nonce, exporter_secret


def _hpke_nonce(base_nonce, sequence):
    return bytes(a ^ b for a, b in zip(base_nonce, _i2osp(sequence, _NONCE_LENGTH)))


def hpke_seal(
    recipient_key, plaintext, aad, info=b"", aead_id=HPKE_AEAD_ID_DEFAULT, ephemeral_key=None
):
    """One sealed blob: `(enc, ciphertext)`, sequence 0 of a fresh base-mode context."""
    if ephemeral_key is None:
        ephemeral_key = ec.generate_private_key(ec.SECP256R1())
    shared_secret, enc = _kem_encap(recipient_key, ephemeral_key)
    key, base_nonce, _exporter = _key_schedule(shared_secret, info, aead_id)
    ciphertext = AESGCM(key).encrypt(_hpke_nonce(base_nonce, 0), plaintext, aad)
    return enc, ciphertext


def hpke_open(recipient_private_key, enc, ciphertext, aad, info=b"", aead_id=HPKE_AEAD_ID_DEFAULT):
    """The plaintext of one sealed blob, or None when it does not open."""
    try:
        shared_secret = _kem_decap(enc, recipient_private_key)
    except ValueError:
        return None
    key, base_nonce, _exporter = _key_schedule(shared_secret, info, aead_id)
    try:
        return AESGCM(key).decrypt(_hpke_nonce(base_nonce, 0), ciphertext, aad)
    except (InvalidTag, InvalidSignature):
        return None


# ---------------------------------------------------------------------------
# The projection allowlists, per source and schema version.  Every projection is an
# allowlist; a source or version without one is refused, and any other field is dropped
# and counted.

_SCALAR = ("scalar",)  # str, int, bool or null, copied as it stands


def _arr(items):
    return ("array", items)


_PATH = ("path",)  # a string that names a path: rewritten to a rooted name first
_VOLUME = ("volume",)  # a disk row's mount point: never published, a label instead
_UUID_KEEP = ("uuid_keep",)  # a uuid the design keeps inside the seal

PROJECTIONS = {
    "server-status": {
        1: {
            "schemaVersion": _SCALAR,
            "tool": _SCALAR,
            "generatedAt": _SCALAR,
            "host": _SCALAR,
            "hostMetrics": {
                "loadAverage": _SCALAR,
                "cpuCount": _SCALAR,
                "bootedAt": _SCALAR,
                "rebootRequired": _SCALAR,
                "uptimeSeconds": _SCALAR,
                "memory": {"totalBytes": _SCALAR, "availableBytes": _SCALAR},
                "swap": {"totalBytes": _SCALAR, "freeBytes": _SCALAR},
                "disks": _arr(
                    {
                        "mount": _VOLUME,
                        "totalBytes": _SCALAR,
                        "usedBytes": _SCALAR,
                        "freeBytes": _SCALAR,
                    }
                ),
            },
            "services": _arr(
                {"unit": _SCALAR, "scope": _SCALAR, "activeState": _SCALAR, "subState": _SCALAR}
            ),
            "coolify": _arr(
                {
                    "uuid": _UUID_KEEP,
                    "name": _SCALAR,
                    "state": _SCALAR,
                    "cpu": _SCALAR,
                    "memory": _SCALAR,
                }
            ),
            "processes": _arr({"name": _SCALAR, "cpuPercent": _SCALAR, "memoryBytes": _SCALAR}),
            "files": _arr({"path": _PATH, "drift": _SCALAR}),
        },
    },
    "server-ops-audit-tail": {
        1: {
            "rows": _arr(
                {
                    "time": _SCALAR,
                    "host": _SCALAR,
                    "verb": _SCALAR,
                    "target": _SCALAR,
                    "result": _SCALAR,
                    "via": _SCALAR,
                    "jobId": _SCALAR,
                }
            )
        },
    },
    "resource-policy-audit-tail": {
        1: {
            "rows": _arr(
                {
                    "time": _SCALAR,
                    "host": _SCALAR,
                    "verb": _SCALAR,
                    "target": _SCALAR,
                    "result": _SCALAR,
                    "source": _SCALAR,
                    "field": _SCALAR,
                }
            )
        },
    },
    "resource-status": {
        1: {
            "contract": _SCALAR,
            "host": _SCALAR,
            "generatedAt": _SCALAR,
            "revision": _SCALAR,
            "fields": _arr(
                {"field": _SCALAR, "limit": _SCALAR, "value": _SCALAR, "state": _SCALAR}
            ),
        },
    },
    "doctor-report": {
        1: {
            "generatedAt": _SCALAR,
            "host": _SCALAR,
            "tools": _arr(
                {"tool": _SCALAR, "state": _SCALAR, "version": _SCALAR, "basis": _SCALAR}
            ),
        },
    },
    "server-seat-inventory": {
        1: {
            "contract": _SCALAR,
            "host": _SCALAR,
            "generatedAt": _SCALAR,
            "platform": _SCALAR,
            "seats": _arr(
                {
                    "seat": _SCALAR,
                    "kind": _SCALAR,
                    "holder": _SCALAR,
                    "installed": _SCALAR,
                    "version": _SCALAR,
                }
            ),
        },
    },
    "fleet-view-lanes": {
        1: {
            "generatedAt": _SCALAR,
            "host": _SCALAR,
            "lanes": _arr(
                {
                    "app": _SCALAR,
                    "seat": _SCALAR,
                    "slug": _SCALAR,
                    "branch": _SCALAR,
                    "changed": _SCALAR,
                }
            ),
        },
    },
    "eavesdropper-status": {
        1: {
            "schema": _SCALAR,
            "generated_at": _SCALAR,
            "instance": _SCALAR,
            "operator_voice": {"available": _SCALAR, "code": _SCALAR, "since": _SCALAR},
            "pause": {"paused": _SCALAR, "since": _SCALAR},
            "seats": _arr(
                {
                    "seat": _SCALAR,
                    "connected": _SCALAR,
                    "wake": _SCALAR,
                    "paused": _SCALAR,
                    "wakes_24h": _SCALAR,
                    "held_back": _SCALAR,
                    "last_event": _SCALAR,
                    "leases": _arr(
                        {
                            "letter": _SCALAR,
                            "platform": _SCALAR,
                            "alive": _SCALAR,
                            "pending": _SCALAR,
                        }
                    ),
                }
            ),
        },
    },
    "ops-allowlist": {
        1: {
            "schemaVersion": _SCALAR,
            "mac": {
                "agents": _arr({"label": _SCALAR, "actions": _arr(_SCALAR)}),
                "pm2Apps": _arr({"name": _SCALAR, "actions": _arr(_SCALAR)}),
            },
            "server": {
                "units": _arr({"unit": _SCALAR, "scope": _SCALAR, "actions": _arr(_SCALAR)}),
                "updates": _arr({"name": _SCALAR, "unit": _SCALAR, "scope": _SCALAR}),
                "watch": _arr({"unit": _SCALAR, "scope": _SCALAR}),
                "coolify": {"redeploy": _SCALAR},
            },
        },
    },
}


def _reject_uuid_keep_outside_seal(source, spec, trail):
    for field, sub in spec.items():
        where = trail + (field,)
        if sub == _UUID_KEEP and not (source == "server-status" and where == ("coolify", "uuid")):
            raise ProjectionRefused(f"{source} marks {'.'.join(where)} uuid_keep outside the seal")
        if type(sub) is dict:
            _reject_uuid_keep_outside_seal(source, sub, where)
        elif type(sub) is tuple and sub[0] == "array" and type(sub[1]) is dict:
            _reject_uuid_keep_outside_seal(source, sub[1], where)


for _source, _versions in PROJECTIONS.items():
    for _version, _spec in _versions.items():
        if type(_version) is not int or _version < 1:
            raise ProjectionRefused(f"{_source} has a bad schema version")
    for _version, _spec in _versions.items():
        _reject_uuid_keep_outside_seal(_source, _spec, ())


# ---------------------------------------------------------------------------
# The scrub.


def _token_start(data, index):
    """True when a path token starts at `index` of the ASCII bytes `data`."""
    char = data[index]
    if char == 0x2F:  # /
        return index == 0 or data[index - 1] not in _START_OK_BYTES
    if char == 0x7E and index + 1 < len(data) and data[index + 1] == 0x2F:  # ~/
        return index == 0 or data[index - 1] not in _START_OK_BYTES
    return False


def _https_exception(data, index):
    """True when the token sits in an https URL of an excepted host, the design's one.

    The token may be the scheme's own first slash (`https:` then `//`) or a path slash
    of the URL; both are inside one URL only when the run ahead begins `//host` with an
    excepted host."""
    run = data[index : index + 2]
    if run == b"//" and data[index - 6 : index] == b"https:":
        start = index + 2
    elif data[index - 8 : index] == b"https://":
        start = index
    else:
        return False
    host = bytearray()
    position = start
    host_bytes = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-"
    while position < len(data) and data[position] in host_bytes:
        host.append(data[position])
        position += 1
    return bytes(host) in _EXCEPTION_HOSTS


def scrub_path_tokens(data):
    """The fail-closed byte pass: every path token becomes `[path]`; excepted URLs stand."""
    if not data:
        return data
    out = bytearray()
    index = 0
    length = len(data)
    while index < length:
        if _token_start(data, index):
            start = index
            while index < length and data[index] in _RUN_BYTES:
                index += 1
            if _https_exception(data, start):
                out += data[start:index]
            else:
                out += b"[path]"
            continue
        out.append(data[index])
        index += 1
    return bytes(out)


def scrub_uuid_tokens(text):
    """Uuid-shaped identities leave the text: a canonical uuid or a bare 32-hex token."""
    scrubbed = _UUID_RE.sub("[uuid]", text)
    marks = []
    for match in _HEX_RUN_RE.finditer(scrubbed):
        if len(match.group(0)) == 32:
            marks.append(match.start())
    if not marks:
        return scrubbed
    out = []
    cursor = 0
    for start in marks:
        out.append(scrubbed[cursor:start])
        out.append("[uuid]")
        cursor = start + 32
    out.append(scrubbed[cursor:])
    return "".join(out)


def scrub_event_text(text, cap=_REASON_CAP):
    """The rewriter and scrub of a free-text string (an event or a reason), capped."""
    scrubbed = scrub_uuid_tokens(text)
    try:
        ascii_bytes = scrubbed.encode("ascii")
    except UnicodeEncodeError:
        ascii_bytes = scrubbed.encode("ascii", "replace")
    scrubbed = scrub_path_tokens(ascii_bytes).decode("ascii")
    return scrubbed[:cap]


def rewrite_path(text, roots):
    """Keep only configuration names under a recognized root."""
    for prefix in sorted(roots, key=len, reverse=True):
        if prefix and (text == prefix or text.startswith(prefix + "/")):
            text = roots[prefix] + text[len(prefix) :]
            break
    root, *components = text.split("/")
    if root not in ("~", "$CHECKOUT", "$LANES", "$CODE"):
        return None
    if any(part in ("", ".", "..") or "\\" in part for part in components):
        return None
    return text


# ---------------------------------------------------------------------------
# Projection: the allowlist copy, then the sanitising, rewriting and scrubbing.


class VolumeNamer:
    """Disks are never named by mount point: a known label, else Volume N in report order."""

    def __init__(self, labels):
        self.labels = dict(labels)
        self._seen = {}

    def label(self, mount):
        if mount in self.labels:
            return self.labels[mount]
        if mount not in self._seen:
            self._seen[mount] = f"Volume {len(self._seen) + 1}"
        return self._seen[mount]


def _sanitize_string(text, stats, where):
    """Printable ASCII only: every other code point becomes one `?` (the helper's rule)."""
    if all(" " <= char <= "~" for char in text):
        return text
    stats["non_ascii"] += 1
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def _project_value(value, spec, stats, where, ctx):
    if type(spec) is dict:
        # An object spec, as the item spec of an array: the row's fields are allowlisted.
        if type(value) is not dict:
            stats["dropped"] += 1
            stats.setdefault("dropped_fields", []).append(where)
            return _DROP
        return _project_object(value, spec, stats, ctx, where)
    kind = spec[0]
    if kind == "scalar":
        if value is None or type(value) in (bool, int):
            if (
                type(value) is int
                and type(value) is not bool
                and not (-MAX_INT <= value <= MAX_INT)
            ):
                stats["dropped"] += 1
                stats.setdefault("dropped_fields", []).append(where)
                return _DROP
            return value
        if type(value) is str:
            return _sanitize_string(value, stats, where)
        stats["dropped"] += 1
        stats.setdefault("dropped_fields", []).append(where)
        return _DROP
    if kind == "path":
        if type(value) is str:
            rooted = rewrite_path(_sanitize_string(value, stats, where), ctx.roots)
            if rooted is not None:
                return rooted
        stats["dropped"] += 1
        stats.setdefault("dropped_fields", []).append(where)
        return _DROP
    if kind == "volume":
        if type(value) is not str:
            stats["dropped"] += 1
            stats.setdefault("dropped_fields", []).append(where)
            return _DROP
        return ctx.volumes.label(_sanitize_string(value, stats, where))
    if kind == "uuid_keep":
        if type(value) is not str:
            stats["dropped"] += 1
            stats.setdefault("dropped_fields", []).append(where)
            return _DROP
        return _sanitize_string(value, stats, where)
    if kind == "array":
        items_spec = spec[1]
        if type(value) is not list:
            stats["dropped"] += 1
            stats.setdefault("dropped_fields", []).append(where)
            return _DROP
        rows = []
        for index, item in enumerate(value):
            row = _project_value(item, items_spec, stats, f"{where}[{index}]", ctx)
            if row is not _DROP:
                rows.append(row)
        return rows
    raise ProjectionRefused(f"the projection of {where} is not a shape")  # pragma: no cover


_DROP = object()


def _project_object(payload, spec, stats, ctx, trail=""):
    out = {}
    for field, value in payload.items():
        where = f"{trail}.{field}" if trail else field
        sub = spec.get(field)
        if sub is None:
            stats["dropped"] += 1
            stats.setdefault("dropped_fields", []).append(where)
            continue
        if sub == _SCALAR or type(sub) is not dict:
            projected = _project_value(value, sub, stats, where, ctx)
            if projected is not _DROP:
                out[field] = projected
            continue
        if type(value) is not dict:
            stats["dropped"] += 1
            stats.setdefault("dropped_fields", []).append(where)
            continue
        out[field] = _project_object(value, sub, stats, ctx, where)
    return out


def _uuid_scrub(value, preserved, preserve_keys):
    """Replace uuid-shaped values with `[uuid]`, except the allowlist's preserved subtree.

    The design keeps the Coolify uuids inside the sealed server-status projection and
    nowhere else: everything under `coolify` is preserved, every other string is scrubbed."""
    if type(value) is str:
        return value if preserved else scrub_uuid_tokens(value)
    if type(value) is list:
        return [_uuid_scrub(item, preserved, preserve_keys) for item in value]
    if type(value) is dict:
        return {
            key: _uuid_scrub(item, preserved or key in preserve_keys, preserve_keys)
            for key, item in value.items()
        }
    return value


class _ProjectionContext:
    __slots__ = ("roots", "volumes")

    def __init__(self, roots, volumes):
        self.roots = roots
        self.volumes = volumes


def _lane_component(value):
    return (
        type(value) is str
        and bool(value.strip())
        and value not in (".", "..")
        and not any(char in value for char in ("/", "\\", "\0"))
    )


def _fleet_view_lanes_payload(payload):
    """Adapt Fleet View's status envelope to the existing signed lane schema."""
    if type(payload) is not dict or _report_time(payload.get("generatedAt")) is None:
        raise ProjectionRefused("fleet-view-lanes has an invalid generatedAt")

    raw = _is_fleet_view_envelope(payload)
    if raw:
        if (
            "lanes" in payload
            or type(payload.get("schemaVersion")) is not int
            or payload["schemaVersion"] != 1
            or payload.get("tool") != "fleet-view"
            or payload.get("command") != "status"
            or payload.get("host") != "server"
        ):
            raise ProjectionRefused("fleet-view-lanes has an invalid or ambiguous envelope")
        sections = payload.get("sections")
        section = sections.get("lanes") if type(sections) is dict else None
        if (
            type(section) is not dict
            or section.get("state") != "OK"
            or section.get("unread") != []
            or type(section.get("reason")) is not str
            or type(section.get("items")) is not list
        ):
            raise ProjectionRefused("fleet-view-lanes has an incomplete or malformed lane section")
        items = section["items"]
        summary = payload.get("summary")
        count = summary.get("lanes") if type(summary) is dict else None
        if type(count) is not int or count != len(items):
            raise ProjectionRefused("fleet-view-lanes has an inconsistent lane count")
        app_key, slug_key, changed_key = "repo", "lane", "dirtyFiles"
    else:
        items = payload.get("lanes")
        if type(items) is not list:
            raise ProjectionRefused("fleet-view-lanes has no lane array")
        app_key, slug_key, changed_key = "app", "slug", "changed"

    lanes = []
    for item in items:
        if type(item) is not dict or not all(
            _lane_component(item.get(key)) for key in (app_key, slug_key)
        ):
            raise ProjectionRefused("fleet-view-lanes has an invalid lane identity")
        seat, branch, changed = item.get("seat"), item.get("branch"), item.get(changed_key)
        if (
            (seat is not None and not _lane_component(seat))
            or (
                branch is not None and (type(branch) is not str or "\\" in branch or "\0" in branch)
            )
            or (branch and any(part in ("", ".", "..") for part in branch.split("/")))
            or (changed is not None and (type(changed) is not int or not -1 <= changed <= MAX_INT))
        ):
            raise ProjectionRefused("fleet-view-lanes has invalid lane evidence")
        if raw:
            state = item.get("state")
            if (
                state not in ("OK", "UNKNOWN")
                or item.get("host") != payload["host"]
                or seat is None
                or branch is None
                or changed is None
                or (state == "OK" and (not branch or changed == -1))
            ):
                raise ProjectionRefused("fleet-view-lanes has incomplete lane evidence")
            lanes.append(
                {
                    "app": item[app_key],
                    "slug": item[slug_key],
                    "seat": seat,
                    "branch": branch,
                    "changed": None if state == "UNKNOWN" else changed,
                }
            )
        else:
            lanes.append({**item, "changed": None} if changed == -1 else item)
    if raw:
        return {"generatedAt": payload["generatedAt"], "host": payload["host"], "lanes": lanes}
    return {**payload, "lanes": lanes}


def project_source(source, schema_version, payload, roots=None, volume_labels=None):
    """The projected value of one source payload, plus the drop counts.

    `roots` maps path prefixes to rooted names (`$CHECKOUT`, `$LANES`, `$CODE` and the
    account home); `volume_labels` maps known mounts to labels such as `System Volume`.
    Both are installer parameters, not constants here."""
    versions = PROJECTIONS.get(source)
    if not versions:
        raise ProjectionRefused(f"{source} has no projection")
    spec = versions.get(schema_version)
    if spec is None:
        raise ProjectionRefused(f"{source} has no projection for schema {schema_version}")
    if source == muster_spool.FLEET_VIEW_LANES:
        payload = _fleet_view_lanes_payload(payload)
    stats = {"dropped": 0, "dropped_fields": [], "non_ascii": 0}
    ctx = _ProjectionContext(dict(roots or {}), VolumeNamer(volume_labels or {}))
    projected = _project_object(payload, spec, stats, ctx)
    preserve = {"coolify"} if source == "server-status" else set()
    projected = _uuid_scrub(projected, False, preserve)
    if source == muster_spool.FLEET_VIEW_LANES:
        identities = {(row["app"], row["slug"]) for row in projected["lanes"]}
        if len(identities) != len(projected["lanes"]):
            raise ProjectionRefused("fleet-view-lanes has duplicate projected lane identities")
    return projected, stats


# ---------------------------------------------------------------------------
# Trust lists: the strict entry parse (spec section 5) and the chain checks (section 8).


def _real_time(text):
    if type(text) is not str or not TIME_RE.fullmatch(text):
        raise ValueError("not a wire time")
    datetime.datetime(
        int(text[0:4]),
        int(text[5:7]),
        int(text[8:10]),
        int(text[11:13]),
        int(text[14:16]),
        int(text[17:19]),
    )


def _key_text(value):
    if type(value) is not str:
        raise ValueError("a key is not text")
    try:
        muster_trust_files.load_p256(value)
    except muster_trust_files.TrustFilesUnsafe:
        raise CanonicalError("a key is not a P-256 key") from None
    return value


def _hash_or_null(value):
    if value is not None and not (type(value) is str and SHA256_RE.fullmatch(value)):
        raise ValueError("not a hash or null")
    return value


def parse_signed_entry(data):
    """One signed list, strictly parsed (spec sections 5 and 8); the parsed document."""
    entry = canonical_parse(data)
    if type(entry) is not dict or set(entry) != {"body", "ownerSignature", "countersignatures"}:
        raise CanonicalError("not one signed list")
    body = entry["body"]
    if type(body) is not dict or set(body) != {
        "closed",
        "contract",
        "devices",
        "issuedAt",
        "ownerKey",
        "previousSHA256",
        "reopenTag",
        "services",
        "version",
    }:
        raise CanonicalError("a body field is missing or unknown")
    if body["contract"] != LIST_CONTRACT:
        raise CanonicalError("the contract is not muster-trust-list/1")
    version = body["version"]
    if type(version) is not int or type(version) is bool or version < 1:
        raise CanonicalError("the version is not an integer from 1")
    _hash_or_null(body["previousSHA256"])
    _hash_or_null(body["reopenTag"])
    _real_time(body["issuedAt"])
    _key_text(body["ownerKey"])
    if type(body["closed"]) is not bool:
        raise CanonicalError("closed is not a boolean")
    devices = body["devices"]
    if type(devices) is not list or len(devices) > MAX_DEVICES:
        raise CanonicalError("devices is not a list of at most 64")
    for device in devices:
        if type(device) is not dict or set(device) != {
            "deviceId",
            "name",
            "approvalKey",
            "requestKey",
            "readingKey",
            "notificationKey",
        }:
            raise CanonicalError("a device field is missing or unknown")
        device_id = device["deviceId"]
        if type(device_id) is not str or not DEVICE_ID_RE.fullmatch(device_id):
            raise CanonicalError("a device id is not d- and 24 hex")
        name = device["name"]
        if type(name) is not str or not 1 <= len(name) <= 40:
            raise CanonicalError("a device name is not 1 to 40 characters")
        for field in ("approvalKey", "requestKey", "readingKey", "notificationKey"):
            _key_text(device[field])
    services = body["services"]
    if type(services) is not dict or set(services) != set(SERVICE_KEYS):
        raise CanonicalError("the services keys are not the seven")
    for role in SERVICE_KEYS:
        if services[role] is not None:
            _key_text(services[role])
    counters = entry["countersignatures"]
    if type(counters) is not list or len(counters) > MAX_COUNTERSIGNATURES:
        raise CanonicalError("countersignatures is not a list of at most 64")
    for countersignature in counters:
        if type(countersignature) is not dict or set(countersignature) != {"deviceId", "signature"}:
            raise CanonicalError("a countersignature field is missing or unknown")
        counter_id = countersignature["deviceId"]
        if type(counter_id) is not str or not DEVICE_ID_RE.fullmatch(counter_id):
            raise CanonicalError("a countersignature device id is not d- and 24 hex")
        signature = countersignature["signature"]
        if type(signature) is not str or not SIGNATURE_RE.fullmatch(signature):
            raise CanonicalError("a signature is not in its pattern")
    # Duplicate device ids and repeated countersigner devices are checks 5 and 6 of the
    # chain walk (spec section 8), refused there with their own reasons, not at parse.
    encoded = canonical_encode(entry)
    if len(encoded) > MAX_ENTRY_BYTES:
        raise CanonicalError("the entry exceeds 65536 canonical bytes")
    return entry


def body_hash(entry):
    """SHA-256 of the canonical bytes of the body alone."""
    return hashlib.sha256(canonical_encode(entry["body"])).hexdigest()


def entry_hash(entry):
    """SHA-256 of the canonical bytes of the whole signed object."""
    return hashlib.sha256(canonical_encode(entry)).hexdigest()


def _owner_key_for(trust, version):
    """The key the owner history assigns to `version` as text, or None."""
    return muster_trust_files.history_key(trust.history, version)


def _verify_owner_signature(entry, trust):
    """Check 4, against the key the history assigns (never the entry's own ownerKey)."""
    assigned = _owner_key_for(trust, entry["body"]["version"])
    if assigned is None:
        return False
    return _verify_owner_signature_under(entry, assigned)


def _verify_owner_signature_under(entry, key_text):
    """The owner signature of one entry, verified under one base64url key."""
    key = muster_trust_files.load_p256(key_text)
    message = OWNER_PREFIX + canonical_encode(entry["body"])
    return verify_signed(key, entry["ownerSignature"], message)


def _countersignature_ok(entry, countersignature, previous_entry):
    """Rule A's condition: one countersignature by a device of the previous list."""
    if previous_entry is None:
        return False
    device_id = countersignature["deviceId"]
    device = None
    for candidate in previous_entry["body"]["devices"]:
        if candidate["deviceId"] == device_id:
            device = candidate
            break
    if device is None:
        return False
    key = muster_trust_files.load_p256(device["approvalKey"])
    message = COUNTERSIGN_PREFIX + canonical_encode(entry["body"])
    return verify_signed(key, countersignature["signature"], message)


def _server_keys_present(body):
    return any(body["services"][role] is not None for role in SERVER_KEYS)


def verify_entry(entry, trust, held):
    """Spec section 8's checks, in order, for one entry; or ChainRefused.

    `held` is the previous applied entry or None.  A rule C entry is refused
    `reopen_unavailable` while spec section 17A is open (the frozen version 5 rule)."""
    body = entry["body"]
    version = body["version"]
    held_version = None if held is None else held["body"]["version"]

    # Check 1: the version steps by one from what is held.
    if held is None:
        if version != 1:
            raise ChainRefused(version, "version_gap")
    elif version != held_version + 1:
        raise ChainRefused(version, "version_gap")

    # Check 2: the previous body hash.
    if held is None:
        if body["previousSHA256"] is not None:
            raise ChainRefused(version, "first_rule")
    elif body["previousSHA256"] != body_hash(held):
        raise ChainRefused(version, "previous_hash")

    # Check 3: the owner key the history assigns, and the history line's hash.
    assigned = _owner_key_for(trust, version)
    if assigned is None or body["ownerKey"] != assigned:
        raise ChainRefused(version, "owner_key")
    for line in trust.history:
        if line["toVersion"] == version and line["toSHA256"] != body_hash(entry):
            raise ChainRefused(version, "history_hash")

    # Check 4: the owner signature, under the assigned key.
    if not _verify_owner_signature(entry, trust):
        raise ChainRefused(version, "owner_signature")

    # Check 5: no two devices share a device id (also enforced by the strict parse).
    devices = body["devices"]
    if len({device["deviceId"] for device in devices}) != len(devices):
        raise ChainRefused(version, "duplicate_device")

    # Check 6: no two countersignatures name one device (also enforced at parse).
    counters = entry["countersignatures"]
    if len({item["deviceId"] for item in counters}) != len(counters):
        raise ChainRefused(version, "countersignature")

    # Check 7: closed exactly when no devices.
    if body["closed"] != (len(devices) == 0):
        raise ChainRefused(version, "closed_rule")

    # Check 8: the one rule that applies.
    if held is None:
        # First.
        if body["closed"] or counters or body["reopenTag"] is not None:
            raise ChainRefused(version, "first_rule")
        return
    previous_body = held["body"]
    if previous_body["closed"] and not body["closed"]:
        # C.  Reopen: OPEN, refused while spec section 17A is unsettled.
        raise ChainRefused(version, "reopen_unavailable")
    if body["closed"]:
        # B.  Close.
        if counters or body["reopenTag"] is not None:
            raise ChainRefused(version, "closed_rule")
        for role in SERVICE_KEYS:
            if body["services"][role] is not None and (
                body["services"][role] != previous_body["services"][role]
            ):
                raise ChainRefused(version, "services_changed")
        if _server_keys_present(previous_body) and not _server_keys_present(body):
            raise ChainRefused(version, "server_keys_removed")
        return
    # A.  Normal change.
    if body["reopenTag"] is not None:
        raise ChainRefused(version, "first_rule")
    if not counters:
        raise ChainRefused(version, "countersignature")
    for countersignature in counters:
        if not _countersignature_ok(entry, countersignature, held):
            raise ChainRefused(version, "countersignature")
    if _server_keys_present(previous_body) and not _server_keys_present(body):
        raise ChainRefused(version, "server_keys_removed")


def verify_chain(entries, trust, held):
    """A whole chain, accepted or refused as one; the newest entry when accepted."""
    current = held
    for raw in entries:
        entry = raw if isinstance(raw, dict) else parse_signed_entry(raw)
        verify_entry(entry, trust, current)
        current = entry
    if current is None:
        raise ChainRefused(0, "version_gap")
    return current


# ---------------------------------------------------------------------------
# The publisher's own state: its stored list, read and written with the design's rules.


def _open_own_file(path, create_mode=None):
    """Open a file of the publisher's own home with the spec's file checks, or None."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        if create_mode is None:
            return None
        directory = os.path.dirname(str(path)) or "."
        name = os.path.basename(str(path))
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, create_mode, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        # O_NOFOLLOW on a link, a permission hole, anything unreadable: the stored
        # state cannot be used, which is the spec's state-unsafe answer (section 12).
        raise StateUnsafe("a stored file cannot be opened") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise StateUnsafe("a stored file is not a regular file")
        if info.st_uid != os.geteuid():
            raise StateUnsafe("a stored file is not the publisher's own")
        if info.st_mode & 0o077:
            raise StateUnsafe("a stored file is readable or writable by group or others")
        if info.st_nlink > 1:
            raise StateUnsafe("a stored file has more than one link")
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_stored_list(path):
    """The publisher's stored signed list, or None when nothing is held."""
    fd = _open_own_file(path)
    if fd is None:
        return None
    try:
        info = os.fstat(fd)
        if not 1 <= info.st_size <= MAX_STORED_BYTES:
            raise StateUnsafe("the stored list is empty or too large")
        data = os.pread(fd, info.st_size, 0)
        while len(data) < info.st_size:
            chunk = os.pread(fd, info.st_size - len(data), len(data))
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    return parse_signed_entry(data)


def _sweep_stored_temps(directory):
    """Remove stale temporary files of earlier stored-list writes; ignore every error."""
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        if not (name.startswith(STORED_TEMP_PREFIX) and name.endswith(STORED_TEMP_SUFFIX)):
            continue
        middle = name[len(STORED_TEMP_PREFIX) : -len(STORED_TEMP_SUFFIX)]
        if len(middle) != 16 or any(ch not in "0123456789abcdef" for ch in middle):
            continue
        try:
            info = os.lstat(os.path.join(directory, name))
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                continue
            if info.st_nlink != 1:
                continue
            os.unlink(os.path.join(directory, name))
        except OSError:
            continue


def store_list(path, entry):
    """The newest accepted list, written by temp, fsync, rename and directory fsync."""
    directory = os.path.dirname(str(path)) or "."
    name = os.path.basename(str(path))
    _sweep_stored_temps(directory)
    data = canonical_encode(entry)
    temp = STORED_TEMP_PREFIX + os.urandom(8).hex() + STORED_TEMP_SUFFIX
    dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(
            temp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=dir_fd,
        )
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.rename(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        os.fsync(dir_fd)
    except BaseException:
        try:
            os.unlink(temp, dir_fd=dir_fd)
        except OSError:
            pass
        raise
    finally:
        os.close(dir_fd)


# ---------------------------------------------------------------------------
# Readings: the envelope, the seal and the signature.


def utc_now():
    """The wire time of now, UTC, whole seconds."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def build_envelope(
    entry_signed, source, schema, collected_at, published_at, trust_version, recipients, ciphertexts
):
    """The reading envelope of the design's Readings And Projections section."""
    return {
        "contract": READING_CONTRACT,
        "host": "server",
        "source": source,
        "schema": schema,
        "collectedAt": collected_at,
        "publishedAt": published_at,
        "trustListVersion": trust_version,
        "recipients": recipients,
        "ciphertext": ciphertexts,
    }


def sign_envelope(envelope, signing_key):
    """Sign the completed envelope, including every recipient's sealed bytes."""
    body = {key: value for key, value in envelope.items() if key != "signature"}
    body["keyId"] = key_id(signing_key.public_key())
    if not _has_recipient_blobs(body):
        raise ValueError("a reading needs one sealed blob per recipient")
    body["signature"] = sign_bytes(signing_key, READING_PREFIX + canonical_encode(body))
    return body


def _has_recipient_blobs(body):
    recipients = body.get("recipients")
    blobs = body.get("ciphertext")
    return (
        type(recipients) is list
        and 0 < len(recipients) <= MAX_DEVICES
        and all(type(item) is str and item for item in recipients)
        and len(set(recipients)) == len(recipients)
        and type(blobs) is list
        and len(blobs) == len(recipients)
        and all(
            type(blob) is dict
            and all(type(blob.get(field)) is str and blob[field] for field in ("enc", "ct"))
            for blob in blobs
        )
    )


def _verified_reading(envelope, public_key):
    """Return only the bytes authenticated by the caller's trusted publisher key."""
    if not isinstance(public_key, ec.EllipticCurvePublicKey) or not isinstance(
        public_key.curve, ec.SECP256R1
    ):
        return None
    if type(envelope) is not dict or envelope.get("contract") != READING_CONTRACT:
        return None
    if envelope.get("keyId") != key_id(public_key) or not _has_recipient_blobs(envelope):
        return None
    signature = envelope.get("signature")
    if type(signature) is not str or not SIGNATURE_RE.fullmatch(signature):
        return None
    try:
        encoded = canonical_encode({k: v for k, v in envelope.items() if k != "signature"})
    except (CanonicalError, RecursionError):
        return None
    if not verify_signed(public_key, signature, READING_PREFIX + encoded):
        return None
    return encoded


def envelope_verify(envelope, public_key):
    """Reject legacy header-only signatures, including on otherwise valid readings."""
    return _verified_reading(envelope, public_key) is not None


def seal_reading(
    recipients_with_keys,
    plaintext,
    signing_key,
    source,
    schema,
    collected_at,
    published_at,
    trust_version,
    host="server",
    ephemeral_key=None,
):
    """One signed, sealed reading per recipient; the signed envelope."""
    header = {
        "contract": READING_CONTRACT,
        "host": host,
        "source": source,
        "schema": schema,
        "collectedAt": collected_at,
        "publishedAt": published_at,
        "trustListVersion": trust_version,
        "recipients": [device_id for device_id, _key in recipients_with_keys],
        "ciphertext": None,
        "keyId": key_id(signing_key.public_key()),
    }
    # Only HPKE associated data uses the header with null ciphertext.  The
    # publisher signature below authenticates the completed array.
    aad = READING_PREFIX + canonical_encode(header)
    blobs = []
    for _device_id, key in recipients_with_keys:
        enc, ciphertext = hpke_seal(
            key, plaintext, aad, info=SEAL_INFO, ephemeral_key=ephemeral_key
        )
        blobs.append({"enc": b64url_encode(enc), "ct": b64url_encode(ciphertext)})
    header["ciphertext"] = blobs
    return sign_envelope(header, signing_key)


def open_reading(envelope, device_id, device_private_key, *, publisher_key):
    """Verify against the pinned publisher key before opening this device's blob."""
    encoded = _verified_reading(envelope, publisher_key)
    if encoded is None:
        return None
    # Consume exactly the verified bytes, independent of the caller's mutable object.
    header = canonical_parse(encoded)
    if device_id not in header["recipients"]:
        return None
    blob = header["ciphertext"][header["recipients"].index(device_id)]
    header["ciphertext"] = None
    aad = READING_PREFIX + canonical_encode(header)
    try:
        enc = b64url_decode_strict(blob["enc"])
        ciphertext = b64url_decode_strict(blob["ct"])
    except (ValueError, KeyError, TypeError):
        return None
    return hpke_open(device_private_key, enc, ciphertext, aad, info=SEAL_INFO)


# ---------------------------------------------------------------------------
# The heartbeat: the ack body of spec section 13, signed with the publisher's own key.


def heartbeat_body(held_version, held_hash, closed, signed_by_current_key, at):
    """The ack body; every verifier reads a null version first (spec sections 10 and 13)."""
    return {
        "contract": ACK_CONTRACT,
        "helperTrustListVersion": held_version,
        "closed": closed,
        "signedByCurrentKey": signed_by_current_key,
        "trustListSHA256": held_hash,
        "finalRefusals": [],
        "at": at,
    }


def sign_heartbeat(body, signing_key):
    """The signed heartbeat: the ack body under the publisher's key, same prefix."""
    data = ACK_PREFIX + canonical_encode(body)
    return {
        "protocol": PUB_PROTOCOL,
        "kind": "ack",
        "body": body,
        "keyId": key_id(signing_key.public_key()),
        "signature": sign_bytes(signing_key, data),
    }


def heartbeat_verify(signed, public_key):
    """True when the heartbeat's signature verifies under the given publisher key."""
    body = signed.get("body")
    if type(body) is not dict:
        return False
    data = ACK_PREFIX + canonical_encode(body)
    return verify_signed(public_key, signed.get("signature"), data)


# ---------------------------------------------------------------------------
# The publisher: one run, from the spool to the upload adapter.


class RunReport:
    """What one run did: readings published, drops counted, the heartbeat, any refusal."""

    def __init__(self):
        self.readings = []
        self.heartbeat = None
        self.dropped = 0
        self.dropped_fields = []
        self.refused_sources = []
        self.missing_sources = []
        self.pin_unsafe = False

    def as_dict(self):
        return {
            "readings": [reading["source"] for reading in self.readings],
            "dropped": self.dropped,
            "refusedSources": self.refused_sources,
            "missingSources": self.missing_sources,
            "pinUnsafe": self.pin_unsafe,
        }


class Publisher:
    """One muster-pub: spool in, sealed and signed readings out, heartbeat every run."""

    def __init__(
        self,
        spool_dir=None,
        etc_dir=muster_trust_files.ETC_DIR,
        stored_list_path=None,
        signing_key=None,
        upload=None,
        host="server",
        roots=None,
        volume_labels=None,
        trust_root_uid=0,
        clock=time.time,
        read_bridge=False,
    ):
        self.spool_dir = spool_dir
        self.etc_dir = etc_dir
        self.stored_list_path = stored_list_path
        self.signing_key = signing_key  # the key itself, or a callable returning it
        self.upload = upload  # callable(kind, payload_bytes) or None
        self.host = host
        self.roots = dict(roots or {})
        self.volume_labels = dict(volume_labels or {})
        self.trust_root_uid = trust_root_uid
        self.clock = clock
        self.read_bridge = read_bridge

    def _key(self):
        return self.signing_key() if callable(self.signing_key) else self.signing_key

    def _now(self):
        """The wire time of the injected clock (real time unless a test injects one)."""
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))

    def _emit(self, kind, obj):
        if self.upload is not None:
            self.upload(kind, canonical_encode(obj))

    # -- the spool side

    def _schema_version_of(self, source, payload):
        field = {"eavesdropper-status": "schema"}.get(source, "schemaVersion")
        if isinstance(payload, dict) and field in payload:
            version = payload[field]
            if type(version) is int and type(version) is not bool and version >= 1:
                return version
            raise ProjectionRefused(f"{source} has a bad {field}")
        return 1

    def _collected_at_of(self, source, payload):
        # Audit tails and the allowlist have no report-level collection time.
        if source in ("server-ops-audit-tail", "resource-policy-audit-tail", "ops-allowlist"):
            return self._now()
        field = "generated_at" if source == "eavesdropper-status" else "generatedAt"
        collected = _report_time(payload.get(field))
        if collected is None:
            raise ProjectionRefused(f"{source} has an invalid {field}")
        return collected

    def _reading_for(self, report, source, payload, trust_version, devices):
        schema = self._schema_version_of(source, payload)
        projected, stats = project_source(source, schema, payload, self.roots, self.volume_labels)
        report.dropped += stats["dropped"]
        report.dropped_fields.extend(stats["dropped_fields"])
        reading = {"source": source, "schema": schema, "reading": projected}
        if not devices:
            return reading  # no recipient: the projected reading stays unpublished
        plaintext = canonical_encode(projected)
        collected = self._collected_at_of(source, projected)
        published = datetime.datetime.fromtimestamp(self.clock(), datetime.UTC)
        envelope = seal_reading(
            devices,
            plaintext,
            self._key(),
            source,
            schema,
            collected,
            published.isoformat().replace("+00:00", "Z"),
            trust_version,
            host=self.host,
        )
        self._emit("reading", envelope)
        return reading

    def _audit_tail_payload(self, spool, name):
        data = spool.read_bytes(name)
        if data is None:
            return None
        rows = []
        if data:
            # The producer publishes only complete rows, so the file ends with a line
            # feed; anything else is refused instead of published short.
            if not data.endswith(b"\n"):
                raise ProjectionRefused(f"{name} does not end with a line feed")
            for line in data.split(b"\n")[:-1]:
                if line:
                    rows.append(canonical_parse(line))
        return {"rows": rows}

    def _inventory_payloads(self, spool, report):
        """Every platform file of `server-seat-inventory`, keyed by platform name."""
        try:
            fd = os.open(
                muster_spool.SEAT_INVENTORY_DIR,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=spool.fd,
            )
        except FileNotFoundError:
            return {}
        except OSError:
            raise StateUnsafe("the inventory directory cannot be opened") from None
        try:
            payloads = {}
            for name in sorted(os.listdir(fd)):
                if not muster_spool.platform_name_ok(name):
                    continue
                data = spool.read_inventory(name)
                if data is None:
                    continue
                try:
                    payloads[name] = canonical_parse(data)
                except CanonicalError as error:
                    report.refused_sources.append(
                        f"{muster_spool.SEAT_INVENTORY_DIR}/{name}: {error}"
                    )
            return payloads
        finally:
            os.close(fd)

    def collect(self, report):
        """Read every spool source and yield `(source, platform, payload)` triples.

        A malformed source is refused in isolation, preserving the heartbeat.
        Fleet View's raw status wrapper may carry a floating-point duration.
        Signed readings and all other source documents use the strict format."""
        with muster_spool.Spool(self.spool_dir) as spool:
            sources = (
                (muster_spool.SERVER_STATUS, muster_spool.EAVESDROPPER_STATUS)
                if self.read_bridge
                else (
                    muster_spool.SERVER_STATUS,
                    muster_spool.RESOURCE_STATUS,
                    muster_spool.DOCTOR_REPORT,
                    muster_spool.FLEET_VIEW_LANES,
                    muster_spool.EAVESDROPPER_STATUS,
                    muster_spool.OPS_ALLOWLIST,
                )
            )
            for name in sources:
                data = spool.read_bytes(name)
                if data is None:
                    report.missing_sources.append(name)
                    continue
                try:
                    if self.read_bridge:
                        payload = _parse_bridge_status(data, name)
                    elif name == muster_spool.FLEET_VIEW_LANES:
                        payload = _parse_fleet_view_spool(data)
                    else:
                        payload = canonical_parse(data)
                except (CanonicalError, ProjectionRefused) as error:
                    report.refused_sources.append(f"{name}: {error}")
                    continue
                yield name, None, payload
            if self.read_bridge:
                return
            for name in (
                muster_spool.SERVER_OPS_AUDIT_TAIL,
                muster_spool.RESOURCE_POLICY_AUDIT_TAIL,
            ):
                try:
                    payload = self._audit_tail_payload(spool, name)
                except (CanonicalError, ProjectionRefused) as error:
                    report.refused_sources.append(f"{name}: {error}")
                    continue
                if payload is None:
                    report.missing_sources.append(name)
                else:
                    yield name, None, payload
            for platform, payload in self._inventory_payloads(spool, report).items():
                yield muster_spool.SEAT_INVENTORY_DIR, platform, payload

    # -- the trust side

    def held_state(self, trust):
        """The stored list's entry, version, body hash, closed flag and currency.

        `signedByCurrentKey` is whether the stored list's owner signature verifies under
        the key pinned right now: an acknowledgement naming no list never counts as
        proof of anything (spec sections 10 and 13)."""
        entry = read_stored_list(self.stored_list_path)
        if entry is None or trust is None:
            return None, None, False, False, None
        current = _verify_owner_signature_under(entry, trust.owner_key)
        return (entry, entry["body"]["version"], entry["body"]["closed"], current, body_hash(entry))

    def apply_chain(self, entries_data):
        """Verify a delivered chain and store the newest entry; refused as one."""
        trust = muster_trust_files.read_trust_files(self.etc_dir, self.trust_root_uid)
        held = read_stored_list(self.stored_list_path)
        newest = verify_chain(entries_data, trust, held)
        if self.stored_list_path is not None:
            store_list(self.stored_list_path, newest)
        return newest

    def sync_bridge_chain(self, data):
        """Apply a complete Hub chain only if it preserves the held entry and signing role."""
        if len(data) > MAX_ENTRY_BYTES:
            raise CanonicalError("the bridge chain is too large")
        document = canonical_parse(data)
        if type(document) is not dict or set(document) not in ({"chain"}, {"chain", "protocol"}):
            raise CanonicalError("not a bridge trust chain")
        if "protocol" in document and document["protocol"] != "muster-helper/1":
            raise CanonicalError("unknown bridge trust protocol")
        chain = document["chain"]
        if type(chain) is not list or not 1 <= len(chain) <= MAX_BRIDGE_CHAIN_ENTRIES:
            raise CanonicalError("invalid bridge trust chain length")
        entries = [parse_signed_entry(canonical_encode(raw)) for raw in chain]
        held = read_stored_list(self.stored_list_path)
        if held is not None:
            version = held["body"]["version"]
            if version > len(entries) or entry_hash(entries[version - 1]) != entry_hash(held):
                raise ChainRefused(version, "bridge_history_mismatch")
        trust = muster_trust_files.read_trust_files(self.etc_dir, self.trust_root_uid)
        newest = verify_chain(entries, trust, None)
        body = newest["body"]
        if not body["closed"] and body["services"]["serverPublisher"] != b64url_encode(
            key_spki_der(self._key())
        ):
            raise ChainRefused(body["version"], "publisher_key")
        if held is None or body["version"] != held["body"]["version"]:
            store_list(self.stored_list_path, newest)
        return newest

    # -- one run

    def run(self):
        """Read, project, seal, upload and acknowledge; the run's report."""
        report = RunReport()
        key = self._key()
        try:
            trust = muster_trust_files.read_trust_files(self.etc_dir, self.trust_root_uid)
        except muster_trust_files.TrustFilesUnsafe:
            report.pin_unsafe = True
            trust = None
        entry, version, closed, current, held_hash = self.held_state(trust)
        if self.read_bridge and (entry is None or closed):
            return report
        if self.read_bridge and (
            not current
            or entry["body"]["services"]["serverPublisher"] != b64url_encode(key_spki_der(key))
        ):
            raise ChainRefused(version, "publisher_key")
        devices = []
        if entry is not None and not closed:
            for device in entry["body"]["devices"]:
                devices.append(
                    (device["deviceId"], muster_trust_files.load_p256(device["readingKey"]))
                )
        for source, platform, payload in self._collect_safe(report):
            try:
                reading = self._reading_for(report, source, payload, version, devices)
                if platform is not None:
                    reading["platform"] = platform
                report.readings.append(reading)
            except (ProjectionRefused, CanonicalError) as error:
                report.refused_sources.append(f"{source}: {error}")
        body = heartbeat_body(
            version,
            held_hash,
            closed,
            current,
            self._now(),
        )
        signed = sign_heartbeat(body, key)
        report.heartbeat = signed
        self._emit("heartbeat", signed)
        return report

    def _collect_safe(self, report):
        """The spool's sources; a spool-level failure stops the readings, not the ack."""
        try:
            yield from self.collect(report)
        except (
            muster_spool.SpoolUnsafe,
            muster_spool.SpoolWriteFailed,
            StateUnsafe,
            OSError,
        ) as error:
            report.refused_sources.append(f"spool: {error}")
