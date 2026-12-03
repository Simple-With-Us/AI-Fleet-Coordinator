import unittest

from git_relay.provenance_patch import apply_patch


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.line = ("const apiKey = " + "stsProviderCredential(provider);\n").encode()
        self.base = self.line + b"other = old;\n"

    def test_unchanged_assignment_and_new_safe_content(self):
        out = apply_patch(
            self.base, [dict(start=len(self.line), end=len(self.base), text="other = newer;\n")]
        )
        self.assertEqual(out, self.line + b"other = newer;\n")

    def test_copy_and_replacement_are_new(self):
        for start, end in [(len(self.base), len(self.base)), (0, len(self.line))]:
            with self.assertRaises(ValueError):
                apply_patch(
                    self.base, [dict(start=start, end=end, text=self.line.decode() + "// copied\n")]
                )

    def test_new_token_and_boundary_assembly(self):
        for base, edit in [
            (b"apiKey = abc", dict(start=12, end=12, text="d" * 20)),
            (b"tok\n" + b"en = " + b"a" * 20, dict(start=3, end=4, text="")),
        ]:
            with self.assertRaises(ValueError):
                apply_patch(base, [edit])

    def test_unchanged_dedicated_and_loaded_values_refused(self):
        token = ("gh" + "p_" + "a" * 40).encode()
        for base, known in [(token + b"\nx", []), (self.base, ["stsProviderCredential"])]:
            with self.assertRaises(ValueError):
                apply_patch(base, [dict(start=len(base), end=len(base), text="y")], known)

    def test_multibyte_offsets(self):
        base = "é\n".encode() + self.base
        self.assertEqual(
            apply_patch(base, [dict(start=len(base), end=len(base), text="安全\n")]),
            base + "安全\n".encode(),
        )
        with self.assertRaises(ValueError):
            apply_patch(base, [dict(start=1, end=1, text="x")])

    def test_invalid_ranges_and_duplicate_insertions(self):
        for edits in [
            [dict(start=-1, end=0, text="x")],
            [dict(start=0, end=3, text="x"), dict(start=2, end=4, text="y")],
            [dict(start=0, end=0, text="x")] * 2,
        ]:
            with self.assertRaises(ValueError):
                apply_patch(self.base, edits)


class MoreProvenanceTests(unittest.TestCase):
    def test_reordered_or_inserted_match_never_inherits_origin(self):
        line = ("token = " + "a" * 24 + ";\n").encode()
        base = line + b"ordinary\n"
        with self.assertRaises(ValueError):
            apply_patch(
                base,
                [
                    dict(start=0, end=len(line), text=""),
                    dict(start=len(base), end=len(base), text=line.decode()),
                ],
            )

    def test_deletion_creates_assignment_across_unchanged_fragments(self):
        base = ("tok\nen = " + "a" * 24 + "\nordinary\n").encode()
        with self.assertRaises(ValueError):
            apply_patch(base, [dict(start=3, end=4, text="")])

    def test_duplicate_original_intervals_keep_their_own_origin(self):
        line = ("token = " + "a" * 24 + ";\n").encode()
        base = line + line + b"ordinary\n"
        self.assertEqual(
            apply_patch(base, [dict(start=len(base), end=len(base), text="safe\n")]),
            base + b"safe\n",
        )

    def test_quoted_bearer_in_base_is_not_a_generic_baseline(self):
        base = ("Authorization: Bearer " + "a" * 24 + "\n").encode()
        with self.assertRaises(ValueError):
            apply_patch(base, [dict(start=len(base), end=len(base), text="safe")])


class RemovedSecretTests(unittest.TestCase):
    def test_removing_dedicated_or_loaded_secret_still_refuses_base(self):
        base = ("gh" + "p_" + "a" * 40 + "\n").encode()
        with self.assertRaises(ValueError):
            apply_patch(base, [dict(start=0, end=len(base), text="safe\n")])
        base = b"known-secret-value\n"
        with self.assertRaises(ValueError):
            apply_patch(
                base, [dict(start=0, end=len(base), text="safe\n")], known=["known-secret-value"]
            )


class ReviewRegressionTests(unittest.TestCase):
    def test_packaged_scanner_is_present_and_byte_identical_to_fleet_source(self):
        from pathlib import Path

        import git_relay.patch_secretscan as bundled

        original = (
            Path(__file__).resolve().parents[3] / "scripts" / "simple_tools" / "secretscan.py"
        )
        self.assertEqual(Path(bundled.__file__).read_bytes(), original.read_bytes())

    def test_short_known_and_repeated_match_budget(self):
        base = b"ordinary\n"
        with self.assertRaises(ValueError):
            apply_patch(base, [dict(start=len(base), end=len(base), text="tiny")], known=["tiny"])
        base = (("token = " + "a" * 24 + ";\n") * 4097).encode()
        with self.assertRaises(ValueError):
            apply_patch(base, [dict(start=len(base), end=len(base), text="safe")])


