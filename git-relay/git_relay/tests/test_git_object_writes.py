import unittest

try:
    from .test_workflow_verbs import REPO, SHA, Client, Policy
except ImportError:
    from test_workflow_verbs import REPO, SHA, Client, Policy
from git_relay.github_client import RelayGitHubError
from git_relay.server import _REAPPLY_STATE_ACTIONS, PreReadUnavailable
from git_relay.workflow_verbs import MAX_REF_BLOB_RAW, Refused, WorkflowVerbs


class Writes(unittest.TestCase):
    def handle(self, c, a):
        return WorkflowVerbs(c, Policy(), "swu-wise", "own", "swu-wise", a, REPO)

    def test_tree_content_only_fixed_payload(self):
        a = "wf_git_tree_create"
        args = {
            "repo": REPO,
            "base_tree": SHA,
            "files": [{"path": "x.txt", "text": "hi", "mode": "100755"}],
        }
        c = Client({"sha": "b" * 40, "truncated": False, "tree": []})
        self.assertEqual(self.handle(c, a).run(a, args)["tree"]["files"], 1)
        self.assertEqual(
            c.calls[0][2],
            {
                "base_tree": SHA,
                "tree": [{"path": "x.txt", "content": "hi", "mode": "100755", "type": "blob"}],
            },
        )
        self.assertEqual(c.calls[0][3], "own")
        for files in [
            [{"path": "a", "text": "/etc/passwd", "mode": "120000"}],
            [{"path": "a", "text": "é" * 20001, "mode": "100644"}],
            args["files"] * 2,
        ]:
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape(a, {**args, "files": files}, REPO)
        # A workflow path is no longer a shape error (the shape probe is granted the workflow
        # permission); the run refuses it unless the minted token holds that permission.
        wf = {**args, "files": [{"path": ".github/workflows/x", "text": "hi", "mode": "100644"}]}
        with self.assertRaises(Refused):
            self.handle(c, a).run(a, wf)
        self.assertEqual(len(c.calls), 1)

    def test_inline_text_reads_the_file_aware_gate(self):
        # The inline text of a tree entry is read the way the referenced-blob
        # path reads it, and the way the fleet git CLI reads a pushed file:  a
        # source expression and a placeholder value are admitted, and every
        # dedicated shape still refuses.
        a = "wf_git_tree_create"
        args = {
            "repo": REPO,
            "base_tree": SHA,
            "files": [
                {
                    "path": "src/Thing.swift",
                    "text": "let token = activeTokens[key]\n",
                    "mode": "100644",
                }
            ],
        }
        c = Client({"sha": "b" * 40, "truncated": False, "tree": []})
        self.assertEqual(self.handle(c, a).run(a, args)["tree"]["files"], 1)
        # A provider-key shape is absolute:  it refuses above the file-aware
        # scan, exactly as the referenced-blob path does.
        placeholder = {
            "path": "src/Other.swift",
            "text": 'let key = "sk-' + "b" * 30 + '"\n',
            "mode": "100644",
        }
        with self.assertRaises(Refused):
            self.handle(Client({"sha": "b" * 40, "truncated": False, "tree": []}), a).run(
                a, {**args, "files": [placeholder]}
            )
        # A credential-shaped literal the file-aware scan does not waive as a
        # placeholder is refused as well.  The body is obviously synthetic, so
        # no checkout of this repository carries realistic key material, and
        # the refusal comes from the file-aware gate rather than from the
        # provider guard.
        credential_shaped = {
            "path": "src/Third.swift",
            "text": 'let token = "' + "thequickbrownfoxjumpsover" + '"\n',
            "mode": "100644",
        }
        with self.assertRaises(Refused):
            self.handle(Client({"sha": "b" * 40, "truncated": False, "tree": []}), a).run(
                a, {**args, "files": [credential_shaped]}
            )

    def test_a_referenced_blob_reads_the_same_gate_as_inline_text(self):
        # The referenced-blob path and the inline-text path read file content
        # the same way, so a file the one admits is admitted by the other, and
        # a file the one refuses is refused by the other.
        import base64
        import hashlib

        def blob_of(raw):
            sha = hashlib.sha1(
                b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
            ).hexdigest()
            return sha, {
                "sha": sha,
                "encoding": "base64",
                "size": len(raw),
                "content": base64.b64encode(raw).decode(),
            }

        a = "wf_git_tree_create"
        source = b"let token = activeTokens[key]\n"
        sha, blob = blob_of(source)
        args = {
            "repo": REPO,
            "base_tree": SHA,
            "files": [{"path": "src/Thing.swift", "sha": sha, "mode": "100644"}],
        }
        c = Client(blob, {"sha": "b" * 40, "truncated": False, "tree": []})
        self.assertEqual(self.handle(c, a).run(a, args)["tree"]["files"], 1)
        # A provider-key shape refuses on either path.  The body is obviously
        # synthetic (base64 of a repeated word), so the repository carries no
        # realistic key material.
        real_sha, real_blob = blob_of(b'let key = "sk-' + b"Zm9vYmFy" * 3 + b'"\n')
        with self.assertRaises(Refused):
            self.handle(
                Client(real_blob, {"sha": "b" * 40, "truncated": False, "tree": []}), a
            ).run(
                a,
                {
                    "repo": REPO,
                    "base_tree": SHA,
                    "files": [{"path": "src/Third.swift", "sha": real_sha, "mode": "100644"}],
                },
            )

    def test_tree_delete_entries(self):
        a = "wf_git_tree_create"
        args = {
            "repo": REPO,
            "base_tree": SHA,
            "files": [
                {"path": "old.txt", "delete": True, "mode": "100644"},
                {"path": "x.txt", "text": "hi", "mode": "100755"},
            ],
        }
        c = Client({"sha": "b" * 40, "truncated": False, "tree": []})
        self.assertEqual(self.handle(c, a).run(a, args)["tree"]["files"], 2)
        self.assertEqual(
            c.calls[0][2],
            {
                "base_tree": SHA,
                "tree": [
                    {"path": "old.txt", "mode": "100644", "type": "blob", "sha": None},
                    {"path": "x.txt", "content": "hi", "mode": "100755", "type": "blob"},
                ],
            },
        )
        self.assertEqual(len(c.calls), 1)

    def test_tree_delete_shape_refusals(self):
        a = "wf_git_tree_create"
        base = {"repo": REPO, "base_tree": SHA}
        c = Client({"sha": "b" * 40, "truncated": False, "tree": []})
        for f in [
            {"path": "a", "delete": False, "mode": "100644"},
            {"path": "a", "delete": True, "mode": "100644", "text": "hi"},
            {"path": "a", "delete": True, "mode": "100644", "sha": "b" * 40},
            {"path": "a", "delete": True, "source_commit": "b" * 40},
            {"path": "a", "delete": True},
        ]:
            with self.assertRaises(Refused):
                self.handle(c, a).run(a, {**base, "files": [f]})
        # A delete collides with any earlier entry on the same or a nested path.
        with self.assertRaises(Refused):
            self.handle(c, a).run(
                a,
                {
                    **base,
                    "files": [
                        {"path": "d/x.txt", "text": "hi", "mode": "100644"},
                        {"path": "d", "delete": True, "mode": "100644"},
                    ],
                },
            )
        # A delete of a workflow path follows the same gate as a write.
        with self.assertRaises(Refused):
            self.handle(c, a).run(
                a,
                {
                    **base,
                    "files": [{"path": ".github/workflows/x", "delete": True, "mode": "100644"}],
                },
            )
        self.assertEqual(len(c.calls), 0)

    def test_tree_sha_entries_reference_verified_existing_blobs(self):
        import base64 as b64m
        import hashlib as hl

        a = "wf_git_tree_create"

        def blob_of(raw):
            sha = hl.sha1(
                b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
            ).hexdigest()
            return sha, {
                "sha": sha,
                "encoding": "base64",
                "size": len(raw),
                "content": b64m.b64encode(raw).decode(),
            }

        # A 61 KB blob, over the inline text cap, is referenceable once verified.
        blob_sha, blob = blob_of(b"x = 1\n" * 8000)
        tree_reply = {"sha": "b" * 40, "truncated": False, "tree": []}
        args = {
            "repo": REPO,
            "base_tree": SHA,
            "files": [
                {"path": "big.py", "sha": blob_sha, "mode": "100644"},
                {"path": "small.txt", "text": "hi", "mode": "100644"},
            ],
        }
        c = Client(blob, tree_reply)
        out = self.handle(c, a).run(a, args)["tree"]
        self.assertEqual(out["files"], 2)
        self.assertEqual(c.calls[0][0], "GET")
        self.assertIn("/git/blobs/" + blob_sha, c.calls[0][1])
        self.assertEqual(
            c.calls[1][2]["tree"][0],
            {"path": "big.py", "mode": "100644", "type": "blob", "sha": blob_sha},
        )

        # Content the relay scanner reads as credential-shaped is refused at the
        # destination path even though the blob already exists upstream.
        secret_sha, secret_blob = blob_of(b"Authorization: Bearer " + b"a1" * 12)
        with self.assertRaises(Refused):
            self.handle(Client(secret_blob), a).run(
                a,
                {
                    "repo": REPO,
                    "base_tree": SHA,
                    "files": [{"path": "s.py", "sha": secret_sha, "mode": "100644"}],
                },
            )
        # An unverifiable blob identity is a definite refusal BEFORE any write
        # is dispatched:  no tree POST happens, the idempotency key is released,
        # and the caller may correct the reference and retry.
        bad = dict(blob)
        bad["content"] = b64m.b64encode(b"different bytes").decode()
        with self.assertRaises(Refused):
            self.handle(Client(bad), a).run(
                a,
                {
                    "repo": REPO,
                    "base_tree": SHA,
                    "files": [{"path": "big.py", "sha": blob_sha, "mode": "100644"}],
                },
            )
        # Binary (non-UTF-8) blob content is carried after the latin1 known-pattern scan.
        bin_sha, bin_blob = blob_of(b"\xff\xfe\x00\x01binary")
        out = self.handle(Client(bin_blob, tree_reply), a).run(
            a,
            {
                "repo": REPO,
                "base_tree": SHA,
                "files": [{"path": "bin.dat", "sha": bin_sha, "mode": "100644"}],
            },
        )
        self.assertEqual(out["tree"]["files"], 1)
        # A credential-shaped sequence inside binary content is still refused.
        leak_sha, leak_blob = blob_of(b"\xff\xfe\x00ghp_" + b"a" * 36 + b"\x00")
        with self.assertRaises(Refused):
            self.handle(Client(leak_blob), a).run(
                a,
                {
                    "repo": REPO,
                    "base_tree": SHA,
                    "files": [{"path": "bin.dat", "sha": leak_sha, "mode": "100644"}],
                },
            )
        # Shape refusals before any upstream call:  mixed keys, workflow path, bad mode.
        for files in [
            [{"path": "x", "sha": blob_sha, "text": "hi", "mode": "100644"}],
            [{"path": "x", "sha": blob_sha, "mode": "120000"}],
            [{"path": "x", "sha": "z" * 40, "mode": "100644"}],
        ]:
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape(a, {"repo": REPO, "base_tree": SHA, "files": files}, REPO)

    def test_tree_existing_blob_reference(self):
        import base64

        a = "wf_git_tree_create"
        blob_sha = __import__("hashlib").sha1(b"blob 2\0hi", usedforsecurity=False).hexdigest()
        blob = {
            "sha": blob_sha,
            "encoding": "base64",
            "size": 2,
            "content": base64.b64encode(b"hi").decode(),
        }
        tree = {"sha": "e" * 40, "truncated": False, "tree": []}
        args = {
            "repo": REPO,
            "base_tree": SHA,
            "files": [{"path": "big.txt", "sha": blob_sha, "mode": "100644"}],
        }
        c = Client(blob, tree)
        out = self.handle(c, a).run(a, args)
        self.assertEqual(out["tree"]["sha"], "e" * 40)
        self.assertEqual(c.calls[0][0], "GET")
        self.assertIn(f"/git/blobs/{blob_sha}", c.calls[0][1])
        self.assertEqual(
            c.calls[1][2],
            {
                "base_tree": SHA,
                "tree": [{"path": "big.txt", "mode": "100644", "type": "blob", "sha": blob_sha}],
            },
        )
        # exactly one of text/sha, well-formed sha
        for bad_files in [
            [{"path": "x", "mode": "100644"}],
            [{"path": "x", "text": "hi", "sha": blob_sha, "mode": "100644"}],
            [{"path": "x", "sha": "zz", "mode": "100644"}],
        ]:
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape(
                    a, {"repo": REPO, "base_tree": SHA, "files": bad_files}, REPO
                )

    def test_tree_blob_reference_never_bypasses_scan(self):
        import base64

        a = "wf_git_tree_create"
        import hashlib

        def sha_of(payload):
            return hashlib.sha1(
                b"blob " + str(len(payload)).encode() + b"\0" + payload, usedforsecurity=False
            ).hexdigest()

        blob_sha = sha_of(b"hi")

        def blob(payload):
            # The identity check passes, so a refusal must come from the scan or
            # the utf-8 gate rather than from a sha/content mismatch.
            return {
                "sha": sha_of(payload),
                "encoding": "base64",
                "size": len(payload),
                "content": base64.b64encode(payload).decode(),
            }

        base = {"repo": REPO, "base_tree": SHA}
        files = [{"path": "x.txt", "sha": blob_sha, "mode": "100644"}]

        def files_for(b):
            return [{"path": "x.txt", "sha": b["sha"], "mode": "100644"}]

        # secret-shaped referenced content is refused before any tree write
        secret = blob(b"ghp_" + b"a" * 30)
        c = Client(secret)
        # Pin the message, so the test fails if the scan stops being what refuses it.
        with self.assertRaisesRegex(
            Refused,
            r"^x\.txt looks like it contains a credential \(github_token\); "
            "refusing to relay it$",
        ):
            self.handle(c, a).run(a, {**base, "files": files_for(secret)})
        self.assertEqual(len(c.calls), 1)
        # non-utf-8 referenced content is scanned as binary: clean bytes pass, secrets refuse
        non_utf = blob(b"\xff\xfe\x00")
        c = Client(non_utf, {"sha": "e" * 40, "truncated": False, "tree": []})
        self.handle(c, a).run(a, {**base, "files": files_for(non_utf)})
        self.assertEqual(len(c.calls), 2)
        leaky = blob(b"\xff\x00ghp_" + b"a" * 36)
        c = Client(leaky)
        with self.assertRaises(Refused):
            self.handle(c, a).run(a, {**base, "files": files_for(leaky)})
        self.assertEqual(len(c.calls), 1)
        # GitHub wraps blob base64 at 60 columns: wrapped content still decodes
        wrapped = blob(b"hi")
        wrapped["content"] = wrapped["content"][:2] + "\n" + wrapped["content"][2:]
        tree = {"sha": "e" * 40, "truncated": False, "tree": []}
        c = Client(wrapped, tree)
        self.assertEqual(
            self.handle(c, a).run(a, {**base, "files": files})["tree"]["sha"], "e" * 40
        )
        # A mismatched declared size or identity is a definite pre-write refusal.
        for bad in [
            {"sha": blob_sha, "encoding": "base64", "size": 3, "content": "aGk="},
            {"sha": "d" * 40, "encoding": "base64", "size": 2, "content": "aGk="},
            {"sha": blob_sha, "encoding": "base64", "size": True, "content": "aGk="},
        ]:
            c = Client(bad)
            with self.assertRaises(Refused):
                self.handle(c, a).run(a, {**base, "files": files})
            self.assertEqual(len(c.calls), 1)
        c = Client({"encoding": "utf-8", "size": 2, "content": "hi"})
        with self.assertRaises(Refused):
            self.handle(c, a).run(a, {**base, "files": files})

    def test_tree_blob_reference_budget_measures_decoded_bytes(self):
        import base64

        a = "wf_git_tree_create"
        blob_sha = __import__("hashlib").sha1(b"blob 2\0hi", usedforsecurity=False).hexdigest()
        base = {"repo": REPO, "base_tree": SHA}
        files = [{"path": "x.txt", "sha": blob_sha, "mode": "100644"}]
        # adversarial: the declared size lies low while the decoded bytes exceed the
        # per-file raw budget - refused on the measured length, never the receipt
        big = b"a" * (MAX_REF_BLOB_RAW + 1)
        c = Client(
            {
                "sha": blob_sha,
                "encoding": "base64",
                "size": 2,
                "content": base64.b64encode(big).decode(),
            }
        )
        with self.assertRaisesRegex(Refused, "^referenced blob exceeds the per-file raw budget$"):
            self.handle(c, a).run(a, {**base, "files": files})
        self.assertEqual(len(c.calls), 1, "refused before any tree write")

    def test_tree_blob_reference_loaded_credentials_refused(self):
        import base64 as b64m
        import hashlib as hl

        a = "wf_git_tree_create"

        def blob_of(raw):
            sha = hl.sha1(
                b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
            ).hexdigest()
            return sha, {
                "sha": sha,
                "encoding": "base64",
                "size": len(raw),
                "content": b64m.b64encode(raw).decode(),
            }

        # Caller-presented and installation credentials both refuse before any
        # tree write on the referenced-blob path too.
        for raw in (b"x = 'caller-live-value-7'\n", b"x = 'own'\n"):
            sha, blob = blob_of(raw)
            handle = self.handle(Client(blob), a)
            handle.loaded_known = ("caller-live-value-7", "own")
            with self.assertRaisesRegex(
                Refused,
                r"^x\.txt looks like it contains a credential \(loaded_credential\); "
                "refusing to relay it$",
            ):
                handle.run(
                    a,
                    {
                        "repo": REPO,
                        "base_tree": SHA,
                        "files": [{"path": "x.txt", "sha": sha, "mode": "100644"}],
                    },
                )

    def test_referenced_blob_cap_fits_the_github_response_bound(self):
        import base64
        import json

        from git_relay.github_client import response_limit

        # The largest accepted reference, as GitHub's JSON blob reply carries it
        # (base64 wrapped at 60 columns, each newline escaped), fits the body
        # bound the client applies to the blob route, so the per-reference cap
        # is reachable rather than dead code.
        raw = b"a" * MAX_REF_BLOB_RAW
        b64 = base64.b64encode(raw).decode()
        wrapped = "\n".join(b64[i : i + 60] for i in range(0, len(b64), 60)) + "\n"
        reply = {
            "sha": "a" * 40,
            "node_id": "B_" + "k" * 60,
            "size": len(raw),
            "url": "https://api.github.com/repos/%s/git/blobs/%s" % (REPO, "a" * 40),
            "content": wrapped,
            "encoding": "base64",
        }
        bound = response_limit("GET", "/repos/%s/git/blobs/%s" % (REPO, "a" * 40))
        self.assertLessEqual(len(json.dumps(reply).encode()), bound)

    def test_tree_blob_pre_read_failures_release_retryable(self):
        a = "wf_git_tree_create"
        blob_sha = __import__("hashlib").sha1(b"blob 2\0hi", usedforsecurity=False).hexdigest()
        base = {"repo": REPO, "base_tree": SHA}
        files = [{"path": "x.txt", "sha": blob_sha, "mode": "100644"}]

        class Boom(Client):
            def __init__(self, exc):
                super().__init__()
                self.exc = exc

            def _call(self, *args, **kw):
                raise self.exc

        # transient upstream failures during the pre-read release as retryable
        # (PreReadUnavailable): the read ran before any dispatch, so no write was
        # attempted and nothing is unknown
        for status in (0, 408, 500, 503):
            with self.assertRaises(PreReadUnavailable):
                self.handle(Boom(RelayGitHubError(status, "boom")), a).run(
                    a, {**base, "files": files}
                )
        # an oversized response is a definite refusal, never a retryable unknown
        with self.assertRaises(Refused):
            self.handle(
                Boom(
                    RelayGitHubError(
                        0, "github response exceeded 1 MiB bound", code="response_too_large"
                    )
                ),
                a,
            ).run(a, {**base, "files": files})
        # a definite 404 stays a hard upstream error, not a retry
        with self.assertRaises(RelayGitHubError):
            self.handle(Boom(RelayGitHubError(404, "not found")), a).run(
                a, {**base, "files": files}
            )

    def test_commit_exact_tree_parents_and_no_identity_selector(self):
        a = "wf_git_commit_create"
        args = {"repo": REPO, "tree_sha": SHA, "parents": ["b" * 40], "message": "edit"}
        c = Client(
            {
                "sha": "c" * 40,
                "tree": {"sha": SHA},
                "parents": [{"sha": "b" * 40}],
                "message": "edit",
            }
        )
        self.assertEqual(self.handle(c, a).run(a, args)["commit"]["sha"], "c" * 40)
        for extra in [{"author": {}}, {"parents": []}, {"parents": [SHA, SHA]}, {"message": " "}]:
            with self.assertRaises(Refused):
                WorkflowVerbs.check_shape(a, {**args, **extra}, REPO)

    def test_postwrite_malformed_stays_unknown_strict_idempotency(self):
        for a, args in [
            (
                "wf_git_tree_create",
                {"base_tree": SHA, "files": [{"path": "x", "text": "hi", "mode": "100644"}]},
            ),
            ("wf_git_commit_create", {"tree_sha": SHA, "parents": [SHA], "message": "edit"}),
        ]:
            c = Client({})
            with self.assertRaises(RelayGitHubError) as err:
                self.handle(c, a).run(a, {"repo": REPO, **args})
            self.assertEqual(err.exception.status, 502)
            self.assertEqual(len(c.calls), 1)
            self.assertNotIn(a, _REAPPLY_STATE_ACTIONS)

    def test_audit_identifiers_only_and_path_scanned(self):
        from git_relay.server import _workflow_audit_detail

        result = {
            "commit": {"sha": SHA, "message": "omit"},
            "tree": {"sha": SHA},
            "blob": {"sha": SHA, "text": "omit"},
        }
        detail = _workflow_audit_detail({}, result)
        self.assertEqual(
            detail, {"result_commit_sha": SHA, "result_tree_sha": SHA, "result_blob_sha": SHA}
        )
        with self.assertRaises(Refused):
            WorkflowVerbs.check_shape(
                "wf_git_tree_create",
                {
                    "repo": REPO,
                    "base_tree": SHA,
                    "files": [{"path": "ghp_" + "a" * 30, "text": "hi", "mode": "100644"}],
                },
                REPO,
            )

    def test_lone_surrogates_are_terminal_refusals_before_upstream(self):
        for text in ("\ud800", "\udfff", "ok\ud800end"):
            for action, args in (
                (
                    "wf_git_tree_create",
                    {
                        "base_tree": SHA,
                        "files": [{"path": "x.txt", "text": text, "mode": "100644"}],
                    },
                ),
                ("wf_git_commit_create", {"tree_sha": SHA, "parents": [SHA], "message": text}),
                ("wf_git_blob_create", {"text": text}),
            ):
                with self.subTest(action=action, text=repr(text)):
                    args = {"repo": REPO, **args}
                    with self.assertRaises(Refused):
                        WorkflowVerbs.check_shape(action, args, REPO)
                    client = Client({})
                    with self.assertRaises(Refused):
                        self.handle(client, action).run(action, args)
                    self.assertEqual(client.calls, [])


