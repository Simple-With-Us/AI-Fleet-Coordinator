"""The canonical bytes of spec section 2, against the spec section 16 vectors."""

import hashlib
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
for _path in (os.path.dirname(_HERE), _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import json
import unittest

import muster_pub


class CanonicalFormVector(unittest.TestCase):
    """The one vector of spec section 16, Canonical Form, byte for byte."""

    def setUp(self):
        import _vectors

        self.source_text = _vectors.canonical_form_source()
        self.expected_text = _vectors.canonical_form_expected()
        self.expected_sha256 = (
            "ed2ca98a1b511830878f0ac78679fc93aa79617fa3cb99001328163f55705ce4"
        )

    def test_vector_bytes(self):
        value = muster_pub.canonical_parse(self.source_text)
        encoded = muster_pub.canonical_encode(value)
        self.assertEqual(encoded.decode("ascii"), self.expected_text)

    def test_vector_sha256(self):
        encoded = muster_pub.canonical_encode(muster_pub.canonical_parse(self.source_text))
        self.assertEqual(hashlib.sha256(encoded).hexdigest(), self.expected_sha256)

    def test_json_module_loads_the_source(self):
        # The source vector is out of order and spaced; the strict parser reads it anyway,
        # because input formatting does not matter (spec section 5).
        value = muster_pub.canonical_parse(self.source_text)
        self.assertEqual(value["z"], "fleet-ops-plan/1")


class EncoderRules(unittest.TestCase):
    def test_keys_sort_by_bytes(self):
        encoded = muster_pub.canonical_encode({"a9": 1, "a10": 2, "B": 3, "a": 4})
        self.assertEqual(encoded, b'{"B":3,"a":4,"a10":2,"a9":1}')

    def test_null_members_written(self):
        self.assertEqual(muster_pub.canonical_encode({"a": None}), b'{"a":null}')
        self.assertEqual(muster_pub.canonical_encode([]), b"[]")

    def test_slash_never_escaped_and_two_escapes_only(self):
        self.assertEqual(muster_pub.canonical_encode({"a": "/x\\y\"z"}), b'{"a":"/x\\\\y\\"z"}')

    def test_integers_base10_no_leading_zeros(self):
        self.assertEqual(muster_pub.canonical_encode([0, -3, 7]), b"[0,-3,7]")
        self.assertEqual(muster_pub.canonical_encode({"n": muster_pub.MAX_INT}),
                         b'{"n":9007199254740991}')

    def test_integers_out_of_range_refused(self):
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_encode({"n": muster_pub.MAX_INT + 1})
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_encode({"n": -muster_pub.MAX_INT - 1})

    def test_floats_refused(self):
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_encode({"n": 1.5})

    def test_non_printable_ascii_refused(self):
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_encode({"a": "caf\xe9"})
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_encode({"a": "line\nbreak"})
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_encode({"k\xe9y": "v"})

    def test_other_types_refused(self):
        for bad in ({"a": {1: 2}}, {"a": ("t",)}, 1.5, {None: 1}, {"a": set()}):
            with self.assertRaises(muster_pub.CanonicalError):
                muster_pub.canonical_encode(bad)

    def test_booleans_distinct_from_integers(self):
        self.assertNotEqual(muster_pub.canonical_encode([1]), muster_pub.canonical_encode([True]))
        self.assertEqual(muster_pub.canonical_encode([True, False, None]), b"[true,false,null]")


class StrictParser(unittest.TestCase):
    def test_round_trip(self):
        value = {"B": None, "a": "x", "n": -3, "t": True, "l": [1, "two", None]}
        self.assertEqual(muster_pub.canonical_parse(muster_pub.canonical_encode(value)), value)

    def test_duplicate_keys_refused(self):
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_parse(b'{"a":1,"a":2}')

    def test_floats_refused(self):
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_parse(b'{"a":1.0}')

    def test_nan_and_infinity_refused(self):
        for bad in (b'{"a":NaN}', b'{"a":Infinity}', b'{"a":-Infinity}'):
            with self.assertRaises(muster_pub.CanonicalError):
                muster_pub.canonical_parse(bad)

    def test_non_ascii_refused(self):
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_parse(b'{"a":"caf\xc3\xa9"}')
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_parse(b'{"a":"\x01"}')

    def test_out_of_range_integer_refused(self):
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_parse(b'{"a":9007199254740992}')

    def test_two_documents_refused(self):
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_parse(b'{"a":1}{"b":2}')

    def test_non_ascii_bytes_refused(self):
        with self.assertRaises(muster_pub.CanonicalError):
            muster_pub.canonical_parse('{"a":"\u00e9"}'.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