class ScanAllowOverrideTests(unittest.TestCase):
    """OPS-1130: the patch path honors the same inline scan:allow(reason) the whole-file
    scanner honors, on the matching line or the line above, and nothing more."""

    PEM = "-----BEGIN RSA PRIVATE " + "KEY-----\n" + "FAKEFAKEFAKEFAKE\n"
    ALLOW = "// scan:allow(synthetic test fixture for redaction; not a real key)\n"

    def _insert(self, base: bytes):
        return [dict(start=len(base), end=len(base), text="// later edit\n")]

    def test_allowed_private_key_fixture_in_base_can_be_patched(self):
        base = ("const a = 1;\n" + self.ALLOW + 'const pem = "' + self.PEM + '";\n').encode()
        out = apply_patch(base, self._insert(base))
        self.assertEqual(out, base + b"// later edit\n")

    def test_same_line_marker_counts(self):
        base = ('const pem = "' + self.PEM.replace("\n", " ") + '"; ' + self.ALLOW).encode()
        apply_patch(base, self._insert(base))

    def test_unmarked_private_key_fixture_is_still_refused(self):
        base = ('const pem = "' + self.PEM + '";\n').encode()
        with self.assertRaises(ValueError):
            apply_patch(base, self._insert(base))

    def test_marker_two_lines_up_or_with_short_reason_does_not_count(self):
        for marker in (self.ALLOW + "\n", "// scan:allow(ab)\n"):
            base = (marker + 'const pem = "' + self.PEM + '";\n').encode()
            with self.assertRaises(ValueError):
                apply_patch(base, self._insert(base))

    def test_marker_waives_only_its_own_match(self):
        other = "const k = '" + "gh" + "p_" + "a" * 40 + "';\n"
        base = (self.ALLOW + 'const pem = "' + self.PEM + '";\n' + other).encode()
        with self.assertRaises(ValueError):
            apply_patch(base, self._insert(base))

    def test_allowed_jwt_and_bearer_fixtures_in_base(self):
        jwt = "ey" + "JhbGciOiJGQUtFIn0.ey" + "JwYXlsb2FkIjoiRkFLRUZBS0UifQ.FAKEFAKEFAKEFAKE"
        bearer = "Authorization: " + "Bear" + "er abc.def-ghi_jkl123456789"
        base = (
            self.ALLOW + "const j = '" + jwt + "';\n" + self.ALLOW + "// " + bearer + "\n"
        ).encode()
        apply_patch(base, self._insert(base))
        unmarked = ("const j = '" + jwt + "';\n").encode()
        with self.assertRaises(ValueError):
            apply_patch(unmarked, self._insert(unmarked))

    def test_inserting_a_marked_real_shape_is_allowed_as_the_scanner_allows_it(self):
        # Same policy as the whole-file scanner (Jay, Dec 1 2026: every category can be
        # overridden, every use is logged and notified).  Pinned so a change is deliberate.
        base = b"const a = 1;\n"
        text = self.ALLOW + "const pem = '" + self.PEM + "';\n"
        out = apply_patch(base, [dict(start=len(base), end=len(base), text=text)])
        self.assertIn(b"scan:allow(", out)

    def test_loaded_credential_is_not_waived_by_a_marker_in_base(self):
        base = (self.ALLOW + "known-secret-value\n").encode()
        with self.assertRaises(ValueError):
            apply_patch(base, self._insert(base), known=["known-secret-value"])

    def test_one_patch_sends_one_notice_covering_every_override_used(self):
        from unittest import mock

        from git_relay import patch_secretscan

        base = (
            self.ALLOW + 'const pem = "' + self.PEM + '";\n' + self.ALLOW + "const x = 1;\n"
        ).encode()
        with mock.patch.object(patch_secretscan, "_notify") as notify:
            apply_patch(base, self._insert(base))
        self.assertEqual(notify.call_count, 1)
        event = notify.call_args.args[0]
        self.assertEqual(event["kind"], "scan:allow")
        self.assertEqual([o["label"] for o in event["overrides"]], ["private key block"])
        with mock.patch.object(patch_secretscan, "_notify") as notify:
            apply_patch(b"const a = 1;\n", [dict(start=0, end=0, text="// plain\n")])
        notify.assert_not_called()