class RepeatedReferenceTests(unittest.TestCase):
    def handle(self, client):
        return WorkflowVerbs(
            client, Policy(), "swu-wise", "own", "swu-wise", "wf_git_tree_create", REPO
        )

    def fixture(self, raw, count=2):
        import base64
        import hashlib

        sha = hashlib.sha1(
            b"blob " + str(len(raw)).encode() + b"\0" + raw, usedforsecurity=False
        ).hexdigest()
        files = [{"path": "file-%s.txt" % n, "sha": sha, "mode": "100644"} for n in range(count)]
        blob = {
            "sha": sha,
            "encoding": "base64",
            "size": len(raw),
            "content": base64.b64encode(raw).decode(),
        }
        return {"repo": REPO, "base_tree": SHA, "files": files}, blob

    def test_one_download_but_every_destination_is_scanned(self):
        from unittest.mock import patch

        args, blob = self.fixture(b"safe\n")
        client = Client(blob, {"sha": "b" * 40, "truncated": False, "tree": []})
        with patch("git_relay.workflow_verbs.unreviewed_file_secret", return_value=None) as check:
            out = self.handle(client).run("wf_git_tree_create", args)
        self.assertEqual(out["tree"]["files"], 2)
        self.assertEqual(len([c for c in client.calls if c[0] == "GET"]), 1)
        self.assertEqual([c.args[1] for c in check.call_args_list], ["file-0.txt", "file-1.txt"])

    def test_one_path_approval_cannot_bless_another(self):
        from unittest.mock import patch

        args, blob = self.fixture(b"safe\n")
        client = Client(blob)
        with (
            patch(
                "git_relay.workflow_verbs.unreviewed_file_secret", side_effect=[None, "credential"]
            ),
            self.assertRaises(Refused),
        ):
            self.handle(client).run("wf_git_tree_create", args)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][0], "GET")

    def test_repeated_bytes_are_charged_for_every_reference(self):
        from git_relay.workflow_verbs import MAX_FILES_RAW

        count = MAX_FILES_RAW // MAX_REF_BLOB_RAW + 1
        raw = b"x" * MAX_REF_BLOB_RAW
        self.assertGreater(len(raw) * count, MAX_FILES_RAW)
        args, blob = self.fixture(raw, count=count)
        client = Client(blob)
        # Each reference is within the per-reference cap, so only the cumulative
        # budget can refuse this tree.
        with self.assertRaisesRegex(Refused, "^file content budget exceeded$"):
            self.handle(client).run("wf_git_tree_create", args)
        self.assertEqual(
            len(client.calls), 1, "all references charged, no repeated GET or tree POST"
        )
