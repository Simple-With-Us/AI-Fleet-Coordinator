"""Exercise real CLI, real scanner, exact registry and ordinary write scope."""

import base64
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
loader = importlib.machinery.SourceFileLoader(
    "fixture_git_cli", str(ROOT / "scripts/git-tools/git")
)
spec = importlib.util.spec_from_loader("fixture_git_cli", loader)
git = importlib.util.module_from_spec(spec)
loader.exec_module(git)


def _relay_namespaces():
    """The relay modules that read the registries, when the relay package is importable.

    The client reads the relay's own publication gate when the relay package
    sits next to it and the shared scanner otherwise, so a registry lives in
    more than one module and the assertions below hold on either path.
    """
    gate = git._relay_gate()
    if gate is None:
        return []
    namespaces = [gate.__globals__]
    scanner_module = sys.modules.get("git_relay.patch_secretscan")
    if scanner_module is not None:
        namespaces.append(vars(scanner_module))
    return namespaces


@contextlib.contextmanager
def _registries(**values):
    """Patch the named registries in every module that reads them."""
    scanner = git._scanner()
    with contextlib.ExitStack() as stack:
        for name, registry in values.items():
            stack.enter_context(patch.object(scanner, name, registry))
        for namespace in _relay_namespaces():
            stack.enter_context(patch.dict(namespace, values))
        yield


class CliFixtureTests(unittest.TestCase):
    def test_only_scoped_file_content_can_use_exact_review(self):
        scanner = git._scanner()
        # An assigned value the generic-fixture registry can waive:  it is
        # long enough to read as a stored secret, and obviously synthetic.
        body = "const token = '" + "thequickbrownfoxjumpsover" + "';\n"
        repo, path = "example-org/example-repo", "tests/example.ts"
        encoded = base64.b64encode(body.encode()).decode()
        registry = frozenset({(repo, path, hashlib.sha256(body.encode()).hexdigest())})
        args = {
            "repo": repo,
            "branch": "feature/x",
            "message": "fix",
            "files": [{"path": path, "content_b64": encoded}],
        }
        with _registries(_REVIEWED_GENERIC_FIXTURES=registry):
            self.assertIsNone(git._scan_arguments(args, "", "gr_wf_files_put"))
            self.assertIsNotNone(git._scan_arguments(args, "", "gr_wf_issue_create"))
            self.assertIsNotNone(git._scan_arguments(args, ""))
            args["message"] = body
            self.assertEqual(
                git._scan_arguments(args, "", "gr_wf_files_put"),
                "secret_scan:message [category=assigned secret]",
            )
            args["message"] = "fix"
            args["repo"] = repo + "2"
            self.assertIsNotNone(git._scan_arguments(args, "", "gr_wf_files_put"))
            args["repo"] = repo
            # A loaded credential refuses even where the registry admits the file.
            self.assertIsNotNone(
                git._scan_arguments(args, "thequickbrownfoxjumpsover", "gr_wf_files_put")
            )


class CliPublicIntegrityTests(unittest.TestCase):
    def test_normal_decoded_file_route_preserves_full_scan_and_message_gates(self):
        scanner = git._scanner()
        encoded_sri = "Ab1" * 10 + "C2" + "/" + "A" * 53 + "=="
        body = json.dumps({"integrity": "sha512-" + encoded_sri}) + "\n"
        repo, path = "example-org/example-repo", "app/package-lock.json"
        registry = frozenset({(repo, path, hashlib.sha256(body.encode()).hexdigest())})
        encoded = base64.b64encode(body.encode()).decode()
        common = {"repo": repo, "branch": "feature/x", "message": "fix"}
        single = dict(common, path=path, content_b64=encoded)
        multi = dict(common, files=[{"path": path, "content_b64": encoded}])
        for tool, args in (("gr_wf_file_put", single), ("gr_wf_files_put", multi)):
            with self.subTest(tool=tool):
                self.assertIsNotNone(git._scan_arguments(args, "", tool))
                with _registries(_REVIEWED_PUBLIC_INTEGRITIES=registry):
                    self.assertIsNone(git._scan_arguments(args, "", tool))
                    self.assertIsNotNone(git._scan_arguments(args, "Ab1", tool))
                    self.assertEqual(
                        git._scan_arguments(dict(args, message=body), "", tool),
                        "secret_scan:message [category=a Zulip-shaped API key]",
                    )
                    self.assertIsNotNone(git._scan_arguments(dict(args, repo=repo + "2"), "", tool))
                    self.assertIsNotNone(git._scan_arguments(args, "", "gr_wf_issue_create"))
        with _registries(_REVIEWED_PUBLIC_INTEGRITIES=registry):
            for text in (body + " ", body + "gh" + "p_" + "a" * 40):
                changed = dict(single, content_b64=base64.b64encode(text.encode()).decode())
                self.assertIsNotNone(git._scan_arguments(changed, "", "gr_wf_file_put"))
            # A second unreviewed file cannot borrow the first file's admission.
            other = dict(
                multi, files=multi["files"] + [{"path": "other.json", "content_b64": encoded}]
            )
            self.assertIsNotNone(git._scan_arguments(other, "", "gr_wf_files_put"))


