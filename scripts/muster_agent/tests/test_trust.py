"""The trust-list chain: the spec section 16 vectors, rules First, A and B, and the
frozen refusal of a reopen with `reopen_unavailable`."""

import hashlib
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
for _path in (os.path.dirname(_HERE), _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import unittest

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

import _vectors
import muster_pub
import muster_trust_files

HASHES = {
    "Version 1",
    "Version 2 (rule A)",
    "Version 3 (rule B, closed)",
    "Version 4 (rule C, reopened)",
    "Version 4, signed again at 20:55 (T22, R5)",
}

# The bold Test Keys headings the spec prints (the reading and notification keys appear
# only inside the lists, so their publics are checked against the list vectors below).
PRINTED_KEYS = {
    "owner",
    "owner after rotation (T24 only)",
    "rogue owner (not pinned)",
    "server helper",
    "device A approval",
    "device A request",
    "device B approval",
    "device C approval",
    "device X approval (not on any list)",
    "rogue helper (not enrolled)",
}

# Where each device's reading and notification keys stand inside the list vectors.
LIST_KEYS = {
    "Version 1": (0, "device A"),
    "Version 2 (rule A)": (1, "device B"),
    "Version 4 (rule C, reopened)": (0, "device C"),
}

# The chain vectors of spec section 16: held before, and, under version 5 as frozen, the
# expected reason.  Every rule C entry is `reopen_unavailable` (the frozen T23 outcome).
CHAIN_CASES = [
    ("**T6 list**", "v1", "services_changed"),
    ("**T7 list**", "v1", "previous_hash"),
    ("**T8 list**", "v3", "reopen_unavailable"),
    ("**T10 list**", "v1", "version_gap"),
    ("**T11 list**", "v1", "owner_key"),
    ("**T12 list**", "v1", "owner_signature"),
    ("**T13 list**", "v1", "duplicate_device"),
    ("**T14 list**", "v1", "countersignature"),
    ("**T15 list**", "v3", "reopen_unavailable"),
    ("**T16 list**", "v1", "closed_rule"),
    ("**T17 list**", "nothing", "first_rule"),
    ("**T18 list**", "v3", "reopen_unavailable"),
    ("**T19 list**", "v1", "server_keys_removed"),
    ("**T20 list**", "v3", "reopen_unavailable"),
    ("**T21 list**", "v3", "reopen_unavailable"),
    ("**T25 list**", "v1", "server_keys_removed"),
    ("**T26 list**", "nothing", "owner_signature"),
    ("**T27 list**", "v1", "countersignature"),
]


class TestKeys(unittest.TestCase):
    def test_derived_public_keys_match_the_spec(self):
        for label in PRINTED_KEYS:
            printed = _vectors.key_block_b64url(label)
            self.assertEqual(_vectors.test_public_b64url(label), printed, label)

    def test_key_id_matches_the_signed_answer_vector(self):
        # Spec section 13's plan vector prints keyId 38fbd10025f412d0 for the helper
        # whose public half is serverHelper on Version 1: the first 16 hex of the SHA-256
        # of the DER SubjectPublicKeyInfo.
        raw = _vectors.json_text_block("**Version 1**").strip().encode("ascii")
        entry = muster_pub.parse_signed_entry(raw)
        helper = muster_trust_files.load_p256(entry["body"]["services"]["serverHelper"])
        self.assertEqual(muster_pub.key_id(helper), "38fbd10025f412d0")

    def test_derived_reading_and_notification_keys_match_the_lists(self):
        for name, (index, label) in LIST_KEYS.items():
            entry = muster_pub.parse_signed_entry(
                _vectors.json_text_block(f"**{name}**").strip().encode("ascii")
            )
            device = entry["body"]["devices"][index]
            self.assertEqual(
                _vectors.test_public_b64url(f"{label} reading"),
                device["readingKey"], name,
            )
            self.assertEqual(
                _vectors.test_public_b64url(f"{label} notification"),
                device["notificationKey"], name,
            )


class TrustListVectors(unittest.TestCase):
    def setUp(self):
        self.tree = _vectors.TempTree()
        self.trust = muster_trust_files.read_trust_files(
            self.tree.etc_dir, root_uid=os.getuid()
        )
        self.entries = {}
        for name in HASHES:
            raw = _vectors.json_text_block(f"**{name}**").strip().encode("ascii")
            self.entries[name] = muster_pub.parse_signed_entry(raw)

    def tearDown(self):
        self.tree.close()

    def _raw(self, name):
        return _vectors.json_text_block(f"**{name}**").strip().encode("ascii")

    def _spec_hashes(self, name):
        """The body and entry hashes the spec prints in the vector's heading line."""
        text = _vectors.spec_text()
        heading = re.search(
            r"\*\*" + re.escape(name) + r"\*\*, canonical body SHA-256 `([0-9a-f]{64})`,"
            r" entry SHA-256 `([0-9a-f]{64})`:", text)
        self.assertIsNotNone(heading, name)
        return heading.group(1), heading.group(2)

    def test_entry_and_body_hashes(self):
        for name in sorted(HASHES):
            body_hex, entry_hex = self._spec_hashes(name)
            entry = self.entries[name]
            self.assertEqual(muster_pub.body_hash(entry), body_hex, name)
            self.assertEqual(muster_pub.entry_hash(entry), entry_hex, name)

    def test_t1_first_list_accepted(self):
        held = muster_pub.verify_chain([self._raw("Version 1")], self.trust, None)
        self.assertEqual(held["body"]["version"], 1)
        self.assertFalse(held["body"]["closed"])

    def test_t2_rule_a_accepted(self):
        held = muster_pub.verify_chain(
            [self._raw("Version 1"), self._raw("Version 2 (rule A)")], self.trust, None
        )
        self.assertEqual(held["body"]["version"], 2)
        self.assertEqual(len(held["body"]["devices"]), 2)

    def test_t3_rule_b_close_accepted(self):
        held = muster_pub.verify_chain(
            [
                self._raw("Version 1"),
                self._raw("Version 2 (rule A)"),
                self._raw("Version 3 (rule B, closed)"),
            ],
            self.trust,
            None,
        )
        self.assertTrue(held["body"]["closed"])

    def test_t22_a_second_valid_version_4_passes_checks_but_is_a_reopen(self):
        # Under version 5 as frozen this is the T23 outcome: checks 1 to 7 pass and rule
        # C is refused `reopen_unavailable`, a non-final reason.
        v3 = self.entries["Version 3 (rule B, closed)"]
        with self.assertRaises(muster_pub.ChainRefused) as caught:
            muster_pub.verify_entry(self.entries["Version 4, signed again at 20:55 (T22, R5)"],
                                    self.trust, v3)
        self.assertEqual(caught.exception.reason, "reopen_unavailable")

    def test_t4_reopen_refused_reopen_unavailable(self):
        v3 = self.entries["Version 3 (rule B, closed)"]
        with self.assertRaises(muster_pub.ChainRefused) as caught:
            muster_pub.verify_entry(self.entries["Version 4 (rule C, reopened)"],
                                    self.trust, v3)
        self.assertEqual(caught.exception.reason, "reopen_unavailable")
        self.assertEqual(caught.exception.version, 4)

    def test_t5_whole_history_refused_at_the_fourth_entry(self):
        raws = [
            self._raw("Version 1"),
            self._raw("Version 2 (rule A)"),
            self._raw("Version 3 (rule B, closed)"),
            self._raw("Version 4 (rule C, reopened)"),
        ]
        with self.assertRaises(muster_pub.ChainRefused) as caught:
            muster_pub.verify_chain(raws, self.trust, None)
        self.assertEqual(caught.exception.version, 4)
        self.assertEqual(caught.exception.reason, "reopen_unavailable")

    def test_reopen_never_accepted_even_with_a_well_formed_record_absent(self):
        # The refusal comes before any read of the reopen record: the fixture here has
        # no reopen-codes.jsonl at all, and the outcome is the same.
        v3 = self.entries["Version 3 (rule B, closed)"]
        with self.assertRaises(muster_pub.ChainRefused) as caught:
            muster_pub.verify_entry(self.entries["Version 4 (rule C, reopened)"],
                                    self.trust, v3)
        self.assertEqual(caught.exception.reason, "reopen_unavailable")

    def test_chain_vectors(self):
        held_by = {
            "v1": self.entries["Version 1"],
            "v3": self.entries["Version 3 (rule B, closed)"],
            "nothing": None,
        }
        for heading, held_name, reason in CHAIN_CASES:
            entry = muster_pub.parse_signed_entry(_vectors.json_text_block(heading).strip()
                                                  .encode("ascii"))
            with self.assertRaises(muster_pub.ChainRefused) as caught:
                muster_pub.verify_entry(entry, self.trust, held_by[held_name])
            self.assertEqual(caught.exception.reason, reason, heading)

    def test_owner_signature_verifies_with_the_derived_owner_key(self):
        owner = _vectors.test_private_key("owner")
        entry = self.entries["Version 1"]
        message = muster_pub.OWNER_PREFIX + muster_pub.canonical_encode(entry["body"])
        self.assertTrue(
            muster_pub.verify_signed(owner, entry["ownerSignature"], message)
        )

    def test_countersignature_verifies_with_device_a_approval_key(self):
        device_a = _vectors.test_private_key("device A approval")
        entry = self.entries["Version 2 (rule A)"]
        countersignature = entry["countersignatures"][0]
        message = muster_pub.COUNTERSIGN_PREFIX + muster_pub.canonical_encode(entry["body"])
        self.assertTrue(
            muster_pub.verify_signed(device_a, countersignature["signature"], message)
        )

    def test_tampered_body_breaks_the_owner_signature(self):
        import copy

        entry = copy.deepcopy(self.entries["Version 1"])
        entry["body"]["issuedAt"] = "2026-11-07T20:00:01Z"
        owner = _vectors.test_private_key("owner")
        message = muster_pub.OWNER_PREFIX + muster_pub.canonical_encode(entry["body"])
        self.assertFalse(
            muster_pub.verify_signed(owner, entry["ownerSignature"], message)
        )

    def test_signature_with_stray_trailing_bits_is_refused(self):
        # Spec section 5, v5.4: base64url is canonical, so text that decodes to whole
        # bytes only with stray trailing bits is refused before any DER is looked at.
        der = _vectors.test_private_key("owner").sign(
            b"anything", ec.ECDSA(hashes.SHA256())
        )
        canonical = muster_pub.b64url_encode(der)
        self.assertEqual(muster_pub.b64url_decode_strict(canonical), der)
        # "AB" and "AA" both decode to one zero byte; only "AA" re-encodes to itself.
        stray = canonical[:-2] + "AB" if canonical.endswith(("AA", "AB")) else None
        if stray is None:
            # The last two characters do not end on a byte boundary case; build one.
            stray = "AB"
        with self.assertRaises(ValueError):
            muster_pub.b64url_decode_strict(stray)
        owner = _vectors.test_private_key("owner").public_key()
        self.assertFalse(muster_pub.verify_signed(owner, stray, b"anything"))

    def test_t24_refused_history_hash_under_the_rotated_history(self):
        pin = _vectors.key_block_b64url("owner after rotation (T24 only)")
        history = _vectors.plain_block("### Pin, Owner History And Reopen Record", 3)
        with _vectors.TempTree(history_line=history, pin=pin) as tree:
            trust = muster_trust_files.read_trust_files(tree.etc_dir, root_uid=os.getuid())
            entry = muster_pub.parse_signed_entry(
                _vectors.json_text_block("**T24 list**").strip().encode("ascii")
            )
            with self.assertRaises(muster_pub.ChainRefused) as caught:
                muster_pub.verify_entry(entry, trust, None)
            self.assertEqual(caught.exception.reason, "history_hash")


class ParseStrictness(unittest.TestCase):
    def test_missing_body_field_refused(self):
        raw = _vectors.json_text_block("**Version 1**").strip()
        parsed = muster_pub.canonical_parse(raw.encode("ascii"))
        del parsed["body"]["reopenTag"]
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.parse_signed_entry(muster_pub.canonical_encode(parsed))

    def test_unknown_body_field_refused(self):
        raw = _vectors.json_text_block("**Version 1**").strip()
        parsed = muster_pub.canonical_parse(raw.encode("ascii"))
        parsed["body"]["extra"] = 1
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.parse_signed_entry(muster_pub.canonical_encode(parsed))

    def test_other_contract_refused(self):
        raw = _vectors.json_text_block("**Version 1**").strip()
        parsed = muster_pub.canonical_parse(raw.encode("ascii"))
        parsed["body"]["contract"] = "muster-trust-list/2"
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.parse_signed_entry(muster_pub.canonical_encode(parsed))

    def test_compressed_point_refused(self):
        raw = _vectors.json_text_block("**Version 1**").strip()
        parsed = muster_pub.canonical_parse(raw.encode("ascii"))
        # The 59-byte SubjectPublicKeyInfo of a compressed point: the fixed DER prefix of
        # the uncompressed form differs, so the shared loader refuses it (v5.4, section 5).
        compressed_spki = (
            b"\x30\x39\x30\x13\x06\x07\x2a\x86\x48\xce\x3d\x02\x01"
            b"\x06\x08\x2a\x86\x48\xce\x3d\x03\x01\x07"
            b"\x03\x42\x00\x02" + b"\x01" * 32
        )
        self.assertEqual(len(compressed_spki), 59)
        parsed["body"]["ownerKey"] = muster_pub.b64url_encode(compressed_spki)
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.parse_signed_entry(muster_pub.canonical_encode(parsed))

    def test_size_cap_refused(self):
        entry = muster_pub.parse_signed_entry(
            _vectors.json_text_block("**Version 1**").strip().encode("ascii")
        )
        import copy

        big = copy.deepcopy(entry)
        big["body"]["devices"][0]["name"] = "x" * 40
        while True:
            entry_bytes = muster_pub.canonical_encode(big)
            if len(entry_bytes) > muster_pub.MAX_ENTRY_BYTES:
                break
            big["body"]["devices"].append(copy.deepcopy(big["body"]["devices"][0]))
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.parse_signed_entry(entry_bytes)


if __name__ == "__main__":
    unittest.main()