class CliWholeFileAttestationTests(unittest.TestCase):
    """The CLI reads a pushed file's content with the relay's own attestations.

    A whole-file attestation admits those exact bytes on the file-content
    routes, and nothing else:  another path, another repository, a changed
    byte and a loaded credential all refuse.
    """

    def test_an_attested_file_is_admitted_on_the_file_routes_only(self):
        scanner = git._scanner()
        # An access-key-id shape with an obviously synthetic body:  the file
        # aware scan refuses it, and only the attestation admits it.
        body = "const token = '" + "AKIA" + "A" * 16 + "';\n"
        repo, path = "example-org/example-repo", "tests/attested.ts"
        encoded = base64.b64encode(body.encode()).decode()
        registry = frozenset({(repo, path, hashlib.sha256(body.encode()).hexdigest())})
        args = {
            "repo": repo,
            "branch": "feature/x",
            "message": "fix",
            "files": [{"path": path, "content_b64": encoded}],
        }
        with _registries(_REVIEWED_FIXTURES=registry):
            self.assertIsNone(git._scan_arguments(args, "", "gr_wf_files_put"))
            self.assertIsNotNone(git._scan_arguments(args, "", "gr_wf_issue_create"))
            # A loaded credential refuses even where the registry admits the file.
            self.assertIsNotNone(
                git._scan_arguments(args, "AKIA" + "A" * 16, "gr_wf_files_put")
            )
            changed = dict(
                args,
                files=[
                    {"path": path, "content_b64": base64.b64encode((body + " ").encode()).decode()}
                ],
            )
            self.assertIsNotNone(git._scan_arguments(changed, "", "gr_wf_files_put"))
            self.assertIsNotNone(
                git._scan_arguments(dict(args, repo=repo + "2"), "", "gr_wf_files_put")
            )


class CliTreeCreateContentTests(unittest.TestCase):
    """The tree verb's own text is read the way the relay reads it.

    The relay's tree route reads a file's content with the file-aware gate, so
    a source expression and a reviewed fixture are admitted the same way on
    both sides, and the client must not refuse them before it sends them.
    """

    def test_a_source_expression_in_a_tree_entry_is_admitted(self):
        # The raw scan reads this as a stored secret;  the file-aware gate the
        # relay uses reads it as a source expression.
        body = "let tok" + "en = activeSessionTokens[threadId]\n"
        args = {
            "repo": "example-org/example-repo",
            "base_tree": "b" * 40,
            "files": [{"path": "src/Thing.swift", "text": body, "mode": "100644"}],
        }
        self.assertIsNone(git._scan_arguments(args, "", "gr_wf_git_tree_create"))

    def test_an_attested_file_in_a_tree_entry_is_admitted(self):
        # An access-key-id shape with an obviously synthetic body:  the file
        # aware scan refuses it, and only the attestation admits it.
        body = "const token = '" + "AKIA" + "A" * 16 + "';\n"
        repo, path = "example-org/example-repo", "tests/attested.ts"
        registry = frozenset({(repo, path, hashlib.sha256(body.encode()).hexdigest())})
        args = {
            "repo": repo,
            "base_tree": "b" * 40,
            "files": [{"path": path, "text": body, "mode": "100644"}],
        }
        with _registries(_REVIEWED_FIXTURES=registry):
            self.assertIsNone(git._scan_arguments(args, "", "gr_wf_git_tree_create"))
            changed = dict(args, files=[{"path": path, "text": body + " ", "mode": "100644"}])
            self.assertIsNotNone(git._scan_arguments(changed, "", "gr_wf_git_tree_create"))
